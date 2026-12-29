"""阶段五：定量分析与混合方法整合接口。

所有接口沿用阶段一的身份、项目归属和额度机制：

* 统计执行先做适用条件检查，再调用独立 Python 3.13 执行器；数值只来自 StatResult；
* 生成解释与混合方法整合会占用 ``deep_analysis`` 额度并调用模型；模型关闭时
  统计表仍完整，只是没有自然语言解释；
* 审核、导出、复核都是确定性操作，不消耗模型额度。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, get_db
from app.core.db_models import AnalysisRun, Task
from app.core.security import get_user_id
from app.modules.statistics import dataset as dataset_service
from app.modules.statistics import mixed as mixed_service, mixed_chat
from app.modules.statistics import service as stat_service
from app.modules.statistics.runner import StatisticsError, stats_environment_status
from app.services.quota import record_tokens, reserve_quota
from app.tasks.dispatcher import build_idempotency_key, create_task_record, dispatch_local
from app.tasks.heavy import execute_heavy_task

router = APIRouter(prefix="/api/v1", tags=["statistics"])

ASYNC_TASK_TYPES = {"statistics_run", "mixed_integration"}


def _error(code: str, message: str, status_code: int) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"error_code": code, "message": message})


def _submit_heavy_task(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    task_type: str,
    payload: dict[str, Any],
    idempotency_key: str | None,
) -> dict[str, Any]:
    """把一个重任务提交到队列，立即返回任务句柄。

    幂等：同一个用户对同一项目、同一份请求只产生一个任务。显式传入
    ``Idempotency-Key`` 时以它为准（前端重试同一动作时复用），否则按请求体哈希。
    重复提交不会新建任务，也不会重复扣额度以外的任何东西。
    """

    key = (idempotency_key or "").strip() or build_idempotency_key(user_id, task_type, project_id, payload)
    task = create_task_record(
        db,
        owner_user_id=user_id,
        task_type=task_type,
        project_id=project_id,
        input_versions=[str(payload.get("dataset_version_id") or "")] if payload.get("dataset_version_id") else [],
        idempotency_key=key,
        request_payload={"request": payload},
    )
    # 只有排队中或失败的任务才重新派发：避免把正在跑的任务重复投进队列。
    if task.status in {"QUEUED", "FAILED"}:
        dispatch_local(task.task_id, execute_heavy_task)
    return {
        "task_id": task.task_id,
        "status": task.status,
        "phase": task.phase,
        "progress": task.progress,
        "status_url": f"/api/v1/tasks/{task.task_id}",
        "trace_id": task.trace_id,
        "async": True,
    }


@router.get("/statistics/environment")
def statistics_environment() -> dict[str, Any]:
    """返回统计环境状态；不涉及任何用户数据。"""

    return stats_environment_status()


# --------------------------------------------------------------------------- #
# 数据集画像、清洗与量表分组
# --------------------------------------------------------------------------- #


class CleanRule(BaseModel):
    type: str
    columns: list[str] = Field(default_factory=list)
    items: list[str] = Field(default_factory=list)
    codes: list[str] = Field(default_factory=list)
    min: float | None = None
    max: float | None = None
    lower: float | None = None
    upper: float | None = None
    note: str = ""


class CleanRequest(BaseModel):
    rules: list[CleanRule] = Field(default_factory=list)
    note: str = ""


@router.get("/projects/{project_id}/datasets/{dataset_version_id}/profile")
def dataset_profile(project_id: str, dataset_version_id: str, sheet_name: str | None = None, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    try:
        return dataset_service.dataset_profile(db, user_id=user_id, project_id=project_id, dataset_version_id=dataset_version_id, sheet_name=sheet_name)
    except StatisticsError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc


@router.post("/projects/{project_id}/datasets/{dataset_version_id}/clean")
def clean_dataset(project_id: str, dataset_version_id: str, request: CleanRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    try:
        return dataset_service.clean_dataset(
            db,
            user_id=user_id,
            project_id=project_id,
            dataset_version_id=dataset_version_id,
            rules=[rule.model_dump() for rule in request.rules],
            note=request.note,
        )
    except StatisticsError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc


@router.get("/projects/{project_id}/datasets/{dataset_version_id}/scale-groups")
def scale_groups(project_id: str, dataset_version_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    try:
        profile = dataset_service.dataset_profile(db, user_id=user_id, project_id=project_id, dataset_version_id=dataset_version_id)
    except StatisticsError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    return {"groups": dataset_service.scale_groups(profile["variable_schema"]), "schema": profile["variable_schema"]}


# --------------------------------------------------------------------------- #
# 分析计划与执行
# --------------------------------------------------------------------------- #


class AnalysisStepRequest(BaseModel):
    step_id: str = Field(min_length=1, max_length=60)
    method: Literal[
        "descriptive",
        "frequency",
        "crosstab",
        "ttest_ind",
        "ttest_paired",
        "mannwhitney",
        "wilcoxon",
        "kruskal",
        "anova",
        "welch_anova",
        "correlation",
        "linear_regression",
        "logistic_regression",
        "cronbach_alpha",
        "kmo_bartlett",
        "efa",
        "sample_size",
        "adjust_pvalues",
    ]
    purpose: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


class StatPlanRequest(BaseModel):
    dataset_version_id: str
    analysis_unit: str = ""
    estimand: str = ""
    design: Literal["confirmatory", "exploratory"] = "confirmatory"
    alpha: float = 0.05
    missing_policy: str = "listwise"
    multiplicity_family: str = ""
    steps: list[AnalysisStepRequest] = Field(default_factory=list)


class StatRunRequest(StatPlanRequest):
    research_question: str = Field(min_length=1, max_length=2000)
    with_interpretation: bool = True
    random_seed: int | None = None
    # 异步提交：立即返回 task_id，前端轮询 /api/v1/tasks/{task_id}。统计计算与
    # 模型解释都可能跑几十秒，同步等待会把 HTTP 连接和事件循环一起占住。
    async_mode: bool = False


@router.post("/projects/{project_id}/statistics/plan")
def plan_statistics(project_id: str, request: StatPlanRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    try:
        return stat_service.plan_analysis(db, user_id=user_id, project_id=project_id, payload=request.model_dump())
    except StatisticsError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    except stat_service.StatError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc


@router.post("/projects/{project_id}/statistics/run")
async def run_statistics(project_id: str, request: StatRunRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict[str, Any]:
    project = db.get(__import__("app.core.db_models", fromlist=["Project"]).Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise _error("PROJECT_FORBIDDEN", "项目不存在或无权访问", 404)
    if request.with_interpretation:
        reserve_quota(db, user_id, "deep_analysis")
    payload = request.model_dump()
    if request.async_mode:
        return _submit_heavy_task(
            db,
            user_id=user_id,
            project_id=project_id,
            task_type="statistics_run",
            payload=payload,
            idempotency_key=idempotency_key,
        )
    try:
        run = await stat_service.run_analysis(
            db,
            user_id=user_id,
            project=project,
            payload=payload,
            usage_recorder=lambda count: record_tokens(db, user_id, "deep_analysis", count),
            with_interpretation=request.with_interpretation,
        )
    except StatisticsError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    except stat_service.StatError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    return stat_service.analyze_payload(run)


@router.get("/projects/{project_id}/statistics/runs")
def list_statistics(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> list[dict[str, Any]]:
    try:
        return stat_service.list_analyses(db, user_id=user_id, project_id=project_id)
    except stat_service.StatError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc


@router.get("/statistics/runs/{run_id}")
def get_statistics_run(run_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    """按 id 取一次统计运行；异步任务完成后前端用它取结果。"""

    return _get_owned_run(db, run_id=run_id, user_id=user_id, kind="statistical")


@router.post("/statistics/tasks/{task_id}/retry")
def retry_statistics_task(task_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    """重新派发一个失败/被取消的统计或整合任务。

    Celery 侧的自动重试只覆盖「执行过程中抛错」；模型超时、额度临时不足这类
    需要人工判断的失败，由用户显式重试。重试沿用同一任务行，不新建记录，
    attempt_count 继续累加，历史可追溯。
    """

    task = db.get(Task, task_id)
    if task is None or task.owner_user_id != user_id:
        raise _error("TASK_NOT_FOUND", "任务不存在", 404)
    if task.task_type not in ASYNC_TASK_TYPES:
        raise _error("TASK_TYPE_UNSUPPORTED", "该任务不是统计或混合方法任务", 400)
    if task.status not in {"FAILED", "CANCELLED"}:
        raise _error("TASK_NOT_RETRIABLE", f"任务当前状态为 {task.status}，不能重试", 409)
    task.status = "QUEUED"
    task.phase = "retry_queued"
    task.progress = 0
    task.error_code = None
    task.error_message = None
    db.commit()
    dispatch_local(task.task_id, execute_heavy_task)
    return {
        "task_id": task.task_id,
        "status": task.status,
        "phase": task.phase,
        "progress": task.progress,
        "status_url": f"/api/v1/tasks/{task.task_id}",
        "trace_id": task.trace_id,
        "async": True,
    }


def _get_owned_run(db: Session, *, run_id: str, user_id: str, kind: str) -> dict[str, Any]:
    run = db.get(AnalysisRun, run_id)
    if run is None or run.analysis_type != kind:
        raise _error("RUN_NOT_FOUND", "统计运行不存在", 404)
    project = db.get(__import__("app.core.db_models", fromlist=["Project"]).Project, run.project_id)
    if project is None or project.owner_user_id != user_id:
        raise _error("RUN_FORBIDDEN", "无权访问该运行", 403)
    if kind == "statistical":
        return stat_service.analyze_payload(run)
    return mixed_service._payload(run)


class ReviewRequest(BaseModel):
    decision: Literal["ACCEPTED", "REJECTED", "NEEDS_REVISION"]
    note: str = ""


@router.post("/statistics/runs/{run_id}/review")
def review_statistics(run_id: str, request: ReviewRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    try:
        return stat_service.review_analysis(db, user_id=user_id, run_id=run_id, decision=request.decision, note=request.note)
    except stat_service.StatError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc


@router.post("/statistics/runs/{run_id}/verify")
def verify_statistics(run_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    try:
        return stat_service.verify_reproducible(db, user_id=user_id, run_id=run_id)
    except StatisticsError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    except stat_service.StatError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc


@router.get("/statistics/runs/{run_id}/export")
def export_statistics(run_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> Response:
    try:
        content, filename = stat_service.export_markdown(db, user_id=user_id, run_id=run_id)
    except stat_service.StatError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    return Response(
        content=content.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{__import__('urllib.parse', fromlist=['quote']).quote(filename)}"},
    )


# --------------------------------------------------------------------------- #
# 混合方法整合
# --------------------------------------------------------------------------- #


class MixedSelection(BaseModel):
    qualitative_session_id: str
    quantitative_analysis_run_id: str
    supplements: list[str] = Field(default_factory=list, max_length=6)


class MixedIntegrationRequest(MixedSelection):
    design_type: Literal["convergent", "explanatory_sequential", "exploratory_sequential", "complex"] = "convergent"
    integration_strategy: Literal["merging", "connecting", "embedding"] = "merging"
    research_question: str = Field(min_length=1, max_length=2000)
    qual_priority: Literal["equal", "qualitative", "quantitative"] = "equal"
    async_mode: bool = False
    plan_id: str = ""
    parent_id: str = ""
    match: Literal["construct", "strict"] = "construct"


class MixedTurn(MixedIntegrationRequest):
    session_id: str = ""
    intent: Literal["plan", "question"] = "plan"


@router.get("/projects/{project_id}/mixed-methods/sessions")
def mixed_sessions(project_id: str, session_id: str = "", db: Session = Depends(get_db), user_id: str = Depends(get_user_id)):
    try:
        mixed_service._owned_project(db, project_id, user_id)
        return mixed_chat.chat.history(db, project_id, user_id, session_id, mixed_chat.WORKSPACE)
    except ValueError as exc:
        raise _error("SESSION", str(exc), 404) from exc


@router.post("/projects/{project_id}/mixed-methods/permissions")
def mixed_permissions(project_id: str, request: MixedSelection, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)):
    try:
        return mixed_chat.permissions(db, user_id, project_id, request.model_dump())
    except mixed_service.MixedError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc


@router.post("/projects/{project_id}/mixed-methods/turns")
async def mixed_turn(project_id: str, request: MixedTurn, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)):
    try:
        return await mixed_chat.turn(db, user_id, project_id, request.model_dump())
    except mixed_service.MixedError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    except ValueError as exc:
        raise _error("MIXED_TURN", str(exc), 409) from exc


@router.post("/projects/{project_id}/mixed-methods/integrate")
async def integrate_mixed(project_id: str, request: MixedIntegrationRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id), idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict[str, Any]:
    project = db.get(__import__("app.core.db_models", fromlist=["Project"]).Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise _error("PROJECT_FORBIDDEN", "项目不存在或无权访问", 404)
    payload = request.model_dump()
    try:
        mixed_chat.require_access(mixed_chat.permissions(db, user_id, project_id, payload))
    except mixed_service.MixedError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    reserve_quota(db, user_id, "deep_analysis")
    if request.async_mode:
        return _submit_heavy_task(
            db,
            user_id=user_id,
            project_id=project_id,
            task_type="mixed_integration",
            payload=payload,
            idempotency_key=idempotency_key,
        )
    try:
        run = await mixed_service.integrate(
            db,
            user_id=user_id,
            project_id=project_id,
            payload=payload,
            usage_recorder=lambda count: record_tokens(db, user_id, "deep_analysis", count),
        )
    except mixed_service.MixedError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    return mixed_service._payload(run)


@router.get("/mixed-methods/{run_id}")
def get_mixed_integration(run_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    return _get_owned_run(db, run_id=run_id, user_id=user_id, kind="mixed_methods")


@router.get("/projects/{project_id}/mixed-methods")
def list_mixed(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> list[dict[str, Any]]:
    try:
        return mixed_service.list_integrations(db, user_id=user_id, project_id=project_id)
    except mixed_service.MixedError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc


@router.post("/mixed-methods/{run_id}/review")
def review_mixed(run_id: str, request: ReviewRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    try:
        return mixed_service.review_integration(db, user_id=user_id, run_id=run_id, decision=request.decision, note=request.note)
    except mixed_service.MixedError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc


@router.get("/mixed-methods/{run_id}/export")
def export_mixed(run_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> Response:
    try:
        content, filename = mixed_service.export_markdown(db, user_id=user_id, run_id=run_id)
    except mixed_service.MixedError as exc:
        raise _error(exc.code, exc.message, exc.status_code) from exc
    return Response(
        content=content.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{__import__('urllib.parse', fromlist=['quote']).quote(filename)}"},
    )
