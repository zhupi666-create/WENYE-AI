"""标准注册表与加载层测试（docs/标准体系改造方案.md C1—C4）。"""

import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.knowledge.service import _legacy_rule_text, load_rule_text
from app.main import app
from app.standards.loader import _extract_digest, digest_for, snapshot
from app.standards.registry import get_standard, list_standards, resolve

client = TestClient(app)

STANDARDS_DIR = settings.resources_path / "knowledge" / "standards"


# ---------- 注册表读取 ----------

def test_registry_loads_all_six_standards() -> None:
    docs = list_standards()
    ids = [doc.standard_id for doc in docs]
    assert ids == [f"WY-FIELD-0{i}" for i in range(1, 7)]
    assert all(doc.version == "1.0.0" for doc in docs)


def test_registry_entries_have_checksum_for_existing_files() -> None:
    doc = get_standard("WY-FIELD-01")
    assert doc is not None and doc.file_exists
    expected = hashlib.sha256((STANDARDS_DIR / "01_AI辅助田野调查总体规范.md").read_bytes()).hexdigest()[:16]
    assert doc.checksum == expected


def test_xlsx_rubric_is_not_registered() -> None:
    # 07 质量评价标准仅作人工评审，不进入标准注册表，也不参与任何任务注入
    assert get_standard("WY-FIELD-07") is None
    for task in ("qualitative", "quantitative", "research_design", "artifact_generation", "quality_evaluation"):
        assert all(d.standard_id != "WY-FIELD-07" for d in resolve(task))


def test_get_standard_unknown_returns_none() -> None:
    assert get_standard("WY-FIELD-99") is None


# ---------- 任务解析与状态过滤 ----------

def test_resolve_qualitative_matches_expected_standards() -> None:
    ids = [doc.standard_id for doc in resolve("qualitative")]
    assert ids == ["WY-FIELD-01", "WY-FIELD-03", "WY-FIELD-06"]


def test_resolve_unknown_task_returns_empty() -> None:
    assert resolve("nonexistent_task") == []


def test_inactive_status_is_filtered(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    registry_file = tmp_path / "registry.json"
    registry_file.write_text(json.dumps({
        "registry_version": "v1",
        "standards": [
            {"standard_id": "WY-TEST-01", "title": "草案规范", "version": "0.1.0", "status": "草案",
             "path": "knowledge/standards/01_AI辅助田野调查总体规范.md", "applies_to": ["qualitative"]},
            {"standard_id": "WY-TEST-02", "title": "生效规范", "version": "1.0.0", "status": "生效",
             "path": "knowledge/standards/01_AI辅助田野调查总体规范.md", "applies_to": ["qualitative"]},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("app.standards.registry._registry_path", lambda: registry_file)
    ids = [doc.standard_id for doc in resolve("qualitative")]
    assert ids == ["WY-TEST-02"]


def test_missing_registry_file_degrades_to_empty(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr("app.standards.registry._registry_path", lambda: tmp_path / "missing.json")
    assert list_standards() == []
    assert resolve("qualitative") == []
    assert digest_for("qualitative") == ""


def test_missing_standard_file_is_skipped(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    registry_file = tmp_path / "registry.json"
    registry_file.write_text(json.dumps({
        "registry_version": "v1",
        "standards": [
            {"standard_id": "WY-TEST-GONE", "title": "文件缺失", "version": "1.0.0", "status": "试行",
             "path": "knowledge/standards/不存在的文件.md", "applies_to": ["qualitative"]},
            {"standard_id": "WY-TEST-OK", "title": "正常", "version": "1.0.0", "status": "试行",
             "path": "knowledge/standards/03_定性研究分析规范与输出模板.md", "applies_to": ["qualitative"]},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("app.standards.registry._registry_path", lambda: registry_file)
    ids = [doc.standard_id for doc in resolve("qualitative")]
    assert ids == ["WY-TEST-OK"]


# ---------- 摘要提取与预算 ----------

def test_extract_digest_from_real_standard() -> None:
    text = (STANDARDS_DIR / "03_定性研究分析规范与输出模板.md").read_text(encoding="utf-8")
    digest = _extract_digest(text)
    assert "人工" in digest and "编码" in digest
    assert "## 第一章" not in digest  # 摘要止于下一节标题


def test_extract_digest_missing_section_returns_empty() -> None:
    assert _extract_digest("# 没有摘要的文档\n\n正文。") == ""


def test_digest_for_qualitative_contains_header_and_standards() -> None:
    digest = digest_for("qualitative")
    assert digest.startswith("【本次任务适用规范：")
    assert "WY-FIELD-01" in digest and "WY-FIELD-03" in digest and "WY-FIELD-06" in digest


def test_digest_budget_truncation_is_announced() -> None:
    digest = digest_for("qualitative", budget=400)
    assert digest  # 至少第一份装得下或有提示
    assert "其余适用规范未加载" in digest


def test_snapshot_contains_id_version_checksum() -> None:
    snap = snapshot("quantitative")
    assert [item["standard_id"] for item in snap] == ["WY-FIELD-01", "WY-FIELD-04", "WY-FIELD-06"]
    assert all(item["version"] and item["checksum"] for item in snap)


# ---------- 兼容层 ----------

def test_legacy_rule_text_unchanged() -> None:
    text = _legacy_rule_text("research_design")
    assert "调查" in text  # 原规则文件内容仍在


def test_load_rule_text_appends_digest_and_keeps_legacy() -> None:
    combined = load_rule_text("research_design")
    legacy = _legacy_rule_text("research_design")
    assert legacy in combined
    assert "【本次任务适用规范：" in combined
    assert "WY-FIELD-01" in combined


def test_load_rule_text_degrades_when_registry_missing(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr("app.standards.registry._registry_path", lambda: tmp_path / "missing.json")
    assert load_rule_text("research_design") == _legacy_rule_text("research_design")


def test_load_rule_text_unmapped_type_has_no_digest() -> None:
    # dialect_translation 未登记适用标准，行为与改造前完全一致
    assert load_rule_text("dialect_translation") == _legacy_rule_text("dialect_translation")


# ---------- 接口 ----------

def test_standards_endpoint_lists_all() -> None:
    response = client.get("/api/v1/standards")
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 6
    assert payload["standards"][0]["standard_id"] == "WY-FIELD-01"
    assert all(item["standard_id"] != "WY-FIELD-07" for item in payload["standards"])


def test_standards_endpoint_filters_by_task() -> None:
    payload = client.get("/api/v1/standards", params={"task": "qualitative"}).json()
    assert [item["standard_id"] for item in payload["standards"]] == ["WY-FIELD-01", "WY-FIELD-03", "WY-FIELD-06"]


def test_standards_digest_endpoint_shows_injected_text() -> None:
    payload = client.get("/api/v1/standards/artifact_generation/digest").json()
    assert payload["snapshot"]
    assert payload["digest"].startswith("【本次任务适用规范：")
    assert "WY-FIELD-05" in payload["digest"]


# ---------- 分析链路快照（C8 第二处） ----------

def test_standard_snapshot_helper_maps_analysis_type() -> None:
    from app.modules.m3_analysis_artifacts.service import _standard_snapshot

    snap = _standard_snapshot("qualitative")
    assert [item["standard_id"] for item in snap] == ["WY-FIELD-01", "WY-FIELD-03", "WY-FIELD-06"]
    assert _standard_snapshot("research_guidance") is None   # 无适用规范 → 返回 None
    assert _standard_snapshot(None) is None


def test_analysis_run_creates_with_snapshot() -> None:
    from app.core.database import SessionLocal
    from app.core.db_models import Project, User
    from app.modules.m3_analysis_artifacts.service import create_analysis
    from app.schemas.v2 import AnalysisCreateRequest

    with SessionLocal() as db:
        user = User(user_id="u_std_snap", email="std_snap@example.com")
        db.add(user); db.flush()
        project = Project(project_id="prj_std_snap", name="规范快照测试", owner_user_id="u_std_snap")
        from app.core.db_models import Source, SourceVersion, Segment
        db.add(project); db.flush()
        source = Source(source_id="s_std", project_id=project.project_id, owner_user_id=user.user_id,
                        resource_scope="project", source_type="interview", title="访谈")
        db.add(source); db.flush()
        version = SourceVersion(source_version_id="v_std", source_id=source.source_id, file_name="访谈.txt",
                                storage_key="test", content_hash="test", process_status="READY")
        db.add(version); db.flush()
        db.add(Segment(segment_id="seg_std", source_version_id=version.source_version_id,
                       ordinal=1, original_text="受访者：周末排练。"))
        db.flush()
        request = AnalysisCreateRequest(
            analysis_type="qualitative",
            source_version_ids=[version.source_version_id],
            research_question="测试",
        )
        run = create_analysis(db, user.user_id, project, request, commit=False)
        assert run.standard_snapshot is not None
        assert [item["standard_id"] for item in run.standard_snapshot] == ["WY-FIELD-01", "WY-FIELD-03", "WY-FIELD-06"]
        db.rollback()
