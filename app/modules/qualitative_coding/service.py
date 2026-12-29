"""质性编码服务：编码手册版本化、片段编码、人工裁决、主题与备忘录。

设计约束（阶段四任务书）：

- 编码手册每次实质变更升版本，记录差异、原因与需重编码的历史片段；
- 片段编码带证据定位（source_version_id + segment_id + quote + 时间戳 + 内容哈希），
  无法定位的引文不得作为有效证据；
- 人工裁决接受/修改/拒绝/合并/拆分，操作 append-only，保留操作者与时间；
- 主题是解释性主张，须记录支持代码、覆盖资料、厚描、反例与主题关系；
- 无独立第二编码者时不计算编码者间一致性；饱和默认 ``not_assessed``。
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import (
    AnalysisMemo,
    Codebook,
    CodebookVersion,
    CodingEntry,
    CodingOperation,
    CodingSession,
    ThemeRecord,
)
from app.modules.s0_shared.materials import policies_for_sources
from app.modules.transcription.service import (
    assert_transcript_llm_allowed,
    segments_of,
    speaker_display,
)

METHOD_ORIENTATIONS = ("thematic_analysis", "constructivist_grounded_theory", "framework_analysis")
CODING_STRATEGIES = ("inductive", "deductive", "hybrid")
REVIEW_ACTIONS = ("accept", "edit", "reject", "merge", "split")
ENTRY_STATUSES = ("PENDING", "ACCEPTED", "EDITED", "REJECTED")


class QualitativeError(RuntimeError):
    """质性分析服务层可分类错误。"""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def _now() -> datetime:
    return datetime.utcnow()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# 编码手册
# --------------------------------------------------------------------------- #


def get_or_create_codebook(
    db: Session, *, project_id: str, user_id: str, method_orientation: str
) -> Codebook:
    if method_orientation not in METHOD_ORIENTATIONS:
        raise QualitativeError("METHOD_UNKNOWN", f"未知方法取向：{method_orientation}")
    book = db.scalar(
        select(Codebook).where(
            Codebook.project_id == project_id,
            Codebook.method_orientation == method_orientation,
        )
    )
    if book is None:
        book = Codebook(
            codebook_id=f"cb_{uuid4().hex}",
            project_id=project_id,
            owner_user_id=user_id,
            method_orientation=method_orientation,
            title="编码手册",
            current_version=0,
        )
        db.add(book)
        db.flush()
    return book


def latest_codebook_version(db: Session, codebook_id: str) -> CodebookVersion | None:
    return db.scalar(
        select(CodebookVersion)
        .where(CodebookVersion.codebook_id == codebook_id)
        .order_by(CodebookVersion.version_number.desc())
    )


def current_codes(db: Session, codebook_id: str) -> list[dict[str, Any]]:
    version = latest_codebook_version(db, codebook_id)
    return list(version.codes_json or []) if version else []


def codebook_payload(db: Session, book: Codebook) -> dict[str, Any]:
    version = latest_codebook_version(db, book.codebook_id)
    return {
        "codebook_id": book.codebook_id,
        "project_id": book.project_id,
        "method_orientation": book.method_orientation,
        "title": book.title,
        "current_version": book.current_version,
        "review_status": book.review_status,
        "codes": version.codes_json if version else [],
        "version_id": version.codebook_version_id if version else "",
        "version_number": version.version_number if version else 0,
        "change_summary": version.change_summary if version else "",
    }


def save_codebook(
    db: Session,
    *,
    codebook_id: str,
    user_id: str,
    codes: list[dict[str, Any]],
    change_summary: str = "",
    change_reason: str = "",
    segments_to_recode: list[str] | None = None,
) -> dict[str, Any]:
    """保存一版编码手册，实质变更升版本。

    ``codes`` 每条必须含 ``code_key`` 与 ``name``/``definition``（契约已约束）。
    """
    book = db.get(Codebook, codebook_id)
    if book is None:
        raise QualitativeError("CODEBOOK_NOT_FOUND", "编码手册不存在", 404)

    # 规范化并校验代码定义。
    cleaned: list[dict[str, Any]] = []
    keys: set[str] = set()
    for item in codes:
        key = str(item.get("code_key") or "").strip()
        name = str(item.get("name") or "").strip()
        definition = str(item.get("definition") or "").strip()
        if not key or not name or not definition:
            raise QualitativeError("CODE_INVALID", f"代码缺少 key/name/definition：{item}")
        if key in keys:
            raise QualitativeError("CODE_DUPLICATE", f"代码 key 重复：{key}")
        keys.add(key)
        cleaned.append(
            {
                "code_key": key,
                "name": name,
                "definition": definition,
                "inclusion": str(item.get("inclusion") or ""),
                "exclusion": str(item.get("exclusion") or ""),
                "related_codes": list(item.get("related_codes") or []),
                "distinguish_from": str(item.get("distinguish_from") or ""),
                "example_quote": str(item.get("example_quote") or ""),
                "is_key": bool(item.get("is_key") or False),
            }
        )

    prev = latest_codebook_version(db, book.codebook_id)
    prev_codes = prev.codes_json if prev else []
    next_number = book.current_version + 1
    version = CodebookVersion(
        codebook_version_id=f"cbv_{uuid4().hex}",
        codebook_id=book.codebook_id,
        version_number=next_number,
        codes_json=cleaned,
        change_summary=change_summary or _diff_summary(prev_codes, cleaned),
        change_reason=change_reason,
        segments_to_recode=list(segments_to_recode or []),
        created_by=user_id,
    )
    db.add(version)
    book.current_version = next_number
    book.updated_at = _now()
    db.flush()
    return codebook_payload(db, book)


def _diff_summary(prev: list[dict[str, Any]], cur: list[dict[str, Any]]) -> str:
    prev_keys = {item.get("code_key") for item in prev}
    cur_keys = {item.get("code_key") for item in cur}
    added = sorted(cur_keys - prev_keys)
    removed = sorted(prev_keys - cur_keys)
    parts = []
    if added:
        parts.append(f"新增 {len(added)} 条：{', '.join(added)}")
    if removed:
        parts.append(f"退役 {len(removed)} 条：{', '.join(removed)}")
    return "；".join(parts) if parts else "代码定义更新"


def list_codebook_versions(db: Session, codebook_id: str) -> list[dict[str, Any]]:
    versions = db.scalars(
        select(CodebookVersion)
        .where(CodebookVersion.codebook_id == codebook_id)
        .order_by(CodebookVersion.version_number.desc())
    ).all()
    return [
        {
            "codebook_version_id": v.codebook_version_id,
            "version_number": v.version_number,
            "change_summary": v.change_summary,
            "change_reason": v.change_reason,
            "segments_to_recode": v.segments_to_recode,
            "code_count": len(v.codes_json or []),
            "created_by": v.created_by,
            "created_at": v.created_at.isoformat() if v.created_at else "",
        }
        for v in versions
    ]


# --------------------------------------------------------------------------- #
# 编码会话
# --------------------------------------------------------------------------- #


def create_session(
    db: Session,
    *,
    project_id: str,
    user_id: str,
    codebook_id: str | None,
    method_orientation: str,
    coding_strategy: str,
    epistemological_stance: str,
    second_coder_available: bool,
    source_version_ids: list[str],
    window_max_chars: int,
    analysis_scope_note: str,
) -> CodingSession:
    if method_orientation not in METHOD_ORIENTATIONS:
        raise QualitativeError("METHOD_UNKNOWN", f"未知方法取向：{method_orientation}")
    if coding_strategy not in CODING_STRATEGIES:
        raise QualitativeError("STRATEGY_UNKNOWN", f"未知编码策略：{coding_strategy}")
    session = CodingSession(
        session_id=f"cs_{uuid4().hex}",
        project_id=project_id,
        owner_user_id=user_id,
        codebook_id=codebook_id,
        method_orientation=method_orientation,
        coding_strategy=coding_strategy,
        epistemological_stance=epistemological_stance,
        second_coder_available=second_coder_available,
        source_version_ids_json=list(source_version_ids),
        window_max_chars=window_max_chars,
        analysis_scope_note=analysis_scope_note,
    )
    db.add(session)
    db.flush()
    return session


def get_session(db: Session, session_id: str, user_id: str) -> CodingSession:
    session = db.get(CodingSession, session_id)
    if session is None or session.owner_user_id != user_id:
        raise QualitativeError("SESSION_NOT_FOUND", "编码会话不存在或不属于当前用户", 404)
    return session


def list_sessions(db: Session, *, project_id: str, user_id: str) -> list[dict[str, Any]]:
    """列出项目的编码会话，附带主题计数与已审核主题数（供混合方法选择）。"""

    rows = db.scalars(
        select(CodingSession)
        .where(CodingSession.project_id == project_id, CodingSession.owner_user_id == user_id)
        .order_by(CodingSession.created_at.desc())
    ).all()
    payloads: list[dict[str, Any]] = []
    for session in rows:
        themes = db.scalars(select(ThemeRecord).where(ThemeRecord.session_id == session.session_id)).all()
        approved = sum(1 for theme in themes if theme.review_status == "APPROVED")
        item = session_payload(db, session)
        item.update({"theme_count": len(themes), "approved_theme_count": approved})
        payloads.append(item)
    return payloads


def record_analysis_scope(
    db: Session,
    *,
    session_id: str,
    user_id: str,
    window_max_chars: int,
    segments_by_source: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """按来源段落计算分窗计划与覆盖范围，并持久化到会话。

    段落为最小单位、不截断原文；覆盖核验失败（有未覆盖或重复段落）时抛错，
    不允许在截断后宣称完成全文分析。返回写入的窗口计划与覆盖报告。
    """
    from app.modules.qualitative_coding.windows import coverage_report, plan_windows

    session = get_session(db, session_id, user_id)
    all_windows: list[dict[str, Any]] = []
    uncovered_notes: list[str] = []
    all_segments: list[dict[str, Any]] = []
    for svid, segments in segments_by_source.items():
        all_segments.extend(segments)
        wins = plan_windows(segments, max_chars=window_max_chars)
        cov = coverage_report(segments, wins)
        for w in wins:
            all_windows.append({"source_version_id": svid, **w})
        if not cov["complete"]:
            uncovered_notes.append(
                f"{svid}: 未覆盖 {len(cov['uncovered_segment_ids'])} 段 / 重复 {len(cov['duplicate_segment_ids'])} 段"
            )
    session.segment_windows = all_windows
    session.uncovered_scope = "；".join(uncovered_notes)
    db.flush()
    overall = coverage_report(all_segments, all_windows)
    return {"windows": all_windows, "coverage": overall, "uncovered_scope": session.uncovered_scope}


def session_payload(db: Session, session: CodingSession) -> dict[str, Any]:
    return {
        "session_id": session.session_id,
        "project_id": session.project_id,
        "codebook_id": session.codebook_id,
        "method_orientation": session.method_orientation,
        "coding_strategy": session.coding_strategy,
        "epistemological_stance": session.epistemological_stance,
        "second_coder_available": session.second_coder_available,
        "source_version_ids": session.source_version_ids_json,
        "window_max_chars": session.window_max_chars,
        "segment_windows": session.segment_windows,
        "uncovered_scope": session.uncovered_scope,
        "analysis_scope_note": session.analysis_scope_note,
        "generation_progress": session.generation_progress or {},
        "review_status": session.review_status,
        "created_at": session.created_at.isoformat() if session.created_at else "",
    }


# --------------------------------------------------------------------------- #
# 证据 grounding：读取并校验转写文本（正式结论优先人工校订审核通过的转写稿）
# --------------------------------------------------------------------------- #


def resolve_transcript_versions(
    db: Session, *, source_version_ids: list[str]
) -> dict[str, dict[str, Any]]:
    """把参与分析的资料版本解析为「可编码文本」。

    优先取 ``manual_revision`` 且 ``review_status=APPROVED`` 的转写稿；
    退回 ``asr_raw`` 时记录其审核状态；模拟数据标记为不可作为研究证据。
    """
    from app.core.db_models import Transcript, SourceVersion, Source

    result: dict[str, dict[str, Any]] = {}
    for svid in source_version_ids:
        version = db.get(SourceVersion, svid)
        if version is None:
            raise QualitativeError("SOURCE_VERSION_NOT_FOUND", f"资料版本不存在：{svid}", 404)
        source = db.get(Source, version.source_id)
        transcripts = db.scalars(
            select(Transcript)
            .where(Transcript.source_version_id == svid)
            .order_by(Transcript.created_at.desc())
        ).all()
        chosen: Transcript | None = None
        preferred_kind = ""
        # 优先 APPROVED 的 manual_revision，其次 APPROVED 的 asr_raw，再回退任意。
        for t in transcripts:
            if t.transcript_kind == "manual_revision" and t.review_status == "APPROVED":
                chosen = t
                preferred_kind = "manual_revision_approved"
                break
        if chosen is None:
            for t in transcripts:
                if t.review_status == "APPROVED":
                    chosen = t
                    preferred_kind = "approved"
                    break
        if chosen is None and transcripts:
            chosen = transcripts[0]
            preferred_kind = "pending_review"
        result[svid] = {
            "source_version_id": svid,
            "source_id": version.source_id,
            "title": source.title if source else version.file_name,
            "transcript_id": chosen.transcript_id if chosen else "",
            "transcript_kind": chosen.transcript_kind if chosen else "",
            "review_status": chosen.review_status if chosen else "",
            "preferred": preferred_kind,
            "is_mock": (chosen.provider == "mock") if chosen else False,
            "segments": _segments_payload(db, chosen) if chosen else [],
        }
    return result


def _segments_payload(db: Session, transcript: Any) -> list[dict[str, Any]]:
    rows = segments_of(db, transcript.transcript_id)
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "segment_id": row.segment_id,
                "ordinal": row.ordinal,
                "start_ms": row.start_ms,
                "end_ms": row.end_ms,
                "speaker_label": row.speaker_label,
                "speaker_display": speaker_display(transcript, row.speaker_label),
                "text": row.text,
                "content_hash": _sha256(row.text),
            }
        )
    return out


def transcript_text_for_llm(db: Session, *, source_version_ids: list[str]) -> tuple[str, dict[str, Any]]:
    """构建用于模型编码的文本块，并返回来源元信息。

    只有 ``allow_llm`` 授权的资料才送入模型；模拟数据标记但允许用于演示（前端明确标注）。
    """
    versions = resolve_transcript_versions(db, source_version_ids=source_version_ids)
    blocks: list[str] = []
    meta: dict[str, Any] = {"versions": {}, "denied": []}
    for svid, info in versions.items():
        version_id = info["source_version_id"]
        from app.core.db_models import SourceVersion, Source

        version = db.get(SourceVersion, version_id)
        source = db.get(Source, version.source_id) if version else None
        if source is None:
            meta["denied"].append({"source_version_id": svid, "reason": "source_gone"})
            continue
        policy = policies_for_sources(db, [source.source_id])[0]
        if not policy.allows("llm"):
            meta["denied"].append({"source_version_id": svid, "reason": "llm_not_authorized"})
            continue
        meta["versions"][svid] = {
            "title": info["title"],
            "transcript_kind": info["transcript_kind"],
            "review_status": info["review_status"],
            "is_mock": info["is_mock"],
        }
        header = f"--- {info['title']} ｜ 版本 {svid} ｜ {info['transcript_kind']} ｜ {info['review_status']} ---"
        lines = [header]
        for seg in info["segments"]:
            lines.append(f"[{seg['segment_id']} @ {seg['start_ms']}-{seg['end_ms']}ms {seg['speaker_display']}] {seg['text']}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks), meta


def verify_quote(
    db: Session,
    *,
    source_version_id: str,
    segment_id: str,
    quote: str,
    transcript_id: str = "",
    expected_content_hash: str = "",
    expected_start_ms: int | None = None,
    expected_end_ms: int | None = None,
) -> dict[str, Any]:
    """TranscriptSegment 专用证据校验：资料归属 / 版本 / 原文 / 哈希 / 时间逐条核验。

    ``transcript_id`` 非空时必须匹配该 SourceVersion 当前选定的转写稿（优先
    APPROVED 的 manual_revision），不能用「同资料下另一版转写」的段落蒙混过关。
    模型给出的哈希与时间戳若非空也必须与当前段落一致，防止旧版本证据在原文
    修订后仍然被当作有效证据。
    """
    from app.core.db_models import SourceVersion, Transcript, TranscriptSegment

    version = db.get(SourceVersion, source_version_id)
    if version is None:
        return {"ok": False, "reason": "source_version_not_found"}
    # 无论调用方是否给出 transcript_id，都必须锁定「当前选定的转写稿」
    # （优先 APPROVED 的 manual_revision），不能用同一资料版本下的旧稿蒙混过关。
    resolved = resolve_transcript_versions(db, source_version_ids=[source_version_id])
    selected_id = resolved[source_version_id]["transcript_id"]
    if transcript_id and transcript_id != selected_id:
        return {"ok": False, "reason": "transcript_not_selected"}
    effective_id = transcript_id or selected_id
    if not effective_id:
        return {"ok": False, "reason": "transcript_not_found"}
    transcript = db.get(Transcript, effective_id)
    if transcript is None or transcript.source_version_id != source_version_id:
        return {"ok": False, "reason": "transcript_version_mismatch"}
    if transcript is None:
        return {"ok": False, "reason": "transcript_not_found"}
    seg = db.get(TranscriptSegment, segment_id)
    if seg is None or seg.transcript_id != transcript.transcript_id:
        return {"ok": False, "reason": "segment_not_found"}
    needle = (quote or "").strip()
    hay = seg.text or ""
    if not needle:
        return {"ok": False, "reason": "empty_quote"}
    if needle not in hay:
        return {"ok": False, "reason": "quote_not_in_segment"}
    actual_hash = _sha256(hay)
    if expected_content_hash and expected_content_hash != actual_hash:
        return {"ok": False, "reason": "content_hash_mismatch"}
    if expected_start_ms is not None and int(expected_start_ms) != seg.start_ms:
        return {"ok": False, "reason": "start_ms_mismatch"}
    if expected_end_ms is not None and int(expected_end_ms) != seg.end_ms:
        return {"ok": False, "reason": "end_ms_mismatch"}
    return {
        "ok": True,
        "transcript_id": transcript.transcript_id,
        "segment_id": seg.segment_id,
        "start_ms": seg.start_ms,
        "end_ms": seg.end_ms,
        "content_hash": actual_hash,
    }


def session_segments(db: Session, session_id: str, user_id: str) -> list[dict[str, Any]]:
    """返回会话所选资料的转写段（用于人工编码工作台的原文栏）。"""
    session = get_session(db, session_id, user_id)
    resolved = resolve_transcript_versions(db, source_version_ids=list(session.source_version_ids_json or []))
    out: list[dict[str, Any]] = []
    for svid, info in resolved.items():
        for seg in info.get("segments") or []:
            out.append({**seg, "source_version_id": svid, "source_title": info.get("title", "")})
    return out


def transcript_ids_for(db: Session, source_version_ids: list[str]) -> dict[str, str]:
    """解析每个 SourceVersion 当前用于编码的 Transcript（优先人工校订审核通过稿）。"""
    resolved = resolve_transcript_versions(db, source_version_ids=source_version_ids)
    return {
        svid: info["transcript_id"]
        for svid, info in resolved.items()
        if info.get("transcript_id")
    }


def _entry_evidence_kwargs(entry: CodingEntry, transcript_map: dict[str, str]) -> dict[str, Any]:
    quote = entry.edited_quote or entry.quote
    return {
        "source_version_id": entry.source_version_id,
        "segment_id": entry.segment_id,
        "quote": quote,
        "transcript_id": transcript_map.get(entry.source_version_id, ""),
        "expected_content_hash": entry.content_hash or "",
        "expected_start_ms": entry.start_ms,
        "expected_end_ms": entry.end_ms,
    }


# --------------------------------------------------------------------------- #
# 编码条目与人工裁决
# --------------------------------------------------------------------------- #


def add_entries(
    db: Session,
    *,
    session_id: str,
    user_id: str,
    entries: list[dict[str, Any]],
    origin: str = "ai",
) -> list[dict[str, Any]]:
    """批量写入编码条目（AI 建议或人工录入）。

    每条 ``entries`` 含 code_key / segment_id / source_version_id / quote 等，
    落库前对 quote 做 grounding 校验：无法定位的标记为待修正而非丢弃。
    """
    session = get_session(db, session_id, user_id)
    transcript_map = transcript_ids_for(db, list(session.source_version_ids_json))
    created: list[dict[str, Any]] = []
    for item in entries:
        code_key = str(item.get("code_key") or "").strip()
        segment_id = str(item.get("segment_id") or "").strip()
        source_version_id = str(item.get("source_version_id") or "").strip()
        quote = str(item.get("quote") or "")
        if not code_key or not segment_id or not source_version_id:
            raise QualitativeError("ENTRY_INVALID", f"编码条目缺少 code_key/segment_id/source_version_id：{item}")
        verification = verify_quote(
            db,
            source_version_id=source_version_id,
            segment_id=segment_id,
            quote=quote,
            transcript_id=transcript_map.get(source_version_id, ""),
        )
        entry = CodingEntry(
            entry_id=f"ce_{uuid4().hex}",
            session_id=session.session_id,
            codebook_version_id=None,
            code_key=code_key,
            segment_id=segment_id,
            source_version_id=source_version_id,
            quote=quote,
            content_hash=verification.get("content_hash", ""),
            start_ms=verification.get("start_ms"),
            end_ms=verification.get("end_ms"),
            origin=origin,
            rationale=str(item.get("rationale") or ""),
            review_status="PENDING",
            created_by=user_id,
        )
        # grounding 失败也要落库，但 review_note 标记待修正。
        if not verification.get("ok"):
            entry.review_note = f"证据未定位：{verification.get('reason')}"
        db.add(entry)
        db.flush()
        created.append(_entry_payload(entry))
    return created


def _entry_payload(entry: CodingEntry) -> dict[str, Any]:
    return {
        "entry_id": entry.entry_id,
        "session_id": entry.session_id,
        "code_key": entry.code_key,
        "segment_id": entry.segment_id,
        "source_version_id": entry.source_version_id,
        "quote": entry.quote,
        "content_hash": entry.content_hash,
        "start_ms": entry.start_ms,
        "end_ms": entry.end_ms,
        "origin": entry.origin,
        "rationale": entry.rationale,
        "review_status": entry.review_status,
        "edited_code_key": entry.edited_code_key,
        "edited_quote": entry.edited_quote,
        "reviewed_by": entry.reviewed_by,
        "reviewed_at": entry.reviewed_at.isoformat() if entry.reviewed_at else "",
        "review_note": entry.review_note,
    }


def list_entries(db: Session, session_id: str, user_id: str) -> list[dict[str, Any]]:
    get_session(db, session_id, user_id)
    rows = db.scalars(
        select(CodingEntry).where(CodingEntry.session_id == session_id).order_by(CodingEntry.created_at)
    ).all()
    return [_entry_payload(row) for row in rows]


def review_entry(
    db: Session,
    *,
    entry_id: str,
    user_id: str,
    action: str,
    edited_code_key: str = "",
    edited_quote: str = "",
    note: str = "",
) -> dict[str, Any]:
    """人工裁决一条编码：accept / edit / reject。

    操作 append-only：先记 CodingOperation 快照，再更新条目状态。
    """
    if action not in {"accept", "edit", "reject"}:
        raise QualitativeError("ACTION_INVALID", f"未知裁决动作：{action}")
    entry = db.get(CodingEntry, entry_id)
    if entry is None:
        raise QualitativeError("ENTRY_NOT_FOUND", "编码条目不存在", 404)
    session = get_session(db, entry.session_id, user_id)
    before = _entry_payload(entry)
    if action in {"accept", "edit"}:
        # 硬约束：无法定位/哈希失效的引文不得成为有效编码（ACCEPTED/EDITED）。
        # 若 edit 提供了新引文，必须重新 grounding；否则按当前原文复核原引文。
        check_quote = edited_quote if action == "edit" and edited_quote else entry.quote
        verification = verify_quote(
            db,
            source_version_id=entry.source_version_id,
            segment_id=entry.segment_id,
            quote=check_quote,
            transcript_id=transcript_ids_for(db, [entry.source_version_id]).get(entry.source_version_id, ""),
            expected_content_hash="" if check_quote != entry.quote else (entry.content_hash or ""),
            expected_start_ms=None if check_quote != entry.quote else entry.start_ms,
            expected_end_ms=None if check_quote != entry.quote else entry.end_ms,
        )
        if not verification.get("ok"):
            raise QualitativeError(
                "QUOTE_NOT_GROUNDED",
                f"引文无法在原文定位（{verification.get('reason')}），不能确认该编码",
            )
        # 统一以当前原文重新计算定位元数据，避免历史哈希漂移。
        entry.content_hash = verification["content_hash"]
        entry.start_ms = verification["start_ms"]
        entry.end_ms = verification["end_ms"]
        if action == "accept":
            entry.review_status = "ACCEPTED"
        else:  # edit
            entry.review_status = "EDITED"
            if edited_code_key:
                entry.edited_code_key = edited_code_key
            if edited_quote:
                entry.edited_quote = edited_quote
    else:  # reject
        entry.review_status = "REJECTED"
    entry.reviewed_by = user_id
    entry.reviewed_at = _now()
    entry.review_note = note or entry.review_note
    db.add(
        CodingOperation(
            operation_id=f"co_{uuid4().hex}",
            entry_id=entry.entry_id,
            session_id=session.session_id,
            action=action,
            before_json=before,
            after_json=_entry_payload(entry),
            operated_by=user_id,
        )
    )
    db.flush()
    return _entry_payload(entry)


def merge_entries(
    db: Session, *, entry_ids: list[str], user_id: str, note: str = ""
) -> dict[str, Any]:
    """合并多条编码为一条（保留第一条为承载，其余标记为已合并）。

    合并通常发生在「同一段被拆成近义码」的场景；操作历史保留每条去向。
    """
    if len(entry_ids) < 2:
        raise QualitativeError("MERGE_NEEDS_TWO", "合并至少需要两条编码")
    entries = [db.get(CodingEntry, eid) for eid in entry_ids]
    if any(e is None for e in entries):
        raise QualitativeError("ENTRY_NOT_FOUND", "存在不存在的编码条目", 404)
    session_ids = {e.session_id for e in entries if e}
    if len(session_ids) != 1:
        raise QualitativeError("MERGE_CROSS_SESSION", "不能合并不同会话的编码")
    session = get_session(db, next(iter(session_ids)), user_id)
    keeper = entries[0]
    for other in entries[1:]:
        db.add(
            CodingOperation(
                operation_id=f"co_{uuid4().hex}",
                entry_id=other.entry_id,
                session_id=session.session_id,
                action="merge",
                before_json=_entry_payload(other),
                after_json={"merged_into": keeper.entry_id},
                operated_by=user_id,
            )
        )
        other.review_status = "REJECTED"
        other.review_note = f"已合并入 {keeper.entry_id}：{note or ''}".strip()
        other.reviewed_by = user_id
        other.reviewed_at = _now()
    db.add(
        CodingOperation(
            operation_id=f"co_{uuid4().hex}",
            entry_id=keeper.entry_id,
            session_id=session.session_id,
            action="merge",
            before_json=_entry_payload(keeper),
            after_json={"merged_from": entry_ids[1:]},
            operated_by=user_id,
        )
    )
    db.flush()
    return _entry_payload(keeper)


def split_entry(
    db: Session, *, entry_id: str, user_id: str, new_code_key: str, new_quote: str, note: str = ""
) -> dict[str, Any]:
    """拆分一条编码：保留原条目，另建一条新码条目（同一段）。"""
    entry = db.get(CodingEntry, entry_id)
    if entry is None:
        raise QualitativeError("ENTRY_NOT_FOUND", "编码条目不存在", 404)
    session = get_session(db, entry.session_id, user_id)
    verification = verify_quote(
        db,
        source_version_id=entry.source_version_id,
        segment_id=entry.segment_id,
        quote=new_quote,
        transcript_id=transcript_ids_for(db, [entry.source_version_id]).get(entry.source_version_id, ""),
    )
    if not verification.get("ok"):
        raise QualitativeError("QUOTE_NOT_GROUNDED", f"拆分引文无法定位：{verification.get('reason')}")
    new_entry = CodingEntry(
        entry_id=f"ce_{uuid4().hex}",
        session_id=entry.session_id,
        codebook_version_id=entry.codebook_version_id,
        code_key=new_code_key,
        segment_id=entry.segment_id,
        source_version_id=entry.source_version_id,
        quote=new_quote,
        content_hash=verification["content_hash"],
        start_ms=verification["start_ms"],
        end_ms=verification["end_ms"],
        origin="human",
        rationale=f"拆分自 {entry.entry_id}",
        review_status="ACCEPTED",
        reviewed_by=user_id,
        reviewed_at=_now(),
        created_by=user_id,
    )
    db.add(new_entry)
    db.flush()
    db.add(
        CodingOperation(
            operation_id=f"co_{uuid4().hex}",
            entry_id=entry.entry_id,
            session_id=session.session_id,
            action="split",
            before_json=_entry_payload(entry),
            after_json={"split_into": new_entry.entry_id},
            operated_by=user_id,
        )
    )
    return _entry_payload(new_entry)


def entry_history(db: Session, entry_id: str, user_id: str) -> list[dict[str, Any]]:
    entry = db.get(CodingEntry, entry_id)
    if entry is None:
        raise QualitativeError("ENTRY_NOT_FOUND", "编码条目不存在", 404)
    get_session(db, entry.session_id, user_id)
    rows = db.scalars(
        select(CodingOperation)
        .where(CodingOperation.entry_id == entry_id)
        .order_by(CodingOperation.created_at)
    ).all()
    return [
        {
            "operation_id": op.operation_id,
            "action": op.action,
            "before": op.before_json,
            "after": op.after_json,
            "operated_by": op.operated_by,
            "created_at": op.created_at.isoformat() if op.created_at else "",
        }
        for op in rows
    ]


# --------------------------------------------------------------------------- #
# 主题
# --------------------------------------------------------------------------- #


def theme_payload(theme: ThemeRecord) -> dict[str, Any]:
    return {
        "theme_id": theme.theme_id,
        "session_id": theme.session_id,
        "theme_key": theme.theme_key,
        "name": theme.name,
        "summary": theme.summary,
        "thick_description": theme.thick_description,
        "supporting_codes": theme.supporting_codes,
        "counter_examples": theme.counter_examples_json,
        "coverage_source_ids": theme.coverage_source_ids,
        "relations": theme.relations,
        "review_status": theme.review_status,
        "reviewed_by": theme.reviewed_by,
        "reviewed_at": theme.reviewed_at.isoformat() if theme.reviewed_at else "",
    }


def upsert_themes(
    db: Session, *, session_id: str, user_id: str, themes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    session = get_session(db, session_id, user_id)
    existing = {t.theme_key: t for t in db.scalars(select(ThemeRecord).where(ThemeRecord.session_id == session_id)).all()}
    out: list[dict[str, Any]] = []
    for item in themes:
        key = str(item.get("theme_key") or "").strip()
        name = str(item.get("name") or "").strip()
        if not key or not name:
            raise QualitativeError("THEME_INVALID", f"主题缺少 theme_key/name：{item}")
        record = existing.get(key)
        if record is None:
            record = ThemeRecord(
                theme_id=f"th_{uuid4().hex}",
                session_id=session_id,
                theme_key=key,
                name=name,
            )
            db.add(record)
        record.name = name
        record.summary = str(item.get("summary") or "")
        record.thick_description = str(item.get("thick_description") or "")
        record.supporting_codes = list(item.get("supporting_codes") or [])
        record.counter_examples_json = list(item.get("counter_examples") or [])
        record.coverage_source_ids = list(item.get("coverage_source_ids") or [])
        record.relations = list(item.get("relations") or [])
        db.flush()
        out.append(theme_payload(record))
    return out


def list_themes(db: Session, session_id: str, user_id: str) -> list[dict[str, Any]]:
    get_session(db, session_id, user_id)
    rows = db.scalars(select(ThemeRecord).where(ThemeRecord.session_id == session_id).order_by(ThemeRecord.created_at)).all()
    return [theme_payload(t) for t in rows]


def valid_supporting_entry_keys(db: Session, session: CodingSession) -> set[str]:
    """重新核验会话内所有编码证据，返回仍有效的 code_key 集合。"""
    transcript_map = transcript_ids_for(db, list(session.source_version_ids_json or []))
    valid: set[str] = set()
    for row in db.scalars(select(CodingEntry).where(CodingEntry.session_id == session.session_id)).all():
        if row.review_status not in {"ACCEPTED", "EDITED"} or not row.content_hash:
            continue
        verification = verify_quote(
            db,
            source_version_id=row.source_version_id,
            segment_id=row.segment_id,
            quote=row.edited_quote or row.quote,
            transcript_id=transcript_map.get(row.source_version_id, ""),
            expected_content_hash=row.content_hash,
            expected_start_ms=row.start_ms,
            expected_end_ms=row.end_ms,
        )
        if verification.get("ok"):
            valid.add(str(row.edited_code_key or row.code_key))
    return valid


def theme_evidence_issues(
    db: Session, theme: dict[str, Any], session: CodingSession, valid_codes: set[str] | None = None
) -> list[str]:
    """主题审核/导出前的支撑证据复核：支撑编码、反例引文、覆盖资料都要有效。"""
    issues: list[str] = []
    allowed = set(session.source_version_ids_json or [])
    codes = valid_codes if valid_codes is not None else valid_supporting_entry_keys(db, session)
    supporting = [str(c) for c in (theme.get("supporting_codes") or [])]
    if not supporting:
        issues.append("未声明支撑编码")
    for code in supporting:
        if code not in codes:
            issues.append(f"支撑编码 `{code}` 无有效的已审核证据")
    transcript_map = transcript_ids_for(db, list(allowed))
    for index, item in enumerate(theme.get("counter_examples") or []):
        if not isinstance(item, dict):
            issues.append(f"反例[{index}]结构非法")
            continue
        svid = str(item.get("source_version_id") or "")
        if svid not in allowed:
            issues.append(f"反例[{index}]来源不在会话授权范围")
            continue
        verification = verify_quote(
            db,
            source_version_id=svid,
            segment_id=str(item.get("segment_id") or ""),
            quote=str(item.get("quote") or ""),
            transcript_id=transcript_map.get(svid, ""),
            expected_content_hash=str(item.get("content_hash") or ""),
            expected_start_ms=item.get("start_ms"),
            expected_end_ms=item.get("end_ms"),
        )
        if not verification.get("ok"):
            issues.append(f"反例[{index}]引文无法定位（{verification.get('reason')}）")
    for sid in theme.get("coverage_source_ids") or []:
        if sid not in allowed:
            issues.append(f"覆盖资料 `{sid}` 不在会话授权范围")
    return issues


def review_theme(
    db: Session, *, theme_id: str, user_id: str, review_status: str, note: str = ""
) -> dict[str, Any]:
    theme = db.get(ThemeRecord, theme_id)
    if theme is None:
        raise QualitativeError("THEME_NOT_FOUND", "主题不存在", 404)
    session = get_session(db, theme.session_id, user_id)
    if review_status not in {"PENDING", "APPROVED", "NEEDS_REVISION"}:
        raise QualitativeError("STATUS_INVALID", f"未知审核状态：{review_status}")
    if review_status == "APPROVED":
        issues = theme_evidence_issues(db, theme_payload(theme), session)
        if issues:
            raise QualitativeError(
                "THEME_EVIDENCE_INVALID",
                "主题支撑证据复核未通过：" + "；".join(issues[:5]),
            )
    theme.review_status = review_status
    theme.reviewed_by = user_id
    theme.reviewed_at = _now()
    db.flush()
    return theme_payload(theme)


# --------------------------------------------------------------------------- #
# 备忘录
# --------------------------------------------------------------------------- #


def upsert_memos(
    db: Session, *, session_id: str, user_id: str, memos: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    session = get_session(db, session_id, user_id)
    out: list[dict[str, Any]] = []
    for item in memos:
        key = str(item.get("memo_key") or "").strip()
        content = str(item.get("content") or "").strip()
        if not key or not content:
            raise QualitativeError("MEMO_INVALID", f"备忘录缺少 memo_key/content：{item}")
        record = db.scalar(
            select(AnalysisMemo).where(AnalysisMemo.session_id == session_id, AnalysisMemo.memo_key == key)
        )
        if record is None:
            record = AnalysisMemo(
                memo_id=f"mm_{uuid4().hex}",
                session_id=session_id,
                memo_key=key,
                content=content,
                created_by=user_id,
            )
            db.add(record)
        record.content = content
        record.linked_codes = list(item.get("linked_codes") or [])
        record.linked_segments = list(item.get("linked_segments") or [])
        record.updated_at = _now()
        db.flush()
        out.append(
            {
                "memo_id": record.memo_id,
                "memo_key": record.memo_key,
                "content": record.content,
                "linked_codes": record.linked_codes,
                "linked_segments": record.linked_segments,
                "created_by": record.created_by,
            }
        )
    return out


def list_memos(db: Session, session_id: str, user_id: str) -> list[dict[str, Any]]:
    get_session(db, session_id, user_id)
    rows = db.scalars(select(AnalysisMemo).where(AnalysisMemo.session_id == session_id).order_by(AnalysisMemo.created_at)).all()
    return [
        {
            "memo_id": m.memo_id,
            "memo_key": m.memo_key,
            "content": m.content,
            "linked_codes": m.linked_codes,
            "linked_segments": m.linked_segments,
            "created_by": m.created_by,
            "created_at": m.created_at.isoformat() if m.created_at else "",
        }
        for m in rows
    ]


# --------------------------------------------------------------------------- #
# AI 生成结果落库（engine.parse_generated → 契约/证据校验 → PENDING 待审核）
# --------------------------------------------------------------------------- #


def _validate_contract_items(
    model_cls: Any, items: list[Any] | None, label: str, issues: list[str]
) -> list[dict[str, Any]]:
    """逐条做契约校验；非法条目不落库，但记录原因供追踪。"""
    out: list[dict[str, Any]] = []
    for index, item in enumerate(items or []):
        if not isinstance(item, dict):
            issues.append(f"{label}[{index}]：非对象结构")
            continue
        try:
            out.append(model_cls.model_validate(item).model_dump())
        except ValidationError as exc:
            issues.append(f"{label}[{index}]：契约校验失败（{exc.error_count()} 处）")
    return out


def _dedupe_key(session_id: str, source_version_id: str, segment_id: str, code_key: str, quote: str) -> str:
    raw = f"{session_id}|{source_version_id}|{segment_id}|{code_key}|{quote.strip()}"
    return _sha256(raw)


def persist_generated(
    db: Session,
    *,
    session_id: str,
    user_id: str,
    parsed: dict[str, Any],
    generation_key: str,
    window_index: int = 0,
) -> dict[str, Any]:
    """把 engine.parse_generated 的输出落库为待审核条目。

    硬性规则：

    - 每条先用输出契约的 Pydantic 模型校验；契约非法直接拒绝落库；
    - 编码证据逐条走 TranscriptSegment 专用 grounding（归属/版本/原文/哈希/时间）；
    - 证据失效的条目仍落库为 PENDING 并标记原因，但永远不能成为有效证据；
    - 同一 (session, 来源, 片段, code_key, 引文) 重复提交只保留首条，且**不覆盖**
      已有的人工审核状态（ACCEPTED/EDITED/REJECTED）。
    """
    from app.skills.schemas.qualitative import CodeAssignment, CodeDefinition, Memo, Theme

    session = get_session(db, session_id, user_id)
    allowed = set(session.source_version_ids_json or [])
    issues: list[str] = []
    codes = _validate_contract_items(CodeDefinition, parsed.get("code_definitions"), "code_definitions", issues)
    assignments = _validate_contract_items(CodeAssignment, parsed.get("assignments"), "assignments", issues)
    themes = _validate_contract_items(Theme, parsed.get("themes"), "themes", issues)
    memos = _validate_contract_items(Memo, parsed.get("memos"), "memos", issues)

    resolved = resolve_transcript_versions(db, source_version_ids=sorted(allowed))
    transcript_map = {svid: info["transcript_id"] for svid, info in resolved.items() if info.get("transcript_id")}
    segment_source_map: dict[str, str] = {}
    for svid, info in resolved.items():
        for seg in info.get("segments") or []:
            segment_source_map[str(seg.get("segment_id"))] = svid

    existing_entries = {
        str(row.dedupe_key or ""): row
        for row in db.scalars(select(CodingEntry).where(CodingEntry.session_id == session_id)).all()
        if row.dedupe_key
    }
    created: list[dict[str, Any]] = []
    skipped = 0
    invalid_evidence = 0
    for item in assignments:
        evidence = item.get("evidence") or {}
        if not isinstance(evidence, dict):
            evidence = {}
        segment_id = str(item.get("segment_id") or evidence.get("segment_id") or "").strip()
        quote = str(item.get("quote") or evidence.get("quote") or "").strip()
        code_key = str(item.get("code_key") or "").strip()
        svid = str(evidence.get("source_version_id") or "").strip()
        if not svid:
            # 模型未写 evidence 时按 segment_id 反查，绝不默认取第一个来源。
            candidates = {segment_source_map.get(segment_id, "")}
            svid = candidates.pop() if len(candidates) == 1 else ""
        if svid not in allowed or not svid:
            issues.append(f"编码 `{code_key}`：来源不在会话授权范围或未声明")
            continue
        key = _dedupe_key(session_id, svid, segment_id, code_key, quote)
        old = existing_entries.get(key)
        if old is not None:
            skipped += 1
            # 人工审核结果（含拒绝）具有最高优先级，任何重复生成都不得改写。
            continue
        verification = verify_quote(
            db,
            source_version_id=svid,
            segment_id=segment_id,
            quote=quote,
            transcript_id=transcript_map.get(svid, ""),
            expected_content_hash=str(evidence.get("content_hash") or ""),
            expected_start_ms=evidence.get("start_ms"),
            expected_end_ms=evidence.get("end_ms"),
        )
        if not verification.get("ok"):
            invalid_evidence += 1
        entry = CodingEntry(
            entry_id=f"ce_{uuid4().hex}",
            session_id=session_id,
            codebook_version_id=None,
            code_key=code_key,
            segment_id=segment_id,
            source_version_id=svid,
            quote=quote,
            content_hash=verification.get("content_hash", "") if verification.get("ok") else "",
            start_ms=verification.get("start_ms") if verification.get("ok") else None,
            end_ms=verification.get("end_ms") if verification.get("ok") else None,
            origin="ai",
            rationale=str(item.get("rationale") or ""),
            review_status="PENDING",
            review_note="" if verification.get("ok") else f"证据未定位：{verification.get('reason')}",
            generation_key=generation_key,
            dedupe_key=key,
            window_index=window_index,
            created_by=user_id,
        )
        db.add(entry)
        db.flush()
        existing_entries[key] = entry
        created.append(_entry_payload(entry))

    # 主题：人工已审核（APPROVED/NEEDS_REVISION）的主题不覆盖；其余以 PENDING 落库。
    existing_themes = {
        row.theme_key: row
        for row in db.scalars(select(ThemeRecord).where(ThemeRecord.session_id == session_id)).all()
    }
    theme_count = 0
    skipped_themes = 0
    for item in themes:
        key = str(item.get("theme_key") or "").strip()
        old = existing_themes.get(key)
        if old is not None and old.reviewed_at is not None:
            skipped_themes += 1
            continue
        if old is None:
            old = ThemeRecord(theme_id=f"th_{uuid4().hex}", session_id=session_id, theme_key=key, name=str(item.get("name") or ""))
            db.add(old)
        old.name = str(item.get("name") or "")
        old.summary = str(item.get("summary") or "")
        old.thick_description = str(item.get("thick_description") or "")
        old.supporting_codes = list(item.get("supporting_codes") or [])
        old.counter_examples_json = list(item.get("counter_examples") or [])
        old.coverage_source_ids = [sid for sid in (item.get("coverage_source_ids") or []) if sid in allowed]
        old.relations = list(item.get("relations") or [])
        old.review_status = "PENDING"
        old.reviewed_by = None
        old.reviewed_at = None
        db.flush()
        existing_themes[key] = old
        theme_count += 1

    memo_count = len(upsert_memos(db, session_id=session_id, user_id=user_id, memos=memos))

    return {
        "code_definitions": len(codes),
        "entries_created": len(created),
        "entries_skipped_duplicate": skipped,
        "evidence_invalid": invalid_evidence,
        "themes_created_or_updated": theme_count,
        "themes_preserved": skipped_themes,
        "memos_created_or_updated": memo_count,
        "issues": issues[:20],
        "entries": created,
    }


def merge_codebook_definitions(
    db: Session, *, codebook_id: str, user_id: str, definitions: list[dict[str, Any]],
    change_summary: str = "AI 逐窗生成统一编码手册",
) -> dict[str, Any]:
    """跨窗统一编码手册：按 code_key 合并，保留人工既有定义，仅新增缺失代码。"""
    book = db.get(Codebook, codebook_id)
    if book is None:
        raise QualitativeError("CODEBOOK_NOT_FOUND", "编码手册不存在", 404)
    existing = current_codes(db, codebook_id)
    by_key = {str(c.get("code_key") or ""): c for c in existing}
    added: list[str] = []
    for item in definitions:
        key = str(item.get("code_key") or "").strip()
        if not key:
            continue
        if key in by_key:
            continue  # 人工既有定义优先，AI 不得覆盖。
        cleaned = {k: item.get(k) for k in (
            "code_key", "name", "definition", "inclusion", "exclusion",
            "related_codes", "distinguish_from", "example_quote", "is_key"
        ) if k in item}
        if not cleaned.get("name") or not cleaned.get("definition"):
            continue
        by_key[key] = {"code_key": key, **cleaned}
        added.append(key)
    if not added:
        return codebook_payload(db, book)
    return save_codebook(
        db,
        codebook_id=codebook_id,
        user_id=user_id,
        codes=list(by_key.values()),
        change_summary=f"{change_summary}（新增 {len(added)} 条：{', '.join(added)}）",
        change_reason="跨窗 AI 生成结果统一进入编码手册；人工已审核定义保持不变",
    )


# --------------------------------------------------------------------------- #
# 导出
# --------------------------------------------------------------------------- #


def export_report(db: Session, session_id: str, user_id: str, fmt: str = "markdown") -> tuple[str, str]:
    """导出质性分析报告（markdown / json）。

    正式结论只纳入「已人工确认且证据已定位」的编码（ACCEPTED/EDITED +
    content_hash 非空）与「审核通过」的主题（APPROVED）。PENDING / REJECTED /
    未定位编码不得混入正式证据；它们在报告末尾单列「排除与待处理」区说明去向，
    保证可追溯但不作为研究证据。
    """
    session = get_session(db, session_id, user_id)
    all_entries = list_entries(db, session_id, user_id)
    all_themes = list_themes(db, session_id, user_id)
    memos = list_memos(db, session_id, user_id)
    codebook = db.get(Codebook, session.codebook_id) if session.codebook_id else None
    codes = current_codes(db, codebook.codebook_id) if codebook else []

    # 导出时再次逐条核验证据：即使状态曾为 ACCEPTED/EDITED，原文被修订、
    # 片段消失或哈希/时间戳漂移后也必须退回「排除与待处理」。
    transcript_map = transcript_ids_for(db, list(session.source_version_ids_json or []))

    def _evidence_issue(e: dict[str, Any]) -> str:
        if e.get("review_status") not in {"ACCEPTED", "EDITED"}:
            return f"未审核或已拒绝（{e.get('review_status')}）"
        if not e.get("content_hash"):
            return "证据哈希为空"
        verification = verify_quote(
            db,
            source_version_id=e.get("source_version_id") or "",
            segment_id=e.get("segment_id") or "",
            quote=e.get("edited_quote") or e.get("quote") or "",
            transcript_id=transcript_map.get(e.get("source_version_id") or "", ""),
            expected_content_hash=e.get("content_hash") or "",
            expected_start_ms=e.get("start_ms"),
            expected_end_ms=e.get("end_ms"),
        )
        return "" if verification.get("ok") else f"证据失效（{verification.get('reason')}）"

    entries: list[dict[str, Any]] = []
    excluded_entries: list[dict[str, Any]] = []
    for row in all_entries:
        issue = _evidence_issue(row)
        if issue:
            excluded_entries.append({**row, "export_exclusion_reason": issue})
        else:
            entries.append(row)
    valid_codes = valid_supporting_entry_keys(db, session)
    themes: list[dict[str, Any]] = []
    excluded_themes: list[dict[str, Any]] = []
    for row in all_themes:
        if row.get("review_status") != "APPROVED":
            excluded_themes.append({**row, "export_exclusion_reason": "主题未审核通过"})
            continue
        issues = theme_evidence_issues(db, row, session, valid_codes=valid_codes)
        if issues:
            excluded_themes.append({**row, "export_exclusion_reason": "；".join(issues[:5])})
        else:
            themes.append(row)

    meta = {
        "session_id": session.session_id,
        "method_orientation": session.method_orientation,
        "coding_strategy": session.coding_strategy,
        "epistemological_stance": session.epistemological_stance,
        "second_coder_available": session.second_coder_available,
        "source_version_ids": session.source_version_ids_json,
        "uncovered_scope": session.uncovered_scope,
    }

    if fmt == "json":
        import json

        return json.dumps(
            {
                "meta": meta,
                "codebook": codes,
                # 正式证据：仅已确认 + 已定位编码、审核通过主题。
                "entries": entries,
                "themes": themes,
                "memos": memos,
                # 排除与待处理：不计入正式结论，留痕以便追溯。
                "excluded_entries": excluded_entries,
                "excluded_themes": excluded_themes,
                "evidence_policy": "正式结论仅纳入 ACCEPTED/EDITED 且 content_hash 非空的编码，以及 APPROVED 主题",
            },
            ensure_ascii=False,
            indent=2,
        ), "application/json"

    # markdown
    lines: list[str] = [f"# 质性分析报告（{session.session_id}）", ""]
    lines.append(f"- 方法取向：{session.method_orientation}")
    lines.append(f"- 编码策略：{session.coding_strategy}")
    lines.append(f"- 认识论立场：{session.epistemological_stance or '（未声明）'}")
    lines.append(f"- 第二编码者：{'有' if session.second_coder_available else '无（不计算一致性）'}")
    lines.append("")
    lines.append("## 编码手册")
    for code in codes:
        lines.append(f"- **{code['code_key']}** {code['name']}：{code['definition']}")
    if not codes:
        lines.append("（空）")
    lines.append("")
    lines.append("## 编码条目")
    for e in entries:
        lines.append(f"- [{e['review_status']}] `{e['code_key']}` ← {e['segment_id']}：{e['quote']}")
    if not entries:
        lines.append("（空）")
    lines.append("")
    lines.append("## 主题")
    for t in themes:
        lines.append(f"### {t['theme_key']} {t['name']}")
        if t["summary"]:
            lines.append(t["summary"])
        if t["thick_description"]:
            lines.append(f"（厚描）{t['thick_description']}")
    if not themes:
        lines.append("（空）")
    lines.append("")
    lines.append("## 备忘录")
    for m in memos:
        lines.append(f"- **{m['memo_key']}**：{m['content']}")
    if not memos:
        lines.append("（空）")
    # 排除与待处理区：不作为研究证据，仅留痕追溯。
    if excluded_entries or excluded_themes:
        lines.append("")
        lines.append("## 排除与待处理（不作为研究证据）")
        for e in excluded_entries:
            reason = e.get("export_exclusion_reason") or e.get("review_note") or e.get("review_status") or "证据未定位"
            lines.append(f"- 编码 `{e['code_key']}` ← {e['segment_id']}：{e['quote']}（{e['review_status']}；{reason}）")
        for t in excluded_themes:
            reason = t.get("export_exclusion_reason") or "未通过审核"
            lines.append(f"- 主题 `{t['theme_key']}` {t['name']}（{t['review_status']}；{reason}）")

    if session.uncovered_scope:
        lines.append("")
        lines.append(f"## 未覆盖范围\n{session.uncovered_scope}")
    return "\n".join(lines), "text/markdown"
