from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from collections.abc import Awaitable, Callable
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.db_models import Source, SourceVersion, SystemSetting, Task
from app.core.config import settings
from app.modules.m2_data_processing.service import SourceDeletedError


class _Deferred:
    """任务交由后续轮询继续执行，本次调用不写终态。

    默认的收尾逻辑会把任何正常返回都当作 ``SUCCEEDED``——对 ASR 这种
    「提交成功但结果还没下来」的任务，那是错误的。返回这个哨兵，调用方只
    保留任务自己设置的状态。
    """

    def __repr__(self) -> str:  # pragma: no cover - 仅调试可读性
        return "DEFERRED"


DEFERRED = _Deferred()

HEAVY_TASK_TYPES = {
    "analysis",
    "report_generation",
    # 阶段五：统计执行与混合方法整合同样会长时间占用 CPU 与模型额度，
    # 走同一套「重型任务」闸门、重试与取消语义，不另起一套。
    "statistics_run",
    "mixed_integration",
}

# 本机 CPU 重活：ffmpeg 探测与转码，2 核机器上必须串行。
CPU_MEDIA_TASK_TYPES = {"media_probe", "media_preprocess"}
# 识别任务只是「提交 + 定期查一次」，等待期间不占 CPU，单独一档并发。
ASR_TASK_TYPES = {"asr_transcription"}
MEDIA_TASK_TYPES = CPU_MEDIA_TASK_TYPES | ASR_TASK_TYPES


def is_deferred(result: object) -> bool:
    return result is DEFERRED


_logger = logging.getLogger(__name__)
# 本地任务线程：保留引用便于排查「提交了但没跑」，结束后自动移除。
_threads: set[threading.Thread] = set()


def _execute_in_thread(runner: Callable[[], Awaitable[None]], label: str) -> None:
    """把任务放到独立线程执行。

    重型任务（统计分析、混合方法整合、报告生成）动辄几十秒。在事件循环里直接跑
    会把同进程内的所有 HTTP 请求一起堵住，那样「异步」只剩个外壳。本地模式统一
    走线程：提交立即返回，状态由任务表驱动，前端轮询即可。
    """

    def _run() -> None:
        try:
            asyncio.run(runner())
        except Exception:  # noqa: BLE001 - 任务状态已写库，这里只留日志
            _logger.exception("本地任务执行异常：%s", label)

    thread = threading.Thread(target=_run, name=f"task-{label}", daemon=True)
    _threads.add(thread)
    thread.start()
    thread.join(timeout=0)
    if not thread.is_alive():
        _threads.discard(thread)


def create_task_record(
    db: Session,
    *,
    owner_user_id: str,
    task_type: str,
    project_id: str | None,
    input_versions: list[str],
    idempotency_key: str,
    request_payload: dict | None = None,
) -> Task:
    existing = db.query(Task).filter(Task.idempotency_key == idempotency_key, Task.owner_user_id == owner_user_id).first()
    if existing:
        return existing
    heavy = task_type in HEAVY_TASK_TYPES
    media = task_type in MEDIA_TASK_TYPES
    if heavy or media:
        # A singleton row serializes the capacity check across API workers on
        # PostgreSQL. SQLite keeps the same behavior for local validation.
        lock = db.scalar(select(SystemSetting).where(SystemSetting.setting_key == "heavy_task_lock").with_for_update())
        if lock is None:
            lock = SystemSetting(setting_key="heavy_task_lock", setting_value="1")
            db.add(lock)
            try:
                db.flush()
            except IntegrityError:
                # Another API worker may have initialized the singleton at
                # the same time.  The reservation transaction is independent
                # and can safely be retried after rolling back this insert.
                db.rollback()
                lock = db.scalar(select(SystemSetting).where(SystemSetting.setting_key == "heavy_task_lock").with_for_update())
        # Re-check idempotency after acquiring the singleton lock.  The first
        # pre-lock lookup avoids ordinary work; this second lookup closes the
        # duplicate-submit race between two API workers.
        existing = db.query(Task).filter(Task.idempotency_key == idempotency_key, Task.owner_user_id == owner_user_id).first()
        if existing:
            return existing
        active_filter = Task.status.in_(["QUEUED", "RUNNING"])
        if heavy:
            global_active = int(db.scalar(select(func.count(Task.task_id)).where(active_filter, Task.task_type.in_(list(HEAVY_TASK_TYPES)))) or 0)
            user_active = int(db.scalar(select(func.count(Task.task_id)).where(active_filter, Task.task_type.in_(list(HEAVY_TASK_TYPES)), Task.owner_user_id == owner_user_id)) or 0)
            if global_active >= settings.max_concurrent_heavy_tasks:
                raise HTTPException(status_code=429, detail="系统重型任务正在执行，请稍后再试")
            if user_active >= settings.max_concurrent_analysis:
                raise HTTPException(status_code=429, detail="你已有分析任务正在执行，请等待完成")
        else:
            # 「转码」与「等结果」是两种不同资源：
            # - media_probe / media_preprocess 吃 CPU，2 核机器上全局串行；
            # - asr_transcription 提交后就等供应商，若也按 1 个串行，一条录音
            #   等上 20 分钟就会堵住整个项目组的其它上传，这不是节流而是宕机。
            active_filter = Task.status.in_(["QUEUED", "RUNNING"])
            if task_type in ASR_TASK_TYPES:
                bucket = sorted(ASR_TASK_TYPES)
                label = "识别"
                limit = settings.asr_concurrent_tasks
            else:
                bucket = sorted(CPU_MEDIA_TASK_TYPES)
                label = "媒体处理"
                limit = settings.media_concurrent_tasks
            global_active = int(
                db.scalar(
                    select(func.count(Task.task_id)).where(active_filter, Task.task_type.in_(bucket))
                )
                or 0
            )
            user_active = int(
                db.scalar(
                    select(func.count(Task.task_id)).where(
                        active_filter, Task.task_type.in_(bucket), Task.owner_user_id == owner_user_id
                    )
                )
                or 0
            )
            if global_active >= limit:
                raise HTTPException(
                    status_code=429, detail=f"{label}任务正在执行，请稍后再试（服务器限制并发 {limit}）"
                )
            if user_active >= 1:
                raise HTTPException(status_code=429, detail=f"你已有{label}任务正在执行，请等待完成")
    task = Task(
        task_id=f"task_{uuid4().hex[:12]}",
        owner_user_id=owner_user_id,
        project_id=project_id,
        task_type=task_type,
        input_versions=input_versions,
        request_payload=request_payload or {},
        idempotency_key=idempotency_key,
        status="QUEUED",
        progress=0,
        phase="queued",
        attempt_count=0,
        trace_id=f"trace_{uuid4().hex[:12]}",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def dispatch_local(task_id: str, function: Callable[[Session, Task], Awaitable[str | None] | str | None]) -> None:
    if settings.task_execution_mode == "celery":
        db = SessionLocal()
        try:
            task = db.get(Task, task_id)
            if task is None:
                return
            if task.task_type == "source_processing" and task.input_versions:
                from app.tasks.celery_app import process_source_version_task

                process_source_version_task.delay(task.input_versions[0], task_id)
                return
            if task.task_type in HEAVY_TASK_TYPES:
                from app.tasks.celery_app import run_heavy_task

                run_heavy_task.delay(task_id)
                return
            if task.task_type in MEDIA_TASK_TYPES:
                from app.tasks.celery_app import run_media_task

                run_media_task.delay(task_id)
                return
        finally:
            db.close()

    async def runner() -> None:
        db = SessionLocal()
        task = db.get(Task, task_id)
        if task is None:
            db.close()
            return
        try:
            if task.task_type not in (HEAVY_TASK_TYPES | MEDIA_TASK_TYPES):
                task.status = "RUNNING"
                task.progress = 5
                task.phase = "starting"
                task.attempt_count += 1
                db.commit()
            result = function(db, task)
            if asyncio.iscoroutine(result):
                result = await result
            if task.input_versions:
                version = db.get(SourceVersion, task.input_versions[0])
                source = db.get(Source, version.source_id) if version else None
                if source is not None and source.deleted_at is not None:
                    raise SourceDeletedError("资料已删除，任务结果不再生效")
            db.refresh(task)
            if task.status == "CANCELLED":
                return
            if is_deferred(result):
                # 任务尚未结束（ASR 等待供应商），保留其自设状态，不写 SUCCEEDED。
                db.commit()
                return
            task.result_id = result
            task.status = "SUCCEEDED"
            task.progress = 100
            task.phase = "completed"
            db.commit()
        except SourceDeletedError as exc:
            task.status = "CANCELLED"
            task.error_code = "SOURCE_DELETED"
            task.error_message = str(exc)
            db.commit()
        except Exception as exc:  # noqa: BLE001 - task boundary persists the failure
            task.status = "FAILED"
            task.error_code = getattr(exc, "code", "TASK_FAILED") or "TASK_FAILED"
            task.error_message = str(exc)
            task.phase = "failed"
            db.commit()
        finally:
            db.close()

    _execute_in_thread(runner, task_id)


def build_idempotency_key(user_id: str, task_type: str, project_id: str, payload: dict) -> str:
    """同一个用户对同一项目重复提交同一份请求，只应产生一个任务。

    键里带 payload 的规范化哈希：改一个字段就是另一件事，不能因为「同项目同类型」
    就把两次不同的分析合并成一次。
    """

    import hashlib
    import json

    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]
    return f"{task_type}:{user_id}:{project_id}:{digest}"
