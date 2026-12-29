"""阶段三：多媒体资料管理（分类、流式上传、批量、探测、配额、元数据）。

这些用例全部对真实文件操作：WAV 由标准库生成、PNG 是合法最小图、MP4 只有
文件头。没有 FFmpeg 的机器上「探测」会走内置 WAV 解析或明确降级，
所以这里不写 ``skipif(no ffmpeg)``——降级路径本身就是验收对象。
"""

from __future__ import annotations

import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.db_models import MediaAsset, Source, SourceVersion, Task
from app.main import app
from tests.media_fixtures import mp4_stub_bytes, png_bytes, upload_media, wait_task, wav_bytes


@pytest.fixture()
def client(api_client):
    return api_client


@pytest.fixture()
def studio(media_studio):
    return media_studio


def _wait_task(client, headers, task_id):
    return wait_task(client, headers, task_id)


_upload = upload_media


# --------------------------------------------------------------------------- #
# 分类与魔数
# --------------------------------------------------------------------------- #


def test_categories_cover_text_questionnaire_audio_image_video() -> None:
    from app.modules.media.service import category_for

    assert category_for("访谈记录.docx") == "document"
    assert category_for("问卷数据.xlsx") == "table"
    assert category_for("录音01.mp3") == "audio"
    assert category_for("现场.mov") == "video"
    assert category_for("牌匾.jpg") == "image"
    assert category_for("未知.xyz") == "other"


def test_magic_number_mismatch_is_rejected(client: TestClient, studio, media_env) -> None:
    """把 PNG 改名成 .mp3 必须被拒绝——只信扩展名等于没有校验。"""

    response = _upload(
        client, studio, name="伪装音频.mp3", data=png_bytes(), mime="audio/mpeg"
    )
    assert response.status_code == 415, response.text
    detail = response.json()["detail"]
    assert detail["error_code"] == "MEDIA_TYPE_MISMATCH"


def test_upload_disabled_blocks_media_but_not_documents(client: TestClient, studio, monkeypatch, media_env) -> None:
    monkeypatch.setattr(settings, "media_upload_enabled", False, raising=False)
    audio = _upload(client, studio, name="访谈.wav", data=wav_bytes(0.5), mime="audio/wav")
    assert audio.status_code == 403, audio.text
    assert audio.json()["detail"]["error_code"] == "MEDIA_UPLOAD_DISABLED"

    document = _upload(
        client, studio, name="访谈提纲.txt", data="1. 您从什么时候开始学？".encode("utf-8"), mime="text/plain", source_type="interview"
    )
    assert document.status_code == 201, document.text


# --------------------------------------------------------------------------- #
# 上传、探测与列表
# --------------------------------------------------------------------------- #


def test_audio_upload_probes_duration_and_lists_by_category(client: TestClient, studio, media_env) -> None:
    response = _upload(client, studio, name="传承人访谈.wav", data=wav_bytes(1.2), mime="audio/wav")
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["media_category"] == "audio"
    assert payload["sha256"]

    if payload["task_id"]:
        task = _wait_task(client, studio["owner"], payload["task_id"])
        assert task["status"] == "SUCCEEDED", task
        assert task["task_type"] == "media_probe"

    listing = client.get(f"/api/v1/projects/{studio['project_id']}/media", headers=studio["owner"])
    assert listing.status_code == 200, listing.text
    body = listing.json()
    item = next(row for row in body["items"] if row["source_id"] == payload["source_id"])
    assert item["media_category"] == "audio"
    # 时长来自 ffprobe 或内置 WAV 解析，两者都应落在 1.2 秒附近。
    assert item["duration_ms"] and 1000 <= item["duration_ms"] <= 1500
    assert item["probe_engine"] in {"ffprobe", "python-wave"}

    audio_listing = client.get(
        f"/api/v1/projects/{studio['project_id']}/media?category=audio", headers=studio["owner"]
    )
    assert audio_listing.json()["count"] == 1
    video_listing = client.get(
        f"/api/v1/projects/{studio['project_id']}/media?category=video", headers=studio["owner"]
    )
    assert video_listing.json()["count"] == 0


def test_video_without_ffmpeg_degrades_instead_of_failing(
    client: TestClient, studio, media_env, monkeypatch
) -> None:
    """没有 FFmpeg 时视频仍应可管理：标记为未探测，而不是让资料不可用。"""

    monkeypatch.setattr(settings, "ffprobe_binary", "definitely-not-installed", raising=False)
    monkeypatch.setattr(settings, "ffmpeg_binary", "definitely-not-installed", raising=False)
    response = _upload(client, studio, name="现场录像.mp4", data=mp4_stub_bytes(), mime="video/mp4")
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["media_category"] == "video"
    if payload["task_id"]:
        _wait_task(client, studio["owner"], payload["task_id"])

    with SessionLocal() as db:
        version = db.get(SourceVersion, payload["source_version_id"])
        assert version is not None
        assert version.process_status == "READY"
        media = (version.metadata_json or {}).get("media") or {}
        assert media["probe_engine"] == "unavailable"
        assert media["probe_error"] == "MEDIA_FFPROBE_UNAVAILABLE"

    listing = client.get(f"/api/v1/projects/{studio['project_id']}/media", headers=studio["owner"])
    row = listing.json()["items"][0]
    assert not row["thumbnail_asset_id"]
    assert row["thumbnail_error"] == "MEDIA_FFMPEG_UNAVAILABLE"


def test_probe_uses_configured_binary_and_records_streams(
    client: TestClient, studio, media_env, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "ffprobe_binary", media_env["ffprobe"], raising=False)
    monkeypatch.setattr(settings, "ffmpeg_binary", media_env["ffmpeg"], raising=False)
    response = _upload(client, studio, name="替身探测.wav", data=wav_bytes(2.0), mime="audio/wav")
    assert response.status_code == 201, response.text
    if response.json()["task_id"]:
        _wait_task(client, studio["owner"], response.json()["task_id"])

    with SessionLocal() as db:
        version = db.get(SourceVersion, response.json()["source_version_id"])
        media = (version.metadata_json or {}).get("media") or {}
    assert media["probe_engine"] == "ffprobe"
    assert media["sample_rate"] == 16000
    assert media["channels"] == 1
    assert media["streams"]


def test_image_upload_creates_thumbnail_when_ffmpeg_available(client: TestClient, studio, media_env, monkeypatch) -> None:
    monkeypatch.setattr(settings, "ffmpeg_binary", media_env["ffmpeg"], raising=False)
    response = _upload(client, studio, name="牌匾.png", data=png_bytes(8, 8), mime="image/png")
    assert response.status_code == 201, response.text
    if response.json()["task_id"]:
        _wait_task(client, studio["owner"], response.json()["task_id"])
    with SessionLocal() as db:
        assets = db.scalars(
            select(MediaAsset).where(MediaAsset.source_version_id == response.json()["source_version_id"])
        ).all()
    assert any(asset.asset_kind == "thumbnail" for asset in assets)


def test_batch_upload_reports_partial_success(client: TestClient, studio, media_env) -> None:
    files = [
        ("files", ("甲.wav", wav_bytes(0.4), "audio/wav")),
        ("files", ("乙.xyz", b"unknown", "application/octet-stream")),
        ("files", ("丙.png", png_bytes(), "image/png")),
    ]
    response = client.post(
        f"/api/v1/projects/{studio['project_id']}/media/batch",
        files=files,
        data={"source_type": "interview"},
        headers=studio["owner"],
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["uploaded"] == 2
    failed = [item for item in body["items"] if not item["ok"]]
    assert len(failed) == 1
    assert failed[0]["error_code"] == "MEDIA_UNSUPPORTED_TYPE"


def test_oversized_upload_is_rejected_and_leaves_no_temp_file(
    client: TestClient, studio, media_env, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "media_upload_max_size_mb", 0, raising=False)
    response = _upload(client, studio, name="超大.wav", data=wav_bytes(1.0), mime="audio/wav")
    assert response.status_code == 413, response.text
    assert response.json()["detail"]["error_code"] == "MEDIA_TOO_LARGE"
    temp_dir = settings.storage_path / "tmp" / "media"
    leftovers = list(temp_dir.glob("*.part")) if temp_dir.is_dir() else []
    assert leftovers == []


def test_project_quota_is_enforced(client: TestClient, studio, media_env, monkeypatch) -> None:
    monkeypatch.setattr(settings, "media_project_quota_mb", 1, raising=False)
    # 第一份约 600 KB（合法 WAV 主体）
    first = _upload(client, studio, name="占位.wav", data=wav_bytes(0.1) + b"\x00" * (600 * 1024), mime="audio/wav")
    assert first.status_code == 201, first.text
    # 1 MB 配额下再传 600 KB 应超限
    big = b"\x00" * (600 * 1024)
    second = _upload(client, studio, name="再占位.wav", data=wav_bytes(0.1) + big, mime="audio/wav")
    assert second.status_code == 413, second.text
    assert second.json()["detail"]["error_code"] == "MEDIA_PROJECT_QUOTA_EXCEEDED"


def test_metadata_edit_updates_title_tags_and_note(client: TestClient, studio, media_env) -> None:
    created = _upload(client, studio, name="待编辑.wav", data=wav_bytes(0.3), mime="audio/wav")
    assert created.status_code == 201, created.text
    source_id = created.json()["source_id"]
    patched = client.patch(
        f"/api/v1/projects/{studio['project_id']}/sources/{source_id}/metadata",
        json={"title": "百街知遗·传承人 A", "tags": ["受访者A", "2024春"], "note": "录音质量一般，背景有犬吠"},
        headers=studio["owner"],
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["title"] == "百街知遗·传承人 A"
    assert body["tags"] == ["受访者A", "2024春"]
    assert "犬吠" in body["note"]


def test_search_only_matches_title_and_keeps_other_categories(client: TestClient, studio, media_env) -> None:
    _upload(client, studio, name="秧歌访谈.wav", data=wav_bytes(0.2), mime="audio/wav")
    _upload(client, studio, name="秧歌照片.png", data=png_bytes(), mime="image/png")
    found = client.get(
        f"/api/v1/projects/{studio['project_id']}/media?q=秧歌", headers=studio["owner"]
    )
    assert found.status_code == 200
    assert found.json()["count"] == 2
    empty = client.get(
        f"/api/v1/projects/{studio['project_id']}/media?q=不存在", headers=studio["owner"]
    )
    assert empty.json()["count"] == 0


def test_quota_endpoint_reports_capacity_and_asr_state(client: TestClient, studio, media_env) -> None:
    _upload(client, studio, name="容量.wav", data=wav_bytes(0.2), mime="audio/wav")
    response = client.get(f"/api/v1/projects/{studio['project_id']}/media/quota", headers=studio["owner"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] >= 1
    assert body["quota_bytes"] == settings.media_project_quota_mb * 1024 * 1024
    assert "asr_budget" in body and "monthly_minute_cap" in body["asr_budget"]
    assert body["asr"]["engine"]


def test_delete_source_removes_it_from_media_list(client: TestClient, studio, media_env) -> None:
    created = _upload(client, studio, name="将删除.wav", data=wav_bytes(0.2), mime="audio/wav")
    source_id = created.json()["source_id"]
    removed = client.delete(
        f"/api/v1/projects/{studio['project_id']}/sources/{source_id}", headers=studio["owner"]
    )
    assert removed.status_code == 204, removed.text
    listing = client.get(f"/api/v1/projects/{studio['project_id']}/media", headers=studio["owner"])
    assert all(item["source_id"] != source_id for item in listing.json()["items"])
    with SessionLocal() as db:
        source = db.get(Source, source_id)
        assert source is not None and source.deleted_at is not None


def test_cross_project_media_list_is_404(client: TestClient, studio, media_env) -> None:
    other = {"X-User-Id": f"user_media_other_{studio['suffix']}"}
    response = client.get(f"/api/v1/projects/{studio['project_id']}/media", headers=other)
    assert response.status_code == 404


def test_media_concurrency_limit_is_applied(client: TestClient, studio, media_env, monkeypatch) -> None:
    """2 核机器只允许一个媒体重任务：第二个应立即被拒绝，而不是排队到 OOM。"""

    monkeypatch.setattr(settings, "media_concurrent_tasks", 1, raising=False)
    with SessionLocal() as db:
        db.add(
            Task(
                task_id=f"task_hold_{studio['suffix']}",
                owner_user_id=studio["owner"]["X-User-Id"],
                project_id=studio["project_id"],
                task_type="media_probe",
                input_versions=[],
                request_payload={},
                idempotency_key=f"hold:{studio['suffix']}",
                status="RUNNING",
                progress=10,
                phase="probing",
                attempt_count=1,
                trace_id=f"trace_hold_{studio['suffix']}",
            )
        )
        db.commit()
    response = _upload(client, studio, name="并发.wav", data=wav_bytes(0.2), mime="audio/wav")
    # 资料本身仍然入库（上传与处理分离），但不会新起探测任务。
    assert response.status_code == 201, response.text
    assert response.json()["task_id"] == ""
    with SessionLocal() as db:
        db.query(Task).filter(Task.task_id == f"task_hold_{studio['suffix']}").delete()
        db.commit()


def test_stale_parts_and_expired_derivatives_are_cleaned(
    api_client, media_env, media_studio, monkeypatch
) -> None:
    """清理必须真的删掉「过期派生物」和「中断上传的 .part」，且不碰原始版本。

    这两类垃圾在 2 核小机器上最容易堆：一次中断的上传留一个 .part，一批过期
    的 16 kHz 音频没人回收，几个月后就是几个 GB。
    """

    import os
    import time
    from datetime import datetime, timedelta

    from app.core.config import settings
    from app.core.database import SessionLocal
    from app.core.db_models import MediaAsset
    from app.modules.media.service import cleanup_temp_files

    monkeypatch.setattr(settings, "media_temp_retention_hours", 1, raising=False)
    uploaded = upload_media(api_client, media_studio, name="待清理.wav", data=wav_bytes(0.4), mime="audio/wav")
    assert uploaded.status_code == 201, uploaded.text
    version_id = uploaded.json()["source_version_id"]

    from app.core.db_models import Source, SourceVersion
    from app.modules.media.service import audio_derivative

    with SessionLocal() as db:
        version = db.get(SourceVersion, version_id)
        source = db.get(Source, version.source_id)
        # 16 kHz 派生物在「提交识别」时才生成，这里直接调服务层造一份出来。
        asset = audio_derivative(db, source, version)
        assert asset is not None, "应当能为音频生成 16 kHz 派生物"
        derivative = Path(asset.storage_key)
        assert derivative.is_file()
        asset.expires_at = datetime.utcnow() - timedelta(hours=2)
        asset_id = asset.media_asset_id
        db.commit()

    temp_dir = Path(settings.storage_path) / "tmp" / "media"
    temp_dir.mkdir(parents=True, exist_ok=True)
    stale = temp_dir / "interrupted.part"
    stale.write_bytes(b"\x00" * 1024)
    old = time.time() - 7200
    os.utime(stale, (old, old))

    fresh = temp_dir / "in-flight.part"
    fresh.write_bytes(b"\x00" * 16)

    with SessionLocal() as db:
        result = cleanup_temp_files(db)
        refreshed = db.query(MediaAsset).filter(MediaAsset.media_asset_id == asset_id).first()
        assert refreshed.status == "PURGED"

    assert result["purged_assets"] >= 1
    assert result["removed_temp_files"] >= 1
    assert not derivative.exists(), "过期派生物应被删除"
    assert not stale.exists(), "超过保留期的 .part 应被删除"
    assert fresh.exists(), "仍在保留期内的 .part 不能误删"



def test_media_ui_limits_match_batch_validation(client, studio, media_env, monkeypatch):
    monkeypatch.setattr(settings, "media_batch_max_files", 1)
    monkeypatch.setattr(settings, "media_document_max_size_mb", 2)
    base = f"/api/v1/projects/{studio['project_id']}/media"
    quota = client.get(f"{base}/quota", headers=studio["owner"]).json()
    assert (quota["max_file_mb"], quota["max_document_mb"], quota["max_batch_files"]) == (5, 2, 1)
    response = client.post(
        f"{base}/batch", headers=studio["owner"],
        files=[("files", (f"{i}.png", png_bytes(), "image/png")) for i in range(2)],
    )
    assert response.status_code == 413
    assert response.json()["detail"]["error_code"] == "MEDIA_BATCH_TOO_MANY"


def test_batch_probe_retries_busy_slots(client, studio, media_env, monkeypatch):
    monkeypatch.setattr(settings, "ffmpeg_binary", media_env["ffmpeg"])
    monkeypatch.setattr(settings, "ffprobe_binary", media_env["ffprobe"])
    monkeypatch.setattr(settings, "media_concurrent_tasks", 1)
    base = f"/api/v1/projects/{studio['project_id']}/media"
    response = client.post(
        f"{base}/batch", headers=studio["owner"],
        files=[("files", (f"{i}.png", png_bytes(8 + i, 8), "image/png")) for i in range(3)],
    )
    assert response.status_code == 201
    assert response.json()["uploaded"] == 3
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        rows = client.get(base, headers=studio["owner"]).json()["items"]
        if all(row["thumbnail_asset_id"] for row in rows):
            break
        time.sleep(0.1)
    assert len(rows) == 3 and all(row["thumbnail_asset_id"] for row in rows)
