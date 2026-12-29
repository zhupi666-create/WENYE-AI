from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded
from celery.signals import worker_process_init

import logging

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import Source, SourceVersion, Task
from app.modules.m2_data_processing.service import SourceDeletedError, process_source_version
from app.tasks.heavy import execute_heavy_task
from app.skills.registry import sync_registry

logger = logging.getLogger(__name__)


celery_app = Celery(
    "fieldwork-agent",
    broker=settings.redis_url if hasattr(settings, "redis_url") else "redis://localhost:6379/1",
    backend=settings.task_queue_result_backend if hasattr(settings, "task_queue_result_backend") else "redis://localhost:6379/2",
)


@worker_process_init.connect
def _sync_skills_on_worker_start(**_kwargs: object) -> None:
    """Worker 与 API 共用同一数据库和镜像内 skill_definitions。

    Worker 当前不直接执行 Skill，但注册表必须与 API 一致：这里只做登记，
    不启用、不改状态；失败仅告警，不能阻断 Worker 启动。
    """

    if not settings.skills_enabled or not settings.skills_auto_sync_on_startup:
        return
    try:
        with SessionLocal() as db:
            result = sync_registry(db)
        logger.info("worker skill registry synced: %s", result.as_dict())
    except Exception:  # noqa: BLE001 - 启动期异常不应让 Worker 退出
        logger.warning("worker skill registry sync skipped", exc_info=True)


@celery_app.task(name="fieldwork.process_source_version")
def process_source_version_task(source_version_id: str, task_id: str | None = None) -> str:
    db = SessionLocal()
    try:
        task = db.get(Task, task_id) if task_id else None
        if task:
            task.status = "RUNNING"
            task.progress = 5
            task.phase = "processing_source"
            db.commit()
        result = process_source_version(db, source_version_id)
        if task:
            version = db.get(SourceVersion, source_version_id)
            source = db.get(Source, version.source_id) if version else None
            if source is not None and source.deleted_at is not None:
                raise SourceDeletedError("资料已删除，任务结果不再生效")
            task.status = "SUCCEEDED"
            task.progress = 100
            task.phase = "completed"
            task.result_id = str(result["dataset_version_id"] or source_version_id)
            db.commit()
        return str(result["dataset_version_id"] or source_version_id)
    except SourceDeletedError as exc:
        if task_id:
            task = db.get(Task, task_id)
            if task:
                task.status = "CANCELLED"
                task.error_code = "SOURCE_DELETED"
                task.error_message = str(exc)
                db.commit()
        raise
    except Exception as exc:
        if task_id:
            task = db.get(Task, task_id)
            if task:
                task.status = "FAILED"
                task.error_code = "TASK_FAILED"
                task.error_message = str(exc)
                db.commit()
        raise
    finally:
        db.close()


@celery_app.task(
    bind=True,
    name="fieldwork.run_heavy_task",
    acks_late=True,
    max_retries=settings.task_max_retries,
    soft_time_limit=settings.task_timeout_seconds,
    time_limit=settings.task_timeout_seconds + 15,
)
def run_heavy_task(self, task_id: str) -> str | None:
    db = SessionLocal()
    try:
        task = db.get(Task, task_id)
        if task is None or task.status == "CANCELLED":
            return None
        return execute_heavy_task(db, task)
    except SoftTimeLimitExceeded as exc:
        task = db.get(Task, task_id)
        if task:
            task.status = "FAILED"
            task.phase = "timeout"
            task.error_code = "TASK_TIMEOUT"
            task.error_message = f"任务超过 {settings.task_timeout_seconds} 秒执行时限"
            db.commit()
        raise exc
    except Exception as exc:
        task = db.get(Task, task_id)
        retries = int(getattr(self.request, "retries", 0))
        if task and retries < settings.task_max_retries and task.status != "CANCELLED":
            task.status = "QUEUED"
            task.phase = "retrying"
            task.error_code = "TASK_RETRYING"
            task.error_message = str(exc)[:2000]
            db.commit()
            raise self.retry(exc=exc, countdown=min(60, 5 * (retries + 1)))
        raise
    finally:
        db.close()


@celery_app.task(
    bind=True,
    name="fieldwork.run_media_task",
    acks_late=True,
    max_retries=1,
    soft_time_limit=settings.media_task_timeout_seconds,
    time_limit=settings.media_task_timeout_seconds + 15,
)
def run_media_task(self, task_id: str) -> str | None:
    """媒体探测、音频派生与 ASR 提交。

    ffmpeg 超时由进程内 timeout 兜住（子进程被杀），这里的 soft limit 是第二道
    保险，避免一个卡住的转码长期占着唯一的媒体并发额度。
    """

    from app.tasks.media import execute_media_task

    db = SessionLocal()
    try:
        task = db.get(Task, task_id)
        if task is None or task.status == "CANCELLED":
            return None
        execute_media_task(db, task)
        return task.result_id
    except SoftTimeLimitExceeded as exc:
        task = db.get(Task, task_id)
        if task:
            task.status = "FAILED"
            task.phase = "timeout"
            task.error_code = "MEDIA_TIMEOUT"
            task.error_message = f"媒体任务超过 {settings.media_task_timeout_seconds} 秒执行时限"
            db.commit()
        raise exc
    finally:
        db.close()


celery_app.conf.beat_schedule = {
    **getattr(celery_app.conf, "beat_schedule", {}),
    # 每小时回收一次媒体临时文件；没有 beat 时上传路径仍会按需清理。
    "fieldwork-cleanup-media-temp": {
        "task": "fieldwork.cleanup_media_temp",
        "schedule": 3600.0,
    },
}


@celery_app.task(name="fieldwork.poll_asr")
def poll_asr_celery(task_id: str) -> None:
    """一次 ASR 轮询；未完成时由 poll 逻辑再次延迟重入。"""

    from app.tasks.media import poll_asr_task

    poll_asr_task(task_id)



@celery_app.task(name="fieldwork.cleanup_media_temp")
def cleanup_media_temp() -> dict[str, int]:
    """回收过期派生物与中断上传的 ``.part``。

    部署后应挂到 beat（例如每小时一次）。不挂也不会无限占盘：上传路径上有一份
    按小时节流的同类清理，只是频率取决于业务量。
    """

    from app.modules.media.service import cleanup_temp_files

    db = SessionLocal()
    try:
        return cleanup_temp_files(db)
    finally:
        db.close()
