"""混合方法 Skill 双能力：设计（阶段二）与实证整合（阶段五）必须同时可用。

1.1.0 把 manifest 的输入输出契约整体换成了整合契约，阶段二的「混合方法设计」
在 ``run_skill`` 的输入校验阶段就会被整合契约拒绝，且 SKILL.md 也不再包含设计
方法学。这里把三类约束钉住：

* manifest 支持同一版本声明多项能力契约，且拒绝重复/冲突声明；
* 设计链路必须显式点名 ``contract_task="design"``，整合链路继续走主契约；
* 只有声明了 design 能力的版本才能做设计（1.1.0 调 design 必须报错而不是静默降级）。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import (
    DesignDocument,
    DesignDocumentVersion,
    Project,
    SkillRun,
    SkillVersion,
    User,
)
from app.modules.m1_research_design import studio
from app.skills.errors import ManifestInvalid
from app.skills.executor import run_skill
from app.skills.manifest import DEFAULT_CONTRACT_TASK, parse_manifest
from app.skills.registry import restore_status_snapshot, set_status, status_snapshot

SKILL_ID = "wenye-mixed-methods"

DESIGN_PAYLOAD = {
    "project_id": "prj_contract_1",
    "research_question": "非遗传承的收入困境如何影响传承意愿？",
    "fieldwork_context": "社区非遗传承调查",
    "target_population": "传承人与周边居民",
    "qualitative_purpose": "理解传承意愿的形成机制",
    "quantitative_purpose": "估计传承意愿的分布与组间差异",
    "preferred_design": "explanatory_sequential",
    "constraints": ["单次田野窗口 6 周"],
}

MIXED_DESIGN_OUTPUT = {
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
            "sampling_spec": {
                "target_population": "传承人",
                "sampling_unit": "个人",
                "strategy": "普查式发放",
                "planned_size": 120,
                "size_basis": "quota_practical",
            },
            "timing": "before",
        },
        {
            "strand": "qualitative",
            "purpose": "解释低意愿的形成机制",
            "linked_research_question": "子问题 1",
            "methods": ["半结构化访谈"],
            "sampling_spec": {
                "target_population": "低意愿受访者",
                "sampling_unit": "个人",
                "strategy": "目的性抽样",
                "planned_size": 8,
                "size_basis": "saturation_judgement",
            },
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

BASE_MANIFEST = {
    "skill_id": "demo-skill",
    "version": "1.0.0",
    "description": "测试用 manifest",
    "input_contract": "mixed_methods_integration_input",
    "output_contract": "mixed_methods_integration_output",
}


# ---------------------------------------------------------------- manifest


def test_single_contract_manifest_keeps_primary_only() -> None:
    manifest = parse_manifest(dict(BASE_MANIFEST))
    assert manifest.contract_tasks == [DEFAULT_CONTRACT_TASK]
    primary = manifest.contract_for(None)
    assert primary.input_contract == "mixed_methods_integration_input"
    assert manifest.contract_for("primary").output_contract == "mixed_methods_integration_output"


def test_manifest_declares_second_capability() -> None:
    manifest = parse_manifest(
        {
            **BASE_MANIFEST,
            "contracts": [
                {
                    "task": "design",
                    "input_contract": "mixed_methods_design_input",
                    "output_contract": "mixed_methods_design_output",
                }
            ],
        }
    )
    assert manifest.contract_tasks == ["primary", "design"]
    design = manifest.contract_for("design")
    assert design.input_contract == "mixed_methods_design_input"


def test_manifest_rejects_unknown_capability() -> None:
    manifest = parse_manifest(dict(BASE_MANIFEST))
    with pytest.raises(ManifestInvalid) as excinfo:
        manifest.contract_for("design")
    assert "未声明能力" in str(excinfo.value)


def test_manifest_rejects_duplicate_capability_and_primary_shadow() -> None:
    duplicated = {
        **BASE_MANIFEST,
        "contracts": [
            {"task": "design", "input_contract": "a_input", "output_contract": "a_output"},
            {"task": "design", "input_contract": "b_input", "output_contract": "b_output"},
        ],
    }
    with pytest.raises(ManifestInvalid):
        parse_manifest(duplicated)

    shadow = {
        **BASE_MANIFEST,
        "contracts": [
            {"task": "primary", "input_contract": "a_input", "output_contract": "a_output"}
        ],
    }
    with pytest.raises(ManifestInvalid):
        parse_manifest(shadow)


def test_shipped_versions_declare_expected_capabilities() -> None:
    from pathlib import Path

    from app.skills.registry import read_manifest

    root = Path("skill_definitions") / SKILL_ID
    assert read_manifest(root / "1.1.0").contract_tasks == [DEFAULT_CONTRACT_TASK], (
        "1.1.0 已冻结为整合版，不应出现设计能力"
    )
    combined = read_manifest(root / "1.2.0")
    assert combined.contract_tasks == ["primary", "design"]
    assert combined.contract_for("design").output_contract == "mixed_methods_design_output"
    instructions = (root / "1.2.0" / "SKILL.md").read_text(encoding="utf-8")
    # 两项能力的方法学都必须在同一份正文里，否则启用 1.2.0 后设计质量会退化。
    assert "研究设计" in instructions and "实证整合" in instructions
    assert "design_only" in instructions and "numeric_anchor" in instructions


# ---------------------------------------------------------------- 数据夹具


@pytest.fixture()
def workspace():
    from app.core.security import ensure_user

    with SessionLocal() as db:
        user = ensure_user(db, "usr_contract_owner")
        user.display_name = "契约测试"
        user.role = "user"
        project = db.get(Project, "prj_contract_1")
        if project is None:
            project = Project(
                project_id="prj_contract_1",
                owner_user_id=user.user_id,
                name="双能力验证项目",
                topic="非遗传承意愿",
                status="active",
            )
            db.add(project)
        db.commit()
    yield {"user_id": user.user_id, "project_id": project.project_id}
    with SessionLocal() as db:
        runs = [r.skill_run_id for r in db.query(SkillRun).filter(SkillRun.created_by == user.user_id)]
        if runs:
            from app.core.db_models import ExternalCallAudit

            db.query(ExternalCallAudit).filter(ExternalCallAudit.skill_run_id.in_(runs)).delete(
                synchronize_session=False
            )
        doc_ids = [
            row.document_id
            for row in db.query(DesignDocument).filter(DesignDocument.project_id == project.project_id)
        ]
        if doc_ids:
            db.query(DesignDocumentVersion).filter(
                DesignDocumentVersion.document_id.in_(doc_ids)
            ).delete(synchronize_session=False)
        db.query(DesignDocument).filter(DesignDocument.project_id == project.project_id).delete(
            synchronize_session=False
        )
        db.query(SkillRun).filter(SkillRun.created_by == user.user_id).delete()
        db.query(Project).filter(Project.project_id == project.project_id).delete()
        db.query(User).filter(User.user_id == user.user_id).delete()
        db.commit()


@pytest.fixture()
def skill_state():
    from app.skills.registry import sync_registry as _sync

    with SessionLocal() as db:
        _sync(db)
        snapshot = status_snapshot(db, skill_ids=[SKILL_ID])

    class _State:
        def enable(self, version: str) -> str:
            with SessionLocal() as db:
                record = db.scalar(
                    select(SkillVersion).where(
                        SkillVersion.skill_id == SKILL_ID, SkillVersion.version == version
                    )
                )
                assert record is not None, f"未登记 {SKILL_ID}@{version}"
                if record.status != "enabled":
                    set_status(db, record.skill_version_id, "enabled", reviewer="pytest")
                return record.skill_version_id

    state = _State()
    yield state
    with SessionLocal() as db:
        restore_status_snapshot(db, snapshot)


# ---------------------------------------------------------------- 执行器分流


def test_design_payload_is_rejected_without_contract_task(workspace, skill_state) -> None:
    """不点名能力时走主契约（整合），设计输入必须被挡住——这是 1.1.0 的原始故障。"""

    skill_state.enable("1.2.0")
    with SessionLocal() as db:
        run = run_skill(
            db,
            skill_id=SKILL_ID,
            user_id=workspace["user_id"],
            payload=DESIGN_PAYLOAD,
            project_id=workspace["project_id"],
            mode="validate",
            raise_on_error=False,
        )
        assert run.status == "FAILED"
        assert run.error_code == "INVALID_INPUT"


def test_design_payload_validates_with_contract_task(workspace, skill_state) -> None:
    skill_state.enable("1.2.0")
    with SessionLocal() as db:
        run = run_skill(
            db,
            skill_id=SKILL_ID,
            user_id=workspace["user_id"],
            payload=DESIGN_PAYLOAD,
            project_id=workspace["project_id"],
            mode="validate",
            contract_task="design",
            raise_on_error=False,
        )
        assert run.status == "VALIDATED", run.error_message
        assert run.input_snapshot["contract_task"] == "design"
        assert run.input_snapshot["input_contract"] == "mixed_methods_design_input"


def test_frozen_integration_version_cannot_run_design(workspace, skill_state) -> None:
    skill_state.enable("1.1.0")
    with SessionLocal() as db:
        with pytest.raises(ManifestInvalid) as excinfo:
            run_skill(
                db,
                skill_id=SKILL_ID,
                user_id=workspace["user_id"],
                payload=DESIGN_PAYLOAD,
                project_id=workspace["project_id"],
                mode="validate",
                contract_task="design",
            )
        assert "未声明能力" in str(excinfo.value)


def test_design_generation_succeeds_on_combined_version(
    workspace, skill_state, monkeypatch: pytest.MonkeyPatch
) -> None:
    """设计链路端到端：走 1.2.0 的 design 契约，快照留下能力名与两份契约。"""

    skill_state.enable("1.2.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    monkeypatch.setattr(settings, "allow_dev_user_header", True, raising=False)

    # Keep the adapter's configuration check independent of developer credentials.
    monkeypatch.setattr(settings, "llm_api_key", "test-only")
    monkeypatch.setattr(settings, "llm_base_url", "https://example.invalid/v1")
    monkeypatch.setattr(settings, "llm_model", "mock")

    async def fake_generate(self, *, system, user, response_format=None, max_tokens=None):
        return json.dumps(MIXED_DESIGN_OUTPUT, ensure_ascii=False)

    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", fake_generate)

    with SessionLocal() as db:
        result = asyncio.run(
            studio.generate_design(
                db,
                project_id=workspace["project_id"],
                user_id=workspace["user_id"],
                design_type="mixed",
                payload=dict(DESIGN_PAYLOAD),
            )
        )
        assert result["review_status"] == "PENDING"
        assert "整合点" in result["markdown"]
        assert result["content"]["design_type"] == "explanatory_sequential"

        run = db.get(SkillRun, result["skill_run_id"])
        assert run is not None and run.status == "SUCCEEDED"
        assert run.input_snapshot["skill_version"] == "1.2.0"
        assert run.input_snapshot["contract_task"] == "design"
        assert run.validation_json["contract"] == "mixed_methods_design_output"


def test_integration_contract_still_primary(workspace, skill_state) -> None:
    """启用 1.2.0 后，不点名能力的调用仍然走整合契约。"""

    skill_state.enable("1.2.0")
    with SessionLocal() as db:
        record = db.scalar(
            select(SkillVersion).where(SkillVersion.skill_id == SKILL_ID, SkillVersion.version == "1.2.0")
        )
        from app.skills.registry import manifest_for

        manifest = manifest_for(record)
        assert manifest.contract_for(None).output_contract == "mixed_methods_integration_output"
        assert manifest.input_contract == "mixed_methods_integration_input"
