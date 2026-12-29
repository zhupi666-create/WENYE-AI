import hashlib
import re
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import Evidence, Segment, Source, SourceVersion
from app.schemas.v2 import EvidenceItem


def search_evidence(
    db: Session,
    *,
    user_id: str,
    query: str,
    project_id: str | None = None,
    case_id: str | None = None,
    selected_source_ids: list[str] | None = None,
    limit: int = 8,
) -> list[EvidenceItem]:
    if not project_id and not case_id:
        return []
    statement = (
        select(Source, SourceVersion, Segment)
        .join(SourceVersion, SourceVersion.source_id == Source.source_id)
        .join(Segment, Segment.source_version_id == SourceVersion.source_version_id)
        .where(Source.owner_user_id == user_id, Source.deleted_at.is_(None))
    )
    if project_id:
        statement = statement.where(Source.resource_scope == "project", Source.project_id == project_id)
    if case_id:
        statement = statement.where(Source.resource_scope == "case", Source.case_id == case_id)
    if selected_source_ids:
        statement = statement.where(Source.source_id.in_(selected_source_ids))

    terms = _terms(query)
    candidates: list[tuple[float, Source, SourceVersion, Segment]] = []
    for source, version, segment in db.execute(statement).all():
        text = (segment.normalized_text or segment.original_text).lower()
        score = (5.0 if query.strip().lower() in text else 0.0) + sum(term in text for term in terms)
        if score:
            candidates.append((float(score), source, version, segment))
    candidates.sort(key=lambda item: (-item[0], item[3].ordinal))

    results: list[EvidenceItem] = []
    for score, source, version, segment in candidates[:limit]:
        evidence_id = f"ev_{uuid4().hex[:12]}"
        quote = segment.original_text
        db.add(
            Evidence(
                evidence_id=evidence_id,
                source_version_id=version.source_version_id,
                segment_id=segment.segment_id,
                resource_scope=source.resource_scope,
                locator=segment.locator,
                quote=quote,
                content_hash=hashlib.sha256(quote.encode("utf-8")).hexdigest(),
                review_status=segment.review_status,
            )
        )
        results.append(
            EvidenceItem(
                evidence_id=evidence_id,
                resource_scope=source.resource_scope,
                source_id=source.source_id,
                source_version_id=version.source_version_id,
                segment_id=segment.segment_id,
                locator=segment.locator,
                quote=quote,
                review_status=segment.review_status,
                source_title=source.title,
                file_name=version.file_name,
            )
        )
    db.commit()
    return results


def _terms(query: str) -> list[str]:
    """Meaningful search terms only; single Chinese characters match too much."""

    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", query.lower()))
    latin = re.findall(r"[a-z0-9_]{2,}", query.lower())
    if chinese:
        terms = [chinese, *[chinese[i : i + 2] for i in range(max(0, len(chinese) - 1)) if len(chinese[i : i + 2]) >= 2], *latin]
        return list(dict.fromkeys(terms))
    return latin
