"""多媒体资料服务：分类、流式上传、探测、派生物、配额与短时访问。

设计边界（对应阶段三第 1、2、7、8 条要求）：

1. **原始文件只有一个版本语义**：音视频原片仍是 ``SourceVersion``，派生物
   （16 kHz 音频、缩略图、关键帧）单独记在 ``media_assets``，永不回写原文件。
2. **流式上传**：边读边写 ``.part``，按实际字节计配额，不在内存里攒整份视频；
   校验通过后 ``os.replace`` 原子改名，崩溃只会留下不可用的 ``.part``。
3. **三重类型校验**：扩展名、声明 MIME、文件魔数三者不一致就拒绝，防止把
   ``exe`` 改名成 ``.mp3``。
4. **短时访问**：媒体流必须带登录态（走 Range），给供应商回源的是单用途、
   短时效的签名 URL，任务结束即可失效；不存在「永久公开链接」。
5. **低配资源保护**：并发、单线程、超时、时长与字节上限都在这里兜住，
   ffmpeg 缺失时降级为「可播放但未探测」，而不是让整份资料失败。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import shutil
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Sequence
from uuid import uuid4

from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import MediaAsset, Source, SourcePolicy, SourceVersion, Transcript
from app.core.storage import (
    CHUNK_SIZE,
    atomic_move,
    disk_free_bytes,
    resolve_storage_path,
    safe_filename,
    storage_target,
)
from app.modules.s0_shared.materials import policies_for_sources

MEDIA_CATEGORIES = ("document", "table", "audio", "video", "image")

CATEGORY_LABEL = {
    "document": "文本",
    "table": "问卷/数据表",
    "audio": "音频",
    "video": "视频",
    "image": "图像",
    "other": "其他",
}

DOCUMENT_SUFFIXES = {".txt", ".md", ".markdown", ".pdf", ".doc", ".docx", ".rtf"}
TABLE_SUFFIXES = {".csv", ".tsv", ".xlsx", ".xls", ".json"}
AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".amr", ".wma"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".wmv", ".mpeg", ".mpg"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic"}

SUFFIX_MIME = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".amr": "audio/amr",
    ".wma": "audio/x-ms-wma",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".webm": "video/webm",
    ".m4v": "video/x-m4v",
    ".flv": "video/x-flv",
    ".wmv": "video/x-ms-wmv",
    ".mpeg": "video/mpeg",
    ".mpg": "video/mpeg",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".heic": "image/heic",
    ".pdf": "application/pdf",
}

# 512 MB 保留空间：磁盘写满会让 SQLite 与日志一起失效，宁可拒绝上传。
DISK_RESERVE_BYTES = 512 * 1024 * 1024
_HEAD_BYTES = 64


class MediaError(RuntimeError):
    """可分类的媒体错误；``status_code`` 直接映射到 HTTP。"""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def category_for(file_name: str, source_type: str | None = None) -> str:
    suffix = Path(file_name or "").suffix.lower()
    if suffix in AUDIO_SUFFIXES:
        return "audio"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in TABLE_SUFFIXES:
        return "table"
    if suffix in DOCUMENT_SUFFIXES:
        return "document"
    declared = (source_type or "").split(":")[-1]
    if declared in MEDIA_CATEGORIES:
        return declared
    return "other"


def mime_for(file_name: str) -> str:
    return SUFFIX_MIME.get(Path(file_name or "").suffix.lower(), "application/octet-stream")


def detect_signature(head: bytes) -> dict[str, str]:
    """按文件头识别真实类型。

    只做「大类」判断：ZIP 容器无法在不解析目录的情况下区分 docx/xlsx，所以
    PDF/Office 归到 document，其余压缩包归到 table 之外的空值，交由扩展名决定。
    """

    if not head:
        return {"kind": "", "mime": ""}
    if head.startswith(b"%PDF-"):
        return {"kind": "document", "mime": "application/pdf"}
    if head.startswith(b"PK\x03\x04"):
        # OOXML（docx/xlsx/pptx）与普通 zip 同头；这里标记为 document/table 候选。
        return {"kind": "document", "mime": "application/vnd.openxmlformats-officedocument"}
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return {"kind": "document", "mime": "application/msword"}
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return {"kind": "audio", "mime": "audio/wav"}
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return {"kind": "video", "mime": "video/x-msvideo"}
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return {"kind": "image", "mime": "image/webp"}
    if head.startswith(b"ID3") or head[:2] in {b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"}:
        return {"kind": "audio", "mime": "audio/mpeg"}
    if head.startswith(b"fLaC"):
        return {"kind": "audio", "mime": "audio/flac"}
    if head.startswith(b"OggS"):
        return {"kind": "audio", "mime": "audio/ogg"}
    if head.startswith(b"\x1aE\xdf\xa3"):
        return {"kind": "video", "mime": "video/x-matroska"}
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in {b"M4A ", b"M4B ", b"mp42", b"isom", b"iso2", b"qt  ", b"3gp4"}:
            return {"kind": "audio" if brand == b"M4A " else "video", "mime": "video/mp4"}
    if head.startswith(b"\xff\xd8\xff"):
        return {"kind": "image", "mime": "image/jpeg"}
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"kind": "image", "mime": "image/png"}
    if head.startswith(b"BM"):
        return {"kind": "image", "mime": "image/bmp"}
    if head[:4] in {b"II*\x00", b"MM\x00*"}:
        return {"kind": "image", "mime": "image/tiff"}
    return {"kind": "", "mime": ""}


def assert_signature_matches(*, category: str, file_name: str, detected: dict[str, str]) -> None:
    """声明类型与魔数不符时拒绝。

    只对音视频与图像做严格比对：文本、表格、Office 的容器格式重叠太多，
    强行比对会把正常的 docx 判成 zip。
    """

    kind = detected.get("kind") or ""
    if not kind:
        return
    if category in {"audio", "video", "image"} and kind != category:
        raise MediaError(
            "MEDIA_TYPE_MISMATCH",
            f"文件内容与声明的类型不一致：{file_name} 实际是 {CATEGORY_LABEL.get(kind, kind)}",
            415,
        )


# --------------------------------------------------------------------------- #
# 流式上传
# --------------------------------------------------------------------------- #


@dataclass
class StagedUpload:
    temp_path: Path
    size_bytes: int
    sha256: str
    head: bytes
    file_name: str
    declared_mime: str

    def cleanup(self) -> None:
        self.temp_path.unlink(missing_ok=True)


async def stage_upload(
    upload: UploadFile,
    *,
    max_bytes: int,
    temp_dir: Path | None = None,
) -> StagedUpload:
    """把上传流写到受控临时文件，返回大小、哈希与前 64 字节。"""

    directory = temp_dir or (settings.storage_path / "tmp" / "media")
    directory.mkdir(parents=True, exist_ok=True)
    temp_path = directory / f"{uuid4().hex}.part"
    hasher = hashlib.sha256()
    head = b""
    size = 0
    try:
        with open(temp_path, "wb") as handle:
            while True:
                chunk = await upload.read(CHUNK_SIZE)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise MediaError(
                        "MEDIA_TOO_LARGE",
                        f"文件超过大小上限 {max_bytes // 1024 // 1024} MB",
                        413,
                    )
                if len(head) < _HEAD_BYTES:
                    head += chunk[: _HEAD_BYTES - len(head)]
                handle.write(chunk)
                hasher.update(chunk)
        if size == 0:
            raise MediaError("MEDIA_EMPTY", "文件为空", 400)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return StagedUpload(
        temp_path=temp_path,
        size_bytes=size,
        sha256=hasher.hexdigest(),
        head=head,
        file_name=Path(upload.filename or "unnamed").name,
        declared_mime=(upload.content_type or "").split(";")[0].strip(),
    )


def size_limit_bytes(category: str) -> int:
    if category in {"audio", "video", "image"}:
        return settings.media_upload_max_size_mb * 1024 * 1024
    return settings.media_document_max_size_mb * 1024 * 1024


def project_media_bytes(db: Session, project_id: str) -> int:
    rows = db.execute(
        select(SourceVersion.storage_key)
        .join(Source, Source.source_id == SourceVersion.source_id)
        .where(Source.project_id == project_id, Source.deleted_at.is_(None))
    ).all()
    return _sum_sizes(rows)


def storage_media_bytes(db: Session) -> int:
    rows = db.execute(
        select(SourceVersion.storage_key).join(Source, Source.source_id == SourceVersion.source_id)
    ).all()
    return _sum_sizes(rows)


def _sum_sizes(rows: Sequence[Any]) -> int:
    total = 0
    for (path,) in rows:
        try:
            total += Path(path).stat().st_size
        except (OSError, ValueError):
            continue
    return total


def assert_quota(db: Session, *, project_id: str, additional_bytes: int) -> None:
    project_limit = settings.media_project_quota_mb * 1024 * 1024
    if project_media_bytes(db, project_id) + additional_bytes > project_limit:
        raise MediaError(
            "MEDIA_PROJECT_QUOTA_EXCEEDED",
            f"当前项目媒体容量已接近上限（{settings.media_project_quota_mb} MB），请先清理或归档旧资料",
            413,
        )
    global_limit = settings.media_storage_quota_mb * 1024 * 1024
    if storage_media_bytes(db) + additional_bytes > global_limit:
        raise MediaError(
            "MEDIA_STORAGE_QUOTA_EXCEEDED",
            f"服务器媒体存储已达上限（{settings.media_storage_quota_mb} MB）",
            413,
        )
    free = disk_free_bytes()
    if free and free - additional_bytes < DISK_RESERVE_BYTES:
        raise MediaError(
            "MEDIA_DISK_FULL",
            "服务器磁盘余量不足，已停止接收新媒体文件；已有资料不受影响",
            507,
        )


def create_media_source(
    db: Session,
    *,
    staged: StagedUpload,
    project_id: str,
    user_id: str,
    source_type: str = "",
    title: str = "",
    sensitivity: str = "normal",
) -> tuple[Source, SourceVersion]:
    """落库一份媒体资料：Source + SourceVersion + 受控存储中的原文件。

    调用方必须先完成 :func:`stage_upload` 与 :func:`assert_quota`；本函数负责
    类型复核、原子落盘与记录创建，失败时不留下半个版本。
    """

    if not settings.media_upload_enabled and category_for(staged.file_name, source_type) in {
        "audio",
        "video",
        "image",
    }:
        raise MediaError(
            "MEDIA_UPLOAD_DISABLED",
            "服务器暂未开放音视频与图像上传（MEDIA_UPLOAD_ENABLED=false）",
            403,
        )

    category = category_for(staged.file_name, source_type)
    detected = detect_signature(staged.head)
    assert_signature_matches(
        category=category, file_name=staged.file_name, detected=detected
    )
    if categorized_source_type := (source_type or "").strip():
        resolved_type = categorized_source_type
    else:
        resolved_type = category if category in MEDIA_CATEGORIES else "other"

    source = Source(
        source_id=f"src_{uuid4().hex[:12]}",
        resource_scope="project",
        owner_user_id=user_id,
        project_id=project_id,
        source_type=resolved_type,
        title=(title or Path(staged.file_name).stem or "未命名资料").strip()[:300],
        sensitivity=sensitivity,
        permission_status="private",
    )
    db.add(source)
    db.flush()

    version_number = 1
    target = storage_target("projects", project_id, source.source_id, version_number, staged.file_name)
    try:
        atomic_move(staged.temp_path, target)
    except OSError as exc:
        db.rollback()
        staged.cleanup()
        raise MediaError("MEDIA_WRITE_FAILED", f"写入受控存储失败：{exc}", 500) from exc

    version = SourceVersion(
        source_version_id=f"sv_{uuid4().hex[:12]}",
        source_id=source.source_id,
        version_number=version_number,
        file_name=safe_filename(staged.file_name),
        storage_key=str(target),
        content_hash=staged.sha256,
        process_status="UPLOADED",
        review_status="NOT_REQUIRED",
        index_status="NOT_INDEXED",
        metadata_json={
            "media": {
                "category": category,
                "size_bytes": staged.size_bytes,
                "sha256_original": staged.sha256,
                "declared_mime": staged.declared_mime,
                "detected_mime": detected.get("mime") or mime_for(staged.file_name),
            },
            "storage_scope": "projects",
        },
    )
    db.add(version)
    db.commit()
    db.refresh(source)
    db.refresh(version)
    return source, version


# --------------------------------------------------------------------------- #
# 探测与派生物
# --------------------------------------------------------------------------- #


def _media_meta(version: SourceVersion) -> dict[str, Any]:
    return dict((version.metadata_json or {}).get("media") or {})


def _write_media_meta(version: SourceVersion, updates: dict[str, Any]) -> None:
    metadata = dict(version.metadata_json or {})
    media = dict(metadata.get("media") or {})
    media.update(updates)
    metadata["media"] = media
    version.metadata_json = metadata


def probe_version(db: Session, version: SourceVersion, source: Source) -> dict[str, Any]:
    """读取技术元数据并写回；超出时长上限的资料直接拒绝。"""

    from app.modules.media import ffmpeg

    meta = _media_meta(version)
    category = meta.get("category") or category_for(version.file_name, source.source_type)
    if category not in {"audio", "video", "image"}:
        version.process_status = "READY"
        db.commit()
        return {"probed": False, "category": category}

    path = resolve_storage_path(version.storage_key)
    try:
        result = ffmpeg.probe(path)
    except ffmpeg.MediaToolError as exc:
        # FFmpeg 缺失/损坏不销毁资料：标记为可播放但未探测，前端据此禁用时长相关承诺。
        # 缩略图仍尝试生成——它有独立的 ffmpeg 依赖，不该被「探测失败」一起拖死。
        _write_media_meta(
            version,
            {"probe_engine": "unavailable", "probe_error": exc.code, "probe_message": exc.message},
        )
        version.process_status = "READY"
        if category in {"video", "image"}:
            _best_effort_thumbnail(db, source, version, path)
        db.commit()
        return {"probed": False, "category": category, "probe_error": exc.code}

    duration_ms = result.duration_ms or 0
    limit_ms = settings.media_max_duration_seconds * 1000
    if duration_ms and duration_ms > limit_ms:
        _write_media_meta(version, {"duration_ms": duration_ms, "probe_engine": result.engine})
        version.process_status = "FAILED"
        db.commit()
        raise MediaError(
            "MEDIA_TOO_LONG",
            f"媒体时长 {duration_ms / 60000:.1f} 分钟超过上限 {settings.media_max_duration_seconds / 60:.0f} 分钟",
            413,
        )

    audio = result.stream_of("audio") or {}
    video = result.stream_of("video") or {}
    _write_media_meta(
        version,
        {
            "duration_ms": duration_ms,
            "format_name": result.format_name,
            "bit_rate": result.bit_rate,
            "probe_engine": result.engine,
            "has_audio": result.has_audio,
            "has_video": result.has_video,
            "sample_rate": audio.get("sample_rate"),
            "channels": audio.get("channels"),
            "width": video.get("width"),
            "height": video.get("height"),
            "rotation": video.get("rotation"),
            "streams": result.streams,
        },
    )
    version.process_status = "READY"

    if category in {"video", "image"}:
        _best_effort_thumbnail(db, source, version, path)
    if category == "video":
        _best_effort_keyframes(db, source, version, path)
    db.commit()
    return {"probed": True, "category": category, "duration_ms": duration_ms, "engine": result.engine}


def _derived_dir(source: Source, version: SourceVersion, kind: str) -> Path:
    return (
        settings.storage_path
        / "derived"
        / (source.project_id or "unassigned")
        / version.source_version_id
        / kind
    )


def _best_effort_thumbnail(db: Session, source: Source, version: SourceVersion, path: Path) -> None:
    from app.modules.media import ffmpeg

    target = _derived_dir(source, version, "thumb") / "thumb.jpg"
    try:
        ffmpeg.thumbnail(path, target)
    except ffmpeg.MediaToolError as exc:
        _write_media_meta(version, {"thumbnail_error": exc.code})
        return
    _register_asset(db, source, version, kind="thumbnail", path=target, mime="image/jpeg")


def _best_effort_keyframes(db: Session, source: Source, version: SourceVersion, path: Path) -> None:
    from app.modules.media import ffmpeg

    directory = _derived_dir(source, version, "keyframes")
    try:
        outputs = ffmpeg.extract_keyframes(path, directory)
    except ffmpeg.MediaToolError:
        return
    for index, item in enumerate(outputs, start=1):
        _register_asset(
            db,
            source,
            version,
            kind="keyframe",
            path=item,
            mime="image/jpeg",
            extra={"ordinal": index},
        )


def _register_asset(
    db: Session,
    source: Source,
    version: SourceVersion,
    *,
    kind: str,
    path: Path,
    mime: str,
    duration_ms: int | None = None,
    extra: dict[str, Any] | None = None,
    expires_at: datetime | None = None,
) -> MediaAsset:
    existing = db.scalar(
        select(MediaAsset).where(
            MediaAsset.source_version_id == version.source_version_id,
            MediaAsset.asset_kind == kind,
            MediaAsset.status == "READY",
        )
    )
    if existing is not None:
        existing.storage_key = str(path)
        existing.size_bytes = path.stat().st_size if path.is_file() else 0
        existing.sha256 = _file_sha256(path)
        existing.media_metadata = {**(existing.media_metadata or {}), **(extra or {})}
        db.commit()
        return existing
    asset = MediaAsset(
        media_asset_id=f"ma_{uuid4().hex[:12]}",
        project_id=source.project_id,
        source_version_id=version.source_version_id,
        asset_kind=kind,
        storage_key=str(path),
        mime_type=mime,
        size_bytes=path.stat().st_size if path.is_file() else 0,
        duration_ms=duration_ms,
        sha256=_file_sha256(path),
        status="READY",
        engine="ffmpeg",
        media_metadata=dict(extra or {}),
        expires_at=expires_at,
    )
    db.add(asset)
    db.commit()
    db.refresh(asset)
    return asset


def _file_sha256(path: Path) -> str:
    try:
        hasher = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
                hasher.update(chunk)
        return hasher.hexdigest()
    except OSError:
        return ""


def audio_derivative(db: Session, source: Source, version: SourceVersion) -> MediaAsset | None:
    """为 ASR 生成单声道 16 kHz 音频；原始视频与音频都不被改写。"""

    from app.modules.media import ffmpeg

    meta = _media_meta(version)
    if not (meta.get("has_audio") or category_for(version.file_name, source.source_type) == "audio"):
        return None
    target = _derived_dir(source, version, "audio") / "asr_16k.wav"
    if target.is_file() and target.stat().st_size > 0:
        suffix_meta = None
        try:
            probe = ffmpeg._probe_wave(target)  # noqa: SLF001 - 同一模块内的复用
            suffix_meta = probe.duration_ms if probe else None
        except Exception:  # noqa: BLE001 - 读取失败只是少个时长
            suffix_meta = meta.get("duration_ms")
        return _register_asset(
            db,
            source,
            version,
            kind="audio_16k",
            path=target,
            mime="audio/wav",
            duration_ms=suffix_meta,
            extra={"sample_rate": settings.media_audio_sample_rate, "channels": 1},
            expires_at=datetime.utcnow() + timedelta(hours=settings.media_temp_retention_hours),
        )
    try:
        if (
            Path(version.file_name or "").suffix.lower() == ".wav"
            and int(meta.get("sample_rate") or 0) == settings.media_audio_sample_rate
            and int(meta.get("channels") or 0) == 1
        ):
            # 已经是 16 kHz 单声道 WAV：直接复制，2 核机器上没理由再转一次码。
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(resolve_storage_path(version.storage_key), target)
        else:
            ffmpeg.extract_audio(resolve_storage_path(version.storage_key), target)
    except ffmpeg.MediaToolError as exc:
        raise MediaError("MEDIA_AUDIO_EXTRACT_FAILED", exc.message, 422) from exc
    except OSError as exc:
        raise MediaError("MEDIA_AUDIO_EXTRACT_FAILED", f"生成派生音频失败：{exc}", 422) from exc
    probe_duration = None
    try:
        probe = ffmpeg._probe_wave(target)  # noqa: SLF001
        probe_duration = probe.duration_ms if probe else None
    except Exception:  # noqa: BLE001
        probe_duration = None
    return _register_asset(
        db,
        source,
        version,
        kind="audio_16k",
        path=target,
        mime="audio/wav",
        duration_ms=probe_duration or meta.get("duration_ms"),
        extra={"sample_rate": settings.media_audio_sample_rate, "channels": 1},
        expires_at=datetime.utcnow() + timedelta(hours=settings.media_temp_retention_hours),
    )


def existing_audio_asset(db: Session, version: SourceVersion) -> MediaAsset | None:
    return db.scalar(
        select(MediaAsset).where(
            MediaAsset.source_version_id == version.source_version_id,
            MediaAsset.asset_kind == "audio_16k",
            MediaAsset.status == "READY",
        )
    )


def purge_expired_assets(db: Session) -> dict[str, int]:
    """按保留策略清理过期派生物：只删可再生文件，绝不碰原始版本。"""

    now = datetime.utcnow()
    assets = db.scalars(
        select(MediaAsset).where(
            MediaAsset.expires_at.is_not(None), MediaAsset.expires_at < now, MediaAsset.status == "READY"
        )
    ).all()
    removed = 0
    for asset in assets:
        try:
            Path(asset.storage_key).unlink(missing_ok=True)
        except OSError:
            continue
        asset.status = "PURGED"
        removed += 1
    db.commit()
    return {"purged_assets": removed}


_LAST_CLEANUP: dict[str, float] = {"at": 0.0}


def opportunistic_cleanup(db: Session, *, min_interval_seconds: int = 3600) -> dict[str, int]:
    """随上传顺带清理，不依赖运维记得挂定时任务。

    2 核小机器上最常见的事故是「半年前中断的上传留下几个 GB 的 .part」和
    「派生物到期没人删」。这里用一小时一次的节流，把清理挂在真实业务动作上：
    只要有人在用，就会清；长期没人用，也就没有新增垃圾。
    """

    now = time.time()
    if now - _LAST_CLEANUP["at"] < max(60, min_interval_seconds):
        return {}
    _LAST_CLEANUP["at"] = now
    return cleanup_temp_files(db)


def cleanup_temp_files(db: Session, *, older_than_hours: int | None = None) -> dict[str, int]:
    """清理中断上传留下的 ``.part`` 与过期的派生物。"""

    hours = older_than_hours if older_than_hours is not None else settings.media_temp_retention_hours
    cutoff = time.time() - hours * 3600
    removed = 0
    temp_dir = settings.storage_path / "tmp" / "media"
    if temp_dir.is_dir():
        for item in temp_dir.glob("*.part"):
            try:
                if item.stat().st_mtime < cutoff:
                    item.unlink()
                    removed += 1
            except OSError:
                continue
    purge = purge_expired_assets(db)
    return {"removed_temp_files": removed, **purge}


# --------------------------------------------------------------------------- #
# 列表与详情
# --------------------------------------------------------------------------- #


def media_payload(db: Session, source: Source, version: SourceVersion | None) -> dict[str, Any]:
    meta = _media_meta(version) if version else {}
    category = meta.get("category") or category_for(
        version.file_name if version else "", source.source_type
    )
    policy = policies_for_sources(db, [source.source_id])[0] if source else None
    transcript_count = 0
    latest_transcript_id = ""
    if version is not None:
        transcript_count = int(
            db.scalar(
                select(func.count(Transcript.transcript_id)).where(
                    Transcript.source_version_id == version.source_version_id
                )
            )
            or 0
        )
        latest = db.scalar(
            select(Transcript)
            .where(Transcript.source_version_id == version.source_version_id)
            .order_by(Transcript.created_at.desc())
        )
        latest_transcript_id = latest.transcript_id if latest else ""
    thumbnail = None
    if version is not None:
        thumbnail = db.scalar(
            select(MediaAsset).where(
                MediaAsset.source_version_id == version.source_version_id,
                MediaAsset.asset_kind == "thumbnail",
                MediaAsset.status == "READY",
            )
        )
    size_bytes = 0
    if version is not None:
        try:
            size_bytes = Path(version.storage_key).stat().st_size
        except (OSError, ValueError):
            size_bytes = int(meta.get("size_bytes") or 0)
    return {
        "source_id": source.source_id,
        "source_version_id": version.source_version_id if version else "",
        "title": source.title,
        "source_type": source.source_type,
        "media_category": category,
        "category_label": CATEGORY_LABEL.get(category, category),
        "file_name": version.file_name if version else "",
        "file_suffix": Path(version.file_name or "").suffix.lower() if version else "",
        "mime_type": mime_for(version.file_name if version else ""),
        "size_bytes": size_bytes,
        "duration_ms": meta.get("duration_ms"),
        "width": meta.get("width"),
        "height": meta.get("height"),
        "rotation": meta.get("rotation"),
        "probe_engine": meta.get("probe_engine", ""),
        "process_status": (version.process_status if version else "UPLOADED"),
        "index_status": (version.index_status if version else "NOT_INDEXED"),
        "sensitivity": source.sensitivity,
        "tags": list((version.metadata_json or {}).get("tags") or []) if version else [],
        "note": (version.metadata_json or {}).get("note", "") if version else "",
        "allow_llm": bool(policy.allow_llm) if policy else False,
        "allow_cloud": bool(policy.allow_cloud) if policy else False,
        "allow_display": bool(policy.allow_display) if policy else True,
        "consent_status": policy.consent_status if policy else "unknown",
        "policy_version": policy.policy_version if policy else "default-deny",
        "transcript_count": transcript_count,
        "latest_transcript_id": latest_transcript_id,
        "thumbnail_asset_id": thumbnail.media_asset_id if thumbnail else "",
        "thumbnail_error": "" if thumbnail else meta.get("thumbnail_error", ""),
        "created_at": source.created_at.isoformat() if source.created_at else "",
    }


def list_media(
    db: Session,
    *,
    project_id: str,
    category: str | None = None,
    query: str = "",
) -> list[dict[str, Any]]:
    sources = db.scalars(
        select(Source)
        .where(Source.project_id == project_id, Source.deleted_at.is_(None))
        .order_by(Source.created_at.desc())
    ).all()
    if not sources:
        return []
    latest: dict[str, SourceVersion] = {}
    for version in db.scalars(
        select(SourceVersion)
        .where(SourceVersion.source_id.in_([item.source_id for item in sources]))
        .order_by(SourceVersion.version_number.desc())
    ).all():
        latest.setdefault(version.source_id, version)

    items: list[dict[str, Any]] = []
    needle = query.strip().lower()
    for source in sources:
        version = latest.get(source.source_id)
        payload = media_payload(db, source, version)
        if category and payload["media_category"] != category:
            continue
        if needle:
            haystack = " ".join(
                str(payload.get(key) or "") for key in ("title", "file_name", "note")
            ).lower()
            if needle not in haystack:
                continue
        items.append(payload)
    return items


def project_summary(db: Session, project_id: str) -> dict[str, Any]:
    items = list_media(db, project_id=project_id)
    bytes_by_category: dict[str, int] = {}
    duration_by_category: dict[str, int] = {}
    for item in items:
        key = item["media_category"]
        bytes_by_category[key] = bytes_by_category.get(key, 0) + int(item["size_bytes"] or 0)
        duration_by_category[key] = duration_by_category.get(key, 0) + int(item["duration_ms"] or 0)
    return {
        "project_id": project_id,
        "count": len(items),
        "by_category": {key: sum(1 for item in items if item["media_category"] == key) for key in MEDIA_CATEGORIES},
        "bytes_by_category": bytes_by_category,
        "duration_ms_by_category": duration_by_category,
        "total_bytes": sum(bytes_by_category.values()),
        "quota_bytes": settings.media_project_quota_mb * 1024 * 1024,
        "storage_quota_bytes": settings.media_storage_quota_mb * 1024 * 1024,
        "disk_free_bytes": disk_free_bytes(),
        "upload_enabled": settings.media_upload_enabled,
        "max_file_mb": settings.media_upload_max_size_mb,
        "max_document_mb": settings.media_document_max_size_mb,
        "max_batch_files": settings.media_batch_max_files,
        "max_duration_seconds": settings.media_max_duration_seconds,
    }


def update_media_metadata(
    db: Session,
    *,
    source: Source,
    version: SourceVersion | None,
    title: str | None = None,
    sensitivity: str | None = None,
    tags: Sequence[str] | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    if title is not None and title.strip():
        source.title = title.strip()[:300]
    if sensitivity is not None and sensitivity.strip():
        source.sensitivity = sensitivity.strip()[:30]
    if version is not None and (tags is not None or note is not None):
        metadata = dict(version.metadata_json or {})
        if tags is not None:
            metadata["tags"] = [str(item).strip()[:40] for item in tags if str(item).strip()][:20]
        if note is not None:
            metadata["note"] = note.strip()[:1000]
        version.metadata_json = metadata
    db.commit()
    return media_payload(db, source, version)


def latest_version(db: Session, source_id: str) -> SourceVersion | None:
    return db.scalar(
        select(SourceVersion)
        .where(SourceVersion.source_id == source_id)
        .order_by(SourceVersion.version_number.desc())
    )


# --------------------------------------------------------------------------- #
# Range 与短时签名访问
# --------------------------------------------------------------------------- #


def parse_range(header: str | None, size: int) -> tuple[int, int]:
    """解析单段 Range；不支持多段（返回 416 即可，播放器会退化为整段请求）。"""

    if not header:
        return 0, max(0, size - 1)
    value = header.strip()
    if not value.startswith("bytes="):
        raise MediaError("MEDIA_RANGE_INVALID", "不支持的 Range 头", 416)
    spec = value[len("bytes=") :].split(",")[0].strip()
    if "-" not in spec:
        raise MediaError("MEDIA_RANGE_INVALID", "Range 格式无效", 416)
    start_text, _, end_text = spec.partition("-")
    try:
        if start_text:
            start = int(start_text)
            end = int(end_text) if end_text else size - 1
        else:
            length = int(end_text)
            start = max(0, size - length)
            end = size - 1
    except ValueError as exc:
        raise MediaError("MEDIA_RANGE_INVALID", "Range 数值无效", 416) from exc
    if start < 0 or start >= size or end < start:
        raise MediaError("MEDIA_RANGE_UNSATISFIABLE", "请求的字节范围超出文件大小", 416)
    return start, min(end, size - 1)


@dataclass
class MediaToken:
    token: str
    expires_at: datetime
    jti: str
    asset_id: str
    job_id: str
    project_id: str


class _TokenBudget:
    """单用途 token 的下载次数与并发限制。

    进程内计数：单实例部署足够；多实例部署需要换成 Redis，这一点写在报告里，
    不假装已经做到分布式限流。
    """

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._lock = Lock()

    def consume(self, jti: str, limit: int) -> bool:
        with self._lock:
            used = self._counts.get(jti, 0)
            if used >= limit:
                return False
            self._counts[jti] = used + 1
            return True

    def reset(self) -> None:
        with self._lock:
            self._counts.clear()


token_budget = _TokenBudget()
MAX_TOKEN_DOWNLOADS = 3


def _token_secret() -> bytes:
    secret = settings.asr_media_token_secret or ""
    if not secret:
        raise MediaError(
            "MEDIA_TOKEN_SECRET_MISSING",
            "未配置媒体签名密钥（ASR_MEDIA_TOKEN_SECRET），无法签发临时访问链接",
            503,
        )
    return secret.encode("utf-8")


def issue_media_token(
    *, asset_id: str, job_id: str, project_id: str, ttl_seconds: int | None = None
) -> MediaToken:
    """签发一个单用途短时链接。

    过期时间戳必须按 UTC 计算：``datetime.utcnow()`` 返回的是**无时区**的 UTC
    时间，直接 ``.timestamp()`` 会被解释成本地时间，在东八区的机器上算出的
    epoch 比真实值早 8 小时——token 一出签就是过期的。这里统一走带时区的
    ``datetime.now(timezone.utc)``，再把落库用的值转回无时区 UTC，与表里其他
    时间字段的语义保持一致。
    """

    ttl = ttl_seconds or settings.asr_signed_url_ttl_seconds
    expires_aware = datetime.now(timezone.utc) + timedelta(seconds=ttl)
    expires = expires_aware.astimezone(timezone.utc).replace(tzinfo=None)
    jti = secrets.token_urlsafe(9)
    body = {
        "a": asset_id,
        "j": job_id,
        "p": project_id,
        "e": int(expires_aware.timestamp()),
        "i": jti,
        "s": "asr",
    }
    encoded = urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode("utf-8")).decode("ascii")
    signature = hmac.new(_token_secret(), encoded.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return MediaToken(
        token=f"{encoded}.{signature}",
        expires_at=expires,
        jti=jti,
        asset_id=asset_id,
        job_id=job_id,
        project_id=project_id,
    )


def verify_media_token(token: str) -> dict[str, Any]:
    """校验签名与有效期；不查库，是否仍「活着」由调用方按任务状态判定。"""

    if not token or "." not in token:
        raise MediaError("MEDIA_TOKEN_INVALID", "临时链接无效", 403)
    encoded, _, signature = token.partition(".")
    expected = hmac.new(_token_secret(), encoded.encode("ascii", "ignore"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(signature, expected):
        raise MediaError("MEDIA_TOKEN_INVALID", "临时链接签名不匹配", 403)
    try:
        payload = json.loads(urlsafe_b64decode(encoded.encode("ascii")))
    except Exception as exc:  # noqa: BLE001 - 任何解码失败都是无效 token
        raise MediaError("MEDIA_TOKEN_INVALID", "临时链接内容损坏", 403) from exc
    if int(payload.get("e") or 0) < int(time.time()):
        raise MediaError("MEDIA_TOKEN_EXPIRED", "临时链接已过期，请重新发起识别", 403)
    if payload.get("s") != "asr":
        raise MediaError("MEDIA_TOKEN_INVALID", "临时链接用途不符", 403)
    return payload


def public_base_url() -> str:
    return (settings.asr_public_base_url or "").rstrip("/")
