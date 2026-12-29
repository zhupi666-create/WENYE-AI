from fastapi.testclient import TestClient
from time import sleep
import re

from app.main import app
from app.core.config import settings
from app.agent.router import classify_intent
from app.core.database import SessionLocal
from app.core.db_models import Source, SourceVersion
from pathlib import Path


client = TestClient(app)


def _wait_for_task(task_id: str) -> dict:
    for _ in range(40):
        task = client.get(f"/api/v1/tasks/{task_id}").json()
        if task["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return task
        sleep(0.02)
    return task


def test_root_serves_workbench() -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert 'id="app"' in response.text
    assert "/assets/" in response.text


def test_health() -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_create_project_and_list() -> None:
    response = client.post(
        "/api/v1/projects",
        json={"name": "测试项目", "topic": "传承现状"},
    )
    assert response.status_code == 201
    project_id = response.json()["project_id"]

    listed = client.get("/api/v1/projects")
    assert listed.status_code == 200
    assert any(item["project_id"] == project_id for item in listed.json())


def test_project_not_found() -> None:
    response = client.get("/api/v1/projects/prj_missing")
    assert response.status_code == 404


def test_project_isolation_and_file_validation() -> None:
    project = client.post(
        "/api/v1/projects",
        headers={"X-User-ID": "alice"},
        json={"name": "Alice 项目", "topic": "权限"},
    ).json()
    project_id = project["project_id"]
    forbidden = client.get(f"/api/v1/projects/{project_id}", headers={"X-User-ID": "bob"})
    assert forbidden.status_code == 404

    invalid = client.post(
        f"/api/v1/projects/{project_id}/sources",
        headers={"X-User-ID": "alice"},
        files={"file": ("payload.exe", b"not executable", "application/octet-stream")},
        data={"source_type": "other", "title": "不支持文件"},
    )
    assert invalid.status_code == 415


def test_source_processing_and_evidence_chat() -> None:
    project = client.post(
        "/api/v1/projects",
        json={"name": "资料流程测试", "topic": "传承"},
    ).json()
    project_id = project["project_id"]
    source_response = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("访谈资料.txt", "青年学习时间不足。\n家庭支持会影响传承意愿。", "text/plain")},
        data={"source_type": "interview", "title": "访谈资料"},
    )
    assert source_response.status_code == 201
    source = source_response.json()
    accepted = client.post(
        f"/api/v1/source-versions/{source['latest_version_id']}/process"
    ).json()

    task = _wait_for_task(accepted["task_id"])

    assert task["status"] == "SUCCEEDED"
    session = client.post("/api/v1/chat/sessions", json={"project_id": project_id}).json()
    answer = client.post(
        f"/api/v1/chat/sessions/{session['session_id']}/messages",
        json={"message": "青年传承"},
    )
    assert answer.status_code == 200
    assert len(answer.json()["result"]["evidence"]) == 2


def test_interview_summary_intent_is_not_keyword_retrieval() -> None:
    route = classify_intent("请根据当前项目资料归纳受访者的主要观点")
    assert route["intent"] == "interview_summary"
    assert route["module"] == "M3"
    assert route["requires_project"] is True


def test_chat_message_keeps_all_selected_source_ids() -> None:
    project = client.post("/api/v1/projects", json={"name": "多附件对话测试", "topic": "访谈"}).json()
    project_id = project["project_id"]
    source_ids = []
    for index in range(3):
        source = client.post(
            f"/api/v1/projects/{project_id}/sources",
            files={"file": (f"访谈-{index}.txt", f"受访者：第{index}份资料。", "text/plain")},
            data={"source_type": "interview", "title": f"访谈-{index}"},
        ).json()
        source_ids.append(source["source_id"])
        accepted = client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()
        assert _wait_for_task(accepted["task_id"])["status"] == "SUCCEEDED"
    session = client.post("/api/v1/chat/sessions", json={"project_id": project_id}).json()
    response = client.post(
        f"/api/v1/chat/sessions/{session['session_id']}/messages",
        json={"message": "请根据多份访谈归纳主要观点", "project_id": project_id, "selected_source_ids": source_ids},
    )
    assert response.status_code == 200
    scope = response.json()["result"]["analysis_scope"]
    assert scope["selected_source_ids"] == source_ids
    assert scope["source_count"] == 3


def test_interview_summary_without_model_returns_explicit_failure(monkeypatch) -> None:
    monkeypatch.setattr(settings, "llm_api_key", "")
    project = client.post("/api/v1/projects", json={"name": "归纳失败提示测试", "topic": "访谈"}).json()
    project_id = project["project_id"]
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("访谈.txt", "采访人：你觉得社区服务如何？\n受访者：我希望反馈渠道更清晰。", "text/plain")},
        data={"source_type": "interview", "title": "访谈"},
    ).json()
    accepted = client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()
    assert _wait_for_task(accepted["task_id"])["status"] == "SUCCEEDED"
    session = client.post("/api/v1/chat/sessions", json={"project_id": project_id}).json()
    response = client.post(
        f"/api/v1/chat/sessions/{session['session_id']}/messages",
        json={"message": "请根据当前项目资料归纳受访者的主要观点"},
    )
    result = response.json()["result"]
    assert result["intent"] == "interview_summary"
    assert result["answer_mode"] == "analysis_unavailable"
    assert result["error_code"] == "LLM_NOT_CONFIGURED"
    assert "检索结果" not in result["answer"]


def test_interview_summary_uses_model_and_validated_citation(monkeypatch) -> None:
    prompts: list[str] = []

    class FakeLLM:
        enabled = True

        async def generate(self, *, system: str, user: str, response_format: str | None = None) -> str:
            prompts.append(user)
            evidence_id = re.search(r"\[EVIDENCE:([^\]]+)\][^\n]*\[说话人=respondent\]", user).group(1)
            return f"## 受访者主要观点\n受访者重视清晰的反馈渠道。[EVIDENCE:{evidence_id}]"

    monkeypatch.setattr("app.agent.runtime.LLMAdapter", FakeLLM)
    project = client.post("/api/v1/projects", json={"name": "归纳模型测试", "topic": "访谈"}).json()
    project_id = project["project_id"]
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("访谈.txt", "采访人：你最关心什么？\n受访者：我希望反馈渠道更清晰。", "text/plain")},
        data={"source_type": "interview", "title": "访谈"},
    ).json()
    accepted = client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()
    assert _wait_for_task(accepted["task_id"])["status"] == "SUCCEEDED"
    session = client.post("/api/v1/chat/sessions", json={"project_id": project_id}).json()
    response = client.post(
        f"/api/v1/chat/sessions/{session['session_id']}/messages",
        json={"message": "请根据当前项目资料归纳受访者的主要观点"},
    )
    result = response.json()["result"]
    assert result["answer_mode"] == "interview_analysis"
    assert "[1]" in result["answer"]
    assert "ev_" not in result["answer"]
    assert result["evidence"][0]["citation_index"] == 1
    assert result["analysis_scope"]["analysis_strategy"] == "full_text"
    assert "说话人=interviewer" in prompts[0]
    assert "说话人=respondent" in prompts[0]
    evidence_detail = client.get(f"/api/v1/evidence/{result['evidence'][0]['evidence_id']}")
    assert evidence_detail.status_code == 200
    assert evidence_detail.json()["quote"] == "受访者：我希望反馈渠道更清晰。"


def test_source_detail_segments_tasks_and_evidence_are_paginated() -> None:
    project = client.post("/api/v1/projects", json={"name": "资料详情测试", "topic": "访谈"}).json()
    project_id = project["project_id"]
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("详情.txt", "受访者：第一段。\n受访者：第二段。", "text/plain")},
        data={"source_type": "interview", "title": "详情资料"},
    ).json()
    accepted = client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()
    assert _wait_for_task(accepted["task_id"])["status"] == "SUCCEEDED"
    version_id = source["latest_version_id"]
    segments = client.get(f"/api/v1/source-versions/{version_id}/segments?page=1&page_size=1")
    assert segments.status_code == 200
    assert segments.json()["total"] == 2
    assert len(segments.json()["segments"]) == 1
    tasks = client.get(f"/api/v1/source-versions/{version_id}/tasks")
    assert tasks.status_code == 200
    assert tasks.json()["tasks"]


def test_long_interview_summary_records_chunked_coverage(monkeypatch) -> None:
    class FakeLLM:
        enabled = True

        async def generate(self, *, system: str, user: str, response_format: str | None = None) -> str:
            evidence_id = re.search(r"\[EVIDENCE:([^\]]+)\]", user).group(1)
            return f"分批主题笔记。[EVIDENCE:{evidence_id}]"

    monkeypatch.setattr("app.agent.runtime.LLMAdapter", FakeLLM)
    project = client.post("/api/v1/projects", json={"name": "长访谈测试", "topic": "访谈"}).json()
    project_id = project["project_id"]
    text = "\n".join(f"受访者：第 {index} 段的社区服务反馈内容，" + "需要持续跟进。" * 30 for index in range(100))
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("长访谈.txt", text, "text/plain")},
        data={"source_type": "interview", "title": "长访谈"},
    ).json()
    accepted = client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()
    assert _wait_for_task(accepted["task_id"])["status"] == "SUCCEEDED"
    session = client.post("/api/v1/chat/sessions", json={"project_id": project_id}).json()
    result = client.post(
        f"/api/v1/chat/sessions/{session['session_id']}/messages",
        json={"message": "请概括这份访谈的主要观点"},
    ).json()["result"]
    assert result["analysis_scope"]["analysis_strategy"] == "chunked_full_text"
    assert result["analysis_scope"]["chunk_count"] > 1
    assert result["analysis_scope"]["coverage_ratio"] == 1.0


def test_source_detail_and_evidence_respect_project_owner() -> None:
    project = client.post("/api/v1/projects", headers={"X-User-ID": "owner_a"}, json={"name": "私有资料", "topic": "隔离"}).json()
    source = client.post(
        f"/api/v1/projects/{project['project_id']}/sources",
        headers={"X-User-ID": "owner_a"},
        files={"file": ("私有.txt", "受访者：仅限项目所有者查看。", "text/plain")},
        data={"source_type": "interview", "title": "私有"},
    ).json()
    version_id = source["latest_version_id"]
    assert client.get(f"/api/v1/source-versions/{version_id}/segments", headers={"X-User-ID": "owner_b"}).status_code == 403
    assert client.get(f"/api/v1/source-versions/{version_id}/tasks", headers={"X-User-ID": "owner_b"}).status_code == 403


def test_project_source_logical_delete_is_isolated_and_idempotent() -> None:
    project = client.post("/api/v1/projects", json={"name": "资料删除测试", "topic": "生命周期"}).json()
    project_id = project["project_id"]
    other_project = client.post("/api/v1/projects", json={"name": "另一项目", "topic": "隔离"}).json()
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("待删除.txt", "受访者：这段文本只用于删除回归测试。", "text/plain")},
        data={"source_type": "interview", "title": "待删除资料"},
    ).json()
    version_id = source["latest_version_id"]
    accepted = client.post(f"/api/v1/source-versions/{version_id}/process").json()
    assert _wait_for_task(accepted["task_id"])["status"] == "SUCCEEDED"

    # A project identifier from another project cannot be used to delete it.
    assert client.delete(f"/api/v1/projects/{other_project['project_id']}/sources/{source['source_id']}").status_code == 404
    deleted = client.delete(f"/api/v1/projects/{project_id}/sources/{source['source_id']}")
    assert deleted.status_code == 204
    assert client.delete(f"/api/v1/projects/{project_id}/sources/{source['source_id']}").status_code == 204
    assert client.get(f"/api/v1/projects/{project_id}/sources").json() == []
    assert client.get(f"/api/v1/projects/{project_id}").json()["source_count"] == 0
    assert client.get(f"/api/v1/sources/{source['source_id']}/versions").status_code == 404
    assert client.get(f"/api/v1/source-versions/{version_id}/segments").status_code == 404
    assert client.get(f"/api/v1/source-versions/{version_id}/tasks").status_code == 404
    assert client.get(f"/api/v1/files/{version_id}/download").status_code == 404
    assert client.post(
        f"/api/v1/projects/{project_id}/analysis-runs",
        json={"analysis_type": "qualitative", "source_version_ids": [version_id], "research_question": "删除资料不应进入分析"},
    ).status_code == 400

    # The original file remains under controlled storage for historical review.
    with SessionLocal() as db:
        deleted_source = db.get(Source, source["source_id"])
        assert deleted_source is not None and deleted_source.deleted_at is not None
        assert deleted_source.deleted_at is not None
        deleted_version = db.get(SourceVersion, version_id)
        assert deleted_version is not None and Path(deleted_version.storage_key).exists()

    # A PDF can be removed before processing and is never exposed in the list.
    pdf = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("待删除.pdf", b"%PDF-1.4 test", "application/pdf")},
        data={"source_type": "literature", "title": "待删除 PDF"},
    ).json()
    assert client.delete(f"/api/v1/projects/{project_id}/sources/{pdf['source_id']}").status_code == 204
    assert client.post(f"/api/v1/source-versions/{pdf['latest_version_id']}/process").status_code == 404
    assert all(item["source_id"] != pdf["source_id"] for item in client.get(f"/api/v1/projects/{project_id}/sources").json())


def test_model_error_is_explicit_and_never_raw_retrieval(monkeypatch) -> None:
    from app.agent.adapter import LLMError

    class FailingLLM:
        enabled = True

        async def generate(self, *, system: str, user: str, response_format: str | None = None) -> str:
            raise LLMError("测试模型不可用")

    monkeypatch.setattr("app.agent.runtime.LLMAdapter", FailingLLM)
    project = client.post("/api/v1/projects", json={"name": "模型失败测试", "topic": "访谈"}).json()
    project_id = project["project_id"]
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": ("失败.txt", "受访者：这段内容不应被伪装成答案。", "text/plain")},
        data={"source_type": "interview", "title": "失败测试"},
    ).json()
    accepted = client.post(f"/api/v1/source-versions/{source['latest_version_id']}/process").json()
    assert _wait_for_task(accepted["task_id"])["status"] == "SUCCEEDED"
    session = client.post("/api/v1/chat/sessions", json={"project_id": project_id}).json()
    result = client.post(
        f"/api/v1/chat/sessions/{session['session_id']}/messages",
        json={"message": "请总结受访者主要观点"},
    ).json()["result"]
    assert result["answer_mode"] == "analysis_failed"
    assert result["error_code"] == "LLM_CALL_FAILED"
    assert "不应被伪装成答案" not in result["answer"]
