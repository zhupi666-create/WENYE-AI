"""Project management and source-detail behaviour.

These tests exercise the project card data, owner-only project operations and
the split between full raw text and evidence chunks.  They deliberately use
two dev identities so cross-user access is verified instead of assumed.
"""

from __future__ import annotations

from datetime import datetime
from time import sleep

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.core.db_models import CaseCollection, KnowledgeEntry, Project, Source
from app.main import app

client = TestClient(app)
OWNER = {"X-User-Id": "user_project_owner"}
OTHER = {"X-User-Id": "user_project_other"}


def _wait(task_id: str) -> dict:
    result: dict = {}
    for _ in range(300):
        result = client.get(f"/api/v1/tasks/{task_id}", headers=OWNER).json()
        if result.get("status") in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return result
        sleep(0.02)
    return result


def _create_project(name: str = "项目卡片验证") -> dict:
    response = client.post(
        "/api/v1/projects",
        json={"name": name, "topic": "非遗传承", "description": "验证项目卡片字段"},
        headers=OWNER,
    )
    assert response.status_code == 201, response.text
    return response.json()


def _upload(project_id: str, file_name: str, data: bytes, source_type: str = "interview", content_type: str = "text/markdown") -> dict:
    response = client.post(
        f"/api/v1/projects/{project_id}/sources",
        files={"file": (file_name, data, content_type)},
        data={"source_type": source_type, "title": file_name},
        headers=OWNER,
    )
    assert response.status_code == 201, response.text
    return response.json()


def _process(version_id: str) -> dict:
    task = client.post(f"/api/v1/source-versions/{version_id}/process", headers=OWNER).json()
    return _wait(task["task_id"])


def test_project_card_reports_metadata_and_supports_edit_and_archive() -> None:
    project = _create_project()
    project_id = project["project_id"]
    assert project["status"] == "active"
    assert project["source_count"] == 0
    assert project["created_at"] and project["updated_at"]

    _upload(project_id, "访谈样例.md", "# 访谈\n\n受访者提到传承困难。\n".encode("utf-8"))
    listed = client.get("/api/v1/projects", headers=OWNER).json()
    row = next(item for item in listed if item["project_id"] == project_id)
    assert row["source_count"] == 1
    # Uploading material is a project change, so the card's update time moves.
    assert datetime.fromisoformat(row["updated_at"]) > datetime.fromisoformat(project["updated_at"])
    assert row["topic"] == "非遗传承"
    assert row["description"] == "验证项目卡片字段"

    updated = client.patch(
        f"/api/v1/projects/{project_id}",
        json={"name": "项目卡片验证（已改名）", "topic": "传承人口述史"},
        headers=OWNER,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "项目卡片验证（已改名）"
    assert updated.json()["topic"] == "传承人口述史"
    assert updated.json()["description"] == "验证项目卡片字段"

    archived = client.post(f"/api/v1/projects/{project_id}/archive", headers=OWNER)
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    assert any(item["project_id"] == project_id for item in client.get("/api/v1/projects", headers=OWNER).json())
    active_only = client.get("/api/v1/projects?include_archived=false", headers=OWNER).json()
    assert all(item["project_id"] != project_id for item in active_only)

    restored = client.post(f"/api/v1/projects/{project_id}/unarchive", headers=OWNER)
    assert restored.json()["status"] == "active"


def test_project_operations_are_owner_only_and_soft_delete_keeps_material() -> None:
    project = _create_project("隔离验证项目")
    project_id = project["project_id"]
    source = _upload(project_id, "隔离访谈.md", "受访者一：传承需要时间。\n".encode("utf-8"))

    assert client.patch(f"/api/v1/projects/{project_id}", json={"name": "越权"}, headers=OTHER).status_code == 404
    assert client.post(f"/api/v1/projects/{project_id}/archive", headers=OTHER).status_code == 404
    assert client.delete(f"/api/v1/projects/{project_id}", headers=OTHER).status_code == 404
    assert client.get(f"/api/v1/projects/{project_id}", headers=OTHER).status_code == 404

    with SessionLocal() as db:
        knowledge_before = db.scalar(select(func.count(KnowledgeEntry.entry_id))) or 0
        cases_before = db.scalar(select(func.count(CaseCollection.case_id))) or 0

    deleted = client.delete(f"/api/v1/projects/{project_id}", headers=OWNER)
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/projects/{project_id}", headers=OWNER).status_code == 404
    assert all(item["project_id"] != project_id for item in client.get("/api/v1/projects", headers=OWNER).json())

    with SessionLocal() as db:
        stored_project = db.get(Project, project_id)
        stored_source = db.get(Source, source["source_id"])
        assert stored_project is not None and stored_project.status == "deleted"
        # Material is retained for recovery and never cascaded away.
        assert stored_source is not None and stored_source.deleted_at is None
        assert (db.scalar(select(func.count(KnowledgeEntry.entry_id))) or 0) == knowledge_before
        assert (db.scalar(select(func.count(CaseCollection.case_id))) or 0) == cases_before


def test_source_content_returns_original_text_and_evidence_chunks() -> None:
    project = _create_project("原文与证据验证")
    original = "第一段：受访者介绍麒麟舞。\n\n第二段：受访者提到传承困难。\n"
    source = _upload(project["project_id"], "访谈原文.md", original.encode("utf-8"))
    task = _process(source["latest_version_id"])
    assert task["status"] == "SUCCEEDED", task

    response = client.get(f"/api/v1/source-versions/{source['latest_version_id']}/content", headers=OWNER)
    assert response.status_code == 200
    body = response.json()
    assert body["raw_text_source"] == "original_file"
    assert body["raw_text_available"] is True
    assert body["raw_text"] == original
    assert body["char_count"] == len(original)
    assert body["segment_count"] >= 2
    assert len(body["segments"]) == body["segment_count"]
    for segment in body["segments"]:
        assert segment["segment_id"]
        assert segment["ordinal"] >= 1
        assert segment["locator"]
        assert segment["text"]

    assert client.get(f"/api/v1/source-versions/{source['latest_version_id']}/content", headers=OTHER).status_code == 403
    assert client.get("/api/v1/source-versions/sv_missing/content", headers=OWNER).status_code == 404


def test_binary_document_reports_reconstructed_text_with_notice() -> None:
    try:
        from docx import Document
    except ImportError:  # pragma: no cover - dependency is present in the project image
        return
    document = Document()
    document.add_paragraph("第一段：受访者介绍仪式流程。")
    document.add_paragraph("第二段：受访者提到青年参与不足。")
    from io import BytesIO

    buffer = BytesIO()
    document.save(buffer)
    project = _create_project("二进制原文验证")
    source = _upload(
        project["project_id"],
        "访谈记录.docx",
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    task = _process(source["latest_version_id"])
    assert task["status"] == "SUCCEEDED", task

    body = client.get(f"/api/v1/source-versions/{source['latest_version_id']}/content", headers=OWNER).json()
    assert body["raw_text_source"] == "segments"
    assert body["raw_text_available"] is True
    assert "由已解析分块" in body["raw_text_notice"]
    assert "仪式流程" in body["raw_text"]
    assert body["segment_count"] >= 2


def test_source_content_states_when_no_text_is_available() -> None:
    project = _create_project("无原文验证")
    source = _upload(project["project_id"], "空的访谈.md", b"   \n\n", "interview")
    body = client.get(f"/api/v1/source-versions/{source['latest_version_id']}/content", headers=OWNER).json()
    assert body["raw_text_available"] is False
    assert body["raw_text_source"] == "unavailable"
    assert "尚未读取到可展示的原文" in body["raw_text_notice"]
