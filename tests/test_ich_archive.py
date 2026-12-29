from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from app.core.database import SessionLocal
from app.core.db_models import ICHCaseMapping, ICHEvidenceRegistry, ICHOfficialRecord, ICHResourceImport
from app.services.ich_archive.classification import classify_resource, filter_ai_output
from app.services.ich_archive.resource_loader import field_schema_for, validate_configs
from app.services.ich_archive.service import sync_reference_records


client = TestClient(app)


def _headers(user: str) -> dict[str, str]:
    return {"X-User-ID": user}


def test_ich_resource_config_is_loaded_without_executing_examples() -> None:
    report = validate_configs()
    assert report["errors"] == []
    assert report["counts"]["一级门类"] == 10
    assert report["counts"]["二级分类"] == 34
    assert report["counts"]["官方认定记录"] == 15
    assert report["counts"]["案例映射"] == 12
    assert report["counts"]["证据清单"] == 30
    assert report["example_rows_excluded"] is True


def test_ich_classification_uses_case_mapping_and_dynamic_schema() -> None:
    classified = classify_resource(title="汉绣", case_id="TP09")
    assert classified["category_l1"] == "07"
    assert classified["category_l2"] == "07-01"
    assert classified["source"] == "official_case_mapping"
    music_schema = field_schema_for("02")
    assert any(str(row.get("字段标识")) == "music_form" for row in music_schema["specialized"])
    assert classify_resource(title="传统手工技艺")["category_l1"] == "08"
    assert classify_resource(title="没有命中词", category_l1="08")["category_l2"] == "08-99"
    accepted, candidates = filter_ai_output({"region_code": "420000", "region_name": "湖北"})
    assert "region_code" not in accepted
    assert any(row["field_name"] == "region_name" for row in candidates)


def test_ich_reference_import_is_idempotent_and_records_resource_hashes() -> None:
    with SessionLocal() as db:
        first = sync_reference_records(db)
        second = sync_reference_records(db)
        assert first["official_records"] == second["official_records"] == 15
        assert second["case_mappings"] == 12
        assert db.query(ICHOfficialRecord).count() == 15
        assert db.query(ICHCaseMapping).count() == 12
        assert db.query(ICHEvidenceRegistry).count() == 30
        assert db.query(ICHResourceImport).count() == 4


def test_ich_archive_isolation_finalize_and_code_history() -> None:
    user_a = f"ich_a_{uuid4().hex[:10]}"
    user_b = f"ich_b_{uuid4().hex[:10]}"
    created = client.post(
        "/api/v1/ich-archives",
        headers=_headers(user_a),
        json={"title": "汉绣隔离测试", "project_name": "A 的非遗档案", "case_id": "TP09"},
    )
    assert created.status_code == 201
    archive_id = created.json()["archive_id"]
    finalized = client.post(f"/api/v1/ich-archives/{archive_id}/finalize", headers=_headers(user_a))
    assert finalized.status_code == 200
    payload = finalized.json()
    assert payload["status"] == "finalized"
    assert payload["resource_code"].startswith("07-01-")
    markdown = client.get(f"/api/v1/ich-archives/{archive_id}/export?format=markdown", headers=_headers(user_a))
    assert markdown.status_code == 200
    assert payload["resource_code"].encode() in markdown.content
    history = client.get(f"/api/v1/ich-archives/{archive_id}/code-history", headers=_headers(user_a))
    assert history.status_code == 200
    assert history.json()["history"][-1]["new_code"] == payload["resource_code"]
    reclassified = client.patch(
        f"/api/v1/ich-archives/{archive_id}",
        headers=_headers(user_a),
        json={"category_l1": "08", "category_l2": "08-99"},
    )
    assert reclassified.status_code == 200
    assert reclassified.json()["status"] == "draft"
    assert reclassified.json()["resource_code"].startswith("08-99-")
    assert len(client.get(f"/api/v1/ich-archives/{archive_id}/code-history", headers=_headers(user_a)).json()["history"]) == 2

    assert client.get(f"/api/v1/ich-archives/{archive_id}", headers=_headers(user_b)).status_code == 404
    assert client.patch(
        f"/api/v1/ich-archives/{archive_id}",
        headers=_headers(user_b),
        json={"fields": {"project_name": "越权修改"}},
    ).status_code == 404
    listed_b = client.get("/api/v1/ich-archives", headers=_headers(user_b))
    assert listed_b.status_code == 200
    assert all(item["archive_id"] != archive_id for item in listed_b.json()["archives"])


def test_ich_permission_blocks_model_extraction_without_external_call() -> None:
    user = f"ich_permission_{uuid4().hex[:10]}"
    created = client.post(
        "/api/v1/ich-archives",
        headers=_headers(user),
        json={"title": "受限资源", "permissions": {"allow_llm": False}},
    )
    assert created.status_code == 201
    archive_id = created.json()["archive_id"]
    extracted = client.post(f"/api/v1/ich-archives/{archive_id}/extract", headers=_headers(user), json={})
    assert extracted.status_code == 200
    assert extracted.json()["result"]["model_status"] == "blocked_by_permission"


def test_ich_evidence_must_be_locatable_in_owned_source() -> None:
    user = f"ich_evidence_{uuid4().hex[:10]}"
    project = client.post("/api/v1/projects", headers=_headers(user), json={"name": "证据项目"}).json()
    source = client.post(
        f"/api/v1/projects/{project['project_id']}/sources",
        headers=_headers(user),
        files={"file": ("evidence.txt", "真实片段", "text/plain")},
        data={"source_type": "interview", "title": "授权资料"},
    ).json()
    archive = client.post(
        "/api/v1/ich-archives",
        headers=_headers(user),
        json={"title": "证据档案", "project_id": project["project_id"], "source_ids": [source["source_id"]]},
    ).json()
    response = client.post(
        f"/api/v1/ich-archives/{archive['archive_id']}/evidence",
        headers=_headers(user),
        json={"field_name": "description", "source_id": source["source_id"], "quote": "不存在的片段"},
    )
    assert response.status_code == 400
