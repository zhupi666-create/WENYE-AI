from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ICHArchiveCreateRequest(BaseModel):
    project_id: str | None = None
    project_name: str = ""
    title: str = Field(min_length=1, max_length=300)
    source_ids: list[str] = Field(default_factory=list)
    case_id: str | None = None
    category_l1: str | None = None
    category_l2: str | None = None
    fields: dict[str, Any] = Field(default_factory=dict)
    permissions: dict[str, Any] = Field(default_factory=dict)


class ICHAiDraftRequest(BaseModel):
    """AI-assisted entry: one authorized source is classified and extracted."""

    project_id: str | None = None
    source_ids: list[str] = Field(min_length=1, max_length=1)
    title: str = Field(default="", max_length=300)
    case_id: str | None = None
    permissions: dict[str, Any] = Field(default_factory=dict)


class ICHArchiveUpdateRequest(BaseModel):
    fields: dict[str, Any] | None = None
    category_l1: str | None = None
    category_l2: str | None = None
    permissions: dict[str, Any] | None = None
    review_flags: list[str] | None = None


class ICHExtractRequest(BaseModel):
    title: str = ""


class ICHEvidenceRequest(BaseModel):
    field_name: str = Field(min_length=1, max_length=120)
    source_id: str | None = None
    quote: str = ""
    locator: dict[str, Any] = Field(default_factory=dict)
    evidence_type: str = "原文摘录"


class ICHReviewRequest(BaseModel):
    review_status: str = Field(min_length=1, max_length=40)
    review_flags: list[str] = Field(default_factory=list)
    note: str = ""
    second_reviewer: str | None = None


class ICHCandidateDecisionRequest(BaseModel):
    action: str = Field(pattern="^(accept|reject)$")
    selected_value: Any = None
    reason: str = ""
