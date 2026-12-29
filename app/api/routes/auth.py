from __future__ import annotations

import time
from collections import defaultdict, deque
from datetime import datetime
from uuid import uuid4

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.db_models import AuthSession, AuthToken, SystemSetting, UsageCounter, User
from app.core.security import get_current_user, require_admin
from app.schemas.v2 import (
    AdminInviteRequest,
    AdminJudgeConfigRequest,
    AdminRegistrationRequest,
    AdminUserStatusRequest,
    ChangePasswordRequest,
    LoginRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    ProfileUpdateRequest,
    RegisterRequest,
    VerifyEmailRequest,
)
from app.services.auth import (
    create_one_time_token,
    create_session,
    new_judge_account,
    hash_password,
    judge_login_enabled,
    judge_login_name,
    normalize_email,
    normalize_login_name,
    registration_enabled,
    revoke_session,
    revoke_user_sessions,
    send_email,
    setting_value,
    session_user,
    set_setting,
    smtp_configured,
    auth_test_mode_enabled,
    user_payload,
    validate_email,
    validate_password,
    verify_password,
    consume_one_time_token,
    EmailDeliveryError,
)
from app.services.quota import global_usage_snapshot, quota_snapshot


router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
_rate_windows: dict[str, deque[float]] = defaultdict(deque)


def _rate_limit(key: str, limit: int, window_seconds: int) -> None:
    now = time.monotonic()
    window = _rate_windows[key]
    while window and now - window[0] > window_seconds:
        window.popleft()
    if len(window) >= limit:
        raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试")
    window.append(now)


def _cookie_kwargs() -> dict[str, object]:
    return {"httponly": True, "secure": settings.cookie_secure, "samesite": settings.cookie_samesite, "path": "/"}


def _set_auth_cookies(response: Response, raw_session: str, csrf: str) -> None:
    response.set_cookie(settings.session_cookie_name, raw_session, max_age=settings.session_ttl_days * 86400, **_cookie_kwargs())
    response.set_cookie(settings.csrf_cookie_name, csrf, max_age=settings.session_ttl_days * 86400, httponly=False, secure=settings.cookie_secure, samesite=settings.cookie_samesite, path="/")


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(settings.session_cookie_name, path="/")
    response.delete_cookie(settings.csrf_cookie_name, path="/")


def _verification_delivery(db: Session, user: User) -> dict[str, object]:
    raw = create_one_time_token(db, user.user_id, "email_verification", 30)
    sent = False
    test_mode = auth_test_mode_enabled()
    delivery_error: str | None = None
    if smtp_configured():
        try:
            sent = bool(send_email(user.email or "", "WENYE AI 邮箱验证", f"你的邮箱验证码链接凭证为：{raw}\n有效期 30 分钟。"))
        except EmailDeliveryError as exc:
            delivery_error = exc.code
            if not test_mode:
                raise HTTPException(status_code=503, detail=exc.user_message, headers={"X-Email-Error": exc.code}) from exc
    elif not test_mode:
        raise HTTPException(status_code=503, detail="邮件服务尚未配置，未伪造发送成功；请配置 SMTP 后重试。", headers={"X-Email-Error": "not_configured"})
    if not sent and not test_mode:
        # Keep a defensive branch for test doubles or providers that return
        # False rather than raising EmailDeliveryError.
        raise HTTPException(status_code=503, detail="邮件发送失败，未伪造发送成功；请检查 SMTP 配置后重试。", headers={"X-Email-Error": delivery_error or "send_failed"})
    result: dict[str, object] = {"delivery_status": "sent" if sent else "test_only"}
    if delivery_error:
        result["delivery_error"] = delivery_error
    if test_mode:
        result["test_token"] = raw
    return result


@router.get("/config")
def auth_config(db: Session = Depends(get_db)) -> dict[str, object]:
    service_setting = setting_value(db, "model_service_enabled", "true")
    return {
        "registration_enabled": registration_enabled(db),
        "model_service_enabled": service_setting.lower() not in {"0", "false", "off", "disabled"},
        "auth_required": settings.production_auth_required,
        "terms_version": settings.terms_version,
        "privacy_policy_version": settings.privacy_policy_version,
        "smtp_configured": smtp_configured(),
        "judge_login_enabled": judge_login_enabled(db),
        "judge_login_name": judge_login_name(db),
    }


@router.get("/legal/terms")
def legal_terms() -> dict[str, str]:
    return {"document": "terms", "version": settings.terms_version, "title": "WENYE AI 用户协议", "status": "待项目负责人确认正式条款", "content": "本接口是用户协议的版本化技术入口。正式发布前请由项目负责人替换为经确认的法律文本。"}


@router.get("/legal/privacy")
def legal_privacy() -> dict[str, str]:
    return {"document": "privacy", "version": settings.privacy_policy_version, "title": "WENYE AI 隐私政策", "status": "待项目负责人确认正式条款", "content": "本接口是隐私政策的版本化技术入口。正式发布前请由项目负责人替换为经确认的法律文本。"}


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(request: RegisterRequest, client_request: Request, db: Session = Depends(get_db)) -> dict[str, object]:
    if not registration_enabled(db):
        raise HTTPException(status_code=403, detail="公开注册尚未开启")
    if not smtp_configured() and not auth_test_mode_enabled():
        raise HTTPException(status_code=503, detail="邮件服务尚未配置，暂不能注册；请配置 SMTP 后重试。")
    _rate_limit(f"register:{client_request.client.host if client_request.client else 'unknown'}", settings.registration_rate_limit_per_hour, 3600)
    if not request.accept_terms or request.privacy_policy_version != settings.privacy_policy_version:
        raise HTTPException(status_code=400, detail="请先确认当前版本的用户协议和隐私政策")
    try:
        email = validate_email(request.email)
        validate_password(request.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if db.scalar(select(User).where(User.email == email)) is not None:
        raise HTTPException(status_code=409, detail="该邮箱已注册")
    user = User(user_id=f"usr_{uuid4().hex[:16]}", email=email, password_hash=hash_password(request.password), display_name=request.display_name.strip(), role="user", status="active", email_verified=False, terms_accepted_at=datetime.utcnow(), privacy_policy_version=request.privacy_policy_version)
    db.add(user); db.commit(); db.refresh(user)
    delivery = _verification_delivery(db, user)
    return {"user": user_payload(user), "email_verified": False, **delivery}


@router.post("/verify-email")
def verify_email(request: VerifyEmailRequest, db: Session = Depends(get_db)) -> dict[str, object]:
    try:
        user = consume_one_time_token(db, request.token, "email_verification")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    user.email_verified = True; db.commit(); db.refresh(user)
    return {"user": user_payload(user), "message": "邮箱验证成功，请登录"}


@router.post("/resend-verification")
def resend_verification(request: PasswordResetRequest, client_request: Request, db: Session = Depends(get_db)) -> dict[str, object]:
    _rate_limit(f"resend:{client_request.client.host if client_request.client else 'unknown'}", 5, 3600)
    email = normalize_email(request.email); user = db.scalar(select(User).where(User.email == email))
    if user is None or user.email_verified:
        return {"message": "如果账号存在且尚未验证，验证邮件将发送。"}
    return _verification_delivery(db, user) | {"message": "验证邮件已处理"}


@router.post("/login")
def login(request: LoginRequest, client_request: Request, response: Response, db: Session = Depends(get_db), existing_session: str | None = Cookie(default=None, alias=settings.session_cookie_name)) -> dict[str, object]:
    raw_identifier = request.email.strip()
    _rate_limit(f"login:{client_request.client.host if client_request.client else 'unknown'}:{normalize_email(raw_identifier)}", settings.login_rate_limit_per_minute, 60)
    # 支持两种登录标识：含 @ 视为邮箱，否则视为管理员下发的登录名。
    if "@" in raw_identifier:
        user = db.scalar(select(User).where(User.email == normalize_email(raw_identifier)))
    else:
        user = db.scalar(select(User).where(User.email == normalize_login_name(raw_identifier)))
    if user is None or not verify_password(user.password_hash, request.password):
        raise HTTPException(status_code=401, detail="邮箱/账号名或密码错误")
    if user.user_id.startswith("usr_judge_") and not judge_login_enabled(db):
        raise HTTPException(status_code=403, detail="评委体验入口已关闭")
    if user.status != "active":
        raise HTTPException(status_code=403, detail="账号已被禁用")
    if not user.email_verified:
        raise HTTPException(status_code=403, detail="请先完成邮箱验证")
    revoke_session(db, existing_session)
    raw_session, csrf, _ = create_session(db, user)
    _set_auth_cookies(response, raw_session, csrf)
    return {"user": user_payload(user), "quota": quota_snapshot(db, user.user_id)}


@router.post("/logout")
def logout(response: Response, db: Session = Depends(get_db), session_cookie: str | None = Cookie(default=None, alias=settings.session_cookie_name)) -> dict[str, str]:
    revoke_session(db, session_cookie); _clear_auth_cookies(response); return {"message": "已退出登录"}


@router.get("/me")
def me(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    return {"user": user_payload(user, is_dev_identity=bool(getattr(request.state, "is_dev_identity", False))), "quota": quota_snapshot(db, user.user_id)}


@router.patch("/profile")
def update_profile(request: ProfileUpdateRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    user.display_name = request.display_name.strip(); db.commit(); db.refresh(user); return {"user": user_payload(user)}


@router.post("/change-password")
def change_password(request: ChangePasswordRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db), session_cookie: str | None = Cookie(default=None, alias=settings.session_cookie_name)) -> dict[str, str]:
    if not verify_password(user.password_hash, request.current_password): raise HTTPException(status_code=400, detail="当前密码错误")
    try: user.password_hash = hash_password(request.new_password)
    except ValueError as exc: raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit(); revoke_user_sessions(db, user.user_id)
    return {"message": "密码已修改，请重新登录"}


@router.post("/request-password-reset")
def request_password_reset(request: PasswordResetRequest, client_request: Request, db: Session = Depends(get_db)) -> dict[str, object]:
    _rate_limit(f"reset:{client_request.client.host if client_request.client else 'unknown'}", 5, 3600)
    if not smtp_configured() and not auth_test_mode_enabled():
        raise HTTPException(status_code=503, detail="邮件服务尚未配置，未伪造发送成功；请配置 SMTP 后重试。")
    user = db.scalar(select(User).where(User.email == normalize_email(request.email)))
    result: dict[str, object] = {"message": "如果该邮箱对应账号，重置凭证将发送。"}
    if user:
        raw = create_one_time_token(db, user.user_id, "password_reset", 30)
        sent = False
        delivery_error: str | None = None
        try:
            sent = smtp_configured() and bool(send_email(user.email or "", "WENYE AI 密码重置", f"你的密码重置凭证为：{raw}\n有效期 30 分钟。"))
        except EmailDeliveryError as exc:
            delivery_error = exc.code
            if not auth_test_mode_enabled():
                raise HTTPException(status_code=503, detail=exc.user_message, headers={"X-Email-Error": exc.code}) from exc
        if not sent and not auth_test_mode_enabled():
            raise HTTPException(status_code=503, detail="邮件发送失败，未伪造发送成功；请检查 SMTP 配置后重试。", headers={"X-Email-Error": delivery_error or "send_failed"})
        result["delivery_status"] = "sent" if sent else "not_configured"
        if delivery_error:
            result["delivery_error"] = delivery_error
        if auth_test_mode_enabled(): result["test_token"] = raw
    return result


@router.post("/reset-password")
def reset_password(request: PasswordResetConfirmRequest, db: Session = Depends(get_db)) -> dict[str, str]:
    try: user = consume_one_time_token(db, request.token, "password_reset"); user.password_hash = hash_password(request.new_password); db.commit(); revoke_user_sessions(db, user.user_id)
    except ValueError as exc: raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"message": "密码已重置，请重新登录"}


@router.post("/deletion-request")
def deletion_request(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, str]:
    user.deletion_requested_at = datetime.utcnow(); db.commit(); return {"message": "账号注销申请已记录，管理员将按流程处理"}


@router.get("/admin/users")
def admin_users(user: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, object]:
    rows = db.scalars(select(User).order_by(User.created_at.desc())).all()
    return {"users": [user_payload(row) for row in rows]}


@router.patch("/admin/users/{user_id}/status")
def admin_user_status(user_id: str, request: AdminUserStatusRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, object]:
    target = db.get(User, user_id)
    if target is None: raise HTTPException(status_code=404, detail="用户不存在")
    if target.user_id == admin.user_id and request.status == "disabled": raise HTTPException(status_code=400, detail="不能禁用当前管理员账号")
    target.status = request.status; db.commit()
    if request.status == "disabled": revoke_user_sessions(db, target.user_id)
    return {"user": user_payload(target)}


@router.patch("/admin/registration")
def admin_registration(request: AdminRegistrationRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, object]:
    set_setting(db, "registration_enabled", "true" if request.enabled else "false")
    return {"registration_enabled": request.enabled}


@router.post("/admin/invite", status_code=status.HTTP_201_CREATED)
def admin_invite(request: AdminInviteRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, object]:
    """管理员为评委生成免邮箱激活账号：登录名 + 初始密码，无需验证邮件即可登录。"""
    try:
        login_name = normalize_login_name(request.login_name)
        validate_password(request.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if db.scalar(select(User).where(User.email == login_name)) is not None:
        raise HTTPException(status_code=409, detail="该登录名已被占用")
    user = User(
        user_id=f"usr_{uuid4().hex[:16]}",
        email=login_name,
        password_hash=hash_password(request.password),
        display_name=request.display_name.strip() or "评委",
        role="user",
        status="active",
        email_verified=True,
        terms_accepted_at=datetime.utcnow(),
        privacy_policy_version=settings.privacy_policy_version,
    )
    db.add(user); db.commit(); db.refresh(user)
    return {"user": user_payload(user), "message": "评委账号已创建，可直接用登录名和密码登录", "login_name": login_name}


@router.patch("/admin/judge-config")
def admin_judge_config(request: AdminJudgeConfigRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, object]:
    """管理员关闭/开启评委体验入口，或更换体验账号登录名与密码。"""
    old_name = judge_login_name(db).casefold()
    row = db.scalar(select(User).where(User.email == old_name))
    if row is not None and not row.user_id.startswith("usr_judge_"):
        row = None
    try:
        new_name = normalize_login_name(request.login_name or old_name)
        if request.login_name or request.password or request.enabled:
            owner = db.scalar(select(User).where(User.email == new_name))
            if owner is not None and owner is not row:
                raise HTTPException(status_code=409, detail="该登录名已被占用")
        if row is None and (request.password or request.enabled):
            password = request.password or settings.judge_login_password
            if not password:
                raise HTTPException(status_code=400, detail="首次开启体验入口前请先设置密码")
            row = new_judge_account(new_name, password)
            db.add(row)
        elif row is not None:
            if request.password:
                row.password_hash = hash_password(request.password)
            row.email = new_name
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 将账号、设置和会话变更一起提交。旧版明文配置不再参与认证。
    if request.enabled is not None:
        db.merge(SystemSetting(setting_key="judge_login_enabled", setting_value="true" if request.enabled else "false"))
    if request.login_name:
        db.merge(SystemSetting(setting_key="judge_login_name", setting_value=new_name))
    legacy = db.get(SystemSetting, "judge_login_password")
    if legacy is not None:
        db.delete(legacy)
    if row is not None and (request.password or request.enabled is False):
        revoke_user_sessions(db, row.user_id)
    else:
        db.commit()
    return {"judge_login_enabled": judge_login_enabled(db), "judge_login_name": judge_login_name(db)}


@router.get("/admin/usage")
def admin_usage(admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, object]:
    rows = db.execute(select(UsageCounter.usage_date, UsageCounter.quota_type, func.sum(UsageCounter.count), func.sum(UsageCounter.token_count)).group_by(UsageCounter.usage_date, UsageCounter.quota_type).order_by(UsageCounter.usage_date.desc())).all()
    return {"usage": [{"usage_date": row[0], "quota_type": row[1], "count": int(row[2] or 0), "token_count": int(row[3] or 0)} for row in rows], "global": global_usage_snapshot(db)}


@router.patch("/admin/model-service")
def admin_model_service(request: AdminRegistrationRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, bool]:
    set_setting(db, "model_service_enabled", "true" if request.enabled else "false")
    return {"model_service_enabled": request.enabled}
