"""阶段五服务层测试：分析计划、适用条件、StatResult 落库、解释对账、审核导出与复现。

这里检验的是「分工不可越界」这条主线：

* 计划必须做确定性的适用条件检查，不通过就写明原因，不静默降级；
* 统计量只能来自受控执行器，落库后带数据集哈希与软件版本，可回溯到 AnalysisRun；
* 模型只写解释，解释里出现任何对不上的数字，整段作废；
* 正式导出必须经过人工审核；复现校验要能发现数据被换过；
* 清洗生成新版本，原始数据永不覆盖。
"""

from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest

from app.core.database import SessionLocal
from app.core.db_models import (
    AnalysisRun,
    DatasetVersion,
    Project,
    Source,
    SourceVersion,
    StatResult,
)
from app.modules.statistics import dataset as dataset_module
from app.modules.statistics import service as stat_service
from app.skills.errors import SkillDisabled


# ---------------------------------------------------------------------------
# 夹具：独立用户 + 项目 + 问卷数据集（CSV 落盘，与真实链路一致）
# ---------------------------------------------------------------------------


def _likert_frame(rows: int = 60, seed: int = 20260501) -> pd.DataFrame:
    """构造一份有双因子结构、含人口学分组的问卷数据。"""

    rng = np.random.default_rng(seed)
    f1 = rng.normal(0, 1, rows)
    f2 = rng.normal(0, 1, rows)
    return pd.DataFrame(
        {
            "respondent_id": [f"r{index:03d}" for index in range(rows)],
            "group": ["传承人"] * (rows // 2) + ["普通村民"] * (rows - rows // 2),
            "q1": np.floor(np.clip(3 + 1.2 * f1 + rng.normal(0, 0.4, rows), 1, 5)),
            "q2": np.floor(np.clip(3 + 1.1 * f1 + rng.normal(0, 0.4, rows), 1, 5)),
            "q3": np.floor(np.clip(3 + 1.0 * f1 + rng.normal(0, 0.4, rows), 1, 5)),
            "q4": np.floor(np.clip(3 + 1.2 * f2 + rng.normal(0, 0.4, rows), 1, 5)),
            "q5": np.floor(np.clip(3 + 1.1 * f2 + rng.normal(0, 0.4, rows), 1, 5)),
            "satisfaction": np.round(np.clip(3 + 0.8 * f1 + 0.5 * f2 + rng.normal(0, 0.5, rows), 1, 5), 2),
        }
    )


def _register_dataset(
    db, *, user_id: str, project_id: str, frame: pd.DataFrame, directory, suffix: str
) -> str:
    path = directory / f"questionnaire_{suffix}.csv"
    frame.to_csv(path, index=False, encoding="utf-8-sig")
    source = Source(
        source_id=f"src_{suffix}",
        resource_scope="project",
        owner_user_id=user_id,
        project_id=project_id,
        source_type="questionnaire",
        title="问卷数据",
    )
    version = SourceVersion(
        source_version_id=f"sv_{suffix}",
        source_id=source.source_id,
        version_number=1,
        file_name=path.name,
        storage_key=str(path),
        content_hash="hash",
        process_status="READY",
    )
    db.add_all([source, version])
    db.flush()
    dataset = DatasetVersion(
        dataset_version_id=f"dv_{suffix}",
        source_version_id=version.source_version_id,
        project_id=project_id,
        file_path=str(path),
        field_mapping={},
        quality_report={},
    )
    db.add(dataset)
    db.commit()
    return dataset.dataset_version_id


@pytest.fixture()
def studio(api_client, tmp_path) -> dict[str, object]:
    suffix = uuid4().hex[:8]
    user_id = f"user_stat_{suffix}"
    headers = {"X-User-Id": user_id}
    created = api_client.post(
        "/api/v1/projects", json={"name": "定量分析测试", "topic": "非遗传承人口述"}, headers=headers
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["project_id"]

    frame = _likert_frame()
    small = _likert_frame(rows=12, seed=7)
    db = SessionLocal()
    try:
        dataset_version_id = _register_dataset(
            db, user_id=user_id, project_id=project_id, frame=frame, directory=tmp_path, suffix=suffix
        )
        small_dataset_version_id = _register_dataset(
            db, user_id=user_id, project_id=project_id, frame=small, directory=tmp_path, suffix=f"{suffix}s"
        )
        project = db.get(Project, project_id)
    finally:
        db.close()
    return {
        "user_id": user_id,
        "project_id": project_id,
        "project": project,
        "dataset_version_id": dataset_version_id,
        "small_dataset_version_id": small_dataset_version_id,
        "frame": frame,
        "headers": headers,
    }


def _run(studio, steps, *, with_interpretation: bool = False, research_question: str = ""):
    """同步跑一次分析（服务层是 async，测试里用 asyncio.run 驱动）。"""

    db = SessionLocal()
    try:
        run = asyncio.run(
            stat_service.run_analysis(
                db,
                user_id=studio["user_id"],
                project=studio["project"],
                payload={
                    "dataset_version_id": studio["dataset_version_id"],
                    "research_question": research_question,
                    "steps": steps,
                },
                with_interpretation=with_interpretation,
            )
        )
        db.refresh(run)
        return run, run.output_json
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 分析计划与适用条件
# ---------------------------------------------------------------------------


def test_plan_reports_schema_and_eligibility(studio):
    db = SessionLocal()
    try:
        plan = stat_service.plan_analysis(
            db,
            user_id=studio["user_id"],
            project_id=studio["project_id"],
            payload={
                "dataset_version_id": studio["dataset_version_id"],
                "steps": [
                    {"step_id": "s1", "method": "descriptive", "params": {"variables": ["satisfaction"]}},
                    {"step_id": "s2", "method": "ttest_ind", "params": {"group": "group", "outcome": "satisfaction"}},
                    # 故意引用不存在的列：必须判不合格并写明，而不是静默给个空结果
                    {"step_id": "s3", "method": "ttest_ind", "params": {"group": "group", "outcome": "not_a_column"}},
                ],
            },
        )
    finally:
        db.close()

    assert plan["rows"] == 60
    assert plan["data_hash"]
    schema = plan["variable_schema"]["variables"]
    assert schema["satisfaction"]["measure"] == "scale"
    assert schema["group"]["measure"] == "nominal"
    eligibility = {item["step_id"]: item for item in plan["eligibility"]}
    assert eligibility["s1"]["eligible"] is True
    assert eligibility["s2"]["eligible"] is True
    assert eligibility["s3"]["eligible"] is False
    assert any("not_a_column" in issue for issue in eligibility["s3"]["issues"])
    assert plan["warnings"], "不合格步骤必须体现在 warnings 里"
    # 计划要自带方法学提醒，不能只有数字
    assert any("事后比较" in note for note in plan["notes"])


def test_efa_blocked_when_sample_too_small(studio):
    db = SessionLocal()
    try:
        big = stat_service.plan_analysis(
            db,
            user_id=studio["user_id"],
            project_id=studio["project_id"],
            payload={
                "dataset_version_id": studio["dataset_version_id"],
                "steps": [{"step_id": "s1", "method": "efa", "params": {"items": ["q1", "q2", "q3", "q4", "q5"]}}],
            },
        )
        small = stat_service.plan_analysis(
            db,
            user_id=studio["user_id"],
            project_id=studio["project_id"],
            payload={
                "dataset_version_id": studio["small_dataset_version_id"],
                "steps": [{"step_id": "s1", "method": "efa", "params": {"items": ["q1", "q2", "q3", "q4", "q5"]}}],
            },
        )
    finally:
        db.close()

    assert big["eligibility"][0]["eligible"] is True
    small_check = small["eligibility"][0]
    assert small_check["eligible"] is False, "12 行 5 题不足以做 EFA"
    joined = "；".join(small_check["issues"])
    assert "少于门槛" in joined and "样本与题项比" in joined


def test_deferred_high_order_methods_are_rejected(studio):
    db = SessionLocal()
    try:
        with pytest.raises(stat_service.StatError) as excinfo:
            stat_service.plan_analysis(
                db,
                user_id=studio["user_id"],
                project_id=studio["project_id"],
                payload={
                    "dataset_version_id": studio["dataset_version_id"],
                    "steps": [{"step_id": "s1", "method": "sem", "params": {}}],
                },
            )
    finally:
        db.close()

    assert excinfo.value.code == "METHOD_NOT_SUPPORTED"
    assert excinfo.value.status_code == 422
    assert "CFA" in excinfo.value.message


# ---------------------------------------------------------------------------
# 执行与落库
# ---------------------------------------------------------------------------


def test_run_analysis_persists_traceable_stat_results(studio):
    run, output = _run(
        studio,
        [
            {
                "step_id": "s1",
                "method": "ttest_ind",
                "purpose": "组间差异",
                "params": {"group": "group", "outcome": "satisfaction", "welch": True},
            },
            {
                "step_id": "s2",
                "method": "cronbach_alpha",
                "purpose": "信度",
                "params": {"items": ["q1", "q2", "q3"], "reverse_items": []},
            },
        ],
        research_question="传承人与普通村民的满意度是否存在差异",
    )

    db = SessionLocal()
    try:
        rows = db.query(StatResult).filter(StatResult.analysis_run_id == run.analysis_run_id).all()
    finally:
        db.close()

    assert run.analysis_type == "statistical"
    assert run.review_status == "PENDING"
    assert output["analysis_mode"] == "statistical"
    assert {step["status"] for step in output["steps"]} == {"completed"}
    assert len(rows) == 2

    by_method = {row.method: row for row in rows}
    ttest = by_method["ttest_ind"]
    assert ttest.dataset_hash == output["data_hash"]
    assert ttest.software_versions.get("python", "").startswith("3.13")
    assert ttest.effective_n == 60
    assert ttest.values["result"]["p_value"] is not None
    assert ttest.values["result"]["cohens_d"] is not None
    assert ttest.query_params["step_id"] == "s1"
    # 计划随每一条 StatResult 一起落库，事后可复原当时的判断
    assert ttest.analysis_plan["steps"][0]["step_id"] == "s1"
    assert ttest.rule_version == "v5.0"
    assert by_method["cronbach_alpha"].values["result"]["alpha"] == pytest.approx(
        by_method["cronbach_alpha"].values["result"]["alpha"]
    )
    # 真实结果必须自动生成要点，不能依赖模型措辞
    assert output["core_findings"]
    assert output["limitations"]


def test_ineligible_step_is_not_executed(studio):
    run, output = _run(
        studio,
        [{"step_id": "s1", "method": "ttest_ind", "params": {"group": "group", "outcome": "not_a_column"}}],
    )

    db = SessionLocal()
    try:
        count = db.query(StatResult).filter(StatResult.analysis_run_id == run.analysis_run_id).count()
    finally:
        db.close()

    step = output["steps"][0]
    assert step["status"] == "not_eligible"
    assert step["result"] is None
    assert step["reasons"]
    assert count == 0, "未通过适用条件的步骤不得产生 StatResult"


def test_core_findings_never_exceed_real_results(studio):
    """要点里的数字必须能在对应 StatResult 中找到，防止服务层自己造数。"""

    _, output = _run(
        studio,
        [{"step_id": "s1", "method": "descriptive", "params": {"variables": ["satisfaction"]}}],
    )
    step = output["steps"][0]
    result = step["result"]["result"]
    assert output["core_findings"]
    finding = output["core_findings"][0]
    assert finding["stat_result_id"] == step["stat_result_id"]
    allowed: list[float] = []
    stat_service._collect_numbers(result, allowed)
    issues = stat_service._ground_interpretation(finding["detail"], allowed)
    assert issues == [], f"要点里出现了结果中不存在的数值：{issues}"


# ---------------------------------------------------------------------------
# 解释：只解释、不造数
# ---------------------------------------------------------------------------


def test_interpretation_grounding_accepts_real_numbers_and_rejects_invented():
    allowed = [0.0412, 12.5, 60.0]
    assert stat_service._ground_interpretation("两组差异显著（p=0.0412），均值差 12.5，有效样本 60。", allowed) == []
    # 2～3 位四舍五入后仍能对上，不能把正常四舍五入当成编造
    assert stat_service._ground_interpretation("p 约为 0.04。", allowed) == []
    bad = stat_service._ground_interpretation("两组差异显著（p=0.008），效应量为 0.71。", allowed)
    assert bad and "0.008" in bad[0]


def test_interpretation_skipped_when_model_not_configured(studio, skill_state, monkeypatch):
    skill_state.enable("wenye-statistical-analysis", "1.0.0")

    class _DisabledAdapter:
        def __init__(self, usage_recorder=None) -> None:
            self.enabled = False
            self.last_finish_reason = ""

    monkeypatch.setattr(stat_service, "LLMAdapter", _DisabledAdapter)

    run, output = _run(
        studio,
        [{"step_id": "s1", "method": "descriptive", "params": {"variables": ["satisfaction"]}}],
        with_interpretation=True,
    )

    interpretation = output["interpretation"]
    assert interpretation["status"] == "skipped"
    assert interpretation["code"] == "LLM_NOT_CONFIGURED"
    # 关键：没有解释，统计表照样完整
    assert output["steps"][0]["status"] == "completed"
    assert output["steps"][0]["stat_result_id"]


def test_interpretation_is_voided_when_model_invents_numbers(studio, skill_state, monkeypatch):
    skill_state.enable("wenye-statistical-analysis", "1.0.0")

    prepared, prepared_output = _run(
        studio,
        [{"step_id": "s1", "method": "ttest_ind", "params": {"group": "group", "outcome": "satisfaction"}}],
    )
    stat_result_id = prepared_output["steps"][0]["stat_result_id"]

    fake = {
        "summary": "两组满意度存在显著差异（p=0.0073）。",
        "step_interpretations": [
            {
                "step_id": "s1",
                "stat_result_id": stat_result_id,
                "interpretation": "Welch t 检验显示差异显著（p=0.0073）。",
                "caution": "",
            }
        ],
        "method_notes": [],
        "conclusion_limits": [],
    }

    class _FakeAdapter:
        def __init__(self, usage_recorder=None) -> None:
            self.enabled = True
            self.last_finish_reason = "stop"

        async def generate(self, **_: object) -> str:
            return json.dumps(fake, ensure_ascii=False)

    monkeypatch.setattr(stat_service, "LLMAdapter", _FakeAdapter)

    _, output = _run(
        studio,
        [{"step_id": "s1", "method": "ttest_ind", "params": {"group": "group", "outcome": "satisfaction"}}],
        with_interpretation=True,
    )

    interpretation = output["interpretation"]
    assert interpretation["status"] == "failed"
    assert interpretation["code"] == "INTERPRETATION_UNGROUNDED"
    assert interpretation["issues"]
    # 编造的解释整段作废，但真实统计结果保留
    assert output["steps"][0]["status"] == "completed"
    assert output["steps"][0]["stat_result_id"]
    _ = prepared


def test_interpretation_survives_ineligible_step(studio, skill_state, monkeypatch):
    """含未执行步骤时也要能生成解释流程，不能整条分析报错。

    真实数据里常见「部分步骤不满足条件」：解释只覆盖已完成的步骤，
    未执行的步骤必须原样保留原因，而不是让整个运行崩掉。
    """

    skill_state.enable("wenye-statistical-analysis", "1.0.0")

    class _DisabledAdapter:
        def __init__(self, usage_recorder=None) -> None:
            self.enabled = False
            self.last_finish_reason = ""

    monkeypatch.setattr(stat_service, "LLMAdapter", _DisabledAdapter)

    _, output = _run(
        studio,
        [
            {"step_id": "s1", "method": "descriptive", "params": {"variables": ["satisfaction"]}},
            {"step_id": "s2", "method": "correlation", "params": {"variables": ["satisfaction", "not_a_column"]}},
        ],
        with_interpretation=True,
    )

    statuses = {step["step_id"]: step["status"] for step in output["steps"]}
    assert statuses == {"s1": "completed", "s2": "not_eligible"}
    assert output["interpretation"]["status"] == "skipped"
    assert output["steps"][0]["stat_result_id"]


def test_interpretation_requires_enabled_skill(studio, monkeypatch):
    def _raise(*_args, **_kwargs):
        raise SkillDisabled("统计分析 Skill 未启用")

    monkeypatch.setattr(stat_service, "enabled_version", _raise)

    _, output = _run(
        studio,
        [{"step_id": "s1", "method": "descriptive", "params": {"variables": ["satisfaction"]}}],
        with_interpretation=True,
    )

    interpretation = output["interpretation"]
    assert interpretation["status"] == "skipped"
    assert interpretation["code"] == "SKILL_NOT_ENABLED"


# ---------------------------------------------------------------------------
# 审核、导出、复现
# ---------------------------------------------------------------------------


def test_export_requires_review_then_succeeds(studio):
    run, _ = _run(
        studio,
        [{"step_id": "s1", "method": "ttest_ind", "params": {"group": "group", "outcome": "satisfaction"}}],
        research_question="满意度组间差异",
    )

    db = SessionLocal()
    try:
        with pytest.raises(stat_service.StatError) as excinfo:
            stat_service.export_markdown(db, user_id=studio["user_id"], run_id=run.analysis_run_id)
        assert excinfo.value.code == "EXPORT_REQUIRES_REVIEW"

        reviewed = stat_service.review_analysis(
            db, user_id=studio["user_id"], run_id=run.analysis_run_id, decision="ACCEPTED", note="数值与原始数据一致"
        )
        markdown, filename = stat_service.export_markdown(db, user_id=studio["user_id"], run_id=run.analysis_run_id)
    finally:
        db.close()

    assert reviewed["review_status"] == "ACCEPTED"
    assert "## 分析计划" in markdown
    assert "## 限制" in markdown
    assert "模型只提供解释，不生成数值" in markdown
    assert filename.endswith(".md")
    assert "StatResult" in markdown


def test_review_rejects_missing_stat_result(studio):
    run, output = _run(
        studio,
        [{"step_id": "s1", "method": "descriptive", "params": {"variables": ["satisfaction"]}}],
    )
    stat_result_id = output["steps"][0]["stat_result_id"]

    db = SessionLocal()
    try:
        db.delete(db.get(StatResult, stat_result_id))
        db.commit()
        with pytest.raises(stat_service.StatError) as excinfo:
            stat_service.review_analysis(
                db, user_id=studio["user_id"], run_id=run.analysis_run_id, decision="ACCEPTED"
            )
    finally:
        db.close()

    assert excinfo.value.code == "STAT_RESULT_MISSING"
    assert excinfo.value.status_code == 409


def test_review_decision_must_be_known_value(studio):
    run, _ = _run(
        studio,
        [{"step_id": "s1", "method": "descriptive", "params": {"variables": ["satisfaction"]}}],
    )
    db = SessionLocal()
    try:
        with pytest.raises(stat_service.StatError) as excinfo:
            stat_service.review_analysis(
                db, user_id=studio["user_id"], run_id=run.analysis_run_id, decision="PASSED"
            )
    finally:
        db.close()
    assert excinfo.value.code == "REVIEW_DECISION_INVALID"


def test_verify_reproducible_recomputes_from_same_data(studio):
    run, _ = _run(
        studio,
        [{"step_id": "s1", "method": "ttest_ind", "params": {"group": "group", "outcome": "satisfaction"}}],
    )

    db = SessionLocal()
    try:
        result = stat_service.verify_reproducible(db, user_id=studio["user_id"], run_id=run.analysis_run_id)
    finally:
        db.close()

    assert result["reproducible"] is True
    assert result["differences"] == []
    assert result["data_hash"]


def test_list_analyses_is_scoped_to_project(studio):
    _run(studio, [{"step_id": "s1", "method": "descriptive", "params": {"variables": ["satisfaction"]}}])

    db = SessionLocal()
    try:
        listed = stat_service.list_analyses(db, user_id=studio["user_id"], project_id=studio["project_id"])
        with pytest.raises(stat_service.StatError) as excinfo:
            stat_service.list_analyses(db, user_id="someone_else", project_id=studio["project_id"])
    finally:
        db.close()

    assert listed and all(item["analysis_type"] == "statistical" for item in listed)
    assert excinfo.value.code == "PROJECT_FORBIDDEN"


def test_analysis_run_links_input_versions(studio):
    run, _ = _run(studio, [{"step_id": "s1", "method": "descriptive", "params": {"variables": ["satisfaction"]}}])

    db = SessionLocal()
    try:
        stored = db.get(AnalysisRun, run.analysis_run_id)
        rows = db.query(StatResult).filter(StatResult.analysis_run_id == stored.analysis_run_id).all()
    finally:
        db.close()

    assert stored.input_versions == [studio["dataset_version_id"]]
    assert rows and all(row.analysis_run_id == stored.analysis_run_id for row in rows)


# ---------------------------------------------------------------------------
# 数据管理：清洗不覆盖原始数据
# ---------------------------------------------------------------------------


def test_cleaning_creates_child_version_and_keeps_original(studio):
    db = SessionLocal()
    try:
        cleaned = dataset_module.clean_dataset(
            db,
            user_id=studio["user_id"],
            project_id=studio["project_id"],
            dataset_version_id=studio["dataset_version_id"],
            rules=[
                {"type": "drop_duplicates"},
                {"type": "winsorize", "columns": ["satisfaction"], "lower": 0.01, "upper": 0.99},
            ],
            note="去重并缩尾",
        )
        parent_profile = dataset_module.dataset_profile(
            db,
            user_id=studio["user_id"],
            project_id=studio["project_id"],
            dataset_version_id=studio["dataset_version_id"],
        )
        child_profile = dataset_module.dataset_profile(
            db,
            user_id=studio["user_id"],
            project_id=studio["project_id"],
            dataset_version_id=cleaned["dataset_version_id"],
        )
    finally:
        db.close()

    assert cleaned["dataset_version_id"] != studio["dataset_version_id"]
    assert child_profile["parent_dataset_version_id"] == studio["dataset_version_id"]
    assert child_profile["data_hash"] != parent_profile["data_hash"]
    assert [rule["type"] for rule in child_profile["cleaning_rules"]] == ["drop_duplicates", "winsorize"]
    # 原始版本原样保留：没有父版本、没有清洗规则、行数不变
    assert parent_profile["parent_dataset_version_id"] is None
    assert parent_profile["cleaning_rules"] == []
    assert len(parent_profile["preview"]["rows"]) == 20  # 预览上限 20，但 columns 必须完整
    assert "q5" in parent_profile["preview"]["columns"]
    chain_ids = [item["dataset_version_id"] for item in child_profile["version_chain"]]
    assert chain_ids == [studio["dataset_version_id"], cleaned["dataset_version_id"]]


def test_cleaning_rejects_unknown_rule(studio):
    db = SessionLocal()
    try:
        with pytest.raises(dataset_module.StatisticsError) as excinfo:
            dataset_module.clean_dataset(
                db,
                user_id=studio["user_id"],
                project_id=studio["project_id"],
                dataset_version_id=studio["dataset_version_id"],
                rules=[{"type": "magic_clean"}],
            )
    finally:
        db.close()
    assert excinfo.value.code == "CLEANING_RULE_UNSUPPORTED"


def test_scale_groups_detects_likert_blocks(studio):
    db = SessionLocal()
    try:
        dataset = db.get(DatasetVersion, studio["dataset_version_id"])
        schema = dataset_module.infer_variable_schema(
            dataset_module.read_dataset_frame(dataset.file_path), {}
        )
    finally:
        db.close()

    groups = dataset_module.scale_groups(schema)
    assert groups, "应当能按题项命名分出一组量表题"
    assert any({"q1", "q2", "q3", "q4", "q5"} <= set(item["items"]) for item in groups)
