from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import GlobalUsageCounter, Source, SourceVersion, SystemSetting, UsageCounter, User


LIMITS = {
    "ai_request": "daily_ai_request_limit",
    "deep_analysis": "daily_deep_analysis_limit",
    "report_generation": "daily_report_limit",
}
ADMIN_LIMITS = {
    "ai_request": "admin_daily_ai_request_limit",
    "deep_analysis": "admin_daily_deep_analysis_limit",
    "report_generation": "admin_daily_report_limit",
}


def quota_limit(db: Session, user_id: str, quota_type: str) -> int | None:
    """返回该用户当日次数上限；None 表示不设单日次数上限（管理员配置为 0）。"""
    if quota_type not in LIMITS:
        raise ValueError(f"未知额度类型：{quota_type}")
    user = db.get(User, user_id)
    if user is not None and user.role == "admin":
        raw = int(getattr(settings, ADMIN_LIMITS[quota_type]))
        return raw if raw > 0 else None
    return int(getattr(settings, LIMITS[quota_type]))


def _today() -> str:
    return date.today().isoformat()


def reserve_quota(db: Session, user_id: str, quota_type: str, amount: int = 1) -> UsageCounter:
    if quota_type not in LIMITS:
        raise ValueError(f"未知额度类型：{quota_type}")
    # The legacy local development identity is intentionally non-persistent.
    # It is unavailable whenever production authentication is required, while
    # keeping the existing single-user regression suite and local smoke tests
    # from consuming a real account's daily budget across runs.
    if not settings.production_auth_required and user_id == settings.default_user_id:
        return UsageCounter(user_id=user_id, usage_date=_today(), quota_type=quota_type, count=0, token_count=0)
    limit = quota_limit(db, user_id, quota_type)
    for attempt in range(3):
        try:
            if setting_value := db.get(SystemSetting, "model_service_enabled"):
                if str(setting_value.setting_value).lower() in {"0", "false", "off", "disabled"}:
                    raise HTTPException(status_code=503, detail="模型服务已由管理员暂停")
            row = db.scalar(select(UsageCounter).where(UsageCounter.user_id == user_id, UsageCounter.usage_date == _today(), UsageCounter.quota_type == quota_type).with_for_update())
            if row is None:
                row = UsageCounter(usage_id=f"use_{uuid4().hex[:16]}", user_id=user_id, usage_date=_today(), quota_type=quota_type, count=0, token_count=0)
                db.add(row)
                db.flush()
            if limit is not None and row.count + amount > limit:
                db.rollback()
                raise HTTPException(status_code=429, detail=f"今日{quota_type}额度已用尽（上限 {limit} 次）")
            global_row = db.scalar(select(GlobalUsageCounter).where(GlobalUsageCounter.usage_date == _today()).with_for_update())
            if global_row is None:
                global_row = GlobalUsageCounter(usage_date=_today(), call_count=0, token_count=0)
                db.add(global_row)
                db.flush()
            if global_row.call_count + amount > settings.daily_global_model_call_limit:
                db.rollback()
                raise HTTPException(status_code=429, detail=f"系统今日模型调用预算已用尽（上限 {settings.daily_global_model_call_limit} 次）")
            if global_row.token_count + amount * settings.llm_max_tokens > settings.daily_global_token_budget:
                db.rollback()
                raise HTTPException(status_code=429, detail="系统今日 Token 预算不足，请明日再试或联系管理员")
            row.count += amount
            global_row.call_count += amount
            db.commit()
            db.refresh(row)
            return row
        except IntegrityError:
            # Two first-use requests can race on the unique user/date/type key.
            # Roll back and retry so only one committed counter increment wins.
            db.rollback()
            if attempt == 2:
                raise HTTPException(status_code=503, detail="额度锁定繁忙，请稍后重试") from None
    raise HTTPException(status_code=503, detail="额度锁定繁忙，请稍后重试")


def record_tokens(db: Session, user_id: str, quota_type: str, token_count: int) -> None:
    if not settings.production_auth_required and user_id == settings.default_user_id:
        return
    actual = max(0, int(token_count))
    for attempt in range(3):
        try:
            row = db.scalar(select(UsageCounter).where(UsageCounter.user_id == user_id, UsageCounter.usage_date == _today(), UsageCounter.quota_type == quota_type).with_for_update())
            if row is None:
                row = UsageCounter(usage_id=f"use_{uuid4().hex[:16]}", user_id=user_id, usage_date=_today(), quota_type=quota_type, count=0, token_count=0)
                db.add(row)
                db.flush()
            row.token_count += actual
            global_row = db.scalar(select(GlobalUsageCounter).where(GlobalUsageCounter.usage_date == _today()).with_for_update())
            if global_row is None:
                global_row = GlobalUsageCounter(usage_date=_today(), call_count=0, token_count=0)
                db.add(global_row)
                db.flush()
            global_row.token_count += actual
            db.commit()
            return
        except IntegrityError:
            db.rollback()
            if attempt == 2:
                raise


def quota_snapshot(db: Session, user_id: str) -> dict[str, Any]:
    rows = db.scalars(select(UsageCounter).where(UsageCounter.user_id == user_id, UsageCounter.usage_date == _today())).all()
    used = {row.quota_type: row.count for row in rows}
    return {
        "date": _today(),
        "ai_request": {"used": used.get("ai_request", 0), "limit": quota_limit(db, user_id, "ai_request")},
        "deep_analysis": {"used": used.get("deep_analysis", 0), "limit": quota_limit(db, user_id, "deep_analysis")},
        "report_generation": {"used": used.get("report_generation", 0), "limit": quota_limit(db, user_id, "report_generation")},
        "storage": storage_snapshot(db, user_id),
    }


def global_usage_snapshot(db: Session) -> dict[str, Any]:
    row = db.get(GlobalUsageCounter, _today())
    return {
        "date": _today(),
        "call_count": int(row.call_count if row else 0),
        "call_limit": settings.daily_global_model_call_limit,
        "token_count": int(row.token_count if row else 0),
        "token_budget": settings.daily_global_token_budget,
    }


def storage_bytes(db: Session, user_id: str) -> int:
    rows = db.execute(select(SourceVersion.storage_key).join(Source, Source.source_id == SourceVersion.source_id).where(Source.owner_user_id == user_id, Source.deleted_at.is_(None))).all()
    total = 0
    for (path,) in rows:
        try: total += Path(path).stat().st_size
        except (OSError, ValueError): continue
    return total


def storage_snapshot(db: Session, user_id: str) -> dict[str, Any]:
    used = storage_bytes(db, user_id); limit = settings.user_storage_limit_mb * 1024 * 1024
    return {"used_bytes": used, "limit_bytes": limit, "used_mb": round(used / 1024 / 1024, 2), "limit_mb": settings.user_storage_limit_mb}


def check_storage(db: Session, user_id: str, additional_bytes: int) -> None:
    limit = settings.user_storage_limit_mb * 1024 * 1024
    if storage_bytes(db, user_id) + additional_bytes > limit:
        raise HTTPException(status_code=413, detail=f"已超过个人存储上限 {settings.user_storage_limit_mb} MB")
