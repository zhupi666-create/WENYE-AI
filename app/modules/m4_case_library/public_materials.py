"""Case library public-material aggregation.

A single literature/interview document is imported as multiple ``KnowledgeEntry``
rows (one per knowledge-evidence block or dialogue line).  The public case page
must count and display each *document* once, not each evidence row, and must not
treat the project profile, the material registry, or the source index as
independent materials.

This module groups published case entries by ``resource_id`` (one imported file
== one material), merges their evidence fragments, and enriches each material
with the real citation metadata read from the source index.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import KnowledgeEntry
from app.knowledge.service import PUBLISHED_PERMISSION, VERIFIED_STATUS


# entry_type -> public material category (business category, not DB enum).
_MATERIAL_CATEGORY_BY_TYPE: dict[str, str] = {
    "case_literature_document": "literature",
    "case_interview_document": "interview",
    "case_questionnaire_data": "questionnaire",
}

# entry types that are metadata/index files, never shown as independent materials.
_INDEX_ENTRY_TYPES = {"case_profile", "case_material_registry", "case_source_index"}

CATEGORY_LABELS = {
    "literature": "文献资料",
    "interview": "访谈资料",
    "report": "调查报告",
    "questionnaire": "问卷统计",
}

CATEGORY_ORDER = ["literature", "interview", "report", "questionnaire"]


def _is_public(entry: KnowledgeEntry) -> bool:
    return (
        entry.enabled
        and entry.permission_status in PUBLISHED_PERMISSION
        and entry.verification_status in VERIFIED_STATUS
    )


def _clean(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text in {"—", "-", "无", "待补充", "待核", "待核对"} else text


def _source_index_rows(db: Session, case_id: str) -> dict[str, dict[str, Any]]:
    """Map source key (来源ID / 项目来源键) -> source-index row for a case.

    Source IDs in the index are fully-qualified (``TP01-WX-001``) while document
    metadata may record only the short form (``WX-001``).  Keys are registered
    under every form: the full ID, the project key, and the short suffix, so a
    document can always find its citation row.
    """

    rows = db.scalars(
        select(KnowledgeEntry).where(
            KnowledgeEntry.entry_type == "case_source_index",
            KnowledgeEntry.enabled.is_(True),
        )
    ).all()
    index: dict[str, dict[str, Any]] = {}
    for row in rows:
        structured = row.structured_json or {}
        project = str(structured.get("项目ID", "")).strip()
        if project and project != case_id:
            continue
        full_id = str(structured.get("来源ID", "")).strip()
        project_key = str(structured.get("项目来源键", "")).strip()
        linked = str(structured.get("关联资料ID", "")).strip()
        keys = {full_id, project_key, linked}
        # short form: strip a leading "TPxx-" prefix and a trailing "-Fxx" is kept as-is
        short = full_id.split("-", 1)[1] if full_id.startswith(("TP",)) and "-" in full_id else ""
        if short:
            keys.add(short)
        for key in keys:
            if key:
                index.setdefault(key, structured)
    return index


def _material_category(entry_type: str, structured: dict[str, Any]) -> str:
    if entry_type in _MATERIAL_CATEGORY_BY_TYPE:
        return _MATERIAL_CATEGORY_BY_TYPE[entry_type]
    # Some legacy/report documents are imported as literature but describe a survey report.
    doc = structured.get("document") or {}
    material_type = str(doc.get("资料类型", "") or structured.get("资料类型", ""))
    if "报告" in material_type or "调研" in material_type:
        return "report"
    return "literature"


def _citation_from_index(index_row: dict[str, Any] | None, structured: dict[str, Any]) -> dict[str, str]:
    """Read real author/source/year/pages/link from the source index, never invent.

    ``publisher`` is the bibliographic source (journal/periodical name plus issue),
    taken from the document's own metadata when the index does not carry it.
    ``doi``/``link`` reflect only what the index records; when the index says
    "待补充" they stay "待补充" rather than being substituted with an internal path.
    """

    doc = structured.get("document") or {}
    src = index_row or {}
    author = _clean(src.get("作者或发布机构")) or _clean(doc.get("作者/机构")) or _clean(doc.get("作者")) or "待补充"
    year = _clean(src.get("发布时间")) or _clean(doc.get("发表年份")) or "待补充"
    source_type = _clean(src.get("来源类型")) or _clean(doc.get("资料类型")) or "待补充"
    pages = _clean(src.get("页码或位置")) or _clean(doc.get("页码范围")) or "待补充"
    doi = _clean(src.get("来源地址或DOI")) or "待补充"
    link = doi if doi.startswith("http") else ""
    publisher = _clean(doc.get("出版来源")) or _clean(src.get("来源名称")) or "待补充"
    return {
        "author": author,
        "year": year,
        "source_type": source_type,
        "publisher": publisher,
        "doi": doi,
        "pages": pages,
        "link": link,
    }


def list_public_materials(db: Session, case_id: str) -> list[dict[str, Any]]:
    """Return published materials for a case, one entry per imported document."""

    rows = db.scalars(
        select(KnowledgeEntry).where(
            KnowledgeEntry.resource_scope == "case",
            KnowledgeEntry.case_id == case_id,
            KnowledgeEntry.entry_type.notin_(list(_INDEX_ENTRY_TYPES)),
        ).order_by(KnowledgeEntry.original_id)
    ).all()

    index = _source_index_rows(db, case_id)
    grouped: dict[str, list[KnowledgeEntry]] = defaultdict(list)
    for row in rows:
        grouped[row.resource_id].append(row)

    materials: list[dict[str, Any]] = []
    for resource_id, entries in grouped.items():
        if not any(_is_public(e) for e in entries):
            continue
        public_entries = [e for e in entries if _is_public(e)]
        first = public_entries[0]
        structured = first.structured_json or {}
        doc = structured.get("document") or {}
        category = _material_category(first.entry_type, structured)
        # source key: prefer 来源ID from document, fall back to original_id prefix
        source_id = _clean(doc.get("来源ID")) or _clean(structured.get("来源ID")) or _clean(doc.get("访谈ID"))
        index_row = index.get(f"{case_id}/{source_id}") or index.get(source_id)
        citation = _citation_from_index(index_row, structured)

        # Merge knowledge fragments into a single body, preserving order.
        fragments = []
        for e in public_entries:
            frag = e.structured_json or {}
            evidence = frag.get("evidence") or {}
            piece = {
                "evidence_id": e.original_id,
                "title": e.title,
                "content": e.content,
                "quote": evidence.get("原文摘录", "") or frag.get("original_excerpt", ""),
                "page": evidence.get("原文位置", "") or evidence.get("原文位置/页码", ""),
                "knowledge_category": evidence.get("知识类别", ""),
            }
            fragments.append(piece)

        title = _clean(doc.get("文献名称")) or _clean(doc.get("资料名称")) or first.title or source_id or first.original_id
        materials.append(
            {
                "material_id": resource_id,
                "case_id": case_id,
                "category": category,
                "category_label": CATEGORY_LABELS.get(category, category),
                "title": title,
                "source_id": source_id,
                "entry_type": first.entry_type,
                "author": citation["author"],
                "year": citation["year"],
                "source_type": citation["source_type"],
                "publisher": citation["publisher"],
                "doi": citation["doi"],
                "pages": citation["pages"],
                "link": citation["link"],
                "abstract": _clean(structured.get("abstract")) or _clean(doc.get("内容摘要")) or "",
                "usage_notes": _clean(structured.get("usage_notes")) or "",
                "verification_status": first.verification_status,
                "permission_status": first.permission_status,
                "project_name": _clean(doc.get("项目名称")) or "",
                "document": doc,
                "fragments": fragments,
                "fragment_count": len(fragments),
            }
        )

    order = {label: i for i, label in enumerate(CATEGORY_ORDER)}
    materials.sort(key=lambda m: (order.get(m["category"], 99), m["source_id"] or "", m["title"]))
    return materials


def public_materials_summary(db: Session, case_id: str) -> dict[str, Any]:
    """Grouped summary for the tab bar: per-category counts + total."""

    materials = list_public_materials(db, case_id)
    counts: dict[str, int] = {category: 0 for category in CATEGORY_ORDER}
    for material in materials:
        counts[material["category"]] = counts.get(material["category"], 0) + 1
    categories = [
        {"category": category, "label": CATEGORY_LABELS[category], "count": counts.get(category, 0)}
        for category in CATEGORY_ORDER
    ]
    return {
        "case_id": case_id,
        "total": len(materials),
        "categories": categories,
        "materials": materials,
    }


def get_public_material(db: Session, case_id: str, material_id: str) -> dict[str, Any] | None:
    material = next(
        (m for m in list_public_materials(db, case_id) if m["material_id"] == material_id),
        None,
    )
    return material
