"""Controlled corpus loading and prompt preparation for interview analysis.

The module deliberately keeps the source boundary in SQLAlchemy queries.  It does
not read files from arbitrary paths and it never treats keyword-search results as
the complete interview corpus.
"""

from __future__ import annotations

import re
import hashlib
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.adapter import LLMAdapter, LLMError
from app.core.db_models import Evidence, Segment, Source, SourceVersion
from app.schemas.v2 import EvidenceItem


class InterviewAnalysisUnavailable(RuntimeError):
    """Raised when a real model is required but is not configured."""


@dataclass(slots=True)
class AnalysisSegment:
    source_id: str
    source_title: str
    source_type: str
    source_version_id: str
    file_name: str
    segment_id: str
    ordinal: int
    locator: dict[str, Any]
    text: str
    speaker: str
    evidence_id: str = ""


@dataclass(slots=True)
class InterviewCorpus:
    segments: list[AnalysisSegment]
    scope: dict[str, Any]


MAX_ANALYSIS_CHUNKS = 24


def load_interview_corpus(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    selected_source_ids: list[str] | None = None,
    version_ids: list[str] | None = None,
    interview_only: bool = False,
) -> InterviewCorpus:
    """Load the latest ready version of only the user's project sources."""
    statement = (
        select(Source, SourceVersion, Segment)
        .join(SourceVersion, SourceVersion.source_id == Source.source_id)
        .join(Segment, Segment.source_version_id == SourceVersion.source_version_id)
        .where(
            Source.owner_user_id == user_id,
            Source.resource_scope == "project",
            Source.project_id == project_id,
            Source.deleted_at.is_(None),
        )
        .order_by(Source.created_at, Source.source_id, SourceVersion.version_number, Segment.ordinal)
    )
    if selected_source_ids:
        statement = statement.where(Source.source_id.in_(selected_source_ids))
    if version_ids is not None:
        statement = statement.where(SourceVersion.source_version_id.in_(version_ids))

    rows = db.execute(statement).all()
    latest: dict[str, int] = {}
    for source, version, _segment in rows:
        latest[source.source_id] = max(latest.get(source.source_id, 0), version.version_number)

    segments: list[AnalysisSegment] = []
    source_info: dict[str, dict[str, Any]] = {}
    skipped_sources: list[dict[str, str]] = []
    sections = {}
    processed = 0
    excluded = set()
    for source, version, segment in rows:
        source_info[source.source_id] = {
            "source_id": source.source_id,
            "title": source.title,
            "file_name": version.file_name,
            "source_type": source.source_type,
            "source_version_id": version.source_version_id,
            "version_number": version.version_number,
            "process_status": version.process_status,
        }
        if version_ids is None and version.version_number != latest[source.source_id]:
            continue
        if version.process_status != "READY":
            continue
        if interview_only and (source.source_type not in {"interview", "observation"}
                               or not is_interview_file(version.file_name)):
            excluded.add(version.source_version_id)
            continue
        text = (segment.original_text or "").strip()
        if not text:
            continue
        processed += 1
        section = sections.get(version.source_version_id, "")
        if re.match(r"^#{1,6}\s", text) or re.fullmatch(
            r"(?:[一二三四五六七八九十\d]+[、.]\s*)?(?:访谈提纲|访谈正文|访谈记录|对话记录|关键观点|研究者摘要|整理说明|观点摘要)[:：]?", text
        ):
            section = section_kind(text) or "body"
            sections[version.source_version_id] = section
        dialogue = split_dialogue(text)
        if dialogue is None:
            if not interview_only:
                continue
            dialogue = (text, "metadata", {})
        utterance, speaker, extra_locator = dialogue
        if section in {"outline", "summary", "notes", "metadata"}:
            speaker = section
        if speaker == "respondent":
            if is_placeholder(utterance):
                speaker = "redacted"
            elif is_brief_acknowledgement(utterance):
                speaker = "filler"
        if speaker in {"outline", "summary", "notes", "metadata", "redacted", "filler"} and not interview_only:
            continue
        if not utterance.strip():
            continue
        locator = {**(segment.locator or {}), **extra_locator}
        segments.append(
            AnalysisSegment(
                source_id=source.source_id,
                source_title=source.title,
                source_type=source.source_type,
                source_version_id=version.source_version_id,
                file_name=version.file_name,
                segment_id=segment.segment_id,
                ordinal=segment.ordinal,
                locator=locator,
                text=utterance,
                speaker=speaker,
            )
        )

    for info in source_info.values():
        if info["process_status"] != "READY":
            skipped_sources.append({"source_id": info["source_id"], "title": info["title"], "reason": info["process_status"]})

    respondent_count = sum(item.speaker == "respondent" for item in segments)
    interviewer_count = sum(item.speaker == "interviewer" for item in segments)
    unknown_count = sum(item.speaker == "unknown" for item in segments)
    analyzed = [s for s in segments if s.speaker == "respondent"] if interview_only else segments
    total_chars = sum(len(item.text) for item in analyzed)
    scope = {
        "project_id": project_id,
        "selected_source_ids": selected_source_ids or list(source_info),
        "source_count": len({item.source_id for item in segments}),
        "source_versions": sorted({item.source_version_id for item in segments}),
        "analyzed_segment_count": len(analyzed),
        "segment_count": processed if interview_only else len(segments),
        "excluded_count": len(excluded),
        "analyzed_chars": total_chars,
        "coverage_ratio": len(analyzed) / len(segments) if segments else 0.0,
        "speaker_counts": {
            "respondent": respondent_count,
            "interviewer": interviewer_count,
            "unknown": unknown_count,
            **{kind: sum(item.speaker == kind for item in segments)
               for kind in ("outline", "summary", "notes", "metadata", "redacted", "filler")},
        },
        "skipped_sources": skipped_sources,
        "source_files": [
            {
                "source_id": item.source_id,
                "title": item.source_title,
                "file_name": item.file_name,
                "source_version_id": item.source_version_id,
            }
            for item in _unique_sources(segments)
        ],
        "limitations": ["已排除提纲、未转写媒体或不支持的文件。"] if excluded else [],
    }
    if unknown_count:
        scope["limitations"].append("部分段落无法从原文标签确定说话人，模型不得将其确定为受访者观点。")
    if skipped_sources:
        scope["limitations"].append("部分资料尚未处理完成，未纳入本次归纳。")
    if selected_source_ids and not segments:
        scope["limitations"].append("选定资料没有可分析的已就绪文本片段。")
    return InterviewCorpus(segments=segments, scope=scope)


def ensure_evidence_records(db: Session, segments: list[AnalysisSegment], *, commit: bool = True) -> dict[str, EvidenceItem]:
    """Create/reuse persisted evidence IDs for the exact analyzed segments."""

    if not segments:
        return {}
    segment_ids = [item.segment_id for item in segments]
    existing = db.scalars(select(Evidence).where(Evidence.segment_id.in_(segment_ids))).all()
    by_segment = {(item.segment_id, item.quote): item for item in existing if item.segment_id}
    for segment in segments:
        evidence = by_segment.get((segment.segment_id, segment.text))
        if evidence and (evidence.source_version_id != segment.source_version_id
                         or evidence.content_hash != hashlib.sha256(segment.text.encode("utf-8")).hexdigest()):
            raise ValueError("历史证据与当前资料版本或引文摘要不符，请重新核验原文。")
        if evidence is None:
            evidence = Evidence(
                evidence_id=f"ev_{uuid4().hex[:12]}",
                source_version_id=segment.source_version_id,
                segment_id=segment.segment_id,
                resource_scope="project",
                locator=segment.locator,
                quote=segment.text,
                content_hash=hashlib.sha256(segment.text.encode("utf-8")).hexdigest(),
                review_status="NOT_REQUIRED",
            )
            db.add(evidence)
            by_segment[segment.segment_id, segment.text] = evidence
        segment.evidence_id = evidence.evidence_id
    if commit:
        db.commit()
    else:
        db.flush()
    return {
        segment.evidence_id: EvidenceItem(
            evidence_id=segment.evidence_id,
            resource_scope="project",
            source_id=segment.source_id,
            source_version_id=segment.source_version_id,
            segment_id=segment.segment_id,
            locator=segment.locator,
            quote=segment.text,
            review_status=by_segment[segment.segment_id, segment.text].review_status,
            source_title=segment.source_title,
            file_name=segment.file_name,
        )
        for segment in segments
    }


INTERVIEWER_LABELS = ("采访者", "采访人", "访谈者", "调查员", "研究者", "主持人", "提问者", "interviewer")
RESPONDENT_LABELS = ("受访者", "被访者", "回答者", "访谈对象", "受访人", "respondent")
_SINGLE_CHAR_LABELS = {"q": "interviewer", "问": "interviewer", "a": "respondent", "答": "respondent"}
_NON_CONTENT = {"", "—", "-", "–", "无"}


def section_kind(value: str) -> str:
    for kind, pattern in (
        ("outline", r"访谈提纲|采访提纲|问题清单|访谈大纲"),
        ("summary", r"关键观点|观点摘要|主要观点|研究者(?:摘要|总结|解读)|访谈摘要|观点汇总"),
        ("notes", r"整理说明|整理状态|核验说明|整理者|编者按|脱敏说明"),
        ("metadata", r"访谈基本信息|权限及核验"),
    ):
        if re.search(pattern, value):
            return kind
    return ""


def is_interview_file(name: str) -> bool:
    return bool(re.search(r"\.(?:txt|md|markdown|docx?|pdf)$", name, re.I)) and not section_kind(name)


def is_placeholder(value: str) -> bool:
    value = re.sub(r"^(?:受访者|被访者|回答者|答|回答)\d*\s*[：:]", "", value)
    value = re.sub(r"[\[【（(][^\]】）)]*(?:隐去|省略|删除|脱敏|略去|屏蔽|隐匿|略)[^\]】）)]*[\]】）)]", "", value)
    return not re.sub(r"[\W_xX某]", "", value) or value.strip() in {"已隐去", "已脱敏", "已删除", "略"}


_BRIEF_ACK = re.compile(
    r"^(?:(?:好的|好吧|好|嗯|哦|噢|行|可以|对|是的|对的|是|没错|明白|我知道了|我明白了|我懂了|知道了|知道|懂了|了解|ok)"
    r"[\s，,。.、！!~…]*)+$",
    re.IGNORECASE,
)


def is_brief_acknowledgement(value: str) -> bool:
    """纯应答/寒暄（如「好的好的。」「对对对。」）不含可编码语义，不计入有效回答。

    这类片段若留在「有效回答」里，模型会按「拒绝仅含占位符的摘录」不为其生成编码，
    而程序化三级编码要求每条有效回答至少一项编码，导致整次分析反复失败。
    """
    cleaned = re.sub(r"^(?:受访者|被访者|回答者|答|回答)\d*\s*[：:]", "", str(value or "")).strip()
    return bool(cleaned) and len(cleaned) <= 12 and bool(_BRIEF_ACK.fullmatch(cleaned))


def _label_kind(value: str) -> str | None:
    normalized = re.sub(r"[\s\[\]【】()（）:：\-_#]", "", str(value or ""))
    normalized = re.sub(r"\d+$", "", normalized)
    if not normalized:
        return None
    if normalized.lower() in _SINGLE_CHAR_LABELS:
        return _SINGLE_CHAR_LABELS[normalized.lower()]
    if normalized in RESPONDENT_LABELS:
        return "respondent"
    if normalized in INTERVIEWER_LABELS:
        return "interviewer"
    for labels, role in ((RESPONDENT_LABELS, "respondent"), (INTERVIEWER_LABELS, "interviewer")):
        if any(re.fullmatch(re.escape(label) + r"[A-Za-z一二三四五六七八九十甲乙丙丁]?", normalized, re.I) for label in labels):
            return role
    return None


def split_dialogue(text: str) -> tuple[str, str, dict[str, Any]] | None:
    """Extract the utterance and speaker role from one parsed segment.

    Interview transcripts are frequently uploaded as Markdown tables
    (``| 对话编号 | 页 | 说话人角色 | 原始表述 | ... |``).  The parser keeps one
    table row per segment, so the speaker label sits in the middle of the text
    instead of at its start.  Reading the row properly keeps genuine respondent
    utterances analysable and drops metadata rows that are not speech at all.

    Returns ``None`` when the segment should not enter the interview corpus.
    """

    stripped = str(text or "").strip()
    if not stripped.startswith("|") or stripped.count("|") < 2:
        heading = re.split(r"[:：]", stripped, 1)[0]
        kind = section_kind(heading) if len(heading) < 45 else ""
        return stripped, kind or identify_speaker(stripped), {}

    cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped.strip("|"))]
    content_cells = [cell for cell in cells if cell]
    if not content_cells:
        return None
    if all(re.fullmatch(r":?-{2,}:?", cell) for cell in content_cells):
        return None
    header_tokens = {"字段", "对话编号", "变量名", "题号", "指标/题号", "序号", "编号", "时间戳/段落", "说话人角色"}
    if any(cell in header_tokens for cell in content_cells):
        return None

    kinds = [_label_kind(cell) for cell in cells]
    speaker_index = next((index for index, kind in enumerate(kinds) if kind), None)
    if speaker_index is None:
        # Two-column rows are document metadata (访谈ID/日期/权限), not speech.
        if len(content_cells) <= 2:
            return None
        return "；".join(cell for cell in content_cells if cell not in _NON_CONTENT), "unknown", {}

    meta: dict[str, Any] = {"speaker_label": cells[speaker_index]}
    if speaker_index >= 1 and cells[0]:
        meta["row_id"] = cells[0]
    for cell in cells[:speaker_index]:
        if "页" in cell:
            meta["page"] = cell
    # Only the utterance column is speech. Later columns are translations or notes.
    if speaker_index + 1 >= len(cells):
        return None
    utterance = cells[speaker_index + 1]
    if not utterance or utterance in {"—", "-", "–"}:
        return stripped, "redacted", meta
    return utterance, kinds[speaker_index], meta


def identify_speaker(text: str) -> str:
    """Return a conservative label; unknown is preferred over an unsafe guess."""

    value = text.strip()
    label_kind = _label_kind(value.split("：", 1)[0].split(":", 1)[0])
    if label_kind:
        return label_kind
    interviewer = r"(?:采访人|采访者|访谈者|调查员|研究者|主持人|提问者|interviewer|q)"
    respondent = r"(?:受访者|被访者|回答者|respondent|访谈对象|受访人|a|r)"
    if re.match(rf"^\s*[\[【(]?(?:{interviewer})\s*\d*\s*[\]】)：:：-]", value, flags=re.IGNORECASE):
        return "interviewer"
    if re.match(rf"^\s*[\[【(]?(?:{respondent})\s*\d*\s*[\]】)：:：-]", value, flags=re.IGNORECASE):
        return "respondent"
    if re.match(r"^\s*(问|问题|提问)\s*[：:]", value):
        return "interviewer"
    if re.match(r"^\s*(答|回答)\s*[：:]", value):
        return "respondent"
    return "unknown"


def _unique_sources(segments: list[AnalysisSegment]) -> list[AnalysisSegment]:
    seen: set[str] = set()
    result: list[AnalysisSegment] = []
    for segment in segments:
        if segment.source_id not in seen:
            seen.add(segment.source_id)
            result.append(segment)
    return result


def _chunk_segments(segments: list[AnalysisSegment], max_chars: int = 14000) -> list[list[AnalysisSegment]]:
    chunks: list[list[AnalysisSegment]] = []
    current: list[AnalysisSegment] = []
    current_chars = 0
    for segment in segments:
        line_size = len(segment.text) + len(segment.evidence_id) + 80
        if current and current_chars + line_size > max_chars:
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(segment)
        current_chars += line_size
    if current:
        chunks.append(current)
    return chunks


def _evidence_block(segments: list[AnalysisSegment]) -> str:
    lines: list[str] = []
    for segment in segments:
        locator = ", ".join(f"{key}={value}" for key, value in segment.locator.items()) or "位置未知"
        lines.append(
            f"[EVIDENCE:{segment.evidence_id}] [资料={segment.source_title}] "
            f"[文件={segment.file_name}] [说话人={segment.speaker}] [位置={locator}]\n{segment.text}"
        )
    return "\n\n".join(lines)


SYSTEM_PROMPT = """你是一名辅助田野调查研究的 AI 助手。
请基于提供的真实访谈资料，回答用户提出的研究问题。
采访人的问题只能作为上下文，不得当作受访者观点；说话人不确定的段落必须标注不确定，不得擅自指定身份。
不得虚构受访者原话、研究事实或统计数据。每项主要观点尽可能引用提供的 [EVIDENCE:...] 标记。
请先使用完整的 [EVIDENCE:...] 标记引用，系统会在展示前转换为短编号；不要自行编造 [1]、[2] 等编号。
如果资料覆盖不足，明确说明实际分析范围、未覆盖内容和待核验事项，不得声称分析了没有提供的资料。
输出使用清晰的 Markdown，按任务需要包含核心观点、主题归纳、原文证据、研究启示和资料限制。"""


async def analyze_interview(
    llm: LLMAdapter,
    *,
    question: str,
    corpus: InterviewCorpus,
    multi_source: bool = False,
) -> tuple[str, dict[str, Any]]:
    if not llm.enabled:
        raise InterviewAnalysisUnavailable("服务器尚未配置可用的 DeepSeek 模型，访谈归纳未执行。")
    all_chunks = _chunk_segments(corpus.segments)
    chunks = all_chunks[:MAX_ANALYSIS_CHUNKS]
    if not chunks:
        raise InterviewAnalysisUnavailable("当前选定资料没有可分析的已就绪文本。")

    if len(chunks) == 1:
        answer = await llm.generate(
            system=SYSTEM_PROMPT,
            user=_analysis_prompt(question, corpus.scope, _evidence_block(chunks[0]), multi_source=multi_source),
        )
    else:
        notes: list[str] = []
        for index, chunk in enumerate(chunks, start=1):
            notes.append(
                await llm.generate(
                    system=SYSTEM_PROMPT + "\n当前是分批阅读阶段，只输出可核验的主题笔记，不要补写资料外内容。",
                    user=(
                        f"用户问题：{question}\n这是第 {index}/{len(chunks)} 批资料。\n"
                        "只根据本批资料提取受访者表达的内容，并保留 [EVIDENCE:...] 标记：\n\n"
                        + _evidence_block(chunk)
                    ),
                )
            )
        answer = await llm.generate(
            system=SYSTEM_PROMPT,
            user=(
                f"用户问题：{question}\n以下是分批阅读得到的主题笔记。请综合去重并回答问题，保留笔记中真实存在的 [EVIDENCE:...] 标记。\n\n"
                + "\n\n--- 分批笔记 ---\n\n".join(notes)
            ),
        )
    if not answer:
        raise LLMError("模型服务没有返回访谈归纳结果。")
    scope = dict(corpus.scope)
    scope["chunk_count"] = len(chunks)
    scope["analysis_strategy"] = "full_text" if len(chunks) == 1 else "chunked_full_text"
    if len(all_chunks) > MAX_ANALYSIS_CHUNKS:
        analyzed_segments = [segment for chunk in chunks for segment in chunk]
        analyzed_chars = sum(len(segment.text) for segment in analyzed_segments)
        total_chars = max(int(scope.get("analyzed_chars", 0)), analyzed_chars)
        scope["analyzed_segment_count"] = len(analyzed_segments)
        scope["analyzed_chars"] = analyzed_chars
        scope["coverage_ratio"] = round(analyzed_chars / total_chars, 4) if total_chars else 0.0
        scope.setdefault("limitations", []).append(
            f"资料分批数超过单次安全上限 {MAX_ANALYSIS_CHUNKS}，本次未覆盖 {len(all_chunks) - MAX_ANALYSIS_CHUNKS} 批文本。"
        )
    return answer, scope


def _analysis_prompt(question: str, scope: dict[str, Any], evidence: str, *, multi_source: bool) -> str:
    comparison = "请特别比较不同资料之间的共同点、差异和可能原因。" if multi_source else "请围绕受访者表达的主要观点进行主题归纳。"
    return (
        f"用户问题：{question}\n{comparison}\n"
        f"本次实际资料范围：{scope['source_files']}；共 {scope['segment_count']} 个已处理片段。\n"
        f"说话人识别统计：{scope['speaker_counts']}。\n"
        "请不要把 interviewer 段落写成 respondent 的观点；unknown 段落只能作为不确定上下文。\n\n"
        "真实访谈资料如下：\n" + evidence
    )


def normalize_citations(answer: str, evidence_by_id: dict[str, EvidenceItem]) -> tuple[str, list[EvidenceItem], list[str]]:
    """Replace long internal markers with short numbered citations and validate them."""

    marker = re.compile(r"\[(?:EVIDENCE:|evidence:)([A-Za-z0-9_-]+)\]|\[\[([A-Za-z0-9_-]+)\]\]")
    cited: list[EvidenceItem] = []
    index_by_id: dict[str, int] = {}
    unresolved: list[str] = []

    def replace(match: re.Match[str]) -> str:
        evidence_id = match.group(1) or match.group(2)
        if evidence_id not in evidence_by_id:
            unresolved.append(evidence_id)
            return ""
        if evidence_id not in index_by_id:
            index_by_id[evidence_id] = len(cited) + 1
            cited.append(evidence_by_id[evidence_id].model_copy(update={"citation_index": index_by_id[evidence_id]}))
        return f"[{index_by_id[evidence_id]}]"

    return marker.sub(replace, answer), cited, unresolved
