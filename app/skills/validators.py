"""证据与引文的确定性校验。

规则只有一条：任何引文必须能回到具体资料版本、具体片段和（媒体资料）
具体时间范围。定位失败时抛出 ``EvidenceInvalid``，绝不允许模型用“相似语句”
顶替原文。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import Segment, SourceVersion
from app.skills.errors import EvidenceInvalid
from app.skills.schemas.base import EvidenceRef

WHITESPACE = re.compile(r"\s+")


def normalize_text(text: str | None) -> str:
    """去掉全部空白后比较，避免换行与全角空格导致误判。"""

    return WHITESPACE.sub("", text or "")


def segment_text_hash(text: str | None) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


@dataclass
class EvidenceCheck:
    """单个证据引用的校验结论。"""

    ref: EvidenceRef
    ok: bool
    problems: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_version_id": self.ref.source_version_id,
            "segment_id": self.ref.segment_id,
            "status": "PASS" if self.ok else "FAIL",
            "problems": list(self.problems),
        }


def _duration_ms(source_version: SourceVersion, segment: Segment) -> int | None:
    metadata = source_version.metadata_json or {}
    for key in ("duration_ms", "media_duration_ms"):
        value = metadata.get(key)
        if isinstance(value, (int, float)) and value >= 0:
            return int(value)
    locator = segment.locator or {}
    value = locator.get("end_ms")
    if isinstance(value, (int, float)) and value >= 0:
        return int(value)
    return None


def check_evidence_ref(
    db: Session,
    ref: EvidenceRef | dict[str, Any],
    *,
    declared_source_version_ids: Sequence[str] | None = None,
    strict_quote: bool = True,
) -> EvidenceCheck:
    """检查一条证据引用；返回结论而不是直接抛错，便于聚合报告。"""

    model = ref if isinstance(ref, EvidenceRef) else EvidenceRef.model_validate(ref)
    problems: list[str] = []

    if declared_source_version_ids and model.source_version_id not in declared_source_version_ids:
        problems.append("证据引用的资料版本不在本次运行声明的输入范围内")

    source_version = db.get(SourceVersion, model.source_version_id)
    if source_version is None:
        problems.append(f"资料版本不存在：{model.source_version_id}")
        return EvidenceCheck(ref=model, ok=False, problems=problems)

    segment: Segment | None = None
    if model.segment_id:
        segment = db.get(Segment, model.segment_id)
        if segment is None:
            problems.append(f"片段不存在：{model.segment_id}")
        elif segment.source_version_id != model.source_version_id:
            problems.append("片段与资料版本不匹配")

    text = ""
    if segment is not None:
        text = segment.normalized_text or segment.original_text or ""

    if strict_quote and model.quote:
        if segment is None:
            problems.append("提供引文时必须同时给出可定位的片段")
        elif normalize_text(model.quote) not in normalize_text(text):
            problems.append("引文无法在该片段中定位")

    if model.content_hash:
        if segment is None:
            problems.append("提供内容哈希时必须同时给出片段")
        else:
            expected = segment_text_hash(text)
            provided = model.content_hash.strip().lower()
            if not expected.startswith(provided):
                problems.append("内容哈希与片段原文不一致")

    if model.start_ms is not None or model.end_ms is not None:
        start = model.start_ms or 0
        end = model.end_ms
        if end is None:
            problems.append("给出开始时间时必须同时给出结束时间")
        elif end <= start:
            problems.append("结束时间必须晚于开始时间")
        else:
            duration = _duration_ms(source_version, segment) if segment is not None else None
            if duration is not None and end > duration:
                problems.append(f"时间范围越界：{end}ms 超出资料时长 {duration}ms")
            locator = (segment.locator or {}) if segment is not None else {}
            seg_start = locator.get("start_ms")
            seg_end = locator.get("end_ms")
            if isinstance(seg_start, int) and start < seg_start:
                problems.append("开始时间早于片段起点")
            if isinstance(seg_end, int) and end > seg_end:
                problems.append("结束时间晚于片段终点")

    return EvidenceCheck(ref=model, ok=not problems, problems=problems)


def validate_evidence_refs(
    db: Session,
    refs: Iterable[EvidenceRef | dict[str, Any]],
    *,
    declared_source_version_ids: Sequence[str] | None = None,
    strict_quote: bool = True,
) -> list[dict[str, Any]]:
    """批量校验；任一失败即抛 ``EvidenceInvalid``，并附上全部问题。"""

    checks = [
        check_evidence_ref(
            db,
            ref,
            declared_source_version_ids=declared_source_version_ids,
            strict_quote=strict_quote,
        )
        for ref in refs
    ]
    failures = [check for check in checks if not check.ok]
    if failures:
        detail = "; ".join(
            f"{check.ref.segment_id or check.ref.source_version_id}: {'；'.join(check.problems)}"
            for check in failures
        )
        raise EvidenceInvalid(f"证据校验未通过：{detail}")
    return [check.as_dict() for check in checks]


def usable_source_ids(db: Session, project_id: str | None) -> list[str]:
    """列出可用于证据校验的资料版本（受控读取，供执行器生成输入快照）。"""

    statement = select(SourceVersion)
    if project_id:
        from app.core.db_models import Source

        statement = statement.join(Source, Source.source_id == SourceVersion.source_id).where(
            Source.project_id == project_id,
            Source.deleted_at.is_(None),
        )
    return [item.source_version_id for item in db.scalars(statement).all()]
