from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def json_default() -> dict[str, Any]:
    return {}


def list_default() -> list[Any]:
    return []


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True, index=True)
    password_hash: Mapped[str | None] = mapped_column(String(512), nullable=True)
    display_name: Mapped[str] = mapped_column(String(200), default="研究者")
    role: Mapped[str] = mapped_column(String(30), default="user", index=True)
    status: Mapped[str] = mapped_column(String(30), default="active", index=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    privacy_policy_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    deletion_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    session_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    csrf_token_hash: Mapped[str] = mapped_column(String(128), default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AuthToken(Base):
    __tablename__ = "auth_tokens"

    token_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    purpose: Mapped[str] = mapped_column(String(40), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class UsageCounter(Base):
    __tablename__ = "usage_counters"
    __table_args__ = (UniqueConstraint("user_id", "usage_date", "quota_type", name="uq_usage_counter_user_date_type"),)

    usage_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    usage_date: Mapped[str] = mapped_column(String(10), index=True)
    quota_type: Mapped[str] = mapped_column(String(40), index=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class GlobalUsageCounter(Base):
    """Daily system-wide model call and token budget counter."""

    __tablename__ = "global_usage_counters"

    usage_date: Mapped[str] = mapped_column(String(10), primary_key=True)
    call_count: Mapped[int] = mapped_column(Integer, default=0)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SystemSetting(Base):
    __tablename__ = "system_settings"

    setting_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    setting_value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Project(Base):
    __tablename__ = "projects"

    project_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    topic: Mapped[str] = mapped_column(String(500), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(40), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CaseCollection(Base):
    __tablename__ = "case_collections"

    case_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    root_path: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="published")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class KnowledgeResource(Base):
    """发布清单中的系统资源，不与用户项目资料混用。"""

    __tablename__ = "knowledge_resources"
    __table_args__ = (UniqueConstraint("relative_path", "version", name="uq_knowledge_resource_path_version"),)

    resource_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    resource_scope: Mapped[str] = mapped_column(String(30), index=True)
    resource_type: Mapped[str] = mapped_column(String(60), index=True)
    relative_path: Mapped[str] = mapped_column(Text)
    collection_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    case_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    version: Mapped[str] = mapped_column(String(40), default="v1")
    permission_status: Mapped[str] = mapped_column(String(80), default="published")
    verification_status: Mapped[str] = mapped_column(String(40), default="PASSED")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    content_hash: Mapped[str] = mapped_column(String(128), default="")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class KnowledgeEntry(Base):
    """结构化知识条目；只有 enabled 条目才允许默认检索。"""

    __tablename__ = "knowledge_entries"
    __table_args__ = (UniqueConstraint("resource_id", "original_id", name="uq_knowledge_entry_original_id"),)

    entry_id: Mapped[str] = mapped_column(String(180), primary_key=True)
    resource_id: Mapped[str] = mapped_column(ForeignKey("knowledge_resources.resource_id"), index=True)
    resource_scope: Mapped[str] = mapped_column(String(30), index=True)
    entry_type: Mapped[str] = mapped_column(String(60), index=True)
    original_id: Mapped[str | None] = mapped_column(String(180), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    structured_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    source_location: Mapped[str] = mapped_column(String(300), default="")
    collection_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    case_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    permission_status: Mapped[str] = mapped_column(String(80), default="published")
    verification_status: Mapped[str] = mapped_column(String(40), default="PASSED")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("source_id", name="uq_sources_source_id"),)

    source_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    resource_scope: Mapped[str] = mapped_column(String(30), index=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.project_id"), nullable=True, index=True)
    case_id: Mapped[str | None] = mapped_column(ForeignKey("case_collections.case_id"), nullable=True, index=True)
    source_type: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(300))
    sensitivity: Mapped[str] = mapped_column(String(30), default="normal")
    permission_status: Mapped[str] = mapped_column(String(40), default="private")
    # Logical deletion keeps the original file and historical references in
    # controlled storage while removing the source from normal project views.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SourceVersion(Base):
    __tablename__ = "source_versions"

    source_version_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.source_id"), index=True)
    version_number: Mapped[int] = mapped_column(Integer, default=1)
    parent_version_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    derivative_type: Mapped[str] = mapped_column(String(40), default="original")
    file_name: Mapped[str] = mapped_column(String(500))
    storage_key: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(128), index=True)
    process_status: Mapped[str] = mapped_column(String(30), default="UPLOADED")
    review_status: Mapped[str] = mapped_column(String(30), default="NOT_REQUIRED")
    index_status: Mapped[str] = mapped_column(String(30), default="NOT_INDEXED")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Segment(Base):
    __tablename__ = "segments"

    segment_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    source_version_id: Mapped[str] = mapped_column(ForeignKey("source_versions.source_version_id"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    locator: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    original_text: Mapped[str] = mapped_column(Text)
    normalized_text: Mapped[str] = mapped_column(Text, default="")
    review_status: Mapped[str] = mapped_column(String(30), default="NOT_REQUIRED")
    index_version: Mapped[str | None] = mapped_column(String(80), nullable=True)


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"

    dataset_version_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    source_version_id: Mapped[str] = mapped_column(ForeignKey("source_versions.source_version_id"), index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.project_id"), nullable=True, index=True)
    case_id: Mapped[str | None] = mapped_column(ForeignKey("case_collections.case_id"), nullable=True, index=True)
    dictionary_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    file_path: Mapped[str] = mapped_column(Text)
    field_mapping: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    quality_report: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    # 阶段五：清洗产生新版本，绝不覆盖原始数据。派生版本记录父版本与处理规则。
    parent_dataset_version_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    data_hash: Mapped[str] = mapped_column(String(128), default="")
    cleaning_rules: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    variable_schema: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class StatResult(Base):
    __tablename__ = "stat_results"

    stat_result_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    dataset_version_id: Mapped[str] = mapped_column(ForeignKey("dataset_versions.dataset_version_id"), index=True)
    query_params: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    values: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    effective_n: Mapped[int] = mapped_column(Integer, default=0)
    denominator_definition: Mapped[str] = mapped_column(Text, default="")
    rule_version: Mapped[str] = mapped_column(String(80), default="v2.0")
    # 阶段五：方法、计划、诊断、软件版本与所属 AnalysisRun，保证可复算可追溯。
    method: Mapped[str] = mapped_column(String(80), default="")
    analysis_plan: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    diagnostics: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    software_versions: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    dataset_hash: Mapped[str] = mapped_column(String(128), default="")
    analysis_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"

    analysis_run_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    analysis_type: Mapped[str] = mapped_column(String(60))
    parent_analysis_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    input_versions: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    method: Mapped[str] = mapped_column(String(120), default="")
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    output_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    model_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    standard_snapshot: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    # 阶段一：把 AnalysisRun 与产生它的 Skill 执行记录关联起来（可为空）。
    skill_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    review_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Evidence(Base):
    __tablename__ = "evidence"

    evidence_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    source_version_id: Mapped[str] = mapped_column(ForeignKey("source_versions.source_version_id"), index=True)
    segment_id: Mapped[str | None] = mapped_column(ForeignKey("segments.segment_id"), nullable=True, index=True)
    stat_result_id: Mapped[str | None] = mapped_column(ForeignKey("stat_results.stat_result_id"), nullable=True, index=True)
    resource_scope: Mapped[str] = mapped_column(String(30), index=True)
    locator: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    quote: Mapped[str] = mapped_column(Text, default="")
    content_hash: Mapped[str] = mapped_column(String(128), default="")
    review_status: Mapped[str] = mapped_column(String(30), default="NOT_REQUIRED")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Artifact(Base):
    __tablename__ = "artifacts"

    artifact_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    artifact_type: Mapped[str] = mapped_column(String(60))
    title: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ArtifactVersion(Base):
    """成果的一个不可变版本。

    阶段六A 追加的列都只增不改：``source_kind`` / ``source_ref_id`` 说明这一版
    是从哪份设计稿或哪次分析运行生成的，``content_hash`` 固定正文指纹，
    ``verification_json`` 保存统一核验的逐项结果，审核人字段让「谁确认的」
    可以追溯。旧记录这些列为空，代码按空值兼容。
    """

    __tablename__ = "artifact_versions"

    artifact_version_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    artifact_id: Mapped[str] = mapped_column(ForeignKey("artifacts.artifact_id"), index=True)
    version_number: Mapped[int] = mapped_column(Integer, default=1)
    content_markdown: Mapped[str] = mapped_column(Text, default="")
    template_version: Mapped[str] = mapped_column(String(80), default="v2.0")
    input_versions: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    verification_status: Mapped[str] = mapped_column(String(30), default="NOT_CHECKED")
    review_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    export_paths: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    # design_document / analysis_run / manual
    source_kind: Mapped[str] = mapped_column(String(40), default="manual")
    source_ref_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    content_hash: Mapped[str] = mapped_column(String(128), default="")
    verification_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    reviewed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Task(Base):
    __tablename__ = "tasks"

    task_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.project_id"), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    task_type: Mapped[str] = mapped_column(String(80))
    input_versions: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    idempotency_key: Mapped[str] = mapped_column(String(180), index=True)
    status: Mapped[str] = mapped_column(String(30), default="QUEUED")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    phase: Mapped[str] = mapped_column(String(80), default="queued")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    result_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    trace_id: Mapped[str] = mapped_column(String(120), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    session_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.project_id"), nullable=True, index=True)
    case_id: Mapped[str | None] = mapped_column(ForeignKey("case_collections.case_id"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(300), default="新会话")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    message_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.session_id"), index=True)
    role: Mapped[str] = mapped_column(String(30))
    content: Mapped[str] = mapped_column(Text)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ResearchDesign(Base):
    """M1 研究设计工作区：一个项目一份，保存对话线索与最新方案。"""

    __tablename__ = "research_designs"
    __table_args__ = (UniqueConstraint("project_id", name="uq_research_design_project"),)

    design_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("chat_sessions.session_id"), nullable=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    brief_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    plan_markdown: Mapped[str] = mapped_column(Text, default="")
    plan_version: Mapped[int] = mapped_column(Integer, default=0)
    plan_status: Mapped[str] = mapped_column(String(30), default="empty")
    artifact_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ICHArchive(Base):
    """User-owned intangible cultural heritage archive draft/final record."""

    __tablename__ = "ich_archives"
    __table_args__ = (
        UniqueConstraint("uid", name="uq_ich_archive_uid"),
        UniqueConstraint("resource_code", name="uq_ich_archive_resource_code"),
    )

    archive_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.project_id"), nullable=True, index=True)
    uid: Mapped[str] = mapped_column(String(80), index=True)
    resource_code: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    project_name: Mapped[str] = mapped_column(String(300), default="")
    category_l1: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    category_l2: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(30), default="draft", index=True)
    review_status: Mapped[str] = mapped_column(String(40), default="待核验", index=True)
    review_flags: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    fields_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    source_ids: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    permissions_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    created_by: Mapped[str] = mapped_column(String(200), default="")
    reviewed_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    review_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    second_reviewer: Mapped[str | None] = mapped_column(String(200), nullable=True)
    second_review_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ICHOfficialRecord(Base):
    """Imported official recognition rows; one case may have many records."""

    __tablename__ = "ich_official_records"

    recognition_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(80), index=True)
    data_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    verification_status: Mapped[str] = mapped_column(String(40), default="待核验", index=True)
    source_hash: Mapped[str] = mapped_column(String(128), default="")
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ICHCaseMapping(Base):
    """Imported TP01-TP12 mapping, kept separate from public case profiles."""

    __tablename__ = "ich_case_mappings"

    case_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    uid: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    resource_code: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    data_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ICHResourceImport(Base):
    """Version/hash record for each supplied module resource file."""

    __tablename__ = "ich_resource_imports"

    resource_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    relative_path: Mapped[str] = mapped_column(String(300))
    sha256: Mapped[str] = mapped_column(String(128), default="")
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)


class ICHEvidenceRegistry(Base):
    """Imported evidence index; missing local attachments remain explicit."""

    __tablename__ = "ich_evidence_registry"

    evidence_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    data_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    attachment_present: Mapped[bool] = mapped_column(Boolean, default=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ICHFieldEvidence(Base):
    """Evidence link between a user archive field and an authorized source."""

    __tablename__ = "ich_field_evidence"

    field_evidence_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    archive_id: Mapped[str] = mapped_column(ForeignKey("ich_archives.archive_id"), index=True)
    field_name: Mapped[str] = mapped_column(String(120), index=True)
    source_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    source_version_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    quote: Mapped[str] = mapped_column(Text, default="")
    locator: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    evidence_type: Mapped[str] = mapped_column(String(60), default="原文摘录")
    locatable: Mapped[bool] = mapped_column(Boolean, default=False)
    field_status: Mapped[str] = mapped_column(String(40), default="已填-待核验")
    registered_by: Mapped[str] = mapped_column(String(200), default="")
    registered_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ICHFieldCandidate(Base):
    """AI or human candidate value awaiting a reviewer decision."""

    __tablename__ = "ich_field_candidates"

    candidate_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    archive_id: Mapped[str] = mapped_column(ForeignKey("ich_archives.archive_id"), index=True)
    field_name: Mapped[str] = mapped_column(String(120), index=True)
    candidate_value: Mapped[Any] = mapped_column(JSON, default=json_default)
    source_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    quote: Mapped[str] = mapped_column(Text, default="")
    generated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    candidate_status: Mapped[str] = mapped_column(String(30), default="待定", index=True)
    selected_value: Mapped[Any] = mapped_column(JSON, nullable=True)
    handled_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")


class ICHCodeCounter(Base):
    """Atomic counter per second-level category; numbers are never reused."""

    __tablename__ = "ich_code_counters"

    category_l2: Mapped[str] = mapped_column(String(20), primary_key=True)
    next_value: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ICHCodeHistory(Base):
    __tablename__ = "ich_code_history"

    history_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    archive_id: Mapped[str] = mapped_column(ForeignKey("ich_archives.archive_id"), index=True)
    old_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    new_code: Mapped[str] = mapped_column(String(20))
    effective_start: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    effective_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    operator: Mapped[str] = mapped_column(String(200), default="")


class ICHReviewRecord(Base):
    __tablename__ = "ich_review_records"

    review_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    archive_id: Mapped[str] = mapped_column(ForeignKey("ich_archives.archive_id"), index=True)
    action: Mapped[str] = mapped_column(String(50))
    reviewer: Mapped[str] = mapped_column(String(200), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# 阶段一：Skill 运行底座、权限与证据契约
# 这些表只做登记、审计和策略存储，不承担实际模型调用；执行入口在 app/skills。
# ---------------------------------------------------------------------------


class SkillVersion(Base):
    """Skill 的不可变版本登记。

    同一 ``skill_id + version`` 只允许登记一次；内容变化必须升版本号，
    以免历史 SkillRun 的输入快照失去意义。
    """

    __tablename__ = "skill_versions"
    __table_args__ = (UniqueConstraint("skill_id", "version", name="uq_skill_versions_skill_version"),)

    skill_version_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    skill_id: Mapped[str] = mapped_column(String(120), index=True)
    version: Mapped[str] = mapped_column(String(40), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    methodology: Mapped[str] = mapped_column(String(120), default="")
    source_url: Mapped[str] = mapped_column(Text, default="")
    source_commit: Mapped[str] = mapped_column(String(80), default="")
    license: Mapped[str] = mapped_column(String(120), default="")
    attribution: Mapped[str] = mapped_column(Text, default="")
    content_hash: Mapped[str] = mapped_column(String(128), index=True)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    # registered → enabled / disabled；revoked 表示许可或安全问题被下线。
    status: Mapped[str] = mapped_column(String(30), default="registered", index=True)
    review_note: Mapped[str] = mapped_column(Text, default="")
    reviewed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SkillRun(Base):
    """一次 Skill 执行的可追溯记录，包含输入快照与输出校验结果。"""

    __tablename__ = "skill_runs"

    skill_run_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    skill_version_id: Mapped[str] = mapped_column(ForeignKey("skill_versions.skill_version_id"), index=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.project_id"), nullable=True, index=True)
    analysis_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    task_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    status: Mapped[str] = mapped_column(String(40), default="PENDING", index=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_message: Mapped[str] = mapped_column(Text, default="")
    input_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    input_hash: Mapped[str] = mapped_column(String(128), default="")
    output_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    validation_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    tool_calls_json: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SourcePolicy(Base):
    """单份资料的出域、模型处理、展示授权。

    默认全部拒绝；项目级默认值只能更严格，不能放宽单份资料的策略。
    """

    __tablename__ = "source_policies"
    __table_args__ = (UniqueConstraint("source_id", name="uq_source_policies_source_id"),)

    policy_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.source_id"), index=True)
    consent_status: Mapped[str] = mapped_column(String(40), default="unknown")
    allow_cloud: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_llm: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_display: Mapped[bool] = mapped_column(Boolean, default=True)
    sensitivity: Mapped[str] = mapped_column(String(30), default="normal")
    retention_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    policy_version: Mapped[str] = mapped_column(String(40), default="v1")
    decided_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ExternalCallAudit(Base):
    """外部服务调用审计。

    只记录端点标识、请求哈希、状态、耗时与用量，不保存密钥和原始敏感内容。
    """

    __tablename__ = "external_call_audits"

    call_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    skill_run_id: Mapped[str | None] = mapped_column(ForeignKey("skill_runs.skill_run_id"), nullable=True, index=True)
    provider: Mapped[str] = mapped_column(String(80), index=True)
    operation: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(128), default="")
    provider_request_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="PENDING")
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usage_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    cost_estimate: Mapped[str] = mapped_column(String(120), default="")
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)



# ---------------------------------------------------------------------------
# 阶段二：文献题录导入与设计工作室
# ---------------------------------------------------------------------------


class LiteratureImportBatch(Base):
    """一次题录导入的批次记录。

    题录来源、检测到的格式、总条数与去重结果都留痕，便于事后回答
    「这批文献到底是怎么进来的」。
    """

    __tablename__ = "literature_import_batches"

    batch_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    file_name: Mapped[str] = mapped_column(String(500), default="")
    detected_format: Mapped[str] = mapped_column(String(30), default="")
    total_records: Mapped[int] = mapped_column(Integer, default=0)
    imported_count: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, default=0)
    # PARSED（已解析待确认）/ CONFIRMED（已入库）/ FAILED
    status: Mapped[str] = mapped_column(String(30), default="PARSED", index=True)
    warnings_json: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class LiteratureRecord(Base):
    """项目内的一条文献题录。

    ``verification_level`` 只允许四档（metadata_only / fulltext_imported /
    manually_verified / unverified），系统不得自行升档：只有人工核验才能把
    题录提升为 ``manually_verified``。
    """

    __tablename__ = "literature_records"

    record_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    batch_id: Mapped[str | None] = mapped_column(
        ForeignKey("literature_import_batches.batch_id"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(600), default="", index=True)
    authors_json: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    source_title: Mapped[str] = mapped_column(String(400), default="")
    volume: Mapped[str] = mapped_column(String(60), default="")
    issue: Mapped[str] = mapped_column(String(60), default="")
    pages: Mapped[str] = mapped_column(String(80), default="")
    doi: Mapped[str] = mapped_column(String(200), default="", index=True)
    isbn: Mapped[str] = mapped_column(String(60), default="")
    keywords_json: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    abstract: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[str] = mapped_column(String(30), default="")
    publication_type: Mapped[str] = mapped_column(String(50), default="")
    organization: Mapped[str] = mapped_column(String(300), default="")
    raw_format: Mapped[str] = mapped_column(String(30), default="")
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    # 去重键与指向被判定为重复的那条记录（保留原始条目，不静默丢弃）。
    dedupe_key: Mapped[str] = mapped_column(String(260), default="", index=True)
    duplicate_of: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    verification_level: Mapped[str] = mapped_column(String(30), default="metadata_only")
    # NOT_MATCHED / MATCHED / MANUAL；全文只做本地配对，不下载。
    fulltext_status: Mapped[str] = mapped_column(String(30), default="NOT_MATCHED")
    fulltext_source_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    fulltext_source_version_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    fulltext_file_name: Mapped[str] = mapped_column(String(500), default="")
    # 0–100 的整数匹配分，便于前端排序与人工判断。
    fulltext_match_score: Mapped[int] = mapped_column(Integer, default=0)
    review_note: Mapped[str] = mapped_column(Text, default="")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class LiteratureClaim(Base):
    """一条「文献支持某条论断」的核验记录（阶段六A）。

    设计约束：

    * 只有题录关联了**已授权全文**（``fulltext_source_version_id`` 指向本项目
      资料版本）时，系统才会去定位原文片段；
    * ``support_level`` 只是片段与论断的字面覆盖程度，不是「内容为真」的结论，
      更不等于已核实——``verified`` 恒为 False，最终由人工确认；
    * ``status`` 记录流程位置：NO_FULLTEXT / LOCATED / AI_ASSISTED /
      MANUALLY_CONFIRMED / MANUALLY_REJECTED；
    * 每条都保存定位符（片段在原文中的序号与字符区间），可以点回原文。
    """

    __tablename__ = "literature_claims"

    claim_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    record_id: Mapped[str | None] = mapped_column(
        ForeignKey("literature_records.record_id"), nullable=True, index=True
    )
    claim_text: Mapped[str] = mapped_column(Text, default="")
    normalized_claim: Mapped[str] = mapped_column(Text, default="")
    citation_label: Mapped[str] = mapped_column(String(400), default="")
    # NO_FULLTEXT / LOCATED / AI_ASSISTED / MANUALLY_CONFIRMED / MANUALLY_REJECTED
    status: Mapped[str] = mapped_column(String(40), default="NO_FULLTEXT", index=True)
    # none / weak / partial / strong
    support_level: Mapped[str] = mapped_column(String(20), default="none")
    support_score: Mapped[float] = mapped_column(Float, default=0.0)
    snippet: Mapped[str] = mapped_column(Text, default="")
    snippet_locator: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    fulltext_source_version_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ai_assessment: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    reviewer_note: Mapped[str] = mapped_column(Text, default="")
    reviewed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class DesignDocument(Base):
    """设计工作室的当前稿。

    一个项目的一种设计类型只有一份当前稿；历史稿在
    ``DesignDocumentVersion`` 中按版本保留，供访谈设计的版本修订追溯。
    """

    __tablename__ = "design_documents"
    __table_args__ = (
        UniqueConstraint("project_id", "design_type", name="uq_design_documents_project_type"),
    )

    document_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    # research / interview / survey / mixed
    design_type: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    current_version: Mapped[int] = mapped_column(Integer, default=0)
    # draft / generated / edited / reviewed
    status: Mapped[str] = mapped_column(String(30), default="draft")
    # PENDING / APPROVED / NEEDS_REVISION：AI 生成结果一律待人工审核。
    review_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    reviewed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_note: Mapped[str] = mapped_column(Text, default="")
    skill_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    content_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    markdown: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class DesignDocumentVersion(Base):
    """设计稿的不可变版本，支持「生成 → 人工修改 → 再修订」的完整链条。"""

    __tablename__ = "design_document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version_number", name="uq_design_document_versions_number"),
    )

    version_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("design_documents.document_id"), index=True)
    version_number: Mapped[int] = mapped_column(Integer, default=1)
    content_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    markdown: Mapped[str] = mapped_column(Text, default="")
    # generated / manual_edit / revision
    change_source: Mapped[str] = mapped_column(String(30), default="generated")
    change_note: Mapped[str] = mapped_column(Text, default="")
    skill_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    review_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# 阶段三：多媒体资料与转写
# 原始媒体始终以 SourceVersion 为主版本；这里的表只保存派生物与转写结果，
# 不复制原始版本语义，也不保存任何供应商密钥。
# ---------------------------------------------------------------------------


class MediaAsset(Base):
    """派生媒体文件（16 kHz 音频、缩略图、关键帧）。

    原始音视频不进入本表：它已经由 ``sources`` / ``source_versions`` 承载，
    并且原文件永远不会被派生物覆盖。
    """

    __tablename__ = "media_assets"

    media_asset_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.project_id"), nullable=True, index=True)
    source_version_id: Mapped[str] = mapped_column(
        ForeignKey("source_versions.source_version_id"), index=True
    )
    # audio_16k / thumbnail / keyframe
    asset_kind: Mapped[str] = mapped_column(String(40), index=True)
    storage_key: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(String(120), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sha256: Mapped[str] = mapped_column(String(128), default="")
    # READY / FAILED / PURGED（临时派生物按保留策略清理后仍保留记录）
    status: Mapped[str] = mapped_column(String(30), default="READY", index=True)
    engine: Mapped[str] = mapped_column(String(80), default="")
    media_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Transcript(Base):
    """转写稿版本。

    ``asr_raw``（自动转写）、``manual_revision``（人工修订）、``dialect_translation``
    （方言转译）三类各自独立成版本，后者以 ``parent_transcript_id`` 指向被修订/被
    转译的那一版，永不原地覆盖。
    """

    __tablename__ = "transcripts"
    __table_args__ = (
        UniqueConstraint("source_version_id", "transcript_kind", "version_number",
                         name="uq_transcripts_source_kind_version"),
    )

    transcript_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    source_version_id: Mapped[str] = mapped_column(
        ForeignKey("source_versions.source_version_id"), index=True
    )
    parent_transcript_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    transcript_kind: Mapped[str] = mapped_column(String(40), default="asr_raw", index=True)
    version_number: Mapped[int] = mapped_column(Integer, default=1)
    provider: Mapped[str] = mapped_column(String(60), default="")
    provider_task_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    engine_model: Mapped[str] = mapped_column(String(120), default="")
    language: Mapped[str] = mapped_column(String(40), default="zh")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    segment_count: Mapped[int] = mapped_column(Integer, default=0)
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    # {"0": "访谈者", "1": "受访者 A"} —— 只做角色别名，不存真实身份。
    speaker_aliases_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    # DRAFT / PENDING_REVIEW / APPROVED / NEEDS_REVISION
    review_status: Mapped[str] = mapped_column(String(30), default="PENDING_REVIEW")
    reviewed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class TranscriptSegment(Base):
    """句级转写片段，保留词级时间戳与匿名说话人编号。"""

    __tablename__ = "transcript_segments"

    segment_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    transcript_id: Mapped[str] = mapped_column(ForeignKey("transcripts.transcript_id"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    start_ms: Mapped[int] = mapped_column(Integer, default=0)
    end_ms: Mapped[int] = mapped_column(Integer, default=0)
    # 供应商返回的匿名编号（0/1/…），真实身份只能由研究者手工填写别名。
    speaker_label: Mapped[str] = mapped_column(String(40), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    words_json: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    review_status: Mapped[str] = mapped_column(String(30), default="NOT_REVIEWED")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AsrJob(Base):
    """一次 ASR 提交。

    ``task_id`` 指向内部 Task（主键始终是我们自己的 UUID），腾讯云 TaskId 只作为
    可重复的外部引用保存，绝不当作主键。
    """

    __tablename__ = "asr_jobs"

    asr_job_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    source_version_id: Mapped[str] = mapped_column(String(120), index=True)
    media_asset_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    transcript_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider: Mapped[str] = mapped_column(String(60), default="tencent")
    engine: Mapped[str] = mapped_column(String(60), default="")
    # QUEUED / SUBMITTED / PROCESSING / SUCCEEDED / FAILED / CANCELLED / EXPIRED
    status: Mapped[str] = mapped_column(String(30), default="QUEUED", index=True)
    provider_task_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    poll_count: Mapped[int] = mapped_column(Integer, default=0)
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 提交前的预算快照：免费额度上限、本月已用、本次预计分钟数。
    budget_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    # 短时签名下载 token 的标识；任务结束即失效，不保留可复用凭据。
    token_jti: Mapped[str | None] = mapped_column(String(80), nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_message: Mapped[str] = mapped_column(Text, default="")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ---------------------------------------------------------------------------
# 阶段四：专业质性分析（编码手册、片段编码、人工裁决、主题、备忘录）
# ---------------------------------------------------------------------------


class Codebook(Base):
    """编码手册（当前稿 + 版本线）。

    一个项目一个方法取向一份当前手册；历史版本在 ``CodebookVersion`` 中按版本保留。
    每次实质变更（代码增删、定义实质变化、合并/拆分）升版本并留差异与原因。
    """

    __tablename__ = "codebooks"
    __table_args__ = (
        UniqueConstraint("project_id", "method_orientation", name="uq_codebooks_project_method"),
    )

    codebook_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    method_orientation: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    current_version: Mapped[int] = mapped_column(Integer, default=0)
    review_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    reviewed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CodebookVersion(Base):
    """编码手册的一个版本快照。代码定义存于 ``codes_json``，差异与原因留痕。"""

    __tablename__ = "codebook_versions"

    codebook_version_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    codebook_id: Mapped[str] = mapped_column(ForeignKey("codebooks.codebook_id"), index=True)
    version_number: Mapped[int] = mapped_column(Integer)
    codes_json: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    change_summary: Mapped[str] = mapped_column(Text, default="")
    change_reason: Mapped[str] = mapped_column(Text, default="")
    segments_to_recode: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class CodingSession(Base):
    """一次质性编码分析会话。"""

    __tablename__ = "coding_sessions"

    session_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), index=True)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    codebook_id: Mapped[str | None] = mapped_column(ForeignKey("codebooks.codebook_id"), nullable=True, index=True)
    method_orientation: Mapped[str] = mapped_column(String(40), index=True)
    coding_strategy: Mapped[str] = mapped_column(String(30), default="hybrid")
    epistemological_stance: Mapped[str] = mapped_column(String(40), default="")
    second_coder_available: Mapped[bool] = mapped_column(Boolean, default=False)
    source_version_ids_json: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    window_max_chars: Mapped[int] = mapped_column(Integer, default=0)
    segment_windows: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    uncovered_scope: Mapped[str] = mapped_column(Text, default="")
    analysis_scope_note: Mapped[str] = mapped_column(Text, default="")
    # 逐窗生成进度：计划/完成/失败窗口分别留痕，含重试次数与预算使用，
    # 不把「已规划窗口」等同于「已完成全文分析」。
    generation_progress: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    review_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    skill_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CodingEntry(Base):
    """片段级编码条目（一条 = 一个 (segment, code) 组合）。"""

    __tablename__ = "coding_entries"

    entry_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("coding_sessions.session_id"), index=True)
    codebook_version_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    code_key: Mapped[str] = mapped_column(String(120), index=True)
    segment_id: Mapped[str] = mapped_column(String(120), index=True)
    source_version_id: Mapped[str] = mapped_column(String(120), index=True)
    quote: Mapped[str] = mapped_column(Text, default="")
    content_hash: Mapped[str] = mapped_column(String(128), default="")
    start_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    origin: Mapped[str] = mapped_column(String(20), default="ai")  # ai / human
    rationale: Mapped[str] = mapped_column(Text, default="")
    review_status: Mapped[str] = mapped_column(String(30), default="PENDING", index=True)
    # AI 生成落库追踪：generation_key 标识一次生成运行，dedupe_key 防止重复提交
    # 生成重复条目；人工审核状态一旦产生，任何重复生成都不得覆盖。
    generation_key: Mapped[str] = mapped_column(String(120), default="", index=True)
    dedupe_key: Mapped[str] = mapped_column(String(128), default="", index=True)
    window_index: Mapped[int] = mapped_column(Integer, default=0)
    edited_code_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    edited_quote: Mapped[str] = mapped_column(Text, default="")
    reviewed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CodingOperation(Base):
    """编码条目的操作历史（append-only）。"""

    __tablename__ = "coding_operations"

    operation_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    entry_id: Mapped[str] = mapped_column(ForeignKey("coding_entries.entry_id"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("coding_sessions.session_id"), index=True)
    action: Mapped[str] = mapped_column(String(30))  # accept / edit / reject / merge / split
    before_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    after_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=json_default)
    operated_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ThemeRecord(Base):
    """主题：编码之上的解释性主张。"""

    __tablename__ = "theme_records"

    theme_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("coding_sessions.session_id"), index=True)
    theme_key: Mapped[str] = mapped_column(String(120), index=True)
    name: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str] = mapped_column(Text, default="")
    thick_description: Mapped[str] = mapped_column(Text, default="")
    supporting_codes: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    counter_examples_json: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    coverage_source_ids: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    relations: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    review_status: Mapped[str] = mapped_column(String(30), default="PENDING")
    reviewed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AnalysisMemo(Base):
    """分析备忘录。"""

    __tablename__ = "analysis_memos"

    memo_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("coding_sessions.session_id"), index=True)
    memo_key: Mapped[str] = mapped_column(String(120))
    content: Mapped[str] = mapped_column(Text)
    linked_codes: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    linked_segments: Mapped[list[Any]] = mapped_column(JSON, default=list_default)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
