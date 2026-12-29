"""System health, build fingerprint and feature probe.

``/health`` stays cheap and answers the container healthcheck.  The two
sibling endpoints exist so that "云端有没有同步到最新版" can be answered with
two curl commands instead of a manual walk through the UI:

* ``/health/version``  — which exact build is running (per-file hashes).
* ``/health/features`` — which capabilities are actually live (routes, counts).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.build_info import APP_VERSION, PACKAGE_VERSION, backend_hashes, build_id, frontend_asset
from app.core.config import settings
from app.core.database import get_db

router = APIRouter(tags=["system"])

# Route paths that each delivery round introduced.  A missing entry means the
# running image predates that round, which is exactly the failure mode this
# probe is meant to expose.
_EXPECTED_ROUTES = {
    "ich_config_report": "/api/v1/ich-archives/config/report",
    "ich_ai_draft": "/api/v1/ich-archives/ai-draft",
    "ich_extract": "/api/v1/ich-archives/{archive_id}/extract",
    "knowledge_search": "/api/v1/knowledge/search",
    # 阶段二收尾：资料选择器的统一列表与粘贴文本登记
    "project_materials": "/api/v1/projects/{project_id}/materials",
    "text_material": "/api/v1/projects/{project_id}/sources/text",
    # 阶段三：多媒体资料、Range 播放、ASR 提交与转写编辑
    "project_media": "/api/v1/projects/{project_id}/media",
    "media_upload": "/api/v1/projects/{project_id}/media/upload",
    "media_stream": "/api/v1/source-versions/{source_version_id}/media",
    "public_media": "/api/v1/public/media/{token}",
    "asr_submit": "/api/v1/source-versions/{source_version_id}/transcriptions",
    "asr_retry": "/api/v1/tasks/{task_id}/asr/retry",
    "transcript": "/api/v1/transcripts/{transcript_id}",
}


@router.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "wenye-ai",
        "version": APP_VERSION,
        "package_version": PACKAGE_VERSION,
        "build_id": build_id(),
    }


@router.get("/health/version")
def health_version() -> dict[str, Any]:
    hashes = backend_hashes()
    return {
        "status": "ok",
        "service": "wenye-ai",
        "version": APP_VERSION,
        "package_version": PACKAGE_VERSION,
        "build_id": build_id(),
        "backend_file_count": len(hashes),
        "frontend_asset": frontend_asset(),
        "files": hashes,
    }


@router.get("/health/features")
def health_features(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Report live capabilities, degrading to ``unavailable`` instead of 500."""

    # FastAPI >=0.165 keeps included routers wrapped in ``_IncludedRouter``, so
    # walking ``app.routes`` no longer reveals business paths.  The OpenAPI
    # document is the stable, prefix-resolved view of what is actually served.
    try:
        registered = set(request.app.openapi().get("paths", {}))
    except Exception:  # pragma: no cover - defensive
        registered = set()
    routes = {name: path in registered for name, path in _EXPECTED_ROUTES.items()}

    knowledge: dict[str, Any] = {}
    try:
        from app.knowledge.service import search_dialect_terms, search_parallel_corpus

        _, dialect_total, dialect_regions = search_dialect_terms(db, "", limit=1)
        _, corpus_total, _ = search_parallel_corpus(db, "", limit=1)
        knowledge = {
            "status": "ok",
            "dialect_total": dialect_total,
            "dialect_regions": len(dialect_regions),
            "parallel_total": corpus_total,
            "browse_without_query": dialect_total > 0,
        }
    except Exception as exc:  # pragma: no cover - depends on live database
        knowledge = {"status": "unavailable", "detail": type(exc).__name__}

    ich: dict[str, Any] = {}
    try:
        from app.services.ich_archive.resource_loader import validate_configs

        report = validate_configs()
        ich = {
            "status": "ok",
            "report": report,
        }
    except Exception as exc:  # pragma: no cover - depends on shipped resources
        ich = {"status": "unavailable", "detail": type(exc).__name__}

    return {
        "status": "ok",
        "build_id": build_id(),
        "package_version": PACKAGE_VERSION,
        "routes": routes,
        "knowledge": knowledge,
        "ich_archive": ich,
        "llm_extraction_max_tokens": settings.llm_extraction_max_tokens,
        "llm_model": settings.llm_model,
    }
