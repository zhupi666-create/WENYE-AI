"""阶段六A：文献论断的语义核验（辅助定位，不做真值裁决）。

阶段二的核验只到「这条引用能不能在项目文献库里对上题录」。到了报告层面，
真正要回答的是另一件事：**这句论断，原文里到底有没有说**。

这里的做法刻意保守：

* 只用**已授权并已导入的全文**（``LiteratureRecord.fulltext_source_version_id``
  指向本项目的资料版本），不联网、不接任何外部检索 API；
* 系统做的事是**定位**——在原文里找出与论断字面覆盖度最高的片段，给出定位符
  与支持程度，供人去看原文；
* 支持程度只是字面覆盖，不等于「论断成立」；``verified`` 恒为 False，
  只有人工确认才能把状态改成 MANUALLY_CONFIRMED；
* 题录没有全文时，状态直接是 ``NO_FULLTEXT``，**不得**宣称已证实。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import (
    LiteratureClaim,
    LiteratureRecord,
    Project,
    Segment,
    Source,
    SourceVersion,
)

# 字面覆盖度的三档阈值。只用于描述「片段覆盖了论断多少字面内容」。
_STRONG = 0.55
_PARTIAL = 0.35
_WEAK = 0.15

_SENTENCE_RE = re.compile(r"[^\n。！？!?]{4,}[。！？!?]?")


class ClaimError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _owned_project(db: Session, project_id: str, user_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id:
        raise ClaimError("PROJECT_FORBIDDEN", "项目不存在或无权访问", 404)
    return project


def _tokens(text: str) -> set[str]:
    lowered = (text or "").lower()
    latin = set(re.findall(r"[a-z0-9]{2,}", lowered))
    han = re.sub(r"[^\u4e00-\u9fff]", "", lowered)
    bigrams = {han[index : index + 2] for index in range(len(han) - 1)}
    if han and not bigrams:
        bigrams = {han}
    return latin | bigrams


def _sentences(text: str) -> list[tuple[str, int, int]]:
    return [(match.group(0).strip(), match.start(), match.end()) for match in _SENTENCE_RE.finditer(text or "") if match.group(0).strip()]


def _overlap(claim_tokens: set[str], sentence: str) -> float:
    if not claim_tokens:
        return 0.0
    sent_tokens = _tokens(sentence)
    if not sent_tokens:
        return 0.0
    return len(claim_tokens & sent_tokens) / len(claim_tokens)


def support_level(score: float) -> str:
    if score >= _STRONG:
        return "strong"
    if score >= _PARTIAL:
        return "partial"
    if score >= _WEAK:
        return "weak"
    return "none"


def locate_snippet(claim_text: str, fulltext: str) -> dict[str, Any]:
    """在全文里找覆盖度最高的片段。找不到就给空片段，不编造。"""

    claim_tokens = _tokens(claim_text)
    sentences = _sentences(fulltext)
    if not sentences:
        return {"snippet": "", "locator": {}, "score": 0.0, "level": "none"}
    best_index = -1
    best_score = 0.0
    for index, (sentence, _start, _end) in enumerate(sentences):
        score = _overlap(claim_tokens, sentence)
        if score > best_score:
            best_score = score
            best_index = index
    if best_index < 0:
        return {"snippet": "", "locator": {}, "score": 0.0, "level": "none"}
    start_sentence = sentences[best_index]
    # 带上一句作为上下文，避免只看到半句判断不了指代。
    context_start = max(0, best_index - 1)
    context = "\n".join(item[0] for item in sentences[context_start : best_index + 1])
    return {
        "snippet": context,
        "locator": {
            "sentence_index": best_index,
            "char_start": start_sentence[1],
            "char_end": sentences[best_index][2],
            "matched_sentence": start_sentence[0],
        },
        "score": round(best_score, 4),
        "level": support_level(best_score),
    }


def _fulltext_text(db: Session, record: LiteratureRecord) -> tuple[str, str | None]:
    """返回 (全文, 版本 id)。只认本项目、未删除、已就绪的来源。"""

    version_id = record.fulltext_source_version_id
    if not version_id:
        return "", None
    version = db.get(SourceVersion, version_id)
    if version is None:
        return "", None
    source = db.get(Source, version.source_id)
    if source is None or source.deleted_at is not None:
        return "", None
    if source.project_id and source.project_id != record.project_id:
        return "", None
    segments = db.scalars(
        select(Segment).where(Segment.source_version_id == version_id).order_by(Segment.ordinal)
    ).all()
    text = "\n".join(segment.original_text or "" for segment in segments)
    return text, version_id


def _payload(row: LiteratureClaim) -> dict[str, Any]:
    return {
        "claim_id": row.claim_id,
        "project_id": row.project_id,
        "record_id": row.record_id,
        "claim_text": row.claim_text,
        "citation_label": row.citation_label,
        "status": row.status,
        "support_level": row.support_level,
        "support_score": row.support_score,
        "snippet": row.snippet,
        "snippet_locator": row.snippet_locator or {},
        "fulltext_source_version_id": row.fulltext_source_version_id,
        "ai_assessment": row.ai_assessment or {},
        "reviewer_note": row.reviewer_note,
        "reviewed_by": row.reviewed_by,
        "reviewed_at": row.reviewed_at,
        # 系统永不认定论断已被证实；只有人工确认能改变这个字段。
        "verified": row.status == "MANUALLY_CONFIRMED",
        "verified_by_system": False,
        "created_at": row.created_at,
    }


def create_claim(
    db: Session,
    *,
    user_id: str,
    project_id: str,
    claim_text: str,
    record_id: str | None = None,
    citation_label: str = "",
) -> dict[str, Any]:
    _owned_project(db, project_id, user_id)
    text = (claim_text or "").strip()
    if len(text) < 6:
        raise ClaimError("CLAIM_TOO_SHORT", "论断过短，无法核验", 400)
    record: LiteratureRecord | None = None
    if record_id:
        record = db.get(LiteratureRecord, record_id)
        if record is None or record.project_id != project_id or record.deleted_at is not None:
            raise ClaimError("LITERATURE_NOT_FOUND", "文献题录不存在或不属于该项目", 404)

    fulltext, version_id = _fulltext_text(db, record) if record else ("", None)
    row = LiteratureClaim(
        claim_id=f"lc_{uuid4().hex[:12]}",
        project_id=project_id,
        owner_user_id=user_id,
        record_id=record_id,
        claim_text=text,
        normalized_claim=re.sub(r"\s+", "", text).lower(),
        citation_label=citation_label or (record.title[:200] if record else ""),
    )
    if not fulltext:
        row.status = "NO_FULLTEXT"
        row.support_level = "none"
        row.snippet = ""
        row.snippet_locator = {
            "reason": "该题录未关联已授权全文" if record else "未指定文献题录",
            "note": "无全文时系统不能核验这条论断，也不得宣称已证实。",
        }
    else:
        located = locate_snippet(text, fulltext)
        row.status = "LOCATED"
        row.support_level = located["level"]
        row.support_score = float(located["score"])
        row.snippet = located["snippet"]
        row.snippet_locator = located["locator"]
        row.fulltext_source_version_id = version_id
    db.add(row)
    db.flush()
    return _payload(row)


def list_claims(db: Session, *, user_id: str, project_id: str) -> list[dict[str, Any]]:
    _owned_project(db, project_id, user_id)
    rows = db.scalars(
        select(LiteratureClaim)
        .where(LiteratureClaim.project_id == project_id, LiteratureClaim.owner_user_id == user_id)
        .order_by(LiteratureClaim.created_at.desc())
    ).all()
    return [_payload(row) for row in rows]


def _owned_claim(db: Session, claim_id: str, user_id: str) -> LiteratureClaim:
    row = db.get(LiteratureClaim, claim_id)
    if row is None or row.owner_user_id != user_id:
        raise ClaimError("CLAIM_NOT_FOUND", "论断核验记录不存在", 404)
    return row


def confirm_claim(
    db: Session, *, user_id: str, claim_id: str, decision: str, note: str = ""
) -> dict[str, Any]:
    """人工确认。这是唯一能把状态推到 CONFIRMED 的入口。"""

    if decision not in {"CONFIRMED", "REJECTED"}:
        raise ClaimError("INVALID_DECISION", "人工确认只接受 CONFIRMED 或 REJECTED", 400)
    row = _owned_claim(db, claim_id, user_id)
    if row.status == "NO_FULLTEXT":
        raise ClaimError(
            "NO_FULLTEXT_CANNOT_CONFIRM",
            "该论断没有已授权全文，系统不提供「已证实」结论；如需引用请先导入并授权全文",
            409,
        )
    row.status = "MANUALLY_CONFIRMED" if decision == "CONFIRMED" else "MANUALLY_REJECTED"
    row.reviewed_by = user_id
    row.reviewed_at = datetime.utcnow()
    row.reviewer_note = note
    db.flush()
    return _payload(row)


async def ai_assess_claim(
    db: Session, *, user_id: str, claim_id: str, usage_recorder=None
) -> dict[str, Any]:
    """可选的模型辅助判断。

    只在有全文、有片段、且模型可用时执行。结果写进 ``ai_assessment``，
    状态置为 ``AI_ASSISTED``——仍然不是「已核实」。
    """

    row = _owned_claim(db, claim_id, user_id)
    if row.status == "NO_FULLTEXT" or not row.snippet:
        raise ClaimError("NO_FULLTEXT", "没有可用的原文片段，无法做辅助判断", 409)
    if not settings.external_calls_enabled:
        raise ClaimError("MODEL_DISABLED", "模型调用已关闭，可用人工对照原文确认", 503)

    from app.agent.adapter import LLMAdapter, LLMError

    adapter = LLMAdapter(usage_recorder=usage_recorder)
    if not adapter.enabled:
        raise ClaimError("LLM_NOT_CONFIGURED", "未配置模型服务", 503)
    system = (
        "你是文献核验助手。只比较给定论断与原文片段，判断片段是否支持该论断。"
        "严禁补充片段之外的信息，严禁判断研究质量。只输出 JSON："
        '{"support":"yes|partial|no|unclear","reason":"不超过80字，必须指出片段中的依据"}'
    )
    user = f"论断：{row.claim_text}\n\n原文片段：\n{row.snippet}"
    try:
        raw = await adapter.generate(system=system, user=user, response_format="json_object", max_tokens=300)
    except LLMError as exc:
        raise ClaimError("MODEL_FAILED", f"模型辅助判断失败：{exc}", 502) from exc
    if not raw:
        raise ClaimError("MODEL_DISABLED", "模型未返回内容，可用人工对照原文确认", 503)
    import json

    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ClaimError("MODEL_OUTPUT_INVALID", "模型输出不是合法 JSON", 502) from exc
    support = str(parsed.get("support") or "unclear")
    if support not in {"yes", "partial", "no", "unclear"}:
        support = "unclear"
    row.status = "AI_ASSISTED"
    row.ai_assessment = {
        "support": support,
        "reason": str(parsed.get("reason") or "")[:300],
        "note": "模型辅助判断不作为核验结论，也不改变人工确认状态。",
    }
    db.flush()
    return _payload(row)
