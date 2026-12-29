"""阶段六A：成果中心接口。

六类成果统一走这里：研究设计方案、访谈提纲、调查问卷（来自设计稿），质性分析
报告、定量分析报告、混合方法研究报告（来自分析运行）。所有接口都先校验项目
归属，再校验成果归属；导出与审核是确定性操作，不消耗模型额度。

四条约定：

* 生成成果只做**确定性装配**，不调用模型——报告内容来自已保存的分析结果；
* 任何编辑都新建版本，旧版不删；
* 核验（``/verify``）与审核（``/review``）是两件事，前者系统做、后者人做；
* 正式导出要求版本已审核通过，草稿只能看不能导。
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_user_id
from app.modules.m3_analysis_artifacts import center as center_service
from app.modules.m3_analysis_artifacts import consistency as consistency_service
from app.modules.m3_analysis_artifacts.center import ArtifactCenterError

router = APIRouter(prefix="/api/v1", tags=["artifact-center"])


def _fail(exc: ArtifactCenterError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"error_code": exc.code, "message": exc.message})


class ArtifactFromSourceRequest(BaseModel):
    title: str | None = Field(default=None, max_length=300)


class ArtifactRevisionRequest(BaseModel):
    content_markdown: str = Field(min_length=1)
    note: str = Field(default="", max_length=500)


class ArtifactReviewRequest(BaseModel):
    decision: Literal["APPROVED", "NEEDS_REVISION"]
    note: str = Field(default="", max_length=1000)


@router.get("/projects/{project_id}/artifact-center")
def get_artifact_center(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    try:
        return center_service.list_center(db, user_id=user_id, project_id=project_id)
    except ArtifactCenterError as exc:
        raise _fail(exc) from exc


@router.post("/projects/{project_id}/artifact-center/from-design/{document_id}", status_code=201)
def create_from_design(
    project_id: str,
    document_id: str,
    request: ArtifactFromSourceRequest | None = None,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        artifact, version = center_service.create_from_design(
            db, user_id=user_id, project_id=project_id, document_id=document_id, title=(request.title if request else None)
        )
        db.commit()
        db.refresh(artifact)
        db.refresh(version)
    except ArtifactCenterError as exc:
        db.rollback()
        raise _fail(exc) from exc
    return {
        "artifact_id": artifact.artifact_id,
        "artifact_type": artifact.artifact_type,
        "artifact_version_id": version.artifact_version_id,
        "version_number": version.version_number,
        "content_hash": version.content_hash,
    }


@router.post("/projects/{project_id}/artifact-center/from-analysis/{run_id}", status_code=201)
def create_from_analysis(
    project_id: str,
    run_id: str,
    request: ArtifactFromSourceRequest | None = None,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        artifact, version = center_service.create_from_analysis(
            db, user_id=user_id, project_id=project_id, run_id=run_id, title=(request.title if request else None)
        )
        db.commit()
        db.refresh(artifact)
        db.refresh(version)
    except ArtifactCenterError as exc:
        db.rollback()
        raise _fail(exc) from exc
    return {
        "artifact_id": artifact.artifact_id,
        "artifact_type": artifact.artifact_type,
        "artifact_version_id": version.artifact_version_id,
        "version_number": version.version_number,
        "content_hash": version.content_hash,
    }


@router.get("/artifact-versions/{version_id}")
def get_artifact_version(version_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    try:
        return center_service.get_version(db, user_id=user_id, version_id=version_id)
    except ArtifactCenterError as exc:
        raise _fail(exc) from exc


@router.post("/artifact-versions/{version_id}/revisions", status_code=201)
def revise_artifact_version(
    version_id: str,
    request: ArtifactRevisionRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        current = center_service.get_version(db, user_id=user_id, version_id=version_id, include_content=False)
        version = center_service.revise_version(
            db,
            user_id=user_id,
            artifact_id=current["artifact"]["artifact_id"],
            content=request.content_markdown,
            note=request.note,
        )
        db.commit()
        db.refresh(version)
    except ArtifactCenterError as exc:
        db.rollback()
        raise _fail(exc) from exc
    return {
        "artifact_version_id": version.artifact_version_id,
        "version_number": version.version_number,
        "content_hash": version.content_hash,
        "review_status": version.review_status,
    }


@router.post("/artifact-versions/{version_id}/review")
def review_artifact_version(
    version_id: str,
    request: ArtifactReviewRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        version = center_service.review_version(
            db, user_id=user_id, version_id=version_id, decision=request.decision, note=request.note
        )
        db.commit()
        db.refresh(version)
    except ArtifactCenterError as exc:
        db.rollback()
        raise _fail(exc) from exc
    return {
        "artifact_version_id": version.artifact_version_id,
        "review_status": version.review_status,
        "reviewed_by": version.reviewed_by,
        "reviewed_at": version.reviewed_at,
    }


@router.post("/artifact-versions/{version_id}/verify")
def verify_artifact_version(version_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    from app.core.db_models import ArtifactVersion

    version = db.get(ArtifactVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail={"error_code": "VERSION_NOT_FOUND", "message": "成果版本不存在"})
    try:
        report = consistency_service.verify_artifact_version(db, user_id=user_id, version=version)
        db.commit()
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(status_code=403, detail={"error_code": "ARTIFACT_FORBIDDEN", "message": str(exc)}) from exc
    return report


@router.get("/artifact-versions/{version_id}/export")
def export_artifact_version(
    version_id: str,
    fmt: Literal["md", "docx", "xlsx"] = Query("md"),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Response:
    from app.core.db_models import ArtifactVersion

    version = db.get(ArtifactVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail={"error_code": "VERSION_NOT_FOUND", "message": "成果版本不存在"})
    if version.review_status != "APPROVED":
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "EXPORT_REQUIRES_REVIEW",
                "message": "成果版本尚未审核通过，只能预览不能正式导出",
            },
        )
    try:
        body, filename, ext = center_service.export_version(db, user_id=user_id, version_id=version_id, fmt=fmt)
        db.commit()
    except ArtifactCenterError as exc:
        db.rollback()
        raise _fail(exc) from exc
    media = {
        "md": "text/markdown; charset=utf-8",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }[ext]
    return Response(
        content=body,
        media_type=media,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )
