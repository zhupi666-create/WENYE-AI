"""多轮交互式研究设计工作区。

覆盖：首轮缺项追问、增量补充（无需重复背景）、六节方案生成、单节重写、
整篇重生成、人工编辑保存、保存到成果中心、用户隔离，以及有模型/无模型两条链路。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
OWNER = {"X-User-Id": "dev-user"}
OTHER = {"X-User-Id": "user_design_other"}


@pytest.fixture(autouse=True)
def _offline_model(monkeypatch):
    """除显式注入的假模型外，测试不访问真实模型服务，保证结果可重复。"""

    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "llm_base_url", "")
    monkeypatch.setattr(settings, "llm_model", "")
    yield

SECTION_TITLES = (
    "研究背景与问题",
    "研究目标与对象",
    "调查方法与抽样",
    "半结构化访谈提纲",
    "问卷设计",
    "实施计划与伦理规范",
)


def _create_project(topic: str = "", name: str = "研究设计验证") -> str:
    response = client.post(
        "/api/v1/projects",
        json={"name": name, "topic": topic, "description": "多轮研究设计验证"},
        headers=OWNER,
    )
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


def _get_design(project_id: str, headers: dict[str, str] = OWNER) -> dict:
    response = client.get(f"/api/v1/projects/{project_id}/research-design", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _say(project_id: str, message: str, headers: dict[str, str] = OWNER, **payload: object) -> dict:
    response = client.post(
        f"/api/v1/projects/{project_id}/research-design/messages",
        json={"message": message, **payload},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _section_content(plan: str, title: str) -> str:
    marker = f"## {title}"
    start = plan.find(marker)
    if start < 0:
        return ""
    start += len(marker)
    end = plan.find("\n## ", start)
    return plan[start : end if end > 0 else len(plan)].strip()


def test_brief_extraction_keeps_topic_short_and_merges_increments() -> None:
    from app.modules.m1_research_design.service import extract_brief_updates

    first = extract_brief_updates("我想了解广埠屯城市记忆的数字化征集情况，请帮我设计调查方案。", {})
    assert first["topic"] == "广埠屯城市记忆的数字化征集情况"

    merged = extract_brief_updates("调查对象增加管理者，团队 5 人，周期两周", {"object": "周边居民", "resources": "团队 4 人"})
    assert merged["object"] == "周边居民、管理者"
    assert "团队 5 人" in merged["resources"]
    assert "团队 4 人" not in merged["resources"]


def test_first_turn_asks_focused_questions_and_saves_conversation() -> None:
    project_id = _create_project()
    design = _get_design(project_id)
    assert design["messages"] == []
    assert design["plan_markdown"] == ""

    design = _say(project_id, "帮我设计一份广埠屯城市记忆数字化调查方案。")

    assert design["plan_markdown"] == ""
    assert "object" in design["missing_fields"]
    assert design["brief"]["topic"]
    assert [item["role"] for item in design["messages"]] == ["user", "assistant"]
    assistant = design["messages"][-1]
    assert "调查对象" in assistant["content"]
    assert assistant["quick_replies"], "追问应带可点击的参考选项"
    assert assistant["plan_updated"] is False

    # 对话与要素在离开页面后仍然保留
    reloaded = _get_design(project_id)
    assert len(reloaded["messages"]) == 2
    assert reloaded["brief"]["topic"] == design["brief"]["topic"]


def test_supplement_without_repeating_background_generates_six_sections() -> None:
    project_id = _create_project()
    _say(project_id, "帮我设计一份广埠屯城市记忆数字化调查方案。")
    design = _say(project_id, "调查对象为周边居民，5人团队，调查周期两周。")

    assert design["brief"]["object"] == "周边居民"
    assert "团队 5 人" in design["brief"]["resources"]
    assert "周期 2 周" in design["brief"]["resources"]
    assert design["plan_markdown"], "补齐对象后应生成方案"
    for title in SECTION_TITLES:
        assert f"## {title}" in design["plan_markdown"], title
    assert "周边居民" in design["plan_markdown"]
    assert design["plan_version"] == 1
    assert len(design["messages"]) == 4
    assert design["messages"][-1]["plan_updated"] is True

    # 主题沿用首轮，不需要用户重复输入研究背景
    assert "广埠屯城市记忆数字化" in design["plan_markdown"]


def test_section_refine_and_full_regenerate() -> None:
    project_id = _create_project(topic="广埠屯城市记忆数字化")
    _say(project_id, "调查对象为周边居民，5人团队，调查周期两周。")
    before = _get_design(project_id)
    background_before = _section_content(before["plan_markdown"], "研究背景与问题")

    refined = _say(project_id, "把访谈提纲精简到 8 个问题", action="refine_section", section="interview")
    assert refined["plan_version"] == before["plan_version"] + 1
    assert refined["messages"][-1]["changed_sections"] == ["半结构化访谈提纲"]
    # 只改了指定章节，其他章节保持原样
    assert _section_content(refined["plan_markdown"], "研究背景与问题") == background_before

    regenerated = _say(project_id, "请整体重新生成方案", action="regenerate")
    assert regenerated["plan_version"] == refined["plan_version"] + 1
    assert len(regenerated["sections"]) == 6
    assert "周边居民" in regenerated["plan_markdown"]


def test_question_is_answered_without_rewriting_plan() -> None:
    project_id = _create_project(topic="社区公共服务需求")
    _say(project_id, "调查对象是社区居民，团队 4 人，周期 3 周。")
    before = _get_design(project_id)
    assert before["plan_markdown"]

    answered = _say(project_id, "为什么采用目的抽样？")

    assert answered["plan_markdown"] == before["plan_markdown"]
    assert answered["plan_version"] == before["plan_version"]
    assert answered["messages"][-1]["plan_updated"] is False


def test_manual_edit_is_saved_and_can_be_stored_in_artifact_center() -> None:
    project_id = _create_project(topic="社区公共服务需求")
    _say(project_id, "调查对象是社区居民，团队 4 人，周期 3 周。")
    before = _get_design(project_id)

    edited_markdown = (
        "# 社区公共服务需求调查方案（人工修订）\n\n"
        "## 研究背景与问题\n\n人工修订的背景说明。\n\n"
        "## 研究目标与对象\n\n| 对象 | 人数 |\n| --- | --- |\n| 社区居民 | 12 |\n"
    )
    response = client.patch(
        f"/api/v1/projects/{project_id}/research-design",
        json={"plan_markdown": edited_markdown},
        headers=OWNER,
    )
    assert response.status_code == 200, response.text
    edited = response.json()
    assert edited["plan_status"] == "edited"
    assert edited["plan_version"] == before["plan_version"] + 1
    assert "人工修订" in edited["plan_markdown"]

    assert client.patch(
        f"/api/v1/projects/{project_id}/research-design",
        json={"plan_markdown": "   "},
        headers=OWNER,
    ).status_code == 400

    saved = client.post(f"/api/v1/projects/{project_id}/research-design/artifact", headers=OWNER)
    assert saved.status_code == 201, saved.text
    payload = saved.json()
    assert payload["artifact_id"].startswith("art_")
    assert payload["version_number"] == 1
    assert payload["design"]["artifact_id"] == payload["artifact_id"]
    assert payload["design"]["plan_status"] == "saved"

    report = client.get(f"/api/v1/reports/{payload['artifact_id']}", headers=OWNER)
    assert report.status_code == 200
    content = report.json()["versions"][0]["content_markdown"]
    assert "人工修订" in content
    assert report.json()["artifact"]["artifact_type"] == "research_design"


def test_design_workspace_is_owner_only() -> None:
    project_id = _create_project(topic="用户隔离")
    _say(project_id, "调查对象是社区居民。")

    assert client.get(f"/api/v1/projects/{project_id}/research-design", headers=OTHER).status_code == 404
    assert client.post(
        f"/api/v1/projects/{project_id}/research-design/messages",
        json={"message": "越权补充"},
        headers=OTHER,
    ).status_code == 404
    assert client.patch(
        f"/api/v1/projects/{project_id}/research-design",
        json={"plan_markdown": "# 越权"},
        headers=OTHER,
    ).status_code == 404
    assert client.post(f"/api/v1/projects/{project_id}/research-design/artifact", headers=OTHER).status_code == 404


def test_model_generation_uses_rules_and_only_requested_sections(monkeypatch) -> None:
    prompts: list[dict[str, str]] = []

    class FakeLLM:
        enabled = True

        def __init__(self, usage_recorder=None):
            self.usage_recorder = usage_recorder

        async def generate(self, *, system: str, user: str, response_format: str | None = None) -> str:
            prompts.append({"system": system, "user": user})
            if len(prompts) == 1:
                return (
                    "# 传承人口述史调查方案\n\n"
                    "## 研究背景与问题\n背景标记：城市记忆正在消失。\n\n"
                    "## 研究目标与对象\n对象标记：非遗传承人。\n\n"
                    "## 调查方法与抽样\n方法标记：半结构化访谈。\n\n"
                    "## 半结构化访谈提纲\n旧提纲标记。\n\n"
                    "## 问卷设计\n问卷标记：暂不采用问卷。\n\n"
                    "## 实施计划与伦理规范\n计划标记：两周完成。\n"
                )
            return "# 传承人口述史调查方案\n\n## 半结构化访谈提纲\n新提纲标记：共 8 个问题。\n"

    monkeypatch.setattr("app.modules.m1_research_design.service.LLMAdapter", FakeLLM)
    project_id = _create_project(topic="非遗传承人口述史")
    design = _say(project_id, "调查对象是非遗传承人。")

    assert "背景标记：城市记忆正在消失。" in design["plan_markdown"]
    assert design["sections"][0]["title"] == "研究背景与问题"
    first = prompts[0]
    assert "调查设计" in first["system"], "系统提示应加载调查设计规则"
    assert "非遗传承人" in first["user"]
    assert "输出章节" in first["user"]
    # 整篇生成拆成两组调用，避免一次输出被截断
    assert len(prompts) == 2

    refined = _say(project_id, "重写访谈提纲", action="refine_section", section="interview")
    assert "新提纲标记：共 8 个问题。" in refined["plan_markdown"]
    assert "背景标记：城市记忆正在消失。" in refined["plan_markdown"]
    assert len(prompts) == 3
    section_prompt = prompts[2]["user"]
    assert "半结构化访谈提纲" in section_prompt
    assert "研究背景与问题" not in section_prompt.split("输出章节")[-1]
