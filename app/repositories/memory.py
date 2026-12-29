import re
from collections.abc import Iterable
from uuid import uuid4

from app.domain.models import (
    EvidenceRead,
    ProjectCreate,
    ProjectRead,
    SegmentRead,
    SourceCreate,
    SourceRead,
    SourceRecord,
    utc_now,
    new_project,
)


class MemoryRepository:
    """临时仓库，用于先跑通领域流程；后续替换为 PostgreSQL 实现。"""

    def __init__(self) -> None:
        self.projects: dict[str, ProjectRead] = {}
        self.sources: dict[str, SourceRecord] = {}

    def create_project(self, payload: ProjectCreate) -> ProjectRead:
        project = new_project(payload)
        self.projects[project.project_id] = project
        return project

    def list_projects(self) -> list[ProjectRead]:
        return sorted(self.projects.values(), key=lambda item: item.created_at, reverse=True)

    def get_project(self, project_id: str) -> ProjectRead | None:
        return self.projects.get(project_id)

    def create_source(
        self,
        project_id: str,
        payload: SourceCreate,
        *,
        stored_path: str | None = None,
    ) -> SourceRecord:
        now = utc_now()
        source = SourceRecord(
            source_id=f"src_{uuid4().hex[:12]}",
            project_id=project_id,
            source_type=payload.source_type,
            title=payload.title,
            file_name=payload.file_name,
            content=payload.content,
            metadata=payload.metadata,
            stored_path=stored_path,
            created_at=now,
            updated_at=now,
        )
        self.sources[source.source_id] = source
        return source

    def list_sources(self, project_id: str) -> list[SourceRead]:
        return [
            source.model_copy(update={"content": None, "metadata": {}})
            for source in self.sources.values()
            if source.project_id == project_id
        ]

    def get_source(self, source_id: str) -> SourceRecord | None:
        return self.sources.get(source_id)

    def update_source(self, source_id: str, **changes: object) -> SourceRecord:
        source = self.sources[source_id]
        updated = source.model_copy(update={**changes, "updated_at": utc_now()})
        self.sources[source_id] = updated
        return updated

    def replace_segments(self, source_id: str, segments: list[SegmentRead]) -> SourceRecord:
        return self.update_source(
            source_id,
            segments=segments,
            segment_count=len(segments),
            status="indexed",
        )

    def search(self, project_id: str, query: str, limit: int = 8) -> list[EvidenceRead]:
        normalized_query = query.strip().lower()
        terms = _terms(normalized_query)
        ranked: list[tuple[float, SourceRecord, SegmentRead]] = []

        for source in self.sources.values():
            if source.project_id != project_id:
                continue
            for segment in source.segments:
                haystack = segment.text.lower()
                score = 0.0
                if normalized_query and normalized_query in haystack:
                    score += 5.0
                score += sum(1.0 for term in terms if term in haystack)
                if score > 0:
                    ranked.append((score, source, segment))

        ranked.sort(key=lambda item: (-item[0], item[2].ordinal))
        return [
            EvidenceRead(
                evidence_id=f"ev_{uuid4().hex[:12]}",
                source_id=source.source_id,
                source_title=source.title,
                segment_id=segment.segment_id,
                locator=segment.locator,
                quote=segment.text,
                score=score,
            )
            for score, source, segment in ranked[:limit]
        ]


def _terms(query: str) -> Iterable[str]:
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", query))
    latin_terms = re.findall(r"[a-z0-9_]+", query)
    if chinese:
        bigrams = [chinese[index : index + 2] for index in range(len(chinese) - 1)]
        return [chinese, *bigrams, *latin_terms]
    return latin_terms or [char for char in query if not char.isspace()]


repository = MemoryRepository()
