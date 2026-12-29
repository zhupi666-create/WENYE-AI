"""文献题录服务：预览、确认入库、查重、全文配对与人工核验。

关键取舍：

- **预览即落库、确认才生效**：解析结果先以 ``PARSED`` 批次保存，用户在预览
  界面勾选后才转为 ``CONFIRMED``；列表只显示已确认批次，避免脏数据混入。
- **查重不静默丢弃**：重复项保留并标记 ``duplicate_of``，由用户决定保留或移除。
- **全文只做本地配对**：只与项目内已上传的资料比对文件名与标题，不下载、
  不检索任何外部数据库。
- **核验等级只升不自动降**：有全文时由系统标为 ``fulltext_imported``；只有
  人工操作才能标为 ``manually_verified``。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Sequence
from uuid import uuid4

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import (
    LiteratureImportBatch,
    LiteratureRecord,
    Project,
    Source,
    SourceVersion,
)
from app.modules.m0_literature.matching import (
    build_dedupe_key,
    is_auto_match,
    match_fulltext as find_fulltext_candidates,
    normalize_text,
)
from app.modules.m0_literature.parsers import parse_records

MAX_RECORDS_PER_BATCH = 800
VERIFICATION_LEVELS = {"metadata_only", "fulltext_imported", "manually_verified", "unverified"}


class LiteratureError(ValueError):
    """可直接回显给用户的业务错误。"""

    def __init__(self, message: str, *, code: str = "LITERATURE_INVALID") -> None:
        super().__init__(message)
        self.code = code


def _require_project(db: Session, project_id: str, user_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise LiteratureError("项目不存在或不属于当前用户", code="PROJECT_NOT_FOUND")
    return project


def _record_payload(record: LiteratureRecord) -> dict[str, Any]:
    return {
        "record_id": record.record_id,
        "project_id": record.project_id,
        "batch_id": record.batch_id,
        "title": record.title,
        "authors": list(record.authors_json or []),
        "year": record.year,
        "source_title": record.source_title,
        "volume": record.volume,
        "issue": record.issue,
        "pages": record.pages,
        "doi": record.doi,
        "isbn": record.isbn,
        "keywords": list(record.keywords_json or []),
        "abstract": record.abstract,
        "language": record.language,
        "publication_type": record.publication_type,
        "organization": record.organization,
        "raw_format": record.raw_format,
        "verification_level": record.verification_level,
        "fulltext_status": record.fulltext_status,
        "fulltext_source_id": record.fulltext_source_id,
        "fulltext_source_version_id": record.fulltext_source_version_id,
        "fulltext_file_name": record.fulltext_file_name,
        "fulltext_match_score": record.fulltext_match_score,
        "duplicate_of": record.duplicate_of,
        "review_note": record.review_note,
        "created_at": record.created_at.isoformat() if record.created_at else "",
    }


def _existing_keys(db: Session, project_id: str) -> list[tuple[str, str]]:
    """返回已确认批次中未删除记录的 (dedupe_key, record_id)。"""

    rows = db.execute(
        select(LiteratureRecord.dedupe_key, LiteratureRecord.record_id)
        .join(
            LiteratureImportBatch,
            LiteratureImportBatch.batch_id == LiteratureRecord.batch_id,
        )
        .where(
            LiteratureRecord.project_id == project_id,
            LiteratureRecord.deleted_at.is_(None),
            LiteratureRecord.duplicate_of.is_(None),
            LiteratureImportBatch.status == "CONFIRMED",
        )
    ).all()
    return [(key or "", record_id) for key, record_id in rows]


def preview_import(
    db: Session,
    *,
    project_id: str,
    user_id: str,
    file_name: str,
    raw: bytes,
) -> dict[str, Any]:
    """解析上传文件并落为待确认批次。"""

    _require_project(db, project_id, user_id)
    if not raw:
        raise LiteratureError("上传文件为空", code="LITERATURE_EMPTY_FILE")
    if len(raw) > settings.upload_max_size_mb * 1024 * 1024:
        raise LiteratureError(
            f"文件超过 {settings.upload_max_size_mb} MB 上限，请拆分后重试",
            code="LITERATURE_TOO_LARGE",
        )

    parsed = parse_records(raw, file_name)
    if len(parsed.records) > MAX_RECORDS_PER_BATCH:
        raise LiteratureError(
            f"单次最多导入 {MAX_RECORDS_PER_BATCH} 条题录，当前 {len(parsed.records)} 条",
            code="LITERATURE_TOO_MANY",
        )

    batch = LiteratureImportBatch(
        batch_id=f"litb_{uuid4().hex}",
        project_id=project_id,
        owner_user_id=user_id,
        file_name=file_name,
        detected_format=parsed.detected_format,
        total_records=len(parsed.records),
        status="PARSED",
        warnings_json=list(parsed.warnings),
    )
    db.add(batch)

    existing = _existing_keys(db, project_id)
    seen: dict[str, str] = {key: record_id for key, record_id in existing if key}

    items: list[dict[str, Any]] = []
    for parsed_record in parsed.records:
        data = parsed_record.as_dict()
        dedupe = build_dedupe_key(
            data["title"], data["year"], data["authors"], data["doi"]
        )
        duplicate_of = seen.get(dedupe.key) if dedupe.key else None
        if dedupe.key and not duplicate_of:
            seen[dedupe.key] = "batch"

        record = LiteratureRecord(
            record_id=f"lit_{uuid4().hex}",
            project_id=project_id,
            owner_user_id=user_id,
            batch_id=batch.batch_id,
            title=(data["title"] or "")[:600],
            authors_json=data["authors"],
            year=data["year"],
            source_title=(data["source_title"] or "")[:400],
            volume=(data["volume"] or "")[:60],
            issue=(data["issue"] or "")[:60],
            pages=(data["pages"] or "")[:80],
            doi=(data["doi"] or "")[:200],
            isbn=(data["isbn"] or "")[:60],
            keywords_json=data["keywords"],
            abstract=data["abstract"] or "",
            language=(data["language"] or "")[:30],
            publication_type=(data["publication_type"] or "")[:50],
            organization=(data["organization"] or "")[:300],
            raw_format=parsed.detected_format,
            raw_json=data["raw"],
            dedupe_key=dedupe.key,
            duplicate_of=duplicate_of,
            verification_level="metadata_only",
            fulltext_status="NOT_MATCHED",
        )
        db.add(record)
        items.append(
            {
                **_record_payload(record),
                "problems": data["problems"],
                "dedupe_basis": dedupe.basis,
            }
        )

    db.commit()
    return {
        "batch": {
            "batch_id": batch.batch_id,
            "file_name": batch.file_name,
            "detected_format": batch.detected_format,
            "total_records": batch.total_records,
            "status": batch.status,
        },
        "warnings": parsed.warnings,
        "items": items,
        "duplicate_count": sum(1 for item in items if item["duplicate_of"]),
        "rejected_count": sum(1 for item in items if item["problems"]),
    }


def confirm_import(
    db: Session,
    *,
    batch_id: str,
    user_id: str,
    keep_record_ids: Sequence[str] | None = None,
    drop_record_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """确认入库。

    ``drop_record_ids`` 中的记录物理删除（尚未生效的暂存数据）；未指定的记录
    默认全部保留。重复项若被保留，会清空 ``duplicate_of`` 以便后续统计。
    """

    batch = db.get(LiteratureImportBatch, batch_id)
    if batch is None or batch.owner_user_id != user_id:
        raise LiteratureError("导入批次不存在或无权操作", code="BATCH_NOT_FOUND")

    records = list(
        db.scalars(select(LiteratureRecord).where(LiteratureRecord.batch_id == batch_id)).all()
    )
    by_id = {item.record_id: item for item in records}

    drop_ids = set(drop_record_ids or [])
    if drop_ids:
        for record_id in drop_ids:
            if record_id in by_id:
                db.delete(by_id[record_id])

    keep_ids = set(keep_record_ids) if keep_record_ids is not None else None
    imported = 0
    duplicates = 0
    rejected = 0
    for record in records:
        if record.record_id in drop_ids:
            continue
        if keep_ids is not None and record.record_id not in keep_ids:
            continue
        if record.duplicate_of:
            duplicates += 1
        if not (record.title or "").strip():
            rejected += 1
            db.delete(record)
            continue
        imported += 1

    batch.status = "CONFIRMED"
    batch.imported_count = imported
    batch.duplicate_count = duplicates
    batch.rejected_count = rejected
    db.commit()
    return {
        "batch_id": batch.batch_id,
        "status": batch.status,
        "imported_count": imported,
        "duplicate_count": duplicates,
        "rejected_count": rejected,
    }


def cancel_import(db: Session, *, batch_id: str, user_id: str) -> dict[str, Any]:
    """取消待确认批次，删除其暂存记录。"""

    batch = db.get(LiteratureImportBatch, batch_id)
    if batch is None or batch.owner_user_id != user_id:
        raise LiteratureError("导入批次不存在或无权操作", code="BATCH_NOT_FOUND")
    if batch.status == "CONFIRMED":
        raise LiteratureError("已确认的批次不能取消，请逐条删除题录", code="BATCH_ALREADY_CONFIRMED")
    db.execute(sa_delete(LiteratureRecord).where(LiteratureRecord.batch_id == batch_id))
    batch.status = "CANCELLED"
    db.commit()
    return {"batch_id": batch_id, "status": batch.status}


def list_batches(db: Session, *, project_id: str, user_id: str) -> list[dict[str, Any]]:
    _require_project(db, project_id, user_id)
    rows = db.scalars(
        select(LiteratureImportBatch)
        .where(LiteratureImportBatch.project_id == project_id)
        .order_by(LiteratureImportBatch.created_at.desc())
        .limit(30)
    ).all()
    return [
        {
            "batch_id": item.batch_id,
            "file_name": item.file_name,
            "detected_format": item.detected_format,
            "total_records": item.total_records,
            "imported_count": item.imported_count,
            "duplicate_count": item.duplicate_count,
            "rejected_count": item.rejected_count,
            "status": item.status,
            "warnings": list(item.warnings_json or []),
            "created_at": item.created_at.isoformat() if item.created_at else "",
        }
        for item in rows
    ]


def list_records(
    db: Session,
    *,
    project_id: str,
    user_id: str,
    keyword: str = "",
    verification_level: str = "",
    fulltext_status: str = "",
    include_duplicates: bool = False,
    limit: int = 200,
) -> dict[str, Any]:
    _require_project(db, project_id, user_id)
    statement = (
        select(LiteratureRecord)
        .join(
            LiteratureImportBatch,
            LiteratureImportBatch.batch_id == LiteratureRecord.batch_id,
        )
        .where(
            LiteratureRecord.project_id == project_id,
            LiteratureRecord.deleted_at.is_(None),
            LiteratureImportBatch.status == "CONFIRMED",
        )
    )
    if not include_duplicates:
        statement = statement.where(LiteratureRecord.duplicate_of.is_(None))
    if verification_level:
        statement = statement.where(LiteratureRecord.verification_level == verification_level)
    if fulltext_status:
        statement = statement.where(LiteratureRecord.fulltext_status == fulltext_status)
    if keyword:
        like = f"%{keyword.strip()}%"
        statement = statement.where(
            (LiteratureRecord.title.like(like))
            | (LiteratureRecord.source_title.like(like))
            | (LiteratureRecord.doi.like(like))
        )
    records = list(db.scalars(statement.order_by(LiteratureRecord.created_at.desc()).limit(limit)).all())

    counts: dict[str, int] = {level: 0 for level in VERIFICATION_LEVELS}
    all_ids = db.scalars(
        select(LiteratureRecord.verification_level)
        .join(
            LiteratureImportBatch,
            LiteratureImportBatch.batch_id == LiteratureRecord.batch_id,
        )
        .where(
            LiteratureRecord.project_id == project_id,
            LiteratureRecord.deleted_at.is_(None),
            LiteratureRecord.duplicate_of.is_(None),
            LiteratureImportBatch.status == "CONFIRMED",
        )
    ).all()
    for level in all_ids:
        counts[level] = counts.get(level, 0) + 1

    return {
        "items": [_record_payload(item) for item in records],
        "counts": counts,
        "total": sum(counts.values()),
    }


def update_record(
    db: Session,
    *,
    record_id: str,
    user_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """人工修订题录或调整核验等级。

    升到 ``manually_verified`` 必须给出 ``review_note``，否则只是把「没核对」
    换了个标签。
    """

    record = db.get(LiteratureRecord, record_id)
    if record is None or record.owner_user_id != user_id or record.deleted_at is not None:
        raise LiteratureError("题录不存在或无权修改", code="RECORD_NOT_FOUND")

    level = payload.get("verification_level")
    if level is not None:
        if level not in VERIFICATION_LEVELS:
            raise LiteratureError(f"未知核验等级：{level}", code="LITERATURE_INVALID_LEVEL")
        note = (payload.get("review_note") or record.review_note or "").strip()
        if level == "manually_verified" and not note:
            raise LiteratureError(
                "标记为「人工已核验」必须填写核验说明（核对方式与结论）",
                code="LITERATURE_NOTE_REQUIRED",
            )
        record.verification_level = level
        record.review_note = note

    editable = {
        "title": ("title", 600),
        "source_title": ("source_title", 400),
        "volume": ("volume", 60),
        "issue": ("issue", 60),
        "pages": ("pages", 80),
        "doi": ("doi", 200),
        "isbn": ("isbn", 60),
        "language": ("language", 30),
        "publication_type": ("publication_type", 50),
        "organization": ("organization", 300),
        "abstract": ("abstract", None),
    }
    for key, (attribute, max_length) in editable.items():
        if key in payload and payload[key] is not None:
            value = str(payload[key])
            setattr(record, attribute, value[:max_length] if max_length else value)
    if "year" in payload:
        year_value = payload["year"]
        if year_value in (None, ""):
            record.year = None
        else:
            try:
                record.year = int(year_value)
            except (TypeError, ValueError) as exc:
                raise LiteratureError("年份必须是整数", code="LITERATURE_INVALID_YEAR") from exc
    if "authors" in payload and isinstance(payload["authors"], list):
        record.authors_json = [str(item).strip() for item in payload["authors"] if str(item).strip()]
    if "keywords" in payload and isinstance(payload["keywords"], list):
        record.keywords_json = [str(item).strip() for item in payload["keywords"] if str(item).strip()]

    # 修订后去重键可能变化，重新计算但保留原有重复标记。
    dedupe = build_dedupe_key(record.title, record.year, list(record.authors_json or []), record.doi)
    record.dedupe_key = dedupe.key
    record.updated_at = datetime.utcnow()
    db.commit()
    return _record_payload(record)


def delete_record(db: Session, *, record_id: str, user_id: str) -> dict[str, Any]:
    record = db.get(LiteratureRecord, record_id)
    if record is None or record.owner_user_id != user_id:
        raise LiteratureError("题录不存在或无权删除", code="RECORD_NOT_FOUND")
    record.deleted_at = datetime.utcnow()
    db.commit()
    return {"record_id": record_id, "deleted": True}


def _project_fulltext_files(db: Session, project_id: str) -> list[tuple[str, str, str]]:
    """返回项目内可作全文的资料 (source_id, source_version_id, file_name)。"""

    rows = db.execute(
        select(Source.source_id, SourceVersion.source_version_id, SourceVersion.file_name)
        .join(SourceVersion, SourceVersion.source_id == Source.source_id)
        .where(Source.project_id == project_id, Source.deleted_at.is_(None))
        .order_by(SourceVersion.created_at.desc())
    ).all()
    seen: set[str] = set()
    result: list[tuple[str, str, str]] = []
    for source_id, version_id, file_name in rows:
        if source_id in seen:
            continue
        seen.add(source_id)
        result.append((source_id, version_id, file_name or ""))
    return result


def match_fulltext(
    db: Session,
    *,
    project_id: str,
    user_id: str,
    apply_auto: bool = True,
) -> dict[str, Any]:
    """把项目内文献与已上传的全文文件做本地配对。"""

    _require_project(db, project_id, user_id)
    records = list(
        db.scalars(
            select(LiteratureRecord)
            .join(
                LiteratureImportBatch,
                LiteratureImportBatch.batch_id == LiteratureRecord.batch_id,
            )
            .where(
                LiteratureRecord.project_id == project_id,
                LiteratureRecord.deleted_at.is_(None),
                LiteratureImportBatch.status == "CONFIRMED",
            )
        ).all()
    )
    files = _project_fulltext_files(db, project_id)
    if not records:
        return {"matched": 0, "candidates": [], "files": len(files), "message": "当前项目还没有已确认的题录"}
    if not files:
        return {"matched": 0, "candidates": [], "files": 0, "message": "当前项目还没有可配对的全文件"}

    by_name = {name: (source_id, version_id) for source_id, version_id, name in files}
    candidates = find_fulltext_candidates(
        [(record.record_id, record.title, list(record.authors_json or [])) for record in records],
        [name for _, _, name in files],
    )
    by_record = {record.record_id: record for record in records}
    payload: list[dict[str, Any]] = []
    matched = 0
    for candidate in sorted(candidates, key=lambda item: item.score, reverse=True):
        record = by_record[candidate.record_id]
        source_id, version_id = by_name.get(candidate.file_name, ("", ""))
        auto = apply_auto and is_auto_match(candidate.score)
        if auto:
            record.fulltext_source_id = source_id
            record.fulltext_source_version_id = version_id
            record.fulltext_file_name = candidate.file_name
            record.fulltext_match_score = candidate.score
            record.fulltext_status = "MATCHED"
            if record.verification_level == "metadata_only":
                record.verification_level = "fulltext_imported"
            matched += 1
        payload.append(
            {
                "record_id": record.record_id,
                "title": record.title,
                "file_name": candidate.file_name,
                "score": candidate.score,
                "reason": candidate.reason,
                "auto_matched": auto,
                "source_id": source_id,
                "source_version_id": version_id,
            }
        )
    db.commit()
    return {
        "matched": matched,
        "candidate_count": len(payload),
        "files": len(files),
        "candidates": payload,
        "message": f"自动配对 {matched} 条；其余候选需人工确认",
    }


def confirm_fulltext_match(
    db: Session,
    *,
    record_id: str,
    user_id: str,
    source_id: str,
    source_version_id: str = "",
    file_name: str = "",
) -> dict[str, Any]:
    """人工确认一条全文配对。"""

    record = db.get(LiteratureRecord, record_id)
    if record is None or record.owner_user_id != user_id:
        raise LiteratureError("题录不存在或无权修改", code="RECORD_NOT_FOUND")
    if record.project_id:
        source = db.get(Source, source_id)
        if source is None or source.project_id != record.project_id or source.deleted_at is not None:
            raise LiteratureError("全文资料不存在或不属于当前项目", code="SOURCE_NOT_FOUND")
    record.fulltext_source_id = source_id
    record.fulltext_source_version_id = source_version_id or ""
    record.fulltext_file_name = file_name[:500]
    record.fulltext_status = "MANUAL"
    if record.verification_level == "metadata_only":
        record.verification_level = "fulltext_imported"
    db.commit()
    return _record_payload(record)


def literature_summary_for_prompt(
    db: Session,
    *,
    project_id: str,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """给 Skill 用的题录摘要。

    只输出元数据与核验等级，不把摘要正文塞进提示词，避免模型把未核验内容
    当成既有结论。
    """

    records = list(
        db.scalars(
            select(LiteratureRecord)
            .join(
                LiteratureImportBatch,
                LiteratureImportBatch.batch_id == LiteratureRecord.batch_id,
            )
            .where(
                LiteratureRecord.project_id == project_id,
                LiteratureRecord.deleted_at.is_(None),
                LiteratureRecord.duplicate_of.is_(None),
                LiteratureImportBatch.status == "CONFIRMED",
            )
            .order_by(LiteratureRecord.year.desc())
            .limit(limit)
        ).all()
    )
    return [
        {
            "record_id": item.record_id,
            "title": item.title,
            "authors": list(item.authors_json or []),
            "year": item.year,
            "source_title": item.source_title,
            "doi": item.doi,
            "verification_level": item.verification_level,
            "fulltext_status": item.fulltext_status,
        }
        for item in records
    ]


def literature_for_prompt_with_policy(
    db: Session,
    *,
    project_id: str,
    purpose: str = "llm",
    limit: int = 20,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """按资料授权过滤「实际送入模型」的题录。

    题录本身不构成 ``Source``，因此纯元数据记录不受 ``SourcePolicy`` 管辖；
    一旦该记录挂上了全文（``fulltext_source_id``），全文就是一份受控资料，
    必须按它的策略判断。未授权的记录**不送入模型**，并返回可审计的排除清单——
    否则「题录里带着一份没授权全文」就等于借着题录把全文递了出去。
    """

    from app.modules.s0_shared.materials import policies_for_sources

    records = literature_summary_for_prompt(db, project_id=project_id, limit=limit)
    if not records:
        return [], []
    record_ids = [item["record_id"] for item in records]
    rows = db.scalars(
        select(LiteratureRecord).where(LiteratureRecord.record_id.in_(record_ids))
    ).all()
    fulltext_by_record = {row.record_id: row.fulltext_source_id for row in rows}
    source_ids = sorted({sid for sid in fulltext_by_record.values() if sid})
    allowed_views = {
        view.source_id: view for view in policies_for_sources(db, source_ids)
    }

    allowed: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    for item in records:
        source_id = fulltext_by_record.get(item["record_id"])
        if not source_id:
            allowed.append(item)
            continue
        view = allowed_views.get(source_id)
        if view is None or not view.allows(purpose):
            excluded.append(
                {
                    "record_id": item["record_id"],
                    "title": item.get("title", ""),
                    "source_id": source_id,
                    "reason": "fulltext_policy_denied",
                    "message": "该题录关联的全文资料未授权用于模型处理，本次未送入模型",
                }
            )
            continue
        allowed.append(item)
    return allowed, excluded
