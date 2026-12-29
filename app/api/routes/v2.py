import hashlib
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.runtime import AgentRuntime
from app.modules.qualitative_coding import conversation
from app.core.database import get_db
from app.core.config import settings
from app.core.db_models import AnalysisRun, Artifact, ArtifactVersion, DatasetVersion, Evidence, KnowledgeEntry, KnowledgeResource, Project, Segment, Source, SourceVersion, Task
from app.core.security import ensure_user, get_user_id
from app.modules.m1_research_design.service import (
    ResearchDesignError,
    design_payload,
    design_research,
    get_or_create_design,
    handle_design_turn,
    mark_artifact_saved,
    update_plan,
)
from app.modules.m2_data_processing.service import attach_data_dictionary, create_source_version, parse_data_dictionary, process_source_version
from app.modules.m3_analysis_artifacts.service import artifact_content_for_user, create_analysis, create_artifact, dataset_preview, export_docx, export_markdown, export_xlsx, generate_artifact_version, resolve_source_version_ids, verify_artifact
from app.modules.m4_case_library.service import get_case, list_cases
from app.modules.m4_case_library.public_materials import get_public_material, public_materials_summary
from app.modules.s0_shared.service import (
    create_chat_session,
    create_project,
    ensure_case_collection,
    get_chat_session,
    get_owned_project,
    list_chat_history,
    project_source_count,
    save_chat_message,
)
from app.schemas.v2 import (
    AgentResult,
    AnalysisCreateRequest,
    AnalysisResponse,
    AnalysisUpdateRequest,
    ArtifactCreateRequest,
    ArtifactResponse,
    ArtifactVersionResponse,
    ArtifactUpdateRequest,
    ArtifactGenerateRequest,
    CaseResponse,
    ChatMessageRequest,
    ChatMessageResponse,
    ChatSessionCreateRequest,
    ChatSessionResponse,
    ProjectCreateRequest,
    ProjectResponse,
    ProjectUpdateRequest,
    ResearchDesignMessageRequest,
    ResearchDesignUpdateRequest,
    ResourceScope,
    SourceCreateRequest,
    SourceResponse,
    SourceVersionResponse,
    StatQueryRequest,
    StatResultResponse,
    TaskDetailResponse,
    TaskResponse,
)
from app.tasks.dispatcher import create_task_record, dispatch_local
from app.tasks.heavy import execute_heavy_task
from app.tools.statistics import run_stat_query
from app.knowledge.service import (
    _public_filter,
    knowledge_entry_payload,
    list_knowledge_resources,
    search_case_entries,
    search_dialect_terms,
    search_parallel_corpus,
    search_terminology,
    terminology_domains,
)
from app.services.quota import check_storage, record_tokens, reserve_quota


router = APIRouter(prefix="/api/v1", tags=["v2"])
logger = logging.getLogger(__name__)


def _case_or_404(db: Session, case_id: str | None) -> None:
    """Only allow catalog cases that can safely be stored as session context."""

    if case_id and get_case(case_id) is None:
        raise HTTPException(status_code=404, detail={"error_code": "CASE_NOT_FOUND", "message": "案例不存在或暂未开放"})
    ensure_case_collection(db, case_id)


def _runtime_failure_result(message: str) -> AgentResult:
    """A chat reply that never leaks internal tracebacks or raw 500 text."""

    return AgentResult(
        intent="general_guidance",
        module="S0",
        execution="sync",
        answer_mode="runtime_error",
        answer=(
            "抱歉，这次回答生成失败，服务端已记录该问题。请稍后重试，或把问题拆得更具体一些；"
            "当前不会返回未经核验的内部错误信息。"
        ),
        limitations=["本次未生成可核验的回答，未使用未授权资料"],
        review_status="PENDING",
        trace_id=f"trace_{uuid4().hex[:12]}",
        error_code="ANSWER_GENERATION_FAILED",
        error_message="服务暂时不可用，请稍后重试。",
    )


def _project_or_404(db: Session, project_id: str, user_id: str) -> Project:
    project = get_owned_project(db, project_id, user_id)
    if project is None:
        raise HTTPException(status_code=404, detail={"error_code": "PROJECT_NOT_FOUND", "message": "项目不存在或无权访问"})
    return project


def _source_response(db: Session, source: Source) -> SourceResponse:
    latest = db.scalar(select(SourceVersion).where(SourceVersion.source_id == source.source_id).order_by(SourceVersion.version_number.desc()))
    return SourceResponse(
        source_id=source.source_id,
        resource_scope=source.resource_scope,
        project_id=source.project_id,
        case_id=source.case_id,
        source_type=source.source_type,
        title=source.title,
        sensitivity=source.sensitivity,
        permission_status=source.permission_status,
        latest_version_id=latest.source_version_id if latest else None,
        created_at=source.created_at,
    )


def _file_size(version: SourceVersion) -> int | None:
    try:
        return Path(version.storage_key).stat().st_size
    except (FileNotFoundError, OSError):
        return None


def _heavy_task_enabled() -> bool:
    return bool(settings.async_analysis_enabled)


def _task_idempotency(user_id: str, task_type: str, project_id: str, payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]
    return f"{task_type}:{user_id}:{project_id}:{digest}"


def _task_response(task: Task) -> TaskResponse:
    return TaskResponse(task_id=task.task_id, status=task.status, status_url=f"/api/v1/tasks/{task.task_id}", trace_id=task.trace_id)


def _source_version_response(db: Session, version: SourceVersion) -> SourceVersionResponse:
    return SourceVersionResponse(
        source_version_id=version.source_version_id,
        source_id=version.source_id,
        version_number=version.version_number,
        derivative_type=version.derivative_type,
        file_name=version.file_name,
        content_hash=version.content_hash,
        process_status=version.process_status,
        review_status=version.review_status,
        index_status=version.index_status,
        segment_count=int(db.scalar(select(func.count(Segment.segment_id)).where(Segment.source_version_id == version.source_version_id)) or 0),
        file_size=_file_size(version),
        metadata=dict(version.metadata_json or {}),
        created_at=version.created_at,
    )


def _project_response(db: Session, project: Project) -> ProjectResponse:
    return ProjectResponse(
        project_id=project.project_id,
        owner_user_id=project.owner_user_id,
        name=project.name,
        topic=project.topic,
        description=project.description,
        status=project.status,
        source_count=project_source_count(db, project.project_id),
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


@router.post("/projects", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
def create_project_v2(
    request: ProjectCreateRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> ProjectResponse:
    ensure_user(db, user_id)
    project = create_project(db, user_id, request)
    return _project_response(db, project)


@router.get("/projects", response_model=list[ProjectResponse])
def list_projects_v2(
    include_archived: bool = Query(True),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> list[ProjectResponse]:
    ensure_user(db, user_id)
    statement = select(Project).where(Project.owner_user_id == user_id, Project.status != "deleted")
    if not include_archived:
        statement = statement.where(Project.status != "archived")
    projects = db.scalars(statement.order_by(Project.created_at.desc())).all()
    return [_project_response(db, item) for item in projects]


@router.get("/projects/{project_id}", response_model=ProjectResponse)
def get_project_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ProjectResponse:
    project = _project_or_404(db, project_id, user_id)
    return _project_response(db, project)


@router.patch("/projects/{project_id}", response_model=ProjectResponse)
def update_project_v2(
    project_id: str,
    request: ProjectUpdateRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> ProjectResponse:
    """Edit project metadata. Only the owner can change a project."""

    project = _project_or_404(db, project_id, user_id)
    changes = request.model_dump(exclude_unset=True)
    if "name" in changes:
        name = str(changes["name"] or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail={"error_code": "INVALID_PROJECT_NAME", "message": "项目名称不能为空"})
        project.name = name
    if "topic" in changes:
        project.topic = str(changes["topic"] or "").strip()
    if "description" in changes:
        project.description = str(changes["description"] or "").strip()
    project.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(project)
    return _project_response(db, project)


@router.post("/projects/{project_id}/archive", response_model=ProjectResponse)
def archive_project_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ProjectResponse:
    project = _project_or_404(db, project_id, user_id)
    project.status = "archived"
    project.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(project)
    return _project_response(db, project)


@router.post("/projects/{project_id}/unarchive", response_model=ProjectResponse)
def unarchive_project_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ProjectResponse:
    project = _project_or_404(db, project_id, user_id)
    project.status = "active"
    project.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(project)
    return _project_response(db, project)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> None:
    """Logically delete the caller's own project only.

    Sources stay in place (recoverable), and no public case-library or
    knowledge record is addressed here, so shared material is never removed.
    """

    project = _project_or_404(db, project_id, user_id)
    project.status = "deleted"
    project.updated_at = datetime.utcnow()
    db.commit()


@router.post("/projects/{project_id}/sources", response_model=SourceResponse, status_code=status.HTTP_201_CREATED)
async def upload_source_v2(
    project_id: str,
    file: UploadFile = File(...),
    dictionary_file: UploadFile | None = File(None),
    source_type: str = Form("interview"),
    title: str = Form("未命名资料"),
    sensitivity: str = Form("normal"),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> SourceResponse:
    _project_or_404(db, project_id, user_id)
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail={"error_code": "EMPTY_FILE", "message": "文件为空"})
    if len(data) > settings.upload_max_size_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail={"error_code": "FILE_TOO_LARGE", "message": "文件超过大小限制"})
    dictionary_data = b""
    dictionary_mapping: dict[str, object] | None = None
    if dictionary_file is not None and source_type in {"questionnaire", "dataset"}:
        dictionary_data = await dictionary_file.read()
        if len(dictionary_data) > settings.upload_max_size_mb * 1024 * 1024:
            raise HTTPException(status_code=413, detail={"error_code": "DICTIONARY_TOO_LARGE", "message": "数据字典超过大小限制"})
        dictionary_extension = Path(dictionary_file.filename or "").suffix.lower()
        dictionary_allowed = {".csv", ".xlsx", ".xls", ".json", ".md", ".txt"}
        if dictionary_extension not in dictionary_allowed:
            raise HTTPException(status_code=415, detail={"error_code": "UNSUPPORTED_DICTIONARY", "message": "数据字典仅支持 CSV、XLSX、JSON、Markdown 或 TXT"})
        try:
            dictionary_mapping = parse_data_dictionary(dictionary_file.filename or "dictionary.txt", dictionary_data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"error_code": "INVALID_DICTIONARY", "message": str(exc)}) from exc
    check_storage(db, user_id, len(data) + len(dictionary_data))
    extension = Path(file.filename or "").suffix.lower()
    allowed = {item.strip().lower() for item in settings.allowed_file_extensions.split(",")}
    if extension not in allowed:
        raise HTTPException(status_code=415, detail={"error_code": "UNSUPPORTED_FILE", "message": f"暂不支持文件类型：{extension or 'unknown'}"})
    request = SourceCreateRequest(resource_scope=ResourceScope.project, source_type=source_type, title=title, sensitivity=sensitivity)
    source, version = create_source_version(db, user_id=user_id, project_id=project_id, request=request, file_name=file.filename or "unnamed", data=data)
    if dictionary_mapping is not None:
        attach_data_dictionary(db, version=version, project_id=project_id, file_name=dictionary_file.filename or "dictionary.txt", data=dictionary_data, mapping=dictionary_mapping)
        db.commit()
    return _source_response(db, source)


@router.get("/projects/{project_id}/sources", response_model=list[SourceResponse])
def list_sources_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> list[SourceResponse]:
    _project_or_404(db, project_id, user_id)
    sources = db.scalars(select(Source).where(Source.project_id == project_id, Source.owner_user_id == user_id, Source.deleted_at.is_(None)).order_by(Source.created_at.desc())).all()
    return [_source_response(db, source) for source in sources]


@router.delete("/projects/{project_id}/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project_source(
    project_id: str,
    source_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Response:
    """Logically remove one uploaded project source.

    Public knowledge resources and case-library records are never addressed by
    this route.  A missing or cross-project source is deliberately reported as
    404 so the endpoint cannot be used to probe another project's identifiers.
    """

    project = _project_or_404(db, project_id, user_id)
    source = db.get(Source, source_id)
    if (
        source is None
        or source.owner_user_id != user_id
        or source.project_id != project_id
        or source.resource_scope != "project"
    ):
        raise HTTPException(status_code=404, detail="资料不存在")
    if source.deleted_at is not None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    try:
        source.deleted_at = datetime.utcnow()
        project.updated_at = datetime.utcnow()
        versions = db.scalars(select(SourceVersion).where(SourceVersion.source_id == source.source_id)).all()
        version_ids = {version.source_version_id for version in versions}
        # Keep the source/version rows for historical references, but make the
        # lifecycle state explicit and prevent queued work from being reported
        # as active after deletion.
        for version in versions:
            version.process_status = "DELETED"
            version.index_status = "NOT_INDEXED"
        tasks = db.scalars(select(Task).where(Task.owner_user_id == user_id, Task.project_id == project_id)).all()
        for task in tasks:
            if version_ids.intersection(task.input_versions or []) and task.status in {"QUEUED", "RUNNING"}:
                task.status = "CANCELLED"
                task.error_code = "SOURCE_DELETED"
                task.error_message = "资料已删除，未继续处理。"
        # ASR 临时链接必须随资料一起失效：否则「任务已取消、音频仍可下载」。
        from app.core.db_models import AsrJob

        for job in db.scalars(
            select(AsrJob).where(AsrJob.project_id == project_id).order_by(AsrJob.created_at.desc())
        ).all():
            if job.source_version_id in version_ids and job.status in {"SUBMITTED", "PROCESSING"}:
                job.status = "CANCELLED"
                job.error_code = "SOURCE_DELETED"
                job.error_message = "资料已删除，识别任务终止"
                job.token_expires_at = datetime.utcnow()
                job.token_jti = None
        db.commit()
    except Exception:
        db.rollback()
        raise
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/sources/{source_id}/versions", response_model=list[SourceVersionResponse])
def list_source_versions(source_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> list[SourceVersionResponse]:
    source = db.get(Source, source_id)
    if source is None or source.owner_user_id != user_id or source.deleted_at is not None:
        raise HTTPException(status_code=404, detail="资料不存在")
    versions = db.scalars(select(SourceVersion).where(SourceVersion.source_id == source_id).order_by(SourceVersion.version_number.desc())).all()
    return [_source_version_response(db, version) for version in versions]


TEXT_READABLE_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json"}
RAW_TEXT_LIMIT = 300_000


def _read_original_text(version: SourceVersion) -> str | None:
    """Return the stored file text for text formats, or ``None`` when unreadable.

    Binary office/PDF files are deliberately not guessed at: the caller falls
    back to the parsed segments and says so in the response.
    """

    if Path(version.file_name or "").suffix.lower() not in TEXT_READABLE_SUFFIXES:
        return None
    try:
        path = Path(version.storage_key).resolve()
        if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


@router.get("/source-versions/{source_version_id}/content")
def source_version_content(source_version_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    """Full readable text plus the evidence chunks of one source version.

    ``raw_text`` prefers the stored original file for text formats.  For
    binary formats it is reconstructed from the parsed segments and flagged as
    such, so the UI never claims to show an original it cannot read.
    """

    version = db.get(SourceVersion, source_version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="资料版本不存在")
    source = db.get(Source, version.source_id)
    if source is None or source.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail="无权访问资料")
    if source.deleted_at is not None:
        raise HTTPException(status_code=404, detail="资料已删除")
    segments = list(db.scalars(select(Segment).where(Segment.source_version_id == source_version_id).order_by(Segment.ordinal)).all())
    original_text = _read_original_text(version)
    if original_text is not None and not original_text.strip():
        original_text = None
    notice = ""
    raw_text_source = "original_file"
    raw_text: str | None = original_text
    if raw_text is None:
        joined = "\n\n".join((item.original_text or "").strip() for item in segments if (item.original_text or "").strip())
        if joined:
            raw_text = joined
            raw_text_source = "segments"
            notice = "该格式无法直接读取原文件，以下内容由已解析分块按顺序还原，可能与原文件排版存在差异。"
        else:
            raw_text = None
            raw_text_source = "unavailable"
            notice = "尚未读取到可展示的原文：该资料可能还未完成解析，或原文件已不可用。请先处理资料后重试。"
    char_count = len(raw_text or "")
    truncated = char_count > RAW_TEXT_LIMIT
    if truncated and raw_text is not None:
        raw_text = raw_text[:RAW_TEXT_LIMIT]
    return {
        "source_version_id": source_version_id,
        "source_id": source.source_id,
        "file_name": version.file_name,
        "file_type": Path(version.file_name or "").suffix.lower().lstrip("."),
        "process_status": version.process_status,
        "raw_text": raw_text,
        "raw_text_source": raw_text_source,
        "raw_text_available": raw_text is not None,
        "raw_text_notice": notice,
        "char_count": char_count,
        "truncated": truncated,
        "segment_count": len(segments),
        "segments": [
            {
                "segment_id": item.segment_id,
                "ordinal": item.ordinal,
                "locator": item.locator,
                "text": item.original_text,
                "review_status": item.review_status,
            }
            for item in segments
        ],
    }


@router.get("/source-versions/{source_version_id}/segments")
def source_version_segments(
    source_version_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    query: str = Query("", max_length=500),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    version = db.get(SourceVersion, source_version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="资料版本不存在")
    source = db.get(Source, version.source_id)
    if source is None or source.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail="无权访问资料片段")
    if source.deleted_at is not None:
        raise HTTPException(status_code=404, detail="资料已删除")
    statement = select(Segment).where(Segment.source_version_id == source_version_id).order_by(Segment.ordinal)
    segments = list(db.scalars(statement).all())
    if query.strip():
        needle = query.strip().lower()
        segments = [item for item in segments if needle in (item.original_text or "").lower()]
    total = len(segments)
    start = (page - 1) * page_size
    page_items = segments[start : start + page_size]
    return {
        "source_version_id": source_version_id,
        "source_id": source.source_id,
        "source_title": source.title,
        "file_name": version.file_name,
        "page": page,
        "page_size": page_size,
        "total": total,
        "segments": [
            {
                "segment_id": item.segment_id,
                "ordinal": item.ordinal,
                "locator": item.locator,
                "text": item.original_text,
                "review_status": item.review_status,
            }
            for item in page_items
        ],
    }


@router.get("/source-versions/{source_version_id}/tasks")
def source_version_tasks(source_version_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    version = db.get(SourceVersion, source_version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="资料版本不存在")
    source = db.get(Source, version.source_id)
    if source is None or source.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail="无权访问处理记录")
    if source.deleted_at is not None:
        raise HTTPException(status_code=404, detail="资料已删除")
    tasks = db.scalars(select(Task).where(Task.owner_user_id == user_id, Task.project_id == source.project_id).order_by(Task.created_at.desc())).all()
    items = [
        {
            "task_id": task.task_id,
            "task_type": task.task_type,
            "status": task.status,
            "progress": task.progress,
            "result_id": task.result_id,
            "error_code": task.error_code,
            "error_message": task.error_message,
            "trace_id": task.trace_id,
            "created_at": task.created_at,
            "updated_at": task.updated_at,
        }
        for task in tasks
        if source_version_id in (task.input_versions or [])
    ]
    return {"source_version_id": source_version_id, "tasks": items}


@router.get("/evidence/{evidence_id}")
def get_evidence(evidence_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    row = db.get(Evidence, evidence_id)
    if row is None:
        raise HTTPException(status_code=404, detail="证据不存在")
    version = db.get(SourceVersion, row.source_version_id)
    source = db.get(Source, version.source_id) if version else None
    if source is None or source.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail="无权访问证据")
    if source.deleted_at is not None:
        raise HTTPException(status_code=404, detail="资料已删除")
    return {
        "evidence_id": row.evidence_id,
        "source_id": source.source_id,
        "source_title": source.title,
        "source_version_id": row.source_version_id,
        "file_name": version.file_name if version else None,
        "segment_id": row.segment_id,
        "locator": row.locator,
        "quote": row.quote,
        "review_status": row.review_status,
    }


@router.post("/source-versions/{source_version_id}/process", response_model=TaskResponse, status_code=status.HTTP_202_ACCEPTED)
async def process_source_version_v2(source_version_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> TaskResponse:
    version = db.get(SourceVersion, source_version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="资料版本不存在")
    source = db.get(Source, version.source_id)
    if source is None or source.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail="无权处理资料")
    if source.deleted_at is not None:
        raise HTTPException(status_code=404, detail="资料已删除")
    task = create_task_record(
        db,
        owner_user_id=user_id,
        task_type="source_processing",
        project_id=source.project_id,
        input_versions=[source_version_id],
        idempotency_key=f"source_processing:{source_version_id}:{version.content_hash}",
    )
    if task.status in {"QUEUED", "FAILED"}:
        def handler(task_db: Session, task_row: Task) -> str:
            result = process_source_version(task_db, source_version_id)
            return str(result["dataset_version_id"] or source_version_id)

        dispatch_local(task.task_id, handler)
    return TaskResponse(task_id=task.task_id, status=task.status, status_url=f"/api/v1/tasks/{task.task_id}", trace_id=task.trace_id)


@router.post("/research-design", response_model=AgentResult)
async def research_design(request: ChatMessageRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> AgentResult:
    reserve_quota(db, user_id, "ai_request")
    answer = await design_research(request.message, usage_recorder=lambda count: record_tokens(db, user_id, "ai_request", count))
    return AgentResult(intent="research_design", module="M1", answer_mode="general_guidance", answer=answer, trace_id="trace_design", review_status="NOT_REQUIRED")


@router.get("/projects/{project_id}/research-design")
def get_research_design_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    """研究设计工作区：对话记录 + 已收集要素 + 最新方案。"""

    project = _project_or_404(db, project_id, user_id)
    design = get_or_create_design(db, project, user_id)
    return design_payload(db, design, project)


@router.post("/projects/{project_id}/research-design/messages")
async def send_research_design_message_v2(project_id: str, request: ResearchDesignMessageRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    project = _project_or_404(db, project_id, user_id)
    reserve_quota(db, user_id, "ai_request")
    design = get_or_create_design(db, project, user_id)
    try:
        return await handle_design_turn(
            db,
            user_id=user_id,
            project=project,
            design=design,
            message=request.message,
            action=request.action,
            section=request.section,
            usage_recorder=lambda count: record_tokens(db, user_id, "ai_request", count),
        )
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("research design turn failed")
        raise HTTPException(status_code=503, detail={"error_code": "DESIGN_UNAVAILABLE", "message": "研究设计对话暂时不可用，请稍后重试"}) from exc


@router.patch("/projects/{project_id}/research-design")
def update_research_design_v2(project_id: str, request: ResearchDesignUpdateRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    project = _project_or_404(db, project_id, user_id)
    design = get_or_create_design(db, project, user_id)
    try:
        return update_plan(db, design, project, plan_markdown=request.plan_markdown, title=request.title)
    except ResearchDesignError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "DESIGN_CONTENT_EMPTY", "message": str(exc)}) from exc


@router.post("/projects/{project_id}/research-design/artifact", status_code=status.HTTP_201_CREATED)
def save_research_design_artifact_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    """把最新方案保存到成果中心；仅落库已有正文，不再次调用模型。"""

    project = _project_or_404(db, project_id, user_id)
    design = get_or_create_design(db, project, user_id)
    if not (design.plan_markdown or "").strip():
        raise HTTPException(status_code=400, detail={"error_code": "DESIGN_PLAN_EMPTY", "message": "当前还没有可保存的研究方案"})
    title = (design.title or f"{project.name}调查方案")[:300]
    try:
        artifact = create_artifact(db, project_id, ArtifactCreateRequest(artifact_type="research_design", title=title))
        version = generate_artifact_version(db, artifact, user_id, input_text=design.plan_markdown)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail={"error_code": "ARTIFACT_SAVE_FAILED", "message": str(exc)}) from exc
    mark_artifact_saved(db, design, artifact.artifact_id)
    return {
        "artifact_id": artifact.artifact_id,
        "artifact_version_id": version.artifact_version_id,
        "version_number": version.version_number,
        "title": artifact.title,
        "design": design_payload(db, design, project),
    }


@router.get("/knowledge/resources")
def knowledge_resources_v2(resource_type: str | None = Query(None), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {
        "resources": [
            {
                "resource_id": item.resource_id,
                "resource_scope": item.resource_scope,
                "resource_type": item.resource_type,
                "relative_path": item.relative_path,
                "collection_id": item.collection_id,
                "version": item.version,
                "permission_status": item.permission_status,
                "verification_status": item.verification_status,
                "enabled": item.enabled,
                "metadata": item.metadata_json,
            }
            for item in list_knowledge_resources(db, resource_type=resource_type)
        ]
    }


@router.get("/knowledge/search")
def knowledge_search_v2(
    query: str = Query("", max_length=500),
    region: str | None = Query(None, max_length=100),
    field: str | None = Query(None, max_length=100),
    kind: str = Query("dialect"),
    limit: int = Query(20, ge=1, le=50),
    page: int = Query(1, ge=1),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if kind in {"terminology", "term", "terms"}:
        rows, total = search_terminology(db, query, field=field, limit=limit, offset=(page - 1) * limit)
        fields = terminology_domains(db)
        regions: list[str] = []
    else:
        searcher = search_parallel_corpus if kind in {"parallel", "corpus"} else search_dialect_terms
        rows, total, regions = searcher(db, query, region=region, limit=limit, offset=(page - 1) * limit)
        fields = []
    return {
        "kind": kind,
        "query": query,
        "region": region or "",
        "field": field,
        "page": page,
        "limit": limit,
        "total": total,
        "fields": fields,
        "regions": regions,
        "mode": "browse" if not query.strip() else "search",
        "results": [knowledge_entry_payload(row) for row in rows],
    }


@router.get("/knowledge/entries/{entry_id}")
def knowledge_entry_v2(entry_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    row = db.get(KnowledgeEntry, entry_id)
    if row is None or not row.enabled or row.permission_status not in {"公开资料", "公开", "published", "已授权"} or row.verification_status not in {"已核验", "通过", "PASSED", "published"}:
        raise HTTPException(status_code=404, detail="知识条目不存在或暂未发布")
    return knowledge_entry_payload(row)


@router.get("/standards")
def standards_v2(task: str | None = Query(None, max_length=50)) -> dict[str, Any]:
    """标准注册表清单；传 task 时只返回该任务适用且可加载的标准。"""
    from app.standards.registry import list_standards, resolve

    docs = resolve(task) if task else list_standards()
    return {
        "task": task,
        "total": len(docs),
        "standards": [doc.as_dict() for doc in docs],
    }


@router.get("/standards/{task}/digest")
def standards_digest_v2(task: str) -> dict[str, Any]:
    """查看某任务实际注入模型上下文的规范摘要（便于调试与演示）。"""
    from app.standards.loader import digest_for, snapshot

    return {"task": task, "snapshot": snapshot(task), "digest": digest_for(task)}


@router.post("/chat/sessions", response_model=ChatSessionResponse, status_code=status.HTTP_201_CREATED)
def create_session_v2(request: ChatSessionCreateRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ChatSessionResponse:
    ensure_user(db, user_id)
    if request.project_id:
        _project_or_404(db, request.project_id, user_id)
    try:
        _case_or_404(db, request.case_id)
        session = create_chat_session(db, user_id, request.project_id, request.case_id, request.title)
    except Exception as exc:
        db.rollback()
        logger.exception("create chat session failed")
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(status_code=503, detail={"error_code": "SESSION_UNAVAILABLE", "message": "会话创建失败，请稍后重试"}) from exc
    return ChatSessionResponse.model_validate(session, from_attributes=True)


@router.post("/chat/sessions/{session_id}/messages", response_model=ChatMessageResponse)
async def chat_message_v2(session_id: str, request: ChatMessageRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ChatMessageResponse:
    session = get_chat_session(db, session_id, user_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    try:
        reserve_quota(db, user_id, "ai_request")
        history = list_chat_history(db, session_id)
        save_chat_message(db, session_id, "user", request.message, {})
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("chat request preparation failed")
        raise HTTPException(status_code=503, detail={"error_code": "CHAT_UNAVAILABLE", "message": "对话服务暂时不可用，请稍后重试"}) from exc

    try:
        runtime = AgentRuntime(db, user_id)
        result = await runtime.run(
            request.message,
            project_id=session.project_id or request.project_id,
            selected_source_ids=request.selected_source_ids,
            case_id=session.case_id or request.case_id,
            requested_action=request.requested_action,
            history=history,
        )
    except Exception as exc:
        logger.exception("chat runtime failed")
        db.rollback()
        result = _runtime_failure_result(request.message)

    try:
        message = save_chat_message(db, session_id, "assistant", result.answer, result.model_dump())
    except Exception as exc:
        db.rollback()
        logger.exception("chat message persistence failed")
        raise HTTPException(status_code=503, detail={"error_code": "CHAT_UNAVAILABLE", "message": "对话记录保存失败，请稍后重试"}) from exc
    return ChatMessageResponse(message_id=message.message_id, session_id=session_id, role="assistant", result=result, content=result.answer, created_at=message.created_at)


@router.post("/chat/sessions/{session_id}/stream")
async def chat_stream_v2(session_id: str, request: ChatMessageRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> StreamingResponse:
    session = get_chat_session(db, session_id, user_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    try:
        reserve_quota(db, user_id, "ai_request")
        history = list_chat_history(db, session_id)
        runtime = AgentRuntime(db, user_id)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("chat stream preparation failed")
        raise HTTPException(status_code=503, detail={"error_code": "CHAT_UNAVAILABLE", "message": "对话服务暂时不可用，请稍后重试"}) from exc

    async def events():
        yield f"event: progress\ndata: {json.dumps({'progress': 10}, ensure_ascii=False)}\n\n"
        try:
            result = await runtime.run(
                request.message,
                project_id=session.project_id or request.project_id,
                selected_source_ids=request.selected_source_ids,
                case_id=session.case_id or request.case_id,
                requested_action=request.requested_action,
                history=history,
            )
        except Exception as exc:
            logger.exception("chat stream runtime failed")
            db.rollback()
            result = _runtime_failure_result(request.message)
        yield f"event: result\ndata: {json.dumps(result.model_dump(), ensure_ascii=False)}\n\n"
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@router.get("/cases", response_model=list[CaseResponse])
def list_cases_v2(db: Session = Depends(get_db)) -> list[CaseResponse]:
    result = []
    for item in list_cases():
        metadata = dict(item["metadata"])
        metadata["resource_count"] = public_materials_summary(db, item["case_id"])["total"]
        result.append(CaseResponse(case_id=item["case_id"], title=item["title"], root_path=item["root_path"], status=item["status"], metadata=metadata))
    return result


@router.get("/cases/{case_id}", response_model=CaseResponse)
def get_case_v2(case_id: str, db: Session = Depends(get_db)) -> CaseResponse:
    item = get_case(case_id)
    if item is None:
        raise HTTPException(status_code=404, detail="案例不存在")
    metadata = dict(item["metadata"])
    metadata["resource_count"] = public_materials_summary(db, case_id)["total"]
    return CaseResponse(case_id=item["case_id"], title=item["title"], root_path=item["root_path"], status=item["status"], metadata=metadata)


@router.post("/cases/{case_id}/search")
def search_case_v2(case_id: str, request: ChatMessageRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    item = get_case(case_id)
    if item is None:
        raise HTTPException(status_code=404, detail="案例不存在")
    entries = search_case_entries(db, case_id=case_id, query=request.message, limit=30)
    if entries:
        return {"case_id": case_id, "coverage": "full", "results": [knowledge_entry_payload(row) for row in entries]}
    terms = [term for term in request.message.lower().split() if term]
    root = settings.resources_path / "cases" / "baijiezhiyi"
    files = [path for path in root.rglob("*") if path.is_file()]
    matches = [path for path in files if not terms or any(term in path.name.lower() for term in terms)]
    return {"case_id": case_id, "coverage": "partial" if matches else "no_match", "results": [{"file_name": path.name, "relative_path": str(path.relative_to(root))} for path in matches[:30]]}


@router.get("/cases/{case_id}/resources")
def case_resources_v2(
    case_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if get_case(case_id) is None:
        raise HTTPException(status_code=404, detail="案例不存在")
    statement = _public_filter(select(KnowledgeEntry).where(KnowledgeEntry.resource_scope == "case", KnowledgeEntry.case_id == case_id))
    total = int(db.scalar(select(func.count()).select_from(statement.subquery())) or 0)
    rows = db.scalars(statement.order_by(KnowledgeEntry.original_id).offset((page - 1) * limit).limit(limit)).all()
    return {
        "case_id": case_id,
        "page": page,
        "limit": limit,
        "total": total,
        "resources": [knowledge_entry_payload(row) for row in rows],
    }


@router.get("/cases/{case_id}/public-materials")
def case_public_materials_v2(case_id: str, category: str | None = Query(None), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Public materials grouped by business category, one entry per document.

    This is the source of truth for the case detail page: it counts independent
    documents (not evidence fragments) and hides the project profile, material
    registry, and source index that are not themselves displayable materials.
    """
    if get_case(case_id) is None:
        raise HTTPException(status_code=404, detail="案例不存在")
    summary = public_materials_summary(db, case_id)
    materials = summary["materials"]
    if category:
        materials = [m for m in materials if m["category"] == category]
    return {
        "case_id": case_id,
        "total": summary["total"],
        "categories": summary["categories"],
        "materials": materials,
    }


@router.get("/cases/{case_id}/materials/{material_id}")
def case_material_detail_v2(case_id: str, material_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Detail for a single public material, with real citation metadata."""
    if get_case(case_id) is None:
        raise HTTPException(status_code=404, detail="案例不存在")
    material = get_public_material(db, case_id, material_id)
    if material is None:
        raise HTTPException(status_code=404, detail="资料不存在或未公开")
    return material


@router.get("/projects/{project_id}/interview/sessions")
def interview_history(project_id: str, session_id: str = "", db: Session = Depends(get_db),
                      user_id: str = Depends(get_user_id)):
    _project_or_404(db, project_id, user_id)
    try:
        return conversation.history(db, project_id, user_id, session_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/projects/{project_id}/interview/turns")
def interview_turn(project_id: str, request: conversation.Turn, db: Session = Depends(get_db),
                   user_id: str = Depends(get_user_id)):
    _project_or_404(db, project_id, user_id)
    try:
        return conversation.turn(db, project_id, user_id, request)
    except (ValueError, conversation.engine.QualitativeError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/projects/{project_id}/interview/runs/{run_id}/changes", response_model=AnalysisResponse)
def interview_change(project_id: str, run_id: str, request: conversation.Change,
                     db: Session = Depends(get_db), user_id: str = Depends(get_user_id)):
    _project_or_404(db, project_id, user_id)
    try:
        run = conversation.change(db, project_id, user_id, run_id, request)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return get_analysis_v2(run.analysis_run_id, db, user_id)


@router.post("/projects/{project_id}/analysis-runs", response_model=AnalysisResponse | TaskResponse, status_code=status.HTTP_201_CREATED)
def create_analysis_v2(project_id: str, request: AnalysisCreateRequest, response: Response, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> AnalysisResponse | TaskResponse:
    project = _project_or_404(db, project_id, user_id)
    # Validate ownership/deletion before consuming a daily quota.  Both
    # ``source_version_id`` and ``source_id`` are accepted and normalised to the
    # exact analysed version, so the API and the worker share one payload shape.
    if request.source_version_ids:
        try:
            request.source_version_ids = resolve_source_version_ids(
                db, user_id=user_id, project_id=project.project_id, ids=request.source_version_ids
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if request.analysis_type == "quantitative" and request.questionnaire_mode == "report" and not request.source_version_ids:
        raise HTTPException(status_code=400, detail="已有统计结果分析需要选择一个 Markdown 统计报告")
    if request.analysis_type == "quantitative" and request.questionnaire_mode == "raw" and not request.dataset_version_id:
        raise HTTPException(status_code=400, detail="原始问卷数据分析需要选择一个 XLSX / CSV 数据集")
    if request.analysis_type == "qualitative":
        from app.modules.qualitative_coding.interviews import resolve_method

        try:
            request.method = resolve_method(request.method, request.research_question)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if _heavy_task_enabled() and request.analysis_type in {"qualitative", "multi_source"}:
        payload = {"request": request.model_dump(mode="json")}
        idem = _task_idempotency(user_id, "analysis", project_id, payload)
        existing = db.scalar(select(Task).where(Task.idempotency_key == idem, Task.owner_user_id == user_id))
        if existing is not None:
            response.status_code = status.HTTP_202_ACCEPTED
            return _task_response(existing)
        reserve_quota(db, user_id, "deep_analysis")
        task = create_task_record(db, owner_user_id=user_id, task_type="analysis", project_id=project_id, input_versions=request.source_version_ids, idempotency_key=idem, request_payload=payload)
        if task.status == "QUEUED":
            dispatch_local(task.task_id, lambda task_db, task_row: execute_heavy_task(task_db, task_row))
        response.status_code = status.HTTP_202_ACCEPTED
        return _task_response(task)
    if request.analysis_type in {"qualitative", "quantitative", "multi_source"}:
        reserve_quota(db, user_id, "deep_analysis")
    try:
        analysis = create_analysis(db, user_id, project, request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AnalysisResponse(analysis_run_id=analysis.analysis_run_id, project_id=analysis.project_id, analysis_type=analysis.analysis_type, input_versions=analysis.input_versions, output=analysis.output_json, review_status=analysis.review_status, created_at=analysis.created_at)


@router.get("/projects/{project_id}/analysis-runs", response_model=list[AnalysisResponse])
def list_analysis_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> list[AnalysisResponse]:
    _project_or_404(db, project_id, user_id)
    rows = db.scalars(select(AnalysisRun).where(AnalysisRun.project_id == project_id).order_by(AnalysisRun.created_at.desc())).all()
    return [AnalysisResponse(analysis_run_id=row.analysis_run_id, project_id=row.project_id, analysis_type=row.analysis_type, input_versions=row.input_versions, output=row.output_json, review_status=row.review_status, created_at=row.created_at, standard_snapshot=row.standard_snapshot) for row in rows]


@router.get("/analysis-runs/{run_id}", response_model=AnalysisResponse)
def get_analysis_v2(run_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> AnalysisResponse:
    analysis = db.get(AnalysisRun, run_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="分析结果不存在")
    _project_or_404(db, analysis.project_id, user_id)
    return AnalysisResponse(analysis_run_id=analysis.analysis_run_id, project_id=analysis.project_id, analysis_type=analysis.analysis_type, input_versions=analysis.input_versions, output=analysis.output_json, review_status=analysis.review_status, created_at=analysis.created_at, standard_snapshot=analysis.standard_snapshot)


@router.patch("/analysis-runs/{run_id}", response_model=AnalysisResponse)
def update_analysis_v2(run_id: str, request: AnalysisUpdateRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> AnalysisResponse:
    row = db.get(AnalysisRun, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="分析结果不存在")
    _project_or_404(db, row.project_id, user_id)
    if row.analysis_type in {"mixed_methods", "statistical"} and (request.output is not None or request.review_status is not None):
        raise HTTPException(409, "请使用专业分析审核接口，已核验结果不可直接改写。")
    output = dict(row.output_json or {})
    if request.name is not None:
        output["name"] = request.name
    if request.output is not None:
        if row.analysis_type == "qualitative" and output.get("result_version"):
            raise HTTPException(status_code=400, detail="已校验的编码与证据不可整体替换，请重新分析。")
        output.update(request.output)
    if request.review_status is not None:
        if request.review_status not in {"PENDING", "APPROVED", "REJECTED", "NEEDS_REVISION"}:
            raise HTTPException(status_code=400, detail="审核状态无效")
        if row.analysis_type == "qualitative" and output.get("skill_run_id"):
            if request.review_status == "APPROVED" and output.get("needs_integration"):
                raise HTTPException(409, "否决后须补充编码并重新整合，才能通过审核。")
            if request.review_status == "APPROVED":
                try:
                    conversation.checked_codes(db, row)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                output["open_codes"] = [dict(c, review_status="ACCEPTED", reviewed_by=user_id,
                                             reviewed_at=datetime.utcnow().isoformat())
                                        if c["review_status"] == "PENDING" else c for c in output["open_codes"]]
            output["review_log"] = [*output.get("review_log", []), dict(
                action={"APPROVED": "整版审核通过", "PENDING": "退回待审", "NEEDS_REVISION": "需修订",
                        "REJECTED": "整版否决"}[request.review_status],
                reviewer=user_id, at=datetime.utcnow().isoformat(), version=output.get("coding_version", 1))]
        row.review_status = request.review_status
        output["reviewed_by"] = user_id
        output["reviewed_at"] = datetime.utcnow().isoformat()
    row.output_json = output
    db.commit(); db.refresh(row)
    return AnalysisResponse(analysis_run_id=row.analysis_run_id, project_id=row.project_id, analysis_type=row.analysis_type, input_versions=row.input_versions, output=row.output_json, review_status=row.review_status, created_at=row.created_at, standard_snapshot=row.standard_snapshot)


@router.delete("/analysis-runs/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_analysis_v2(run_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> Response:
    row = db.get(AnalysisRun, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="分析结果不存在")
    _project_or_404(db, row.project_id, user_id)
    db.delete(row); db.commit(); return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/analysis-runs/{run_id}/retry", response_model=AnalysisResponse | TaskResponse, status_code=status.HTTP_201_CREATED)
def retry_analysis_v2(run_id: str, response: Response, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> AnalysisResponse | TaskResponse:
    row = db.get(AnalysisRun, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="分析结果不存在")
    project = _project_or_404(db, row.project_id, user_id)
    stored_parameters = dict(row.parameters or {})
    questionnaire_mode = str(stored_parameters.get("questionnaire_mode") or "raw")
    stored_inputs = [str(item) for item in (row.input_versions or [])]
    dataset_id: str | None = None
    source_ids: list[str]
    if row.analysis_type == "multi_source":
        # Multi-source runs store source versions and dataset versions together.
        dataset_ids = [item for item in stored_inputs if item.startswith("dv_")]
        source_ids = [item for item in stored_inputs if not item.startswith("dv_")]
        stored_parameters["dataset_version_ids"] = dataset_ids
    elif row.analysis_type == "quantitative" and questionnaire_mode == "report":
        dataset_id = None
        source_ids = stored_inputs
    else:
        dataset_id = stored_inputs[-1] if row.analysis_type == "quantitative" and stored_inputs else None
        source_ids = stored_inputs[:-1] if dataset_id else stored_inputs
    request = AnalysisCreateRequest(
        analysis_type=row.analysis_type,
        source_version_ids=source_ids,
        dataset_version_id=dataset_id,
        research_question=str((row.output_json or {}).get("research_question") or "重新执行分析"),
        method=(row.output_json or {}).get("method_key") or row.method,
        parameters=stored_parameters,
        questionnaire_mode=questionnaire_mode,
    )
    if _heavy_task_enabled() and row.analysis_type in {"qualitative", "multi_source"}:
        payload = {"retry_of": run_id, "request": request.model_dump(mode="json")}
        idem = _task_idempotency(user_id, "analysis", project.project_id, payload)
        existing = db.scalar(select(Task).where(Task.idempotency_key == idem, Task.owner_user_id == user_id))
        if existing is not None:
            response.status_code = status.HTTP_202_ACCEPTED
            return _task_response(existing)
        reserve_quota(db, user_id, "deep_analysis")
        task = create_task_record(db, owner_user_id=user_id, task_type="analysis", project_id=project.project_id, input_versions=source_ids, idempotency_key=idem, request_payload=payload)
        if task.status == "QUEUED":
            dispatch_local(task.task_id, lambda task_db, task_row: execute_heavy_task(task_db, task_row))
        response.status_code = status.HTTP_202_ACCEPTED
        return _task_response(task)
    if row.analysis_type in {"qualitative", "quantitative", "multi_source"}:
        reserve_quota(db, user_id, "deep_analysis")
    try:
        retried = create_analysis(db, user_id, project, request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AnalysisResponse(analysis_run_id=retried.analysis_run_id, project_id=retried.project_id, analysis_type=retried.analysis_type, input_versions=retried.input_versions, output=retried.output_json, review_status=retried.review_status, created_at=retried.created_at)


@router.get("/projects/{project_id}/datasets")
def list_datasets_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    _project_or_404(db, project_id, user_id)
    rows = db.scalars(select(DatasetVersion).where(DatasetVersion.project_id == project_id).order_by(DatasetVersion.created_at.desc())).all()
    result = []
    for dataset in rows:
        version = db.get(SourceVersion, dataset.source_version_id); source = db.get(Source, version.source_id) if version else None
        if not source or source.deleted_at is not None: continue
        result.append({"dataset_version_id": dataset.dataset_version_id, "source_id": source.source_id, "file_name": version.file_name if version else "", "quality_report": dataset.quality_report, "field_mapping": dataset.field_mapping or {}, "dictionary_status": "已配置数据字典" if dataset.field_mapping else "未配置数据字典", "created_at": dataset.created_at})
    return {"datasets": result}


@router.get("/projects/{project_id}/datasets/{dataset_version_id}/preview")
def dataset_preview_v2(project_id: str, dataset_version_id: str, sheet_name: str | None = Query(None), limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    _project_or_404(db, project_id, user_id)
    try:
        return dataset_preview(db, user_id=user_id, project_id=project_id, dataset_version_id=dataset_version_id, sheet_name=sheet_name, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/datasets/{dataset_version_id}/statistics", response_model=StatResultResponse)
def run_statistics_v2(dataset_version_id: str, request: StatQueryRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> StatResultResponse:
    if dataset_version_id != request.dataset_version_id:
        raise HTTPException(status_code=400, detail="路径中的数据集版本与请求体不一致")
    try:
        result = run_stat_query(db, user_id, request)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return StatResultResponse(stat_result_id=result.stat_result_id, dataset_version_id=result.dataset_version_id, query_params=result.query_params, values=result.values, effective_n=result.effective_n, denominator_definition=result.denominator_definition, rule_version=result.rule_version, created_at=result.created_at)


@router.post("/projects/{project_id}/artifacts", response_model=ArtifactResponse, status_code=status.HTTP_201_CREATED)
def create_artifact_v2(project_id: str, request: ArtifactCreateRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ArtifactResponse:
    _project_or_404(db, project_id, user_id)
    artifact = create_artifact(db, project_id, request)
    return ArtifactResponse(artifact_id=artifact.artifact_id, project_id=artifact.project_id, artifact_type=artifact.artifact_type, title=artifact.title, created_at=artifact.created_at)


@router.post("/projects/{project_id}/reports", response_model=ArtifactVersionResponse | TaskResponse, status_code=status.HTTP_201_CREATED)
def create_report_v2(project_id: str, request: ArtifactCreateRequest, response: Response, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ArtifactVersionResponse | TaskResponse:
    _project_or_404(db, project_id, user_id)
    if _heavy_task_enabled():
        payload = {"request": request.model_dump(mode="json")}
        idem = _task_idempotency(user_id, "report_generation", project_id, payload)
        existing = db.scalar(select(Task).where(Task.idempotency_key == idem, Task.owner_user_id == user_id))
        if existing is not None:
            response.status_code = status.HTTP_202_ACCEPTED
            return _task_response(existing)
        reserve_quota(db, user_id, "report_generation")
        task = create_task_record(db, owner_user_id=user_id, task_type="report_generation", project_id=project_id, input_versions=request.analysis_run_ids, idempotency_key=idem, request_payload=payload)
        if task.status == "QUEUED":
            dispatch_local(task.task_id, lambda task_db, task_row: execute_heavy_task(task_db, task_row))
        response.status_code = status.HTTP_202_ACCEPTED
        return _task_response(task)
    reserve_quota(db, user_id, "report_generation")
    try:
        artifact = create_artifact(db, project_id, request)
        version = generate_artifact_version(db, artifact, user_id, analysis_run_ids=request.analysis_run_ids, generation_request=request.generation_request)
    except ValueError as exc:
        if 'artifact' in locals():
            db.delete(artifact); db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ArtifactVersionResponse.model_validate(version, from_attributes=True)


def _artifact_payload(db: Session, artifact: Artifact) -> dict[str, Any]:
    latest = db.scalar(select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact.artifact_id).order_by(ArtifactVersion.version_number.desc()))
    return {"artifact_id": artifact.artifact_id, "project_id": artifact.project_id, "artifact_type": artifact.artifact_type, "title": artifact.title, "created_at": artifact.created_at, "latest_version_id": latest.artifact_version_id if latest else None, "latest_version_number": latest.version_number if latest else None, "review_status": latest.review_status if latest else None, "verification_status": latest.verification_status if latest else None}


@router.get("/projects/{project_id}/reports")
def list_reports_v2(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    _project_or_404(db, project_id, user_id)
    rows = db.scalars(select(Artifact).where(Artifact.project_id == project_id).order_by(Artifact.created_at.desc())).all()
    return {"reports": [_artifact_payload(db, row) for row in rows]}


@router.get("/reports/{artifact_id}")
def get_report_v2(artifact_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    artifact = db.get(Artifact, artifact_id)
    if artifact is None: raise HTTPException(status_code=404, detail="成果不存在")
    _project_or_404(db, artifact.project_id, user_id)
    versions = db.scalars(select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id).order_by(ArtifactVersion.version_number.desc())).all()
    serialized = []
    for item in versions:
        response = ArtifactVersionResponse.model_validate(item, from_attributes=True)
        response.content_markdown = artifact_content_for_user(db, item)
        serialized.append(response.model_dump())
    return {"artifact": _artifact_payload(db, artifact), "versions": serialized}


@router.post("/artifacts/{artifact_id}/generate", response_model=ArtifactVersionResponse | TaskResponse)
def generate_artifact_v2(artifact_id: str, response: Response, request: ArtifactGenerateRequest | None = None, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ArtifactVersionResponse | TaskResponse:
    artifact = db.get(Artifact, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="成果不存在")
    _project_or_404(db, artifact.project_id, user_id)
    request = request or ArtifactGenerateRequest()
    if _heavy_task_enabled():
        create_request = ArtifactCreateRequest(artifact_type=artifact.artifact_type, title=artifact.title, analysis_run_ids=request.analysis_run_ids, generation_request=request.generation_request)
        payload = {"artifact_id": artifact_id, "request": create_request.model_dump(mode="json"), "content_markdown": request.content_markdown}
        idem = _task_idempotency(user_id, "report_generation", artifact.project_id, payload)
        existing = db.scalar(select(Task).where(Task.idempotency_key == idem, Task.owner_user_id == user_id))
        if existing is not None:
            response.status_code = status.HTTP_202_ACCEPTED
            return _task_response(existing)
        reserve_quota(db, user_id, "report_generation")
        task = create_task_record(db, owner_user_id=user_id, task_type="report_generation", project_id=artifact.project_id, input_versions=request.analysis_run_ids, idempotency_key=idem, request_payload=payload)
        if task.status == "QUEUED":
            dispatch_local(task.task_id, lambda task_db, task_row: execute_heavy_task(task_db, task_row))
        response.status_code = status.HTTP_202_ACCEPTED
        return _task_response(task)
    reserve_quota(db, user_id, "report_generation")
    try:
        version = generate_artifact_version(db, artifact, user_id, input_text=request.content_markdown, analysis_run_ids=request.analysis_run_ids, generation_request=request.generation_request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ArtifactVersionResponse.model_validate(version, from_attributes=True)


@router.patch("/reports/{artifact_id}")
def update_report_v2(artifact_id: str, request: ArtifactUpdateRequest, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    artifact = db.get(Artifact, artifact_id)
    if artifact is None: raise HTTPException(status_code=404, detail="成果不存在")
    _project_or_404(db, artifact.project_id, user_id)
    if request.title is not None: artifact.title = request.title
    latest = db.scalar(select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id).order_by(ArtifactVersion.version_number.desc()))
    if latest is not None:
        if request.content_markdown is not None: latest.content_markdown = request.content_markdown
        if request.review_status is not None: latest.review_status = request.review_status
    db.commit(); db.refresh(artifact)
    return {"artifact": _artifact_payload(db, artifact), "version": ArtifactVersionResponse.model_validate(latest, from_attributes=True).model_dump() if latest else None}


@router.delete("/reports/{artifact_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_report_v2(artifact_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> Response:
    artifact = db.get(Artifact, artifact_id)
    if artifact is None: raise HTTPException(status_code=404, detail="成果不存在")
    _project_or_404(db, artifact.project_id, user_id)
    for version in db.scalars(select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id)).all(): db.delete(version)
    db.delete(artifact); db.commit(); return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/artifact-versions/{version_id}/verify-legacy", response_model=ArtifactVersionResponse)
def verify_artifact_v2(version_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ArtifactVersionResponse:
    """阶段四的浅层核验：只看正文是否为空、是否绑定输入。

    阶段六A 的统一核验（数值／引文／双侧证据／版本一致性）占用了
    ``POST /artifact-versions/{version_id}/verify``。两条路径用同一个动词会互相
    遮蔽——先注册的那条永远赢——所以旧实现退到 ``verify-legacy``，语义保留、路径让位。
    """

    version = db.get(ArtifactVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="成果版本不存在")
    artifact = db.get(Artifact, version.artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="成果不存在")
    _project_or_404(db, artifact.project_id, user_id)
    return ArtifactVersionResponse.model_validate(verify_artifact(db, version), from_attributes=True)


def _check_mixed_export(db, version, artifact):
    from app.modules.m3_analysis_artifacts.center import ArtifactCenterError, check_mixed_export
    try:
        check_mixed_export(db, version, artifact)
    except ArtifactCenterError as exc:
        raise HTTPException(exc.status_code, detail=exc.message) from exc


@router.post("/artifact-versions/{version_id}/export", response_model=ArtifactVersionResponse)
def export_artifact_v2(version_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> ArtifactVersionResponse:
    version = db.get(ArtifactVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="成果版本不存在")
    artifact = db.get(Artifact, version.artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="成果不存在")
    _project_or_404(db, artifact.project_id, user_id)
    _check_mixed_export(db, version, artifact)
    export_markdown(version)
    db.commit()
    return ArtifactVersionResponse.model_validate(version, from_attributes=True)


@router.get("/artifact-versions/{version_id}/download")
def download_artifact_v2(version_id: str, format: str = Query("markdown", pattern="^(markdown|docx|xlsx)$"), db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> FileResponse:
    version = db.get(ArtifactVersion, version_id)
    if version is None: raise HTTPException(status_code=404, detail="成果版本不存在")
    artifact = db.get(Artifact, version.artifact_id)
    if artifact is None: raise HTTPException(status_code=404, detail="成果不存在")
    _project_or_404(db, artifact.project_id, user_id)
    if version.source_kind == "analysis_run" and version.review_status != "APPROVED":
        raise HTTPException(status_code=409, detail="请先在成果中心审核报告。")
    _check_mixed_export(db, version, artifact)
    content = artifact_content_for_user(db, version)
    path = export_markdown(version, content) if format == "markdown" else export_docx(version, content) if format == "docx" else export_xlsx(version, content)
    db.commit()
    media = {"markdown": "text/markdown", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}[format]
    return FileResponse(path, media_type=media, filename=f"{artifact.title}.{ 'md' if format == 'markdown' else format }")


@router.get("/tasks/{task_id}", response_model=TaskDetailResponse)
def get_task_v2(task_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> TaskDetailResponse:
    task = db.get(Task, task_id)
    if task is None or task.owner_user_id != user_id:
        raise HTTPException(status_code=404, detail="任务不存在")
    return TaskDetailResponse(task_id=task.task_id, task_type=task.task_type, status=task.status, progress=task.progress, phase=task.phase, attempt_count=task.attempt_count, result_id=task.result_id, error_code=task.error_code, error_message=task.error_message, trace_id=task.trace_id, created_at=task.created_at, updated_at=task.updated_at)


@router.post("/tasks/{task_id}/cancel", response_model=TaskDetailResponse)
def cancel_task_v2(task_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> TaskDetailResponse:
    task = db.get(Task, task_id)
    if task is None or task.owner_user_id != user_id:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status in {"QUEUED", "RUNNING"}:
        task.status = "CANCELLED"
        task.phase = "cancelled"
        db.commit()
        # 取消 ASR 任务时同步作废临时链接；不依赖前端再发一次请求。
        from app.modules.transcription.asr_tasks import cancel_job

        cancel_job(db, task)
    return get_task_v2(task_id, db, user_id)


@router.delete("/tasks/{task_id}", response_model=TaskDetailResponse)
def delete_task_v2(task_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> TaskDetailResponse:
    """Logical task deletion; workers observe CANCELLED before committing results."""
    task = db.get(Task, task_id)
    if task is None or task.owner_user_id != user_id:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status in {"QUEUED", "RUNNING"}:
        task.status = "CANCELLED"
        task.phase = "cancelled"
        task.error_code = "TASK_CANCELLED"
        task.error_message = "用户取消了任务"
        db.commit()
    return get_task_v2(task_id, db, user_id)


@router.get("/files/{file_id}/download")
def download_file_v2(file_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> FileResponse:
    version = db.get(SourceVersion, file_id)
    if version is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    source = db.get(Source, version.source_id)
    if source is None or source.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail="无权下载文件")
    if source.deleted_at is not None:
        raise HTTPException(status_code=404, detail="资料已删除")
    return FileResponse(version.storage_key, filename=version.file_name)
