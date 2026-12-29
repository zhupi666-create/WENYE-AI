"""设计工作室接口：研究设计 / 访谈设计 / 问卷设计 / 混合方法设计的生成、修改与审核。

生成接口会在服务端完成两件事后才返回：契约校验与 SkillRun 落库。因此前端拿到的
每一份方案都带 ``skill_run_id``，可在管理后台追到具体版本与校验结果。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_user_id
from app.modules.m1_research_design import studio
from app.modules.m1_research_design.studio import DesignUnavailable
from app.services.quota import record_tokens, reserve_quota

router = APIRouter(prefix="/api/v1", tags=["design-studio"])

DESIGN_TYPE = Literal["research", "interview", "survey", "mixed"]


class GenerateRequest(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)


class ManualEditRequest(BaseModel):
    markdown: str
    change_note: str = ""


class ReviewRequest(BaseModel):
    review_status: Literal["APPROVED", "NEEDS_REVISION", "PENDING"]
    note: str = ""


def _raise(exc: DesignUnavailable) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"error_code": exc.code, "message": str(exc)},
    ) from exc


@router.get("/projects/{project_id}/design-documents")
def list_design_documents(
    project_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return {"items": studio.list_documents(db, project_id=project_id, user_id=user_id)}
    except DesignUnavailable as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/projects/{project_id}/design-documents/{design_type}")
def get_design_document(
    project_id: str,
    design_type: DESIGN_TYPE,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        document = studio.get_or_create_document(
            db, project_id=project_id, design_type=design_type, user_id=user_id
        )
        db.commit()
        return studio.document_payload(db, document)
    except DesignUnavailable as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/projects/{project_id}/design-documents/{design_type}/generate")
async def generate_design_document(
    project_id: str,
    design_type: DESIGN_TYPE,
    request: GenerateRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """调用对应 Skill 生成设计初稿；结果一律为待人工审核状态。"""

    reserve_quota(db, user_id, "ai_request")
    try:
        return await studio.generate_design(
            db,
            project_id=project_id,
            user_id=user_id,
            design_type=design_type,
            payload=request.payload,
            usage_recorder=lambda count: record_tokens(db, user_id, "ai_request", count),
        )
    except DesignUnavailable as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.patch("/design-documents/{document_id}")
def update_design_document(
    document_id: str,
    request: ManualEditRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """人工修改正文，保存为新版本（保留 AI 生成版本供对照）。"""

    try:
        return studio.save_manual_edit(
            db,
            document_id=document_id,
            user_id=user_id,
            markdown=request.markdown,
            change_note=request.change_note,
        )
    except DesignUnavailable as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/design-documents/{document_id}/review")
def review_design_document(
    document_id: str,
    request: ReviewRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """记录人工审核结论；审核必须填写说明。"""

    try:
        return studio.review_document(
            db,
            document_id=document_id,
            user_id=user_id,
            review_status=request.review_status,
            note=request.note,
        )
    except DesignUnavailable as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/design-documents/{document_id}/versions/{version_number}")
def get_design_document_version(
    document_id: str,
    version_number: int,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """读取历史版本正文，供人工对照修订前后差异。"""

    try:
        return studio.version_detail(
            db, document_id=document_id, version_number=version_number, user_id=user_id
        )
    except DesignUnavailable as exc:
        _raise(exc)
        raise  # pragma: no cover
