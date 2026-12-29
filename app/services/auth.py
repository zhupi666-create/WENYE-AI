"""Server-side authentication, email tokens and session helpers."""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import smtplib
import socket
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerificationError, VerifyMismatchError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import AuthSession, AuthToken, SystemSetting, User


# Argon2id parameters are explicit so the local Windows/CI process does not
# exhaust memory when several verification requests run together. The encoded
# hash records these parameters; existing Argon2id hashes remain verifiable.
PASSWORD_HASHER = PasswordHasher(time_cost=3, memory_cost=32768, parallelism=2, hash_len=32)
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
logger = logging.getLogger(__name__)


class EmailDeliveryError(RuntimeError):
    """A safe, classified SMTP failure that never contains credentials or tokens."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.user_message = message


def normalize_email(email: str) -> str:
    return email.strip().casefold()


def validate_email(email: str) -> str:
    normalized = normalize_email(email)
    if len(normalized) > 320 or not EMAIL_RE.match(normalized):
        raise ValueError("请输入有效的邮箱地址")
    return normalized


def normalize_login_name(login_name: str) -> str:
    """Normalize a reviewer login name (no email verification required)."""
    normalized = login_name.strip().casefold()
    if not normalized:
        raise ValueError("登录名不能为空")
    if len(normalized) > 80 or not re.fullmatch(r"[a-z0-9._-]{3,80}", normalized):
        raise ValueError("登录名只能包含小写字母、数字、点、下划线或连字符，长度 3-80 位")
    return normalized


def validate_password(password: str) -> None:
    if len(password) < 8 or len(password) > 128:
        raise ValueError("密码长度必须为 8-128 位")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise ValueError("密码必须同时包含字母和数字")


def hash_password(password: str) -> str:
    validate_password(password)
    return PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    if not password_hash:
        return False
    try:
        return bool(PASSWORD_HASHER.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHash):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def now_utc() -> datetime:
    return datetime.utcnow()


def create_one_time_token(db: Session, user_id: str, purpose: str, ttl_minutes: int) -> str:
    raw = secrets.token_urlsafe(40)
    db.add(AuthToken(token_id=f"aut_{uuid4().hex[:16]}", user_id=user_id, token_hash=token_hash(raw), purpose=purpose, expires_at=now_utc() + timedelta(minutes=ttl_minutes)))
    db.commit()
    return raw


def consume_one_time_token(db: Session, raw: str, purpose: str) -> User:
    row = db.scalar(select(AuthToken).where(AuthToken.token_hash == token_hash(raw), AuthToken.purpose == purpose))
    if row is None or row.used_at is not None or row.expires_at < now_utc() or row.attempts >= 5:
        raise ValueError("验证码或凭证无效、已过期或已使用")
    row.attempts += 1
    user = db.get(User, row.user_id)
    if user is None or user.status != "active":
        db.commit()
        raise ValueError("账号不可用")
    row.used_at = now_utc()
    db.commit()
    return user


def create_session(db: Session, user: User) -> tuple[str, str, AuthSession]:
    raw_session = secrets.token_urlsafe(48)
    csrf = secrets.token_urlsafe(32)
    row = AuthSession(session_id=f"ses_{uuid4().hex[:16]}", user_id=user.user_id, token_hash=token_hash(raw_session), csrf_token_hash=token_hash(csrf), expires_at=now_utc() + timedelta(days=settings.session_ttl_days))
    db.add(row)
    db.commit()
    db.refresh(row)
    return raw_session, csrf, row


def revoke_session(db: Session, raw_session: str | None) -> None:
    if not raw_session:
        return
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == token_hash(raw_session), AuthSession.revoked_at.is_(None)))
    if row:
        row.revoked_at = now_utc()
        db.commit()


def revoke_user_sessions(db: Session, user_id: str) -> None:
    db.execute(update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)).values(revoked_at=now_utc()))
    db.commit()


def session_user(db: Session, raw_session: str | None) -> tuple[User | None, AuthSession | None]:
    if not raw_session:
        return None, None
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == token_hash(raw_session), AuthSession.revoked_at.is_(None)))
    if row is None or row.expires_at < now_utc():
        if row is not None:
            row.revoked_at = now_utc()
            db.commit()
        return None, row
    user = db.get(User, row.user_id)
    if user is None or user.status != "active" or not user.email_verified:
        return None, row
    if user.user_id.startswith("usr_judge_") and not judge_login_enabled(db):
        return None, row
    # 不在每个请求上都写 last_seen_at。
    #
    # 登录校验是**每个**请求都要走的，把它变成一次写事务的代价是：异步任务的
    # 进度轮询（1.5 秒一次）与后台线程的进度写入互相抢写锁——PostgreSQL 上只是
    # 无谓的写放大，SQLite 上直接 `database is locked` 变成 500，前端轮询随之中断。
    # 5 分钟粒度足以表达「最近活跃」，也让读请求真的只读。
    now = now_utc()
    if row.last_seen_at is None or (now - row.last_seen_at).total_seconds() >= 300:
        row.last_seen_at = now
        db.commit()
    return user, row


def smtp_configured() -> bool:
    return bool(settings.smtp_host and settings.smtp_from and int(settings.smtp_port) > 0)


def auth_test_mode_enabled() -> bool:
    """Allow test credentials only in an explicitly local test environment."""

    environment = settings.app_env.strip().lower()
    return bool(
        settings.auth_test_mode
        and environment in {"development", "dev", "local", "test"}
        and not settings.production_auth_required
    )


def send_email(to_email: str, subject: str, body: str) -> bool:
    if not smtp_configured():
        raise EmailDeliveryError("not_configured", "邮件服务尚未配置，请配置 SMTP 后重试。")
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = to_email
    message["Subject"] = subject
    message.set_content(body)
    context = ssl.create_default_context()
    port = int(settings.smtp_port)
    client: smtplib.SMTP | smtplib.SMTP_SSL | None = None
    try:
        if port == 465:
            # QQ and other providers use implicit TLS on port 465. Calling
            # SMTP.starttls() on this port fails because the TLS handshake must
            # happen before the SMTP greeting.
            client = smtplib.SMTP_SSL(settings.smtp_host, port, timeout=15, context=context)
        else:
            if not settings.smtp_starttls:
                raise EmailDeliveryError("unencrypted_not_allowed", "SMTP 未启用加密连接，已拒绝发送授权凭据。")
            client = smtplib.SMTP(settings.smtp_host, port, timeout=15)
        with client as server:
            if port != 465:
                server.starttls(context=context)
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(message)
        return True
    except EmailDeliveryError:
        raise
    except smtplib.SMTPAuthenticationError as exc:
        logger.warning("SMTP authentication failed host=%s port=%s", settings.smtp_host, port)
        raise EmailDeliveryError("authentication_failed", "SMTP 认证失败，请检查发件邮箱和授权码。") from exc
    except ssl.SSLError as exc:
        logger.warning("SMTP TLS connection failed host=%s port=%s", settings.smtp_host, port)
        raise EmailDeliveryError("tls_failed", "SMTP TLS 连接失败，请检查端口和加密方式。") from exc
    except (socket.timeout, TimeoutError, ConnectionError) as exc:
        logger.warning("SMTP network connection failed host=%s port=%s", settings.smtp_host, port)
        raise EmailDeliveryError("connection_failed", "SMTP 网络连接失败，请检查服务器地址、端口和网络。") from exc
    except smtplib.SMTPRecipientsRefused as exc:
        logger.warning("SMTP recipient refused host=%s port=%s", settings.smtp_host, port)
        raise EmailDeliveryError("send_failed", "SMTP 拒绝了收件地址，邮件未发送。") from exc
    except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError) as exc:
        logger.warning("SMTP connection rejected host=%s port=%s", settings.smtp_host, port)
        raise EmailDeliveryError("connection_failed", "SMTP 服务器拒绝连接，请检查服务地址和端口。") from exc
    except (OSError, smtplib.SMTPException) as exc:
        logger.warning("SMTP delivery failed host=%s port=%s", settings.smtp_host, port)
        raise EmailDeliveryError("send_failed", "邮件发送失败，请稍后重试或联系管理员。") from exc


def setting_value(db: Session, key: str, default: str = "") -> str:
    row = db.get(SystemSetting, key)
    return row.setting_value if row is not None else default


def set_setting(db: Session, key: str, value: str) -> None:
    row = db.get(SystemSetting, key)
    if row is None:
        row = SystemSetting(setting_key=key, setting_value=value)
        db.add(row)
    else:
        row.setting_value = value
    db.commit()


def registration_enabled(db: Session) -> bool:
    value = setting_value(db, "registration_enabled", "true" if settings.registration_enabled else "false")
    return value.lower() in {"1", "true", "yes", "on"}


def judge_login_enabled(db: Session) -> bool:
    value = setting_value(db, "judge_login_enabled", "true" if settings.judge_login_enabled else "false")
    return value.lower() in {"1", "true", "yes", "on"}


def judge_login_name(db: Session) -> str:
    return setting_value(db, "judge_login_name", settings.judge_login_name).strip() or settings.judge_login_name


def new_judge_account(name: str, password: str) -> User:
    name = normalize_login_name(name)
    return User(
        user_id=f"usr_judge_{name[:16]}",
        email=name,
        password_hash=hash_password(password),
        display_name="评委体验",
        role="user",
        status="active",
        email_verified=True,
        terms_accepted_at=datetime.utcnow(),
        privacy_policy_version=settings.privacy_policy_version,
    )


def ensure_judge_account(db: Session) -> User | None:
    """只在首次初始化时使用服务端密码，不覆盖管理员设置的账号。"""
    if not judge_login_enabled(db):
        return None
    name = normalize_login_name(judge_login_name(db))
    existing = db.scalar(select(User).where(User.email == name))
    if existing is not None:
        return existing if existing.user_id.startswith("usr_judge_") else None
    if not settings.judge_login_password:
        return None
    user = new_judge_account(name, settings.judge_login_password)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def user_payload(user: User, *, is_dev_identity: bool = False) -> dict[str, Any]:
    return {"user_id": user.user_id, "email": user.email, "display_name": user.display_name, "role": user.role, "status": user.status, "email_verified": user.email_verified, "created_at": user.created_at, "is_dev_identity": is_dev_identity}
