"""阶段六A：文献论断语义核验。

要钉住的边界：

* 没有全文 → 直接 NO_FULLTEXT，系统不给任何「已证实」结论；
* 有全文 → 定位到具体片段与字符区间，支持程度只描述字面覆盖；
* 人工确认是唯一能产生 verified=True 的路径；
* 模型辅助只在配置允许时可用，且不改变核验状态语义。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import LiteratureRecord, Project, Segment, Source, SourceVersion
from app.core.security import ensure_user
from app.modules.m0_literature import claims as claims_service


FULLTEXT = (
    "麒麟舞在清末传入小金口，最初由宗族组织在春节巡游时表演。\n"
    "二十世纪八十年代以后，随着老艺人相继去世，完整的仪式流程一度中断。\n"
    "近十年当地通过非遗进校园、成立传习所等方式恢复传承，学徒人数逐年增加。\n"
    "调查显示，年轻学徒更看重展演机会与社交认同，而非单纯的经济回报。\n"
)


def _fixture(suffix: str, *, with_fulltext: bool) -> tuple[str, str, str]:
    """返回 (user_id, project_id, record_id)。"""

    with SessionLocal() as db:
        user = ensure_user(db, f"user_claim_{suffix}")
        project = Project(
            project_id=f"prj_claim_{suffix}",
            owner_user_id=user.user_id,
            name="文献论断测试",
            topic="非遗传承",
            status="active",
        )
        db.add(project)
        db.flush()
        version_id = None
        if with_fulltext:
            source = Source(
                source_id=f"src_{suffix}",
                resource_scope="project",
                owner_user_id=user.user_id,
                project_id=project.project_id,
                source_type="literature_fulltext",
                title="麒麟舞研究论文",
            )
            db.add(source)
            db.flush()
            version = SourceVersion(
                source_version_id=f"sv_{suffix}",
                source_id=source.source_id,
                version_number=1,
                file_name="麒麟舞研究.pdf",
                storage_key="storage/麒麟舞研究.pdf",
                content_hash="hash",
                process_status="READY",
            )
            db.add(version)
            db.flush()
            for index, line in enumerate(FULLTEXT.splitlines()):
                db.add(
                    Segment(
                        segment_id=f"seg_{suffix}_{index}",
                        source_version_id=version.source_version_id,
                        ordinal=index,
                        original_text=line,
                    )
                )
            version_id = version.source_version_id
        record = LiteratureRecord(
            record_id=f"lit_{suffix}",
            project_id=project.project_id,
            owner_user_id=user.user_id,
            title="麒麟舞传承机制研究",
            authors_json=["某作者"],
            year=2020,
            verification_level="fulltext_imported" if with_fulltext else "metadata_only",
            fulltext_status="MATCHED" if with_fulltext else "NOT_MATCHED",
            fulltext_source_version_id=version_id,
        )
        db.add(record)
        db.commit()
        return user.user_id, project.project_id, record.record_id


def test_claim_without_fulltext_is_never_marked_verified() -> None:
    suffix = uuid.uuid4().hex[:8]
    user_id, project_id, record_id = _fixture(suffix, with_fulltext=False)
    with SessionLocal() as db:
        payload = claims_service.create_claim(
            db,
            user_id=user_id,
            project_id=project_id,
            claim_text="麒麟舞在清代已传入小金口。",
            record_id=record_id,
        )
        db.commit()
    assert payload["status"] == "NO_FULLTEXT"
    assert payload["verified"] is False
    assert payload["verified_by_system"] is False
    assert payload["snippet"] == ""
    assert "未关联已授权全文" in payload["snippet_locator"]["reason"]


def test_claim_with_fulltext_locates_snippet() -> None:
    suffix = uuid.uuid4().hex[:8]
    user_id, project_id, record_id = _fixture(suffix, with_fulltext=True)
    with SessionLocal() as db:
        payload = claims_service.create_claim(
            db,
            user_id=user_id,
            project_id=project_id,
            claim_text="当地通过非遗进校园和传习所恢复了传承，学徒人数逐年增加。",
            record_id=record_id,
        )
        db.commit()
    assert payload["status"] == "LOCATED"
    assert payload["support_level"] in {"strong", "partial"}
    assert "传习所" in payload["snippet"]
    assert payload["snippet_locator"]["char_start"] >= 0
    assert payload["verified"] is False


def test_unrelated_claim_gets_weak_or_none_support() -> None:
    suffix = uuid.uuid4().hex[:8]
    user_id, project_id, record_id = _fixture(suffix, with_fulltext=True)
    with SessionLocal() as db:
        payload = claims_service.create_claim(
            db,
            user_id=user_id,
            project_id=project_id,
            claim_text="量子纠缠可用于非遗数字化建档的加密传输。",
            record_id=record_id,
        )
        db.commit()
    assert payload["status"] == "LOCATED"
    assert payload["support_level"] in {"none", "weak"}
    assert payload["verified"] is False


def test_no_fulltext_claim_cannot_be_confirmed() -> None:
    suffix = uuid.uuid4().hex[:8]
    user_id, project_id, record_id = _fixture(suffix, with_fulltext=False)
    with SessionLocal() as db:
        payload = claims_service.create_claim(
            db, user_id=user_id, project_id=project_id, claim_text="麒麟舞起源于明代。", record_id=record_id
        )
        db.commit()
        with pytest.raises(claims_service.ClaimError) as exc:
            claims_service.confirm_claim(db, user_id=user_id, claim_id=payload["claim_id"], decision="CONFIRMED")
    assert exc.value.code == "NO_FULLTEXT_CANNOT_CONFIRM"


def test_manual_confirmation_is_the_only_path_to_verified() -> None:
    suffix = uuid.uuid4().hex[:8]
    user_id, project_id, record_id = _fixture(suffix, with_fulltext=True)
    with SessionLocal() as db:
        payload = claims_service.create_claim(
            db,
            user_id=user_id,
            project_id=project_id,
            claim_text="年轻学徒更看重展演机会与社交认同。",
            record_id=record_id,
        )
        db.commit()
        confirmed = claims_service.confirm_claim(
            db, user_id=user_id, claim_id=payload["claim_id"], decision="CONFIRMED", note="已对照原文"
        )
        db.commit()
    assert confirmed["status"] == "MANUALLY_CONFIRMED"
    assert confirmed["verified"] is True
    assert confirmed["verified_by_system"] is False


def test_model_assist_is_blocked_when_model_disabled(monkeypatch) -> None:
    suffix = uuid.uuid4().hex[:8]
    user_id, project_id, record_id = _fixture(suffix, with_fulltext=True)
    monkeypatch.setattr(settings, "external_calls_enabled", False, raising=False)
    with SessionLocal() as db:
        payload = claims_service.create_claim(
            db,
            user_id=user_id,
            project_id=project_id,
            claim_text="二十世纪八十年代以后仪式流程一度中断。",
            record_id=record_id,
        )
        db.commit()
        with pytest.raises(claims_service.ClaimError) as exc:
            import asyncio

            asyncio.run(claims_service.ai_assess_claim(db, user_id=user_id, claim_id=payload["claim_id"]))
    assert exc.value.code == "MODEL_DISABLED"


def test_other_user_cannot_read_claims() -> None:
    suffix = uuid.uuid4().hex[:8]
    user_id, project_id, record_id = _fixture(suffix, with_fulltext=True)
    with SessionLocal() as db:
        with pytest.raises(claims_service.ClaimError):
            claims_service.list_claims(db, user_id="intruder", project_id=project_id)


def test_support_level_thresholds() -> None:
    assert claims_service.support_level(0.9) == "strong"
    assert claims_service.support_level(0.4) == "partial"
    assert claims_service.support_level(0.2) == "weak"
    assert claims_service.support_level(0.0) == "none"
