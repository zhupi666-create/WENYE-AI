"""Regression tests for the AI workbench chat path."""

from time import sleep

from fastapi.testclient import TestClient

from app.agent.router import classify_intent
from app.main import app

client = TestClient(app)


def _wait_for_task(task_id: str) -> dict:
    for _ in range(40):
        task = client.get(f"/api/v1/tasks/{task_id}").json()
        if task["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return task
        sleep(0.02)
    return task


def _new_session(**payload: object) -> str:
    response = client.post("/api/v1/chat/sessions", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["session_id"]


def _send(session_id: str, message: str, **payload: object) -> dict:
    response = client.post(
        f"/api/v1/chat/sessions/{session_id}/messages",
        json={"message": message, **payload},
    )
    assert response.status_code == 200, response.text
    assert "Internal Server Error" not in response.text
    return response.json()


def test_case_session_and_chat_do_not_return_internal_server_error() -> None:
    session_id = _new_session(case_id="TP01", title="案例会话")
    result = _send(session_id, "这个案例的研究主题是什么？")
    assert result["result"]["answer_mode"] in {"case_evidence", "general_guidance", "runtime_error"}
    assert result["result"]["trace_id"].startswith("trace_")


def test_unknown_case_is_rejected_with_friendly_message() -> None:
    response = client.post("/api/v1/chat/sessions", json={"case_id": "NOT_A_CASE"})
    assert response.status_code == 404
    assert response.json()["detail"]["message"] == "案例不存在或暂未开放"


def test_general_question_is_not_forced_onto_project_topic() -> None:
    session_id = _new_session()
    result = _send(session_id, "你好，请简单介绍一下你自己")
    assert result["result"]["intent"] == "general_guidance"
    assert result["result"]["module"] == "S0"


def test_professional_question_uses_terminology_route() -> None:
    session_id = _new_session()
    result = _send(session_id, "请解释专业术语：质性编码")
    assert result["result"]["intent"] == "terminology_lookup"
    assert result["result"]["module"] == "M2"
    assert result["result"]["answer_mode"] in {"knowledge_lookup", "terminology_lookup", "knowledge_no_match"}
    for item in result["result"]["evidence"]:
        assert item["review_status"] in {"PASSED", "已核验", "已核对出处"}
    result = _send(session_id, "什么是专业术语？")
    assert result["result"]["answer_mode"] == "general_guidance"
    assert result["result"]["evidence"] == []


def test_uploaded_material_question_returns_owned_evidence() -> None:
    project = client.post("/api/v1/projects", json={"name": "资料问答测试", "topic": "青年传承"}).json()
    project_id = project["project_id"]
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("访谈.txt", "青年学习时间不足。\n家庭支持会影响传承意愿。", "text/plain")},
        data={"source_type": "interview", "title": "青年访谈"},
    ).json()
    accepted = client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()
    assert _wait_for_task(accepted["task_id"])["status"] == "SUCCEEDED"

    session_id = _new_session(project_id=project_id)
    result = _send(session_id, "青年传承", project_id=project_id, selected_source_ids=[source["source_id"]])
    evidence = result["result"]["evidence"]
    assert evidence
    assert all(item["source_id"] == source["source_id"] for item in evidence)


def test_follow_up_uses_previous_turn_as_context(monkeypatch) -> None:
    prompts: list[str] = []

    class FakeLLM:
        enabled = True

        def __init__(self, usage_recorder=None):
            self.usage_recorder = usage_recorder

        async def generate(self, *, system: str, user: str, response_format: str | None = None) -> str:
            prompts.append(user)
            return "质性研究关注意义和过程。"

    monkeypatch.setattr("app.agent.runtime.LLMAdapter", FakeLLM)
    session_id = _new_session()
    first = _send(session_id, "请介绍田野研究的基本思路")
    second = _send(session_id, "它有什么局限？")
    assert first["result"]["intent"] == "general_guidance"
    assert second["result"]["intent"] == "general_guidance"
    assert len(prompts) == 2
    assert "请介绍田野研究的基本思路" in prompts[0]
    assert "它有什么局限？" in prompts[1]
    assert "质性研究关注意义和过程。" in prompts[1]


def test_unexpected_runtime_error_is_converted_to_chat_reply(monkeypatch) -> None:
    class BrokenRuntime:
        def __init__(self, db, user_id):
            pass

        async def run(self, *args, **kwargs):
            raise RuntimeError("SECRET INTERNAL DETAIL")

    monkeypatch.setattr("app.api.routes.v2.AgentRuntime", BrokenRuntime)
    session_id = _new_session()
    result = _send(session_id, "你好")
    assert result["result"]["answer_mode"] == "runtime_error"
    assert "SECRET INTERNAL DETAIL" not in result["content"]
    assert "请稍后重试" in result["content"]


def test_concept_question_does_not_force_research_design_intent() -> None:
    assert classify_intent("什么是研究设计？")["intent"] == "general_guidance"
    assert classify_intent("请帮助我制定一份研究方案")["intent"] == "research_design"
    assert classify_intent("请解释专业术语：质性编码")["intent"] == "terminology_lookup"
    assert classify_intent("它有什么局限？", history=[{"role": "assistant", "content": "答案", "intent": "interview_summary"}])["intent"] == "interview_summary"
