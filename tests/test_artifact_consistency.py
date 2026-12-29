"""阶段六A：统一成果核验的判定边界。

核验要能证明两件事：对得上的不误报，对不上的不漏报。这里逐条构造：

* 引文真实且原文可定位 → 通过；引文不存在 / 原文找不到 → 报错；
* 报告数值能在 StatResult 找到原值 → 通过；编造数值 → 报错；
* 数据集换过版本 → 报错（旧结果不能代表新数据）；
* 混合结论缺一侧证据 → 报错；
* 设计稿已出新版 → 只是提醒，不阻断。
"""

from __future__ import annotations

import uuid

import pytest

from app.core.database import SessionLocal
from app.core.db_models import (
    AnalysisRun,
    Artifact,
    ArtifactVersion,
    DatasetVersion,
    DesignDocument,
    DesignDocumentVersion,
    Evidence,
    Project,
    Segment,
    Source,
    SourceVersion,
    StatResult,
    ThemeRecord,
    User,
)
from app.core.security import ensure_user
from app.modules.m3_analysis_artifacts import consistency


def _owner(db, suffix: str) -> User:
    return ensure_user(db, f"user_consistency_{suffix}")


def _project(db, user: User, suffix: str) -> Project:
    project = Project(
        project_id=f"prj_cons_{suffix}",
        owner_user_id=user.user_id,
        name="核验项目",
        topic="非遗传承",
        status="active",
    )
    db.add(project)
    db.flush()
    return project


def _artifact(db, project: Project, content: str, *, source_kind: str = "manual", source_ref_id: str | None = None) -> ArtifactVersion:
    artifact = Artifact(
        artifact_id=f"art_{uuid.uuid4().hex[:10]}",
        project_id=project.project_id,
        artifact_type="qualitative_report",
        title="核验样本",
    )
    db.add(artifact)
    db.flush()
    version = ArtifactVersion(
        artifact_version_id=f"av_{uuid.uuid4().hex[:10]}",
        artifact_id=artifact.artifact_id,
        version_number=1,
        content_markdown=content,
        input_versions=[],
        source_kind=source_kind,
        source_ref_id=source_ref_id,
    )
    db.add(version)
    db.flush()
    return version


def _source_with_segment(db, project: Project, user: User, text: str) -> tuple[Source, SourceVersion, Segment]:
    source = Source(
        source_id=f"src_{uuid.uuid4().hex[:10]}",
        resource_scope="project",
        owner_user_id=user.user_id,
        project_id=project.project_id,
        source_type="interview",
        title="访谈录音整理稿",
    )
    db.add(source)
    db.flush()
    version = SourceVersion(
        source_version_id=f"sv_{uuid.uuid4().hex[:10]}",
        source_id=source.source_id,
        version_number=1,
        file_name="访谈.txt",
        storage_key="storage/访谈.txt",
        content_hash="hash",
        process_status="READY",
    )
    db.add(version)
    db.flush()
    segment = Segment(
        segment_id=f"seg_{uuid.uuid4().hex[:10]}",
        source_version_id=version.source_version_id,
        ordinal=0,
        original_text=text,
    )
    db.add(segment)
    db.flush()
    return source, version, segment


def _stat_run(db, project: Project) -> tuple[AnalysisRun, StatResult]:
    source = Source(
        source_id=f"src_{uuid.uuid4().hex[:10]}",
        resource_scope="project",
        owner_user_id=project.owner_user_id,
        project_id=project.project_id,
        source_type="questionnaire",
        title="问卷",
    )
    db.add(source)
    db.flush()
    version = SourceVersion(
        source_version_id=f"sv_{uuid.uuid4().hex[:10]}",
        source_id=source.source_id,
        version_number=1,
        file_name="问卷.csv",
        storage_key="storage/问卷.csv",
        content_hash="hash",
        process_status="READY",
    )
    db.add(version)
    db.flush()
    dataset = DatasetVersion(
        dataset_version_id=f"dv_{uuid.uuid4().hex[:10]}",
        source_version_id=version.source_version_id,
        project_id=project.project_id,
        file_path="storage/问卷.csv",
        data_hash="hash_v1",
    )
    db.add(dataset)
    db.flush()
    run = AnalysisRun(
        analysis_run_id=f"ar_{uuid.uuid4().hex[:10]}",
        project_id=project.project_id,
        analysis_type="statistical",
        input_versions=[dataset.dataset_version_id],
        method="ttest_ind",
        output_json={
            "status": "completed",
            "dataset_version_id": dataset.dataset_version_id,
            "data_hash": "hash_v1",
            "steps": [{"step_id": "t1", "stat_result_id": "sr_placeholder", "status": "completed"}],
        },
        review_status="ACCEPTED",
    )
    db.add(run)
    db.flush()
    stat = StatResult(
        stat_result_id=f"sr_{uuid.uuid4().hex[:10]}",
        dataset_version_id=dataset.dataset_version_id,
        values={"result": {"statistic": -1.86081346749, "p_value": 0.0461, "df": 17.7764735162}},
        effective_n=18,
        method="ttest_ind",
        analysis_run_id=run.analysis_run_id,
    )
    db.add(stat)
    db.flush()
    run.output_json["steps"][0]["stat_result_id"] = stat.stat_result_id
    db.flush()
    return run, stat


def test_evidence_that_can_be_located_passes() -> None:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = _owner(db, suffix)
        project = _project(db, user, suffix)
        source, version, segment = _source_with_segment(db, project, user, "我从十二岁跟着师父学麒麟舞，一直到现在。")
        evidence = Evidence(
            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
            source_version_id=version.source_version_id,
            segment_id=segment.segment_id,
            resource_scope="project",
            locator={"segment_id": segment.segment_id},
            quote="我从十二岁跟着师父学麒麟舞",
            review_status="NOT_REQUIRED",
        )
        db.add(evidence)
        db.flush()
        artifact_version = _artifact(db, project, f"受访者自述入门很早 [{evidence.evidence_id}]。\n")
        report = consistency.verify_artifact_version(db, user_id=user.user_id, version=artifact_version)
        assert report["status"] == "PASSED", report
        assert report["counts"]["evidence"] == 1
        assert report["trusted"] is False


def test_missing_evidence_is_flagged() -> None:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = _owner(db, suffix)
        project = _project(db, user, suffix)
        artifact_version = _artifact(db, project, "受访者说得很清楚 [ev_does_not_exist]。\n")
        report = consistency.verify_artifact_version(db, user_id=user.user_id, version=artifact_version)
        assert report["status"] == "NEEDS_REVIEW"
        assert any(item["code"] == "EVIDENCE_MISSING" for item in report["items"])


def test_quote_that_cannot_be_located_is_flagged() -> None:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = _owner(db, suffix)
        project = _project(db, user, suffix)
        _source, version, segment = _source_with_segment(db, project, user, "访谈原文只谈了收徒标准。")
        evidence = Evidence(
            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
            source_version_id=version.source_version_id,
            segment_id=segment.segment_id,
            resource_scope="project",
            locator={},
            quote="这句话原文里根本没有出现过",
            review_status="NOT_REQUIRED",
        )
        db.add(evidence)
        db.flush()
        artifact_version = _artifact(db, project, f"引文 [{evidence.evidence_id}]。\n")
        report = consistency.verify_artifact_version(db, user_id=user.user_id, version=artifact_version)
        assert any(item["code"] == "EVIDENCE_QUOTE_NOT_LOCATABLE" for item in report["items"]), report


def test_stat_values_must_match_stat_result() -> None:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = _owner(db, suffix)
        project = _project(db, user, suffix)
        run, stat = _stat_run(db, project)
        good = _artifact(
            db,
            project,
            f"两组差异显著（t=-1.86，p=0.046，df=17.78）。\n",
            source_kind="analysis_run",
            source_ref_id=run.analysis_run_id,
        )
        good.input_versions = [run.analysis_run_id, *run.input_versions]
        db.flush()
        report = consistency.verify_artifact_version(db, user_id=user.user_id, version=good)
        assert report["status"] == "PASSED", report
        assert report["counts"]["stat_values"] >= 3

        bad = _artifact(
            db,
            project,
            "两组差异显著（t=-9.99，p=0.046）。\n",
            source_kind="analysis_run",
            source_ref_id=run.analysis_run_id,
        )
        bad.input_versions = [run.analysis_run_id, *run.input_versions]
        db.flush()
        bad_report = consistency.verify_artifact_version(db, user_id=user.user_id, version=bad)
        assert bad_report["status"] == "NEEDS_REVIEW"
        assert any(item["code"] == "STAT_VALUE_UNMATCHED" for item in bad_report["items"])


def test_dataset_change_is_flagged() -> None:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = _owner(db, suffix)
        project = _project(db, user, suffix)
        run, stat = _stat_run(db, project)
        dataset = db.get(DatasetVersion, stat.dataset_version_id)
        dataset.data_hash = "hash_v2"
        db.flush()
        artifact_version = _artifact(
            db,
            project,
            "两组差异显著（t=-1.86）。\n",
            source_kind="analysis_run",
            source_ref_id=run.analysis_run_id,
        )
        artifact_version.input_versions = [run.analysis_run_id, *run.input_versions]
        db.flush()
        report = consistency.verify_artifact_version(db, user_id=user.user_id, version=artifact_version)
        assert any(item["code"] == "DATASET_CHANGED" for item in report["items"]), report


def test_mixed_conclusion_requires_both_sides() -> None:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = _owner(db, suffix)
        project = _project(db, user, suffix)
        run, stat = _stat_run(db, project)
        run.analysis_type = "mixed_methods"
        run.output_json = {
            "qualitative": {"session_id": "cs_missing"},
            "quantitative": {"analysis_run_id": run.analysis_run_id},
            "joint_display": [
                {"joint_key": "入门年龄", "qualitative_refs": [], "quantitative_refs": [stat.stat_result_id], "relation": "互补"},
                {"joint_key": "传承意愿", "qualitative_refs": ["th_x"], "quantitative_refs": [stat.stat_result_id], "relation": "冲突"},
            ],
            "meta_inferences": [{"statement": "只有质性一侧", "qualitative_refs": ["th_x"], "quantitative_refs": []}],
        }
        db.flush()
        artifact_version = _artifact(
            db,
            project,
            "整合结论：入门越早，传承意愿越高。\n",
            source_kind="analysis_run",
            source_ref_id=run.analysis_run_id,
        )
        artifact_version.input_versions = [run.analysis_run_id, *run.input_versions]
        db.flush()
        report = consistency.verify_artifact_version(db, user_id=user.user_id, version=artifact_version)
        codes = {item["code"] for item in report["items"]}
        assert "MIXED_SIDE_MISSING" in codes
        assert "MIXED_META_ONE_SIDED" in codes
        assert "MIXED_THEME_MISSING" in codes


def test_stale_design_version_is_a_warning_not_a_block() -> None:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = _owner(db, suffix)
        project = _project(db, user, suffix)
        document = DesignDocument(
            document_id=f"dsd_{uuid.uuid4().hex}",
            project_id=project.project_id,
            owner_user_id=user.user_id,
            design_type="interview",
            title="访谈提纲",
            current_version=2,
            status="edited",
            review_status="PENDING",
        )
        db.add(document)
        db.flush()
        archived = DesignDocumentVersion(
            version_id=f"ddv_{uuid.uuid4().hex}",
            document_id=document.document_id,
            version_number=1,
            markdown="# 提纲\n",
            change_source="generated",
        )
        db.add(archived)
        db.flush()
        artifact_version = _artifact(
            db, project, "# 访谈提纲\n\n1. 入门时间？\n", source_kind="design_document", source_ref_id=document.document_id
        )
        artifact_version.input_versions = [document.document_id, archived.version_id]
        db.flush()
        report = consistency.verify_artifact_version(db, user_id=user.user_id, version=artifact_version)
        assert report["status"] == "PASSED"
        assert any(item["code"] == "DESIGN_VERSION_STALE" for item in report["items"])


def test_empty_content_is_an_error() -> None:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = _owner(db, suffix)
        project = _project(db, user, suffix)
        artifact_version = _artifact(db, project, "   ")
        report = consistency.verify_artifact_version(db, user_id=user.user_id, version=artifact_version)
        assert report["status"] == "NEEDS_REVIEW"
        assert any(item["code"] == "EMPTY_CONTENT" for item in report["items"])


def test_other_user_cannot_verify() -> None:
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = _owner(db, suffix)
        project = _project(db, user, suffix)
        artifact_version = _artifact(db, project, "正文")
        with pytest.raises(PermissionError):
            consistency.verify_artifact_version(db, user_id="someone_else", version=artifact_version)
