"""阶段三：媒体访问安全（Range、登录态、撤权、短时签名链接）。

重点不是「能播」，而是**不能播的那些情况确实播不了**：跨用户、跨项目、
展示授权被撤、token 篡改/过期/任务已结束/超额下载、路径穿越。
"""

from __future__ import annotations

import os
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.db_models import MediaAsset
from app.core.database import SessionLocal
from tests.media_fixtures import (
    drain_asr,
    grant_policy,
    open_audio,
    submit_asr,
    upload_media,
    wait_asr_submitted,
    wav_bytes,
)


def _media_url(studio, source_version_id: str) -> str:
    return f"/api/v1/source-versions/{source_version_id}/media"


def _active_token(client, studio, source_version_id: str) -> tuple[str, str]:
    """发起一次识别并重新签发临时链接，返回 ``(task_id, token)``。

    先等作业进入 ``SUBMITTED``：本地执行模式是工作线程派发，202 返回时作业状态
    可能还没落库，直接请求会偶发 409。
    """

    submitted = submit_asr(client, studio, source_version_id)
    assert submitted.status_code == 202, submitted.text
    task_id = submitted.json()["task_id"]
    detail = wait_asr_submitted(client, studio, task_id)
    assert (detail.get("asr") or {}).get("status") in {"SUBMITTED", "PROCESSING"}, detail
    refreshed = client.get(f"/api/v1/tasks/{task_id}/media-url", headers=studio["owner"])
    assert refreshed.status_code == 200, refreshed.text
    return task_id, refreshed.json()["token"]


# --------------------------------------------------------------------------- #
# 登录态播放
# --------------------------------------------------------------------------- #


def test_range_request_returns_partial_content(api_client, media_env, media_studio) -> None:
    source_id, version_id = open_audio(api_client, media_studio, seconds=1.0)
    full = api_client.get(_media_url(media_studio, version_id), headers=media_studio["owner"])
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"
    total = len(full.content)
    assert total > 1000

    partial = api_client.get(
        _media_url(media_studio, version_id),
        headers={**media_studio["owner"], "Range": "bytes=0-99"},
    )
    assert partial.status_code == 206, partial.text
    assert partial.headers["content-range"] == f"bytes 0-99/{total}"
    assert len(partial.content) == 100
    assert partial.content == full.content[:100]


def test_unsatisfiable_range_is_416(api_client, media_env, media_studio) -> None:
    _source_id, version_id = open_audio(api_client, media_studio)
    response = api_client.get(
        _media_url(media_studio, version_id),
        headers={**media_studio["owner"], "Range": "bytes=99999999-"},
    )
    assert response.status_code == 416
    assert response.headers["content-range"].startswith("bytes */")


def test_other_user_cannot_stream_or_read(api_client, media_env, media_studio, other_user) -> None:
    _source_id, version_id = open_audio(api_client, media_studio)
    response = api_client.get(_media_url(media_studio, version_id), headers=other_user)
    assert response.status_code in {403, 404}, response.text

    listing = api_client.get(f"/api/v1/projects/{media_studio['project_id']}/media", headers=other_user)
    assert listing.status_code == 404


def test_display_revocation_blocks_playback(api_client, media_env, media_studio) -> None:
    """展示授权与云端/模型授权是三条独立的线：撤掉展示就必须立刻不能播放。"""

    source_id, version_id = open_audio(api_client, media_studio)
    assert api_client.get(_media_url(media_studio, version_id), headers=media_studio["owner"]).status_code == 200

    revoked = grant_policy(api_client, media_studio, source_id, cloud=False, llm=False, display=False)
    assert revoked.status_code == 200, revoked.text

    blocked = api_client.get(_media_url(media_studio, version_id), headers=media_studio["owner"])
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["error_code"] == "MEDIA_DISPLAY_DENIED"


def test_deleted_source_cannot_be_streamed(api_client, media_env, media_studio) -> None:
    source_id, version_id = open_audio(api_client, media_studio)
    removed = api_client.delete(
        f"/api/v1/projects/{media_studio['project_id']}/sources/{source_id}", headers=media_studio["owner"]
    )
    assert removed.status_code == 204
    blocked = api_client.get(_media_url(media_studio, version_id), headers=media_studio["owner"])
    assert blocked.status_code in {403, 404}


# --------------------------------------------------------------------------- #
# 短时签名链接（供应商回源）
# --------------------------------------------------------------------------- #


def test_signed_url_serves_bytes_while_job_is_active(api_client, media_env, media_studio, mock_asr) -> None:
    source_id, version_id = open_audio(api_client, media_studio)
    assert grant_policy(api_client, media_studio, source_id, cloud=True).status_code == 200
    task_id, token = _active_token(api_client, media_studio, version_id)

    response = api_client.get(f"/api/v1/public/media/{token}")
    assert response.status_code == 200, response.text
    assert response.headers["accept-ranges"] == "bytes"
    # 返回的是音频字节，且不暴露存储路径。
    assert response.content[:4] == b"RIFF"
    assert settings.storage_root not in response.headers.get("content-disposition", "")

    # 任务结束后同一个 token 立即失效，即便还没到期。
    detail = drain_asr(api_client, media_studio, task_id)
    assert detail["status"] == "SUCCEEDED", detail
    after = api_client.get(f"/api/v1/public/media/{token}")
    assert after.status_code == 403
    assert after.json()["detail"]["error_code"] == "MEDIA_TOKEN_REVOKED"


def test_tampered_token_is_rejected(api_client, media_env, media_studio, mock_asr) -> None:
    source_id, version_id = open_audio(api_client, media_studio)
    grant_policy(api_client, media_studio, source_id, cloud=True)
    _task_id, token = _active_token(api_client, media_studio, version_id)

    body, signature = token.split(".")
    tampered = f"{body}.{'0' * len(signature)}"
    response = api_client.get(f"/api/v1/public/media/{tampered}")
    assert response.status_code == 403
    assert response.json()["detail"]["error_code"] == "MEDIA_TOKEN_INVALID"


def test_expired_token_is_rejected(media_env) -> None:
    from app.modules.media.service import MediaError, issue_media_token, verify_media_token

    token = issue_media_token(
        asset_id="ma_test", job_id="asr_test", project_id="prj_test", ttl_seconds=-5
    )
    with pytest.raises(MediaError) as excinfo:
        verify_media_token(token.token)
    assert excinfo.value.code == "MEDIA_TOKEN_EXPIRED"


def test_reissuing_token_revokes_previous_one(api_client, media_env, media_studio, mock_asr) -> None:
    source_id, version_id = open_audio(api_client, media_studio)
    grant_policy(api_client, media_studio, source_id, cloud=True)
    task_id, first = _active_token(api_client, media_studio, version_id)
    second_response = api_client.get(f"/api/v1/tasks/{task_id}/media-url", headers=media_studio["owner"])
    assert second_response.status_code == 200
    second = second_response.json()["token"]
    assert first != second

    # jti 变了，旧 token 立刻作废——这正是「下载失败可重新签发」的安全边界。
    assert api_client.get(f"/api/v1/public/media/{first}").status_code == 403
    assert api_client.get(f"/api/v1/public/media/{second}").status_code == 200


def test_token_download_limit_is_enforced(api_client, media_env, media_studio, mock_asr) -> None:
    source_id, version_id = open_audio(api_client, media_studio)
    grant_policy(api_client, media_studio, source_id, cloud=True)
    _task_id, token = _active_token(api_client, media_studio, version_id)

    statuses = [api_client.get(f"/api/v1/public/media/{token}").status_code for _ in range(4)]
    assert statuses[:3] == [200, 200, 200]
    assert statuses[3] == 429


def test_token_requires_configured_secret(api_client, media_env, media_studio, mock_asr, monkeypatch) -> None:
    """没有签名密钥时必须明确拒绝，而不是签出一个谁都能猜到的链接。"""

    source_id, version_id = open_audio(api_client, media_studio)
    grant_policy(api_client, media_studio, source_id, cloud=True)
    submitted = submit_asr(api_client, media_studio, version_id)
    assert submitted.status_code == 202, submitted.text
    task_id = submitted.json()["task_id"]
    detail = wait_asr_submitted(api_client, media_studio, task_id)
    assert (detail.get("asr") or {}).get("status") == "SUBMITTED", detail

    monkeypatch.setattr(settings, "asr_media_token_secret", "", raising=False)
    refreshed = api_client.get(f"/api/v1/tasks/{task_id}/media-url", headers=media_studio["owner"])
    assert refreshed.status_code == 503, refreshed.text
    assert refreshed.json()["detail"]["error_code"] == "MEDIA_TOKEN_SECRET_MISSING"


def test_path_traversal_in_token_is_rejected(api_client, media_env, media_studio) -> None:
    response = api_client.get("/api/v1/public/media/..%2F..%2Fstorage%2Ffieldwork.db")
    assert response.status_code in {403, 404}


def test_media_asset_stream_is_owner_only(api_client, media_env, media_studio, other_user) -> None:
    """缩略图必须真的生成出来，再验证只有所有者能取。

    此前这里上传后只轮询一次就查库，任务还没跑完自然查不到缩略图，于是整条用例
    被 skip 掉——那不是「机器没装 FFmpeg」，而是测试自己在和后台任务赛跑。
    media_env 已注册替身 FFmpeg，缩略图是否生成是确定性的，因此这里等任务到终态
    后必须能查到记录：查不到就是流水线坏了，应当失败而不是跳过。
    """

    from tests.media_fixtures import png_bytes, wait_task

    response = upload_media(api_client, media_studio, name="牌匾.png", data=png_bytes(), mime="image/png")
    assert response.status_code == 201, response.text
    if response.json()["task_id"]:
        task = wait_task(api_client, media_studio["owner"], response.json()["task_id"])
        assert task["status"] == "SUCCEEDED", task

    with SessionLocal() as db:
        asset = db.query(MediaAsset).filter(
            MediaAsset.source_version_id == response.json()["source_version_id"]
        ).first()
    assert asset is not None, "媒体处理完成却没有登记缩略图资产"

    assert api_client.get(f"/api/v1/media-assets/{asset.media_asset_id}/stream", headers=media_studio["owner"]).status_code == 200
    assert api_client.get(f"/api/v1/media-assets/{asset.media_asset_id}/stream", headers=other_user).status_code in {403, 404}


def test_responses_do_not_leak_storage_path(api_client, media_env, media_studio) -> None:
    response = upload_media(api_client, media_studio, name="路径检查.wav", data=wav_bytes(0.2), mime="audio/wav")
    assert response.status_code == 201
    body = response.text
    assert "storage" not in body.lower() or "projects/" not in body.lower()
    listing = api_client.get(f"/api/v1/projects/{media_studio['project_id']}/media", headers=media_studio["owner"])
    assert "storage_key" not in listing.text
