"""阶段六A：统一成果中心。

阶段五之前，成果分散在三个地方：

* 研究设计 / 访谈提纲 / 问卷是 ``DesignDocument``，只能在工作台里看；
* 质性、定量、混合方法的报告各自从对应工作台导出，不进入成果列表；
* ``Artifact`` 只承接「分析报告」一种来源。

这里把六类成果收敛到同一套 **成果（Artifact）→ 版本（ArtifactVersion）→
审核（人工）→ 导出** 的链条上。三个原则：

1. **不复制内容做第二份真相**：设计稿仍以 ``DesignDocumentVersion`` 为准，
   分析结论仍以 ``AnalysisRun`` / ``StatResult`` 为准，成果版本只是它们的
   可审核快照，并通过 ``source_kind`` / ``source_ref_id`` 指回原处。
2. **版本不可变**：任何编辑都新建一版，旧版保留，``content_hash`` 固定指纹，
   便于回答「这段文字是什么时候、从哪版改出来的」。
3. **审核与核验分开**：``verification_status`` 是系统能查出来的东西（数值、
   引文、版本对不对得上），``review_status`` 是研究者签字，二者互不替代。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import (
    AnalysisRun,
    Artifact,
    ArtifactVersion,
    DesignDocument,
    DesignDocumentVersion,
    Project,
)

# 六类成果：类型 → (中文名, 来源类型, 来源子类型)
ARTIFACT_KINDS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "research_design": ("研究设计方案", "design_document", ("research",)),
    "interview_guide": ("访谈提纲", "design_document", ("interview",)),
    "survey_questionnaire": ("调查问卷", "design_document", ("survey",)),
    "qualitative_report": ("质性分析报告", "analysis_run", ("qualitative",)),
    "quantitative_report": ("定量分析报告", "analysis_run", ("statistical", "quantitative")),
    "mixed_methods_report": ("混合方法研究报告", "analysis_run", ("mixed_methods", "multi_source")),
}

REVIEW_DECISIONS = {"APPROVED", "NEEDS_REVISION"}


class ArtifactCenterError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def artifact_label(artifact_type: str) -> str:
    return ARTIFACT_KINDS.get(artifact_type, (artifact_type, "", ()))[0]


def content_digest(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _owned_project(db: Session, project_id: str, user_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise ArtifactCenterError("PROJECT_FORBIDDEN", "项目不存在或无权访问", 404)
    return project


def _owned_artifact(db: Session, artifact_id: str, user_id: str) -> tuple[Artifact, Project]:
    artifact = db.get(Artifact, artifact_id)
    if artifact is None:
        raise ArtifactCenterError("ARTIFACT_NOT_FOUND", "成果不存在", 404)
    project = _owned_project(db, artifact.project_id, user_id)
    return artifact, project


def _latest_version(db: Session, artifact_id: str) -> ArtifactVersion | None:
    return db.scalar(
        select(ArtifactVersion)
        .where(ArtifactVersion.artifact_id == artifact_id)
        .order_by(ArtifactVersion.version_number.desc())
    )


def _version_payload(version: ArtifactVersion, *, include_content: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "artifact_version_id": version.artifact_version_id,
        "version_number": version.version_number,
        "verification_status": version.verification_status,
        "review_status": version.review_status,
        "source_kind": version.source_kind,
        "source_ref_id": version.source_ref_id,
        "content_hash": version.content_hash,
        "reviewed_by": version.reviewed_by,
        "reviewed_at": version.reviewed_at,
        "review_note": version.review_note,
        "verification": version.verification_json or {},
        "created_at": version.created_at,
    }
    if include_content:
        payload["content_markdown"] = version.content_markdown
    return payload


def _artifact_payload(db: Session, artifact: Artifact, *, include_content: bool = False) -> dict[str, Any]:
    versions = db.scalars(
        select(ArtifactVersion)
        .where(ArtifactVersion.artifact_id == artifact.artifact_id)
        .order_by(ArtifactVersion.version_number.desc())
    ).all()
    latest = versions[0] if versions else None
    return {
        "artifact_id": artifact.artifact_id,
        "project_id": artifact.project_id,
        "artifact_type": artifact.artifact_type,
        "artifact_label": artifact_label(artifact.artifact_type),
        "title": artifact.title,
        "created_at": artifact.created_at,
        "version_count": len(versions),
        "latest": _version_payload(latest, include_content=include_content) if latest else None,
        "versions": [_version_payload(item, include_content=False) for item in versions],
    }


def list_center(db: Session, *, user_id: str, project_id: str) -> dict[str, Any]:
    """按六类成果列出「已有成果」与「可转为成果的来源」。"""

    _owned_project(db, project_id, user_id)
    artifacts = db.scalars(
        select(Artifact).where(Artifact.project_id == project_id).order_by(Artifact.created_at.desc())
    ).all()
    linked_designs = {
        version.source_ref_id
        for version in db.scalars(
            select(ArtifactVersion).where(ArtifactVersion.source_kind == "design_document")
        ).all()
        if version.source_ref_id
    }
    linked_runs = {
        version.source_ref_id
        for version in db.scalars(
            select(ArtifactVersion).where(ArtifactVersion.source_kind == "analysis_run")
        ).all()
        if version.source_ref_id
    }
    documents = db.scalars(
        select(DesignDocument).where(DesignDocument.project_id == project_id).order_by(DesignDocument.updated_at.desc())
    ).all()
    runs = db.scalars(
        select(AnalysisRun).where(AnalysisRun.project_id == project_id).order_by(AnalysisRun.created_at.desc())
    ).all()

    sections: list[dict[str, Any]] = []
    for artifact_type, (label, source_kind, subtypes) in ARTIFACT_KINDS.items():
        items = [_artifact_payload(db, row) for row in artifacts if row.artifact_type == artifact_type]
        if source_kind == "design_document":
            sources = [
                {
                    "source_kind": "design_document",
                    "source_ref_id": doc.document_id,
                    "title": doc.title or label,
                    "status": doc.status,
                    "review_status": doc.review_status,
                    "version_number": doc.current_version,
                    "created_at": doc.updated_at,
                    "already_linked": doc.document_id in linked_designs,
                }
                for doc in documents
                if doc.design_type in subtypes and doc.current_version > 0
            ]
        else:
            sources = [
                {
                    "source_kind": "analysis_run",
                    "source_ref_id": run.analysis_run_id,
                    "title": (run.output_json or {}).get("name") or f"{label} · {run.created_at:%Y-%m-%d %H:%M}",
                    "status": (run.output_json or {}).get("status") or "completed",
                    "review_status": run.review_status,
                    "created_at": run.created_at,
                    "already_linked": run.analysis_run_id in linked_runs,
                }
                for run in runs
                if run.analysis_type in subtypes
            ]
        sections.append({"artifact_type": artifact_type, "label": label, "artifacts": items, "sources": sources})

    return {
        "project_id": project_id,
        "kinds": sections,
        "summary": {
            "artifact_count": len(artifacts),
            "version_count": sum(item["version_count"] for section in sections for item in section["artifacts"]),
            "pending_review": sum(
                1
                for section in sections
                for item in section["artifacts"]
                if (item["latest"] or {}).get("review_status") == "PENDING"
            ),
            "needs_verification": sum(
                1
                for section in sections
                for item in section["artifacts"]
                if (item["latest"] or {}).get("verification_status") == "NEEDS_REVIEW"
            ),
        },
    }


# ---------------------------------------------------------------- 从来源生成


def _render_design(document: DesignDocument, version: DesignDocumentVersion) -> str:
    body = (version.markdown or "").strip()
    header = [
        f"# {document.title or artifact_label('research_design')}",
        "",
        f"> 来源：设计稿 `{document.document_id}` 第 {version.version_number} 版（{version.change_source}）",
        f"> 设计稿审核状态：{version.review_status}｜本快照需研究者单独审核后才可对外",
        "",
    ]
    return "\n".join(header) + (body if body else "（该版本正文为空）") + "\n"


def _render_run(db: Session, project: Project, run: AnalysisRun) -> str:
    if run.analysis_type == "statistical":
        from app.modules.statistics import service as stat_service

        content, _ = stat_service.export_markdown(db, user_id=project.owner_user_id, run_id=run.analysis_run_id, draft=True)
        return content
    if run.analysis_type == "mixed_methods":
        from app.modules.statistics import mixed as mixed_service

        content, _ = mixed_service.export_markdown(db, user_id=project.owner_user_id, run_id=run.analysis_run_id, draft=True)
        return content
    from .report import render_analysis

    return render_analysis(run)


def _new_version(
    db: Session,
    *,
    artifact: Artifact,
    user_id: str,
    content: str,
    source_kind: str,
    source_ref_id: str | None,
    input_versions: list[str],
    change_source: str,
    change_note: str = "",
) -> ArtifactVersion:
    previous = _latest_version(db, artifact.artifact_id)
    version = ArtifactVersion(
        artifact_version_id=f"av_{uuid4().hex[:12]}",
        artifact_id=artifact.artifact_id,
        version_number=(previous.version_number + 1) if previous else 1,
        content_markdown=content,
        input_versions=input_versions,
        verification_status="NOT_CHECKED",
        review_status="PENDING",
        source_kind=source_kind,
        source_ref_id=source_ref_id,
        content_hash=content_digest(content),
        verification_json={"change_source": change_source, "change_note": change_note},
    )
    db.add(version)
    db.flush()
    return version


def create_from_design(
    db: Session, *, user_id: str, project_id: str, document_id: str, title: str | None = None
) -> tuple[Artifact, ArtifactVersion]:
    _owned_project(db, project_id, user_id)
    document = db.get(DesignDocument, document_id)
    if document is None or document.project_id != project_id:
        raise ArtifactCenterError("DESIGN_NOT_FOUND", "设计稿不存在或不属于该项目", 404)
    kind = next(
        (key for key, (_, source_kind, subtypes) in ARTIFACT_KINDS.items() if source_kind == "design_document" and document.design_type in subtypes),
        None,
    )
    if kind is None:
        raise ArtifactCenterError("DESIGN_TYPE_UNSUPPORTED", f"设计类型 {document.design_type} 不能转为成果", 400)
    version = db.scalar(
        select(DesignDocumentVersion)
        .where(DesignDocumentVersion.document_id == document_id)
        .order_by(DesignDocumentVersion.version_number.desc())
    )
    if version is None:
        raise ArtifactCenterError("DESIGN_VERSION_MISSING", "该设计稿还没有可归档的版本", 409)
    content = _render_design(document, version)

    artifact = db.scalar(
        select(Artifact).where(Artifact.project_id == project_id, Artifact.artifact_type == kind, Artifact.title == (title or document.title or artifact_label(kind)))
    )
    if artifact is None:
        artifact = Artifact(
            artifact_id=f"art_{uuid4().hex[:12]}",
            project_id=project_id,
            artifact_type=kind,
            title=title or document.title or artifact_label(kind),
        )
        db.add(artifact)
        db.flush()

    latest = _latest_version(db, artifact.artifact_id)
    if latest is not None and latest.content_hash == content_digest(content):
        return artifact, latest
    version_row = _new_version(
        db,
        artifact=artifact,
        user_id=user_id,
        content=content,
        source_kind="design_document",
        source_ref_id=document_id,
        input_versions=[document_id, version.version_id],
        change_source="generated",
        change_note=f"来自设计稿第 {version.version_number} 版",
    )
    return artifact, version_row


def create_from_analysis(
    db: Session, *, user_id: str, project_id: str, run_id: str, title: str | None = None
) -> tuple[Artifact, ArtifactVersion]:
    project = _owned_project(db, project_id, user_id)
    run = db.get(AnalysisRun, run_id)
    if run is None or run.project_id != project_id:
        raise ArtifactCenterError("ANALYSIS_NOT_FOUND", "分析运行不存在或不属于该项目", 404)
    if run.analysis_type == "qualitative" and run.output_json.get("needs_integration"):
        raise ArtifactCenterError("REINTEGRATION_REQUIRED", "编码已撤回，请重新整合后生成成果。", 409)
    kind = next(
        (key for key, (_, source_kind, subtypes) in ARTIFACT_KINDS.items() if source_kind == "analysis_run" and run.analysis_type in subtypes),
        None,
    )
    if kind is None:
        raise ArtifactCenterError("ANALYSIS_TYPE_UNSUPPORTED", f"分析类型 {run.analysis_type} 不能转为成果", 400)
    content = _render_run(db, project, run)
    artifact = db.scalar(
        select(Artifact).where(Artifact.project_id == project_id, Artifact.artifact_type == kind, Artifact.title == (title or artifact_label(kind)))
    )
    if artifact is None:
        artifact = Artifact(
            artifact_id=f"art_{uuid4().hex[:12]}",
            project_id=project_id,
            artifact_type=kind,
            title=title or f"{artifact_label(kind)} · {project.name}",
        )
        db.add(artifact)
        db.flush()
    inputs = [run.analysis_run_id, *[str(item) for item in (run.input_versions or [])]]
    version_row = _new_version(
        db,
        artifact=artifact,
        user_id=user_id,
        content=content,
        source_kind="analysis_run",
        source_ref_id=run.analysis_run_id,
        input_versions=inputs,
        change_source="generated",
        change_note=f"来自分析运行 {run.analysis_run_id}",
    )
    return artifact, version_row


def revise_version(
    db: Session, *, user_id: str, artifact_id: str, content: str, note: str = ""
) -> ArtifactVersion:
    artifact, _ = _owned_artifact(db, artifact_id, user_id)
    if not content.strip():
        raise ArtifactCenterError("EMPTY_CONTENT", "正文不能为空", 400)
    latest = _latest_version(db, artifact.artifact_id)
    version = _new_version(
        db,
        artifact=artifact,
        user_id=user_id,
        content=content,
        source_kind=latest.source_kind if latest else "manual",
        source_ref_id=latest.source_ref_id if latest else None,
        input_versions=list(latest.input_versions or []) if latest else [],
        change_source="manual_edit",
        change_note=note or "人工修改",
    )
    return version


def review_version(
    db: Session, *, user_id: str, version_id: str, decision: str, note: str = ""
) -> ArtifactVersion:
    if decision not in REVIEW_DECISIONS:
        raise ArtifactCenterError("INVALID_DECISION", "审核结论只能是 APPROVED 或 NEEDS_REVISION", 400)
    version = db.get(ArtifactVersion, version_id)
    if version is None:
        raise ArtifactCenterError("VERSION_NOT_FOUND", "成果版本不存在", 404)
    artifact, _ = _owned_artifact(db, version.artifact_id, user_id)
    version.review_status = decision
    version.reviewed_by = user_id
    version.reviewed_at = datetime.utcnow()
    version.review_note = note
    db.flush()
    return version


def get_version(db: Session, *, user_id: str, version_id: str, include_content: bool = True) -> dict[str, Any]:
    version = db.get(ArtifactVersion, version_id)
    if version is None:
        raise ArtifactCenterError("VERSION_NOT_FOUND", "成果版本不存在", 404)
    artifact, _ = _owned_artifact(db, version.artifact_id, user_id)
    payload = _version_payload(version, include_content=include_content)
    if include_content and version.source_kind == "analysis_run":
        from .service import artifact_content_for_user

        payload["content_markdown"] = artifact_content_for_user(db, version)
    payload["artifact"] = {
        "artifact_id": artifact.artifact_id,
        "artifact_type": artifact.artifact_type,
        "artifact_label": artifact_label(artifact.artifact_type),
        "title": artifact.title,
    }
    return payload


def summarize_sources(db: Session, *, user_id: str, project_id: str) -> dict[str, Any]:
    """供联调与验收使用：六类成果各自有多少可用来源。"""

    center = list_center(db, user_id=user_id, project_id=project_id)
    return {
        "project_id": project_id,
        "counts": {
            section["artifact_type"]: {"artifacts": len(section["artifacts"]), "sources": len(section["sources"])}
            for section in center["kinds"]
        },
        "summary": center["summary"],
    }


def check_mixed_export(db: Session, version: ArtifactVersion, artifact: Artifact) -> None:
    if artifact.artifact_type != "mixed_methods_report" or version.source_kind != "analysis_run":
        return
    run = db.get(AnalysisRun, version.source_ref_id)
    if not run or run.project_id != artifact.project_id:
        raise ArtifactCenterError("ANALYSIS_NOT_FOUND", "综合分析来源已失效，无法核对展示许可。", 409)
    if run.analysis_type == "mixed_methods":
        from app.modules.statistics.mixed import MixedError
        from app.modules.statistics.mixed_chat import check_export
        try:
            check_export(db, run)
        except MixedError as exc:
            raise ArtifactCenterError(exc.code, exc.message, exc.status_code) from exc


def export_version(db: Session, *, user_id: str, version_id: str, fmt: str) -> tuple[bytes, str, str]:
    from app.modules.m3_analysis_artifacts import service as legacy

    version = db.get(ArtifactVersion, version_id)
    if version is None:
        raise ArtifactCenterError("VERSION_NOT_FOUND", "成果版本不存在", 404)
    artifact, project = _owned_artifact(db, version.artifact_id, user_id)
    if fmt not in {"md", "docx", "xlsx"}:
        raise ArtifactCenterError("FORMAT_UNSUPPORTED", "只支持 md / docx / xlsx", 400)
    from .report import public_copy

    check_mixed_export(db, version, artifact)
    content = public_copy(legacy.artifact_content_for_user(db, version))
    if fmt == "md":
        body = content.encode("utf-8")
        suffix = "md"
    elif fmt == "docx":
        path = legacy.export_docx(version, content)
        body = open(path, "rb").read()
        suffix = "docx"
    else:
        path = legacy.export_xlsx(version, content)
        body = open(path, "rb").read()
        suffix = "xlsx"
    db.flush()
    return body, f"{artifact.title}_{version.version_number}.{suffix}", fmt


def version_digest_map(db: Session, artifact_id: str) -> dict[int, str]:
    rows = db.scalars(select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id)).all()
    return {row.version_number: row.content_hash for row in rows}


def debug_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)[:500]
