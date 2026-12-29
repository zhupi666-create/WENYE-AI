"""质性编码分析接口（阶段四）。

编码手册、编码会话、片段编码、人工裁决、主题、备忘录与导出。
所有生成类接口先做授权校验再调用模型；人工裁决接口纯本地、append-only。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_user_id
from app.modules.qualitative_coding import engine, service
from app.modules.qualitative_coding.service import QualitativeError
from app.services.quota import record_tokens, reserve_quota

router = APIRouter(prefix="/api/v1", tags=["qualitative-coding"])


def _raise(exc: QualitativeError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"error_code": exc.code, "message": exc.message},
    ) from exc


# --------------------------------------------------------------------------- #
# 编码手册
# --------------------------------------------------------------------------- #


class CodebookCreate(BaseModel):
    method_orientation: Literal[
        "thematic_analysis", "constructivist_grounded_theory", "framework_analysis"
    ] = "thematic_analysis"


class CodebookSave(BaseModel):
    codes: list[dict[str, Any]] = Field(default_factory=list)
    change_summary: str = ""
    change_reason: str = ""
    segments_to_recode: list[str] = Field(default_factory=list)


@router.get("/projects/{project_id}/codebooks/{method_orientation}")
def get_codebook(
    project_id: str,
    method_orientation: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        book = service.get_or_create_codebook(
            db, project_id=project_id, user_id=user_id, method_orientation=method_orientation
        )
        db.commit()
        return service.codebook_payload(db, book)
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/codebooks/{codebook_id}/versions")
def save_codebook(
    codebook_id: str,
    request: CodebookSave,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        result = service.save_codebook(
            db,
            codebook_id=codebook_id,
            user_id=user_id,
            codes=request.codes,
            change_summary=request.change_summary,
            change_reason=request.change_reason,
            segments_to_recode=request.segments_to_recode,
        )
        db.commit()
        return result
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/codebooks/{codebook_id}/versions")
def list_codebook_versions(
    codebook_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return {"items": service.list_codebook_versions(db, codebook_id)}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


# --------------------------------------------------------------------------- #
# 编码会话
# --------------------------------------------------------------------------- #


class SessionCreate(BaseModel):
    method_orientation: Literal[
        "thematic_analysis", "constructivist_grounded_theory", "framework_analysis"
    ] = "thematic_analysis"
    coding_strategy: Literal["inductive", "deductive", "hybrid"] = "hybrid"
    epistemological_stance: str = ""
    second_coder_available: bool = False
    source_version_ids: list[str] = Field(min_length=1)
    codebook_id: str = ""
    window_max_chars: int = Field(default=0, ge=0)
    analysis_scope_note: str = ""


class GenerateRequest(BaseModel):
    research_question: str = ""
    codebook_id: str = ""
    # 失败窗口重试：只重跑未完成窗口与主题综合，已完成窗口和人工裁决不动。
    retry_failed: bool = False
    # 单次运行的模型调用预算，防止长访谈无上限调用。
    max_model_calls: int = Field(default=30, ge=1, le=100)


@router.post("/projects/{project_id}/coding-sessions")
def create_coding_session(
    project_id: str,
    request: SessionCreate,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        session = service.create_session(
            db,
            project_id=project_id,
            user_id=user_id,
            codebook_id=request.codebook_id or None,
            method_orientation=request.method_orientation,
            coding_strategy=request.coding_strategy,
            epistemological_stance=request.epistemological_stance,
            second_coder_available=request.second_coder_available,
            source_version_ids=request.source_version_ids,
            window_max_chars=request.window_max_chars,
            analysis_scope_note=request.analysis_scope_note,
        )
        db.commit()
        return service.session_payload(db, session)
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/projects/{project_id}/coding-sessions")
def list_coding_sessions(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> list[dict[str, Any]]:
    """列出项目内编码会话；混合方法整合需要据此选择质性与定量两条链。"""

    try:
        return service.list_sessions(db, project_id=project_id, user_id=user_id)
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/coding-sessions/{session_id}")
def get_coding_session(
    session_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        session = service.get_session(db, session_id, user_id)
        return service.session_payload(db, session)
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


async def _run_generation(
    session_id: str, request: GenerateRequest, db: Session, user_id: str, *, retry_failed: bool
) -> dict[str, Any]:
    """会话级生成：逐窗模型调用 + 自动落库 + 跨窗汇总（进度由会话持久化）。"""
    session = service.get_session(db, session_id, user_id)
    reserve_quota(db, user_id, "ai_request")
    if request.codebook_id and not session.codebook_id:
        session.codebook_id = request.codebook_id
        db.flush()
    result = await engine.generate_session_coding(
        db,
        session_id=session_id,
        user_id=user_id,
        research_question=request.research_question,
        usage_recorder=lambda count: record_tokens(db, user_id, "ai_request", count),
        retry_failed=retry_failed,
        max_model_calls=request.max_model_calls,
    )
    return result


@router.post("/coding-sessions/{session_id}/generate")
async def generate_coding_session(
    session_id: str,
    request: GenerateRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """对会话所选资料逐窗生成；结果经契约/证据校验自动落库为待审核。"""
    try:
        return await _run_generation(session_id, request, db, user_id, retry_failed=request.retry_failed)
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/coding-sessions/{session_id}/generate/retry")
async def retry_failed_windows(
    session_id: str,
    request: GenerateRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """仅重试失败窗口与未完成的主题综合；已成功窗口与人工审核结果不动。"""
    try:
        return await _run_generation(session_id, request, db, user_id, retry_failed=True)
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


# --------------------------------------------------------------------------- #
# 编码条目与人工裁决
# --------------------------------------------------------------------------- #


class EntriesAdd(BaseModel):
    entries: list[dict[str, Any]]
    origin: Literal["ai", "human"] = "ai"


class ReviewRequest(BaseModel):
    action: Literal["accept", "edit", "reject"]
    edited_code_key: str = ""
    edited_quote: str = ""
    note: str = ""


class MergeRequest(BaseModel):
    entry_ids: list[str] = Field(min_length=2)
    note: str = ""


class SplitRequest(BaseModel):
    new_code_key: str
    new_quote: str
    note: str = ""


@router.post("/coding-sessions/{session_id}/entries")
def add_coding_entries(
    session_id: str,
    request: EntriesAdd,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        entries = service.add_entries(
            db,
            session_id=session_id,
            user_id=user_id,
            entries=request.entries,
            origin=request.origin,
        )
        db.commit()
        return {"items": entries}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/coding-sessions/{session_id}/segments")
def list_session_segments(
    session_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """工作台原文栏：按会话选稿解析转写段（优先人工校订审核通过稿）。"""
    try:
        return {"items": service.session_segments(db, session_id, user_id)}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/coding-sessions/{session_id}/entries")
def list_coding_entries(
    session_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return {"items": service.list_entries(db, session_id, user_id)}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/coding-entries/{entry_id}/review")
def review_coding_entry(
    entry_id: str,
    request: ReviewRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        result = service.review_entry(
            db,
            entry_id=entry_id,
            user_id=user_id,
            action=request.action,
            edited_code_key=request.edited_code_key,
            edited_quote=request.edited_quote,
            note=request.note,
        )
        db.commit()
        return result
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/coding-entries/merge")
def merge_coding_entries(
    request: MergeRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        result = service.merge_entries(
            db, entry_ids=request.entry_ids, user_id=user_id, note=request.note
        )
        db.commit()
        return result
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/coding-entries/{entry_id}/split")
def split_coding_entry(
    entry_id: str,
    request: SplitRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        result = service.split_entry(
            db,
            entry_id=entry_id,
            user_id=user_id,
            new_code_key=request.new_code_key,
            new_quote=request.new_quote,
            note=request.note,
        )
        db.commit()
        return result
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/coding-entries/{entry_id}/history")
def entry_history(
    entry_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return {"items": service.entry_history(db, entry_id, user_id)}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


# --------------------------------------------------------------------------- #
# 主题与备忘录
# --------------------------------------------------------------------------- #


class ThemesSave(BaseModel):
    themes: list[dict[str, Any]]


class MemosSave(BaseModel):
    memos: list[dict[str, Any]]


class ThemeReview(BaseModel):
    review_status: Literal["PENDING", "APPROVED", "NEEDS_REVISION"]
    note: str = ""


@router.post("/coding-sessions/{session_id}/themes")
def save_themes(
    session_id: str,
    request: ThemesSave,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        themes = service.upsert_themes(db, session_id=session_id, user_id=user_id, themes=request.themes)
        db.commit()
        return {"items": themes}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/coding-sessions/{session_id}/themes")
def list_themes(
    session_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return {"items": service.list_themes(db, session_id, user_id)}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/themes/{theme_id}/review")
def review_theme(
    theme_id: str,
    request: ThemeReview,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        result = service.review_theme(
            db, theme_id=theme_id, user_id=user_id, review_status=request.review_status, note=request.note
        )
        db.commit()
        return result
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.post("/coding-sessions/{session_id}/memos")
def save_memos(
    session_id: str,
    request: MemosSave,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        memos = service.upsert_memos(db, session_id=session_id, user_id=user_id, memos=request.memos)
        db.commit()
        return {"items": memos}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/coding-sessions/{session_id}/memos")
def list_memos(
    session_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        return {"items": service.list_memos(db, session_id, user_id)}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover


@router.get("/coding-sessions/{session_id}/export")
def export_coding_report(
    session_id: str,
    fmt: Literal["markdown", "json"] = "markdown",
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    try:
        content, media_type = service.export_report(db, session_id, user_id, fmt=fmt)
        return {"format": fmt, "media_type": media_type, "content": content}
    except QualitativeError as exc:
        _raise(exc)
        raise  # pragma: no cover
