"""转写稿：自动转写、人工修订、方言转译、说话人别名与导出。

三类稿件严格分离，后者以 ``parent_transcript_id`` 指向被修订/被转译的那一版：

```
asr_raw（自动转写，只读）
  └─ manual_revision（人工修订，可多版）
       └─ dialect_translation（方言 → 普通话，可多版）
```

任何「保存」都创建新版本，不原地覆盖。这样原始证据始终可回溯：一条引文
指向某一版第 N 句，就不会因为后来改错字而失效。

本模块只管文本与时间轴，不负责提交任务；任务编排在
:mod:`app.modules.transcription.asr_tasks`。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Iterable, Sequence
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.db_models import Source, SourceVersion, Transcript, TranscriptSegment
from app.modules.s0_shared.materials import PURPOSE_LLM, policies_for_sources

KIND_RAW = "asr_raw"
KIND_REVISION = "manual_revision"
KIND_TRANSLATION = "dialect_translation"

KIND_LABEL = {
    KIND_RAW: "自动转写",
    KIND_REVISION: "人工修订",
    KIND_TRANSLATION: "方言转译",
}

REVIEW_STATUSES = {"DRAFT", "PENDING_REVIEW", "APPROVED", "NEEDS_REVISION"}


class TranscriptError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def speaker_display(transcript: Transcript, label: str) -> str:
    """匿名编号 → 角色别名；没有别名时只说「说话人 N」，绝不猜真实身份。"""

    if not label:
        return "未标注说话人"
    aliases = dict(transcript.speaker_aliases_json or {})
    if label in aliases and str(aliases[label]).strip():
        return str(aliases[label]).strip()
    try:
        return f"说话人 {int(label) + 1}"
    except (TypeError, ValueError):
        return f"说话人 {label}"


def _next_version_number(db: Session, source_version_id: str, kind: str) -> int:
    current = db.scalar(
        select(func.max(Transcript.version_number)).where(
            Transcript.source_version_id == source_version_id, Transcript.transcript_kind == kind
        )
    )
    return int(current or 0) + 1


def create_transcript(
    db: Session,
    *,
    project_id: str,
    source_version_id: str,
    segments: Sequence[dict[str, Any]],
    kind: str = KIND_RAW,
    parent_transcript_id: str | None = None,
    provider: str = "",
    provider_task_ref: str | None = None,
    engine_model: str = "",
    language: str = "zh",
    duration_ms: int | None = None,
    speaker_aliases: dict[str, str] | None = None,
    created_by: str = "",
    review_status: str = "PENDING_REVIEW",
    allow_empty: bool = False,
) -> Transcript:
    normalized = normalize_segments(segments)
    if not normalized and not allow_empty:
        raise TranscriptError("TRANSCRIPT_EMPTY", "转写结果为空，未创建版本", 422)

    transcript = Transcript(
        transcript_id=f"tr_{uuid4().hex[:12]}",
        project_id=project_id,
        source_version_id=source_version_id,
        parent_transcript_id=parent_transcript_id,
        transcript_kind=kind,
        version_number=_next_version_number(db, source_version_id, kind),
        provider=provider,
        provider_task_ref=provider_task_ref,
        engine_model=engine_model,
        language=language,
        duration_ms=duration_ms or max((item["end_ms"] for item in normalized), default=0) or None,
        segment_count=len(normalized),
        char_count=sum(len(item["text"]) for item in normalized),
        speaker_aliases_json=dict(speaker_aliases or {}),
        review_status=review_status if review_status in REVIEW_STATUSES else "PENDING_REVIEW",
        created_by=created_by,
    )
    db.add(transcript)
    db.flush()
    for ordinal, item in enumerate(normalized, start=1):
        db.add(
            TranscriptSegment(
                segment_id=f"tseg_{uuid4().hex[:12]}",
                transcript_id=transcript.transcript_id,
                ordinal=ordinal,
                start_ms=item["start_ms"],
                end_ms=item["end_ms"],
                speaker_label=item["speaker_label"],
                text=item["text"],
                words_json=item["words"],
                review_status="NOT_REVIEWED",
            )
        )
    provider_ref = db.get(SourceVersion, source_version_id)
    if provider_ref is not None:
        provider_ref.index_status = "INDEXED"
    db.commit()
    db.refresh(transcript)
    return transcript


def normalize_segments(segments: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """统一成 ``{start_ms, end_ms, speaker_label, text, words}``，并保证时间单调。"""

    result: list[dict[str, Any]] = []
    for item in segments or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        start = max(0, _int(item.get("start_ms")))
        end = max(start, _int(item.get("end_ms"), start))
        words = [
            {
                "word": str(word.get("word") or ""),
                "start_ms": _int(word.get("start_ms")),
                "end_ms": _int(word.get("end_ms")),
            }
            for word in (item.get("words") or [])
            if isinstance(word, dict) and str(word.get("word") or "").strip()
        ]
        result.append(
            {
                "start_ms": start,
                "end_ms": end,
                "speaker_label": str(item.get("speaker_label") or ""),
                "text": text,
                "words": words,
            }
        )
    return result


def segments_of(db: Session, transcript_id: str) -> list[TranscriptSegment]:
    return list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.transcript_id == transcript_id)
            .order_by(TranscriptSegment.ordinal)
        ).all()
    )


def transcript_payload(
    db: Session, transcript: Transcript, *, include_segments: bool = True
) -> dict[str, Any]:
    rows = segments_of(db, transcript.transcript_id)
    payload: dict[str, Any] = {
        "transcript_id": transcript.transcript_id,
        "project_id": transcript.project_id,
        "source_version_id": transcript.source_version_id,
        "parent_transcript_id": transcript.parent_transcript_id,
        "transcript_kind": transcript.transcript_kind,
        "kind_label": KIND_LABEL.get(transcript.transcript_kind, transcript.transcript_kind),
        "version_number": transcript.version_number,
        "provider": transcript.provider,
        "provider_task_ref": transcript.provider_task_ref,
        "engine_model": transcript.engine_model,
        "language": transcript.language,
        "duration_ms": transcript.duration_ms,
        "segment_count": transcript.segment_count,
        "char_count": transcript.char_count,
        "speaker_aliases": dict(transcript.speaker_aliases_json or {}),
        "review_status": transcript.review_status,
        "reviewed_by": transcript.reviewed_by,
        "review_note": transcript.review_note,
        "created_at": transcript.created_at.isoformat() if transcript.created_at else "",
    }
    if include_segments:
        payload["segments"] = [
            {
                "segment_id": row.segment_id,
                "ordinal": row.ordinal,
                "start_ms": row.start_ms,
                "end_ms": row.end_ms,
                "speaker_label": row.speaker_label,
                "speaker_display": speaker_display(transcript, row.speaker_label),
                "text": row.text,
                "words": list(row.words_json or []),
                "review_status": row.review_status,
            }
            for row in rows
        ]
    return payload


def save_revision(
    db: Session,
    *,
    parent: Transcript,
    edits: Sequence[dict[str, Any]] | None = None,
    segments: Sequence[dict[str, Any]] | None = None,
    note: str = "",
    user_id: str = "",
    review_status: str = "PENDING_REVIEW",
) -> Transcript:
    """人工修订：复制父版本内容后按编辑项更新，产出新版本。"""

    base: list[dict[str, Any]]
    if segments is not None:
        base = normalize_segments(segments)
    else:
        rows = segments_of(db, parent.transcript_id)
        base = [
            {
                "start_ms": row.start_ms,
                "end_ms": row.end_ms,
                "speaker_label": row.speaker_label,
                "text": row.text,
                "words": list(row.words_json or []),
            }
            for row in rows
        ]

    if edits:
        by_ordinal = {index + 1: item for index, item in enumerate(base)}
        for edit in edits:
            ordinal = _int(edit.get("ordinal"))
            target = by_ordinal.get(ordinal)
            if target is None:
                continue
            if edit.get("text") is not None:
                target["text"] = str(edit["text"]).strip()
            if edit.get("speaker_label") is not None:
                target["speaker_label"] = str(edit["speaker_label"])
            if edit.get("start_ms") is not None:
                target["start_ms"] = max(0, _int(edit["start_ms"]))
            if edit.get("end_ms") is not None:
                target["end_ms"] = max(target["start_ms"], _int(edit["end_ms"]))

    if not base:
        raise TranscriptError("TRANSCRIPT_EMPTY", "修订后没有任何片段", 422)

    revision = create_transcript(
        db,
        project_id=parent.project_id,
        source_version_id=parent.source_version_id,
        segments=base,
        kind=KIND_REVISION,
        parent_transcript_id=parent.transcript_id,
        provider=parent.provider,
        provider_task_ref=parent.provider_task_ref,
        engine_model=parent.engine_model,
        language=parent.language,
        duration_ms=parent.duration_ms,
        speaker_aliases=dict(parent.speaker_aliases_json or {}),
        created_by=user_id,
        review_status=review_status,
    )
    if note:
        revision.review_note = note[:2000]
        db.commit()
    return revision


def save_translation(
    db: Session,
    *,
    parent: Transcript,
    segments: Sequence[dict[str, Any]],
    note: str = "",
    user_id: str = "",
) -> Transcript:
    """方言转译：独立版本，不覆盖原文与人工修订稿。"""

    transcript = create_transcript(
        db,
        project_id=parent.project_id,
        source_version_id=parent.source_version_id,
        segments=segments,
        kind=KIND_TRANSLATION,
        parent_transcript_id=parent.transcript_id,
        provider=parent.provider,
        provider_task_ref=parent.provider_task_ref,
        engine_model=parent.engine_model,
        language="zh",
        duration_ms=parent.duration_ms,
        speaker_aliases=dict(parent.speaker_aliases_json or {}),
        created_by=user_id,
        review_status="DRAFT",
    )
    if note.strip():
        transcript.review_note = note.strip()[:2000]
        db.commit()
        db.refresh(transcript)
    return transcript


def update_speaker_aliases(
    db: Session, transcript: Transcript, aliases: dict[str, str]
) -> Transcript:
    """只允许角色别名（访谈者/受访者 A），不提供「填真实姓名」的默认引导。"""

    cleaned: dict[str, str] = {}
    for key, value in (aliases or {}).items():
        text = str(value or "").strip()
        if not text:
            continue
        cleaned[str(key)] = text[:40]
    transcript.speaker_aliases_json = cleaned
    db.commit()
    db.refresh(transcript)
    return transcript


def approve(
    db: Session, transcript: Transcript, *, user_id: str, status: str, note: str = ""
) -> Transcript:
    if status not in {"APPROVED", "NEEDS_REVISION"}:
        raise TranscriptError("TRANSCRIPT_STATUS_INVALID", "审核状态只允许 APPROVED 或 NEEDS_REVISION", 422)
    if transcript.transcript_kind == KIND_RAW:
        raise TranscriptError(
            "TRANSCRIPT_RAW_READ_ONLY",
            "自动转写稿是原始证据，不能直接审核通过；请在人工修订稿上确认",
            409,
        )
    transcript.review_status = status
    transcript.reviewed_by = user_id
    transcript.reviewed_at = datetime.utcnow()
    transcript.review_note = note.strip()[:2000]
    db.commit()
    db.refresh(transcript)
    return transcript


def _timestamp(ms: int, *, srt: bool = True) -> str:
    ms = max(0, int(ms))
    hours, remainder = divmod(ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    separator = "," if srt else "."
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{millis:03d}"


def export_text(db: Session, transcript: Transcript, fmt: str = "txt") -> tuple[str, str, str]:
    """返回 ``(内容, MIME, 文件名后缀)``；导出不改变任何版本状态。"""

    rows = segments_of(db, transcript.transcript_id)
    fmt = (fmt or "txt").lower()
    if fmt in {"txt", "md"}:
        lines: list[str] = []
        if fmt == "md":
            lines.append(f"# {KIND_LABEL.get(transcript.transcript_kind, transcript.transcript_kind)}")
            lines.append("")
            lines.append(f"- 版本：v{transcript.version_number}")
            lines.append(f"- 审核状态：{transcript.review_status}")
            lines.append("")
        for row in rows:
            speaker = speaker_display(transcript, row.speaker_label)
            lines.append(f"[{_timestamp(row.start_ms)}] {speaker}：{row.text}")
        return "\n".join(lines), "text/markdown; charset=utf-8", "md"
    if fmt == "srt":
        blocks = []
        for index, row in enumerate(rows, start=1):
            speaker = speaker_display(transcript, row.speaker_label)
            blocks.append(
                f"{index}\n{_timestamp(row.start_ms)} --> {_timestamp(row.end_ms)}\n{speaker}：{row.text}"
            )
        return "\n\n".join(blocks), "application/x-subrip; charset=utf-8", "srt"
    if fmt == "vtt":
        blocks = ["WEBVTT", ""]
        for row in rows:
            speaker = speaker_display(transcript, row.speaker_label)
            blocks.append(
                f"{_timestamp(row.start_ms, srt=False)} --> {_timestamp(row.end_ms, srt=False)}\n{speaker}：{row.text}"
            )
            blocks.append("")
        return "\n".join(blocks), "text/vtt; charset=utf-8", "vtt"
    if fmt == "json":
        payload = transcript_payload(db, transcript)
        return json.dumps(payload, ensure_ascii=False, indent=2), "application/json; charset=utf-8", "json"
    raise TranscriptError("TRANSCRIPT_FORMAT_INVALID", "仅支持 txt / md / srt / vtt / json 导出", 422)


def search(
    db: Session, *, project_id: str, query: str, limit: int = 20
) -> list[dict[str, Any]]:
    needle = (query or "").strip()
    if not needle:
        return []
    pattern = f"%{needle}%"
    rows = db.execute(
        select(TranscriptSegment, Transcript)
        .join(Transcript, Transcript.transcript_id == TranscriptSegment.transcript_id)
        .where(
            Transcript.project_id == project_id,
            or_(TranscriptSegment.text.like(pattern), func.length(TranscriptSegment.text) > 0),
        )
        .order_by(Transcript.created_at.desc(), TranscriptSegment.ordinal)
        .limit(limit * 5)
    ).all()

    hits: list[dict[str, Any]] = []
    for segment, transcript in rows:
        if needle.lower() not in (segment.text or "").lower():
            continue
        hits.append(
            {
                "transcript_id": transcript.transcript_id,
                "transcript_kind": transcript.transcript_kind,
                "version_number": transcript.version_number,
                "source_version_id": transcript.source_version_id,
                "segment_id": segment.segment_id,
                "ordinal": segment.ordinal,
                "start_ms": segment.start_ms,
                "end_ms": segment.end_ms,
                "speaker_display": speaker_display(transcript, segment.speaker_label),
                "text": segment.text,
            }
        )
        if len(hits) >= limit:
            break
    return hits


def assert_transcript_llm_allowed(db: Session, transcript: Transcript) -> dict[str, Any]:
    """向 DeepSeek 发送转写文本前的独立校验。

    录音的云识别授权与「文本可用于模型处理」是两条不同的同意：前者不自动
    覆盖后者。因此这里查的是父资料当前的 ``SourcePolicy.allow_llm``，
    撤权后立即失效，不因为已经转写成功就默认可发送。
    """

    version = db.get(SourceVersion, transcript.source_version_id)
    source = db.get(Source, version.source_id) if version else None
    if source is None or source.deleted_at is not None:
        raise TranscriptError("TRANSCRIPT_SOURCE_GONE", "来源资料已删除，转写稿不可用于模型处理", 409)
    policy = policies_for_sources(db, [source.source_id])[0]
    if not policy.allows(PURPOSE_LLM):
        raise TranscriptError(
            "TRANSCRIPT_LLM_NOT_AUTHORIZED",
            "该转写稿的来源录音未授权模型处理，不能发送给外部模型",
            403,
        )
    rows = segments_of(db, transcript.transcript_id)
    text = "\n".join(
        f"{speaker_display(transcript, row.speaker_label)}：{row.text}" for row in rows
    )
    return {
        "source_id": source.source_id,
        "source_version_id": transcript.source_version_id,
        "transcript_id": transcript.transcript_id,
        "policy": policy.as_dict(),
        "char_count": len(text),
        "text": text,
    }


def transcript_text(db: Session, transcript: Transcript) -> str:
    rows = segments_of(db, transcript.transcript_id)
    return "\n".join(
        f"{speaker_display(transcript, row.speaker_label)}：{row.text}" for row in rows
    )


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
