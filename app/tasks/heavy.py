"""Shared execution boundary for long-running analysis and report tasks."""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.db_models import Artifact, Project, Task
from app.modules.m3_analysis_artifacts.service import create_analysis, create_artifact, generate_artifact_version
from app.modules.statistics.cancellation import JobCancelled
from app.schemas.v2 import AnalysisCreateRequest, ArtifactCreateRequest

_logger = logging.getLogger(__name__)


class TaskCancelled(RuntimeError):
    """Raised when a user cancels before a result is committed."""


def _phase(db: Session, task: Task, name: str, progress: int) -> None:
    task.phase = name
    task.progress = progress
    db.commit()


class _ProgressReporter:
    """把服务层上报的阶段进度写进任务行。

    为什么另开一个 session：服务层（``run_analysis`` / ``integrate``）在收尾前只有
    一次 commit，中途往同一个 session 里提交会把半截 StatResult 一起落库。因此进度
    用独立会话写，写失败（例如 SQLite 争锁）只降级为「这次进度没上报」，绝不因为
    进度条而中断计算。
    """

    def __init__(self, task_id: str) -> None:
        self.task_id = task_id
        self.last: tuple[str, int] = ("queued", 0)

    def __call__(self, name: str, percent: int) -> None:
        self.last = (name, int(percent))
        db = SessionLocal()
        try:
            task = db.get(Task, self.task_id)
            if task is None:
                return
            task.phase = name
            task.progress = int(percent)
            db.commit()
        except Exception:  # noqa: BLE001 - 进度是尽力而为
            db.rollback()
            _logger.debug("任务进度写入失败：%s", self.task_id, exc_info=True)
        finally:
            db.close()


def _recorder(db: Session, user_id: str, quota_type: str) -> Callable[[int], None]:
    """额度记账回调：与同步链路一致，模型用量按实际 token 计入当日额度。"""

    from app.services.quota import record_tokens

    return lambda count: record_tokens(db, user_id, quota_type, count)


def _cancelled(task_id: str) -> bool:
    db = SessionLocal()
    try:
        task = db.get(Task, task_id)
        return task is None or task.status == "CANCELLED"
    finally:
        db.close()


def _run_async(factory: Callable[[], Any]) -> Any:
    """在同步执行边界里跑协程（Celery worker 与本地线程都是同步上下文）。"""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(factory())
    # 已在事件循环内：放到新线程里跑，避免 "asyncio.run() cannot be called"。
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["value"] = asyncio.run(factory())
        except BaseException as exc:  # noqa: BLE001 - 异常要带回调用线程
            box["error"] = exc

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def execute_heavy_task(db: Session, task: Task) -> str | None:
    """Execute one task with ownership, cancellation and commit guards."""

    if task.status == "CANCELLED":
        return None
    payload = task.request_payload or {}
    project = db.get(Project, task.project_id) if task.project_id else None
    if project is None or project.owner_user_id != task.owner_user_id or project.status == "deleted":
        raise PermissionError("任务所属项目不存在或无权访问")
    task.status = "RUNNING"
    task.phase = "starting"
    task.progress = 1
    task.attempt_count = (task.attempt_count or 0) + 1
    db.commit()
    try:
        if task.task_type == "analysis":
            _phase(db, task, "validating_inputs", 10)
            request = AnalysisCreateRequest.model_validate(payload["request"])
            _phase(db, task, "running_analysis", 50)
            analysis = create_analysis(db, task.owner_user_id, project, request, commit=False)
            db.refresh(task)
            if task.status == "CANCELLED":
                db.rollback()
                return None
            db.commit()
            task.result_id = analysis.analysis_run_id
        elif task.task_type == "report_generation":
            _phase(db, task, "preparing_report", 10)
            request = ArtifactCreateRequest.model_validate(payload["request"])
            artifact = db.get(Artifact, payload["artifact_id"]) if payload.get("artifact_id") else create_artifact(db, project.project_id, request, commit=False)
            if artifact is None or artifact.project_id != project.project_id:
                raise PermissionError("成果不存在或无权访问")
            _phase(db, task, "generating_report", 60)
            version = generate_artifact_version(
                db,
                artifact,
                task.owner_user_id,
                input_text=payload.get("content_markdown", ""),
                analysis_run_ids=request.analysis_run_ids,
                generation_request=request.generation_request,
                commit=False,
            )
            db.refresh(task)
            if task.status == "CANCELLED":
                db.rollback()
                return None
            db.commit()
            task.result_id = version.artifact_version_id
        elif task.task_type == "statistics_run":
            from app.modules.statistics import service as stat_service

            _phase(db, task, "validating_inputs", 8)
            payload = task.request_payload or {}
            run_request = payload.get("request") or payload
            reporter = _ProgressReporter(task.task_id)
            db.commit()
            run = _run_async(
                lambda: stat_service.run_analysis(
                    db,
                    user_id=task.owner_user_id,
                    project=project,
                    payload=run_request,
                    usage_recorder=_recorder(db, task.owner_user_id, "deep_analysis"),
                    with_interpretation=bool(run_request.get("with_interpretation", True)),
                    progress=reporter,
                    is_cancelled=lambda: _cancelled(task.task_id),
                )
            )
            db.refresh(task)
            if task.status == "CANCELLED":
                db.rollback()
                return None
            task.result_id = run.analysis_run_id
        elif task.task_type == "mixed_integration":
            from app.modules.statistics import mixed as mixed_service

            _phase(db, task, "validating_inputs", 8)
            payload = task.request_payload or {}
            integration_request = payload.get("request") or payload
            reporter = _ProgressReporter(task.task_id)
            db.commit()
            run = _run_async(
                lambda: mixed_service.integrate(
                    db,
                    user_id=task.owner_user_id,
                    project_id=project.project_id,
                    payload=integration_request,
                    usage_recorder=_recorder(db, task.owner_user_id, "deep_analysis"),
                    progress=reporter,
                    is_cancelled=lambda: _cancelled(task.task_id),
                )
            )
            db.refresh(task)
            if task.status == "CANCELLED":
                db.rollback()
                return None
            task.result_id = run.analysis_run_id
        else:
            raise ValueError(f"不支持的重型任务类型：{task.task_type}")
        task = db.get(Task, task.task_id)
        if task is None or task.status == "CANCELLED":
            return None
        task.status = "SUCCEEDED"
        task.phase = "completed"
        task.progress = 100
        db.commit()
        return task.result_id
    except TaskCancelled:
        db.rollback()
        task = db.get(Task, task.task_id)
        if task:
            task.status = "CANCELLED"
            task.phase = "cancelled"
            db.commit()
        return None
    except JobCancelled:
        # 服务层在阶段边界发现用户已取消：这次执行没有 commit，整体回滚即可。
        db.rollback()
        task = db.get(Task, task.task_id)
        if task:
            task.status = "CANCELLED"
            task.phase = "cancelled"
            task.error_code = "TASK_CANCELLED"
            task.error_message = "用户取消了任务"
            db.commit()
        return None
    except Exception as exc:
        db.rollback()
        task = db.get(Task, task.task_id)
        if task:
            task.status = "FAILED"
            task.phase = "failed"
            task.error_code = "TASK_FAILED"
            task.error_message = str(exc)[:2000]
            db.commit()
        raise
