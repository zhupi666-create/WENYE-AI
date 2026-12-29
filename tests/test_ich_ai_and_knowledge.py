"""Regression tests for knowledge browsing and AI-assisted ICH archiving."""

from __future__ import annotations

import json
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from app.services.ich_archive.resource_loader import validate_configs

client = TestClient(app)


def _headers(user: str) -> dict[str, str]:
    return {"X-User-ID": user}


def test_knowledge_search_without_keyword_lists_published_entries() -> None:
    for kind, minimum in (("dialect", 100), ("parallel", 50), ("terminology", 18)):
        response = client.get(f"/api/v1/knowledge/search?kind={kind}&limit=12")
        assert response.status_code == 200
        payload = response.json()
        assert payload["mode"] == "browse"
        assert payload["total"] >= minimum
        assert 0 < len(payload["results"]) <= 12
        assert all(item["permission_status"] in {"公开资料", "公开", "published", "已授权"} for item in payload["results"])
    dialect = client.get("/api/v1/knowledge/search?kind=dialect&limit=12").json()
    assert len(dialect["regions"]) >= 5
    assert dialect["results"][0]["entry_type"] == "dialect_term"


def test_knowledge_pagination_and_region_filter() -> None:
    first = client.get("/api/v1/knowledge/search?kind=dialect&page=1&limit=20").json()
    second = client.get("/api/v1/knowledge/search?kind=dialect&page=2&limit=20").json()
    assert first["total"] == second["total"]
    assert {item["entry_id"] for item in first["results"]}.isdisjoint({item["entry_id"] for item in second["results"]})

    filtered = client.get("/api/v1/knowledge/search?kind=dialect&region=湖北武汉&limit=50").json()
    assert filtered["total"] >= 1
    assert all("湖北武汉" in item["structured"]["具体地区"] for item in filtered["results"])

    searched = client.get("/api/v1/knowledge/search?kind=dialect&query=倾偈").json()
    assert searched["total"] >= 1
    assert any("倾偈" in item["content"] or item["title"] == "倾偈" for item in searched["results"])

    terminology = client.get("/api/v1/knowledge/search?kind=terminology&field=非遗著录&limit=50").json()
    assert terminology["total"] >= 1
    assert all(item["structured"].get("所属领域") == "非遗著录" for item in terminology["results"])


def test_config_report_resolves_demo_evidence_registered_in_case_attachments() -> None:
    report = validate_configs()
    assert report["errors"] == []
    assert len(report["attachment_dirs"]) == 2
    assert "cases/baijiezhiyi/attachments" in report["attachment_dirs"]
    resolved = report["resolved_attachments"]
    assert "cases/baijiezhiyi/attachments/WHT99.1-2023.pdf" in resolved
    assert "cases/baijiezhiyi/attachments/粤府2009-112号.pdf" in resolved
    # EV-06 截图文件名与登记已核对一致，现作为已解析附件返回，不再落入待核对/未找到。
    assert "cases/baijiezhiyi/attachments/EV-06_WHT99.4_20261129.png" in resolved
    assert "EV-06_WHT99.4_20261129.png" not in report["missing_attachments"]
    assert "EV-06_WHT99.4_20261129.png" not in report["near_match_attachments"]


class _FakeAdapter:
    """Deterministic stand-in for the configured model."""

    enabled = True

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def generate(self, system: str = "", user: str = "", **kwargs) -> str:
        _FakeAdapter.last_system = system
        _FakeAdapter.last_user = user
        return json.dumps(
            {
                "resource_name": "汉绣",
                "resource_name_quote": "汉绣是湖北武汉的传统刺绣技艺",
                "fields": {"description": "汉绣是湖北武汉的传统刺绣技艺。", "region_name": "湖北武汉", "region_code": "420100"},
                "evidence": [
                    {"field_name": "description", "quote": "汉绣是湖北武汉的传统刺绣技艺", "locator": {"paragraph": 1}, "evidence_type": "原文摘录"},
                    {"field_name": "inheritors", "quote": "资料中并不存在的句子", "locator": {}, "evidence_type": "AI候选"},
                ],
                "uncertainties": ["项目级别未在资料中说明"],
            },
            ensure_ascii=False,
        )


def _upload_source(user: str, project_id: str, *, title: str = "汉绣") -> dict:
    source = client.post(
        f"/api/v1/projects/{project_id}/sources",
        headers=_headers(user),
        files={"file": (f"{title}.txt", "汉绣是湖北武汉的传统刺绣技艺。\n代表性传承人：示例。", "text/plain")},
        data={"source_type": "literature", "title": title},
    )
    assert source.status_code in {200, 201}, source.text
    payload = source.json()
    _process_source(payload["source_id"])
    return payload


def _process_source(source_id: str) -> None:
    """Uploads are parsed by a background task; tests parse synchronously."""

    from sqlalchemy import select

    from app.core.database import SessionLocal
    from app.core.db_models import SourceVersion
    from app.modules.m2_data_processing.service import process_source_version

    with SessionLocal() as db:
        version = db.scalar(
            select(SourceVersion)
            .where(SourceVersion.source_id == source_id)
            .order_by(SourceVersion.version_number.desc())
        )
        assert version is not None
        process_source_version(db, version.source_version_id)


def test_ai_draft_creates_reviewable_draft_before_allocating_code(monkeypatch) -> None:
    from app.services.ich_archive import service as ich_service

    monkeypatch.setattr(ich_service, "LLMAdapter", _FakeAdapter)
    user = f"ich_ai_{uuid4().hex[:10]}"
    project = client.post("/api/v1/projects", headers=_headers(user), json={"name": "AI 建档项目"}).json()
    source = _upload_source(user, project["project_id"])

    response = client.post(
        "/api/v1/ich-archives/ai-draft",
        headers=_headers(user),
        json={"project_id": project["project_id"], "source_ids": [source["source_id"]], "permissions": {"allow_llm": True, "allow_cloud": True}},
    )
    assert response.status_code == 201, response.text
    payload = response.json()
    archive = payload["archive"]
    extraction = payload["extraction"]

    assert archive["status"] == "draft"
    assert archive["resource_code"] is None
    assert extraction["model_status"] == "completed"
    assert extraction["classification_basis"]["source"]
    assert archive["classification_basis"]["category_l1"]
    assert "不得编造官方编号" in _FakeAdapter.last_system

    # Resource name becomes a candidate rather than silently overwriting the title.
    names = [item for item in archive["candidates"] if item["field_name"] == "project_name"]
    assert any(item["candidate_value"] == "汉绣" and item["quote"] for item in names)
    assert archive["ai_resource_name"]["verified"] is True

    # region_code is explicitly forbidden for AI output and is never even queued.
    assert "region_code" not in archive["fields"]
    assert all(item["field_name"] != "region_code" for item in archive["candidates"])
    assert any(item["field_name"] == "region_name" and item["candidate_value"] == "湖北武汉" for item in archive["candidates"])
    assert archive["fields"]["description"].startswith("汉绣")

    evidence = {row["quote"]: row for row in archive["evidence"]}
    assert evidence["汉绣是湖北武汉的传统刺绣技艺"]["locatable"] is True
    assert evidence["资料中并不存在的句子"]["locatable"] is False
    assert "项目级别未在资料中说明" in extraction["uncertainties"]

    # Human confirmation allocates the formal code from the dictionary category.
    finalized = client.post(f"/api/v1/ich-archives/{archive['archive_id']}/finalize", headers=_headers(user))
    assert finalized.status_code == 200, finalized.text
    assert finalized.json()["status"] == "finalized"
    assert finalized.json()["resource_code"]
    assert finalized.json()["resource_code"] != archive["uid"]


class _TruncatedAdapter:
    """Simulates an answer cut off by the output token limit."""

    enabled = True

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def generate(self, system: str = "", user: str = "", **kwargs) -> str:
        return (
            '{"resource_name": "汉绣", "resource_name_quote": "汉绣是湖北武汉的传统刺绣技艺", '
            '"fields": {"description": "汉绣是湖北武汉的传统刺绣技艺", "region_name": "湖北武汉", '
            '"inheritors": "代表性传承人尚未'
        )


def test_ai_draft_salvages_truncated_model_output(monkeypatch) -> None:
    from app.services.ich_archive import service as ich_service

    monkeypatch.setattr(ich_service, "LLMAdapter", _TruncatedAdapter)
    user = f"ich_ai_cut_{uuid4().hex[:10]}"
    project = client.post("/api/v1/projects", headers=_headers(user), json={"name": "截断项目"}).json()
    source = _upload_source(user, project["project_id"])

    response = client.post(
        "/api/v1/ich-archives/ai-draft",
        headers=_headers(user),
        json={"project_id": project["project_id"], "source_ids": [source["source_id"]]},
    )
    assert response.status_code == 201, response.text
    extraction = response.json()["extraction"]
    archive = response.json()["archive"]

    # The completed part is kept, and the truncation is disclosed.
    assert extraction["model_status"] == "completed"
    assert extraction["json_repaired"] is True
    assert "截断" in extraction["message"]
    assert archive["fields"]["description"].startswith("汉绣")
    # region_name is a suggestion-only field, so it lands in the candidate queue.
    assert any(item["field_name"] == "region_name" and item["candidate_value"] == "湖北武汉" for item in archive["candidates"])
    # The unfinished value is never completed by guesswork.
    assert "inheritors" not in archive["fields"]
    assert archive["status"] == "draft"
    assert archive["resource_code"] is None
    assert archive["ai_resource_name"]["verified"] is True


def test_ai_draft_respects_model_permission_and_source_boundary() -> None:
    user = f"ich_ai_block_{uuid4().hex[:10]}"
    project = client.post("/api/v1/projects", headers=_headers(user), json={"name": "权限项目"}).json()
    source = _upload_source(user, project["project_id"], title="汉绣")

    blocked = client.post(
        "/api/v1/ich-archives/ai-draft",
        headers=_headers(user),
        json={"project_id": project["project_id"], "source_ids": [source["source_id"]], "permissions": {"allow_llm": False}},
    )
    assert blocked.status_code == 201
    assert blocked.json()["extraction"]["model_status"] == "blocked_by_permission"
    assert blocked.json()["archive"]["status"] == "draft"

    missing = client.post(
        "/api/v1/ich-archives/ai-draft",
        headers=_headers(user),
        json={"project_id": project["project_id"], "source_ids": []},
    )
    assert missing.status_code == 422

    no_source = client.post(
        "/api/v1/ich-archives/ai-draft",
        headers=_headers(user),
        json={"project_id": project["project_id"], "source_ids": ["src_not_exists"]},
    )
    assert no_source.status_code == 403
