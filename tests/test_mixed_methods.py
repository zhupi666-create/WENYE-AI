"""阶段五混合方法整合测试。

分两层：

* **纯校验层**（`_validate_joint_display` / `_validate_meta_inferences`）——
  这是「每条综合结论必须关联真实质性证据与真实 StatResult」的落点，逐条验证
  未知引用被丢弃、单侧证据被移出、编造数值被拦。
* **服务层**——用真实的阶段四质性成果（已审核主题 + 可定位编码）与阶段五
  统计运行（已人工审核）跑一次端到端整合，检验时序校验、门禁错误码、
  审核与导出。

模型一律用假适配器，只负责返回「候选整合内容」；引用是否成立由服务端判定。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest

from app.core.database import SessionLocal
from app.core.db_models import (
    AnalysisRun,
    CodingSession,
    DatasetVersion,
    Project,
    Source,
    SourcePolicy,
    SourceVersion,
    Transcript,
    TranscriptSegment,
)
from app.modules.qualitative_coding import service as qual_service
from app.modules.statistics import mixed
from app.modules.statistics import service as stat_service
from app.skills.schemas.statistical import MixedMethodsIntegrationOutput


# ---------------------------------------------------------------------------
# 纯校验层
# ---------------------------------------------------------------------------


def _output(**overrides) -> MixedMethodsIntegrationOutput:
    base = {
        "design_type": "convergent",
        "integration_strategy": "merging",
        "integration_points": [],
        "joint_display": [],
        "meta_inferences": [],
        "conflicts": [],
        "single_method_findings": [],
        "gaps": [],
        "design_notes": [],
    }
    base.update(overrides)
    return MixedMethodsIntegrationOutput(**base)


def test_joint_display_drops_rows_with_unknown_references():
    payload = _output(
        joint_display=[
            {
                "joint_key": "非遗活动参与度是否影响传承意愿",
                "qualitative_refs": ["T_MADE_UP"],
                "quantitative_refs": ["stat_made_up"],
                "relation": "complementary",
                "comparison_note": "两侧都编的",
            },
            {
                "joint_key": "参与频次的组间差异",
                "qualitative_refs": ["T1"],
                "quantitative_refs": ["stat_real"],
                "relation": "convergent",
                "comparison_note": "真实引用",
            },
        ]
    )
    rows, problems = mixed._validate_joint_display(
        payload, theme_keys={"T1"}, stat_ids={"stat_real"}, allowed_numbers=[]
    )

    assert len(rows) == 1
    assert rows[0]["joint_key"] == "参与频次的组间差异"
    assert any("不存在的主题" in item for item in problems)
    assert any("不存在的 StatResult" in item for item in problems)
    assert any("两侧证据都无效" in item for item in problems)


def test_convergent_row_with_one_side_is_downgraded():
    # 契约层已拦住「根本没写另一侧」，这里模拟「写了但引用查无此题」：
    # 过滤后只剩一侧，convergent 必须降级，不能靠模型一句「一致」过关。
    payload = _output(
        joint_display=[
            {
                "joint_key": "只有定量一侧成立",
                "qualitative_refs": ["T_NOT_IN_SESSION"],
                "quantitative_refs": ["stat_real"],
                "relation": "convergent",
            }
        ]
    )
    rows, problems = mixed._validate_joint_display(
        payload, theme_keys={"T1"}, stat_ids={"stat_real"}, allowed_numbers=[]
    )

    assert rows[0]["relation"] == "insufficient"
    assert any("convergent 已降为 insufficient" in item for item in problems)


def test_joint_display_flags_unsupported_numeric_anchor():
    payload = _output(
        joint_display=[
            {
                "joint_key": "均值差",
                "qualitative_refs": ["T1"],
                "quantitative_refs": ["stat_real"],
                "relation": "complementary",
                "numeric_anchor": "均值差为 0.83，p=0.004",
            }
        ]
    )
    rows, problems = mixed._validate_joint_display(
        payload, theme_keys={"T1"}, stat_ids={"stat_real"}, allowed_numbers=[0.42, 0.031]
    )

    assert rows, "行本身仍保留，但数值锚点要报问题"
    assert any("数值锚点无依据" in item for item in problems)


def test_meta_inference_with_one_side_moves_to_single_method_findings():
    meta = [
        {
            "statement": "师徒关系是传承意愿的主要来源",
            "qualitative_refs": ["T1"],
            "quantitative_refs": [],
            "confidence": "moderate",
        },
        {
            "statement": "参与频次高的受访者传承意愿更强",
            "qualitative_refs": ["T1"],
            "quantitative_refs": ["stat_real"],
            "confidence": "high",
        },
    ]
    valid, problems, single = mixed._validate_meta_inferences(
        meta, theme_keys={"T1"}, stat_ids={"stat_real"}, allowed_numbers=[]
    )

    assert len(valid) == 1
    assert valid[0]["confidence"] == "high"
    assert single and single[0]["side"] == "qualitative"
    assert any("仅含质性证据" in item for item in problems)


def test_meta_inference_with_invented_numbers_is_dropped():
    meta = [
        {
            "statement": "传承意愿高于普通村民 27.4%，差异显著",
            "qualitative_refs": ["T1"],
            "quantitative_refs": ["stat_real"],
            "confidence": "high",
        }
    ]
    valid, problems, single = mixed._validate_meta_inferences(
        meta, theme_keys={"T1"}, stat_ids={"stat_real"}, allowed_numbers=[0.42, 0.031]
    )

    assert valid == []
    assert single == []
    assert any("无依据数值" in item for item in problems)


def test_meta_inference_without_evidence_is_dropped():
    meta = [{"statement": "遗产保护应当加强", "qualitative_refs": [], "quantitative_refs": []}]
    valid, problems, _ = mixed._validate_meta_inferences(
        meta, theme_keys={"T1"}, stat_ids={"stat_real"}, allowed_numbers=[]
    )

    assert valid == []
    assert any("未引用任何有效证据" in item for item in problems)


def test_contract_rejects_convergent_row_without_both_sides():
    with pytest.raises(Exception):
        _output(
            joint_display=[
                {
                    "joint_key": "缺一侧",
                    "qualitative_refs": ["T1"],
                    "quantitative_refs": [],
                    "relation": "convergent",
                }
            ]
        )


def test_design_timing_rules():
    early = SimpleNamespace(created_at=__import__("datetime").datetime(2026, 1, 1))
    late = SimpleNamespace(created_at=__import__("datetime").datetime(2026, 6, 1))

    # 解释性序列：定量在前才成立
    assert mixed._check_design_timing("explanatory_sequential", late, early)
    with pytest.raises(mixed.MixedError) as excinfo:
        mixed._check_design_timing("explanatory_sequential", early, late)
    assert excinfo.value.code == "DESIGN_TIMING_CONFLICT"

    # 探索性序列：质性在前才成立
    assert mixed._check_design_timing("exploratory_sequential", early, late)
    with pytest.raises(mixed.MixedError):
        mixed._check_design_timing("exploratory_sequential", late, early)

    # 汇聚式不要求先后
    assert mixed._check_design_timing("convergent", early, late)


# ---------------------------------------------------------------------------
# 服务层：真实两侧成果
# ---------------------------------------------------------------------------


SEGMENT_TEXT = "麒麟舞是我们村的老传统，我从小就跟着师傅学。"


@pytest.fixture()
def mixed_studio(api_client, tmp_path) -> dict[str, object]:
    """一个项目里同时备好：已审核的统计运行 + 已审核的质性主题。"""

    suffix = uuid4().hex[:8]
    user_id = f"user_mix_{suffix}"
    headers = {"X-User-Id": user_id}
    created = api_client.post(
        "/api/v1/projects", json={"name": "混合方法整合测试", "topic": "非遗传承"}, headers=headers
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["project_id"]

    db = SessionLocal()
    try:
        project = db.get(Project, project_id)

        # --- 质性一侧：资料 + 转写稿 + 已定位编码 + 已审核主题 ---
        source = Source(
            source_id=f"src_{suffix}",
            resource_scope="project",
            owner_user_id=user_id,
            project_id=project_id,
            source_type="interview",
            title="传承人访谈",
        )
        version = SourceVersion(
            source_version_id=f"sv_{suffix}",
            source_id=source.source_id,
            version_number=1,
            file_name="访谈.txt",
            storage_key="",
            content_hash="abc",
            process_status="READY",
        )
        db.add_all([source, version])
        db.add(
            SourcePolicy(
                policy_id=f"pol_{suffix}",
                source_id=source.source_id,
                consent_status="granted",
                allow_cloud=False,
                allow_llm=True,
                allow_display=True,
            )
        )
        db.flush()
        transcript = Transcript(
            transcript_id=f"tr_{suffix}",
            project_id=project_id,
            source_version_id=version.source_version_id,
            transcript_kind="manual_revision",
            version_number=1,
            provider="tencent",
            review_status="APPROVED",
            char_count=len(SEGMENT_TEXT),
        )
        db.add(transcript)
        db.flush()
        segment = TranscriptSegment(
            segment_id=f"tseg_{suffix}_1",
            transcript_id=transcript.transcript_id,
            ordinal=1,
            start_ms=0,
            end_ms=3000,
            speaker_label="0",
            text=SEGMENT_TEXT,
        )
        db.add(segment)
        db.commit()

        session = qual_service.create_session(
            db,
            project_id=project_id,
            user_id=user_id,
            codebook_id=None,
            method_orientation="thematic_analysis",
            coding_strategy="inductive",
            epistemological_stance="constructivist",
            second_coder_available=False,
            source_version_ids=[version.source_version_id],
            window_max_chars=4000,
            analysis_scope_note="聚焦技艺传承路径",
        )
        db.commit()

        entries = qual_service.add_entries(
            db,
            session_id=session.session_id,
            user_id=user_id,
            entries=[
                {
                    "code_key": "APPRENTICE",
                    "segment_id": segment.segment_id,
                    "source_version_id": version.source_version_id,
                    "quote": SEGMENT_TEXT,
                }
            ],
        )
        db.commit()
        qual_service.review_entry(db, entry_id=entries[0]["entry_id"], user_id=user_id, action="accept")
        db.commit()
        themes = qual_service.upsert_themes(
            db,
            session_id=session.session_id,
            user_id=user_id,
            themes=[
                {
                    "theme_key": "T1",
                    "name": "师徒口传身授",
                    "summary": "技艺依赖师徒关系的长期浸润",
                    "thick_description": "受访者用「从小跟着师傅」描述学习起点",
                    "supporting_codes": ["APPRENTICE"],
                    "counter_examples": [],
                    "coverage_source_ids": [version.source_version_id],
                }
            ],
        )
        db.commit()
        qual_service.review_theme(
            db, theme_id=themes[0]["theme_id"], user_id=user_id, review_status="APPROVED"
        )
        db.commit()

        # --- 定量一侧：数据集 + 已审核统计运行 ---
        rng = np.random.default_rng(31)
        frame = pd.DataFrame(
            {
                "group": ["传承人"] * 25 + ["普通村民"] * 25,
                "intention": np.round(
                    np.concatenate([rng.normal(4.1, 0.5, 25), rng.normal(3.2, 0.7, 25)]), 2
                ),
            }
        )
        csv_path = tmp_path / f"intention_{suffix}.csv"
        frame.to_csv(csv_path, index=False, encoding="utf-8-sig")
        ds_source = Source(
            source_id=f"srcq_{suffix}",
            resource_scope="project",
            owner_user_id=user_id,
            project_id=project_id,
            source_type="questionnaire",
            title="问卷数据",
        )
        ds_version = SourceVersion(
            source_version_id=f"svq_{suffix}",
            source_id=ds_source.source_id,
            version_number=1,
            file_name=csv_path.name,
            storage_key=str(csv_path),
            content_hash="h",
            process_status="READY",
        )
        db.add_all([ds_source, ds_version])
        db.add(SourcePolicy(policy_id=f"polq_{suffix}", source_id=ds_source.source_id,
                            consent_status="granted", allow_llm=True, allow_display=True))
        db.flush()
        dataset = DatasetVersion(
            dataset_version_id=f"dvq_{suffix}",
            source_version_id=ds_version.source_version_id,
            project_id=project_id,
            file_path=str(csv_path),
            field_mapping={},
            quality_report={},
        )
        db.add(dataset)
        db.commit()

        run = asyncio.run(
            stat_service.run_analysis(
                db,
                user_id=user_id,
                project=project,
                payload={
                    "dataset_version_id": dataset.dataset_version_id,
                    "research_question": "传承人与普通村民的传承意愿差异",
                    "steps": [
                        {
                            "step_id": "s1",
                            "method": "ttest_ind",
                            "params": {"group": "group", "outcome": "intention", "welch": True},
                        }
                    ],
                },
                with_interpretation=False,
            )
        )
        stat_service.review_analysis(
            db, user_id=user_id, run_id=run.analysis_run_id, decision="ACCEPTED", note="人工核对通过"
        )
        stat_payload = run.output_json
        stat_result_id = stat_payload["steps"][0]["stat_result_id"]
        p_value = stat_payload["steps"][0]["result"]["result"]["p_value"]
        mean_diff = stat_payload["steps"][0]["result"]["result"]["mean_difference"]
    finally:
        db.close()

    return {
        "user_id": user_id,
        "project_id": project_id,
        "project": project,
        "session_id": session.session_id,
        "stat_run_id": run.analysis_run_id,
        "stat_result_id": stat_result_id,
        "p_value": p_value,
        "mean_diff": mean_diff,
        "headers": headers,
    }


def _fake_adapter(monkeypatch, payload: dict) -> None:
    class _FakeAdapter:
        def __init__(self, usage_recorder=None) -> None:
            self.enabled = True
            self.last_finish_reason = "stop"

        async def generate(self, **_: object) -> str:
            return json.dumps(payload, ensure_ascii=False)

    monkeypatch.setattr(mixed, "LLMAdapter", _FakeAdapter)
    monkeypatch.setattr(mixed.settings, "external_calls_enabled", True)


def _integrate(studio, payload: dict):
    db = SessionLocal()
    try:
        run = asyncio.run(
            mixed.integrate(
                db,
                user_id=studio["user_id"],
                project_id=studio["project_id"],
                payload={
                    "qualitative_session_id": studio["session_id"],
                    "quantitative_analysis_run_id": studio["stat_run_id"],
                    "design_type": payload.pop("design_type", "convergent"),
                    "integration_strategy": payload.pop("integration_strategy", "merging"),
                    "research_question": "传承意愿的两种证据是否指向同一结论",
                },
            )
        )
        db.refresh(run)
        return run, dict(run.output_json or {})
    finally:
        db.close()


def test_integration_keeps_only_grounded_rows_and_meta(mixed_studio, skill_state, monkeypatch):
    skill_state.enable("wenye-mixed-methods", "1.2.0")
    stat_id = mixed_studio["stat_result_id"]
    p_value = mixed_studio["p_value"]

    _fake_adapter(
        monkeypatch,
        {
            "design_type": "convergent",
            "integration_strategy": "merging",
            "integration_points": [
                {
                    "when": "interpretation",
                    "strategy": "merging",
                    "qualitative_element": "师徒口传身授",
                    "quantitative_element": "组间意愿差异",
                    "rationale": "两侧都指出传承人意愿更强",
                }
            ],
            "joint_display": [
                {
                    "joint_key": "传承人是否更愿意继续传承",
                    "research_question": "传承意愿的群体差异",
                    "qualitative_refs": ["T1"],
                    "quantitative_refs": [stat_id],
                    "relation": "convergent",
                    "comparison_note": "访谈强调师徒纽带，统计显示组间差异",
                    "numeric_anchor": f"p={p_value}",
                },
                {
                    "joint_key": "制度支持的缺位",
                    "qualitative_refs": ["T1"],
                    "quantitative_refs": [],
                    "relation": "complementary",
                    "comparison_note": "访谈提到政策支持不足，问卷未测量",
                },
            ],
            "meta_inferences": [
                {
                    "statement": "师徒关系与可测量的传承意愿共同指向「关系驱动」的传承机制",
                    "qualitative_refs": ["T1"],
                    "quantitative_refs": [stat_id],
                    "confidence": "moderate",
                },
                {
                    "statement": "访谈中反复出现「从小跟着师傅」的学习叙事",
                    "qualitative_refs": ["T1"],
                    "quantitative_refs": [],
                    "confidence": "low",
                },
            ],
            "conflicts": [],
            "single_method_findings": [],
            "gaps": ["问卷未测量制度支持感知"],
            "design_notes": ["两侧样本不重叠，比较的是群体倾向而非同一批人"],
        },
    )

    run, output = _integrate(mixed_studio, {})

    assert run.analysis_type == "mixed_methods"
    assert run.review_status == "PENDING"
    assert output["design_type"] == "convergent"
    assert len(output["joint_display"]) == 2
    assert output["verification"]["relation_counts"]["convergent"] == 1
    # 单侧证据不得进入元推论
    assert len(output["meta_inferences"]) == 1
    assert output["single_method_findings"][0]["side"] == "qualitative"
    assert any("单侧证据已单列" in item for item in output["limitations"])
    # 定量引用必须落在本次统计分析的真实 StatResult 上
    assert output["quantitative"]["stat_result_ids"] == [stat_id]
    assert output["skill"]["skill_version"] == "1.2.0"


def test_divergent_row_creates_conflict_and_lowers_confidence(mixed_studio, skill_state, monkeypatch):
    skill_state.enable("wenye-mixed-methods", "1.2.0")
    stat_id = mixed_studio["stat_result_id"]

    _fake_adapter(
        monkeypatch,
        {
            "design_type": "convergent",
            "integration_strategy": "merging",
            "integration_points": [],
            "joint_display": [
                {
                    "joint_key": "年轻人参与意愿",
                    "qualitative_refs": ["T1"],
                    "quantitative_refs": [stat_id],
                    "relation": "divergent",
                    "comparison_note": "访谈称年轻人意愿低，问卷未见显著差异",
                }
            ],
            "meta_inferences": [
                {
                    "statement": "两类证据在年轻群体上方向不一致，需要分层抽样复核",
                    "qualitative_refs": ["T1"],
                    "quantitative_refs": [stat_id],
                    "confidence": "high",
                }
            ],
            "conflicts": [],
            "single_method_findings": [],
            "gaps": [],
            "design_notes": [],
        },
    )

    _, output = _integrate(mixed_studio, {})

    # 冲突不自动消解：模型没写也要补一条
    assert output["conflicts"]
    assert output["meta_inferences"][0]["confidence"] == "moderate"
    assert any("置信度已下调" in item for item in output["verification"]["meta_problems"])


def test_integration_voided_when_nothing_is_grounded(mixed_studio, skill_state, monkeypatch):
    skill_state.enable("wenye-mixed-methods", "1.2.0")

    _fake_adapter(
        monkeypatch,
        {
            "design_type": "convergent",
            "integration_strategy": "merging",
            "integration_points": [],
            "joint_display": [
                {
                    "joint_key": "编造的一行",
                    "qualitative_refs": ["T_DOES_NOT_EXIST"],
                    "quantitative_refs": ["stat_does_not_exist"],
                    "relation": "complementary",
                }
            ],
            "meta_inferences": [],
            "conflicts": [],
            "single_method_findings": [],
            "gaps": [],
            "design_notes": [],
        },
    )

    db = SessionLocal()
    try:
        with pytest.raises(mixed.MixedError) as excinfo:
            asyncio.run(
                mixed.integrate(
                    db,
                    user_id=mixed_studio["user_id"],
                    project_id=mixed_studio["project_id"],
                    payload={
                        "qualitative_session_id": mixed_studio["session_id"],
                        "quantitative_analysis_run_id": mixed_studio["stat_run_id"],
                        "design_type": "convergent",
                    },
                )
            )
    finally:
        db.close()

    assert excinfo.value.code == "INTEGRATION_UNGROUNDED"
    assert excinfo.value.detail["issues"]


def test_integration_requires_reviewed_statistical_analysis(mixed_studio, skill_state):
    skill_state.enable("wenye-mixed-methods", "1.2.0")

    db = SessionLocal()
    try:
        run = db.get(AnalysisRun, mixed_studio["stat_run_id"])
        run.review_status = "PENDING"
        db.commit()

        with pytest.raises(mixed.MixedError) as excinfo:
            asyncio.run(
                mixed.integrate(
                    db,
                    user_id=mixed_studio["user_id"],
                    project_id=mixed_studio["project_id"],
                    payload={
                        "qualitative_session_id": mixed_studio["session_id"],
                        "quantitative_analysis_run_id": mixed_studio["stat_run_id"],
                        "design_type": "convergent",
                    },
                )
            )
    finally:
        db.close()

    assert excinfo.value.code == "STAT_ANALYSIS_NOT_REVIEWED"
    assert excinfo.value.status_code == 409


def test_integration_requires_approved_themes(mixed_studio, skill_state):
    skill_state.enable("wenye-mixed-methods", "1.2.0")

    db = SessionLocal()
    try:
        for theme in qual_service.list_themes(db, mixed_studio["session_id"], mixed_studio["user_id"]):
            from app.core.db_models import ThemeRecord

            record = db.get(ThemeRecord, theme["theme_id"])
            record.review_status = "PENDING"
        db.commit()

        with pytest.raises(mixed.MixedError) as excinfo:
            asyncio.run(
                mixed.integrate(
                    db,
                    user_id=mixed_studio["user_id"],
                    project_id=mixed_studio["project_id"],
                    payload={
                        "qualitative_session_id": mixed_studio["session_id"],
                        "quantitative_analysis_run_id": mixed_studio["stat_run_id"],
                        "design_type": "convergent",
                    },
                )
            )
    finally:
        db.close()

    assert excinfo.value.code == "NO_APPROVED_THEMES"
    assert excinfo.value.detail["excluded"]


def test_design_timing_conflict_blocks_explanatory_sequence(mixed_studio, skill_state):
    skill_state.enable("wenye-mixed-methods", "1.2.0")

    db = SessionLocal()
    try:
        # 把统计分析时间推到质性会话之后：解释性序列（定量在前）就不成立了
        run = db.get(AnalysisRun, mixed_studio["stat_run_id"])
        session = db.get(CodingSession, mixed_studio["session_id"])
        run.created_at = session.created_at + __import__("datetime").timedelta(days=3)
        db.commit()

        with pytest.raises(mixed.MixedError) as excinfo:
            asyncio.run(
                mixed.integrate(
                    db,
                    user_id=mixed_studio["user_id"],
                    project_id=mixed_studio["project_id"],
                    payload={
                        "qualitative_session_id": mixed_studio["session_id"],
                        "quantitative_analysis_run_id": mixed_studio["stat_run_id"],
                        "design_type": "explanatory_sequential",
                    },
                )
            )
    finally:
        db.close()

    assert excinfo.value.code == "DESIGN_TIMING_CONFLICT"
    assert excinfo.value.status_code == 409


def test_integration_review_and_export(mixed_studio, skill_state, monkeypatch):
    skill_state.enable("wenye-mixed-methods", "1.2.0")
    stat_id = mixed_studio["stat_result_id"]

    _fake_adapter(
        monkeypatch,
        {
            "design_type": "convergent",
            "integration_strategy": "merging",
            "integration_points": [],
            "joint_display": [
                {
                    "joint_key": "传承意愿的群体差异",
                    "qualitative_refs": ["T1"],
                    "quantitative_refs": [stat_id],
                    "relation": "convergent",
                    "comparison_note": "访谈与问卷方向一致",
                }
            ],
            "meta_inferences": [
                {
                    "statement": "师徒纽带是可测量的传承意愿的重要来源",
                    "qualitative_refs": ["T1"],
                    "quantitative_refs": [stat_id],
                    "confidence": "moderate",
                }
            ],
            "conflicts": [],
            "single_method_findings": [],
            "gaps": [],
            "design_notes": [],
        },
    )

    run, _ = _integrate(mixed_studio, {})

    db = SessionLocal()
    try:
        with pytest.raises(mixed.MixedError) as excinfo:
            mixed.export_markdown(db, user_id=mixed_studio["user_id"], run_id=run.analysis_run_id)
        assert excinfo.value.code == "EXPORT_REQUIRES_REVIEW"

        reviewed = mixed.review_integration(
            db, user_id=mixed_studio["user_id"], run_id=run.analysis_run_id, decision="ACCEPTED", note="核对无误"
        )
        markdown, filename = mixed.export_markdown(
            db, user_id=mixed_studio["user_id"], run_id=run.analysis_run_id
        )
        listed = mixed.list_integrations(db, user_id=mixed_studio["user_id"], project_id=mixed_studio["project_id"])
    finally:
        db.close()

    assert reviewed["review_status"] == "ACCEPTED"
    assert "## 联合展示" in markdown
    assert "| 共同问题 | 质性证据 | 定量证据 | 关系 | 说明 |" in markdown
    assert "## 元推论" in markdown
    assert "编码频次不得当作总体比例" in markdown
    assert filename.endswith(".md")
    assert listed and listed[0]["analysis_type"] == "mixed_methods"


def test_integration_requires_both_inputs(mixed_studio):
    db = SessionLocal()
    try:
        with pytest.raises(mixed.MixedError) as excinfo:
            asyncio.run(
                mixed.integrate(
                    db,
                    user_id=mixed_studio["user_id"],
                    project_id=mixed_studio["project_id"],
                    payload={"qualitative_session_id": mixed_studio["session_id"]},
                )
            )
    finally:
        db.close()
    assert excinfo.value.code == "MIXED_INPUT_INCOMPLETE"


def test_mixed_scope_and_single_source_grant(api_client, mixed_studio, skill_state, monkeypatch):
    from app.core.db_models import Segment
    from app.modules.statistics import mixed_chat as mc

    pid, uid = mixed_studio["project_id"], mixed_studio["user_id"]
    headers = mixed_studio["headers"]
    base = f"/api/v1/projects/{pid}"
    body = dict(qualitative_session_id=mixed_studio["session_id"],
                quantitative_analysis_run_id=mixed_studio["stat_run_id"], research_question="核对传承意愿")
    skill_state.enable(mixed.SKILL_ID, "1.2.0")
    monkeypatch.setattr(mixed.settings, "external_calls_enabled", True)
    with SessionLocal() as db:
        bg = Source(source_id="src_" + uuid4().hex, resource_scope="project", owner_user_id=uid,
                    project_id=pid, source_type="other", title="未授权的背景")
        sv = SourceVersion(source_version_id="sv_" + uuid4().hex, source_id=bg.source_id, version_number=1,
                           file_name="地方志.md", storage_key="", content_hash="bg", process_status="READY")
        db.add_all([bg, sv])
        db.flush()
        db.add(Segment(segment_id="seg_" + uuid4().hex, source_version_id=sv.source_version_id,
                       ordinal=1, original_text="背景材料"))
        db.commit()
        qual, stat, facts = mc.inputs(db, uid, body)
        qual["session_payload"]["source_version_ids"] = [*qual["session_payload"]["source_version_ids"], sv.source_version_id]
        assert len(mc.selection(db, pid, body, qual, stat, facts)) == 2
        qual["themes"][0]["counter_examples"] = [{"source_version_id": sv.source_version_id}]
        with pytest.raises(mixed.MixedError, match="地方志.md"):
            mc.require_access(mc.selection(db, pid, body, qual, stat, facts))
    path = base + "/mixed-methods/"
    check = api_client.post(path + "permissions", json=body, headers=headers)
    assert check.status_code == 200 and len(check.json()) == 2
    assert api_client.post(path + "permissions", json=body, headers={"X-User-Id": "other"}).status_code == 404
    first = api_client.post(path + "turns", json=body, headers=headers)
    assert first.status_code == 200
    body.update(supplements=[sv.source_version_id], session_id=first.json()["session_id"])
    for action in ("turns", "integrate"):
        response = api_client.post(path + action, json=dict(body, async_mode=True), headers=headers)
        assert response.status_code == 409
        assert "地方志.md" in response.text and "模型处理许可" in response.text
    grant = base + "/sources/" + bg.source_id + "/policy"
    assert api_client.patch(grant, json={"purpose": "model"}, headers=headers).status_code == 422
    confirm = dict(purpose="model", confirmed=True)
    assert api_client.patch(grant, json=confirm, headers={"X-User-Id": "other"}).status_code == 403
    response = api_client.patch(grant, json=confirm, headers=headers)
    assert response.status_code == 200
    policy = response.json()
    assert policy["allow_llm"] and not policy["allow_display"] and not policy["allow_cloud"]
    resumed = api_client.post(path + "turns", json=body, headers=headers)
    assert resumed.status_code == 200 and resumed.json() == first.json()
    with SessionLocal() as db:
        msg = mc.chat.history(db, pid, uid, body["session_id"], mc.WORKSPACE)[-1]
        assert "地方志.md" in msg["plan"]["files"]
        src = db.query(SourcePolicy).filter_by(source_id=bg.source_id).one()
        src.consent_status = "revoked"
        db.commit()
        with pytest.raises(mixed.MixedError, match="已撤回"):
            mc.require_access(mc.permissions(db, uid, pid, body))
        src.retention_until = __import__("datetime").datetime(2000, 1, 1)
        db.commit()
        with pytest.raises(mixed.MixedError, match="期限已过"):
            mc.require_access(mc.permissions(db, uid, pid, body))
    assert api_client.patch(grant, json=confirm, headers=headers).status_code == 409


def test_mixed_conversation_checks_plans_permissions_and_versions(mixed_studio, skill_state, monkeypatch):
    from app.api.routes.statistics import MixedTurn
    from app.core.db_models import SkillRun
    from app.modules.statistics import mixed_chat as mc

    skill_state.enable(mixed.SKILL_ID, "1.2.0")
    monkeypatch.setattr(mixed.settings, "external_calls_enabled", True)
    uid, pid = mixed_studio["user_id"], mixed_studio["project_id"]
    sid, stat = mixed_studio["session_id"], mixed_studio["stat_run_id"]
    data = MixedTurn(qualitative_session_id=sid, quantitative_analysis_run_id=stat,
                     research_question="整合对照").model_dump()
    refs = dict(qualitative_refs=["T1"], quantitative_refs=[mixed_studio["stat_result_id"]])
    _fake_adapter(monkeypatch, dict(
        joint_display=[dict(**refs, joint_key="传承意愿", relation="complementary",
                            comparison_note="质性侧补充语境", sample_relation="样本是否重叠未知")],
        meta_inferences=[dict(**refs, statement="结果只适用于当前资料。", confidence="low")]))
    with SessionLocal() as db:
        source = db.query(Source).filter_by(project_id=pid, source_type="questionnaire").one()
        policy = db.query(SourcePolicy).filter_by(source_id=source.source_id).one()
        policy.allow_llm = False
        policy.allow_display = False
        db.commit()
        with pytest.raises(mixed.MixedError, match="模型处理许可"):
            asyncio.run(mc.turn(db, uid, pid, data))
        policy.allow_llm = True
        db.commit()
        session = asyncio.run(mc.turn(db, uid, pid, data))["session_id"]
        with pytest.raises(ValueError):
            mc.chat.history(db, pid, uid, session)
        msg = mc.chat.history(db, pid, uid, session, mc.WORKSPACE)[-1]
        payload = dict(msg["plan"]["options"], plan_id=msg["id"])
        with pytest.raises(mixed.MixedError, match="计划"):
            asyncio.run(mixed.integrate(db, user_id=uid, project_id=pid, payload=dict(payload, match="strict")))
        db.rollback()
        run = asyncio.run(mixed.integrate(db, user_id=uid, project_id=pid, payload=payload))
        assert run.review_status == "PENDING"
        assert db.get(SkillRun, run.skill_run_id).status == "SUCCEEDED"
        assert run.output_json["qualitative"]["themes"][0]["evidence"][0]["raw_quote"]
        assert mc.chat.history(db, pid, uid, session, mc.WORKSPACE)[-1]["run_id"] == run.analysis_run_id
        with pytest.raises(mixed.MixedError, match="计划"):
            asyncio.run(mixed.integrate(db, user_id=uid, project_id=pid, payload=payload))
        db.rollback()
        ask = dict(data, parent_id=run.analysis_run_id, session_id=session, intent="question")
        from app.modules.m3_analysis_artifacts import center
        artifact, version = center.create_from_analysis(db, user_id=uid, project_id=pid, run_id=run.analysis_run_id)
        with pytest.raises(center.ArtifactCenterError, match="对外展示许可"):
            center.check_mixed_export(db, version, artifact)
        policy.allow_display = True
        db.commit()
        center.check_mixed_export(db, version, artifact)
        answers = iter([dict(answer="参照第1行", rows=[1]), dict(answer="两侧分别报告，仍需核对群体。", rows=[1])])

        async def answer(self, **kwargs):
            return json.dumps(next(answers))

        monkeypatch.setattr(mixed.LLMAdapter, "generate", answer)
        asyncio.run(mc.turn(db, uid, pid, ask))
        reply = mc.chat.history(db, pid, uid, session, mc.WORKSPACE)[-1]
        assert reply["rows"] == [1] and reply["content"] == "两侧分别报告，仍需核对群体。"
        policy.allow_llm = False
        db.commit()
        with pytest.raises(mixed.MixedError, match="授权"):
            asyncio.run(mc.turn(db, uid, pid, ask))


@pytest.mark.parametrize("problem", ["unknown", "orphan", "insufficient", "number", "scale", "causal"])
def test_mixed_conversation_rejects_untraceable_claims(problem):
    from app.modules.statistics.mixed_chat import verify

    refs = dict(qualitative_refs=["T1"], quantitative_refs=["s1"])
    row = dict(**refs, joint_key="投入", comparison_note="群体不同", sample_relation="未知", relation="complementary")
    claim = dict(**refs, statement="仅作对照")
    if problem == "unknown":
        row["quantitative_refs"] = ["missing"]
    elif problem == "orphan":
        claim["quantitative_refs"] = ["s2"]
    elif problem == "insufficient":
        row["relation"] = "insufficient"
    elif problem == "number":
        row["numeric_anchor"] = "87.54"
    elif problem == "scale":
        claim["statement"] = "样本均值处于量表中间区域"
    elif problem == "causal":
        claim["statement"] = "收入导致意愿变化"
    value = _output(joint_display=[row], meta_inferences=[claim])
    with pytest.raises(ValueError):
        verify(value, value.model_dump(), [{"theme_key":"T1"}],
               [{"stat_result_id":"s1","mean":4.2}, {"stat_result_id":"s2","mean":87.54}])
