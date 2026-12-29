"""Business services for the ICH archive module."""

from __future__ import annotations

import json
import re
from datetime import datetime
from io import BytesIO
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.adapter import LLMAdapter, LLMError
from app.core.config import settings
from app.core.db_models import (
    ICHArchive,
    ICHCaseMapping,
    ICHCodeCounter,
    ICHCodeHistory,
    ICHFieldCandidate,
    ICHFieldEvidence,
    ICHOfficialRecord,
    ICHResourceImport,
    ICHReviewRecord,
    ICHEvidenceRegistry,
    MediaAsset,
    Project,
    Segment,
    Source,
    SourcePolicy,
    SourceVersion,
    Transcript,
)
from app.services.ich_archive.classification import classification_basis, classify_resource, filter_ai_output, validate_archive_fields, validate_category_codes
from app.services.ich_archive.numbering import allocate_resource_code, record_code_history, seed_counters
from app.services.ich_archive.resource_loader import category_config, field_schema_for, public_category_payload, resolve_attachment, resource_metadata, validate_configs
from app.services.quota import record_tokens, reserve_quota


def _split_flags(value: Any) -> list[str]:
    return [item.strip() for item in re.split(r"[;,；]+", str(value or "")) if item.strip()]


def compute_rights(permissions: dict[str, Any]) -> str:
    cloud = bool(permissions.get("allow_cloud"))
    llm = bool(permissions.get("allow_llm"))
    display = bool(permissions.get("allow_display"))
    if cloud and llm and display:
        return "公开"
    if cloud and llm and not display:
        return "内部"
    return "受限"


def _permission_values(permissions: dict[str, Any] | None) -> dict[str, Any]:
    values = {"allow_cloud": False, "allow_llm": False, "allow_display": False, **(permissions or {})}
    for key in ("allow_cloud", "allow_llm", "allow_display"):
        if not isinstance(values.get(key), bool):
            raise ValueError(f"{key}必须为布尔值")
    values["rights"] = compute_rights(values)
    return values


def _archive_owner(db: Session, archive_id: str, user_id: str) -> ICHArchive:
    archive = db.get(ICHArchive, archive_id)
    if archive is None or archive.owner_user_id != user_id:
        raise LookupError("档案不存在或无权访问")
    return archive


def _owned_project(db: Session, project_id: str | None, user_id: str) -> Project | None:
    if not project_id:
        return None
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise PermissionError("研究项目不存在或无权访问")
    return project


def _authorized_sources(db: Session, source_ids: list[str], user_id: str) -> tuple[list[Source], list[str]]:
    sources: list[Source] = []
    errors: list[str] = []
    for source_id in source_ids:
        source = db.get(Source, source_id)
        if source is None or source.owner_user_id != user_id or source.deleted_at is not None:
            errors.append(f"资料 {source_id} 不存在、已删除或无权访问")
            continue
        sources.append(source)
    return sources, errors


def _source_text(db: Session, source: Source, *, max_chars: int = 12000) -> str:
    versions = db.scalars(select(SourceVersion).where(SourceVersion.source_id == source.source_id).order_by(SourceVersion.version_number.desc())).all()
    lines: list[str] = []
    for version in versions:
        if version.process_status != "READY":
            continue
        segments = db.scalars(select(Segment).where(Segment.source_version_id == version.source_version_id).order_by(Segment.ordinal)).all()
        lines.extend(segment.original_text for segment in segments if segment.original_text)
        if lines:
            break
    return "\n".join(lines)[:max_chars]


def archive_payload(db: Session, archive: ICHArchive, *, include_candidates: bool = False) -> dict[str, Any]:
    evidence = db.scalars(select(ICHFieldEvidence).where(ICHFieldEvidence.archive_id == archive.archive_id).order_by(ICHFieldEvidence.registered_at)).all()
    candidates = db.scalars(select(ICHFieldCandidate).where(ICHFieldCandidate.archive_id == archive.archive_id).order_by(ICHFieldCandidate.generated_at)).all() if include_candidates else []
    case_id = str((archive.fields_json or {}).get("_case_id", (archive.fields_json or {}).get("case_id", "")))
    official_records = [
        {"recognition_id": row.recognition_id, "case_id": row.case_id, **(row.data_json or {}), "verification_status": row.verification_status}
        for row in db.scalars(select(ICHOfficialRecord).where(ICHOfficialRecord.case_id == case_id).order_by(ICHOfficialRecord.recognition_id)).all()
    ] if case_id else []
    return {
        "archive_id": archive.archive_id,
        "owner_user_id": archive.owner_user_id,
        "project_id": archive.project_id,
        "uid": archive.uid,
        "resource_code": archive.resource_code,
        "project_name": archive.project_name,
        "case_id": case_id or None,
        "category_l1": archive.category_l1,
        "category_l2": archive.category_l2,
        "status": archive.status,
        "review_status": archive.review_status,
        "review_flags": archive.review_flags or [],
        "fields": archive.fields_json or {},
        "classification_basis": (archive.fields_json or {}).get("_classification_basis"),
        "ai_resource_name": (archive.fields_json or {}).get("_ai_resource_name"),
        "source_ids": archive.source_ids or [],
        "permissions": archive.permissions_json or {},
        "created_by": archive.created_by,
        "reviewed_by": archive.reviewed_by,
        "review_date": archive.review_date,
        "second_reviewer": archive.second_reviewer,
        "second_review_date": archive.second_review_date,
        "created_at": archive.created_at,
        "updated_at": archive.updated_at,
        "finalized_at": archive.finalized_at,
        "archived_at": archive.archived_at,
        "evidence": [
            {
                "field_evidence_id": row.field_evidence_id,
                "field_name": row.field_name,
                "source_id": row.source_id,
                "source_version_id": row.source_version_id,
                "quote": row.quote,
                "locator": row.locator,
                "evidence_type": row.evidence_type,
                "locatable": row.locatable,
                "field_status": row.field_status,
            }
            for row in evidence
        ],
        "official_records": official_records,
        "candidates": [
            {
                "candidate_id": row.candidate_id,
                "field_name": row.field_name,
                "candidate_value": row.candidate_value,
                "source_id": row.source_id,
                "quote": row.quote,
                "candidate_status": row.candidate_status,
                "selected_value": row.selected_value,
                "reason": row.reason,
            }
            for row in candidates
        ],
    }


def create_draft(db: Session, *, user_id: str, project_id: str | None, project_name: str, title: str, source_ids: list[str], case_id: str | None, category_l1: str | None = None, category_l2: str | None = None, fields: dict[str, Any] | None = None, permissions: dict[str, Any] | None = None) -> ICHArchive:
    project = _owned_project(db, project_id, user_id)
    sources, source_errors = _authorized_sources(db, source_ids, user_id)
    if source_errors:
        raise PermissionError("；".join(source_errors))
    if project and not project_name:
        project_name = project.name
    if not title and not project_name:
        raise ValueError("档案名称不能为空")
    classification = classify_resource(title=title or project_name, text="", case_id=case_id, category_l1=category_l1)
    selected_l1 = category_l1 or classification.get("category_l1")
    selected_l2 = category_l2 or classification.get("category_l2")
    validate_category_codes(selected_l1, selected_l2)
    values = dict(fields or {})
    values.setdefault("project_name", project_name or title)
    if case_id:
        values.setdefault("_case_id", case_id)
    if selected_l1:
        values.setdefault("category_l1", selected_l1)
    if selected_l2:
        values.setdefault("category_l2", selected_l2)
    permission_values = _permission_values(permissions)
    uid = str(uuid4())
    values.setdefault("uid", uid)
    values.setdefault("project_level", "待核验")
    values.setdefault("allow_cloud", bool(permission_values["allow_cloud"]))
    values.setdefault("allow_llm", bool(permission_values["allow_llm"]))
    values.setdefault("allow_display", bool(permission_values["allow_display"]))
    values.setdefault("rights", permission_values["rights"])
    values.setdefault("review_status", str(classification.get("review_status") or "待核验"))
    values.setdefault("created_by", user_id)
    values.setdefault("created_date", datetime.utcnow().date().isoformat())
    validation = validate_archive_fields(values, category_l1=selected_l1, final=False)
    flags = list(classification.get("review_flags") or []) + list(validation.get("warnings") or [])
    archive = ICHArchive(
        archive_id=f"icha_{uuid4().hex[:16]}",
        owner_user_id=user_id,
        project_id=project_id,
        uid=uid,
        project_name=project_name or title,
        category_l1=selected_l1,
        category_l2=selected_l2,
        status="draft",
        review_status=str(classification.get("review_status") or "待核验"),
        review_flags=sorted(set(flags)),
        fields_json=values,
        source_ids=[source.source_id for source in sources],
        permissions_json=permission_values,
        created_by=user_id,
    )
    db.add(archive)
    db.flush()
    return archive


def _quote_locatable(quote: str, source_text: str) -> bool:
    """Evidence is only marked locatable when it appears verbatim."""

    needle = re.sub(r"\s+", "", quote or "")
    if not needle:
        return False
    haystack = re.sub(r"\s+", "", source_text or "")
    return needle in haystack


def _json_repair_candidates(text: str, *, limit: int = 8) -> list[str]:
    """Salvage a JSON object cut off by the token limit.

    Each candidate stops at a position where a complete value had already
    ended and closes the containers still open at that point. An unfinished
    string is dropped instead of being completed, so repair can never invent
    a field value or evidence quote. Candidates are ordered longest-first.
    """

    in_string = False
    escaped = False
    stack: list[str] = []
    safe_points: list[tuple[int, tuple[str, ...]]] = []
    index = 0
    length = len(text)

    def mark(pos: int) -> None:
        """A value ended at ``pos``; keep it only if a separator may follow."""

        rest = text[pos:].lstrip()
        if not rest or rest[0] in ",}]":
            safe_points.append((pos, tuple(stack)))

    while index < length:
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
                mark(index + 1)
            index += 1
            continue
        if char == '"':
            in_string = True
            index += 1
            continue
        if char in "{[":
            stack.append("}" if char == "{" else "]")
            safe_points.append((index + 1, tuple(stack)))
            index += 1
            continue
        if char in "}]":
            if stack:
                stack.pop()
            mark(index + 1)
            index += 1
            continue
        if char.isspace() or char in ",:":
            index += 1
            continue
        while index < length and not text[index].isspace() and text[index] not in ',:{}[]"':
            index += 1
        mark(index)
    candidates: list[str] = []
    for position, saved_stack in reversed(safe_points[-limit:]):
        head = text[:position].rstrip()
        if not head:
            continue
        candidate = head + "".join(reversed(saved_stack))
        if candidate not in candidates:
            candidates.append(candidate)
    return candidates


def _loads_model_json(raw: str | None) -> tuple[dict[str, Any], bool]:
    """Parse the model answer, tolerating fences and truncated output.

    Returns ``(payload, repaired)`` where ``repaired`` marks a truncated
    answer that was salvaged: whatever parsed is kept and everything else is
    reported as missing for human completion.
    """

    text = (raw or "").strip()
    if not text:
        raise ValueError("模型返回空内容")
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("{")
    if start > 0:
        text = text[start:]
    try:
        data = json.loads(text)
        return (data if isinstance(data, dict) else {}), False
    except json.JSONDecodeError as exc:
        original = exc
    for candidate in _json_repair_candidates(text):
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data:
            return data, True
    raise original


async def extract_for_archive(db: Session, *, archive: ICHArchive, user_id: str, title: str = "") -> dict[str, Any]:
    sources, source_errors = _authorized_sources(db, list(archive.source_ids or []), user_id)
    if source_errors:
        raise PermissionError("；".join(source_errors))
    base_classification = classify_resource(
        title=title or archive.project_name,
        case_id=str((archive.fields_json or {}).get("_case_id") or "") or None,
        category_l1=archive.category_l1,
    )
    empty_basis = classification_basis(base_classification)
    if not bool((archive.permissions_json or {}).get("allow_llm")):
        return {
            "model_status": "blocked_by_permission",
            "message": "当前档案未确认允许模型处理，未调用外部模型；以下仅展示分类字典的确定性建议。",
            "classification": base_classification,
            "classification_basis": empty_basis,
            "resource_name": None,
            "fields": {},
            "candidates": [],
            "evidence": [],
        }
    if not sources:
        return {
            "model_status": "blocked_no_source",
            "message": "AI 提取前必须选择一份当前用户有权访问的资料。",
            "classification": base_classification,
            "classification_basis": empty_basis,
            "resource_name": None,
            "fields": {},
            "candidates": [],
            "evidence": [],
        }
    if len(sources) > 1:
        return {
            "model_status": "blocked_multiple_sources",
            "message": "一次提取仅允许以一份授权资料为边界，请先选择单份资料。",
            "classification": base_classification,
            "classification_basis": empty_basis,
            "resource_name": None,
            "fields": {},
            "candidates": [],
            "evidence": [],
        }
    text_parts = [_source_text(db, source) for source in sources]
    source_text = "\n\n".join(item for item in text_parts if item).strip()
    classification = classify_resource(title=title or archive.project_name, text=source_text, category_l1=archive.category_l1)
    schema = field_schema_for(classification.get("category_l1") or archive.category_l1)
    # Category fields are decided by the auditable dictionary matcher above,
    # not by the model, so they are excluded from the extraction prompt.
    excluded = {
        "uid",
        "resource_code",
        "source_ids",
        "evidence",
        "created_by",
        "created_date",
        "reviewed_by",
        "review_date",
        "second_reviewer",
        "second_review_date",
        "category_l1",
        "category_l2",
    }
    applicable = [row for row in schema["fields"] if str(row.get("字段标识")) not in excluded]
    prompt_fields = [
        {
            "field": row.get("字段标识"),
            "type": row.get("数据类型"),
            "ai_policy": row.get("AI写入权限"),
            "evidence_level": row.get("证据等级"),
            "required": row.get("是否必填"),
        }
        for row in applicable
    ]
    system = (
        "你是非遗资源著录辅助助手，只依据用户授权资料做提取。"
        "不得补充资料之外的常识，不得编造官方编号、级别、批次或认定信息。"
        "无法从原文确认的字段必须省略，不要猜测。"
        "另外识别该资源的名称（resource_name），必须能在原文中找到依据；无法确认时返回空字符串。"
        "返回 JSON 对象 {resource_name, resource_name_quote, fields:{}, "
        "evidence:[{field_name,quote,locator,evidence_type}], uncertainties:[]}。"
        "evidence.quote 必须是原文逐字片段，locator 说明其在资料中的位置（如页码或段落号）。"
        "字段值只填资料原文支持的内容，保持简短，不要复述整段原文；"
        "每个字段值不超过 200 字，evidence 最多 12 条，每条 quote 不超过 60 字，uncertainties 最多 5 条。"
    )
    user_prompt = json.dumps(
        {
            "title": title or archive.project_name,
            "dictionary_classification": {
                "category_l1": classification.get("category_l1"),
                "category_l1_name": classification.get("category_l1_name"),
                "category_l2": classification.get("category_l2"),
                "category_l2_name": classification.get("category_l2_name"),
                "basis": classification.get("basis", ""),
            },
            "fields": prompt_fields,
            "source_text": source_text,
        },
        ensure_ascii=False,
    )
    usage = lambda count: record_tokens(db, user_id, "ai_request", count)
    try:
        llm = LLMAdapter(usage_recorder=usage)
    except TypeError:
        llm = LLMAdapter()
    if not llm.enabled:
        return {
            "model_status": "not_configured",
            "message": "未配置模型服务，仅生成分类建议；未将资料片段冒充为提取事实。",
            "classification": classification,
            "classification_basis": classification_basis(classification),
            "resource_name": None,
            "fields": {},
            "candidates": [],
            "evidence": [],
        }
    reserve_quota(db, user_id, "ai_request")
    repaired = False
    extraction_tokens = max(int(settings.llm_extraction_max_tokens or 0), int(settings.llm_max_tokens or 0))

    async def call_model(tokens: int | None) -> str | None:
        kwargs: dict[str, Any] = {"system": system, "user": user_prompt, "response_format": "json_object"}
        if tokens:
            kwargs["max_tokens"] = tokens
        try:
            return await llm.generate(**kwargs)
        except TypeError:
            # Adapters that predate the max_tokens argument.
            kwargs.pop("max_tokens", None)
            return await llm.generate(**kwargs)

    try:
        try:
            raw = await call_model(extraction_tokens)
        except LLMError as exc:
            if extraction_tokens <= int(settings.llm_max_tokens or 0) or "HTTP 400" not in str(exc):
                raise
            # The provider rejected the larger budget; fall back to the default.
            raw = await call_model(None)
        payload, repaired = _loads_model_json(raw)
    except (LLMError, json.JSONDecodeError, TypeError, ValueError) as exc:
        return {
            "model_status": "failed",
            "message": f"AI 提取未完成：{exc}",
            "classification": classification,
            "classification_basis": classification_basis(classification),
            "resource_name": None,
            "fields": {},
            "candidates": [],
            "evidence": [],
        }
    extracted = payload.get("fields") if isinstance(payload, dict) else {}
    if not isinstance(extracted, dict):
        extracted = {}
    accepted, candidates = filter_ai_output(extracted, category_l1=classification.get("category_l1") or archive.category_l1)
    resource_name = str(payload.get("resource_name") or "").strip() if isinstance(payload, dict) else ""
    resource_quote = str(payload.get("resource_name_quote") or "").strip() if isinstance(payload, dict) else ""
    if resource_name and not _quote_locatable(resource_quote, source_text):
        # A name without verifiable source text stays a suggestion with an
        # explicit note; it is never promoted to the archive title.
        resource_quote = ""
    evidence = []
    for item in payload.get("evidence") or [] if isinstance(payload, dict) else []:
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote") or "").strip()
        if not quote:
            # A salvaged or empty evidence slot carries no verifiable text.
            continue
        evidence.append({**item, "locatable": _quote_locatable(quote, source_text)})
    result = {
        "model_status": "completed",
        "classification": classification,
        "classification_basis": classification_basis(classification),
        "resource_name": {"value": resource_name, "quote": resource_quote, "verified": bool(resource_name and resource_quote)} if resource_name else None,
        "fields": accepted,
        "candidates": candidates,
        "evidence": evidence,
        "uncertainties": payload.get("uncertainties", []) if isinstance(payload, dict) else [],
        "source_text_chars": len(source_text),
        "json_repaired": repaired,
    }
    if repaired:
        result["message"] = (
            "模型输出在长度上限处被截断，已保留完整解析的部分；"
            "被截断的字段未写入，请在字段核验中人工补齐或重新识别。"
        )
    return result


async def create_ai_assisted_draft(
    db: Session,
    *,
    user_id: str,
    project_id: str | None,
    source_ids: list[str],
    permissions: dict[str, Any] | None = None,
    case_id: str | None = None,
    title: str = "",
) -> tuple[ICHArchive, dict[str, Any]]:
    """Create a draft from one authorized source and run AI extraction.

    Choosing AI-assisted entry implies consent to send this single source's
    text to the configured model; the caller can still switch the flags off.
    The result is always a draft awaiting human verification — no archive is
    finalized and no code is allocated here.
    """

    if not source_ids:
        raise ValueError("AI 辅助建档需要先选择一份已授权资料")
    if len(source_ids) > 1:
        raise ValueError("AI 辅助建档一次只处理一份资料，以便逐条核对证据")
    sources, errors = _authorized_sources(db, source_ids, user_id)
    if errors:
        raise PermissionError("；".join(errors))
    source = sources[0]
    if not _source_text(db, source, max_chars=200).strip():
        raise ValueError("所选资料尚未解析出可用文本，请先在资料管理中完成解析后重试")
    effective_permissions = {"allow_cloud": True, "allow_llm": True, "allow_display": False, **(permissions or {})}
    fallback_title = (title or "").strip() or (source.title or "").strip() or "未命名非遗资源"
    archive = create_draft(
        db,
        user_id=user_id,
        project_id=project_id,
        project_name=fallback_title,
        title=fallback_title,
        source_ids=[source.source_id],
        case_id=case_id,
        permissions=effective_permissions,
    )
    result = await extract_for_archive(db, archive=archive, user_id=user_id, title=title)
    apply_extraction(db, archive=archive, user_id=user_id, result=result)
    db.flush()
    return archive, result


def apply_extraction(db: Session, *, archive: ICHArchive, user_id: str, result: dict[str, Any]) -> ICHArchive:
    classification = result.get("classification") or {}
    if classification.get("category_l1"):
        archive.category_l1 = classification["category_l1"]
    if classification.get("category_l2"):
        archive.category_l2 = classification["category_l2"]
    merged_fields = {**(archive.fields_json or {}), **(result.get("fields") or {})}
    if archive.category_l1:
        merged_fields["category_l1"] = archive.category_l1
    if archive.category_l2:
        merged_fields["category_l2"] = archive.category_l2
    if result.get("classification_basis"):
        merged_fields["_classification_basis"] = result["classification_basis"]
    resource_name = result.get("resource_name") or {}
    if resource_name:
        merged_fields["_ai_resource_name"] = resource_name
    archive.fields_json = merged_fields
    archive.review_flags = sorted(set([*(archive.review_flags or []), *(classification.get("review_flags") or [])]))
    existing_candidates = {
        (row.field_name, str(row.candidate_value))
        for row in db.scalars(select(ICHFieldCandidate).where(ICHFieldCandidate.archive_id == archive.archive_id)).all()
    }
    if resource_name.get("value"):
        key = ("project_name", str(resource_name["value"]))
        if key not in existing_candidates:
            quote = str(resource_name.get("quote") or "")
            reason = "AI 从原文识别的资源名称" + ("，已定位原文" if quote else "，未定位到原文，需人工确认")
            db.add(
                ICHFieldCandidate(
                    candidate_id=f"ichc_{uuid4().hex[:16]}",
                    archive_id=archive.archive_id,
                    field_name="project_name",
                    candidate_value=resource_name["value"],
                    quote=quote,
                    reason=reason,
                )
            )
    for item in result.get("candidates") or []:
        key = (str(item.get("field_name")), str(item.get("candidate_value")))
        if key in existing_candidates:
            continue
        db.add(ICHFieldCandidate(candidate_id=f"ichc_{uuid4().hex[:16]}", archive_id=archive.archive_id, field_name=str(item.get("field_name")), candidate_value=item.get("candidate_value"), quote=str(item.get("quote") or ""), reason=str(item.get("reason", "AI建议，待人工核验"))))
    for evidence in result.get("evidence") or []:
        field_name = str(evidence.get("field_name", ""))
        quote = str(evidence.get("quote", ""))
        if not field_name or not quote:
            continue
        locatable = bool(evidence.get("locatable"))
        db.add(
            ICHFieldEvidence(
                field_evidence_id=f"iche_{uuid4().hex[:16]}",
                archive_id=archive.archive_id,
                field_name=field_name,
                quote=quote,
                locator=evidence.get("locator") or {},
                evidence_type=str(evidence.get("evidence_type", "AI候选")),
                locatable=locatable,
                field_status="已填-有据" if locatable else "已填-待核验",
                registered_by=user_id,
            )
        )
    archive.review_status = "待核验"
    db.flush()
    return archive


def update_draft(db: Session, *, archive: ICHArchive, user_id: str, fields: dict[str, Any] | None = None, category_l1: str | None = None, category_l2: str | None = None, permissions: dict[str, Any] | None = None, review_flags: list[str] | None = None) -> ICHArchive:
    if archive.status == "archived":
        raise ValueError("已归档档案不可直接修改")
    values = {**(archive.fields_json or {}), **(fields or {})}
    if fields and str(fields.get("project_name") or "").strip():
        # The resource name is confirmed together with the fields, so a
        # corrected name must also update the archive's display name.
        archive.project_name = str(fields["project_name"]).strip()
    previous_l2 = archive.category_l2
    if category_l1 is not None:
        archive.category_l1 = category_l1
        values["category_l1"] = category_l1
    if category_l2 is not None:
        archive.category_l2 = category_l2
        values["category_l2"] = category_l2
    validate_category_codes(archive.category_l1, archive.category_l2)
    validation = validate_archive_fields(values, category_l1=archive.category_l1, final=False)
    if validation["errors"]:
        raise ValueError("；".join(validation["errors"]))
    archive.fields_json = values
    if permissions is not None:
        merged = _permission_values({**(archive.permissions_json or {}), **permissions})
        archive.permissions_json = merged
        values.update({key: merged.get(key) for key in ("allow_cloud", "allow_llm", "allow_display", "rights")})
    archive.review_flags = sorted(set([*(archive.review_flags or []), *(review_flags or []), *(validation["warnings"] or [])]))
    if archive.status == "finalized" and archive.category_l2 != previous_l2:
        seed_counters(db)
        new_code = allocate_resource_code(db, archive.category_l2)
        record_code_history(db, archive=archive, new_code=new_code, operator=user_id, reason="重新分类后生成新内部编码")
        archive.status = "draft"
        archive.finalized_at = None
    archive.review_status = "待核验"
    db.flush()
    return archive


def add_evidence(db: Session, *, archive: ICHArchive, user_id: str, field_name: str, source_id: str | None, quote: str, locator: dict[str, Any], evidence_type: str = "原文摘录") -> ICHFieldEvidence:
    if source_id:
        sources, errors = _authorized_sources(db, [source_id], user_id)
        if errors or not sources:
            raise PermissionError("资料不存在或无权访问")
        source = sources[0]
        versions = db.scalars(select(SourceVersion).where(SourceVersion.source_id == source.source_id).order_by(SourceVersion.version_number.desc())).all()
        searchable = "\n".join(segment.original_text for version in versions for segment in db.scalars(select(Segment).where(Segment.source_version_id == version.source_version_id)).all())
        if quote and quote not in searchable:
            raise ValueError("原文证据无法在当前资料中逐字定位")
        locatable = bool(quote)
        version_id = versions[0].source_version_id if versions else None
    else:
        locatable = False
        version_id = None
    row = ICHFieldEvidence(field_evidence_id=f"iche_{uuid4().hex[:16]}", archive_id=archive.archive_id, field_name=field_name, source_id=source_id, source_version_id=version_id, quote=quote, locator=locator, evidence_type=evidence_type, locatable=locatable, field_status="已填-有据" if locatable else "已填-待核验", registered_by=user_id)
    db.add(row)
    return row


def finalize_archive(db: Session, *, archive: ICHArchive, user_id: str, review_note: str = "") -> ICHArchive:
    if archive.category_l1 is None or archive.category_l2 is None:
        raise ValueError("正式建档前必须确认一级和二级分类")
    validate_category_codes(archive.category_l1, archive.category_l2)
    allocated_code = archive.resource_code
    if not allocated_code:
        seed_counters(db)
        allocated_code = allocate_resource_code(db, archive.category_l2)
        record_code_history(db, archive=archive, new_code=allocated_code, operator=user_id, reason="首次确认建档")
    values = {
        **(archive.fields_json or {}),
        "uid": archive.uid,
        "resource_code": allocated_code,
        "project_name": archive.project_name,
        "category_l1": archive.category_l1,
        "category_l2": archive.category_l2,
        "allow_cloud": bool((archive.permissions_json or {}).get("allow_cloud")),
        "allow_llm": bool((archive.permissions_json or {}).get("allow_llm")),
        "allow_display": bool((archive.permissions_json or {}).get("allow_display")),
        "rights": (archive.permissions_json or {}).get("rights", "受限"),
        "review_status": archive.review_status,
        "created_by": archive.created_by,
        "created_date": archive.created_at.date().isoformat() if archive.created_at else datetime.utcnow().date().isoformat(),
        "project_level": (archive.fields_json or {}).get("project_level", "待核验"),
    }
    validation = validate_archive_fields(values, category_l1=archive.category_l1, final=True)
    if validation["errors"]:
        raise ValueError("；".join(validation["errors"]))
    archive.resource_code = allocated_code
    archive.fields_json = {**(archive.fields_json or {}), **values}
    archive.status = "finalized"
    archive.review_status = "待核验" if archive.review_status != "已核验" else archive.review_status
    archive.review_flags = sorted(set([*(archive.review_flags or []), *(validation["warnings"] or [])]))
    archive.finalized_at = datetime.utcnow()
    db.add(ICHReviewRecord(review_id=f"ichr_{uuid4().hex[:16]}", archive_id=archive.archive_id, action="finalize", reviewer=user_id, note=review_note))
    db.flush()
    return archive


def review_archive(db: Session, *, archive: ICHArchive, user_id: str, review_status: str, review_flags: list[str], note: str, second_reviewer: str | None = None) -> ICHArchive:
    if second_reviewer and second_reviewer == user_id:
        raise ValueError("复核人不得与建档人为同一人")
    if second_reviewer and second_reviewer == archive.created_by:
        raise ValueError("复核人不得与建档人为同一人")
    archive.review_status = review_status
    archive.review_flags = review_flags
    archive.reviewed_by = user_id
    archive.review_date = datetime.utcnow()
    if second_reviewer:
        archive.second_reviewer = second_reviewer
        archive.second_review_date = datetime.utcnow()
    db.add(ICHReviewRecord(review_id=f"ichr_{uuid4().hex[:16]}", archive_id=archive.archive_id, action="review", reviewer=user_id, note=note))
    return archive


def imported_reference_payload(db: Session) -> dict[str, Any]:
    official = db.scalars(select(ICHOfficialRecord).order_by(ICHOfficialRecord.recognition_id)).all()
    mappings = db.scalars(select(ICHCaseMapping).order_by(ICHCaseMapping.case_id)).all()
    evidence = db.scalars(select(ICHEvidenceRegistry).order_by(ICHEvidenceRegistry.evidence_id)).all()
    return {
        "official_records": [{"recognition_id": row.recognition_id, "case_id": row.case_id, **(row.data_json or {}), "verification_status": row.verification_status} for row in official],
        "case_mappings": [{"case_id": row.case_id, "uid": row.uid, "resource_code": row.resource_code, **(row.data_json or {})} for row in mappings],
        "evidence": [{"evidence_id": row.evidence_id, **(row.data_json or {}), "attachment_present": row.attachment_present} for row in evidence],
    }


def sync_reference_records(db: Session) -> dict[str, Any]:
    config = category_config()
    metadata = resource_metadata()
    source_hash = metadata[0].get("sha256", "")
    import_result = {"official_records": len(config["官方认定记录"]), "case_mappings": len(config["案例映射"]), "evidence": len(config["证据清单"])}
    for item in metadata:
        if not item.get("exists"):
            continue
        record = db.get(ICHResourceImport, item["key"])
        if record is None:
            record = ICHResourceImport(resource_key=item["key"], relative_path=item["relative_path"])
            db.add(record)
        record.relative_path = item["relative_path"]
        record.sha256 = item.get("sha256", "")
        record.file_size = int(item.get("size", 0) or 0)
        record.imported_at = datetime.utcnow()
        record.result_json = import_result
    for row in config["官方认定记录"]:
        recognition_id = str(row.get("认定ID"))
        record = db.get(ICHOfficialRecord, recognition_id)
        if record is None:
            record = ICHOfficialRecord(recognition_id=recognition_id, case_id=str(row.get("案例ID")), data_json=row)
            db.add(record)
        else:
            record.case_id = str(row.get("案例ID"))
            record.data_json = row
        record.verification_status = str(row.get("核验状态") or "待核验")
        record.source_hash = source_hash
    for row in config["案例映射"]:
        case_id = str(row.get("案例ID"))
        mapping = db.get(ICHCaseMapping, case_id)
        if mapping is None:
            mapping = ICHCaseMapping(case_id=case_id, uid=str(row.get("uid")), resource_code=str(row.get("resource_code")), data_json=row)
            db.add(mapping)
        else:
            mapping.uid = str(row.get("uid")); mapping.resource_code = str(row.get("resource_code")); mapping.data_json = row
    # The session deliberately disables autoflush. Flush mappings before
    # seeding counters so TP01–TP12 codes are reserved on the first import.
    db.flush()
    for row in config["证据清单"]:
        evidence_id = str(row.get("证据ID"))
        names = [str(row.get("本地文件", "")), str(row.get("截图文件", ""))]
        normalized_names = [name.replace("\\", "/").removeprefix("evidence/attachments/") for name in names]
        present = any(name and name not in {"—", "-"} and resolve_attachment(name)["found"] for name in normalized_names)
        evidence = db.get(ICHEvidenceRegistry, evidence_id)
        if evidence is None:
            evidence = ICHEvidenceRegistry(evidence_id=evidence_id, data_json=row, attachment_present=present)
            db.add(evidence)
        else:
            evidence.data_json = row; evidence.attachment_present = present
    seed_counters(db)
    db.commit()
    return {**import_result, "counters": db.query(ICHCodeCounter).count(), "resource_imports": len(metadata)}



# --------------------------------------------------------------------------- #
# 阶段六A：从已有资料建档（复用统一资料链，不重复上传）
# --------------------------------------------------------------------------- #


def _latest_version(db: Session, source_id: str) -> SourceVersion | None:
    return db.scalar(
        select(SourceVersion)
        .where(SourceVersion.source_id == source_id)
        .order_by(SourceVersion.version_number.desc())
    )


def source_candidates(
    db: Session, *, user_id: str, project_id: str, query: str = "", limit: int = 100
) -> list[dict[str, Any]]:
    """列出本项目里可用来建档的资料。

    只读统一资料链：来源、版本、媒体派生物、转写稿、授权策略。建档时不再
    上传一次，也就不存在「同一段视频两份原件、两套权限」的问题。
    """

    _owned_project(db, project_id, user_id)
    statement = (
        select(Source)
        .where(Source.project_id == project_id, Source.owner_user_id == user_id, Source.deleted_at.is_(None))
        .order_by(Source.created_at.desc())
        .limit(limit)
    )
    if query.strip():
        statement = statement.where(Source.title.contains(query.strip()))
    sources = list(db.scalars(statement).all())
    archived = {
        row.source_ids[0]
        for row in db.scalars(select(ICHArchive).where(ICHArchive.project_id == project_id)).all()
        if row.source_ids
    }
    payload: list[dict[str, Any]] = []
    for source in sources:
        version = _latest_version(db, source.source_id)
        media = db.scalars(select(MediaAsset).where(MediaAsset.source_version_id == version.source_version_id)).all() if version else []
        transcript = db.scalar(
            select(Transcript)
            .where(Transcript.source_version_id == version.source_version_id)
            .order_by(Transcript.version_number.desc())
        ) if version else None
        policy = db.scalar(select(SourcePolicy).where(SourcePolicy.source_id == source.source_id))
        payload.append(
            {
                "source_id": source.source_id,
                "title": source.title,
                "source_type": source.source_type if hasattr(source, "source_type") else "",
                "version_id": version.source_version_id if version else None,
                "version_number": version.version_number if version else None,
                "process_status": version.process_status if version else "UPLOADED",
                "media_kinds": sorted({asset.asset_kind for asset in media}),
                "has_thumbnail": any(asset.asset_kind == "thumbnail" for asset in media),
                "transcript": {
                    "transcript_id": transcript.transcript_id,
                    "kind": transcript.transcript_kind,
                    "review_status": transcript.review_status,
                    "segment_count": transcript.segment_count,
                } if transcript else None,
                "policy": {
                    "consent_status": policy.consent_status,
                    "allow_cloud": policy.allow_cloud,
                    "allow_llm": policy.allow_llm,
                    "allow_display": policy.allow_display,
                } if policy else None,
                "already_archived": source.source_id in archived,
            }
        )
    return payload


def create_draft_from_source(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    source_id: str,
    title: str,
    category_l1: str | None = None,
    category_l2: str | None = None,
    fields: dict[str, Any] | None = None,
) -> ICHArchive:
    """用一份已授权资料建档。

    * 权限**继承** SourcePolicy，客户端不能自己把受限资料声明成公开；
    * 字段值若能在原文里逐字找到，自动登记一条可定位的字段证据；
    * 找不到的字段保持「已填-待核验」，不做「看起来有据」的假象。
    """

    project = _owned_project(db, project_id, user_id)
    source = db.get(Source, source_id)
    if source is None or source.owner_user_id != user_id or source.deleted_at is not None:
        raise PermissionError("资料不存在、已删除或无权访问")
    if source.project_id != project_id:
        raise PermissionError("资料不属于当前项目")
    policy = db.scalar(select(SourcePolicy).where(SourcePolicy.source_id == source_id))
    if policy is not None and policy.consent_status not in {"granted", "public", "internal"}:
        raise PermissionError(f"该资料的授权状态为「{policy.consent_status}」，不能用于建档")
    permissions = {
        "allow_cloud": bool(policy.allow_cloud) if policy else False,
        "allow_llm": bool(policy.allow_llm) if policy else False,
        "allow_display": bool(policy.allow_display) if policy else False,
    }
    archive = create_draft(
        db,
        user_id=user_id,
        project_id=project_id,
        project_name=project.name if project else "",
        title=title or source.title,
        source_ids=[source_id],
        case_id=None,
        category_l1=category_l1,
        category_l2=category_l2,
        fields=fields,
        permissions=permissions,
    )
    version = _latest_version(db, source_id)
    text = _source_text(db, source)
    segments = db.scalars(
        select(Segment).where(Segment.source_version_id == version.source_version_id).order_by(Segment.ordinal)
    ).all() if version else []
    for field_name, value in (fields or {}).items():
        if not isinstance(value, str) or len(value.strip()) < 4:
            continue
        needle = value.strip()
        if text and _quote_locatable(needle, text):
            segment = next((item for item in segments if needle[:12] in (item.original_text or "")), None)
            add_evidence(
                db,
                archive=archive,
                user_id=user_id,
                field_name=str(field_name),
                source_id=source_id,
                quote=needle,
                locator={
                    "segment_id": segment.segment_id if segment else None,
                    "ordinal": segment.ordinal if segment else None,
                    "source_version_id": version.source_version_id if version else None,
                },
            )
    db.flush()
    return archive


def archive_media_context(db: Session, *, archive: ICHArchive, user_id: str) -> dict[str, Any]:
    """档案关联资料的媒体与转写上下文（复用媒体库与转写链，不另建一套）。"""

    if archive.owner_user_id != user_id:
        raise PermissionError("档案不存在或无权访问")
    items: list[dict[str, Any]] = []
    for source_id in archive.source_ids or []:
        source = db.get(Source, source_id)
        if source is None or source.deleted_at is not None:
            items.append({"source_id": source_id, "missing": True})
            continue
        version = _latest_version(db, source_id)
        if version is None:
            items.append({"source_id": source_id, "title": source.title, "missing": True})
            continue
        media = db.scalars(select(MediaAsset).where(MediaAsset.source_version_id == version.source_version_id)).all()
        transcript = db.scalar(
            select(Transcript)
            .where(Transcript.source_version_id == version.source_version_id)
            .order_by(Transcript.version_number.desc())
        )
        items.append(
            {
                "source_id": source_id,
                "title": source.title,
                "source_version_id": version.source_version_id,
                "stream_url": f"/api/v1/source-versions/{version.source_version_id}/media",
                "media_assets": [
                    {
                        "media_asset_id": asset.media_asset_id,
                        "asset_kind": asset.asset_kind,
                        "mime_type": asset.mime_type,
                        "duration_ms": asset.duration_ms,
                        "stream_url": f"/api/v1/media-assets/{asset.media_asset_id}/stream",
                    }
                    for asset in media
                ],
                "transcript": {
                    "transcript_id": transcript.transcript_id,
                    "kind": transcript.transcript_kind,
                    "version_number": transcript.version_number,
                    "review_status": transcript.review_status,
                    "segment_count": transcript.segment_count,
                } if transcript else None,
            }
        )
    return {"archive_id": archive.archive_id, "sources": items}
