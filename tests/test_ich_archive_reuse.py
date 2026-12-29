"""阶段六A：非遗建档复用统一资料链。

建档不许再上传一次，也不许在客户端自己声明权限。这里验证：

* 候选清单直接读项目的来源、媒体派生物与转写稿；
* 建档权限继承 SourcePolicy，未授权资料拒绝建档；
* 字段值能在原文逐字找到才登记可定位证据，找不到就不假装有据；
* 媒体上下文给的是统一媒体库的流地址，不是另一份副本。
"""

from __future__ import annotations

import uuid

import pytest

from app.core.database import SessionLocal
from app.core.db_models import (
    ICHArchive,
    ICHFieldEvidence,
    MediaAsset,
    Project,
    Segment,
    Source,
    SourcePolicy,
    SourceVersion,
    Transcript,
)
from app.core.security import ensure_user
from app.services.ich_archive import service as ich_service


SOURCE_TEXT = "受访者：我十六岁开始跟师父学麒麟舞，每年春节都参加巡游，现在带了七个徒弟。"


def _fixture(suffix: str, *, consent: str = "granted", allow_cloud: bool = False) -> dict[str, str]:
    with SessionLocal() as db:
        user = ensure_user(db, f"user_ich_{suffix}")
        project = Project(
            project_id=f"prj_ich_{suffix}",
            owner_user_id=user.user_id,
            name="小金口麒麟舞",
            topic="非遗传承",
            status="active",
        )
        db.add(project)
        db.flush()
        source = Source(
            source_id=f"src_{suffix}",
            resource_scope="project",
            owner_user_id=user.user_id,
            project_id=project.project_id,
            source_type="interview",
            title="传承人口述",
        )
        db.add(source)
        db.flush()
        version = SourceVersion(
            source_version_id=f"sv_{suffix}",
            source_id=source.source_id,
            version_number=1,
            file_name="传承人口述.txt",
            storage_key="storage/传承人口述.txt",
            content_hash="hash",
            process_status="READY",
        )
        db.add(version)
        db.flush()
        db.add(
            Segment(
                segment_id=f"seg_{suffix}",
                source_version_id=version.source_version_id,
                ordinal=0,
                original_text=SOURCE_TEXT,
            )
        )
        db.add(
            SourcePolicy(
                policy_id=f"pol_{suffix}",
                source_id=source.source_id,
                consent_status=consent,
                allow_cloud=allow_cloud,
                allow_llm=False,
                allow_display=True,
                sensitivity="normal",
            )
        )
        db.add(
            Transcript(
                transcript_id=f"tr_{suffix}",
                project_id=project.project_id,
                source_version_id=version.source_version_id,
                transcript_kind="asr_raw",
                version_number=1,
                segment_count=1,
                char_count=len(SOURCE_TEXT),
                review_status="APPROVED",
                created_by=user.user_id,
            )
        )
        db.add(
            MediaAsset(
                media_asset_id=f"ma_{suffix}",
                project_id=project.project_id,
                source_version_id=version.source_version_id,
                asset_kind="thumbnail",
                storage_key="storage/thumb.jpg",
                mime_type="image/jpeg",
                size_bytes=1024,
            )
        )
        db.commit()
        return {
            "user_id": user.user_id,
            "project_id": project.project_id,
            "source_id": source.source_id,
            "version_id": version.source_version_id,
        }


def test_candidates_expose_media_and_transcript() -> None:
    suffix = uuid.uuid4().hex[:8]
    fixture = _fixture(suffix)
    with SessionLocal() as db:
        rows = ich_service.source_candidates(db, user_id=fixture["user_id"], project_id=fixture["project_id"])
    assert len(rows) == 1
    row = rows[0]
    assert row["has_thumbnail"] is True
    assert row["transcript"]["review_status"] == "APPROVED"
    assert row["policy"]["allow_cloud"] is False
    assert row["already_archived"] is False


def test_create_archive_inherits_policy_and_links_locatable_evidence() -> None:
    suffix = uuid.uuid4().hex[:8]
    fixture = _fixture(suffix)
    with SessionLocal() as db:
        archive = ich_service.create_draft_from_source(
            db,
            user_id=fixture["user_id"],
            project_id=fixture["project_id"],
            source_id=fixture["source_id"],
            title="小金口麒麟舞传承人口述建档",
            category_l1="03",
            fields={"brief_intro": "我十六岁开始跟师父学麒麟舞", "inheritor_story": "这段原文里没有的话"},
        )
        db.commit()
        evidence = db.query(ICHFieldEvidence).filter(ICHFieldEvidence.archive_id == archive.archive_id).all()
        assert archive.permissions_json["allow_cloud"] is False
        assert archive.permissions_json["allow_llm"] is False
        assert archive.source_ids == [fixture["source_id"]]
        # 只在原文确实含有该字段值时才登记证据，不制造「看起来有据」的假象。
        assert [item.field_name for item in evidence] == ["brief_intro"]
        assert evidence[0].locatable is True


def test_unauthorized_source_cannot_be_archived() -> None:
    suffix = uuid.uuid4().hex[:8]
    fixture = _fixture(suffix, consent="withdrawn")
    with SessionLocal() as db:
        with pytest.raises(PermissionError):
            ich_service.create_draft_from_source(
                db,
                user_id=fixture["user_id"],
                project_id=fixture["project_id"],
                source_id=fixture["source_id"],
                title="不应建档",
            )


def test_other_user_cannot_reuse_source() -> None:
    suffix = uuid.uuid4().hex[:8]
    fixture = _fixture(suffix)
    with SessionLocal() as db:
        with pytest.raises(PermissionError):
            ich_service.create_draft_from_source(
                db,
                user_id="intruder",
                project_id=fixture["project_id"],
                source_id=fixture["source_id"],
                title="越权建档",
            )


def test_media_context_points_to_shared_media_library() -> None:
    suffix = uuid.uuid4().hex[:8]
    fixture = _fixture(suffix)
    with SessionLocal() as db:
        archive = ich_service.create_draft_from_source(
            db,
            user_id=fixture["user_id"],
            project_id=fixture["project_id"],
            source_id=fixture["source_id"],
            title="媒体上下文测试",
        )
        db.commit()
        context = ich_service.archive_media_context(db, archive=archive, user_id=fixture["user_id"])
    assert context["sources"][0]["stream_url"].endswith(fixture["version_id"] + "/media")
    assert context["sources"][0]["media_assets"][0]["asset_kind"] == "thumbnail"
    assert context["sources"][0]["transcript"]["segment_count"] == 1
    # 建档不复制媒体：库里只有一条 MediaAsset 记录。
    with SessionLocal() as db:
        assert db.query(MediaAsset).filter(MediaAsset.source_version_id == fixture["version_id"]).count() == 1
