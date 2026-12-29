"""本轮收尾开发专项测试：资料选择的授权闭环。

覆盖七类必须证明的行为（对应本轮任务 1–7）：

1. **授权绕过**：未授权资料不得参与生成，且模型调用必须根本没发生；
2. **跨项目访问**：申报别人的 source_id 按「不属于当前项目」拒绝；
3. **粘贴资料**：参考文本必须登记为项目资料并确认授权，旧字段直接拒绝；
4. **资料撤权**：授权后可用，撤权后再生成必须被拦；
5. **实际模型请求内容**：被捕获的提示词里只有已授权原文，且 trace 记录 id/版本/授权；
6. **Skill 状态恢复**：测试改动后按快照还原，不覆盖管理员手工启用的版本；
7. **文献全文权限**：挂了未授权全文的题录不送入模型，并出现在排除清单。

本文件不发起任何真实网络请求：模型适配器被替换为捕获提示词的替身。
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
    LiteratureImportBatch,
    LiteratureRecord,
    Project,
    Segment,
    SkillRun,
    SkillVersion,
    Source,
    SourcePolicy,
    SourceVersion,
    User,
)
from app.core.storage import save_bytes
from app.modules.m0_literature.service import literature_for_prompt_with_policy
from app.modules.m1_research_design import studio
from app.modules.m1_research_design.studio import DesignUnavailable
from app.modules.s0_shared.materials import (
    MaterialDenied,
    assert_no_free_reference_text,
    project_materials,
    register_text_material,
    resolve_materials,
)
from app.skills.errors import PermissionDenied
from app.skills.executor import _assert_sources_belong_to_scope
from app.skills.registry import restore_status_snapshot, set_status, status_snapshot

SURVEY_OUTPUT = {
    "research_question": "社区居民参与非遗活动的意愿受什么影响？",
    "design_rationale": "先定构念再写题项。",
    "constructs": [],
    "scales": [],
    "items": [],
    "sections": [],
    "sampling_spec": {
        "target_population": "社区常住居民",
        "sampling_unit": "个人",
        "strategy": "分层配额",
        "planned_size": 150,
        "size_basis": "quota_practical",
        "size_calculation": "",
        "recruitment_channels": ["社区活动中心"],
    },
    "pretest_plan": {},
    "bias_controls": [],
    "ethics_notes": [],
    "analysis_alignment": [],
    "references": [],
    "review_status": "PENDING",
}

AUTHORIZED_TEXT = "访谈提纲（已授权）：1. 您从什么时候开始学这门技艺？2. 收入主要来自哪里？"
DENIED_TEXT = "未授权原文：这份资料里写着传承人年收入的具体数字，绝不能出现在提示词中。"
FOREIGN_TEXT = "别的项目资料：这段文字属于另一个项目，不应被当前项目读到。"


def _make_source(db, *, user_id, project_id, title, text, allow_llm, status="READY", version=1):
    source = Source(
        source_id=f"src_{uuid4().hex[:12]}",
        resource_scope="project",
        owner_user_id=user_id,
        project_id=project_id,
        source_type="reference_text",
        title=title,
    )
    db.add(source)
    db.flush()
    storage_key = save_bytes("projects", project_id, source.source_id, version, "material.txt", text.encode("utf-8"))
    row = SourceVersion(
        source_version_id=f"sv_{uuid4().hex[:12]}",
        source_id=source.source_id,
        version_number=version,
        file_name="material.txt",
        storage_key=storage_key,
        content_hash=f"hash-{uuid4().hex[:8]}",
        process_status=status,
    )
    db.add(row)
    db.add(
        SourcePolicy(
            policy_id=f"pol_{uuid4().hex[:12]}",
            source_id=source.source_id,
            consent_status="granted" if allow_llm else "unknown",
            allow_llm=allow_llm,
            allow_cloud=False,
            policy_version="v1-test",
        )
    )
    db.flush()
    return source, row


@pytest.fixture()
def env():
    """两个用户、两个项目、四类资料（已授权 / 未授权 / 跨项目 / 解析中）。"""

    suffix = uuid4().hex[:8]
    user_id = f"u_mat_{suffix}"
    other_user = f"u_mat_other_{suffix}"
    project_id = f"prj_mat_{suffix}"
    other_project = f"prj_mat_other_{suffix}"

    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"{user_id}@example.com"))
        db.add(User(user_id=other_user, email=f"{other_user}@example.com"))
        db.flush()
        db.add(Project(project_id=project_id, name="资料授权测试项目", owner_user_id=user_id, topic="非遗参与意愿"))
        db.add(Project(project_id=other_project, name="别人的项目", owner_user_id=other_user, topic="无关主题"))
        db.flush()

        allowed, allowed_v = _make_source(
            db, user_id=user_id, project_id=project_id, title="已授权访谈提纲", text=AUTHORIZED_TEXT, allow_llm=True
        )
        denied, denied_v = _make_source(
            db, user_id=user_id, project_id=project_id, title="未授权访谈记录", text=DENIED_TEXT, allow_llm=False
        )
        foreign, foreign_v = _make_source(
            db, user_id=other_user, project_id=other_project, title="别人的资料", text=FOREIGN_TEXT, allow_llm=True
        )
        processing, processing_v = _make_source(
            db,
            user_id=user_id,
            project_id=project_id,
            title="解析中的问卷",
            text="问卷原文",
            allow_llm=True,
            status="PROCESSING",
        )
        # 同一份资料的第二个版本，用于验证「按申报版本取文」。
        v2_key = save_bytes(
            "projects", project_id, allowed.source_id, 2, "material.txt", b"AUTHORIZED v2 text"
        )
        allowed_v2 = SourceVersion(
            source_version_id=f"sv_{uuid4().hex[:12]}",
            source_id=allowed.source_id,
            version_number=2,
            file_name="material.txt",
            storage_key=v2_key,
            content_hash=f"hash-{uuid4().hex[:8]}",
            process_status="READY",
        )
        db.add(allowed_v2)
        db.commit()

        ids = {
            "user_id": user_id,
            "other_user": other_user,
            "project_id": project_id,
            "other_project": other_project,
            "allowed": allowed.source_id,
            "allowed_version": allowed_v.source_version_id,
            "allowed_v2": allowed_v2.source_version_id,
            "denied": denied.source_id,
            "denied_version": denied_v.source_version_id,
            "foreign": foreign.source_id,
            "foreign_version": foreign_v.source_version_id,
            "processing": processing.source_id,
            "processing_version": processing_v.source_version_id,
        }

    yield ids

    with SessionLocal() as db:
        docs = [
            item.document_id
            for item in db.query(DesignDocument).filter(DesignDocument.project_id == project_id).all()
        ]
        if docs:
            db.query(DesignDocumentVersion).filter(
                DesignDocumentVersion.document_id.in_(docs)
            ).delete(synchronize_session=False)
            db.query(DesignDocument).filter(DesignDocument.document_id.in_(docs)).delete(
                synchronize_session=False
            )
        db.query(SkillRun).filter(SkillRun.created_by == user_id).delete()
        db.query(LiteratureRecord).filter(LiteratureRecord.project_id == project_id).delete()
        db.query(LiteratureImportBatch).filter(LiteratureImportBatch.project_id == project_id).delete()
        # 两个项目下的资料都要按外键顺序清：先片段、再策略、再版本、最后资料。
        source_ids = [
            item.source_id
            for item in db.query(Source)
            .filter(Source.project_id.in_([project_id, other_project]))
            .all()
        ]
        if source_ids:
            version_ids = [
                item.source_version_id
                for item in db.query(SourceVersion).filter(SourceVersion.source_id.in_(source_ids)).all()
            ]
            if version_ids:
                db.query(Segment).filter(Segment.source_version_id.in_(version_ids)).delete(
                    synchronize_session=False
                )
            db.query(SourcePolicy).filter(SourcePolicy.source_id.in_(source_ids)).delete(
                synchronize_session=False
            )
            db.query(SourceVersion).filter(SourceVersion.source_id.in_(source_ids)).delete(
                synchronize_session=False
            )
            db.query(Source).filter(Source.source_id.in_(source_ids)).delete(synchronize_session=False)
        db.query(Project).filter(Project.project_id.in_([project_id, other_project])).delete()
        db.query(User).filter(User.user_id.in_([user_id, other_user])).delete()
        db.commit()


def _fake_adapter(captured: dict, output: dict):
    async def fake_generate(self, *, system, user, response_format=None, max_tokens=None):
        captured["system"] = system
        captured["user"] = user
        captured["calls"] = captured.get("calls", 0) + 1
        return json.dumps(output, ensure_ascii=False)

    return fake_generate


# ---------------------------------------------------------------- 授权绕过


def test_unauthorized_source_is_blocked_before_model_call(monkeypatch, env, skill_state) -> None:
    """未授权资料必须在模型调用前被拦下——不是「调用完再拒绝」。"""

    skill_state.enable("wenye-survey-design", "1.0.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    captured: dict = {}
    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", _fake_adapter(captured, SURVEY_OUTPUT))

    with SessionLocal() as db, pytest.raises(DesignUnavailable) as excinfo:
        asyncio.run(
            studio.generate_design(
                db,
                project_id=env["project_id"],
                user_id=env["user_id"],
                design_type="survey",
                payload={
                    "target_population": "居民",
                    "authorized_source_ids": [env["denied"]],
                },
            )
        )

    assert excinfo.value.code == "MATERIAL_NOT_AUTHORIZED"
    assert "未授权" in str(excinfo.value)
    assert captured == {}, "资料未授权时不得发生任何模型调用"

    with SessionLocal() as db:
        runs = db.scalars(select(SkillRun).where(SkillRun.created_by == env["user_id"])).all()
        assert runs == [], "拦截发生在预检之前，不应留下执行记录"


def test_deleted_source_is_blocked(monkeypatch, env, skill_state) -> None:
    skill_state.enable("wenye-survey-design", "1.0.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    captured: dict = {}
    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", _fake_adapter(captured, SURVEY_OUTPUT))

    from datetime import datetime

    with SessionLocal() as db:
        source = db.get(Source, env["allowed"])
        source.deleted_at = datetime.utcnow()
        db.commit()

    with SessionLocal() as db:
        resolution = resolve_materials(
            db, project_id=env["project_id"], user_id=env["user_id"], refs=[env["allowed"]]
        )
    assert not resolution.ok
    assert resolution.denials[0].reason == "deleted"

    with SessionLocal() as db, pytest.raises(PermissionDenied):
        _assert_sources_belong_to_scope(
            db, [env["allowed"]], project_id=env["project_id"], user_id=env["user_id"]
        )


def test_processing_source_is_blocked(env) -> None:
    with SessionLocal() as db:
        resolution = resolve_materials(
            db, project_id=env["project_id"], user_id=env["user_id"], refs=[env["processing"]]
        )
    assert not resolution.ok
    assert resolution.denials[0].reason == "processing"


# ---------------------------------------------------------------- 跨项目访问


def test_cross_project_source_is_rejected(monkeypatch, env, skill_state) -> None:
    skill_state.enable("wenye-survey-design", "1.0.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    captured: dict = {}
    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", _fake_adapter(captured, SURVEY_OUTPUT))

    with SessionLocal() as db, pytest.raises(DesignUnavailable) as excinfo:
        asyncio.run(
            studio.generate_design(
                db,
                project_id=env["project_id"],
                user_id=env["user_id"],
                design_type="survey",
                payload={"target_population": "居民", "authorized_source_ids": [env["foreign"]]},
            )
        )

    assert excinfo.value.code == "MATERIAL_NOT_AUTHORIZED"
    assert "不属于当前项目" in str(excinfo.value)
    assert captured == {}


def test_executor_scope_guard_rejects_cross_project(env) -> None:
    with SessionLocal() as db, pytest.raises(PermissionDenied) as excinfo:
        _assert_sources_belong_to_scope(
            db, [env["foreign"]], project_id=env["project_id"], user_id=env["user_id"]
        )
    assert "不属于当前项目" in str(excinfo.value)


# ---------------------------------------------------------------- 粘贴资料


def test_pasted_text_must_be_registered_and_reaches_prompt(monkeypatch, env, skill_state) -> None:
    """粘贴文本先登记为项目资料；生成时按 id 取回原文，正文真的进了提示词。"""

    skill_state.enable("wenye-survey-design", "1.0.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)

    with SessionLocal() as db:
        created = register_text_material(
            db,
            project_id=env["project_id"],
            user_id=env["user_id"],
            title="旧版问卷题目",
            text="Q1 我每年参加社区非遗活动不少于 3 次。\nQ2 我愿意为非遗活动付费。",
            allow_llm=True,
        )
    assert created["allow_llm"] is True
    assert created["content_hash"]

    with SessionLocal() as db:
        record = db.get(SourceVersion, created["source_version_id"])
        assert record.process_status == "READY", "纯文本登记后应立即可读"
        policy = db.scalar(select(SourcePolicy).where(SourcePolicy.source_id == created["source_id"]))
        assert policy.allow_llm is True, "登记时的授权确认必须落到策略表"

    captured: dict = {}
    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", _fake_adapter(captured, SURVEY_OUTPUT))
    try:
        with SessionLocal() as db:
            result = asyncio.run(
                studio.generate_design(
                    db,
                    project_id=env["project_id"],
                    user_id=env["user_id"],
                    design_type="survey",
                    payload={
                        "target_population": "居民",
                        "authorized_source_ids": [created["source_id"]],
                    },
                )
            )
    finally:
        with SessionLocal() as db:
            db.query(SourcePolicy).filter(SourcePolicy.source_id == created["source_id"]).delete()
            db.query(SourceVersion).filter(SourceVersion.source_id == created["source_id"]).delete()
            db.query(Source).filter(Source.source_id == created["source_id"]).delete()
            db.commit()

    assert "Q1 我每年参加社区非遗活动不少于 3 次。" in captured["user"]
    assert "本次已授权参与生成的资料原文" in captured["user"]
    used = result["materials_used"]["used"]
    assert len(used) == 1 and used[0]["source_id"] == created["source_id"]
    assert used[0]["allow_llm"] is True


def test_legacy_free_text_fields_are_rejected() -> None:
    """existing_protocol 等字段曾能绕过授权，现在必须直接拒绝。"""

    for payload in (
        {"existing_protocol": "粘贴的访谈提纲"},
        {"existing_instrument": "粘贴的问卷"},
        {"provided_scales": ["某成熟量表完整题项"]},
        {"existing_inputs": "已有资料说明"},
    ):
        with pytest.raises(ValueError) as excinfo:
            assert_no_free_reference_text(payload)
        assert "登记为项目资料" in str(excinfo.value)

    # 白名单式放行：非参考文本字段不受影响
    assert_no_free_reference_text({"fieldwork_context": "武汉广埠屯", "revision_note": "控制在 60 分钟"})


def test_contract_rejects_removed_reference_fields(env) -> None:
    """契约层同样不允许：extra=forbid 会把旧字段判为输入非法。"""

    from app.skills.schemas import get_input_contract

    contract = get_input_contract("interview_design_input")
    assert contract is not None
    assert "existing_protocol" not in contract.model_fields


# ---------------------------------------------------------------- 资料撤权


def test_revoking_authorization_blocks_next_generation(monkeypatch, env, skill_state) -> None:
    skill_state.enable("wenye-survey-design", "1.0.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    captured: dict = {}
    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", _fake_adapter(captured, SURVEY_OUTPUT))

    with SessionLocal() as db:
        asyncio.run(
            studio.generate_design(
                db,
                project_id=env["project_id"],
                user_id=env["user_id"],
                design_type="survey",
                payload={"target_population": "居民", "authorized_source_ids": [env["allowed_version"]]},
            )
        )
    assert AUTHORIZED_TEXT in captured["user"]

    # 用户撤权
    with SessionLocal() as db:
        policy = db.scalar(select(SourcePolicy).where(SourcePolicy.source_id == env["allowed"]))
        policy.allow_llm = False
        policy.consent_status = "revoked"
        db.commit()

    captured.clear()
    with SessionLocal() as db, pytest.raises(DesignUnavailable) as excinfo:
        asyncio.run(
            studio.generate_design(
                db,
                project_id=env["project_id"],
                user_id=env["user_id"],
                design_type="survey",
                payload={"target_population": "居民", "authorized_source_ids": [env["allowed"]]},
            )
        )
    assert excinfo.value.code == "MATERIAL_NOT_AUTHORIZED"
    assert captured == {}, "撤权后不得再发起模型调用"

    with SessionLocal() as db:
        policy = db.scalar(select(SourcePolicy).where(SourcePolicy.source_id == env["allowed"]))
        policy.allow_llm = True
        policy.consent_status = "granted"
        db.commit()


# ---------------------------------------------------------------- 实际请求内容


def test_actual_prompt_contains_only_authorized_text(monkeypatch, env, skill_state) -> None:
    """被捕获的提示词里只有已授权原文；未授权资料的正文字样一次都不出现。"""

    skill_state.enable("wenye-survey-design", "1.0.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    captured: dict = {}
    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", _fake_adapter(captured, SURVEY_OUTPUT))

    with SessionLocal() as db:
        result = asyncio.run(
            studio.generate_design(
                db,
                project_id=env["project_id"],
                user_id=env["user_id"],
                design_type="survey",
                payload={"target_population": "居民", "authorized_source_ids": [env["allowed_version"]]},
            )
        )

    prompt = captured["user"] + captured["system"]
    assert AUTHORIZED_TEXT in prompt
    assert DENIED_TEXT not in prompt
    assert FOREIGN_TEXT not in prompt
    assert "传承人年收入的具体数字" not in prompt

    # trace 记录真实使用的 id / 版本 / 授权字段
    trace = result["materials_used"]
    assert trace["totals"]["sources"] == 1
    used = trace["used"][0]
    assert used["source_id"] == env["allowed"]
    assert used["source_version_id"] == env["allowed_version"], "trace 必须记录具体版本"
    assert used["allow_llm"] is True
    assert used["policy_version"] == "v1-test"
    assert used["content_chars"] > 0

    with SessionLocal() as db:
        run = db.get(SkillRun, result["skill_run_id"])
        validation = run.validation_json or {}
        assert validation["material_trace"]["used"][0]["source_id"] == env["allowed"]
        assert validation["declared_source_ids"] == [env["allowed"]]


def test_declared_version_is_the_version_read(monkeypatch, env) -> None:
    """申报 sv_ 时读该版本；申报 src_ 时读最新版本。"""

    with SessionLocal() as db:
        old = resolve_materials(
            db,
            project_id=env["project_id"],
            user_id=env["user_id"],
            refs=[env["allowed_version"]],
        )
    assert old.usages[0].content.startswith("访谈提纲")
    assert old.usages[0].source_version_id == env["allowed_version"]

    with SessionLocal() as db:
        newest = resolve_materials(
            db, project_id=env["project_id"], user_id=env["user_id"], refs=[env["allowed"]]
        )
    assert newest.usages[0].source_version_id == env["allowed_v2"]
    assert "AUTHORIZED v2" in newest.usages[0].content


# ---------------------------------------------------------------- 文献全文权限


def _seed_literature(env, *, fulltext_source_id: str | None) -> str:
    with SessionLocal() as db:
        batch = LiteratureImportBatch(
            batch_id=f"litb_{uuid4().hex[:10]}",
            project_id=env["project_id"],
            owner_user_id=env["user_id"],
            file_name="refs.ris",
            detected_format="ris",
            total_records=1,
            imported_count=1,
            status="CONFIRMED",
        )
        db.add(batch)
        db.flush()
        record = LiteratureRecord(
            record_id=f"lit_{uuid4().hex[:10]}",
            project_id=env["project_id"],
            owner_user_id=env["user_id"],
            batch_id=batch.batch_id,
            title="田野调查的方法论反思",
            year=2021,
            verification_level="fulltext_imported" if fulltext_source_id else "metadata_only",
            fulltext_status="MATCHED" if fulltext_source_id else "NOT_MATCHED",
            fulltext_source_id=fulltext_source_id,
        )
        db.add(record)
        db.commit()
        return record.record_id


def test_literature_with_unauthorized_fulltext_is_not_sent(monkeypatch, env, skill_state) -> None:
    skill_state.enable("wenye-survey-design", "1.0.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)

    denied_record = _seed_literature(env, fulltext_source_id=env["denied"])
    with SessionLocal() as db:
        allowed, excluded = literature_for_prompt_with_policy(db, project_id=env["project_id"])
    assert allowed == []
    assert excluded[0]["record_id"] == denied_record
    assert excluded[0]["reason"] == "fulltext_policy_denied"

    # 换成已授权全文后，同一条记录就可以送入（说明判据是全文策略，不是题录本身）
    with SessionLocal() as db:
        record = db.get(LiteratureRecord, denied_record)
        record.fulltext_source_id = env["allowed"]
        db.commit()
    with SessionLocal() as db:
        allowed, excluded = literature_for_prompt_with_policy(db, project_id=env["project_id"])
    assert [item["record_id"] for item in allowed] == [denied_record]
    assert excluded == []

    captured: dict = {}
    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", _fake_adapter(captured, SURVEY_OUTPUT))
    with SessionLocal() as db:
        result = asyncio.run(
            studio.generate_design(
                db,
                project_id=env["project_id"],
                user_id=env["user_id"],
                design_type="survey",
                payload={"target_population": "居民"},
            )
        )
    assert "田野调查的方法论反思" in captured["user"]
    assert result["literature_used"]["count"] == 1
    assert result["literature_used"]["excluded"] == []


def test_literature_exclusion_is_recorded_in_skill_run(monkeypatch, env, skill_state) -> None:
    skill_state.enable("wenye-survey-design", "1.0.0")
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    monkeypatch.setattr("app.agent.adapter.LLMAdapter.generate", _fake_adapter({}, SURVEY_OUTPUT))

    _seed_literature(env, fulltext_source_id=env["denied"])
    with SessionLocal() as db:
        result = asyncio.run(
            studio.generate_design(
                db,
                project_id=env["project_id"],
                user_id=env["user_id"],
                design_type="survey",
                payload={"target_population": "居民"},
            )
        )
    trace = result["literature_used"]
    assert trace["count"] == 0
    assert trace["excluded_count"] == 1
    with SessionLocal() as db:
        run = db.get(SkillRun, result["skill_run_id"])
        assert run.validation_json["literature_records_used"]["excluded_count"] == 1


# ---------------------------------------------------------------- 资料清单


def test_project_materials_reports_type_status_and_authorization(env) -> None:
    with SessionLocal() as db:
        items = project_materials(db, project_id=env["project_id"])
    by_id = {item["source_id"]: item for item in items}
    assert by_id[env["allowed"]]["allow_llm"] is True
    assert by_id[env["allowed"]]["usable"] is True
    assert by_id[env["denied"]]["allow_llm"] is False
    assert by_id[env["denied"]]["usable"] is False, "未授权资料不能出现在「可选」里"
    assert by_id[env["processing"]]["usable"] is False
    assert by_id[env["processing"]]["process_status"] == "PROCESSING"
    assert env["foreign"] not in by_id, "选择器只能看到当前项目的资料"


# ---------------------------------------------------------------- Skill 状态恢复


def test_skill_status_snapshot_restores_exact_previous_state() -> None:
    """启用后按快照还原，必须回到原值——不能一律写成 registered。"""

    with SessionLocal() as db:
        snapshot = status_snapshot(db)
        target = db.scalar(
            select(SkillVersion).where(SkillVersion.skill_id == "wenye-survey-design")
        )
        assert target is not None
        original = target.status
        set_status(db, target.skill_version_id, "enabled", reviewer="pytest")
        assert db.get(SkillVersion, target.skill_version_id).status == "enabled"

        changed = restore_status_snapshot(db, snapshot)
        assert changed
        assert db.get(SkillVersion, target.skill_version_id).status == original


def test_skill_state_fixture_does_not_touch_user_enabled_versions(skill_state) -> None:
    """模拟「管理员已手工启用」：夹具改动别的版本后，这条设置必须原样保留。"""

    with SessionLocal() as db:
        record = db.scalar(select(SkillVersion).where(SkillVersion.skill_id == "wenye-mixed-methods"))
        assert record is not None
        set_status(db, record.skill_version_id, "enabled", reviewer="admin", note="管理员手工启用")
        target_id = record.skill_version_id

    skill_state.enable("wenye-survey-design", "1.0.0")

    with SessionLocal() as db:
        assert db.get(SkillVersion, target_id).status == "enabled"


def test_test_database_is_isolated_from_dev_database() -> None:
    """测试必须写临时库：一旦指向开发库，任何状态改动都会污染真实设置。"""

    db_path = (settings.storage_path / "fieldwork.db").as_posix()
    assert ".pytest_tmp" in db_path, f"测试库未隔离：{db_path}"


def test_material_denial_uses_stable_error_code() -> None:
    from app.modules.s0_shared.materials import MaterialDenial

    exc = MaterialDenied([MaterialDenial("src_x", "policy_denied", "策略 v1")])
    assert exc.code == "MATERIAL_NOT_AUTHORIZED"
    assert exc.as_dict()["denied"][0]["reason"] == "policy_denied"
    assert "未授权用于模型处理" in exc.as_dict()["denied"][0]["message"]


# ---------------------------------------------------------------- 接口层


def test_material_api_roundtrip_and_cross_project_isolation() -> None:
    """接口层：粘贴登记 → 列表可见 → 撤权后不可选；别人的项目一律 404。"""

    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    suffix = uuid4().hex[:8]
    owner = {"X-User-Id": f"user_mp_{suffix}"}
    other = {"X-User-Id": f"user_mp_other_{suffix}"}
    project_id = ""

    try:
        with SessionLocal() as db:
            db.add(User(user_id=owner["X-User-Id"], email=f"{owner['X-User-Id']}@example.com"))
            db.add(User(user_id=other["X-User-Id"], email=f"{other['X-User-Id']}@example.com"))
            db.commit()

        created = client.post(
            "/api/v1/projects",
            json={"name": "资料选择器接口验证", "topic": "非遗参与"},
            headers=owner,
        )
        assert created.status_code == 201, created.text
        project_id = created.json()["project_id"]

        text = client.post(
            f"/api/v1/projects/{project_id}/sources/text",
            json={"title": "粘贴的访谈提纲", "text": "1. 您从什么时候开始学这门技艺？", "allow_llm": True},
            headers=owner,
        )
        assert text.status_code == 201, text.text
        material = text.json()
        assert material["allow_llm"] is True

        listing = client.get(f"/api/v1/projects/{project_id}/materials", headers=owner)
        assert listing.status_code == 200, listing.text
        payload = listing.json()
        row = next(item for item in payload["items"] if item["source_id"] == material["source_id"])
        assert row["allow_llm"] is True
        assert row["usable"] is True
        assert row["process_status"] == "READY"
        assert row["file_suffix"] == ".txt"

        revoked = client.put(
            f"/api/v1/projects/{project_id}/sources/{material['source_id']}/policy",
            json={"consent_status": "revoked", "allow_llm": False, "allow_cloud": False, "allow_display": True},
            headers=owner,
        )
        assert revoked.status_code == 200, revoked.text

        listing = client.get(f"/api/v1/projects/{project_id}/materials", headers=owner)
        row = next(item for item in listing.json()["items"] if item["source_id"] == material["source_id"])
        assert row["allow_llm"] is False
        assert row["usable"] is False

        # 别人读取这个项目的资料清单必须 404，不能借接口探测 id
        foreign = client.get(f"/api/v1/projects/{project_id}/materials", headers=other)
        assert foreign.status_code == 404
    finally:
        with SessionLocal() as db:
            source_ids = [
                item.source_id for item in db.query(Source).filter(Source.project_id == project_id).all()
            ] if project_id else []
            if source_ids:
                db.query(SourcePolicy).filter(SourcePolicy.source_id.in_(source_ids)).delete(
                    synchronize_session=False
                )
                db.query(SourceVersion).filter(SourceVersion.source_id.in_(source_ids)).delete(
                    synchronize_session=False
                )
                db.query(Source).filter(Source.source_id.in_(source_ids)).delete(synchronize_session=False)
            if project_id:
                db.query(Project).filter(Project.project_id == project_id).delete()
            db.query(User).filter(User.user_id.in_([owner["X-User-Id"], other["X-User-Id"]])).delete()
            db.commit()
