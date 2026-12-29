from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> datetime:
    return datetime.now(UTC)


class SourceType(StrEnum):
    interview = "interview"
    questionnaire = "questionnaire"
    local_history = "local_history"
    literature = "literature"
    other = "other"


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    topic: str = Field(default="", max_length=500)
    description: str = Field(default="", max_length=2000)


class ProjectRead(ProjectCreate):
    project_id: str
    status: str = "active"
    created_at: datetime
    updated_at: datetime
    source_count: int = 0

    model_config = ConfigDict(from_attributes=True)


class SourceCreate(BaseModel):
    source_type: SourceType
    title: str = Field(min_length=1, max_length=300)
    file_name: str | None = None
    content: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)


class SourceRead(BaseModel):
    source_id: str
    project_id: str
    source_type: SourceType
    title: str
    file_name: str | None = None
    status: str = "uploaded"
    version: int = 1
    segment_count: int = 0
    created_at: datetime
    updated_at: datetime


class SegmentRead(BaseModel):
    segment_id: str
    source_id: str
    source_version: int
    ordinal: int
    text: str
    locator: dict[str, int | str] = Field(default_factory=dict)


class EvidenceRead(BaseModel):
    evidence_id: str
    source_id: str
    source_title: str
    segment_id: str
    locator: dict[str, int | str]
    quote: str
    score: float


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=8, ge=1, le=30)


class SearchResponse(BaseModel):
    query: str
    results: list[EvidenceRead]
    total: int


class AgentRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    limit: int = Field(default=6, ge=1, le=20)


class AgentResponse(BaseModel):
    question: str
    answer: str
    evidence: list[EvidenceRead]
    coverage: str
    provider: str


class TaskAccepted(BaseModel):
    task_id: str
    status: str


class TaskRead(BaseModel):
    task_id: str
    task_type: str
    status: str
    progress: int
    message: str
    error: str | None = None
    created_at: datetime
    updated_at: datetime


class SourceRecord(SourceRead):
    content: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)
    stored_path: str | None = None
    segments: list[SegmentRead] = Field(default_factory=list)


def new_project(payload: ProjectCreate) -> ProjectRead:
    now = utc_now()
    return ProjectRead(
        project_id=f"prj_{uuid4().hex[:12]}",
        name=payload.name,
        topic=payload.topic,
        description=payload.description,
        created_at=now,
        updated_at=now,
    )
