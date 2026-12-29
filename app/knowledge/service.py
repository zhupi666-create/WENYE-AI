from __future__ import annotations

import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from uuid import uuid4

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import CaseCollection, KnowledgeEntry, KnowledgeResource


PUBLISHED_PERMISSION = {"公开资料", "公开", "published", "已授权"}
VERIFIED_STATUS = {"已核验", "通过", "PASSED", "published"}


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []
            self._parts = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._row is not None and self._cell is not None:
            value = re.sub(r"\s+", " ", "".join(self._parts)).strip()
            self._row.append(value)
            self._cell = None
            self._parts = []
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self.rows.append(self._row)
            self._row = None


def _pipe_rows(text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if "|" not in line or not line.strip().startswith("|"):
            continue
        cells = [item.strip() for item in line.strip().strip("|").split("|")]
        if len(cells) < 2 or all(set(cell) <= {"-", ":", " "} for cell in cells):
            continue
        if index + 1 < len(lines) and "|" in lines[index + 1] and all(set(cell.strip()) <= {"-", ":", " "} for cell in lines[index + 1].strip().strip("|").split("|")):
            rows.append(cells)
            continue
        if rows and len(cells) == len(rows[0]):
            rows.append(cells)
    return rows


def parse_tables(path: Path) -> list[dict[str, Any]]:
    """Parse HTML tables first, then ordinary Markdown pipe tables."""

    text = path.read_text(encoding="utf-8")
    parser = _TableParser()
    parser.feed(text)
    rows = parser.rows or _pipe_rows(text)
    if not rows:
        return []
    headers = [re.sub(r"\s+", "", value).strip() for value in rows[0]]
    result: list[dict[str, Any]] = []
    for row_number, row in enumerate(rows[1:], start=2):
        values = row + [""] * max(0, len(headers) - len(row))
        item = {headers[index]: values[index].strip() for index in range(len(headers)) if headers[index]}
        if any(value for value in item.values()):
            item["_row"] = row_number
            result.append(item)
    return result


def parse_markdown_sections(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    sections: list[dict[str, Any]] = []
    current = ""
    buffer: list[str] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        match = re.match(r"^#{1,3}\s+(.+)$", line.strip())
        if match:
            if buffer and current:
                sections.append({"title": current, "content": "\n".join(buffer).strip(), "line": line_number - len(buffer)})
            current = match.group(1).strip()
            buffer = []
        elif current:
            buffer.append(line)
    if buffer and current:
        sections.append({"title": current, "content": "\n".join(buffer).strip(), "line": max(1, len(text.splitlines()) - len(buffer) + 1)})
    return sections


def _value(item: dict[str, Any], *names: str) -> str:
    normalized = {re.sub(r"\s+", "", str(key)): str(value or "").strip() for key, value in item.items()}
    for name in names:
        if name in normalized:
            return normalized[name]
    return ""


def _is_enabled(permission: str, verification: str) -> bool:
    return permission in PUBLISHED_PERMISSION and verification in VERIFIED_STATUS


def _resource_id(relative_path: str) -> str:
    return "res_" + hashlib.sha1(relative_path.encode("utf-8")).hexdigest()[:16]


def resource_specs(root: Path | None = None) -> list[dict[str, Any]]:
    root = root or settings.resources_path
    manifest = root / "manifest.json"
    if manifest.exists():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        return [
            {
                "resource_id": item.get("resource_id") or _resource_id(item["relative_path"]),
                "relative_path": item["relative_path"],
                "scope": item.get("resource_scope", "professional"),
                "type": item.get("resource_type", "document"),
                "collection_id": item.get("collection_id"),
                "case_id": item.get("case_id"),
                "enabled": bool(item.get("enabled", False)),
                "applies_to": item.get("applies_to"),
                "source_id": item.get("source_id", ""),
                "permission_status": item.get("permission_status", ""),
                "verification_status": item.get("verification_status", ""),
                "authorization_required": bool(item.get("authorization_required", False)),
                "verification_basis": item.get("verification_basis", ""),
                "deprecation_reason": item.get("deprecation_reason", ""),
            }
            for item in data.get("resources", [])
        ]
    return [
        {"relative_path": "knowledge/dialect/01地域方言词汇表.md", "scope": "professional", "type": "dialect_term", "collection_id": "dialect", "enabled": True},
        {"relative_path": "knowledge/dialect/02方言与普通话对照语料.md", "scope": "professional", "type": "parallel_corpus", "collection_id": "dialect", "enabled": True},
        {"relative_path": "knowledge/standards/调查设计模板与规则.md", "scope": "rules", "type": "research_design_rule", "collection_id": "standards", "enabled": True},
        {"relative_path": "knowledge/standards/04-方言转译规则.md", "scope": "rules", "type": "dialect_translation_rule", "collection_id": "standards", "enabled": True},
        {"relative_path": "knowledge/standards/统计规则.md", "scope": "rules", "type": "statistics_rule", "collection_id": "standards", "enabled": True, "applies_to": "传承人问卷"},
        {"relative_path": "knowledge/standards/字段对照表.md", "scope": "rules", "type": "field_dictionary", "collection_id": "standards", "enabled": True, "applies_to": "传承人问卷"},
        {"relative_path": "cases/baijiezhiyi/research_design/百街知遗_调查设计.md", "scope": "case", "type": "case_research_design", "collection_id": "baijiezhiyi", "case_id": "baijiezhiyi", "enabled": True},
        {"relative_path": "cases/baijiezhiyi/project_profiles/case_catalog.json", "scope": "case", "type": "case_profile", "collection_id": "baijiezhiyi", "enabled": False},
    ]


def _entry_content(item: dict[str, Any]) -> str:
    return "；".join(f"{key}：{value}" for key, value in item.items() if not str(key).startswith("_") and str(value).strip())


def _normalize_row_permission(value: str) -> str:
    """Map an explicit permission statement to the system's published value.

    Professional knowledge tables may record a human-readable permission note
    rather than one of the short enum values used by the database.  Only an
    explicit statement that reuse and ingestion are allowed is normalized;
    verification remains independent and is not promoted here.
    """

    value = value.strip()
    if value in PUBLISHED_PERMISSION:
        return value
    if value and "接入权限允许" in value and "允许" in value:
        return "公开资料"
    return value


def _apply_manifest_approval(spec: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply the manifest's explicit publication decision to parsed rows.

    The manifest is the auditable publication decision for a resource.  Some
    legacy tables contain blank row-level permission/verification cells, while
    document rows may retain descriptive verification notes such as
    ``已对照附件``.  Once the resource is explicitly marked ``PASSED``, those
    rows inherit the approved verification state.  For a resource that is
    explicitly enabled and published, the manifest also replaces stale
    row-level ``待确认``/``待授权`` values so a repeat import cannot undo an
    audited publication decision. Disabled resources retain row-level
    restrictions.
    """

    resource_verified = spec.get("verification_status", "") in VERIFIED_STATUS
    resource_permission = spec.get("permission_status", "")
    resource_published = resource_permission in PUBLISHED_PERMISSION
    resource_enabled = bool(spec.get("enabled", False))
    for row in rows:
        if resource_published and resource_enabled:
            row["permission"] = resource_permission
            row["enabled"] = True
        if resource_verified and row.get("verification", "") not in VERIFIED_STATUS:
            row["verification"] = "PASSED"
            # Document parsers deliberately leave rows disabled when their
            # verification text was pending.  Re-enable only when the row
            # still carries explicit cloud/model permissions; conflicts remain
            # disabled and no permission value is broadened here.
            structured = row.get("structured") or {}
            document = structured.get("document") if isinstance(structured, dict) else {}
            evidence = structured.get("evidence") if isinstance(structured, dict) else {}
            document = document if isinstance(document, dict) else {}
            evidence = evidence if isinstance(evidence, dict) else {}
            cloud = evidence.get("云端使用许可") or document.get("云端使用许可") or ""
            model = evidence.get("第三方模型处理许可") or document.get("第三方模型处理许可") or ""
            allowed_tokens = ("公开", "已授权", "已获准", "允许", "published", "是", "可")
            licenses_allowed = (
                (not cloud and not model)
                or (any(token in str(cloud) for token in allowed_tokens) and any(token in str(model) for token in allowed_tokens))
            )
            if licenses_allowed and row.get("permission") in PUBLISHED_PERMISSION and not row.get("conflict"):
                row["enabled"] = True
    return rows


def _entry_rows(spec: dict[str, Any], path: Path) -> list[dict[str, Any]]:
    if spec["type"] in {"case_literature_document", "case_interview_document", "case_source_index", "case_material_registry"}:
        from app.knowledge.case_parser import parse_interview_document, parse_literature_document, parse_material_registry, parse_source_index

        parser = {
            "case_literature_document": parse_literature_document,
            "case_interview_document": parse_interview_document,
            "case_source_index": parse_source_index,
            "case_material_registry": parse_material_registry,
        }[spec["type"]]
        rows = parser(path)
        if spec["type"] == "case_literature_document":
            index_path = path.parents[2] / "indexes" / "资料来源索引.md"
            if index_path.exists() and "待补充" not in index_path.read_text(encoding="utf-8"):
                index_rows = {str(item.get("original_id", "")).strip(): item for item in parse_source_index(index_path)}
                for row in rows:
                    document = row.get("structured", {}).get("document", {})
                    source_id = str(document.get("来源ID", "")).strip()
                    indexed = index_rows.get(source_id)
                    if indexed:
                        differences = []
                        if indexed.get("title") and document.get("文献名称") and indexed["title"] != document["文献名称"]:
                            differences.append("文献名称")
                        if indexed.get("permission") and indexed["permission"] != document.get("使用权限"):
                            differences.append("使用权限")
                        if indexed.get("verification") and indexed["verification"] != document.get("核验状态"):
                            differences.append("核验状态")
                        if differences:
                            row["enabled"] = False
                            row["conflict"] = f"{source_id} 与来源索引冲突：{', '.join(differences)}"
        return rows
    if spec["type"] == "case_attachment":
        # Binary evidence is registered and hashed, but never converted into
        # a default knowledge entry or sent to a model by the importer.
        return []
    if spec["type"] == "case_questionnaire_data":
        # Questionnaire rows are raw project data, not general knowledge.
        # Register the file for controlled storage without chunking respondent
        # records into the public knowledge table.
        return [{"original_id": path.name, "title": path.stem, "structured": {"file_name": path.name}, "content": "", "permission": "case_restricted", "verification": "待审核", "enabled": False}]
    if spec["type"] == "case_profile":
        data = json.loads(path.read_text(encoding="utf-8"))
        return [
            {
                "original_id": row.get("case_id", ""),
                "title": row.get("title", ""),
                "structured": row,
                "content": row.get("summary", ""),
                "permission": row.get("permission_status", "case_restricted"),
                "verification": row.get("verification_status", "待核验"),
                "enabled": bool(row.get("enabled", False)),
                "case_id": row.get("case_id", ""),
            }
            for row in data
        ]
    tables = parse_tables(path)
    if tables:
        rows: list[dict[str, Any]] = []
        for item in tables:
            original_id = _value(item, "术语ID", "词条ID", "语料ID", "项目ID", "资料ID", "序号") or f"row-{item.get('_row', 0)}"
            # Professional rows must carry explicit permission/verification. Missing values are not auto-published.
            permission = _normalize_row_permission(_value(item, "权限")) or ("published" if spec["scope"] != "professional" else "")
            verification = _value(item, "核验状态", "验证状态") or ("published" if spec["scope"] != "professional" else "")
            rows.append({"original_id": original_id, "title": _value(item, "术语名称", "原词", "方言原句", "项目名称", "资料ID") or original_id, "structured": item, "content": _entry_content(item), "permission": permission, "verification": verification})
        return rows
    sections = parse_markdown_sections(path)
    return [{"original_id": f"section-{index}", "title": section["title"], "structured": section, "content": section["content"], "permission": "published", "verification": "published"} for index, section in enumerate(sections, start=1)]


def _count_record_status(report: dict[str, Any], row: dict[str, Any], *, resource_enabled: bool) -> None:
    pending = row.get("verification", "published") not in VERIFIED_STATUS
    restricted = row.get("permission", "published") not in PUBLISHED_PERMISSION
    report["pending_records"] += int(pending)
    report["restricted_records"] += int(restricted)
    report["pending_restricted_overlap"] += int(pending and restricted)
    report["pending_only_records"] += int(pending and not restricted)
    report["restricted_only_records"] += int(restricted and not pending)
    report["eligible_records"] += int(not pending and not restricted)
    report["enabled_records"] += int(resource_enabled and bool(row.get("enabled", True)) and not pending and not restricted)


def import_resources(db: Session, *, mode: str = "all", dry_run: bool = False, relative_path: str | None = None) -> dict[str, Any]:
    root = settings.resources_path
    report = {
        "resources": 0,
        "raw_records": 0,
        "valid_records": 0,
        "duplicate_records": 0,
        "pending_records": 0,
        "restricted_records": 0,
        "pending_restricted_overlap": 0,
        "pending_only_records": 0,
        "restricted_only_records": 0,
        "eligible_records": 0,
        "enabled_records": 0,
        "skipped_resources": 0,
        "failed_records": 0,
        "conflicts": [],
        "errors": [],
    }
    for spec in resource_specs(root):
        if relative_path and spec["relative_path"] != relative_path:
            continue
        if mode not in {"all", spec["scope"], spec["type"].split("_")[0]}:
            continue
        path = root / spec["relative_path"]
        if not path.exists():
            if not spec.get("enabled", False):
                report["skipped_resources"] += 1
                continue
            message = f"缺少资源文件：{spec['relative_path']}"
            report["errors"].append(message)
            report["failed_records"] += 1
            if not dry_run:
                db.rollback()
                raise FileNotFoundError(message)
            continue
        try:
            content = path.read_bytes()
            resource_id = spec.get("resource_id") or _resource_id(spec["relative_path"])
            rows = _entry_rows(spec, path)
            rows = _apply_manifest_approval(spec, rows)
            report["conflicts"].extend(row["conflict"] for row in rows if row.get("conflict"))
            report["resources"] += 1
            report["raw_records"] += len(rows)
            if dry_run:
                for row in rows:
                    report["valid_records"] += 1
                    _count_record_status(report, row, resource_enabled=bool(spec.get("enabled")))
                continue
            resource = db.get(KnowledgeResource, resource_id)
            if resource is None:
                resource = db.scalar(select(KnowledgeResource).where(KnowledgeResource.relative_path == spec["relative_path"], KnowledgeResource.version == "v1"))
                if resource is not None:
                    resource_id = resource.resource_id
            if resource is None:
                resource = KnowledgeResource(resource_id=resource_id, relative_path=spec["relative_path"], version="v1")
                db.add(resource)
            resource.resource_scope = spec["scope"]
            resource.resource_type = spec["type"]
            resource.collection_id = spec.get("collection_id")
            resource.case_id = spec.get("case_id")
            resource.permission_status = spec.get("permission_status") or ("published" if spec["scope"] != "case" else "case_restricted")
            resource.verification_status = spec.get("verification_status") or "PASSED"
            resource.enabled = bool(spec.get("enabled"))
            resource.content_hash = hashlib.sha256(content).hexdigest()
            resource.metadata_json = {
                "applies_to": spec.get("applies_to"),
                "file_name": path.name,
                "source_id": spec.get("source_id", ""),
                "authorization_required": spec.get("authorization_required", False),
                "verification_basis": spec.get("verification_basis", ""),
                "deprecation_reason": spec.get("deprecation_reason", ""),
            }
            # SessionLocal deliberately disables autoflush. Flush the parent
            # resource before adding entries that reference its primary key;
            # PostgreSQL enforces the FK immediately during the transaction.
            db.flush()
            db.execute(delete(KnowledgeEntry).where(KnowledgeEntry.resource_id == resource_id))
            seen: set[str] = set()
            for row in rows:
                report["valid_records"] += 1
                original_id = str(row.get("original_id") or "")
                if original_id in seen:
                    report["duplicate_records"] += 1
                    continue
                seen.add(original_id)
                permission = row.get("permission", "published")
                verification = row.get("verification", "published")
                enabled = bool(spec.get("enabled")) and bool(row.get("enabled", True)) and _is_enabled(permission, verification)
                _count_record_status(report, row, resource_enabled=bool(spec.get("enabled")))
                db.add(
                    KnowledgeEntry(
                        entry_id=f"ke_{uuid4().hex[:16]}",
                        resource_id=resource_id,
                        resource_scope=spec["scope"],
                        entry_type=spec["type"],
                        original_id=original_id,
                        title=str(row.get("title", "")),
                        content=str(row.get("content", "")),
                        structured_json=row.get("structured", {}),
                        source_location=str(row.get("source_location") or f"{path.name}#row-{row.get('_row', '')}"),
                        collection_id=spec.get("collection_id"),
                        case_id=row.get("case_id") or spec.get("case_id"),
                        permission_status=permission,
                        verification_status=verification,
                        enabled=enabled,
                    )
                )
            report["resources"] += 0
        except Exception as exc:  # pragma: no cover - report keeps imports recoverable
            report["failed_records"] += 1
            report["errors"].append(f"{spec['relative_path']}: {exc}")
            if not dry_run:
                db.rollback()
                raise
    if not dry_run:
        try:
            db.commit()
        except Exception:
            db.rollback()
            raise
    return report


def _public_filter(statement: Any) -> Any:
    return statement.where(KnowledgeEntry.enabled.is_(True), KnowledgeEntry.permission_status.in_(PUBLISHED_PERMISSION), KnowledgeEntry.verification_status.in_(VERIFIED_STATUS))


def _natural_id_key(value: str | None) -> list[Any]:
    """Sort identifiers such as DIA-C-01/DLG-023 in human order."""

    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", value or "")]


def _entry_region(row: KnowledgeEntry) -> str:
    structured = row.structured_json or {}
    return str(structured.get("具体地区") or structured.get("地区") or "").strip()


def _region_matches(value: str, region: str) -> bool:
    needle = region.strip().casefold()
    haystack = value.strip().casefold()
    if not needle or not haystack:
        return False
    return needle in haystack or haystack in needle


def browse_professional_entries(
    db: Session,
    *,
    entry_type: str,
    query: str = "",
    region: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[KnowledgeEntry], int, list[str]]:
    """Browse or search published dialect entries with pagination.

    Empty keywords previously produced no rows because ranking only returns
    scored matches.  Default browsing now lists every published entry, and the
    same region filter applies to both browsing and keyword search.
    """

    statement = _public_filter(select(KnowledgeEntry).where(KnowledgeEntry.entry_type == entry_type))
    rows = list(db.scalars(statement).all())
    regions = sorted({value for value in (_entry_region(row) for row in rows) if value})
    filtered = rows
    if region and region.strip():
        filtered = [row for row in rows if _region_matches(_entry_region(row), region)]
    if not query.strip():
        ordered = sorted(filtered, key=lambda row: (_natural_id_key(row.original_id), row.entry_id))
        return ordered[offset : offset + limit], len(ordered), regions
    ranked = _rank_entries(filtered, query, region=region, limit=len(filtered))
    return ranked[offset : offset + limit], len(ranked), regions


def search_dialect_terms(
    db: Session, query: str, *, region: str | None = None, limit: int = 20, offset: int = 0
) -> tuple[list[KnowledgeEntry], int, list[str]]:
    return browse_professional_entries(db, entry_type="dialect_term", query=query, region=region, limit=limit, offset=offset)


def search_parallel_corpus(
    db: Session, query: str, *, region: str | None = None, limit: int = 20, offset: int = 0
) -> tuple[list[KnowledgeEntry], int, list[str]]:
    return browse_professional_entries(db, entry_type="parallel_corpus", query=query, region=region, limit=limit, offset=offset)


def search_terminology(
    db: Session,
    query: str = "",
    *,
    field: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[KnowledgeEntry], int]:
    """Search published professional terminology with optional domain filter."""

    statement = _public_filter(select(KnowledgeEntry).where(KnowledgeEntry.entry_type == "terminology"))
    rows = list(db.scalars(statement).all())
    if field and field.strip():
        needle = field.strip().lower()
        rows = [row for row in rows if needle in str((row.structured_json or {}).get("所属领域", "")).lower()]
    ranked = _rank_entries(rows, query, region=field, limit=max(len(rows), limit + offset)) if query.strip() else sorted(rows, key=lambda row: row.original_id or "")
    total = len(ranked)
    return ranked[offset : offset + limit], total


def terminology_domains(db: Session) -> list[str]:
    rows = db.scalars(_public_filter(select(KnowledgeEntry).where(KnowledgeEntry.entry_type == "terminology"))).all()
    return sorted({str((row.structured_json or {}).get("所属领域", "")).strip() for row in rows if str((row.structured_json or {}).get("所属领域", "")).strip()})


def get_dialect_detail(db: Session, entry_id: str) -> KnowledgeEntry | None:
    row = db.get(KnowledgeEntry, entry_id)
    if row is None or row.entry_type not in {"dialect_term", "parallel_corpus"} or not row.enabled or row.permission_status not in PUBLISHED_PERMISSION or row.verification_status not in VERIFIED_STATUS:
        return None
    return row


def get_terminology_detail(db: Session, entry_id: str) -> KnowledgeEntry | None:
    row = db.get(KnowledgeEntry, entry_id)
    if row is None or row.entry_type != "terminology" or not row.enabled or row.permission_status not in PUBLISHED_PERMISSION or row.verification_status not in VERIFIED_STATUS:
        return None
    return row


def _rank_entries(rows: Iterable[KnowledgeEntry], query: str, *, region: str | None, limit: int) -> list[KnowledgeEntry]:
    normalized = query.strip().lower()
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", normalized))
    terms = ([normalized] if normalized else []) + [chinese[index : index + 2] for index in range(max(0, len(chinese) - 1))]
    terms.extend(re.findall(r"[a-z0-9_]+", normalized))
    result: list[tuple[int, KnowledgeEntry]] = []
    for row in rows:
        haystack = (row.content + " " + json.dumps(row.structured_json, ensure_ascii=False)).lower()
        score = sum(3 if term and term in haystack else 0 for term in terms)
        if region and region.lower() in haystack:
            score += 2
        if score:
            result.append((score, row))
    result.sort(key=lambda item: (-item[0], item[1].original_id or ""))
    return [row for _, row in result[:limit]]


def knowledge_entry_payload(row: KnowledgeEntry) -> dict[str, Any]:
    return {"entry_id": row.entry_id, "original_id": row.original_id, "resource_scope": row.resource_scope, "entry_type": row.entry_type, "title": row.title, "content": row.content, "structured": row.structured_json, "source_location": row.source_location, "collection_id": row.collection_id, "case_id": row.case_id, "permission_status": row.permission_status, "verification_status": row.verification_status}


def list_knowledge_resources(db: Session, *, resource_type: str | None = None) -> list[KnowledgeResource]:
    statement = select(KnowledgeResource).where(KnowledgeResource.enabled.is_(True)).order_by(KnowledgeResource.relative_path)
    if resource_type:
        statement = statement.where(KnowledgeResource.resource_type == resource_type)
    return list(db.scalars(statement).all())


def search_case_entries(db: Session, *, case_id: str, query: str = "", limit: int = 20, include_pending: bool = False) -> list[KnowledgeEntry]:
    statement = select(KnowledgeEntry).where(KnowledgeEntry.resource_scope == "case", KnowledgeEntry.case_id == case_id)
    if not include_pending:
        statement = _public_filter(statement)
    rows = db.scalars(statement.order_by(KnowledgeEntry.original_id)).all()
    if not query.strip():
        return rows[:limit]
    return _rank_entries(rows, query, region=None, limit=limit)


def list_case_profiles(db: Session, *, include_pending: bool = True) -> list[KnowledgeEntry]:
    statement = select(KnowledgeEntry).where(KnowledgeEntry.entry_type == "case_profile")
    if not include_pending:
        statement = _public_filter(statement)
    return list(db.scalars(statement.order_by(KnowledgeEntry.original_id)).all())


def _legacy_rule_text(rule_type: str, *, max_chars: int = 12000) -> str:
    """改造前的规则文件直读实现，保留为兼容回退。"""
    names = {
        "research_design": "调查设计模板与规则.md",
        "dialect_translation": "04-方言转译规则.md",
        "statistics": "统计规则.md",
        "field_dictionary": "字段对照表.md",
    }
    path = settings.resources_path / "knowledge" / "standards" / names.get(rule_type, "")
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")[:max_chars]


def load_rule_text(rule_type: str, *, max_chars: int = 12000) -> str:
    """读取规则文本，并在尾部追加标准注册表中适用规范的加载摘要。

    兼容层（改造方案 C4）：既有调用方签名与行为不变；注册表缺失或加载
    失败时静默降级为原文，不影响 m1 与 runtime 两条链路。
    """
    text = _legacy_rule_text(rule_type, max_chars=max_chars)
    try:
        from app.standards.loader import digest_for

        digest = digest_for(rule_type)
    except Exception:  # noqa: BLE001 - 标准体系异常不得拖垮业务链路
        digest = ""
    if digest:
        return f"{text}\n\n{digest}".strip() if text else digest
    return text
