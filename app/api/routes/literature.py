"""文献题录导入接口。

导入流程故意拆成「预览 → 确认」两步：解析结果先落为待确认批次，用户在预览
里核对题名、作者、重复项之后才生效，避免一份导出文件把几百条脏数据直接塞进
项目。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_user_id
from app.modules.m0_literature import claims as claims_service
from app.modules.m0_literature import service
from app.modules.m0_literature.claims import ClaimError
from app.modules.m0_literature.service import LiteratureError
from app.services.quota import record_tokens

router = APIRouter(prefix="/api/v1", tags=["literature"])


class ConfirmImportRequest(BaseModel):
    keep_record_ids: list[str] | None = None
    drop_record_ids: list[str] | None = None


class LiteratureUpdateRequest(BaseModel):
    title: str | None = None
    authors: list[str] | None = None
    year: int | None = None
    source_title: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    doi: str | None = None
    isbn: str | None = None
    keywords: list[str] | None = None
    abstract: str | None = None
    language: str | None = None
    publication_type: str | None = None
    organization: str | None = None
    verification_level: str | None = None
    review_note: str | None = None


class FulltextMatchRequest(BaseModel):
    source_id: str
    source_version_id: str = ""
    file_name: str = ""


def _raise(exc: LiteratureError) -> None:
    status_code = 404 if exc.code in {"PROJECT_NOT_FOUND", "RECORD_NOT_FOUND", "BATCH_NOT_FOUND", "SOURCE_NOT_FOUND"} else 400
    raise HTTPException(status_code=status_code, detail={"error_code": exc.code, "message": str(exc)}) from exc


@router.post("/projects/{project_id}/literature/imports")
async def create_literature_import(
    project_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """上传 RIS / BibTeX / CSV / EndNote / CNKI 题录文件并预览解析结果。"""

    raw = await file.read()
    try:
        return service.preview_import(
            db,
            project_id=project_id,
            user_id=user_id,
            file_name=file.filename or "upload",
            raw=raw,
        )
    except LiteratureError as exc:
        _raise(exc)
        raise  # pragma: no cover - 仅为类型收窄


@router.post("/projects/{project_id}/literature/imports/{batch_id}/confirm")
def confirm_literature_import(
    project_id: str,
    batch_id: str,
    request: ConfirmImportRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return service.confirm_import(
            db,
            batch_id=batch_id,
            user_id=user_id,
            keep_record_ids=request.keep_record_ids,
            drop_record_ids=request.drop_record_ids,
        )
    except LiteratureError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/projects/{project_id}/literature/imports/{batch_id}/cancel")
def cancel_literature_import(
    project_id: str,
    batch_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return service.cancel_import(db, batch_id=batch_id, user_id=user_id)
    except LiteratureError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/projects/{project_id}/literature/imports")
def list_literature_batches(
    project_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return {"batches": service.list_batches(db, project_id=project_id, user_id=user_id)}
    except LiteratureError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/projects/{project_id}/literature")
def list_literature(
    project_id: str,
    keyword: str = Query(""),
    verification_level: str = Query(""),
    fulltext_status: str = Query(""),
    include_duplicates: bool = Query(False),
    limit: int = Query(200, ge=1, le=500),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return service.list_records(
            db,
            project_id=project_id,
            user_id=user_id,
            keyword=keyword,
            verification_level=verification_level,
            fulltext_status=fulltext_status,
            include_duplicates=include_duplicates,
            limit=limit,
        )
    except LiteratureError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.patch("/projects/{project_id}/literature/{record_id}")
def update_literature(
    project_id: str,
    record_id: str,
    request: LiteratureUpdateRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return service.update_record(
            db,
            record_id=record_id,
            user_id=user_id,
            payload=request.model_dump(exclude_none=True),
        )
    except LiteratureError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.delete("/projects/{project_id}/literature/{record_id}")
def delete_literature(
    project_id: str,
    record_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return service.delete_record(db, record_id=record_id, user_id=user_id)
    except LiteratureError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/projects/{project_id}/literature/match-fulltext")
def match_literature_fulltext(
    project_id: str,
    apply_auto: bool = Query(True),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """与项目内已上传的全文资料做本地配对；不下载、不检索外部数据库。"""

    try:
        return service.match_fulltext(
            db, project_id=project_id, user_id=user_id, apply_auto=apply_auto
        )
    except LiteratureError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/projects/{project_id}/literature/{record_id}/fulltext-match")
def confirm_literature_fulltext(
    project_id: str,
    record_id: str,
    request: FulltextMatchRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return service.confirm_fulltext_match(
            db,
            record_id=record_id,
            user_id=user_id,
            source_id=request.source_id,
            source_version_id=request.source_version_id,
            file_name=request.file_name,
        )
    except LiteratureError as exc:
        _raise(exc)
        raise  # pragma: no cover


# --------------------------------------------------------------------------- #
# 阶段六A：文献论断语义核验
# --------------------------------------------------------------------------- #


class ClaimCreateRequest(BaseModel):
    claim_text: str = Field(min_length=6, max_length=2000)
    record_id: str | None = None
    citation_label: str = Field(default="", max_length=400)


class ClaimConfirmRequest(BaseModel):
    decision: Literal["CONFIRMED", "REJECTED"]
    note: str = Field(default="", max_length=1000)


def _claim_fail(exc: ClaimError) -> HTTPException:
    status_code = 404 if exc.code in {"PROJECT_FORBIDDEN", "LITERATURE_NOT_FOUND", "CLAIM_NOT_FOUND"} else exc.status_code
    return HTTPException(status_code=status_code, detail={"error_code": exc.code, "message": exc.message})


@router.post("/projects/{project_id}/literature/claims", status_code=201)
def create_literature_claim(
    project_id: str,
    request: ClaimCreateRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """登记一条待核验的文献论断。

    有全文 → 定位原文片段并给出字面覆盖度；没有全文 → 状态 NO_FULLTEXT，
    系统不会给出任何「已证实」的判断。
    """

    try:
        payload = claims_service.create_claim(
            db,
            user_id=user_id,
            project_id=project_id,
            claim_text=request.claim_text,
            record_id=request.record_id,
            citation_label=request.citation_label,
        )
        db.commit()
    except ClaimError as exc:
        db.rollback()
        raise _claim_fail(exc) from exc
    return payload


@router.get("/projects/{project_id}/literature/claims")
def list_literature_claims(
    project_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        rows = claims_service.list_claims(db, user_id=user_id, project_id=project_id)
    except ClaimError as exc:
        raise _claim_fail(exc) from exc
    return {
        "claims": rows,
        "summary": {
            "total": len(rows),
            "no_fulltext": sum(1 for row in rows if row["status"] == "NO_FULLTEXT"),
            "located": sum(1 for row in rows if row["status"] == "LOCATED"),
            "ai_assisted": sum(1 for row in rows if row["status"] == "AI_ASSISTED"),
            "confirmed": sum(1 for row in rows if row["status"] == "MANUALLY_CONFIRMED"),
            "rejected": sum(1 for row in rows if row["status"] == "MANUALLY_REJECTED"),
        },
        "note": "系统只定位原文与描述字面覆盖度，不认定论断成立；verified 仅表示人工已确认。",
    }


@router.post("/literature/claims/{claim_id}/confirm")
def confirm_literature_claim(
    claim_id: str,
    request: ClaimConfirmRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        payload = claims_service.confirm_claim(
            db, user_id=user_id, claim_id=claim_id, decision=request.decision, note=request.note
        )
        db.commit()
    except ClaimError as exc:
        db.rollback()
        raise _claim_fail(exc) from exc
    return payload


@router.post("/literature/claims/{claim_id}/ai-assess")
async def ai_assess_literature_claim(
    claim_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        payload = await claims_service.ai_assess_claim(
            db,
            user_id=user_id,
            claim_id=claim_id,
            usage_recorder=lambda count: record_tokens(db, user_id, "literature_claim", count),
        )
        db.commit()
    except ClaimError as exc:
        db.rollback()
        raise _claim_fail(exc) from exc
    return payload
