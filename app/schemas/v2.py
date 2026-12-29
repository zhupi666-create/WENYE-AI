from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ResourceScope(StrEnum):
    professional = "professional"
    case = "case"
    project = "project"


class ProcessStatus(StrEnum):
    uploaded = "UPLOADED"
    processing = "PROCESSING"
    ready = "READY"
    failed = "FAILED"


class ReviewStatus(StrEnum):
    not_required = "NOT_REQUIRED"
    pending = "PENDING"
    approved = "APPROVED"
    rejected = "REJECTED"


class IndexStatus(StrEnum):
    not_required = "NOT_REQUIRED"
    not_indexed = "NOT_INDEXED"
    indexing = "INDEXING"
    indexed = "INDEXED"
    stale = "STALE"
    failed = "FAILED"


class TaskStatus(StrEnum):
    queued = "QUEUED"
    running = "RUNNING"
    succeeded = "SUCCEEDED"
    failed = "FAILED"
    cancelled = "CANCELLED"


class VerificationStatus(StrEnum):
    not_checked = "NOT_CHECKED"
    passed = "PASSED"
    needs_review = "NEEDS_REVIEW"
    stale = "STALE"


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    topic: str = Field(default="", max_length=500)
    description: str = Field(default="", max_length=5000)


class ProjectUpdateRequest(BaseModel):
    """Partial project edit; omitted fields stay untouched."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    topic: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=5000)


class ProjectResponse(BaseModel):
    project_id: str
    owner_user_id: str
    name: str
    topic: str
    description: str
    status: str
    source_count: int = 0
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SourceCreateRequest(BaseModel):
    resource_scope: ResourceScope = ResourceScope.project
    source_type: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=300)
    case_id: str | None = None
    sensitivity: str = "normal"
    permission_status: str = "private"

    @model_validator(mode="after")
    def validate_scope(self) -> "SourceCreateRequest":
        if self.resource_scope == ResourceScope.case and not self.case_id:
            raise ValueError("case 资料必须提供 case_id")
        if self.resource_scope != ResourceScope.case and self.case_id:
            raise ValueError("只有 case 资料可以提供 case_id")
        if self.resource_scope == ResourceScope.professional:
            self.permission_status = "published"
        return self


class SourceResponse(BaseModel):
    source_id: str
    resource_scope: str
    project_id: str | None
    case_id: str | None
    source_type: str
    title: str
    sensitivity: str
    permission_status: str
    latest_version_id: str | None = None
    created_at: datetime


class SourceVersionResponse(BaseModel):
    source_version_id: str
    source_id: str
    version_number: int
    derivative_type: str
    file_name: str
    content_hash: str
    process_status: str
    review_status: str
    index_status: str
    segment_count: int = 0
    file_size: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ChatSessionCreateRequest(BaseModel):
    project_id: str | None = None
    case_id: str | None = None
    title: str = "新会话"


class ChatSessionResponse(BaseModel):
    session_id: str
    owner_user_id: str
    project_id: str | None
    case_id: str | None
    title: str
    created_at: datetime


class ChatMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=12000)
    project_id: str | None = None
    selected_source_ids: list[str] = Field(default_factory=list)
    case_id: str | None = None
    requested_action: str | None = None


class ResearchDesignMessageRequest(BaseModel):
    """研究设计工作区的一轮对话；action 由界面按钮显式指定，默认自动判断。"""

    message: str = Field(min_length=1, max_length=12000)
    action: Literal["auto", "generate", "regenerate", "refine_section", "ask"] = "auto"
    section: str | None = Field(default=None, max_length=40)


class ResearchDesignUpdateRequest(BaseModel):
    plan_markdown: str = Field(default="", max_length=80000)
    title: str | None = Field(default=None, max_length=300)


class EvidenceItem(BaseModel):
    evidence_id: str
    resource_scope: str
    source_id: str | None = None
    source_version_id: str | None = None
    segment_id: str | None = None
    stat_result_id: str | None = None
    locator: dict[str, Any] = Field(default_factory=dict)
    quote: str = ""
    review_status: str = "NOT_REQUIRED"
    citation_index: int | None = None
    source_title: str | None = None
    file_name: str | None = None


class AgentResult(BaseModel):
    intent: str
    module: str
    execution: Literal["sync", "async"] = "sync"
    answer_mode: str
    answer: str
    result_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    missing_inputs: list[str] = Field(default_factory=list)
    review_status: str = "NOT_REQUIRED"
    trace_id: str
    task_id: str | None = None
    analysis_scope: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None


class ChatMessageResponse(BaseModel):
    message_id: str
    session_id: str
    role: str
    result: AgentResult | None = None
    content: str
    created_at: datetime


class AnalysisCreateRequest(BaseModel):
    analysis_type: Literal["qualitative", "quantitative", "multi_source", "research_guidance"]
    source_version_ids: list[str] = Field(default_factory=list)
    dataset_version_id: str | None = None
    research_question: str = Field(min_length=1, max_length=2000)
    method: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)
    # ``raw`` recomputes statistics from XLSX/CSV with pandas; ``report`` reads an
    # already-aggregated Markdown statistics report and never invents raw records.
    questionnaire_mode: Literal["raw", "report"] = "raw"


class AnalysisResponse(BaseModel):
    analysis_run_id: str
    project_id: str
    analysis_type: str
    input_versions: list[str]
    output: dict[str, Any]
    review_status: str
    created_at: datetime
    updated_at: datetime | None = None
    standard_snapshot: list[dict[str, Any]] | None = None


class StatQueryRequest(BaseModel):
    dataset_version_id: str
    measure: Literal["count", "frequency", "percentage", "mean", "median"]
    field: str
    filters: list[dict[str, Any]] = Field(default_factory=list)
    group_by: list[str] = Field(default_factory=list)
    missing_policy: str = "dictionary_default"


class StatResultResponse(BaseModel):
    stat_result_id: str
    dataset_version_id: str
    query_params: dict[str, Any]
    values: dict[str, Any]
    effective_n: int
    denominator_definition: str
    rule_version: str
    created_at: datetime


class ArtifactCreateRequest(BaseModel):
    artifact_type: Literal["interview_minutes", "research_profile", "analysis_report", "fieldwork_report", "interview_report", "questionnaire_report", "research_design"]
    title: str = Field(min_length=1, max_length=300)
    analysis_run_ids: list[str] = Field(default_factory=list)
    generation_request: str = Field(default="", max_length=4000)


class ArtifactResponse(BaseModel):
    artifact_id: str
    project_id: str
    artifact_type: str
    title: str
    created_at: datetime
    latest_version_id: str | None = None
    latest_version_number: int | None = None
    review_status: str | None = None
    verification_status: str | None = None
    updated_at: datetime | None = None


class ArtifactVersionResponse(BaseModel):
    artifact_version_id: str
    artifact_id: str
    version_number: int
    content_markdown: str
    verification_status: str
    review_status: str
    export_paths: dict[str, Any]
    created_at: datetime


class AnalysisUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=300)
    output: dict[str, Any] | None = None
    review_status: str | None = None


class ArtifactUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    content_markdown: str | None = None
    review_status: str | None = None


class ArtifactGenerateRequest(BaseModel):
    analysis_run_ids: list[str] = Field(default_factory=list)
    generation_request: str = Field(default="", max_length=4000)
    content_markdown: str = ""


class TaskResponse(BaseModel):
    task_id: str
    status: str
    status_url: str
    trace_id: str


class TaskDetailResponse(BaseModel):
    task_id: str
    task_type: str
    status: str
    progress: int
    phase: str = "queued"
    attempt_count: int = 0
    result_id: str | None
    error_code: str | None
    error_message: str | None
    trace_id: str
    created_at: datetime
    updated_at: datetime


class CaseResponse(BaseModel):
    case_id: str
    title: str
    root_path: str
    status: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="研究者", min_length=1, max_length=200)
    accept_terms: bool = False
    privacy_policy_version: str = ""


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class PasswordResetRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class PasswordResetConfirmRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    new_password: str = Field(min_length=8, max_length=128)


class ProfileUpdateRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)


class AdminUserStatusRequest(BaseModel):
    status: Literal["active", "disabled"]


class AdminRegistrationRequest(BaseModel):
    enabled: bool


class AdminInviteRequest(BaseModel):
    login_name: str = Field(min_length=3, max_length=80)
    display_name: str = Field(default="评委", min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=128)


class AdminJudgeConfigRequest(BaseModel):
    enabled: bool | None = None
    login_name: str | None = Field(default=None, min_length=3, max_length=80)
    password: str | None = Field(default=None, min_length=8, max_length=128)
