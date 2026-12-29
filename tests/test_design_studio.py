"""阶段二验收：设计工作室（研究设计 / 访谈 / 问卷 / 混合方法）。

两条主线：

1. **契约防线**：缺要素、缺出处、缺整合点的输出会被拒绝；
2. **端到端链路**：生成 → 契约校验 → SkillRun 落库 → 版本保存 → 人工修改 → 审核。

模型调用被替换为固定 JSON，本测试不发起任何真实网络请求。
"""

from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import (
    DesignDocument,
    DesignDocumentVersion,
    ExternalCallAudit,
    Project,
    SkillRun,
    SkillVersion,
    User,
)
from app.modules.m1_research_design import studio
from app.modules.m1_research_design.studio import DesignUnavailable
from app.skills.registry import restore_status_snapshot, set_status, status_snapshot, sync_registry
from app.skills.schemas.design_studio import (
    InterviewDesignOutput,
    MixedMethodsDesignOutput,
    SurveyDesignOutput,
)
from app.skills.schemas.research_design import ResearchDesignOutput

ALIGNMENT = [
    {"stage": "research_question", "element": "主问题：非遗如何在社区中被传承", "supports": "—", "carrier": "第 1 节", "status": "aligned"},
    {"stage": "theory", "element": "实践理论（惯习与场域）", "supports": "子问题 1 的解释框架", "carrier": "第 2 节", "status": "aligned"},
    {"stage": "method", "element": "半结构化访谈", "supports": "子问题 1", "carrier": "访谈模块 A", "status": "aligned"},
    {"stage": "sampling", "element": "目的性抽样", "supports": "访谈对象", "carrier": "抽样方案第 1 段", "status": "aligned"},
    {"stage": "ethics", "element": "书面知情同意", "supports": "涉及人的全部资料", "carrier": "附录 A", "status": "aligned"},
    {"stage": "analysis", "element": "主题分析", "supports": "子问题 1", "carrier": "分析步骤 A1–A3", "status": "aligned"},
]

RESEARCH_OUTPUT = {
    "research_question": "社区非遗如何在日常实践中被传承与改写？",
    "sub_questions": ["传承人的日常实践形态是什么？", "社区居民如何评价这些实践？"],
    "theoretical_framework": "以实践理论的「惯习—场域」解释传承的再生产，适用边界是不涉及跨区域比较。",
    "methodology": "质性为主，半结构化访谈结合参与式观察。",
    "design_type": "单案例质性研究",
    "method_rationale": "研究问题关注过程与意义，需要可追溯的深度资料。",
    "rejected_alternatives": ["纯问卷：无法回答「如何」类问题"],
    "data_collection": "访谈 10 人，观察 15 次。",
    "sampling": "目的性抽样，从社区传承人名录中选取。",
    "sampling_spec": {
        "target_population": "社区内非遗传承人",
        "sampling_unit": "个人",
        "strategy": "目的性抽样",
        "planned_size": 10,
        "size_basis": "saturation_judgement",
        "size_calculation": "",
        "access_and_entry": "经社区文化站介绍进入",
        "refusal_handling": "拒绝者改由同群体推荐替代",
        "recruitment_channels": ["社区文化站"],
    },
    "ethics": ["书面知情同意", "引文匿名化"],
    "analysis_plan": ["开放编码后归并主题"],
    "analysis_steps": [
        {
            "step_id": "A1",
            "linked_research_question": "子问题 1",
            "data_type": "qualitative",
            "method": "开放编码",
            "unit_of_analysis": "语句",
            "software": "人工 + 表格",
            "quality_criteria": "双人编码一致性 ≥ 0.8",
        }
    ],
    "feasibility": ["两周内可完成首轮访谈"],
    "alignment_matrix": ALIGNMENT,
    "assumption_log": ["社区传承人名录的完整性待确认"],
    "literature_gaps": ["尚缺本地非遗传承的实证研究全文"],
    "references": [
        {
            "title": "将心比心：论中国社会学的田野调查",
            "authors": ["周飞舟"],
            "year": 2021,
            "source": "中国社会科学",
            "verification_level": "metadata_only",
            "claim_supported": "田野调查需长期沉浸",
        }
    ],
    "review_status": "PENDING",
}

INTERVIEW_OUTPUT = {
    "research_question": "传承人如何理解自己的技艺价值？",
    "design_rationale": "先事实后评价，逐步深入。",
    "modules": [
        {
            "module_id": "A",
            "title": "学艺经历",
            "objective": "还原进入路径",
            "linked_research_question": "子问题 1",
            "questions": [
                {
                    "question_id": "A1",
                    "module_id": "A",
                    "kind": "core",
                    "text": "您最初是怎么开始学这门技艺的？",
                    "probes": ["当时是谁介绍的？", "第一个月主要做什么？"],
                    "linked_research_question": "子问题 1",
                    "purpose": "获取入行路径的具体过程",
                }
            ],
        }
    ],
    "consent_items": [
        {"item_id": "c1", "text": "本次访谈用于学术研究，成果可能公开发表。", "mandatory": True},
        {"item_id": "c2", "text": "您可以随时退出，退出不会影响任何权益。", "mandatory": True},
        {"item_id": "c3", "text": "是否同意录音？不同意时我们只做笔记。", "mandatory": True, "requires_explicit_consent": True},
    ],
    "ethics_notes": ["涉及收入的问题可以不回答"],
    "pretest_plan": [
        {"stage": "cognitive_interview", "participants": "2 位同行", "method": "出声思考", "focus": ["问题是否被理解"], "revision_trigger": "超过 1/3 问题需重复解释"}
    ],
    "revision_log": [{"version": "v1", "changed": ["合并两个重复问题"], "reason": "预测试反馈", "based_on": "2 场试访"}],
    "field_note_template": ["现场氛围", "非语言信息"],
    "open_questions": ["是否访谈学徒"],
    "review_status": "PENDING",
}

SURVEY_OUTPUT = {
    "research_question": "社区居民对非遗保护的参与意愿受哪些因素影响？",
    "design_rationale": "先定构念再写题项。",
    "constructs": [
        {
            "construct_id": "C1",
            "name": "参与意愿",
            "definition": "居民未来一年参加非遗活动的意向强度",
            "dimensions": ["活动参与", "付费支持"],
            "indicators": ["参加频次意向", "愿意支付的金额区间"],
            "linked_research_question": "主问题",
        }
    ],
    "scales": [
        {
            "scale_id": "S1",
            "name": "参与意愿量表（自编）",
            "source_type": "self_developed",
            "citation": "",
            "permission_note": "",
            "points": 7,
            "labels": ["1 非常不同意", "7 非常同意"],
        }
    ],
    "items": [
        {
            "item_id": "Q1",
            "construct_id": "C1",
            "dimension": "活动参与",
            "text": "未来一年我愿意参加本社区的非遗活动。",
            "item_type": "likert",
            "scale_id": "S1",
            "analysis_use": "计算参与意愿均值",
        }
    ],
    "sections": [{"section_id": "S-A", "title": "参与意愿", "purpose": "测量主构念", "item_ids": ["Q1"]}],
    "sampling_spec": {
        "target_population": "社区常住居民",
        "sampling_unit": "个人",
        "strategy": "分层配额",
        "planned_size": 150,
        "size_basis": "quota_practical",
        "size_calculation": "",
        "recruitment_channels": ["社区活动中心"],
    },
    "pretest_plan": {"expert_review": "2 位专家评审", "cognitive_interview": "5 人", "quantitative_pilot": "30 人", "reliability_check": ["Cronbach's α 分维度"], "revision_trigger": "题总相关 < 0.30 的题删除"},
    "bias_controls": ["匿名回收", "正反向题混排"],
    "ethics_notes": ["首屏知情同意"],
    "analysis_alignment": ["Q1 → 描述统计与分组比较"],
    "references": [],
    "review_status": "PENDING",
}

MIXED_OUTPUT = {
    "research_question": "非遗传承的收入困境如何影响传承意愿？",
    "design_type": "explanatory_sequential",
    "notation": "QUAN → qual",
    "rationale": "先用问卷识别低意愿群体，再用访谈解释原因。",
    "priority": "quantitative",
    "strands": [
        {
            "strand": "quantitative",
            "purpose": "识别意愿分布与影响因素",
            "linked_research_question": "主问题",
            "methods": ["问卷"],
            "sampling_spec": {"target_population": "传承人", "sampling_unit": "个人", "strategy": "普查式发放", "planned_size": 120, "size_basis": "quota_practical"},
            "timing": "before",
        },
        {
            "strand": "qualitative",
            "purpose": "解释低意愿的形成机制",
            "linked_research_question": "子问题 1",
            "methods": ["半结构化访谈"],
            "sampling_spec": {"target_population": "低意愿受访者", "sampling_unit": "个人", "strategy": "目的性抽样", "planned_size": 8, "size_basis": "saturation_judgement"},
            "timing": "after",
        },
    ],
    "integration_points": [
        {
            "point_id": "I1",
            "strategy": "connecting",
            "when": "问卷分析后、访谈抽样前",
            "qualitative_element": "访谈抽样名单",
            "quantitative_element": "意愿得分最低的 20%",
            "joint_display_plan": "按意愿分组列出质性解释主题",
            "meta_inference_plan": "两链一致时下机制性推论，不一致时报告差异",
            "risk_note": "两链抽样框不同，合并比较需谨慎",
        }
    ],
    "quality_criteria": ["质性双人编码", "定量报告效应量与置信区间"],
    "feasibility": ["需要两套人手"],
    "risks": ["问卷回收率不足", "低意愿群体难接触", "两链时间错位"],
    "execution_scope": "design_only",
    "review_status": "PENDING",
}


@pytest.fixture()
def workspace():
    suffix = uuid4().hex[:8]
    user_id = f"u_dsd_{suffix}"
    project_id = f"prj_dsd_{suffix}"
    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"{user_id}@example.com"))
        db.flush()
        db.add(Project(project_id=project_id, name="设计工作室测试项目", owner_user_id=user_id, topic="非遗传承"))
        db.commit()

    yield {"user_id": user_id, "project_id": project_id}

    with SessionLocal() as db:
        docs = [
            item.document_id
            for item in db.query(DesignDocument).filter(DesignDocument.project_id == project_id).all()
        ]
        if docs:
            db.query(DesignDocumentVersion).filter(DesignDocumentVersion.document_id.in_(docs)).delete(synchronize_session=False)
            db.query(DesignDocument).filter(DesignDocument.document_id.in_(docs)).delete(synchronize_session=False)
        run_ids = [item.skill_run_id for item in db.query(SkillRun).filter(SkillRun.created_by == user_id).all()]
        if run_ids:
            db.query(ExternalCallAudit).filter(ExternalCallAudit.skill_run_id.in_(run_ids)).delete(synchronize_session=False)
        db.query(SkillRun).filter(SkillRun.created_by == user_id).delete()
        db.query(Project).filter(Project.project_id == project_id).delete()
        db.query(User).filter(User.user_id == user_id).delete()
        db.commit()


DESIGN_SKILL_TARGETS = {
    "wenye-research-design": "1.1.0",
    "wenye-interview-design": "1.0.0",
    "wenye-survey-design": "1.0.0",
    "wenye-mixed-methods": "1.2.0",
}


def _enable_design_skills() -> dict[str, str]:
    """临时启用四个设计 Skill，返回启用前的完整状态快照。

    返回值必须是**快照**而不是「被改动的 id 列表」：恢复时要还原成测试前的取值，
    而不是一律写成 registered——后者会把管理员手工启用的版本一起改掉。
    """

    with SessionLocal() as db:
        sync_registry(db)
        snapshot = status_snapshot(db)
        for skill_id, version in DESIGN_SKILL_TARGETS.items():
            record = db.scalar(
                select(SkillVersion).where(
                    SkillVersion.skill_id == skill_id, SkillVersion.version == version
                )
            )
            if record is None:
                raise AssertionError(f"未登记 {skill_id}@{version}，请确认 skill_definitions 已同步")
            if record.status != "enabled":
                set_status(db, record.skill_version_id, "enabled", reviewer="pytest")
    return snapshot


def _restore_skill_status(snapshot: dict[str, str]) -> None:
    """把 Skill 启用状态还原到快照值（逐条赋值，避免 set_status 的连带停用）。"""

    with SessionLocal() as db:
        restore_status_snapshot(db, snapshot)


# ---------------------------------------------------------------- 契约防线


def test_research_output_requires_all_six_stages() -> None:
    payload = dict(RESEARCH_OUTPUT)
    payload["alignment_matrix"] = [row for row in ALIGNMENT if row["stage"] != "ethics"]
    with pytest.raises(Exception) as excinfo:
        ResearchDesignOutput.model_validate(payload)
    assert "ethics" in str(excinfo.value)


def test_gap_row_requires_gap_note() -> None:
    payload = dict(RESEARCH_OUTPUT)
    broken = [dict(row) for row in ALIGNMENT]
    broken[1] = {**broken[1], "status": "gap"}
    payload["alignment_matrix"] = broken
    with pytest.raises(Exception) as excinfo:
        ResearchDesignOutput.model_validate(payload)
    assert "gap_note" in str(excinfo.value)


def test_formula_basis_requires_calculation() -> None:
    payload = dict(RESEARCH_OUTPUT)
    payload["sampling_spec"] = {**RESEARCH_OUTPUT["sampling_spec"], "size_basis": "formula", "size_calculation": ""}
    with pytest.raises(Exception) as excinfo:
        ResearchDesignOutput.model_validate(payload)
    assert "size_calculation" in str(excinfo.value)


def test_interview_requires_consent_items() -> None:
    payload = dict(INTERVIEW_OUTPUT)
    payload["consent_items"] = []
    with pytest.raises(Exception) as excinfo:
        InterviewDesignOutput.model_validate(payload)
    assert "知情同意" in str(excinfo.value)


def test_interview_core_question_requires_research_link() -> None:
    payload = json.loads(json.dumps(INTERVIEW_OUTPUT))
    payload["modules"][0]["questions"][0]["linked_research_question"] = ""
    with pytest.raises(Exception) as excinfo:
        InterviewDesignOutput.model_validate(payload)
    assert "linked_research_question" in str(excinfo.value)


def test_published_scale_requires_citation() -> None:
    payload = json.loads(json.dumps(SURVEY_OUTPUT))
    payload["scales"][0]["source_type"] = "published_validated"
    payload["scales"][0]["citation"] = ""
    with pytest.raises(Exception) as excinfo:
        SurveyDesignOutput.model_validate(payload)
    assert "citation" in str(excinfo.value)


def test_item_cannot_reference_undefined_construct() -> None:
    payload = json.loads(json.dumps(SURVEY_OUTPUT))
    payload["items"][0]["construct_id"] = "C9"
    with pytest.raises(Exception) as excinfo:
        SurveyDesignOutput.model_validate(payload)
    assert "未定义的构念" in str(excinfo.value)


def test_mixed_requires_two_strands_and_integration() -> None:
    single = json.loads(json.dumps(MIXED_OUTPUT))
    single["strands"] = [single["strands"][0]]
    with pytest.raises(Exception) as excinfo:
        MixedMethodsDesignOutput.model_validate(single)
    assert "质性链" in str(excinfo.value)

    no_integration = json.loads(json.dumps(MIXED_OUTPUT))
    no_integration["integration_points"] = []
    with pytest.raises(Exception) as excinfo:
        MixedMethodsDesignOutput.model_validate(no_integration)
    assert "整合点" in str(excinfo.value)


# ---------------------------------------------------------------- 渲染


def test_render_covers_four_design_types() -> None:
    research = studio.render_markdown("research", RESEARCH_OUTPUT)
    assert "六要素对齐表" in research and "抽样方案" in research
    assert "仅题录" in research, "文献核验等级必须出现在正文"

    interview = studio.render_markdown("interview", INTERVIEW_OUTPUT)
    assert "知情同意" in interview and "版本修订记录" in interview
    assert "追问" in interview

    survey = studio.render_markdown("survey", SURVEY_OUTPUT)
    assert "量表与来源" in survey and "本研究自编" in survey

    mixed = studio.render_markdown("mixed", MIXED_OUTPUT)
    assert "整合点" in mixed and "阶段五" in mixed


# ---------------------------------------------------------------- 端到端


def test_generate_end_to_end(monkeypatch: pytest.MonkeyPatch, workspace: dict) -> None:
    snapshot = _enable_design_skills()
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)

    captured: dict[str, str] = {}

    async def fake_generate(self, *, system, user, response_format=None, max_tokens=None):
        captured["system"] = system
        captured["user"] = user
        return json.dumps(RESEARCH_OUTPUT, ensure_ascii=False)

    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", fake_generate)

    try:
        with SessionLocal() as db:
            result = asyncio.run(
                studio.generate_design(
                    db,
                    project_id=workspace["project_id"],
                    user_id=workspace["user_id"],
                    design_type="research",
                    payload={"fieldwork_context": "社区非遗调查", "target_population": "传承人与居民"},
                )
            )
            assert result["current_version"] == 1
            assert result["review_status"] == "PENDING", "AI 生成结果必须待人工审核"
            assert result["skill_run_id"].startswith("skr_")
            assert "六要素对齐表" in result["markdown"]
            assert result["content"]["research_question"].startswith("社区非遗")

            run = db.get(SkillRun, result["skill_run_id"])
            assert run is not None and run.status == "SUCCEEDED"
            assert run.input_snapshot["skill_id"] == "wenye-research-design"
            assert run.input_snapshot["standard_snapshot"], "应记录 WY-STD 标准快照"
    finally:
        _restore_skill_status(snapshot)

    assert "六要素" in captured["system"] or "对齐" in captured["system"]
    assert "本次设计输入" in captured["user"]


def test_generate_refuses_when_external_calls_disabled(monkeypatch: pytest.MonkeyPatch, workspace: dict) -> None:
    snapshot = _enable_design_skills()
    monkeypatch.setattr(settings, "external_calls_enabled", False, raising=False)

    async def never_called(self, **_kwargs):  # pragma: no cover - 不应被调用
        raise AssertionError("外部调用关闭时不得请求模型")

    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", never_called)
    try:
        with SessionLocal() as db, pytest.raises(DesignUnavailable) as excinfo:
            asyncio.run(
                studio.generate_design(
                    db,
                    project_id=workspace["project_id"],
                    user_id=workspace["user_id"],
                    design_type="interview",
                    payload={"target_participants": ["传承人"]},
                )
            )
        assert excinfo.value.code == "EXTERNAL_CALLS_DISABLED"
    finally:
        _restore_skill_status(snapshot)


def test_generate_rejects_contract_violation(monkeypatch: pytest.MonkeyPatch, workspace: dict) -> None:
    snapshot = _enable_design_skills()
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)

    bad = dict(INTERVIEW_OUTPUT)
    bad["consent_items"] = []

    async def bad_generate(self, **_kwargs):
        return json.dumps(bad, ensure_ascii=False)

    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", bad_generate)
    try:
        with SessionLocal() as db, pytest.raises(DesignUnavailable) as excinfo:
            asyncio.run(
                studio.generate_design(
                    db,
                    project_id=workspace["project_id"],
                    user_id=workspace["user_id"],
                    design_type="interview",
                    payload={"target_participants": ["传承人"]},
                )
            )
        assert "知情同意" in str(excinfo.value)
        # 校验失败也必须留下可定位的 SkillRun
        failed = db.scalars(select(SkillRun).where(SkillRun.created_by == workspace["user_id"])).all()
        assert any(item.status == "FAILED" for item in failed)
    finally:
        _restore_skill_status(snapshot)


def test_manual_edit_and_review(workspace: dict) -> None:
    with SessionLocal() as db:
        document = studio.get_or_create_document(
            db, project_id=workspace["project_id"], design_type="survey", user_id=workspace["user_id"]
        )
        studio._save_version(
            db,
            document,
            content=SURVEY_OUTPUT,
            markdown=studio.render_markdown("survey", SURVEY_OUTPUT),
            change_source="generated",
            change_note="测试用生成",
            skill_run_id=None,
            user_id=workspace["user_id"],
        )
        db.commit()
        document_id = document.document_id

    with SessionLocal() as db:
        edited = studio.save_manual_edit(
            db,
            document_id=document_id,
            user_id=workspace["user_id"],
            markdown="# 人工改写后的问卷设计\n\n- 删除 Q3\n",
            change_note="按专家意见删题",
        )
        assert edited["current_version"] == 2
        assert edited["status"] == "edited"
        assert edited["review_status"] == "PENDING"
        assert edited["versions"][0]["change_source"] == "manual_edit"

        with pytest.raises(DesignUnavailable) as excinfo:
            studio.review_document(
                db, document_id=document_id, user_id=workspace["user_id"], review_status="APPROVED", note=""
            )
        assert excinfo.value.code == "REVIEW_NOTE_REQUIRED"

        approved = studio.review_document(
            db,
            document_id=document_id,
            user_id=workspace["user_id"],
            review_status="APPROVED",
            note="已核对量表来源与抽样依据，题项与构念一一对应",
        )
        assert approved["review_status"] == "APPROVED"
        assert approved["status"] == "reviewed"


def test_list_documents_returns_four_entries(workspace: dict) -> None:
    with SessionLocal() as db:
        items = studio.list_documents(db, project_id=workspace["project_id"], user_id=workspace["user_id"])
    assert [item["design_type"] for item in items] == ["research", "interview", "survey", "mixed"]
    assert all(item["status"] == "empty" for item in items)


def test_document_ownership_enforced(workspace: dict) -> None:
    with SessionLocal() as db:
        document = studio.get_or_create_document(
            db, project_id=workspace["project_id"], design_type="research", user_id=workspace["user_id"]
        )
        db.commit()
        with pytest.raises(DesignUnavailable) as excinfo:
            studio.save_manual_edit(
                db, document_id=document.document_id, user_id="other-user", markdown="x"
            )
        assert excinfo.value.status_code == 404


def test_generate_repairs_schema_once(monkeypatch: pytest.MonkeyPatch, workspace: dict) -> None:
    """模型多写字段时，应回传问题让它自修一次，而不是整份作废。"""

    snapshot = _enable_design_skills()
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    attempts = {"count": 0}

    async def flaky_generate(self, **_kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            broken = json.loads(json.dumps(INTERVIEW_OUTPUT))
            broken["modules"][0]["extra_note"] = "契约外的字段"
            return json.dumps(broken, ensure_ascii=False)
        return json.dumps(INTERVIEW_OUTPUT, ensure_ascii=False)

    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", flaky_generate)
    try:
        with SessionLocal() as db:
            result = asyncio.run(
                studio.generate_design(
                    db,
                    project_id=workspace["project_id"],
                    user_id=workspace["user_id"],
                    design_type="interview",
                    payload={"target_participants": ["传承人"]},
                )
            )
            assert result["current_version"] == 1
            assert attempts["count"] == 2, "应恰好重试一次"
    finally:
        _restore_skill_status(snapshot)


def test_generate_detects_truncated_output(monkeypatch: pytest.MonkeyPatch, workspace: dict) -> None:
    """输出被长度截断时应给出可操作提示，而不是「JSON 不合法」。"""

    snapshot = _enable_design_skills()
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)

    async def truncated_generate(self, **_kwargs):
        self.last_finish_reason = "length"
        return '{"research_question": "被截断的输出'

    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", truncated_generate)
    try:
        with SessionLocal() as db, pytest.raises(DesignUnavailable) as excinfo:
            asyncio.run(
                studio.generate_design(
                    db,
                    project_id=workspace["project_id"],
                    user_id=workspace["user_id"],
                    design_type="research",
                    payload={"fieldwork_context": "测试"},
                )
            )
        assert excinfo.value.code == "LLM_OUTPUT_TRUNCATED"
    finally:
        _restore_skill_status(snapshot)


def _field_protocol():
    data = json.loads(json.dumps(INTERVIEW_OUTPUT))
    questions = data["modules"][0]["questions"]
    questions[0].update(estimated_minutes=6, audience=["传承人"], priority="essential",
                        deeper_probe="如果提到师承，问首次跟师傅学的具体动作。", listen_for="进入路径与转折")
    for order, kind, minutes in [(0, "opening", 2), (1, "warmup", 1), (3, "closing", 1)]:
        questions.insert(order, dict(question_id=kind, kind=kind, text="访谈引导语", module_id="A",
                                     estimated_minutes=minutes))
    data.update(quality_checks=["A1 不预设家庭传承"], limitations=["本次仅了解受访者本人"],
                revision_log=[], consent_items=[
                    dict(item_id=key, text=text, mandatory=key not in ("recording", "reuse"),
                         requires_explicit_consent=key in ("recording", "reuse"))
                    for key, text in zip(("purpose", "voluntary", "recording", "privacy", "storage", "reuse"),
                                         ("研究用途", "自愿参与", "可以拒绝录音", "匿名处理", "限期保存", "是否另行授权"))
                ], pretest_plan=[dict(data["pretest_plan"][0], stage=stage) for stage in
                                 ("expert_review", "cognitive_interview", "small_pilot")])
    return data


@pytest.mark.parametrize("invalid", ["minutes", "participant", "priority", "probes", "leading", "duplicate",
                                     "module", "consent", "recording", "pretest", "review", "link", "double"])
def test_interview_protocol_refuses_invalid_design(invalid):
    from app.skills.schemas import InterviewProtocolOutput

    data = _field_protocol()
    context = dict(duration_minutes=10, target_participants=["传承人"])
    InterviewProtocolOutput.model_validate(data, context=context)
    q = data["modules"][0]["questions"][2]
    if invalid == "minutes":
        q["estimated_minutes"] = 7
    elif invalid == "participant":
        context["target_participants"].append("学徒")
    elif invalid == "priority":
        q["priority"] = "optional"
    elif invalid == "probes":
        q["probes"] = ["换一种方式呢？"] * 2
    elif invalid == "leading":
        q["probes"][0] = "您是不是也觉得补贴太少？"
    elif invalid == "duplicate":
        q["question_id"] = "opening"
    elif invalid == "module":
        q["module_id"] = "other"
    elif invalid == "consent":
        data["consent_items"][0]["item_id"] = "reuse"
    elif invalid == "recording":
        data["consent_items"][2]["mandatory"] = True
    elif invalid == "pretest":
        data["pretest_plan"][1]["revision_trigger"] = ""
    elif invalid == "review":
        data["review_status"] = "APPROVED"
    elif invalid == "link":
        del q["linked_research_question"]
    elif invalid == "double":
        q["text"] = "您何时开始的？目前有困难吗？"
    with pytest.raises(ValueError):
        InterviewProtocolOutput.model_validate(data, context=context)


def test_interview_protocol_v11_repair_and_trace(workspace, skill_state, monkeypatch):
    skill_state.enable("wenye-interview-design", "1.1.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True)
    prompts = []

    async def answer(self, *, system, user, **kwargs):
        prompts.append((system, user))
        response = _field_protocol()
        if len(prompts) == 1:
            response["modules"][0]["questions"][2]["estimated_minutes"] = 20
        return json.dumps(response, ensure_ascii=False)

    monkeypatch.setattr(studio.LLMAdapter, "generate", answer)
    with SessionLocal() as db:
        result = asyncio.run(studio.generate_design(
            db, **workspace, design_type="interview", payload=dict(duration_minutes=10, target_participants=["传承人"])
        ))
        run = db.get(SkillRun, result["skill_run_id"])
        assert run.status == "SUCCEEDED" and run.input_snapshot["output_contract"] == "interview_protocol_output"
        assert run.input_snapshot["payload"]["duration_minutes"] == 10
        assert result["review_status"] == "PENDING" and result["current_version"] == 1
        assert result["content"]["skill_version"] == "1.1.0"
        assert "进入路径与转折" in result["markdown"] and "10 分钟" in result["markdown"]
        assert len(prompts) == 2 and "超过单场预算" in prompts[1][1]
        assert "电话访谈" in prompts[0][0] and "deeper_probe" in prompts[0][0]


def test_interview_protocol_marks_ambiguous_prompts_for_human_review():
    from app.skills.schemas import InterviewProtocolOutput

    data = _field_protocol()
    q = data["modules"][0]["questions"][2]
    q.update(text="您曾经考虑过离开吗？", audience=["传承人", "学徒"])
    context = dict(target_participants=q["audience"], interview_mode="group", sensitive_topics=["家庭收入"])
    result = InterviewProtocolOutput.model_validate(data, context=context)
    assert any("A1" in hint and "否定" in hint for hint in result.open_questions)
    assert any("保密" in hint for hint in result.open_questions)
    assert any("撤回" in hint for hint in result.open_questions)
    assert result.review_status == "PENDING"
    again = InterviewProtocolOutput.model_validate(result.model_dump(), context=context)
    assert again.open_questions == result.open_questions
