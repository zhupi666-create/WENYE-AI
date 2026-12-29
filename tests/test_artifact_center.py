"""阶段六A：成果中心的统一管理、版本、审核与导出。

六类成果都要能进同一条链：从设计稿或分析运行生成快照 → 人工编辑出新版本 →
系统核验 → 人工审核 → 导出。这里用真实 HTTP 接口验证，不绕过权限。
"""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.db_models import Artifact, ArtifactVersion, DesignDocument, DesignDocumentVersion


def _project(api_client, suffix: str) -> tuple[str, dict[str, str]]:
    headers = {"X-User-Id": f"user_center_{suffix}"}
    created = api_client.post(
        "/api/v1/projects", json={"name": "成果中心测试", "topic": "非遗传承"}, headers=headers
    )
    assert created.status_code == 201, created.text
    return created.json()["project_id"], headers


def _design_document(project_id: str, user_id: str, *, design_type: str = "interview", title: str = "访谈提纲") -> str:
    with SessionLocal() as db:
        document = DesignDocument(
            document_id=f"dsd_{uuid.uuid4().hex}",
            project_id=project_id,
            owner_user_id=user_id,
            design_type=design_type,
            title=title,
            current_version=1,
            status="generated",
            review_status="PENDING",
            content_json={"sections": []},
            markdown="# 访谈提纲\n\n1. 您从什么时候开始学这门手艺？\n2. 收徒时最看重什么？\n",
        )
        db.add(document)
        db.flush()
        db.add(
            DesignDocumentVersion(
                version_id=f"ddv_{uuid.uuid4().hex}",
                document_id=document.document_id,
                version_number=1,
                content_json={"sections": []},
                markdown=document.markdown,
                change_source="generated",
                review_status="PENDING",
                created_by=user_id,
            )
        )
        db.commit()
        return document.document_id


def _design_document_id(document_id: str) -> str:
    return document_id


def test_center_lists_six_kinds_even_when_empty(api_client) -> None:
    project_id, headers = _project(api_client, uuid.uuid4().hex[:8])
    response = api_client.get(f"/api/v1/projects/{project_id}/artifact-center", headers=headers)
    assert response.status_code == 200, response.text
    kinds = {item["artifact_type"] for item in response.json()["kinds"]}
    assert kinds == {
        "research_design",
        "interview_guide",
        "survey_questionnaire",
        "qualitative_report",
        "quantitative_report",
        "mixed_methods_report",
    }


def test_create_artifact_from_design_then_revise_and_review(api_client) -> None:
    suffix = uuid.uuid4().hex[:8]
    project_id, headers = _project(api_client, suffix)
    user_id = headers["X-User-Id"]
    document_id = _design_document(project_id, user_id)

    created = api_client.post(
        f"/api/v1/projects/{project_id}/artifact-center/from-design/{document_id}", headers=headers
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["artifact_type"] == "interview_guide"
    version_id = body["artifact_version_id"]

    detail = api_client.get(f"/api/v1/artifact-versions/{version_id}", headers=headers)
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["source_kind"] == "design_document"
    assert payload["source_ref_id"] == document_id
    assert "访谈提纲" in payload["content_markdown"]
    assert payload["content_hash"]

    # 同一份设计稿重复生成，内容没变就不新增版本——否则版本号会被无意义地刷高。
    again = api_client.post(
        f"/api/v1/projects/{project_id}/artifact-center/from-design/{document_id}", headers=headers
    )
    assert again.status_code == 201
    assert again.json()["version_number"] == 1

    revised = api_client.post(
        f"/api/v1/artifact-versions/{version_id}/revisions",
        json={"content_markdown": payload["content_markdown"] + "\n3. 补充：传承中最大的困难是什么？\n", "note": "补一问"},
        headers=headers,
    )
    assert revised.status_code == 201, revised.text
    assert revised.json()["version_number"] == 2

    # 未审核不得正式导出。
    blocked = api_client.get(f"/api/v1/artifact-versions/{revised.json()['artifact_version_id']}/export?fmt=md", headers=headers)
    assert blocked.status_code == 409

    reviewed = api_client.post(
        f"/api/v1/artifact-versions/{revised.json()['artifact_version_id']}/review",
        json={"decision": "APPROVED", "note": "内容可对外"},
        headers=headers,
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["review_status"] == "APPROVED"
    assert reviewed.json()["reviewed_by"] == user_id

    exported = api_client.get(f"/api/v1/artifact-versions/{revised.json()['artifact_version_id']}/export?fmt=md", headers=headers)
    assert exported.status_code == 200
    assert "最大的困难" in exported.text


def test_review_rejects_unknown_decision(api_client) -> None:
    suffix = uuid.uuid4().hex[:8]
    project_id, headers = _project(api_client, suffix)
    document_id = _design_document(project_id, headers["X-User-Id"])
    created = api_client.post(
        f"/api/v1/projects/{project_id}/artifact-center/from-design/{document_id}", headers=headers
    ).json()
    response = api_client.post(
        f"/api/v1/artifact-versions/{created['artifact_version_id']}/review",
        json={"decision": "PASSED", "note": ""},
        headers=headers,
    )
    assert response.status_code == 422


def test_other_user_cannot_read_or_review_artifact(api_client) -> None:
    suffix = uuid.uuid4().hex[:8]
    project_id, headers = _project(api_client, suffix)
    document_id = _design_document(project_id, headers["X-User-Id"])
    created = api_client.post(
        f"/api/v1/projects/{project_id}/artifact-center/from-design/{document_id}", headers=headers
    ).json()
    outsider = {"X-User-Id": f"user_outsider_{suffix}"}

    assert api_client.get(f"/api/v1/projects/{project_id}/artifact-center", headers=outsider).status_code == 404
    assert api_client.get(f"/api/v1/artifact-versions/{created['artifact_version_id']}", headers=outsider).status_code == 404
    review = api_client.post(
        f"/api/v1/artifact-versions/{created['artifact_version_id']}/review",
        json={"decision": "APPROVED", "note": ""},
        headers=outsider,
    )
    assert review.status_code == 404
    revise = api_client.post(
        f"/api/v1/artifact-versions/{created['artifact_version_id']}/revisions",
        json={"content_markdown": "被篡改的正文", "note": ""},
        headers=outsider,
    )
    assert revise.status_code == 404

    with SessionLocal() as db:
        version = db.get(ArtifactVersion, created["artifact_version_id"])
        assert version.review_status == "PENDING"
        assert "被篡改" not in version.content_markdown


def test_center_counts_versions(api_client) -> None:
    suffix = uuid.uuid4().hex[:8]
    project_id, headers = _project(api_client, suffix)
    document_id = _design_document(project_id, headers["X-User-Id"])
    created = api_client.post(
        f"/api/v1/projects/{project_id}/artifact-center/from-design/{document_id}", headers=headers
    ).json()
    api_client.post(
        f"/api/v1/artifact-versions/{created['artifact_version_id']}/revisions",
        json={"content_markdown": "# 改写版\n\n只有一句。\n", "note": "改写"},
        headers=headers,
    )
    center = api_client.get(f"/api/v1/projects/{project_id}/artifact-center", headers=headers).json()
    interviews = next(item for item in center["kinds"] if item["artifact_type"] == "interview_guide")
    assert interviews["artifacts"][0]["version_count"] == 2
    assert center["summary"]["artifact_count"] == 1
