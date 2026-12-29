"""阶段一验收测试：Skill 运行底座、权限与证据契约。

对应方案第 9 章“阶段一”的六条独立验收：
1. 版本固定与可回滚；2. 非法 JSON / 缺字段被拒；3. 未白名单工具、域名、路径被阻断；
4. 无云授权资料不能出域；5. 日志不保存密钥且可定位失败；6. 旧接口回归。

测试自行创建临时 Skill 包目录，避免依赖 pytest 的临时目录设施（本机对系统
临时目录存在写入限制）。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import (
    ExternalCallAudit,
    Project,
    Segment,
    SkillRun,
    SkillVersion,
    Source,
    SourcePolicy,
    SourceVersion,
    User,
)
from app.main import app
from app.skills.errors import (
    CloudNotAllowed,
    DomainNotAllowed,
    EvidenceInvalid,
    InvalidInput,
    LlmNotAllowed,
    ManifestInvalid,
    PathNotAllowed,
    SchemaInvalid,
    SkillDisabled,
    SourceConsentRequired,
    ToolNotAllowed,
)
from app.skills.executor import record_external_call, run_skill
from app.skills.manifest import parse_manifest
from app.skills.registry import (
    compute_content_hash,
    enabled_version,
    register_package,
    set_status,
    sync_registry,
)
from app.skills.tool_broker import authorize_tool

client = TestClient(app)


# ---------------------------------------------------------------- 测试夹具


class Workspace:
    """一组临时 Skill 包、用户、项目和资料，测试结束后整体清理。"""

    def __init__(self, root: Path, user_id: str, project_id: str) -> None:
        self.root = root
        self.user_id = user_id
        self.project_id = project_id
        self.skill_ids: list[str] = []
        self.source_ids: list[str] = []


@pytest.fixture()
def workspace(monkeypatch: pytest.MonkeyPatch):
    root = settings.storage_path / "_test_skills" / uuid4().hex
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "skills_root", str(root), raising=False)

    suffix = uuid4().hex[:8]
    user_id = f"u_skill_{suffix}"
    project_id = f"prj_skill_{suffix}"
    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"{user_id}@example.com"))
        db.flush()
        db.add(Project(project_id=project_id, name="Skill 测试项目", owner_user_id=user_id))
        db.commit()

    space = Workspace(root=root, user_id=user_id, project_id=project_id)
    yield space

    with SessionLocal() as db:
        run_ids = [
            item.skill_run_id
            for item in db.query(SkillRun).filter(SkillRun.created_by == user_id).all()
        ]
        for run_id in run_ids:
            db.query(ExternalCallAudit).filter(ExternalCallAudit.skill_run_id == run_id).delete()
        db.query(SkillRun).filter(SkillRun.created_by == user_id).delete()
        db.query(SkillVersion).filter(SkillVersion.skill_id.in_(space.skill_ids or [""])).delete()
        db.query(Segment).filter(Segment.source_version_id.like(f"sv_{suffix}%")).delete()
        db.query(SourceVersion).filter(SourceVersion.source_version_id.like(f"sv_{suffix}%")).delete()
        db.query(SourcePolicy).filter(SourcePolicy.source_id.in_(space.source_ids or [""])).delete()
        db.query(Source).filter(Source.source_id.in_(space.source_ids or [""])).delete()
        db.query(Project).filter(Project.project_id == project_id).delete()
        db.query(User).filter(User.user_id == user_id).delete()
        db.commit()
    shutil.rmtree(root, ignore_errors=True)


def make_package(
    space: Workspace,
    *,
    skill_id: str,
    version: str = "1.0.0",
    input_contract: str = "research_design_input",
    output_contract: str = "research_design_output",
    allowed_tools: list[str] | None = None,
    allowed_domains: list[str] | None = None,
    allowed_paths: list[str] | None = None,
    allow_network: bool = True,
    requires_source_consent: bool = True,
    extra: dict | None = None,
) -> Path:
    package = space.root / skill_id / version
    package.mkdir(parents=True, exist_ok=True)
    manifest = {
        "skill_id": skill_id,
        "version": version,
        "description": "测试用 Skill",
        "methodology": "test",
        "status": "draft",
        "license": "MIT",
        "input_contract": input_contract,
        "output_contract": output_contract,
        "required_context": [],
        "allowed_tools": allowed_tools if allowed_tools is not None else [],
        "allowed_domains": allowed_domains or [],
        "allowed_paths": allowed_paths or [],
        "requires_source_consent": requires_source_consent,
        "allow_network": allow_network,
    }
    manifest.update(extra or {})
    (package / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (package / "SKILL.md").write_text("# 测试 Skill\n\n仅用于阶段一验收。", encoding="utf-8")
    if skill_id not in space.skill_ids:
        space.skill_ids.append(skill_id)
    return package


def enable_skill(space: Workspace, package: Path) -> SkillVersion:
    with SessionLocal() as db:
        skill_version_id, status_name = register_package(db, package)
        assert status_name in {"registered", "unchanged"}
        record = set_status(db, skill_version_id, "enabled", reviewer=space.user_id, note="测试启用")
        return record


def make_source(space: Workspace, *, with_segment: bool = True, duration_ms: int | None = None):
    suffix = uuid4().hex[:10]
    source_id = f"src_{space.user_id[-8:]}_{suffix}"
    source_version_id = f"sv_{space.user_id[-8:]}_{suffix}"
    segment_id = f"seg_{space.user_id[-8:]}_{suffix}"
    with SessionLocal() as db:
        db.add(
            Source(
                source_id=source_id,
                resource_scope="project",
                owner_user_id=space.user_id,
                project_id=space.project_id,
                source_type="interview_transcript",
                title="测试访谈",
            )
        )
        db.flush()
        metadata = {"duration_ms": duration_ms} if duration_ms else {}
        db.add(
            SourceVersion(
                source_version_id=source_version_id,
                source_id=source_id,
                file_name="interview.txt",
                storage_key=f"projects/{space.project_id}/interview.txt",
                content_hash="hash-" + suffix,
                metadata_json=metadata,
            )
        )
        # SQLAlchemy 2.1 在无 relationship 声明时不会自动保证父表先插入，
        # 这里显式 flush，避免 segments 先于 source_versions 落库触发外键失败。
        db.flush()
        if with_segment:
            db.add(
                Segment(
                    segment_id=segment_id,
                    source_version_id=source_version_id,
                    ordinal=0,
                    original_text="我觉得非遗传承最关键的是年轻人愿不愿意学。",
                    locator={"start_ms": 1000, "end_ms": 5000},
                )
            )
        db.commit()
    space.source_ids.append(source_id)
    return source_id, source_version_id, segment_id


# ---------------------------------------------------------------- 1. manifest 强校验


def test_manifest_rejects_unknown_tool() -> None:
    with pytest.raises(ManifestInvalid) as exc:
        parse_manifest(
            {
                "skill_id": "bad-skill",
                "version": "1.0.0",
                "description": "越权工具",
                "input_contract": "research_design_input",
                "output_contract": "research_design_output",
                "allowed_tools": ["shell.exec"],
            }
        )
    assert exc.value.code == "MANIFEST_INVALID"


def test_manifest_rejects_domains_without_network_flag() -> None:
    with pytest.raises(ManifestInvalid):
        parse_manifest(
            {
                "skill_id": "bad-skill",
                "version": "1.0.0",
                "description": "域名但未开启网络",
                "input_contract": "research_design_input",
                "output_contract": "research_design_output",
                "allowed_domains": ["api.deepseek.com"],
                "allow_network": False,
            }
        )


def test_manifest_rejects_absolute_or_traversing_path() -> None:
    for bad in ("/etc/passwd", "C:/Windows/system32", "../secrets"):
        with pytest.raises(ManifestInvalid):
            parse_manifest(
                {
                    "skill_id": "bad-skill",
                    "version": "1.0.0",
                    "description": "越界路径",
                    "input_contract": "research_design_input",
                    "output_contract": "research_design_output",
                    "allowed_paths": [bad],
                }
            )


def test_manifest_requires_network_for_llm_tool() -> None:
    with pytest.raises(ManifestInvalid):
        parse_manifest(
            {
                "skill_id": "bad-skill",
                "version": "1.0.0",
                "description": "调用模型但关闭网络",
                "input_contract": "research_design_input",
                "output_contract": "research_design_output",
                "allowed_tools": ["llm.deepseek.chat"],
                "allow_network": False,
            }
        )


# ---------------------------------------------------------------- 2. 注册、版本与回滚


def test_content_hash_is_stable_and_changes_with_content(workspace: Workspace) -> None:
    package = make_package(workspace, skill_id=f"hash-skill-{uuid4().hex[:6]}")
    first = compute_content_hash(package)
    assert first == compute_content_hash(package)
    (package / "SKILL.md").write_text("# 改动后\n", encoding="utf-8")
    assert compute_content_hash(package) != first


def test_same_version_with_changed_content_is_conflict(workspace: Workspace) -> None:
    skill_id = f"conflict-skill-{uuid4().hex[:6]}"
    package = make_package(workspace, skill_id=skill_id)
    with SessionLocal() as db:
        skill_version_id, first_status = register_package(db, package)
        original = db.get(SkillVersion, skill_version_id)
        original_hash = original.content_hash

        (package / "SKILL.md").write_text("# 悄悄改内容\n", encoding="utf-8")
        second_id, second_status = register_package(db, package)

    assert first_status == "registered"
    assert second_status == "conflict"
    assert second_id == skill_version_id
    with SessionLocal() as db:
        record = db.get(SkillVersion, skill_version_id)
        assert record.content_hash == original_hash  # 原记录不被覆盖


def test_enable_is_exclusive_and_old_version_can_be_restored(workspace: Workspace) -> None:
    skill_id = f"version-skill-{uuid4().hex[:6]}"
    v1 = make_package(workspace, skill_id=skill_id, version="1.0.0")
    v2 = make_package(workspace, skill_id=skill_id, version="1.1.0")

    with SessionLocal() as db:
        id1, _ = register_package(db, v1)
        id2, _ = register_package(db, v2)
        set_status(db, id1, "enabled", reviewer=workspace.user_id)
        set_status(db, id2, "enabled", reviewer=workspace.user_id)

        assert db.get(SkillVersion, id1).status == "disabled"
        assert enabled_version(db, skill_id).skill_version_id == id2

        # 回滚：重新启用旧版本，新版本自动停用
        set_status(db, id1, "enabled", reviewer=workspace.user_id)
        assert enabled_version(db, skill_id).skill_version_id == id1
        assert db.get(SkillVersion, id2).status == "disabled"


def test_disabled_skill_cannot_run(workspace: Workspace) -> None:
    skill_id = f"disabled-skill-{uuid4().hex[:6]}"
    package = make_package(workspace, skill_id=skill_id)
    with SessionLocal() as db:
        register_package(db, package)  # 只登记，不启用
        with pytest.raises(SkillDisabled) as exc:
            run_skill(
                db,
                skill_id=skill_id,
                user_id=workspace.user_id,
                project_id=workspace.project_id,
                payload={"project_id": workspace.project_id, "research_question": "测试问题"},
            )
    assert exc.value.code == "SKILL_NOT_ENABLED"


def test_sync_registry_reports_invalid_package(workspace: Workspace) -> None:
    bad = workspace.root / "broken-skill" / "1.0.0"
    bad.mkdir(parents=True)
    (bad / "manifest.json").write_text("{not json", encoding="utf-8")
    (bad / "SKILL.md").write_text("# broken", encoding="utf-8")
    with SessionLocal() as db:
        result = sync_registry(db, root=workspace.root)
    assert any(item["package"] == "broken-skill@1.0.0" for item in result.invalid)


# ---------------------------------------------------------------- 3. 工具、域名、路径阻断


class _Manifest:
    def __init__(self, **kwargs) -> None:
        self.allowed_tools = kwargs.get("allowed_tools", [])
        self.allowed_domains = kwargs.get("allowed_domains", [])
        self.allowed_paths = kwargs.get("allowed_paths", [])
        self.allow_network = kwargs.get("allow_network", True)
        self.requires_source_consent = kwargs.get("requires_source_consent", True)


class _Policy:
    def __init__(self, source_id: str, *, allow_cloud: bool = False, allow_llm: bool = False) -> None:
        self.source_id = source_id
        self.allow_cloud = allow_cloud
        self.allow_llm = allow_llm


def test_tool_outside_catalog_is_blocked() -> None:
    manifest = _Manifest(allowed_tools=[])
    with pytest.raises(ToolNotAllowed):
        authorize_tool(manifest, "shell.exec")


def test_tool_not_declared_by_skill_is_blocked() -> None:
    manifest = _Manifest(allowed_tools=["llm.deepseek.chat"])
    with pytest.raises(ToolNotAllowed):
        authorize_tool(
            manifest,
            "asr.tencent.create_task",
            external_calls_enabled=True,
            source_policies=[_Policy("src_1", allow_cloud=True)],
        )


def test_cloud_tool_requires_global_switch() -> None:
    manifest = _Manifest(allowed_tools=["asr.tencent.create_task"])
    with pytest.raises(CloudNotAllowed):
        authorize_tool(
            manifest,
            "asr.tencent.create_task",
            external_calls_enabled=False,
            source_policies=[_Policy("src_1", allow_cloud=True)],
        )


def test_cloud_tool_requires_explicit_source_policy() -> None:
    manifest = _Manifest(allowed_tools=["asr.tencent.create_task"])
    with pytest.raises(SourceConsentRequired):
        authorize_tool(manifest, "asr.tencent.create_task", external_calls_enabled=True, source_policies=[])


def test_cloud_tool_denied_when_policy_disallows() -> None:
    manifest = _Manifest(allowed_tools=["asr.tencent.create_task"])
    with pytest.raises(CloudNotAllowed):
        authorize_tool(
            manifest,
            "asr.tencent.create_task",
            external_calls_enabled=True,
            source_policies=[_Policy("src_1", allow_cloud=False)],
        )


def test_llm_tool_denied_without_allow_llm() -> None:
    manifest = _Manifest(allowed_tools=["llm.deepseek.chat"])
    with pytest.raises(LlmNotAllowed):
        authorize_tool(
            manifest,
            "llm.deepseek.chat",
            external_calls_enabled=True,
            source_policies=[_Policy("src_1", allow_llm=False)],
        )


def test_domain_outside_allowlist_is_blocked() -> None:
    manifest = _Manifest(allowed_tools=["asr.tencent.create_task"], allowed_domains=["tencentcloudapi.com"])
    with pytest.raises(DomainNotAllowed):
        authorize_tool(
            manifest,
            "asr.tencent.create_task",
            arguments={"url": "https://evil.example.com/audio.wav"},
            external_calls_enabled=True,
            source_policies=[_Policy("src_1", allow_cloud=True)],
        )


def test_domain_subdomain_is_accepted() -> None:
    manifest = _Manifest(allowed_tools=["asr.tencent.create_task"], allowed_domains=["tencentcloudapi.com"])
    result = authorize_tool(
        manifest,
        "asr.tencent.create_task",
        arguments={"url": "https://asr.tencentcloudapi.com/task"},
        external_calls_enabled=True,
        source_policies=[_Policy("src_1", allow_cloud=True)],
    )
    assert result.egress == "cloud"


def test_path_traversal_is_blocked() -> None:
    manifest = _Manifest(allowed_tools=["storage.read_source_version"], allowed_paths=["projects"])
    with pytest.raises(PathNotAllowed):
        authorize_tool(
            manifest,
            "storage.read_source_version",
            arguments={"path": "projects/../../etc/passwd"},
        )


def test_path_outside_allowed_prefix_is_blocked() -> None:
    manifest = _Manifest(allowed_tools=["storage.read_source_version"], allowed_paths=["projects"])
    with pytest.raises(PathNotAllowed):
        authorize_tool(
            manifest,
            "storage.read_source_version",
            arguments={"path": "resources/cases/x.txt"},
        )


# ---------------------------------------------------------------- 4. 执行器与契约


def _design_payload(project_id: str) -> dict:
    return {
        "project_id": project_id,
        "research_question": "非遗传承人如何理解传承困境？",
        "fieldwork_context": "西南某县",
        "available_methods": ["interview"],
    }


def _valid_design_output() -> dict:
    return {
        "research_question": "非遗传承人如何理解传承困境？",
        "theoretical_framework": "实践理论",
        "methodology": "质性研究",
        "design_type": "单案例研究",
        "sampling": "目的性抽样，8-12 位传承人",
        "data_collection": "半结构访谈与参与观察",
        "ethics": ["知情同意", "匿名化"],
        "analysis_plan": ["主题分析"],
        "feasibility": ["两个月内可完成"],
        "references": [],
        "method_rationale": "关注实践逻辑而非变量关系",
        "rejected_alternatives": ["问卷不适合探索性议题"],
    }


def test_validate_mode_records_snapshot_and_hash(workspace: Workspace) -> None:
    package = make_package(workspace, skill_id=f"validate-skill-{uuid4().hex[:6]}")
    record = enable_skill(workspace, package)

    with SessionLocal() as db:
        run = run_skill(
            db,
            skill_id=record.skill_id,
            user_id=workspace.user_id,
            project_id=workspace.project_id,
            payload=_design_payload(workspace.project_id),
        )
        assert run.status == "VALIDATED"
        assert run.input_hash
        assert run.input_snapshot["skill_version_id"] == record.skill_version_id
        assert run.input_snapshot["manifest_hash"] == record.content_hash
        assert run.started_at is not None


def test_missing_input_field_is_rejected(workspace: Workspace) -> None:
    package = make_package(workspace, skill_id=f"input-skill-{uuid4().hex[:6]}")
    record = enable_skill(workspace, package)

    with SessionLocal() as db:
        with pytest.raises(InvalidInput) as exc:
            run_skill(
                db,
                skill_id=record.skill_id,
                user_id=workspace.user_id,
                project_id=workspace.project_id,
                payload={"project_id": workspace.project_id},
            )
        assert exc.value.code == "INVALID_INPUT"
        failed = db.query(SkillRun).filter(SkillRun.created_by == workspace.user_id).order_by(SkillRun.started_at.desc()).first()
        assert failed.status == "FAILED"
        assert failed.error_code == "INVALID_INPUT"


def test_invalid_json_output_is_rejected(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    package = make_package(
        workspace,
        skill_id=f"json-skill-{uuid4().hex[:6]}",
        allowed_tools=["llm.deepseek.chat"],
        allowed_domains=["api.deepseek.com"],
    )
    record = enable_skill(workspace, package)
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    monkeypatch.setattr(settings, "default_allow_llm", True, raising=False)

    with SessionLocal() as db:
        with pytest.raises(SchemaInvalid) as exc:
            run_skill(
                db,
                skill_id=record.skill_id,
                user_id=workspace.user_id,
                project_id=workspace.project_id,
                payload=_design_payload(workspace.project_id),
                mode="execute",
                llm_callable=lambda _ctx: "{not valid json",
            )
    assert exc.value.code == "SCHEMA_INVALID"


def test_missing_output_field_is_rejected(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    package = make_package(
        workspace,
        skill_id=f"field-skill-{uuid4().hex[:6]}",
        allowed_tools=["llm.deepseek.chat"],
        allowed_domains=["api.deepseek.com"],
    )
    record = enable_skill(workspace, package)
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    monkeypatch.setattr(settings, "default_allow_llm", True, raising=False)

    output = _valid_design_output()
    output.pop("research_question")
    with SessionLocal() as db:
        with pytest.raises(SchemaInvalid):
            run_skill(
                db,
                skill_id=record.skill_id,
                user_id=workspace.user_id,
                project_id=workspace.project_id,
                payload=_design_payload(workspace.project_id),
                mode="execute",
                llm_callable=lambda _ctx: output,
            )


def test_execute_blocked_when_external_calls_disabled(workspace: Workspace) -> None:
    package = make_package(
        workspace,
        skill_id=f"egress-skill-{uuid4().hex[:6]}",
        allowed_tools=["llm.deepseek.chat"],
        allowed_domains=["api.deepseek.com"],
    )
    record = enable_skill(workspace, package)

    with SessionLocal() as db:
        # 默认 external_calls_enabled=False：即使提供模型适配器也必须先被拦下
        with pytest.raises(LlmNotAllowed) as exc:
            run_skill(
                db,
                skill_id=record.skill_id,
                user_id=workspace.user_id,
                project_id=workspace.project_id,
                payload=_design_payload(workspace.project_id),
                mode="execute",
                llm_callable=lambda _ctx: _valid_design_output(),
            )
        assert exc.value.code == "LLM_NOT_ALLOWED"


# ---------------------------------------------------------------- 5. 证据校验


def test_evidence_quote_must_be_locatable(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    _, source_version_id, segment_id = make_source(workspace)
    package = make_package(
        workspace,
        skill_id=f"evidence-skill-{uuid4().hex[:6]}",
        input_contract="qualitative_input",
        output_contract="qualitative_output",
        allowed_tools=["llm.deepseek.chat"],
        allowed_domains=["api.deepseek.com"],
    )
    record = enable_skill(workspace, package)
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    monkeypatch.setattr(settings, "default_allow_llm", True, raising=False)

    output = {
        "method_orientation": "thematic_analysis",
        "codebook_version": "v1",
        "assignments": [
            {
                "code_key": "youth",
                "segment_id": segment_id,
                "origin": "ai",
                "evidence": {
                    "source_version_id": source_version_id,
                    "segment_id": segment_id,
                    "quote": "这句话在原文里根本不存在",
                    "start_ms": 1000,
                    "end_ms": 2000,
                },
            }
        ],
    }
    payload = {
        "project_id": workspace.project_id,
        "research_question": "传承困境",
        "source_version_ids": [source_version_id],
    }
    with SessionLocal() as db:
        with pytest.raises(EvidenceInvalid) as exc:
            run_skill(
                db,
                skill_id=record.skill_id,
                user_id=workspace.user_id,
                project_id=workspace.project_id,
                payload=payload,
                mode="execute",
                llm_callable=lambda _ctx: output,
            )
    assert exc.value.code == "EVIDENCE_INVALID"


def test_evidence_time_range_out_of_bounds_is_rejected(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, source_version_id, segment_id = make_source(workspace, duration_ms=5000)
    package = make_package(
        workspace,
        skill_id=f"time-skill-{uuid4().hex[:6]}",
        input_contract="qualitative_input",
        output_contract="qualitative_output",
        allowed_tools=["llm.deepseek.chat"],
        allowed_domains=["api.deepseek.com"],
    )
    record = enable_skill(workspace, package)
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    monkeypatch.setattr(settings, "default_allow_llm", True, raising=False)

    output = {
        "method_orientation": "thematic_analysis",
        "codebook_version": "v1",
        "assignments": [
            {
                "code_key": "youth",
                "segment_id": segment_id,
                "origin": "ai",
                "evidence": {
                    "source_version_id": source_version_id,
                    "segment_id": segment_id,
                    "quote": "年轻人愿不愿意学",
                    "start_ms": 999000,
                    "end_ms": 1000000,
                },
            }
        ],
    }
    payload = {
        "project_id": workspace.project_id,
        "research_question": "传承困境",
        "source_version_ids": [source_version_id],
    }
    with SessionLocal() as db:
        with pytest.raises(EvidenceInvalid):
            run_skill(
                db,
                skill_id=record.skill_id,
                user_id=workspace.user_id,
                project_id=workspace.project_id,
                payload=payload,
                mode="execute",
                llm_callable=lambda _ctx: output,
            )


def test_valid_evidence_passes(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    _, source_version_id, segment_id = make_source(workspace, duration_ms=5000)
    package = make_package(
        workspace,
        skill_id=f"good-evidence-{uuid4().hex[:6]}",
        input_contract="qualitative_input",
        output_contract="qualitative_output",
        allowed_tools=["llm.deepseek.chat"],
        allowed_domains=["api.deepseek.com"],
    )
    record = enable_skill(workspace, package)
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    monkeypatch.setattr(settings, "default_allow_llm", True, raising=False)

    output = {
        "method_orientation": "thematic_analysis",
        "codebook_version": "v1",
        "assignments": [
            {
                "code_key": "youth",
                "segment_id": segment_id,
                "origin": "ai",
                "evidence": {
                    "source_version_id": source_version_id,
                    "segment_id": segment_id,
                    "quote": "年轻人愿不愿意学",
                    "start_ms": 1000,
                    "end_ms": 2000,
                },
            }
        ],
    }
    payload = {
        "project_id": workspace.project_id,
        "research_question": "传承困境",
        "source_version_ids": [source_version_id],
    }
    with SessionLocal() as db:
        run = run_skill(
            db,
            skill_id=record.skill_id,
            user_id=workspace.user_id,
            project_id=workspace.project_id,
            payload=payload,
            mode="execute",
            llm_callable=lambda _ctx: output,
        )
        assert run.status == "SUCCEEDED"
        assert run.validation_json["evidence_checks"][0]["status"] == "PASS"


# ---------------------------------------------------------------- 6. 日志与审计


def test_error_message_redacts_secret(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    package = make_package(
        workspace,
        skill_id=f"secret-skill-{uuid4().hex[:6]}",
        allowed_tools=["llm.deepseek.chat"],
        allowed_domains=["api.deepseek.com"],
    )
    record = enable_skill(workspace, package)
    monkeypatch.setattr(settings, "external_calls_enabled", True, raising=False)
    monkeypatch.setattr(settings, "default_allow_llm", True, raising=False)

    def boom(_ctx):
        raise RuntimeError("provider failed with key sk-abcdef1234567890")

    with SessionLocal() as db:
        with pytest.raises(RuntimeError):
            run_skill(
                db,
                skill_id=record.skill_id,
                user_id=workspace.user_id,
                project_id=workspace.project_id,
                payload=_design_payload(workspace.project_id),
                mode="execute",
                llm_callable=boom,
            )
        failed = (
            db.query(SkillRun)
            .filter(SkillRun.created_by == workspace.user_id)
            .order_by(SkillRun.started_at.desc())
            .first()
        )
        assert "sk-abcdef1234567890" not in failed.error_message
        assert "***" in failed.error_message


def test_external_call_audit_stores_hash_not_payload(workspace: Workspace) -> None:
    with SessionLocal() as db:
        audit = record_external_call(
            db,
            provider="deepseek",
            operation="chat.completions",
            request_payload={"api_key": "sk-secret-value-123456", "messages": ["敏感访谈原文"]},
            status="SUCCEEDED",
            status_code=200,
            latency_ms=320,
            usage={"total_tokens": 128},
        )
        stored = db.get(ExternalCallAudit, audit.call_id)
        blob = json.dumps(
            {
                "request_hash": stored.request_hash,
                "operation": stored.operation,
                "usage": stored.usage_json,
                "cost": stored.cost_estimate,
            },
            ensure_ascii=False,
        )
        assert "sk-secret-value-123456" not in blob
        assert "敏感访谈原文" not in blob
        assert len(stored.request_hash) == 64
        db.delete(stored)
        db.commit()


# ---------------------------------------------------------------- 7. 接口与回归


def test_skills_endpoint_lists_versions(workspace: Workspace) -> None:
    # 自己不准备数据、却断言库里有个特定 Skill，只能靠「别的文件先跑过」——
    # 单独跑这个文件就会失败。这里显式注册并启用一个包，让用例自给自足。
    skill_id = f"endpoint-skill-{uuid4().hex[:6]}"
    package = make_package(workspace, skill_id=skill_id)
    enable_skill(workspace, package)

    response = client.get("/api/v1/skills")
    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload, list)
    assert any(item["skill_id"] == skill_id for item in payload)


def test_skill_run_endpoint_requires_valid_payload() -> None:
    response = client.post(
        "/api/v1/skill-runs",
        json={"skill_id": "wenye-research-design", "payload": {"project_id": "x"}},
    )
    # 未启用或输入不合法都必须给出结构化错误，而不是 500
    assert response.status_code in {409, 422}
    assert "error_code" in response.json()["detail"]


def test_source_policy_default_is_deny() -> None:
    suffix = uuid4().hex[:8]
    user_id = f"u_pol_{suffix}"
    project_id = f"prj_pol_{suffix}"
    source_id = f"src_pol_{suffix}"
    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"{user_id}@example.com"))
        db.flush()
        db.add(Project(project_id=project_id, name="策略测试", owner_user_id=user_id))
        db.flush()
        db.add(
            Source(
                source_id=source_id,
                resource_scope="project",
                owner_user_id=user_id,
                project_id=project_id,
                source_type="interview_audio",
                title="访谈录音",
            )
        )
        db.commit()

    try:
        # 直接查库验证默认拒绝语义（接口鉴权依赖当前登录用户，单独测策略层）
        with SessionLocal() as db:
            from app.api.routes.skills import _policy_or_default

            policy = _policy_or_default(db, source_id)
            assert policy.allow_cloud is False
            assert policy.allow_llm is False
            assert policy.policy_version == "default-deny"
    finally:
        with SessionLocal() as db:
            db.query(Source).filter(Source.source_id == source_id).delete()
            db.query(Project).filter(Project.project_id == project_id).delete()
            db.query(User).filter(User.user_id == user_id).delete()
            db.commit()


def test_existing_project_endpoints_still_work() -> None:
    response = client.get("/api/v1/projects")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_existing_standards_endpoint_still_works() -> None:
    response = client.get("/api/v1/standards")
    assert response.status_code == 200
    assert response.json()["total"] == 6
