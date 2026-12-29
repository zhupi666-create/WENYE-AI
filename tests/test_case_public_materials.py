"""Tests for the case-library public material aggregation.

The public case page must count and display independent documents, not the
individual knowledge-evidence fragments that each document is imported as.
"""

from __future__ import annotations

from app.core.database import SessionLocal, init_db
from app.knowledge.service import import_resources
from app.modules.m4_case_library.public_materials import (
    CATEGORY_LABELS,
    get_public_material,
    list_public_materials,
    public_materials_summary,
)


def _seeded_db():
    init_db()
    with SessionLocal() as db:
        import_resources(db)
    return SessionLocal


def test_tp01_literature_count_matches_public_documents() -> None:
    """TP01 should expose 5 public documents, not the 39 evidence rows.

    WX-002（峡江滩险志/东湖县志摘录）在来源索引中三项许可均为“允许”，
    2026-12-07 按授权结论放开，因此由 4 份变为 5 份。
    """
    with _seeded_db()() as db:
        materials = list_public_materials(db, "TP01")
    literature = [m for m in materials if m["category"] == "literature"]
    assert len(literature) == 5
    # No evidence fragment is treated as its own material.
    assert all(m["category"] == "literature" for m in materials)


def test_tp01_material_has_real_citation_not_internal_path() -> None:
    """Citation metadata must come from the source index, not internal paths."""
    with _seeded_db()() as db:
        materials = list_public_materials(db, "TP01")
    first = next(m for m in materials if m["source_id"] == "WX-001")
    assert first["author"] == "韩红宇"
    assert first["year"] == "2012"
    assert "57" in first["pages"]
    # Source location never leaks an internal path or row marker.
    for field in ("author", "publisher", "doi", "pages"):
        value = str(first.get(field, ""))
        assert "case_catalog" not in value
        assert "资料来源索引" not in value
        assert "#row-" not in value


def test_tp01_detail_merges_fragments_into_one_document() -> None:
    """One document with 7 evidence blocks is presented as a single material."""
    with _seeded_db()() as db:
        materials = list_public_materials(db, "TP01")
    first = next(m for m in materials if m["source_id"] == "WX-001")
    assert first["fragment_count"] == 7
    assert first["material_id"]  # has a stable id for detail lookup
    # Detail lookup resolves the same document.
    with _seeded_db()() as db:
        detail = get_public_material(db, "TP01", first["material_id"])
    assert detail is not None
    assert detail["title"] == first["title"]
    assert len(detail["fragments"]) == 7


def test_tp10_only_source_index_authorized_materials_are_public() -> None:
    """TP10 公开 5 份访谈 + 4 篇文献，全部有来源索引记录。

    2026-12-07 按来源索引授权结论放开 Z02-W01—W04；同日补齐 F01—F05
    的索引行（三项许可均记录为“允许”）后，5 份脱敏访谈全部可公开。
    """
    with _seeded_db()() as db:
        summary = public_materials_summary(db, "TP10")
    categories = {c["category"]: c["count"] for c in summary["categories"]}
    assert categories["interview"] == 5
    assert categories["literature"] == 4
    ids = sorted(m["source_id"] for m in summary["materials"])
    assert ids == [
        "TP10-F01",
        "TP10-F02",
        "TP10-F03",
        "TP10-F04",
        "TP10-F05",
        "TP10-Z02-W01",
        "TP10-Z02-W02",
        "TP10-Z02-W03",
        "TP10-Z02-W04",
    ]


def test_tp12_interview_is_public_with_citation_from_source_index() -> None:
    """TP12-F01 补齐索引后可见，且引用信息来自索引而非内部路径。"""
    with _seeded_db()() as db:
        materials = list_public_materials(db, "TP12")
    interviews = [m for m in materials if m["category"] == "interview"]
    assert [m["source_id"] for m in interviews] == ["TP12-F01"]
    assert interviews[0]["author"] == "访谈者：项目组；受访人：受访者01"
    assert interviews[0]["year"] == "2026-09（据文件名）"


def test_index_files_are_not_counted_as_materials() -> None:
    """Project profile, registry, and source index never appear as materials."""
    with _seeded_db()() as db:
        materials = list_public_materials(db, "TP01")
    entry_types = {m["entry_type"] for m in materials}
    assert entry_types == {"case_literature_document"}
    assert "case_profile" not in entry_types
    assert "case_material_registry" not in entry_types
    assert "case_source_index" not in entry_types


def test_category_labels_are_chinese() -> None:
    assert CATEGORY_LABELS == {
        "literature": "文献资料",
        "interview": "访谈资料",
        "report": "调查报告",
        "questionnaire": "问卷统计",
    }
