from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.agent.router import classify_intent
from app.core.config import PROJECT_ROOT, settings
from app.core.database import Base, _enable_sqlite_foreign_keys
from app.core.db_models import KnowledgeEntry, KnowledgeResource
from app.knowledge.service import _apply_manifest_approval, _entry_rows, import_resources, parse_tables, resource_specs, search_terminology
from app.knowledge.case_parser import parse_interview_document, parse_literature_document, parse_material_registry, parse_source_index


def test_dialect_markdown_html_table_is_structured() -> None:
    path = PROJECT_ROOT / "resources" / "knowledge" / "dialect" / "01地域方言词汇表.md"
    rows = parse_tables(path)
    assert len(rows) == 130
    assert rows[0]["词条ID"] == "DIA-C-01"
    assert rows[0]["原词"]
    assert rows[0]["权限"] == "公开资料"


def test_fieldwork_terminology_table_uses_term_id_and_name() -> None:
    path = PROJECT_ROOT / "resources" / "knowledge" / "terminology" / "田野调查专业术语表.md"
    rows = parse_tables(path)
    assert len(rows) == 18
    assert rows[0]["术语ID"] == "TERM-001"
    parsed = _entry_rows({"scope": "professional", "type": "terminology"}, path)
    assert parsed[0]["original_id"] == "TERM-001"
    assert parsed[0]["title"] == "非遗田野调查"
    assert parsed[0]["permission"] == "公开资料"
    assert parsed[0]["verification"].startswith("已核对出处")


def test_manifest_only_contains_authorized_markdown_resources() -> None:
    specs = resource_specs()
    paths = {item["relative_path"] for item in specs}
    assert all(not path.endswith(".xlsx") for path in paths)
    assert all("试点访谈" not in path for path in paths)
    assert "knowledge/dialect/01地域方言词汇表.md" in paths
    assert "knowledge/terminology/田野调查专业术语表.md" in paths
    assert "cases/baijiezhiyi/project_profiles/case_catalog.json" in paths


def test_terminology_search_is_published_and_filterable() -> None:
    from app.core.database import SessionLocal, init_db

    init_db()
    with SessionLocal() as db:
        rows, total = search_terminology(db, "质性编码")
        assert total >= 1
        assert rows[0].title == "质性编码"
        filtered, filtered_total = search_terminology(db, "", field="非遗著录")
        assert filtered_total >= 1
        assert all(item.structured_json.get("所属领域") == "非遗著录" for item in filtered)


def test_dialect_request_uses_dedicated_route_without_project() -> None:
    route = classify_intent("请根据惠州话解释这个方言词")
    assert route["intent"] == "dialect_translation"
    assert route["module"] == "M2"
    assert route["requires_project"] is False


def test_terminology_request_uses_knowledge_route_without_project() -> None:
    route = classify_intent("请解释专业术语：质性编码")
    assert route["intent"] == "terminology_lookup"
    assert route["module"] == "M2"
    assert route["requires_project"] is False


def test_future_literature_document_is_split_by_evidence_id(tmp_path: Path) -> None:
    path = tmp_path / "WX-001_demo.md"
    path.write_text(
        """# 示例文献\n\n## 一、文献基本信息\n\n| 字段 | 内容 |\n|---|---|\n| 项目ID | TP01 |\n| 项目名称 | 峡江号子 |\n| 来源ID | WX-001 |\n| 文献名称 | 示例文献 |\n| 使用权限 | 公开资料 |\n| 云端使用许可 | 允许 |\n| 第三方模型处理许可 | 允许 |\n| 核验状态 | 已核验 |\n\n## 二、文献摘要\n摘要。\n\n## 三、关键知识证据\n\n### WX-001-E01｜历史\n\n- 知识类别：历史\n- 内容性质：文献归纳\n- 原文位置：第1页\n- 核验状态：已核验\n\n**知识内容：**\n\n峡江位于长江三峡。\n\n**原文摘录（可选）：**\n\n> 原文。\n""",
        encoding="utf-8",
    )
    rows = parse_literature_document(path)
    assert len(rows) == 1
    assert rows[0]["original_id"] == "WX-001-E01"
    assert rows[0]["structured"]["content_nature"] == "文献归纳"
    assert rows[0]["structured"]["abstract"] == "摘要。"
    assert rows[0]["case_id"] == "TP01"
    assert rows[0]["source_id"] == "WX-001"
    assert rows[0]["source_location"] == "第1页"


def test_case_parser_accepts_inline_evidence_and_interview_tables(tmp_path: Path) -> None:
    literature = tmp_path / "inline.md"
    literature.write_text(
        """# 示例文献

## 一、文献基本信息
| 字段 | 内容 |
|---|---|
| 项目ID | TP01 |
| 来源ID | WX-001 |
| 文献名称 | 示例文献 |
| 使用权限 | 允许 |
| 云端使用许可 | 允许 |
| 第三方模型处理许可 | 允许 |
| 核验状态 | 已核验 |

## 三、关键知识证据
### [来源ID]-E01｜主题
- 知识类别：历史
- 知识内容：行内证据内容。
""",
        encoding="utf-8",
    )
    rows = parse_literature_document(literature)
    assert rows[0]["original_id"] == "WX-001-E01"
    assert rows[0]["content"] == "行内证据内容。"

    interview = tmp_path / "interview.md"
    interview.write_text(
        """# TP01-F01 脱敏访谈记录
| 字段 | 内容 |
|---|---|
| 访谈ID | TP01-F01 |
| 项目ID | TP01 |
| 使用权限 | 待确认 |
| 云端使用许可 | 待确认 |
| 第三方模型处理许可 | 待确认 |
| 核验状态 | 待核验 |

| 对话编号 | 角色 | 原始表述 |
|---|---|---|
| D01 | 受访者 | 内容 |
""",
        encoding="utf-8",
    )
    interview_rows = parse_interview_document(interview)
    assert interview_rows[0]["original_id"] == "TP01-F01-D01"
    assert interview_rows[0]["enabled"] is False


def test_manifest_approval_promotes_verification_without_widening_permission() -> None:
    rows = [
        {
            "permission": "published",
            "verification": "部分已核验",
            "enabled": False,
            "structured": {"document": {"云端使用许可": "允许", "第三方模型处理许可": "允许"}},
        },
        {"permission": "待确认", "verification": "部分已核验", "enabled": False, "structured": {}},
    ]
    result = _apply_manifest_approval(
        {"permission_status": "published", "verification_status": "PASSED"}, rows
    )
    assert result[0]["verification"] == "PASSED"
    assert result[0]["enabled"] is True
    assert result[1]["verification"] == "PASSED"
    assert result[1]["permission"] == "待确认"
    assert result[1]["enabled"] is False


def test_future_indexes_validate_duplicate_ids(tmp_path: Path) -> None:
    source = tmp_path / "sources.md"
    source.write_text("| 来源ID | 资料类型 | 资料名称 | 使用权限 | 核验状态 |\n|---|---|---|---|---|\n| WX-001 | 论文 | 示例 | 公开资料 | 已核验 |\n", encoding="utf-8")
    assert parse_source_index(source)[0]["original_id"] == "WX-001"
    registry = tmp_path / "registry.md"
    registry.write_text("| 资料ID | 项目ID | 来源ID | 资料名称 | 接入状态 |\n|---|---|---|---|---|\n| TP01-Z01 | TP01 | WX-001 | 示例 | 待接入 |\n", encoding="utf-8")
    assert parse_material_registry(registry)[0]["original_id"] == "TP01-Z01"


def test_literature_and_source_index_conflict_is_reported(tmp_path: Path) -> None:
    case_root = tmp_path / "baijiezhiyi"
    literature_dir = case_root / "literature" / "TP01_示例"
    index_dir = case_root / "indexes"
    literature_dir.mkdir(parents=True)
    index_dir.mkdir(parents=True)
    document = literature_dir / "WX-001_示例.md"
    document.write_text(
        """# 文献\n\n## 一、文献基本信息\n\n| 字段 | 内容 |\n|---|---|\n| 项目ID | TP01 |\n| 来源ID | WX-001 |\n| 文献名称 | 文献原名 |\n| 使用权限 | 公开资料 |\n| 云端使用许可 | 允许 |\n| 第三方模型处理许可 | 允许 |\n| 核验状态 | 已核验 |\n\n## 二、文献摘要\n摘要。\n\n## 三、关键知识证据\n\n### WX-001-E01｜主题\n\n- 知识类别：历史\n- 内容性质：文献归纳\n- 原文位置：第1页\n- 核验状态：已核验\n\n**知识内容：**\n\n内容。\n""",
        encoding="utf-8",
    )
    (index_dir / "资料来源索引.md").write_text(
        "| 来源ID | 资料类型 | 资料名称 | 使用权限 | 核验状态 |\n|---|---|---|---|---|\n| WX-001 | 论文 | 索引中的不同名称 | 公开资料 | 已核验 |\n",
        encoding="utf-8",
    )
    rows = _entry_rows({"type": "case_literature_document"}, document)
    assert rows[0]["enabled"] is False
    assert "文献名称" in rows[0]["conflict"]


def test_case_catalog_records_verified_and_authorized() -> None:
    import json

    catalog = json.loads((PROJECT_ROOT / "resources/cases/baijiezhiyi/project_profiles/case_catalog.json").read_text(encoding="utf-8"))
    assert len(catalog) == 12
    assert {item["verification_status"] for item in catalog} == {"PASSED"}
    assert {item["permission_status"] for item in catalog} == {"published"}
    assert all(item["authorized"] is True for item in catalog)
    assert all(item["enabled"] is True for item in catalog)


def test_legacy_case_summary_is_archived_and_not_published() -> None:
    """旧版汇总稿只保留归档副本，发布清单里不再保留这条死记录。"""

    import json

    resources_path = PROJECT_ROOT / "resources/cases/baijiezhiyi/literature/试点文献摘录_长江峡江号子为例.md"
    archive_path = PROJECT_ROOT / "storage/knowledge_archive/cases/baijiezhiyi/literature/试点文献摘录_长江峡江号子为例.md"
    manifest = json.loads((PROJECT_ROOT / "resources/manifest.json").read_text(encoding="utf-8"))
    assert not resources_path.exists()
    assert archive_path.exists()
    assert [item for item in manifest["resources"] if item.get("resource_type") == "case_literature_legacy"] == []
    assert not any(item.get("resource_id") == "res_case_literature_legacy" for item in manifest["resources"])


def test_first_import_and_repeat_import_respect_sqlite_foreign_keys(tmp_path: Path, monkeypatch) -> None:
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "demo.md").write_text("## 研究规则\n\n公开规则内容。\n", encoding="utf-8")
    (resources / "manifest.json").write_text(
        '{"resources":[{"resource_id":"res_demo","resource_scope":"professional","resource_type":"demo","relative_path":"demo.md","version":"v1","permission_status":"published","verification_status":"PASSED","enabled":true}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "resources_root", str(resources))
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    Base.metadata.create_all(engine)

    TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with TestSession() as db:
        first = import_resources(db)
        assert first["enabled_records"] == 1
        assert db.scalar(select(KnowledgeResource.resource_id)) == "res_demo"
        assert db.scalar(select(KnowledgeEntry.entry_id)) is not None

        second = import_resources(db)
        assert second["duplicate_records"] == 0
        assert db.scalar(select(KnowledgeResource.resource_id)) == "res_demo"
        assert len(db.scalars(select(KnowledgeEntry)).all()) == 1


def test_failed_formal_import_rolls_back_parent_and_child_rows(tmp_path: Path, monkeypatch) -> None:
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "demo.md").write_text("## 研究规则\n\n公开规则内容。\n", encoding="utf-8")
    (resources / "manifest.json").write_text(
        '{"resources":['
        '{"resource_id":"res_demo","resource_scope":"professional","resource_type":"demo","relative_path":"demo.md","version":"v1","permission_status":"published","verification_status":"PASSED","enabled":true},'
        '{"resource_id":"res_missing","resource_scope":"professional","resource_type":"demo","relative_path":"missing.md","version":"v1","permission_status":"published","verification_status":"PASSED","enabled":true}'
        ']}',
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "resources_root", str(resources))
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    Base.metadata.create_all(engine)

    TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with TestSession() as db:
        with pytest.raises(FileNotFoundError):
            import_resources(db)
        assert db.scalar(select(KnowledgeResource.resource_id)) is None
        assert db.scalar(select(KnowledgeEntry.entry_id)) is None
