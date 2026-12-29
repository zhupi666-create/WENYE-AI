"""专项：设计类 Skill 设 requires_source_consent=false 后，仍须校验受控资料的模型处理授权。

背景：`requires_source_consent=false` 原本被实现成「整段跳过 SourcePolicy 检查」。
于是只要 Skill 这么声明，即使调用方申报了 `authorized_source_ids`，那批资料的
`allow_llm` 也不会被看——等于给了一条「带资料但不过闸」的后门。

这里把语义固定成两条：

1. 开关只决定「**没有**申报资料时，是否强制要求申报」；
2. 一旦带了资料（policies 非空），无论开关怎么设，都逐条校验 `allow_llm` / `allow_cloud`。

另外锁定两点：申报的 source 必须属于当前项目（防止借申报读别人的资料）；
`source_version_id` 与 `source_id` 混用时不能误判成「未授权」。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.db_models import Project, Source, SourcePolicy, SourceVersion, User
from app.skills.errors import CloudNotAllowed, LlmNotAllowed, PermissionDenied, SourceConsentRequired
from app.skills.executor import SourcePolicyView, _normalize_source_refs, _assert_sources_belong_to_scope
from app.skills.tool_broker import authorize_tool

LLM_TOOL = "llm.deepseek.chat"
CLOUD_TOOL = "asr.tencent.create_task"


class _Manifest:
    """最小 manifest 替身：只提供授权判断用到的字段。"""

    def __init__(
        self,
        *,
        requires_source_consent: bool,
        allowed_tools: tuple[str, ...] = (LLM_TOOL,),
    ) -> None:
        self.allowed_tools = list(allowed_tools)
        self.requires_source_consent = requires_source_consent
        self.allow_network = True
        self.allowed_domains: list[str] = []
        self.allowed_paths: list[str] = []


# ---------------------------------------------------------------- 1. 开关语义


def test_consent_false_does_not_bypass_denied_llm_policy() -> None:
    """核心回归：声明 false 后，带了未授权资料仍必须拒绝。"""

    manifest = _Manifest(requires_source_consent=False)
    with pytest.raises(LlmNotAllowed) as excinfo:
        authorize_tool(
            manifest,
            LLM_TOOL,
            source_policies=[SourcePolicyView("src_denied", allow_llm=False)],
            external_calls_enabled=True,
        )
    assert "src_denied" in str(excinfo.value)


def test_consent_false_passes_when_policy_grants() -> None:
    manifest = _Manifest(requires_source_consent=False)
    authorization = authorize_tool(
        manifest,
        LLM_TOOL,
        source_policies=[SourcePolicyView("src_granted", allow_llm=True)],
        external_calls_enabled=True,
    )
    assert authorization.used_sources == ("src_granted",)


def test_consent_false_without_declared_sources_is_allowed() -> None:
    """没申报资料时，false 仍然表示「本 Skill 不处理受控资料原文」。"""

    manifest = _Manifest(requires_source_consent=False)
    authorization = authorize_tool(manifest, LLM_TOOL, external_calls_enabled=True)
    assert authorization.used_sources == ()


def test_consent_false_does_not_bypass_denied_cloud_policy() -> None:
    manifest = _Manifest(requires_source_consent=False, allowed_tools=(CLOUD_TOOL,))
    with pytest.raises(CloudNotAllowed):
        authorize_tool(
            manifest,
            CLOUD_TOOL,
            source_policies=[SourcePolicyView("src_denied", allow_cloud=False)],
            external_calls_enabled=True,
        )


def test_consent_true_without_sources_still_requires_declaration_for_cloud() -> None:
    manifest = _Manifest(requires_source_consent=True, allowed_tools=(CLOUD_TOOL,))
    with pytest.raises(SourceConsentRequired):
        authorize_tool(manifest, CLOUD_TOOL, external_calls_enabled=True)


# ---------------------------------------------------------------- 2. 归属校验


@pytest.fixture()
def scope():
    """建一个用户 + 两个项目 + 各自的资料，结束清理。"""

    suffix = uuid4().hex[:8]
    user_id = f"u_scope_{suffix}"
    project_id = f"prj_scope_{suffix}"
    other_project = f"prj_other_{suffix}"

    with SessionLocal() as db:
        db.add(User(user_id=user_id, email=f"{user_id}@example.com"))
        db.add(User(user_id=f"someone_else_{suffix}", email=f"other_{suffix}@example.com"))
        db.flush()
        db.add(Project(project_id=project_id, name="本项目", owner_user_id=user_id))
        db.add(
            Project(
                project_id=other_project,
                name="别人项目",
                owner_user_id=f"someone_else_{suffix}",
            )
        )
        db.flush()
        db.add(
            Source(
                source_id=f"src_mine_{suffix}",
                resource_scope="project",
                owner_user_id=user_id,
                project_id=project_id,
                source_type="interview_transcript",
                title="本项目访谈",
            )
        )
        db.add(
            Source(
                source_id=f"src_foreign_{suffix}",
                resource_scope="project",
                owner_user_id=f"someone_else_{suffix}",
                project_id=other_project,
                source_type="interview_transcript",
                title="别人项目访谈",
            )
        )
        db.flush()
        db.add(
            SourceVersion(
                source_version_id=f"sv_mine_{suffix}",
                source_id=f"src_mine_{suffix}",
                file_name="mine.txt",
                storage_key=f"projects/{project_id}/mine.txt",
                content_hash=f"hash-mine-{suffix}",
            )
        )
        db.commit()

    yield {
        "user_id": user_id,
        "project_id": project_id,
        "mine": f"src_mine_{suffix}",
        "foreign": f"src_foreign_{suffix}",
        "mine_version": f"sv_mine_{suffix}",
    }

    with SessionLocal() as db:
        for sid in (f"src_mine_{suffix}", f"src_foreign_{suffix}"):
            db.query(SourcePolicy).filter(SourcePolicy.source_id == sid).delete()
        db.query(SourceVersion).filter(SourceVersion.source_id.like(f"src_%_{suffix}")).delete()
        db.query(Source).filter(Source.source_id.like(f"src_%_{suffix}")).delete()
        db.query(Project).filter(Project.project_id.in_([project_id, other_project])).delete()
        db.query(User).filter(
            User.user_id.in_([user_id, f"someone_else_{suffix}"])
        ).delete()
        db.commit()


def test_declaring_foreign_project_source_is_rejected(scope) -> None:
    with SessionLocal() as db:
        with pytest.raises(PermissionDenied) as excinfo:
            _assert_sources_belong_to_scope(
                db, [scope["foreign"]], project_id=scope["project_id"], user_id=scope["user_id"]
            )
        assert "不属于当前项目" in str(excinfo.value)


def test_declaring_unknown_source_is_rejected(scope) -> None:
    with SessionLocal() as db:
        with pytest.raises(PermissionDenied) as excinfo:
            _assert_sources_belong_to_scope(
                db, ["src_not_exist_0000"], project_id=scope["project_id"], user_id=scope["user_id"]
            )
        assert "不存在" in str(excinfo.value)


def test_own_source_passes_scope_check(scope) -> None:
    with SessionLocal() as db:
        _assert_sources_belong_to_scope(
            db, [scope["mine"]], project_id=scope["project_id"], user_id=scope["user_id"]
        )


def test_source_version_id_is_normalized_to_source_id(scope) -> None:
    """契约里可以传 sv_，策略表只认 src_；归一化后不能误判为未授权。"""

    with SessionLocal() as db:
        resolved = _normalize_source_refs(db, [scope["mine_version"]])
        assert resolved == [scope["mine"]]

        mixed = _normalize_source_refs(db, [scope["mine_version"], scope["mine"]])
        assert mixed == [scope["mine"]]


def test_default_policy_view_denies_llm_and_cloud() -> None:
    policy = SourcePolicyView("src_unknown")
    assert policy.allow_llm is False
    assert policy.allow_cloud is False
    assert policy.policy_version == "default-deny"


def test_policy_is_looked_up_by_normalized_source_id(scope) -> None:
    """给本项目的资料开 allow_llm 后，按 source_version_id 申报也应通过。"""

    from app.skills.executor import policies_for_sources

    with SessionLocal() as db:
        db.add(
            SourcePolicy(
                policy_id=f"pol_{uuid4().hex[:12]}",
                source_id=scope["mine"],
                consent_status="explicit",
                allow_llm=True,
                allow_cloud=False,
            )
        )
        db.commit()

        normalized = _normalize_source_refs(db, [scope["mine_version"]])
        views = policies_for_sources(db, normalized)
        assert [view.source_id for view in views] == [scope["mine"]]
        assert views[0].allow_llm is True


def test_missing_policy_row_serializes_with_default_text_fields() -> None:
    """未授权资料没有 SourcePolicy 记录时，默认策略必须补齐 sensitivity/note。

    回归：`_policy_or_default` 返回的是未 flush 的 ORM 对象，列默认值不生效，
    导致 `sensitivity`/`note` 为 None，列表接口 500，前端显示「服务暂时不可用」。
    """

    from app.api.routes.skills import _policy_or_default, _policy_payload

    class _EmptyDb:
        def scalar(self, *args, **kwargs):
            return None

    payload = _policy_payload(_policy_or_default(_EmptyDb(), "src_no_policy"))  # type: ignore[arg-type]
    assert payload.source_id == "src_no_policy"
    assert payload.sensitivity == "normal"
    assert payload.note == ""
    assert payload.policy_version == "default-deny"
    assert payload.allow_llm is False and payload.allow_cloud is False
