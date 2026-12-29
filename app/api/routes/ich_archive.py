from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.db_models import ICHArchive, ICHCaseMapping, ICHCodeHistory, ICHFieldCandidate, ICHFieldEvidence, User
from app.core.security import get_current_user, require_admin
from app.schemas.ich_archive import ICHAiDraftRequest, ICHArchiveCreateRequest, ICHArchiveUpdateRequest, ICHCandidateDecisionRequest, ICHEvidenceRequest, ICHExtractRequest, ICHReviewRequest
from app.services.ich_archive.classification import classify_resource, validate_archive_fields
from app.services.ich_archive.resource_loader import category_config, field_schema_for, public_category_payload, resource_metadata, validate_configs
from app.services.ich_archive.service import (
    add_evidence,
    archive_media_context,
    archive_payload,
    create_ai_assisted_draft,
    create_draft,
    create_draft_from_source,
    extract_for_archive,
    finalize_archive,
    imported_reference_payload,
    review_archive,
    source_candidates,
    sync_reference_records,
    update_draft,
)


router = APIRouter(prefix="/api/v1/ich-archives", tags=["ich-archives"])


def _not_found(message: str = "非遗档案不存在或无权访问") -> HTTPException:
    return HTTPException(status_code=404, detail=message)


@router.get("/config/report")
def config_report() -> dict[str, Any]:
    return validate_configs()


@router.get("/categories")
def categories() -> dict[str, Any]:
    return public_category_payload()


@router.get("/field-schema")
def field_schema(category_l1: str | None = Query(None)) -> dict[str, Any]:
    return field_schema_for(category_l1)


@router.get("/references")
def references(query: str = Query("")) -> dict[str, Any]:
    path = settings.resources_path / "knowledge" / "ich_archive" / "references" / "04_非遗分类与著录标准依据.md"
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    if query.strip():
        lines = content.splitlines()
        selected = [line for index, line in enumerate(lines) if query.casefold() in line.casefold() or any(query.casefold() in item.casefold() for item in lines[max(0, index - 2):index + 3])]
        content = "\n".join(selected[:120])
    return {"resource": resource_metadata()[-1], "content": content, "acquisition_note": "获取程度A/B/C仅表示资料获取程度，不等同于字段证据等级E1/E2/E3。"}


@router.get("/case-mappings")
def case_mappings(db: Session = Depends(get_db)) -> dict[str, Any]:
    imported = imported_reference_payload(db)["case_mappings"]
    if imported:
        return {"mappings": [row for row in imported if str(row.get("review_status", "")) in {"已核验", "已发布"}]}
    return {"mappings": [row for row in category_config()["案例映射"] if str(row.get("review_status", "")) in {"已核验", "已发布"}]}


@router.post("/import-resources")
def import_resources(_: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Idempotently import official records, case mappings and evidence index."""

    return {"result": sync_reference_records(db), "config_report": validate_configs()}


@router.post("/ai-draft", status_code=status.HTTP_201_CREATED)
async def create_ai_draft(request: ICHAiDraftRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Classify and extract a draft from one authorized source.

    The archive stays in ``draft`` so that the user verifies every field before
    a formal resource code is allocated by ``/finalize``.
    """

    try:
        archive, extraction = await create_ai_assisted_draft(
            db,
            user_id=user.user_id,
            project_id=request.project_id,
            source_ids=request.source_ids,
            permissions=request.permissions,
            case_id=request.case_id,
            title=request.title,
        )
        db.commit()
        db.refresh(archive)
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, LookupError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"archive": archive_payload(db, archive, include_candidates=True), "extraction": extraction}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_archive(request: ICHArchiveCreateRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        archive = create_draft(db, user_id=user.user_id, project_id=request.project_id, project_name=request.project_name, title=request.title, source_ids=request.source_ids, case_id=request.case_id, category_l1=request.category_l1, category_l2=request.category_l2, fields=request.fields, permissions=request.permissions)
        db.commit(); db.refresh(archive)
    except (PermissionError, ValueError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return archive_payload(db, archive, include_candidates=True)


@router.get("")
def list_archives(project_id: str | None = Query(None), category_l1: str | None = Query(None), category_l2: str | None = Query(None), review_status: str | None = Query(None), status_filter: str | None = Query(None, alias="status"), query: str = Query(""), user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    statement = select(ICHArchive).where(ICHArchive.owner_user_id == user.user_id).order_by(ICHArchive.updated_at.desc())
    if project_id:
        statement = statement.where(ICHArchive.project_id == project_id)
    if category_l1:
        statement = statement.where(ICHArchive.category_l1 == category_l1)
    if category_l2:
        statement = statement.where(ICHArchive.category_l2 == category_l2)
    if review_status:
        statement = statement.where(ICHArchive.review_status == review_status)
    if status_filter:
        statement = statement.where(ICHArchive.status == status_filter)
    rows = list(db.scalars(statement).all())
    if query.strip():
        needle = query.casefold()
        rows = [row for row in rows if needle in row.project_name.casefold() or needle in json.dumps(row.fields_json or {}, ensure_ascii=False).casefold()]
    return {"archives": [archive_payload(db, row) for row in rows], "total": len(rows)}


@router.get("/source-candidates")
def list_source_candidates(
    project_id: str = Query(...),
    query: str = Query(""),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """本项目可用于建档的资料清单（含媒体派生物与转写状态）。

    这条路由必须排在 ``GET /{archive_id}`` **之前**：否则 ``source-candidates``
    会被当成一个 archive_id 去查库，返回「非遗档案不存在」的 404。
    """

    try:
        rows = source_candidates(db, user_id=user.user_id, project_id=project_id, query=query)
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "project_id": project_id,
        "candidates": rows,
        "summary": {
            "total": len(rows),
            "with_media": sum(1 for row in rows if row["media_kinds"]),
            "with_transcript": sum(1 for row in rows if row["transcript"]),
            "already_archived": sum(1 for row in rows if row["already_archived"]),
        },
    }


@router.get("/{archive_id}")
def get_archive(archive_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    return archive_payload(db, archive, include_candidates=True)


@router.patch("/{archive_id}")
def update_archive(archive_id: str, request: ICHArchiveUpdateRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    try:
        update_draft(db, archive=archive, user_id=user.user_id, fields=request.fields, category_l1=request.category_l1, category_l2=request.category_l2, permissions=request.permissions, review_flags=request.review_flags)
        db.commit(); db.refresh(archive)
    except (PermissionError, ValueError) as exc:
        db.rollback(); raise HTTPException(status_code=400, detail=str(exc)) from exc
    return archive_payload(db, archive, include_candidates=True)


@router.post("/{archive_id}/extract")
async def extract_archive(archive_id: str, request: ICHExtractRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    try:
        result = await extract_for_archive(db, archive=archive, user_id=user.user_id, title=request.title)
        from app.services.ich_archive.service import apply_extraction

        apply_extraction(db, archive=archive, user_id=user.user_id, result=result)
        db.commit(); db.refresh(archive)
    except PermissionError as exc:
        db.rollback(); raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"result": result, "archive": archive_payload(db, archive, include_candidates=True)}


@router.post("/{archive_id}/validate")
def validate_archive(archive_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    fields = {**(archive.fields_json or {}), "category_l1": archive.category_l1, "category_l2": archive.category_l2}
    result = validate_archive_fields(fields, category_l1=archive.category_l1, final=False)
    evidence = db.scalars(select(ICHFieldEvidence).where(ICHFieldEvidence.archive_id == archive.archive_id)).all()
    if any(not row.locatable for row in evidence):
        result["warnings"].append("存在无法逐字定位的证据，不能作为已核验事实")
    result["classification"] = classify_resource(title=archive.project_name, category_l1=archive.category_l1)
    return result


@router.post("/{archive_id}/finalize")
def finalize(archive_id: str, response: Response, note: str = "", user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    try:
        finalize_archive(db, archive=archive, user_id=user.user_id, review_note=note)
        db.commit(); db.refresh(archive)
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=400, detail=str(exc)) from exc
    return archive_payload(db, archive, include_candidates=True)


@router.post("/{archive_id}/review")
def review(archive_id: str, request: ICHReviewRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    try:
        review_archive(db, archive=archive, user_id=user.user_id, review_status=request.review_status, review_flags=request.review_flags, note=request.note, second_reviewer=request.second_reviewer)
        db.commit(); db.refresh(archive)
    except ValueError as exc:
        db.rollback(); raise HTTPException(status_code=400, detail=str(exc)) from exc
    return archive_payload(db, archive, include_candidates=True)


@router.post("/{archive_id}/archive")
def archive_record(archive_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    archive.status = "archived"
    from datetime import datetime

    archive.archived_at = datetime.utcnow()
    db.commit()
    db.refresh(archive)
    return archive_payload(db, archive, include_candidates=True)


@router.post("/{archive_id}/evidence", status_code=status.HTTP_201_CREATED)
def create_evidence(archive_id: str, request: ICHEvidenceRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    try:
        row = add_evidence(db, archive=archive, user_id=user.user_id, field_name=request.field_name, source_id=request.source_id, quote=request.quote, locator=request.locator, evidence_type=request.evidence_type)
        db.commit(); db.refresh(row)
    except (PermissionError, ValueError) as exc:
        db.rollback(); raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"evidence": archive_payload(db, archive)["evidence"][-1]}


@router.get("/{archive_id}/code-history")
def code_history(archive_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    rows = db.scalars(select(ICHCodeHistory).where(ICHCodeHistory.archive_id == archive_id).order_by(ICHCodeHistory.effective_start)).all()
    return {"history": [{"history_id": row.history_id, "old_code": row.old_code, "new_code": row.new_code, "effective_start": row.effective_start, "effective_end": row.effective_end, "reason": row.reason, "operator": row.operator} for row in rows]}


@router.get("/{archive_id}/candidates")
def candidates(archive_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    return {"candidates": archive_payload(db, archive, include_candidates=True)["candidates"]}


@router.post("/{archive_id}/candidates/{candidate_id}/decision")
def candidate_decision(archive_id: str, candidate_id: str, request: ICHCandidateDecisionRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    candidate = db.get(ICHFieldCandidate, candidate_id)
    if archive is None or archive.owner_user_id != user.user_id or candidate is None or candidate.archive_id != archive_id:
        raise _not_found()
    if request.action == "accept":
        archive.fields_json = {**(archive.fields_json or {}), candidate.field_name: request.selected_value if request.selected_value is not None else candidate.candidate_value}
        candidate.selected_value = request.selected_value if request.selected_value is not None else candidate.candidate_value
        candidate.candidate_status = "已采用"
    else:
        candidate.candidate_status = "已弃用"
    candidate.handled_by = user.user_id; candidate.handled_at = __import__("datetime").datetime.utcnow(); candidate.reason = request.reason
    db.commit(); db.refresh(archive)
    return archive_payload(db, archive, include_candidates=True)


@router.get("/{archive_id}/export")
def export_archive(archive_id: str, format: str = Query("markdown", pattern="^(markdown|json|xlsx)$"), user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> StreamingResponse:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    payload = archive_payload(db, archive, include_candidates=True)
    if format == "json":
        content = json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode("utf-8")
        media = "application/json"
        filename = f"{archive.resource_code or archive.uid}.json"
    elif format == "markdown":
        lines = [f"# {archive.project_name}", "", f"- 内部编码：{archive.resource_code or '未生成'}", f"- UID：{archive.uid}", f"- 一级门类：{archive.category_l1 or '待确认'}", f"- 二级分类：{archive.category_l2 or '待确认'}", f"- 核验状态：{archive.review_status}", f"- 权限：{(archive.permissions_json or {}).get('rights', '受限')}", "", "## 字段"]
        for key, value in (archive.fields_json or {}).items():
            if str(key).startswith("_"):
                continue
            lines.append(f"- **{key}**：{json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value}")
        lines.extend(["", "## 证据"])
        for row in payload["evidence"]:
            lines.append(f"- {row['field_name']}：{row['quote']}（{row['locator']}；{row['field_status']}）")
        content = "\n".join(lines).encode("utf-8")
        media = "text/markdown"
        filename = f"{archive.resource_code or archive.uid}.md"
    else:
        workbook = Workbook(); sheet = workbook.active; sheet.title = "非遗档案"
        sheet.append(["字段", "值"])
        sheet.append(["uid", archive.uid]); sheet.append(["resource_code", archive.resource_code or ""]); sheet.append(["project_name", archive.project_name]); sheet.append(["category_l1", archive.category_l1 or ""]); sheet.append(["category_l2", archive.category_l2 or ""]); sheet.append(["review_status", archive.review_status]); sheet.append(["rights", (archive.permissions_json or {}).get("rights", "受限")])
        for key, value in (archive.fields_json or {}).items():
            if str(key).startswith("_"):
                continue
            sheet.append([key, json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value])
        buffer = BytesIO(); workbook.save(buffer); content = buffer.getvalue(); media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"; filename = f"{archive.resource_code or archive.uid}.xlsx"
    return StreamingResponse(BytesIO(content), media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})



# --------------------------------------------------------------------------- #
# 阶段六A：从已有资料建档（复用资料链、媒体预览与转写）
# --------------------------------------------------------------------------- #


class ICHFromSourceRequest(BaseModel):
    project_id: str
    source_id: str
    title: str = Field(min_length=1, max_length=300)
    category_l1: str | None = None
    category_l2: str | None = None
    fields: dict[str, Any] = Field(default_factory=dict)


@router.post("/from-source", status_code=status.HTTP_201_CREATED)
def create_archive_from_source(
    request: ICHFromSourceRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        archive = create_draft_from_source(
            db,
            user_id=user.user_id,
            project_id=request.project_id,
            source_id=request.source_id,
            title=request.title,
            category_l1=request.category_l1,
            category_l2=request.category_l2,
            fields=request.fields,
        )
        db.commit()
        db.refresh(archive)
    except (PermissionError, ValueError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "archive": archive_payload(db, archive, include_candidates=True),
        "media_context": archive_media_context(db, archive=archive, user_id=user.user_id),
    }


@router.get("/{archive_id}/media-context")
def get_archive_media_context(
    archive_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user.user_id:
        raise _not_found()
    return archive_media_context(db, archive=archive, user_id=user.user_id)
