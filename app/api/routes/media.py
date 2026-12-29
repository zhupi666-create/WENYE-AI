"""多媒体资料与转写接口。

分组：

- 资料：分类列表、流式上传、批量上传、元数据、容量水位、删除；
- 访问：登录态 Range 播放、ASR 专用短时签名链接、公开（无 Cookie）下载端点；
- 转写：提交任务、版本列表、修订、转译、说话人别名、审核、导出、检索。

访问控制有两条独立路径：普通用户走登录态（``get_user_id``），腾讯云回源走
单用途短时 token。两条路径都按 ``SourcePolicy`` 与项目归属校验，``token`` 只是
「这一次、这一份、这几分钟」的凭据，不是可分享的公开链接。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.db_models import AsrJob, MediaAsset, Project, Source, SourceVersion, Task, Transcript
from app.core.security import get_user_id
from app.core.storage import resolve_storage_path, stream_range
from app.modules.media.service import (
    CATEGORY_LABEL,
    MEDIA_CATEGORIES,
    MediaError,
    assert_quota,
    category_for,
    create_media_source,
    existing_audio_asset,
    issue_media_token,
    list_media,
    opportunistic_cleanup,
    mime_for,
    parse_range,
    project_summary,
    size_limit_bytes,
    stage_upload,
    token_budget,
    update_media_metadata,
    verify_media_token,
    MAX_TOKEN_DOWNLOADS,
)
from app.modules.s0_shared.materials import PURPOSE_CLOUD, PURPOSE_DISPLAY, policies_for_sources
from app.modules.transcription import asr_tasks
from app.modules.transcription.service import (
    KIND_LABEL,
    TranscriptError,
    approve,
    export_text,
    save_revision,
    save_translation,
    search as search_transcripts,
    transcript_payload,
    update_speaker_aliases,
)
from app.tasks.dispatcher import create_task_record, dispatch_local
from app.tasks.media import execute_media_task

router = APIRouter(prefix="/api/v1", tags=["media"])


# --------------------------------------------------------------------------- #
# 通用依赖
# --------------------------------------------------------------------------- #


def _project_or_404(db: Session, project_id: str, user_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None or project.owner_user_id != user_id or project.status == "deleted":
        raise HTTPException(
            status_code=404,
            detail={"error_code": "PROJECT_NOT_FOUND", "message": "项目不存在或无权访问"},
        )
    return project


def _source_or_404(db: Session, source_id: str, user_id: str) -> tuple[Source, SourceVersion | None]:
    source = db.get(Source, source_id)
    if source is None or source.owner_user_id != user_id or source.deleted_at is not None:
        raise HTTPException(
            status_code=404, detail={"error_code": "SOURCE_NOT_FOUND", "message": "资料不存在"}
        )
    version = db.scalar(
        select(SourceVersion)
        .where(SourceVersion.source_id == source.source_id)
        .order_by(SourceVersion.version_number.desc())
    )
    return source, version


def _version_or_404(db: Session, source_version_id: str, user_id: str) -> tuple[SourceVersion, Source]:
    version = db.get(SourceVersion, source_version_id)
    if version is None:
        raise HTTPException(status_code=404, detail={"error_code": "SOURCE_VERSION_NOT_FOUND", "message": "资料版本不存在"})
    source = db.get(Source, version.source_id)
    if source is None or source.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail={"error_code": "SOURCE_FORBIDDEN", "message": "无权访问该资料"})
    if source.deleted_at is not None:
        raise HTTPException(status_code=404, detail={"error_code": "SOURCE_DELETED", "message": "资料已删除"})
    return version, source


def _media_error(exc: MediaError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code, detail={"error_code": exc.code, "message": exc.message}
    )


def _transcript_or_404(db: Session, transcript_id: str, user_id: str) -> tuple[Transcript, Source]:
    transcript = db.get(Transcript, transcript_id)
    if transcript is None:
        raise HTTPException(status_code=404, detail={"error_code": "TRANSCRIPT_NOT_FOUND", "message": "转写稿不存在"})
    version = db.get(SourceVersion, transcript.source_version_id)
    source = db.get(Source, version.source_id) if version else None
    if source is None or source.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail={"error_code": "TRANSCRIPT_FORBIDDEN", "message": "无权访问该转写稿"})
    if source.deleted_at is not None:
        raise HTTPException(status_code=404, detail={"error_code": "SOURCE_DELETED", "message": "来源资料已删除"})
    return transcript, source


# --------------------------------------------------------------------------- #
# 资料管理
# --------------------------------------------------------------------------- #


@router.get("/projects/{project_id}/media")
def list_project_media(
    project_id: str,
    category: Literal["document", "table", "audio", "video", "image"] | None = Query(None),
    q: str = Query("", max_length=200),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """按类别分区返回资料；``q`` 只搜标题、文件名与备注（不做全文检索）。"""

    _project_or_404(db, project_id, user_id)
    items = list_media(db, project_id=project_id, category=category, query=q)
    counts = {key: 0 for key in MEDIA_CATEGORIES}
    for item in items:
        counts[item["media_category"]] = counts.get(item["media_category"], 0) + 1
    return {
        "project_id": project_id,
        "count": len(items),
        "counts": counts,
        "labels": CATEGORY_LABEL,
        "items": items,
    }


@router.get("/projects/{project_id}/media/quota")
def media_quota(project_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)) -> dict[str, Any]:
    _project_or_404(db, project_id, user_id)
    return asr_tasks.quota_view(db, project_id)


@router.post("/projects/{project_id}/media/upload", status_code=201)
async def upload_media(
    project_id: str,
    file: UploadFile = File(...),
    source_type: str = Form(""),
    title: str = Form(""),
    sensitivity: str = Form("normal"),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """流式接收一份媒体/文档。

    先落临时 ``.part``，按实际字节校验大小与配额，再原子改名；中途失败不会
    在受控存储里留下「看起来完整」的版本。
    """

    _project_or_404(db, project_id, user_id)
    category = category_for(file.filename or "", source_type)
    if category == "other":
        raise HTTPException(
            status_code=415,
            detail={"error_code": "MEDIA_UNSUPPORTED_TYPE", "message": "暂不支持该文件类型"},
        )
    try:
        staged = await stage_upload(file, max_bytes=size_limit_bytes(category))
    except MediaError as exc:
        raise _media_error(exc) from exc
    try:
        assert_quota(db, project_id=project_id, additional_bytes=staged.size_bytes)
        source, version = create_media_source(
            db,
            staged=staged,
            project_id=project_id,
            user_id=user_id,
            source_type=source_type,
            title=title,
            sensitivity=sensitivity,
        )
    except MediaError as exc:
        staged.cleanup()
        raise _media_error(exc) from exc
    except Exception:
        staged.cleanup()
        raise

    # 顺带做一次节流清理：过期派生物与中断上传的 .part 不该无限期占盘。
    opportunistic_cleanup(db)

    task_id = ""
    if category in {"audio", "video", "image"}:
        task_id = _start_probe_task(db, project_id, user_id, version.source_version_id)
    return {
        "source_id": source.source_id,
        "source_version_id": version.source_version_id,
        "media_category": category,
        "file_name": version.file_name,
        "size_bytes": staged.size_bytes,
        "sha256": staged.sha256,
        "task_id": task_id,
        "process_status": version.process_status,
    }


@router.post("/projects/{project_id}/media/batch", status_code=201)
async def upload_media_batch(
    project_id: str,
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    source_type: str = Form(""),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """批量上传：逐份流式处理，单份失败不影响其余文件。

    不做并发解析——2 核机器上并发 ffmpeg 比串行更慢，也更容易 OOM。
    """

    _project_or_404(db, project_id, user_id)
    if len(files) > settings.media_batch_max_files:
        raise HTTPException(
            status_code=413,
            detail={"error_code": "MEDIA_BATCH_TOO_MANY", "message": f"单次最多 {settings.media_batch_max_files} 个文件"},
        )
    results: list[dict[str, Any]] = []
    for upload in files:
        category = category_for(upload.filename or "", source_type)
        if category == "other":
            results.append(
                {"file_name": upload.filename, "ok": False, "error_code": "MEDIA_UNSUPPORTED_TYPE", "message": "暂不支持该文件类型"}
            )
            continue
        try:
            staged = await stage_upload(upload, max_bytes=size_limit_bytes(category))
        except MediaError as exc:
            results.append(
                {"file_name": upload.filename, "ok": False, "error_code": exc.code, "message": exc.message}
            )
            continue
        try:
            assert_quota(db, project_id=project_id, additional_bytes=staged.size_bytes)
            source, version = create_media_source(
                db,
                staged=staged,
                project_id=project_id,
                user_id=user_id,
                source_type=source_type,
                title="",
            )
        except MediaError as exc:
            staged.cleanup()
            results.append(
                {"file_name": upload.filename, "ok": False, "error_code": exc.code, "message": exc.message}
            )
            continue
        except Exception:
            staged.cleanup()
            raise
        task_id = ""
        if category in {"audio", "video", "image"}:
            task_id = _start_probe_task(db, project_id, user_id, version.source_version_id, background_tasks)
        results.append(
            {
                "file_name": version.file_name,
                "ok": True,
                "source_id": source.source_id,
                "source_version_id": version.source_version_id,
                "media_category": category,
                "size_bytes": staged.size_bytes,
                "task_id": task_id,
            }
        )
    return {"project_id": project_id, "uploaded": sum(1 for item in results if item["ok"]), "items": results}


def _start_probe_task(
    db: Session, project_id: str, user_id: str, version_id: str,
    background_tasks: BackgroundTasks | None = None,
) -> str:
    try:
        return _dispatch_probe(db, project_id, user_id, version_id)
    except HTTPException as exc:
        if exc.status_code != 429:
            raise
        # 释放并发检查持有的事务，在响应发送后逐份重试，仍走原有任务限流。
        db.rollback()
        if background_tasks is not None:
            background_tasks.add_task(_retry_probe, project_id, user_id, version_id)
        return ""


def _dispatch_probe(db: Session, project_id: str, user_id: str, version_id: str) -> str:
    task = create_task_record(
        db,
        owner_user_id=user_id,
        task_type="media_probe",
        project_id=project_id,
        input_versions=[version_id],
        idempotency_key=f"media_probe:{version_id}",
        request_payload={"source_version_id": version_id},
    )
    dispatch_local(task.task_id, execute_media_task)
    return task.task_id


async def _retry_probe(project_id: str, user_id: str, version_id: str) -> None:
    """等候空闲处理名额，等待期间不占用数据库连接。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.media_task_timeout_seconds
    delay = 0.25
    while loop.time() < deadline:
        await asyncio.sleep(delay)
        with SessionLocal() as db:
            try:
                version, source = _version_or_404(db, version_id, user_id)
                if source.project_id != project_id or version.process_status != "UPLOADED":
                    return
                _dispatch_probe(db, project_id, user_id, version_id)
                return
            except HTTPException as exc:
                if exc.status_code != 429:
                    return
        delay = min(3, delay * 2)
    logging.getLogger(__name__).warning("等待媒体探测名额超时：%s", version_id)


@router.patch("/projects/{project_id}/sources/{source_id}/metadata")
def patch_media_metadata(
    project_id: str,
    source_id: str,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    _project_or_404(db, project_id, user_id)
    source, version = _source_or_404(db, source_id, user_id)
    if source.project_id != project_id:
        raise HTTPException(status_code=404, detail={"error_code": "SOURCE_NOT_FOUND", "message": "资料不存在"})
    tags = payload.get("tags")
    if tags is not None and not isinstance(tags, list):
        raise HTTPException(status_code=422, detail={"error_code": "MEDIA_TAGS_INVALID", "message": "tags 必须是字符串数组"})
    return update_media_metadata(
        db,
        source=source,
        version=version,
        title=payload.get("title"),
        sensitivity=payload.get("sensitivity"),
        tags=[str(item) for item in tags] if tags is not None else None,
        note=payload.get("note"),
    )


# 资料删除复用 ``v2.delete_project_source``：同一路径只允许注册一次，否则
# OpenAPI 会出现两条互相覆盖的 DELETE。ASR 临时链接的撤销补在那边。


# --------------------------------------------------------------------------- #
# 访问：登录态 Range / ASR 短时链接
# --------------------------------------------------------------------------- #


def _stream_file(path: Path, *, mime: str, range_header: str | None, filename: str = "") -> Response:
    size = path.stat().st_size
    try:
        start, end = parse_range(range_header, size)
    except MediaError as exc:
        return Response(
            status_code=416,
            headers={"Content-Range": f"bytes */{size}"},
            content=str(exc).encode("utf-8"),
        )
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Content-Range": f"bytes {start}-{end}/{size}",
        "Cache-Control": "private, max-age=0, no-store",
        # 访谈录音不应被搜索引擎或代理缓存，也不应被当作可分享链接。
        "X-Content-Type-Options": "nosniff",
    }
    if filename:
        from urllib.parse import quote

        headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(filename)}"
    status_code = 206 if range_header else 200
    return StreamingResponse(
        stream_range(path, start, end),
        status_code=status_code,
        media_type=mime,
        headers=headers,
    )


@router.get("/source-versions/{source_version_id}/media")
def stream_source_version_media(
    source_version_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Response:
    """原始音视频播放：必须登录、必须是本人资料、必须允许展示。"""

    version, source = _version_or_404(db, source_version_id, user_id)
    policy = policies_for_sources(db, [source.source_id])[0]
    if not policy.allows(PURPOSE_DISPLAY):
        raise HTTPException(
            status_code=403,
            detail={"error_code": "MEDIA_DISPLAY_DENIED", "message": "该资料的展示授权已被关闭"},
        )
    path = resolve_storage_path(version.storage_key)
    if not path.is_file():
        raise HTTPException(status_code=404, detail={"error_code": "MEDIA_FILE_MISSING", "message": "原始文件不可用"})
    return _stream_file(
        path,
        mime=mime_for(version.file_name),
        range_header=request.headers.get("range"),
        filename=version.file_name,
    )


@router.get("/media-assets/{media_asset_id}/stream")
def stream_media_asset(
    media_asset_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Response:
    asset = db.get(MediaAsset, media_asset_id)
    if asset is None or asset.status != "READY":
        raise HTTPException(status_code=404, detail={"error_code": "MEDIA_ASSET_NOT_FOUND", "message": "派生物不存在"})
    version, source = _version_or_404(db, asset.source_version_id, user_id)
    policy = policies_for_sources(db, [source.source_id])[0]
    if not policy.allows(PURPOSE_DISPLAY):
        raise HTTPException(
            status_code=403,
            detail={"error_code": "MEDIA_DISPLAY_DENIED", "message": "该资料的展示授权已被关闭"},
        )
    path = resolve_storage_path(asset.storage_key)
    if not path.is_file():
        raise HTTPException(status_code=404, detail={"error_code": "MEDIA_ASSET_MISSING", "message": "派生物文件已按保留策略清理"})
    return _stream_file(
        path, mime=asset.mime_type or "application/octet-stream", range_header=request.headers.get("range")
    )


@router.get("/tasks/{task_id}/asr")
def asr_task_detail(
    task_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)
) -> dict[str, Any]:
    """任务详情里的 ASR 附加信息：额度、轮询次数、供应商任务号（脱敏）。"""

    task = db.get(Task, task_id)
    if task is None or task.owner_user_id != user_id:
        raise HTTPException(status_code=404, detail={"error_code": "TASK_NOT_FOUND", "message": "任务不存在"})
    return {
        "task_id": task.task_id,
        "status": task.status,
        "phase": task.phase,
        "progress": task.progress,
        "error_code": task.error_code,
        "error_message": task.error_message,
        "asr": asr_tasks.task_payload(db, task),
    }


@router.post("/tasks/{task_id}/asr/retry", status_code=202)
def retry_asr_task(
    task_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)
) -> dict[str, Any]:
    """失败重试：保留旧作业记录，用同一条任务重新提交一次。

    只有 ``FAILED`` / ``EXPIRED`` 的识别作业可以重试——对还在跑的任务重复提交
    会在供应商那边产生第二份计费，不是「重试」而是「重复下单」。
    """

    task = db.get(Task, task_id)
    if task is None or task.owner_user_id != user_id:
        raise HTTPException(status_code=404, detail={"error_code": "TASK_NOT_FOUND", "message": "任务不存在"})
    if task.task_type != "asr_transcription":
        raise HTTPException(
            status_code=422, detail={"error_code": "TASK_TYPE_UNSUPPORTED", "message": "该任务不是语音转写任务"}
        )
    try:
        asr_tasks.retry(db, task)
    except asr_tasks.AsrTaskError as exc:
        raise HTTPException(
            status_code=409, detail={"error_code": exc.code, "message": exc.message}
        ) from exc
    job = asr_tasks.latest_job(db, task_id)
    return {
        "task_id": task.task_id,
        "status": task.status,
        "phase": task.phase,
        "attempt": task.attempt_count,
        "asr_job_id": job.asr_job_id if job else "",
        "asr_status": job.status if job else "",
    }


@router.get("/tasks/{task_id}/media-url")
def refresh_asr_media_url(
    task_id: str, db: Session = Depends(get_db), user_id: str = Depends(get_user_id)
) -> dict[str, Any]:
    """重新签发 ASR 临时链接（下载失败时用）。

    只有任务仍在等待供应商时才签发；任务一结束，旧 token 立即失效。
    """

    task = db.get(Task, task_id)
    if task is None or task.owner_user_id != user_id:
        raise HTTPException(status_code=404, detail={"error_code": "TASK_NOT_FOUND", "message": "任务不存在"})
    job = asr_tasks.latest_job(db, task_id)
    if job is None or job.status not in {"SUBMITTED", "PROCESSING"}:
        raise HTTPException(
            status_code=409,
            detail={"error_code": "ASR_JOB_NOT_ACTIVE", "message": "任务不在等待供应商状态，无法签发临时链接"},
        )
    if not job.token_jti:
        # 直传提交的作业从来没有回源链接，这里不该「补发」一个：补发等于凭空
        # 造出一条可下载原始录音的通道。
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "ASR_INLINE_NO_URL",
                "message": "本次为音频直传提交，没有回源链接；如需回源请改用链接模式重新提交",
            },
        )
    try:
        token = issue_media_token(
            asset_id=job.media_asset_id or "",
            job_id=job.asr_job_id,
            project_id=job.project_id,
        )
    except MediaError as exc:
        raise _media_error(exc) from exc
    job.token_jti = token.jti
    job.token_expires_at = token.expires_at
    db.commit()
    base = settings.asr_public_base_url.rstrip("/")
    return {
        "url": f"{base}/api/v1/public/media/{token.token}" if base else f"mock://media/{token.token}",
        "token": token.token,
        "expires_at": token.expires_at.isoformat(),
        "ttl_seconds": settings.asr_signed_url_ttl_seconds,
    }


@router.get("/public/media/{token}")
def public_media_download(
    token: str,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """供应商回源专用：无 Cookie、无用户身份，只有一次性短时 token。

    校验顺序：签名 → 有效期 → 任务是否仍在等待 → 下载次数 → 文件是否存在。
    任一步失败都不返回文件内容，也不泄露存储路径。
    """

    try:
        payload = verify_media_token(token)
    except MediaError as exc:
        raise _media_error(exc) from exc

    job = db.get(AsrJob, payload.get("j") or "")
    if job is None or job.token_jti != payload.get("i"):
        raise HTTPException(status_code=403, detail={"error_code": "MEDIA_TOKEN_REVOKED", "message": "临时链接已失效"})
    if job.status in {"SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"}:
        raise HTTPException(status_code=403, detail={"error_code": "MEDIA_TOKEN_REVOKED", "message": "识别任务已结束，临时链接已作废"})
    if not token_budget.consume(payload["i"], MAX_TOKEN_DOWNLOADS):
        raise HTTPException(status_code=429, detail={"error_code": "MEDIA_TOKEN_RATE_LIMITED", "message": "该临时链接下载次数已达上限"})

    asset = db.get(MediaAsset, payload.get("a") or "")
    if asset is None or asset.status != "READY":
        raise HTTPException(status_code=404, detail={"error_code": "MEDIA_ASSET_NOT_FOUND", "message": "音频文件不可用"})
    path = resolve_storage_path(asset.storage_key)
    if not path.is_file():
        raise HTTPException(status_code=404, detail={"error_code": "MEDIA_ASSET_MISSING", "message": "音频文件已清理"})
    return _stream_file(
        path,
        mime=asset.mime_type or "application/octet-stream",
        range_header=request.headers.get("range"),
    )


# --------------------------------------------------------------------------- #
# 转写
# --------------------------------------------------------------------------- #


class TranscriptionRequest(BaseModel):
    engine: str = ""
    language: str = "zh"
    speaker_diarization: bool | None = None
    confirm_cloud: bool = Field(
        default=False,
        description="用户在界面上确认「本次识别会把音频发送到腾讯云」；未确认时不提交",
    )


@router.post("/source-versions/{source_version_id}/transcriptions", status_code=202)
def create_transcription_task(
    source_version_id: str,
    payload: TranscriptionRequest = Body(...),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """提交一次 ASR 任务。

    前置校验全部在入队前完成：资料类型、云处理授权、额度、公网回源配置。
    缺任何一项都直接报错，而不是先建任务再失败——那样用户会看到一条「失败」
    却不知道是自己没授权还是额度不够。
    """

    version, source = _version_or_404(db, source_version_id, user_id)
    category = category_for(version.file_name, source.source_type)
    if category not in {"audio", "video"}:
        raise HTTPException(
            status_code=415,
            detail={"error_code": "ASR_UNSUPPORTED_MEDIA", "message": "只有音频或视频资料可以转写"},
        )
    policy = policies_for_sources(db, [source.source_id])[0]
    if not policy.allows(PURPOSE_CLOUD):
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": "ASR_CLOUD_NOT_AUTHORIZED",
                "message": "该录音未授权云端处理。请先在资料授权中确认「允许出域识别」，再发起转写",
            },
        )
    meta = dict((version.metadata_json or {}).get("media") or {})
    budget = asr_tasks.budget_snapshot(db, duration_ms=int(meta.get("duration_ms") or 0))
    if not budget["within_budget"]:
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": budget["blocked_reason"],
                "message": "本月识别额度不足或未核定；任务未提交，不会产生计划外费用",
                "budget": budget,
            },
        )
    if not settings.asr_enabled and settings.asr_provider != "mock":
        raise HTTPException(
            status_code=503,
            detail={"error_code": "ASR_NOT_CONFIGURED", "message": "云端识别尚未启用"},
        )

    request_payload = {
        "source_version_id": source_version_id,
        "engine": payload.engine or settings.tencent_asr_engine,
        "language": payload.language or "zh",
        "speaker_diarization": (
            settings.tencent_asr_speaker_diarization
            if payload.speaker_diarization is None
            else payload.speaker_diarization
        ),
        "confirmed_cloud": bool(payload.confirm_cloud),
    }
    task = create_task_record(
        db,
        owner_user_id=user_id,
        task_type="asr_transcription",
        project_id=source.project_id,
        input_versions=[source_version_id],
        idempotency_key=f"asr:{source_version_id}:{_fingerprint(request_payload)}",
        request_payload=request_payload,
    )
    dispatch_local(task.task_id, execute_media_task)
    return {
        "task_id": task.task_id,
        "status": task.status,
        "status_url": f"/api/v1/tasks/{task.task_id}",
        "budget": budget,
        "engine": request_payload["engine"],
        "speaker_diarization": request_payload["speaker_diarization"],
    }


def _fingerprint(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


@router.get("/source-versions/{source_version_id}/transcripts")
def list_transcripts(
    source_version_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    _version_or_404(db, source_version_id, user_id)
    rows = db.scalars(
        select(Transcript)
        .where(Transcript.source_version_id == source_version_id)
        .order_by(Transcript.created_at.desc())
    ).all()
    return {
        "source_version_id": source_version_id,
        "count": len(rows),
        "kinds": KIND_LABEL,
        "items": [transcript_payload(db, row, include_segments=False) for row in rows],
    }


@router.get("/transcripts/{transcript_id}")
def get_transcript(
    transcript_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    transcript, _source = _transcript_or_404(db, transcript_id, user_id)
    payload = transcript_payload(db, transcript)
    # 同级版本列表：前端「版本」面板直接用它，不必再发一次请求。
    payload["siblings"] = [
        {
            "transcript_id": row.transcript_id,
            "transcript_kind": row.transcript_kind,
            "version_number": row.version_number,
            "review_status": row.review_status,
            "created_at": row.created_at.isoformat() if row.created_at else "",
        }
        for row in db.scalars(
            select(Transcript)
            .where(Transcript.source_version_id == transcript.source_version_id)
            .order_by(Transcript.created_at)
        ).all()
    ]
    return payload


class RevisionRequest(BaseModel):
    edits: list[dict[str, Any]] = Field(default_factory=list)
    segments: list[dict[str, Any]] | None = None
    note: str = ""


@router.post("/transcripts/{transcript_id}/revisions", status_code=201)
def create_revision(
    transcript_id: str,
    payload: RevisionRequest = Body(...),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """保存人工修订为新版本；``edits`` 按句序号局部修改，不整体重写。"""

    parent, _source = _transcript_or_404(db, transcript_id, user_id)
    try:
        revision = save_revision(
            db,
            parent=parent,
            edits=payload.edits,
            segments=payload.segments,
            note=payload.note,
            user_id=user_id,
        )
    except TranscriptError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error_code": exc.code, "message": exc.message}) from exc
    return transcript_payload(db, revision)


class TranslationRequest(BaseModel):
    segments: list[dict[str, Any]] = Field(default_factory=list)
    note: str = ""


@router.post("/transcripts/{transcript_id}/translations", status_code=201)
def create_translation(
    transcript_id: str,
    payload: TranslationRequest = Body(...),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    """方言转译：独立稿件，不覆盖原文。"""

    parent, _source = _transcript_or_404(db, transcript_id, user_id)
    try:
        translation = save_translation(
            db, parent=parent, segments=payload.segments, note=payload.note, user_id=user_id
        )
    except TranscriptError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error_code": exc.code, "message": exc.message}) from exc
    return transcript_payload(db, translation)


class SpeakerRequest(BaseModel):
    aliases: dict[str, str] = Field(default_factory=dict)


@router.patch("/transcripts/{transcript_id}/speakers")
def patch_speakers(
    transcript_id: str,
    payload: SpeakerRequest = Body(...),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    transcript, _source = _transcript_or_404(db, transcript_id, user_id)
    update_speaker_aliases(db, transcript, payload.aliases)
    return transcript_payload(db, transcript)


class ApproveRequest(BaseModel):
    status: Literal["APPROVED", "NEEDS_REVISION"] = "APPROVED"
    note: str = ""


@router.post("/transcripts/{transcript_id}/approve")
def approve_transcript(
    transcript_id: str,
    payload: ApproveRequest = Body(...),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    transcript, _source = _transcript_or_404(db, transcript_id, user_id)
    try:
        updated = approve(db, transcript, user_id=user_id, status=payload.status, note=payload.note)
    except TranscriptError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error_code": exc.code, "message": exc.message}) from exc
    return transcript_payload(db, updated, include_segments=False)


@router.get("/transcripts/{transcript_id}/export")
def export_transcript(
    transcript_id: str,
    format: Literal["txt", "md", "srt", "vtt", "json"] = Query("txt"),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> Response:
    transcript, _source = _transcript_or_404(db, transcript_id, user_id)
    try:
        content, mime, suffix = export_text(db, transcript, format)
    except TranscriptError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error_code": exc.code, "message": exc.message}) from exc
    from urllib.parse import quote

    filename = f"transcript_{transcript.transcript_id}.{suffix}"
    return Response(
        content=content.encode("utf-8"),
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/projects/{project_id}/transcripts/search")
def search_project_transcripts(
    project_id: str,
    q: str = Query("", max_length=200),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, Any]:
    _project_or_404(db, project_id, user_id)
    return {"project_id": project_id, "query": q, "hits": search_transcripts(db, project_id=project_id, query=q)}


@router.post("/integrations/tencent-asr/callback/{job_token}")
def asr_callback(job_token: str, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """回调仅作唤醒，不作为结果依据。

    即使有人伪造回调，最终数据也必须由服务端签名请求 ``DescribeTaskStatus``
    取回，因此这里不回传任何转写内容、也不改写任务状态，只是触发一次轮询。
    """

    from app.core.database import SessionLocal

    db = SessionLocal()
    try:
        job = db.get(AsrJob, job_token)
        if job is None:
            raise HTTPException(status_code=404, detail={"error_code": "ASR_JOB_NOT_FOUND", "message": "识别作业不存在"})
        if job.provider_task_id and payload.get("TaskId") not in (None, job.provider_task_id):
            # TaskId 不匹配的回调直接忽略：不是为了报错，是为了不让伪造者探测。
            return {"accepted": False, "reason": "task_mismatch"}
        if job.status in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return {"accepted": True, "polled": False, "reason": "job_finished"}
        task = db.get(Task, job.task_id)
        if task is not None:
            asr_tasks.schedule_poll(task.task_id, 1)
        return {"accepted": True, "polled": True, "note": "回调只作通知，结果以 DescribeTaskStatus 为准"}
    finally:
        db.close()
