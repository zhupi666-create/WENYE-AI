"""Skill 运行底座接口（阶段一）。

普通研究者可以查看可用 Skill 与自己的执行记录；启停与全量审计只对管理员开放。
这里不提供“上传 Skill 包”的入口：注册只能来自服务端受信任目录。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.db_models import (
    ExternalCallAudit,
    Project,
    SkillRun,
    SkillVersion,
    Source,
    SourcePolicy,
    User,
)
from app.core.security import get_user_id, require_admin
from app.skills.errors import ManifestInvalid, PermissionDenied, SkillError
from app.skills.registry import list_versions, manifest_for, set_status, sync_registry
from app.skills.executor import redact, run_skill

router = APIRouter(prefix="/api/v1", tags=["skills"])


class SkillVersionResponse(BaseModel):
    skill_version_id: str
    skill_id: str
    version: str
    description: str
    methodology: str
    license: str
    source_url: str
    content_hash: str
    status: str
    review_note: str
    reviewed_by: str | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    requires_source_consent: bool = True
    allow_network: bool = False
    created_at: str


class SkillRunResponse(BaseModel):
    skill_run_id: str
    skill_id: str
    skill_version: str
    project_id: str | None = None
    status: str
    error_code: str | None = None
    error_message: str = ""
    input_hash: str
    validation_json: dict[str, Any] = Field(default_factory=dict)
    started_at: str
    finished_at: str | None = None


class SkillRunRequest(BaseModel):
    skill_id: str
    project_id: str | None = None
    payload: dict[str, Any]
    mode: str = "validate"


class SkillStatusRequest(BaseModel):
    status: str
    note: str = ""


class SourcePolicyRequest(BaseModel):
    consent_status: str = "unknown"
    allow_cloud: bool = False
    allow_llm: bool = False
    allow_display: bool = True
    sensitivity: str = "normal"
    note: str = ""


class SourcePolicyResponse(BaseModel):
    source_id: str
    consent_status: str
    allow_cloud: bool
    allow_llm: bool
    allow_display: bool
    sensitivity: str
    policy_version: str
    note: str


def _version_payload(record: SkillVersion) -> SkillVersionResponse:
    try:
        manifest = manifest_for(record)
        allowed_tools = manifest.allowed_tools
        requires_consent = manifest.requires_source_consent
        allow_network = manifest.allow_network
    except ManifestInvalid:
        allowed_tools, requires_consent, allow_network = [], True, False
    return SkillVersionResponse(
        skill_version_id=record.skill_version_id,
        skill_id=record.skill_id,
        version=record.version,
        description=record.description,
        methodology=record.methodology,
        license=record.license,
        source_url=record.source_url,
        content_hash=record.content_hash,
        status=record.status,
        review_note=record.review_note,
        reviewed_by=record.reviewed_by,
        allowed_tools=allowed_tools,
        requires_source_consent=requires_consent,
        allow_network=allow_network,
        created_at=record.created_at.isoformat(),
    )


def _run_payload(db: Session, record: SkillRun) -> SkillRunResponse:
    version = db.get(SkillVersion, record.skill_version_id)
    return SkillRunResponse(
        skill_run_id=record.skill_run_id,
        skill_id=version.skill_id if version else "",
        skill_version=version.version if version else "",
        project_id=record.project_id,
        status=record.status,
        error_code=record.error_code,
        error_message=record.error_message,
        input_hash=record.input_hash,
        validation_json=record.validation_json or {},
        started_at=record.started_at.isoformat(),
        finished_at=record.finished_at.isoformat() if record.finished_at else None,
    )


@router.get("/skills", response_model=list[SkillVersionResponse])
def list_skills(
    skill_id: str | None = Query(None),
    db: Session = Depends(get_db),
    _user_id: str = Depends(get_user_id),
) -> list[SkillVersionResponse]:
    return [_version_payload(item) for item in list_versions(db, skill_id)]


@router.get("/skills/{skill_id}/versions", response_model=list[SkillVersionResponse])
def list_skill_versions(
    skill_id: str,
    db: Session = Depends(get_db),
    _user_id: str = Depends(get_user_id),
) -> list[SkillVersionResponse]:
    return [_version_payload(item) for item in list_versions(db, skill_id)]


@router.post("/admin/skills/sync")
def sync_skills(
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """扫描受信任目录并登记新版本；只登记，不启用。"""

    result = sync_registry(db)
    return {"actor": admin.user_id, **result.as_dict()}


@router.post("/admin/skills/{skill_version_id}/status")
def change_skill_status(
    skill_version_id: str,
    request: SkillStatusRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> SkillVersionResponse:
    try:
        record = set_status(
            db,
            skill_version_id,
            request.status,
            reviewer=admin.user_id,
            note=request.note,
        )
    except ManifestInvalid as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.as_dict()) from exc
    return _version_payload(record)


@router.post("/skill-runs", response_model=SkillRunResponse)
def create_skill_run(
    request: SkillRunRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> SkillRunResponse:
    """阶段一只开放 validate 模式，真实执行留给后续阶段接入模型适配器。"""

    try:
        record = run_skill(
            db,
            skill_id=request.skill_id,
            user_id=user_id,
            payload=request.payload,
            project_id=request.project_id,
            mode=request.mode,
            raise_on_error=True,
        )
    except SkillError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.as_dict()) from exc
    return _run_payload(db, record)


@router.get("/skill-runs", response_model=list[SkillRunResponse])
def list_skill_runs(
    project_id: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> list[SkillRunResponse]:
    statement = select(SkillRun).where(SkillRun.created_by == user_id)
    if project_id:
        statement = statement.where(SkillRun.project_id == project_id)
    records = db.scalars(statement.order_by(SkillRun.started_at.desc()).limit(limit)).all()
    return [_run_payload(db, item) for item in records]


@router.get("/skill-runs/{skill_run_id}", response_model=SkillRunResponse)
def get_skill_run(
    skill_run_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> SkillRunResponse:
    record = db.get(SkillRun, skill_run_id)
    if record is None:
        raise HTTPException(status_code=404, detail={"error_code": "NOT_FOUND", "message": "执行记录不存在"})
    if record.created_by != user_id:
        user = db.get(User, user_id)
        if user is None or user.role != "admin":
            raise HTTPException(status_code=403, detail={"error_code": "PERMISSION_DENIED", "message": "无权查看该执行记录"})
    return _run_payload(db, record)


@router.get("/admin/skill-runs", response_model=list[SkillRunResponse])
def list_all_skill_runs(
    status_filter: str | None = Query(None, alias="status"),
    limit: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> list[SkillRunResponse]:
    """管理后台定位失败原因：可按状态过滤，只返回脱敏后的错误信息。"""

    statement = select(SkillRun)
    if status_filter:
        statement = statement.where(SkillRun.status == status_filter)
    records = db.scalars(statement.order_by(SkillRun.started_at.desc()).limit(limit)).all()
    return [_run_payload(db, item) for item in records]


@router.get("/admin/external-calls")
def list_external_calls(
    skill_run_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> list[dict[str, Any]]:
    statement = select(ExternalCallAudit)
    if skill_run_id:
        statement = statement.where(ExternalCallAudit.skill_run_id == skill_run_id)
    records = db.scalars(statement.order_by(ExternalCallAudit.created_at.desc()).limit(limit)).all()
    return [
        {
            "call_id": item.call_id,
            "skill_run_id": item.skill_run_id,
            "provider": item.provider,
            "operation": item.operation,
            "request_hash": item.request_hash,
            "provider_request_id": item.provider_request_id,
            "status": item.status,
            "status_code": item.status_code,
            "latency_ms": item.latency_ms,
            "usage": item.usage_json,
            "cost_estimate": item.cost_estimate,
            "error_code": item.error_code,
            "created_at": item.created_at.isoformat(),
        }
        for item in records
    ]


def _policy_or_default(db: Session, source_id: str) -> SourcePolicy:
    record = db.scalar(select(SourcePolicy).where(SourcePolicy.source_id == source_id))
    if record is not None:
        return record
    # 未落库的默认对象不会触发列默认值，这里要把 sensitivity/note 显式补上，
    # 否则响应模型会收到 None 并抛 500（新项目资料尚未授权时常见）。
    return SourcePolicy(
        policy_id=f"pol_{uuid4().hex}",
        source_id=source_id,
        consent_status="unknown",
        allow_cloud=False,
        allow_llm=False,
        allow_display=True,
        sensitivity="normal",
        policy_version="default-deny",
        note="",
    )


def _policy_payload(record: SourcePolicy) -> SourcePolicyResponse:
    return SourcePolicyResponse(
        source_id=record.source_id,
        consent_status=record.consent_status,
        allow_cloud=record.allow_cloud,
        allow_llm=record.allow_llm,
        allow_display=record.allow_display,
        sensitivity=record.sensitivity or "normal",
        policy_version=record.policy_version or "v1",
        note=record.note or "",
    )


@router.get("/projects/{project_id}/source-policies", response_model=list[SourcePolicyResponse])
def list_source_policies(
    project_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> list[SourcePolicyResponse]:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise PermissionDenied("项目不存在或不属于当前用户")
    sources = db.scalars(
        select(Source).where(Source.project_id == project_id, Source.deleted_at.is_(None))
    ).all()
    return [_policy_payload(_policy_or_default(db, item.source_id)) for item in sources]


class SourceGrant(BaseModel):
    purpose: Literal["model", "display"]
    confirmed: Literal[True]


@router.patch("/projects/{project_id}/sources/{source_id}/policy", response_model=SourcePolicyResponse)
def grant_source_permission(project_id: str, source_id: str, request: SourceGrant,
                            db: Session = Depends(get_db), user_id: str = Depends(get_user_id)):
    """Grant one explicitly confirmed purpose without resetting other policy fields."""
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise PermissionDenied("项目不存在或不属于当前用户")
    source = db.scalar(select(Source).filter_by(source_id=source_id, project_id=project_id, deleted_at=None).with_for_update())
    if not source:
        raise HTTPException(404, detail="资料已删除或不属于当前项目。")
    record = db.scalar(select(SourcePolicy).filter_by(source_id=source_id).with_for_update())
    if record is None:
        record = SourcePolicy(policy_id=f"pol_{uuid4().hex}", source_id=source_id,
                              allow_display=False, allow_cloud=False, allow_llm=False)
        db.add(record)
    elif record.retention_until and record.retention_until <= datetime.utcnow():
        raise HTTPException(409, detail="资料使用期限已过，请联系管理员核实保留期限。")
    if request.purpose == "model":
        record.allow_llm = True
    else:
        record.allow_display = True
    record.consent_status = "granted"
    record.decided_by = user_id
    db.commit()
    db.refresh(record)
    return _policy_payload(record)


@router.put("/projects/{project_id}/sources/{source_id}/policy", response_model=SourcePolicyResponse)
def update_source_policy(
    project_id: str,
    source_id: str,
    request: SourcePolicyRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> SourcePolicyResponse:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise PermissionDenied("项目不存在或不属于当前用户")
    source = db.get(Source, source_id)
    if source is None or source.project_id != project_id or source.deleted_at is not None:
        raise HTTPException(status_code=404, detail={"error_code": "NOT_FOUND", "message": "资料不存在"})

    record = db.scalar(select(SourcePolicy).where(SourcePolicy.source_id == source_id))
    if record is None:
        record = SourcePolicy(policy_id=f"pol_{uuid4().hex}", source_id=source_id)
        db.add(record)

    record.consent_status = request.consent_status
    record.allow_cloud = request.allow_cloud
    record.allow_llm = request.allow_llm
    record.allow_display = request.allow_display
    record.sensitivity = request.sensitivity
    record.note = redact(request.note)
    record.policy_version = "v1"
    record.decided_by = user_id
    db.commit()
    db.refresh(record)
    return _policy_payload(record)
