"""媒体与转写任务的执行边界。

``media_probe`` / ``media_preprocess`` 是本地重任务（ffmpeg），``asr_transcription``
是异步外部任务（提交后靠轮询推进）。三者的状态都写回 ``tasks`` 表，前端只需要
轮询 ``GET /tasks/{id}``，不需要知道背后是 ffmpeg 还是腾讯云。
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import Project, Source, SourceVersion, Task
from app.modules.media.service import MediaError, audio_derivative, probe_version
from app.modules.transcription import asr_tasks

logger = logging.getLogger(__name__)


def _version_and_source(db: Session, task: Task) -> tuple[SourceVersion, Source]:
    version_id = (task.input_versions or [""])[0]
    version = db.get(SourceVersion, version_id) if version_id else None
    if version is None:
        raise asr_tasks.AsrTaskError("SOURCE_VERSION_NOT_FOUND", "资料版本不存在")
    source = db.get(Source, version.source_id)
    if source is None:
        raise asr_tasks.AsrTaskError("SOURCE_NOT_FOUND", "资料不存在")
    if source.deleted_at is not None:
        raise asr_tasks.AsrTaskError("SOURCE_DELETED", "资料已删除，任务不再执行")
    project = db.get(Project, task.project_id) if task.project_id else None
    if project is None or project.owner_user_id != task.owner_user_id:
        raise asr_tasks.AsrTaskError("PROJECT_FORBIDDEN", "任务所属项目不存在或无权访问")
    if source.project_id != project.project_id:
        raise asr_tasks.AsrTaskError("SOURCE_CROSS_PROJECT", "资料不属于任务所在项目")
    return version, source


def execute_media_task(db: Session, task: Task) -> object:
    """执行一个媒体任务；返回 ``DEFERRED`` 表示交给轮询继续。"""

    from app.tasks.dispatcher import DEFERRED

    task.status = "RUNNING"
    task.attempt_count = (task.attempt_count or 0) + 1
    db.commit()

    if task.task_type == "media_probe":
        version, source = _version_and_source(db, task)
        task.phase = "probing"
        task.progress = 20
        db.commit()
        try:
            result = probe_version(db, version, source)
        except MediaError as exc:
            task.status = "FAILED"
            task.error_code = exc.code
            task.error_message = exc.message
            task.phase = "failed"
            db.commit()
            return version.source_version_id
        task.status = "SUCCEEDED"
        task.phase = "completed"
        task.progress = 100
        task.result_id = version.source_version_id
        db.commit()
        return version.source_version_id

    if task.task_type == "media_preprocess":
        version, source = _version_and_source(db, task)
        task.phase = "extracting_audio"
        task.progress = 30
        db.commit()
        try:
            asset = audio_derivative(db, source, version)
        except MediaError as exc:
            task.status = "FAILED"
            task.error_code = exc.code
            task.error_message = exc.message
            task.phase = "failed"
            db.commit()
            return None
        task.status = "SUCCEEDED"
        task.phase = "completed"
        task.progress = 100
        task.result_id = asset.media_asset_id if asset else version.source_version_id
        db.commit()
        return task.result_id

    if task.task_type == "asr_transcription":
        task.phase = "submitting"
        task.progress = 10
        db.commit()
        return asr_tasks.submit(db, task)

    raise asr_tasks.AsrTaskError("TASK_TYPE_UNSUPPORTED", f"不支持的媒体任务类型：{task.task_type}")


def poll_asr_task(task_id: str, session_factory=None) -> None:
    """轮询一次 ASR 状态；异常写回任务，不向定时器线程抛出。"""

    from app.core.database import SessionLocal

    factory = session_factory or SessionLocal
    db = factory()
    try:
        task = db.get(Task, task_id)
        if task is None or task.task_type != "asr_transcription":
            return
        if task.status in {"CANCELLED", "SUCCEEDED"}:
            return
        try:
            asr_tasks.poll(db, task)
        except asr_tasks.AsrTaskError as exc:
            db.rollback()
            task = db.get(Task, task_id)
            if task is not None and task.status != "CANCELLED":
                task.status = "FAILED"
                task.error_code = exc.code
                task.error_message = exc.message
                task.phase = "failed"
                db.commit()
                _notify_failure(task, exc)
        except Exception as exc:  # noqa: BLE001 - 轮询线程不能把异常吞掉后静默停住
            logger.exception("asr poll failed for %s", task_id)
            db.rollback()
            task = db.get(Task, task_id)
            if task is not None and task.status != "CANCELLED":
                task.status = "FAILED"
                task.error_code = "TASK_FAILED"
                task.error_message = str(exc)[:2000]
                task.phase = "failed"
                db.commit()
    finally:
        db.close()


def _notify_failure(task: Task, exc: asr_tasks.AsrTaskError) -> None:
    """失败时撤销临时链接，避免「任务已失败但地址还活着」。"""

    from app.core.database import SessionLocal
    from app.modules.transcription.asr_tasks import _revoke, latest_job

    db = SessionLocal()
    try:
        job = latest_job(db, task.task_id)
        if job is not None and job.status not in {"SUCCEEDED", "CANCELLED"}:
            job.status = "FAILED"
            job.error_code = exc.code
            job.error_message = exc.message
            _revoke(job)
            db.commit()
    except Exception:  # noqa: BLE001 - 收尾失败不应掩盖原始错误
        logger.warning("failed to revoke media token for %s", task.task_id, exc_info=True)
    finally:
        db.close()


def asr_worker_settings_snapshot() -> dict[str, object]:
    """给健康检查/管理页看的运行参数，证明资源限制确实生效。"""

    return {
        "media_upload_enabled": settings.media_upload_enabled,
        "media_max_size_mb": settings.media_upload_max_size_mb,
        "media_max_duration_seconds": settings.media_max_duration_seconds,
        "media_concurrent_tasks": settings.media_concurrent_tasks,
        "media_task_timeout_seconds": settings.media_task_timeout_seconds,
        "ffmpeg_threads": settings.media_ffmpeg_threads,
        "asr_enabled": settings.asr_enabled,
        "asr_provider": settings.asr_provider,
        "asr_poll_interval_seconds": settings.asr_poll_interval_seconds,
        "asr_max_polls": settings.asr_max_polls,
        "asr_free_tier_only": settings.tencent_asr_free_tier_only,
        "asr_allow_postpaid": settings.tencent_asr_allow_postpaid,
        "asr_monthly_minute_cap": settings.tencent_asr_monthly_minute_cap,
    }
