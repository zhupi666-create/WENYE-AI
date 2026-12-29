"""ASR 任务编排：预算闸门 → 授权闸门 → 派生物 → 提交 → 轮询 → 落稿。

三条硬约束：

1. **云处理授权**：提交前查 ``SourcePolicy.allow_cloud``，没有授权就不出域，
   不因为「用户点了识别按钮」就默认同意。
2. **费用保护**：本地台账按月累计识别时长，超过核定额度就停下并把任务留在
   待授权状态；``ALLOW_POSTPAID=false`` 时绝不自动转后付费。
3. **不阻塞 Worker**：一次轮询只查一次，未完成就延迟重入（Celery countdown
   或本地定时器），供应商等待期间不占着 Worker 睡眠。

所有状态都落在 ``tasks`` 与 ``asr_jobs`` 两张表里，进程重启后仍可继续查询。
"""

from __future__ import annotations

import logging
import math
import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import AsrJob, Project, Source, SourceVersion, Task
from app.core.storage import resolve_storage_path
from app.integrations.asr import AsrError, get_provider
from app.modules.media.service import (
    MediaError,
    audio_derivative,
    category_for,
    issue_media_token,
    project_summary,
    public_base_url,
)
from app.modules.s0_shared.materials import PURPOSE_CLOUD, policies_for_sources
from app.modules.transcription.service import KIND_RAW, create_transcript

logger = logging.getLogger(__name__)

TERMINAL_JOB_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"}


class AsrTaskError(RuntimeError):
    """任务层可分类错误；``code`` 直接写入 Task.error_code。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _month_start(now: datetime | None = None) -> datetime:
    current = now or datetime.utcnow()
    return datetime(current.year, current.month, 1)


def monthly_used_minutes(db: Session, *, now: datetime | None = None) -> float:
    """本月已提交的识别时长（分钟）。

    失败任务也计入：供应商可能已经计费，本地台账宁可高估不可低估。
    """

    total_ms = db.scalar(
        select(func.coalesce(func.sum(AsrJob.duration_ms), 0)).where(
            AsrJob.created_at >= _month_start(now)
        )
    )
    return round(float(total_ms or 0) / 60000, 2)


def budget_snapshot(db: Session, *, duration_ms: int) -> dict[str, Any]:
    """提交前的费用快照，直接返回给前端做「额度是否够」的提示。"""

    cap = int(settings.tencent_asr_monthly_minute_cap or 0)
    used = monthly_used_minutes(db)
    minutes = max(1, math.ceil(max(duration_ms, 0) / 60000))
    free_only = bool(settings.tencent_asr_free_tier_only)
    allow_postpaid = bool(settings.tencent_asr_allow_postpaid)
    remaining = max(0.0, cap - used) if cap else 0.0

    reason = ""
    if cap <= 0:
        reason = "ASR_BUDGET_NOT_CONFIGURED"
    elif used + minutes > cap:
        reason = "ASR_FREE_TIER_EXHAUSTED" if free_only and not allow_postpaid else "ASR_BUDGET_EXCEEDED"

    return {
        "monthly_minute_cap": cap,
        "used_minutes": used,
        "remaining_minutes": remaining,
        "estimated_minutes": minutes,
        "free_tier_only": free_only,
        "allow_postpaid": allow_postpaid,
        "within_budget": not reason,
        "blocked_reason": reason,
    }


def estimate(db: Session, *, source_version_id: str) -> dict[str, Any]:
    """前端「识别」按钮前的预检：授权、引擎、时长、额度一次说清。"""

    version = db.get(SourceVersion, source_version_id)
    if version is None:
        raise AsrTaskError("SOURCE_VERSION_NOT_FOUND", "资料版本不存在")
    source = db.get(Source, version.source_id)
    if source is None:
        raise AsrTaskError("SOURCE_NOT_FOUND", "资料不存在")
    policy = policies_for_sources(db, [source.source_id])[0]
    meta = dict((version.metadata_json or {}).get("media") or {})
    duration_ms = int(meta.get("duration_ms") or 0)
    category = meta.get("category") or category_for(version.file_name, source.source_type)
    budget = budget_snapshot(db, duration_ms=duration_ms)
    return {
        "source_version_id": source_version_id,
        "source_id": source.source_id,
        "title": source.title,
        "media_category": category,
        "supported": category in {"audio", "video"},
        "duration_ms": duration_ms,
        "engine": settings.tencent_asr_engine,
        "provider": settings.asr_provider,
        "asr_enabled": bool(settings.asr_enabled) or settings.asr_provider == "mock",
        "allow_cloud": policy.allow_cloud,
        "allow_llm": policy.allow_llm,
        "consent_status": policy.consent_status,
        "budget": budget,
        "speaker_diarization": bool(settings.tencent_asr_speaker_diarization),
        "public_base_configured": bool(public_base_url()),
    }


def _project_of(db: Session, task: Task) -> Project:
    project = db.get(Project, task.project_id) if task.project_id else None
    if project is None or project.owner_user_id != task.owner_user_id or project.status == "deleted":
        raise AsrTaskError("PROJECT_FORBIDDEN", "任务所属项目不存在或无权访问")
    return project


def _source_of(db: Session, version: SourceVersion) -> Source:
    source = db.get(Source, version.source_id)
    if source is None:
        raise AsrTaskError("SOURCE_NOT_FOUND", "资料不存在")
    if source.deleted_at is not None:
        raise AsrTaskError("SOURCE_DELETED", "资料已删除，识别任务不再继续")
    return source


def submit(db: Session, task: Task) -> str:
    """执行一次提交；返回 ``DEFERRED`` 由上层保留 RUNNING 状态。"""

    from app.tasks.dispatcher import DEFERRED

    project = _project_of(db, task)
    payload = dict(task.request_payload or {})
    version = db.get(SourceVersion, payload.get("source_version_id", ""))
    if version is None:
        raise AsrTaskError("SOURCE_VERSION_NOT_FOUND", "资料版本不存在")
    source = _source_of(db, version)
    if source.project_id != project.project_id:
        raise AsrTaskError("SOURCE_CROSS_PROJECT", "资料不属于任务所在项目")

    meta = dict((version.metadata_json or {}).get("media") or {})
    category = meta.get("category") or category_for(version.file_name, source.source_type)
    if category not in {"audio", "video"}:
        raise AsrTaskError("ASR_UNSUPPORTED_MEDIA", "只有音频或视频资料可以转写")

    policy = policies_for_sources(db, [source.source_id])[0]
    if not policy.allows(PURPOSE_CLOUD):
        raise AsrTaskError(
            "ASR_CLOUD_NOT_AUTHORIZED",
            "该录音未授权出域识别。请先在资料授权中确认「允许云端处理」，再发起转写",
        )

    duration_ms = int(meta.get("duration_ms") or 0)
    if duration_ms and duration_ms > settings.media_max_duration_seconds * 1000:
        raise AsrTaskError(
            "ASR_TOO_LONG",
            f"媒体时长超过 {settings.media_max_duration_seconds // 60} 分钟上限",
        )

    budget = budget_snapshot(db, duration_ms=duration_ms)
    if not budget["within_budget"]:
        message = {
            "ASR_BUDGET_NOT_CONFIGURED": "本月识别额度尚未核定（TENCENT_ASR_MONTHLY_MINUTE_CAP=0），请管理员核定后再提交",
            "ASR_FREE_TIER_EXHAUSTED": "免费额度不足，且后付费处于关闭状态；任务已停在待授权状态，不会产生计划外费用",
        }.get(budget["blocked_reason"], "本月识别预算不足，任务未提交")
        raise AsrTaskError(budget["blocked_reason"], message)

    try:
        asset = audio_derivative(db, source, version)
    except MediaError as exc:
        raise AsrTaskError(exc.code, exc.message) from exc
    if asset is None:
        raise AsrTaskError("ASR_AUDIO_MISSING", "该资料没有可识别的音轨")

    provider = get_provider()
    job = AsrJob(
        asr_job_id=f"asr_{uuid4().hex[:12]}",
        task_id=task.task_id,
        project_id=project.project_id,
        source_version_id=version.source_version_id,
        media_asset_id=asset.media_asset_id,
        provider=provider.name,
        engine=settings.tencent_asr_engine,
        status="QUEUED",
        duration_ms=duration_ms or int(asset.duration_ms or 0),
        budget_snapshot=budget,
        request_payload={
            "engine": settings.tencent_asr_engine,
            "source_version_id": version.source_version_id,
            "speaker_diarization": bool(settings.tencent_asr_speaker_diarization),
        },
    )
    db.add(job)
    db.flush()

    # ---- 提交路径选择 ------------------------------------------------ #
    # 直传（SourceType=1）不要求腾讯云能访问我们的服务器，因此本机就能跑通
    # 真实识别；只有超过直传上限的长录音才需要公网 HTTPS 回源。
    inline_limit = int(settings.asr_inline_max_bytes or 0)
    asset_size = int(asset.size_bytes or 0)
    inline_bytes: bytes | None = None
    submit_mode = "url"
    if provider.name != "mock" and inline_limit > 0 and 0 < asset_size <= inline_limit:
        try:
            inline_bytes = resolve_storage_path(asset.storage_key).read_bytes()
        except OSError as exc:
            raise AsrTaskError("ASR_AUDIO_UNREADABLE", f"派生音频读取失败：{exc}") from exc
        if len(inline_bytes) <= inline_limit:
            submit_mode = "inline"
        else:
            inline_bytes = None

    provider_task_id = ""
    if submit_mode == "inline":
        job.request_payload = {
            **job.request_payload,
            "submit_mode": "inline",
            "inline_bytes": len(inline_bytes or b""),
            "media_asset_id": asset.media_asset_id,
        }
        try:
            provider_task_id = provider.submit_task(
                media_data=inline_bytes,
                engine=job.engine,
                speaker_diarization=bool(settings.tencent_asr_speaker_diarization),
                callback_url="",
            )
        except AsrError as exc:
            db.rollback()
            raise AsrTaskError(exc.code, exc.message) from exc
        # 直传没有回源链接，也就不签发 token：少一个可泄露的凭据。
        job.token_jti = None
        job.token_expires_at = None
    else:
        base = public_base_url()
        if provider.name != "mock" and not base:
            db.rollback()
            raise AsrTaskError(
                "ASR_PUBLIC_BASE_MISSING",
                "音频超过直传上限且未配置公网回源地址（ASR_PUBLIC_BASE_URL），腾讯云无法下载；请先完成 HTTPS 公网接入",
            )

        token = issue_media_token(
            asset_id=asset.media_asset_id,
            job_id=job.asr_job_id,
            project_id=project.project_id,
        )
        media_url = (
            f"{base}/api/v1/public/media/{token.token}"
            if base
            else f"mock://media/{token.token}"
        )
        job.token_jti = token.jti
        job.token_expires_at = token.expires_at
        job.request_payload = {
            **job.request_payload,
            "submit_mode": "url",
            "media_asset_id": asset.media_asset_id,
            "media_bytes": asset.size_bytes,
            "token_ttl_seconds": settings.asr_signed_url_ttl_seconds,
        }
        try:
            provider_task_id = provider.submit_task(
                media_url=media_url,
                engine=job.engine,
                speaker_diarization=bool(settings.tencent_asr_speaker_diarization),
                callback_url="",
            )
        except AsrError as exc:
            db.rollback()
            raise AsrTaskError(exc.code, exc.message) from exc

    job.provider_task_id = provider_task_id
    job.status = "SUBMITTED"
    job.submitted_at = datetime.utcnow()
    task.status = "RUNNING"
    task.phase = "waiting_provider"
    task.progress = 35
    task.attempt_count = (task.attempt_count or 0) + 1
    db.commit()

    if settings.asr_auto_poll_enabled:
        schedule_poll(task.task_id, settings.asr_poll_interval_seconds)
    return DEFERRED


def latest_job(db: Session, task_id: str) -> AsrJob | None:
    return db.scalar(
        select(AsrJob).where(AsrJob.task_id == task_id).order_by(AsrJob.created_at.desc())
    )


def _revoke(job: AsrJob) -> None:
    """任务结束即让临时链接失效：不保留可复用的下载凭据。"""

    job.token_expires_at = datetime.utcnow() - timedelta(seconds=1)
    job.token_jti = None


def poll(db: Session, task: Task) -> str:
    """查询一次供应商状态；未完成则延迟重入，不在 Worker 里睡眠。"""

    from app.tasks.dispatcher import DEFERRED

    job = latest_job(db, task.task_id)
    if job is None:
        raise AsrTaskError("ASR_JOB_MISSING", "找不到该任务的识别作业")
    if job.status in TERMINAL_JOB_STATUSES:
        return DEFERRED
    if task.status == "CANCELLED":
        job.status = "CANCELLED"
        _revoke(job)
        db.commit()
        return DEFERRED
    if not job.provider_task_id:
        raise AsrTaskError("ASR_NOT_SUBMITTED", "识别作业尚未提交成功")

    provider = get_provider()
    try:
        result = provider.describe_task(job.provider_task_id)
    except AsrError as exc:
        job.error_code = exc.code
        job.error_message = exc.message
        db.commit()
        raise AsrTaskError(exc.code, exc.message) from exc

    job.poll_count = (job.poll_count or 0) + 1

    if result.status == "processing":
        if job.poll_count > settings.asr_max_polls:
            job.status = "FAILED"
            job.error_code = "ASR_TIMEOUT"
            job.error_message = (
                f"轮询 {job.poll_count} 次仍未完成；供应商结果通常在 24 小时内可取回，请稍后重试"
            )
            _revoke(job)
            task.status = "FAILED"
            task.error_code = "ASR_TIMEOUT"
            task.error_message = job.error_message
            task.phase = "failed"
            db.commit()
            return DEFERRED
        job.status = "PROCESSING"
        job.next_poll_at = datetime.utcnow() + timedelta(seconds=settings.asr_poll_interval_seconds)
        task.status = "RUNNING"
        task.phase = "waiting_provider"
        task.progress = min(90, 35 + job.poll_count * 2)
        db.commit()
        if settings.asr_auto_poll_enabled:
            schedule_poll(task.task_id, settings.asr_poll_interval_seconds)
        return DEFERRED

    if result.status == "failed":
        job.status = "FAILED"
        job.error_code = result.error_code or "ASR_TASK_FAILED"
        job.error_message = result.error_message or "供应商识别失败"
        _revoke(job)
        db.commit()
        raise AsrTaskError(job.error_code, job.error_message)

    payload = result.raw or {}
    transcript = create_transcript(
        db,
        project_id=job.project_id,
        source_version_id=job.source_version_id,
        segments=[item.as_dict() for item in result.segments],
        kind=KIND_RAW,
        provider=job.provider,
        provider_task_ref=job.provider_task_id,
        engine_model=job.engine,
        language="zh",
        duration_ms=result.duration_ms or job.duration_ms,
        created_by=task.owner_user_id,
        review_status="PENDING_REVIEW",
    )
    # 原始响应单独留档：规范化会丢字段，而「当时到底返回了什么」必须可回看。
    transcript.review_note = ""
    job.transcript_id = transcript.transcript_id
    job.status = "SUCCEEDED"
    job.completed_at = datetime.utcnow()
    _revoke(job)
    job.request_payload = {
        **(job.request_payload or {}),
        "provider_result_keys": sorted(payload.get("Response", {}).get("Data", {}).keys())
        if isinstance(payload.get("Response"), dict)
        else [],
    }
    task.status = "SUCCEEDED"
    task.phase = "completed"
    task.progress = 100
    task.result_id = transcript.transcript_id
    db.commit()
    return DEFERRED


def schedule_poll(task_id: str, delay_seconds: int) -> None:
    """延迟重入一次轮询：Celery 用 countdown，本地用守护定时器。"""

    delay = max(1, int(delay_seconds))
    if settings.task_execution_mode == "celery":
        try:
            from app.tasks.celery_app import poll_asr_celery

            poll_asr_celery.apply_async(args=[task_id], countdown=delay)
            return
        except Exception:  # noqa: BLE001 - 队列不可用时退化为本地定时器
            logger.warning("celery poll scheduling failed, falling back to timer", exc_info=True)

    def runner() -> None:
        from app.core.database import SessionLocal
        from app.tasks.media import poll_asr_task

        poll_asr_task(task_id, session_factory=SessionLocal)

    timer = threading.Timer(delay, runner)
    timer.daemon = True
    timer.start()


def cancel_job(db: Session, task: Task) -> None:
    job = latest_job(db, task.task_id)
    if job is None:
        return
    if job.status not in TERMINAL_JOB_STATUSES:
        job.status = "CANCELLED"
        job.error_code = "USER_CANCELLED"
        _revoke(job)
        db.commit()


def retry(db: Session, task: Task) -> str:
    """失败重试：新建一次提交，保留旧作业记录以便区分失败原因。

    只有 ``FAILED`` / ``EXPIRED`` 的作业可以重试；对仍在等待供应商的任务重复
    提交会在云端产生第二份计费，那是重复下单，不是重试。重新提交失败时把任务
    落回 ``FAILED``，而不是留一个「看起来还在跑」的 ``QUEUED`` 让前端误判。
    """

    job = latest_job(db, task.task_id)
    if job is not None and job.status not in {"FAILED", "EXPIRED"}:
        raise AsrTaskError("ASR_RETRY_INVALID", "只有失败的识别任务可以重试")
    task.status = "QUEUED"
    task.phase = "queued"
    task.progress = 0
    task.error_code = None
    task.error_message = None
    db.commit()
    try:
        return submit(db, task)
    except AsrTaskError as exc:
        task.status = "FAILED"
        task.phase = "failed"
        task.error_code = exc.code
        task.error_message = exc.message
        db.commit()
        raise


def task_payload(db: Session, task: Task) -> dict[str, Any]:
    """任务详情里的 ASR 附加信息，前端据此显示额度与轮询进度。"""

    job = latest_job(db, task.task_id)
    if job is None:
        return {}
    return {
        "asr_job_id": job.asr_job_id,
        "provider": job.provider,
        # 直传 / 回源：前端要能说清「这份音频是怎么送出去的」。
        "submit_mode": str((job.request_payload or {}).get("submit_mode") or ""),
        "engine": job.engine,
        "status": job.status,
        "provider_task_id": _mask(job.provider_task_id),
        "poll_count": job.poll_count,
        "duration_ms": job.duration_ms,
        "transcript_id": job.transcript_id,
        "budget": job.budget_snapshot,
        "error_code": job.error_code,
        "error_message": job.error_message,
    }


def _mask(value: str | None) -> str:
    """供应商任务号不是秘密，但也没必要整段回显给前端。"""

    if not value:
        return ""
    text = str(value)
    return text if len(text) <= 6 else f"{text[:4]}…{text[-2:]}"


def quota_view(db: Session, project_id: str) -> dict[str, Any]:
    summary = project_summary(db, project_id)
    summary["asr_budget"] = budget_snapshot(db, duration_ms=0)
    summary["asr"] = {
        "enabled": bool(settings.asr_enabled) or settings.asr_provider == "mock",
        "provider": settings.asr_provider,
        "engine": settings.tencent_asr_engine,
        "free_tier_only": settings.tencent_asr_free_tier_only,
        "allow_postpaid": settings.tencent_asr_allow_postpaid,
        "signed_url_ttl_seconds": settings.asr_signed_url_ttl_seconds,
        "public_base_configured": bool(public_base_url()),
    }
    return summary
