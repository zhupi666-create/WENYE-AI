"""阶段三：语音转写全流程（提交 → 轮询 → 落稿 → 修订 → 审核 → 导出）。

这一组用例统一用**模拟适配器**驱动，不触达腾讯云：真实调用要等密钥、免费额度、
资料授权与后付费状态四项人工确认之后再开，测试里不能悄悄产生费用。

几条被刻意固化的产品语义：

- 自动转写稿是**原始证据**，不能直接审核通过，只能在其上做人工修订；
- 任何「保存」都产生新版本，不原地覆盖，旧版本的句子序号永远可回溯；
- 修订稿、转译稿与自动稿是三个独立版本线，谁也不覆盖谁；
- 说话人只显示「说话人 N」或人工设定的角色别名，不猜真实姓名。
"""

from __future__ import annotations

import json

import pytest

from app.core.db_models import AsrJob
from app.core.database import SessionLocal
from tests.media_fixtures import (
    drain_asr,
    grant_policy,
    open_audio,
    submit_asr,
    task_detail,
    wait_asr_submitted,
)


def _ready_recording(client, studio, *, seconds: float = 1.0):
    """上传一段录音并授权云端处理，返回 ``(source_id, version_id)``。"""

    source_id, version_id = open_audio(client, studio, seconds=seconds)
    assert grant_policy(client, studio, source_id, cloud=True).status_code == 200
    return source_id, version_id


def _transcript_after_asr(client, studio, *, seconds: float = 1.0) -> tuple[str, str, dict]:
    """跑完一次完整识别，返回 ``(task_id, raw_transcript_id, detail)``。"""

    _source_id, version_id = _ready_recording(client, studio, seconds=seconds)
    submitted = submit_asr(client, studio, version_id)
    assert submitted.status_code == 202, submitted.text
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(client, studio, task_id)
    detail = drain_asr(client, studio, task_id)
    assert detail["status"] == "SUCCEEDED", detail
    transcript_id = detail["asr"]["transcript_id"]
    assert transcript_id, detail
    return task_id, transcript_id, detail


# --------------------------------------------------------------------------- #
# 提交与进度
# --------------------------------------------------------------------------- #


def test_submission_is_accepted_then_waits_for_provider(api_client, media_env, media_studio, mock_asr) -> None:
    """提交是「先排队、再等供应商」，不能同步阻塞在 HTTP 请求里。"""

    _source_id, version_id = _ready_recording(api_client, media_studio)
    submitted = submit_asr(api_client, media_studio, version_id)
    assert submitted.status_code == 202, submitted.text
    body = submitted.json()
    assert body["engine"]
    assert body["budget"]["monthly_minute_cap"] > 0

    detail = wait_asr_submitted(api_client, media_studio, body["task_id"])
    assert detail["status"] == "RUNNING"
    assert detail["phase"] == "waiting_provider"
    assert 0 < detail["progress"] < 100
    assert detail["asr"]["status"] == "SUBMITTED"
    # 供应商任务号只回显脱敏形态，前端排查问题不需要完整值。
    assert "…" in detail["asr"]["provider_task_id"] or len(detail["asr"]["provider_task_id"]) <= 6

    with SessionLocal() as db:
        job = db.query(AsrJob).filter(AsrJob.task_id == body["task_id"]).one()
    assert job.provider == "mock"
    assert job.budget_snapshot["within_budget"] is True
    # 作业里记录的是派生物与 token 元数据，不含任何存储路径。
    assert job.request_payload["media_asset_id"]
    assert "/storage/" not in json.dumps(job.request_payload)


def test_progress_advances_then_result_is_persisted(api_client, media_env, media_studio, mock_asr) -> None:
    task_id, transcript_id, detail = _transcript_after_asr(api_client, media_studio)
    assert detail["progress"] == 100
    assert detail["asr"]["poll_count"] >= 1
    assert detail["asr"]["transcript_id"] == transcript_id

    transcript = api_client.get(f"/api/v1/transcripts/{transcript_id}", headers=media_studio["owner"])
    assert transcript.status_code == 200, transcript.text
    payload = transcript.json()
    assert payload["transcript_kind"] == "asr_raw"
    assert payload["version_number"] == 1
    assert payload["provider"] == "mock"
    assert payload["review_status"] == "PENDING_REVIEW"
    assert payload["segment_count"] == len(payload["segments"]) == 3
    # 时间轴单调，句级定位才有意义。
    starts = [item["start_ms"] for item in payload["segments"]]
    assert starts == sorted(starts)
    assert all(item["end_ms"] >= item["start_ms"] for item in payload["segments"])
    # 词级明细来自供应商，不是前端自己按字符切的。
    assert payload["segments"][0]["words"][0]["word"] == "您好"


def test_transcript_reference_is_kept_on_source_version(
    api_client, media_env, media_studio, mock_asr
) -> None:
    """原始媒体与自动转写稿各自独立存档，两者都能从版本上回溯到。"""

    _source_id, version_id = _ready_recording(api_client, media_studio)
    submitted = submit_asr(api_client, media_studio, version_id)
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)
    detail = drain_asr(api_client, media_studio, task_id)

    listing = api_client.get(
        f"/api/v1/source-versions/{version_id}/transcripts", headers=media_studio["owner"]
    )
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["count"] == 1
    assert body["items"][0]["transcript_id"] == detail["asr"]["transcript_id"]
    assert body["items"][0]["transcript_kind"] == "asr_raw"

    # 媒体仍在（原始文件没被转码替换），并能带登录态按 Range 取字节。
    media = api_client.get(
        f"/api/v1/source-versions/{version_id}/media",
        headers={**media_studio["owner"], "Range": "bytes=0-3"},
    )
    assert media.status_code == 206
    assert media.content == b"RIFF"


# --------------------------------------------------------------------------- #
# 三类稿件互不覆盖
# --------------------------------------------------------------------------- #


def test_raw_transcript_cannot_be_approved_directly(
    api_client, media_env, media_studio, mock_asr
) -> None:
    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    response = api_client.post(
        f"/api/v1/transcripts/{raw_id}/approve",
        json={"status": "APPROVED", "note": "直接通过"},
        headers=media_studio["owner"],
    )
    assert response.status_code == 409
    assert response.json()["detail"]["error_code"] == "TRANSCRIPT_RAW_READ_ONLY"


def test_revision_creates_new_version_and_preserves_original(
    api_client, media_env, media_studio, mock_asr
) -> None:
    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    raw_before = api_client.get(f"/api/v1/transcripts/{raw_id}", headers=media_studio["owner"]).json()

    revised_text = "您好，我想先了解一下您是什么时候开始学这门手艺的？"
    created = api_client.post(
        f"/api/v1/transcripts/{raw_id}/revisions",
        json={"edits": [{"ordinal": 1, "text": revised_text}], "note": "补一个「是」字"},
        headers=media_studio["owner"],
    )
    assert created.status_code == 201, created.text
    revision = created.json()
    assert revision["transcript_kind"] == "manual_revision"
    assert revision["version_number"] == 1
    assert revision["parent_transcript_id"] == raw_id
    assert revision["segments"][0]["text"] == revised_text
    assert revision["review_note"] == "补一个「是」字"

    # 原始稿没有被改写：这正是「证据可追溯」的实际含义。
    raw_after = api_client.get(f"/api/v1/transcripts/{raw_id}", headers=media_studio["owner"]).json()
    assert raw_after["segments"][0]["text"] == raw_before["segments"][0]["text"]
    assert raw_after["segments"][0]["text"] != revised_text

    approved = api_client.post(
        f"/api/v1/transcripts/{revision['transcript_id']}/approve",
        json={"status": "APPROVED", "note": "核听通过"},
        headers=media_studio["owner"],
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["review_status"] == "APPROVED"
    assert approved.json()["reviewed_by"] == media_studio["owner"]["X-User-Id"]


def test_second_revision_increments_version(api_client, media_env, media_studio, mock_asr) -> None:
    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    first = api_client.post(
        f"/api/v1/transcripts/{raw_id}/revisions",
        json={"edits": [{"ordinal": 2, "text": "我十几岁就跟着父亲学。"}]},
        headers=media_studio["owner"],
    )
    assert first.status_code == 201

    second = api_client.post(
        f"/api/v1/transcripts/{first.json()['transcript_id']}/revisions",
        json={"edits": [{"ordinal": 2, "text": "我十几岁就跟着父亲学这门手艺。"}]},
        headers=media_studio["owner"],
    )
    assert second.status_code == 201
    assert second.json()["version_number"] == 2
    assert second.json()["parent_transcript_id"] == first.json()["transcript_id"]


def test_translation_is_an_independent_version_line(
    api_client, media_env, media_studio, mock_asr
) -> None:
    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    revision = api_client.post(
        f"/api/v1/transcripts/{raw_id}/revisions",
        json={"edits": [{"ordinal": 2, "text": "我十几岁跟着父亲学。"}]},
        headers=media_studio["owner"],
    )
    translation = api_client.post(
        f"/api/v1/transcripts/{revision.json()['transcript_id']}/translations",
        json={
            "segments": [
                {"start_ms": 0, "end_ms": 4200, "speaker_label": "0", "text": "您好，我想先问问您什么时候开始学的？"},
                {"start_ms": 4300, "end_ms": 12800, "speaker_label": "1", "text": "我十几岁就跟着父亲学这门手艺。"},
            ],
            "note": "方言词「细汉」转写为「小时候」",
        },
        headers=media_studio["owner"],
    )
    assert translation.status_code == 201, translation.text
    body = translation.json()
    assert body["transcript_kind"] == "dialect_translation"
    assert body["review_status"] == "DRAFT"
    assert body["segment_count"] == 2

    # 三条版本线同时存在，各自计数互不干扰。
    listing = api_client.get(
        f"/api/v1/source-versions/{body['source_version_id']}/transcripts",
        headers=media_studio["owner"],
    )
    kinds = [item["transcript_kind"] for item in listing.json()["items"]]
    assert sorted(kinds) == ["asr_raw", "dialect_translation", "manual_revision"]


# --------------------------------------------------------------------------- #
# 说话人标注与时间戳
# --------------------------------------------------------------------------- #


def test_speaker_aliases_replace_anonymous_numbers(
    api_client, media_env, media_studio, mock_asr
) -> None:
    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    before = api_client.get(f"/api/v1/transcripts/{raw_id}", headers=media_studio["owner"]).json()
    assert before["segments"][0]["speaker_display"] == "说话人 1"
    assert before["segments"][1]["speaker_display"] == "说话人 2"

    patched = api_client.patch(
        f"/api/v1/transcripts/{raw_id}/speakers",
        json={"aliases": {"0": "访谈者", "1": "受访者 A", "2": "   "}},
        headers=media_studio["owner"],
    )
    assert patched.status_code == 200, patched.text
    payload = patched.json()
    assert payload["speaker_aliases"] == {"0": "访谈者", "1": "受访者 A"}
    assert payload["segments"][0]["speaker_display"] == "访谈者"
    assert payload["segments"][1]["speaker_display"] == "受访者 A"


def test_segment_timestamp_can_be_used_as_a_locator(
    api_client, media_env, media_studio, mock_asr
) -> None:
    """前端「点一句跳到录音第几秒」依赖的是句级起止毫秒，不是字数换算。"""

    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    payload = api_client.get(f"/api/v1/transcripts/{raw_id}", headers=media_studio["owner"]).json()
    third = payload["segments"][2]
    assert third["start_ms"] == 12900
    assert third["end_ms"] == 18600
    assert payload["duration_ms"] >= third["end_ms"]


# --------------------------------------------------------------------------- #
# 导出
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("fmt", ["txt", "md", "srt", "vtt", "json"])
def test_export_formats_are_well_formed(api_client, media_env, media_studio, mock_asr, fmt: str) -> None:
    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    response = api_client.get(
        f"/api/v1/transcripts/{raw_id}/export", params={"format": fmt}, headers=media_studio["owner"]
    )
    assert response.status_code == 200, response.text
    assert "attachment" in response.headers["content-disposition"]
    body = response.content.decode("utf-8")

    if fmt == "srt":
        assert body.startswith("1\n00:00:00,000 --> 00:00:04,200")
        assert "说话人 1：" in body
        assert "\n\n2\n" in body
    elif fmt == "vtt":
        assert body.startswith("WEBVTT")
        assert "00:00:04.300 --> 00:00:12.800" in body
    elif fmt == "json":
        parsed = json.loads(body)
        assert parsed["transcript_id"] == raw_id
        assert len(parsed["segments"]) == 3
    elif fmt == "md":
        assert body.startswith("# 自动转写")
        assert "- 版本：v1" in body
    else:
        assert "[00:00:00,000] 说话人 1：" in body


def test_export_rejects_unknown_format(api_client, media_env, media_studio, mock_asr) -> None:
    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    response = api_client.get(
        f"/api/v1/transcripts/{raw_id}/export", params={"format": "docx"}, headers=media_studio["owner"]
    )
    assert response.status_code == 422


def test_search_hits_carry_locator_information(api_client, media_env, media_studio, mock_asr) -> None:
    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    found = api_client.get(
        f"/api/v1/projects/{media_studio['project_id']}/transcripts/search",
        params={"q": "父亲"},
        headers=media_studio["owner"],
    )
    assert found.status_code == 200, found.text
    hits = found.json()["hits"]
    assert hits, found.text
    hit = hits[0]
    assert hit["transcript_id"] == raw_id
    assert hit["transcript_kind"] == "asr_raw"
    assert hit["start_ms"] == 4300
    assert "父亲" in hit["text"]

    empty = api_client.get(
        f"/api/v1/projects/{media_studio['project_id']}/transcripts/search",
        params={"q": "   "},
        headers=media_studio["owner"],
    )
    assert empty.status_code == 200
    assert empty.json()["hits"] == []


# --------------------------------------------------------------------------- #
# 取消、失败与重试
# --------------------------------------------------------------------------- #


def test_cancel_stops_polling_and_revokes_media_url(
    api_client, media_env, media_studio, mock_asr
) -> None:
    _source_id, version_id = _ready_recording(api_client, media_studio)
    submitted = submit_asr(api_client, media_studio, version_id)
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)
    issued = api_client.get(f"/api/v1/tasks/{task_id}/media-url", headers=media_studio["owner"])
    assert issued.status_code == 200
    token = issued.json()["token"]

    cancelled = api_client.post(f"/api/v1/tasks/{task_id}/cancel", headers=media_studio["owner"])
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "CANCELLED"

    detail = task_detail(api_client, media_studio, task_id)
    assert detail["asr"]["status"] == "CANCELLED"
    # 取消即刻作废临时链接，不留给供应商继续回源。
    assert api_client.get(f"/api/v1/public/media/{token}").status_code == 403
    assert api_client.get(f"/api/v1/tasks/{task_id}/media-url", headers=media_studio["owner"]).status_code == 409

    # 取消后继续轮询不应把任务拉回 RUNNING。
    drain_asr(api_client, media_studio, task_id)
    assert task_detail(api_client, media_studio, task_id)["status"] == "CANCELLED"


def test_provider_failure_marks_task_failed_with_reason(
    api_client, media_env, media_studio, mock_asr
) -> None:
    mock_asr.script(pending_polls=1, fail_with="引擎内部错误：任务被丢弃")
    _source_id, version_id = _ready_recording(api_client, media_studio)
    submitted = submit_asr(api_client, media_studio, version_id)
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)

    detail = drain_asr(api_client, media_studio, task_id)
    assert detail["status"] == "FAILED"
    assert detail["error_code"] == "ASR_TASK_FAILED"
    assert "引擎内部错误" in detail["error_message"]
    # 失败也要留下作业记录，方便区分「没提交」和「提交了但引擎失败」。
    assert detail["asr"]["status"] == "FAILED"
    assert detail["asr"]["error_code"] == "ASR_TASK_FAILED"

    # 失败的任务不能重发临时链接。
    assert api_client.get(f"/api/v1/tasks/{task_id}/media-url", headers=media_studio["owner"]).status_code == 409


def test_polling_gives_up_after_max_polls(api_client, media_env, media_studio, mock_asr, monkeypatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "asr_max_polls", 1, raising=False)
    mock_asr.script(pending_polls=99)
    _source_id, version_id = _ready_recording(api_client, media_studio)
    submitted = submit_asr(api_client, media_studio, version_id)
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)

    detail = drain_asr(api_client, media_studio, task_id)
    assert detail["status"] == "FAILED"
    assert detail["error_code"] == "ASR_TIMEOUT"
    assert detail["asr"]["status"] == "FAILED"


def test_retry_resubmits_a_failed_task(api_client, media_env, media_studio, mock_asr) -> None:
    from app.integrations.asr import MockAsrProvider

    mock_asr.script(pending_polls=1, fail_with="临时不可用")
    _source_id, version_id = _ready_recording(api_client, media_studio)
    submitted = submit_asr(api_client, media_studio, version_id)
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)
    assert drain_asr(api_client, media_studio, task_id)["status"] == "FAILED"

    # 换回正常适配器后再重试，模拟「供应商恢复」。
    mock_asr.replace(MockAsrProvider())
    retried = api_client.post(f"/api/v1/tasks/{task_id}/asr/retry", headers=media_studio["owner"])
    assert retried.status_code == 202, retried.text
    assert retried.json()["asr_status"] == "SUBMITTED"

    detail = drain_asr(api_client, media_studio, task_id)
    assert detail["status"] == "SUCCEEDED", detail
    assert detail["asr"]["transcript_id"]


def test_retry_is_refused_while_job_is_running(api_client, media_env, media_studio, mock_asr) -> None:
    _source_id, version_id = _ready_recording(api_client, media_studio)
    submitted = submit_asr(api_client, media_studio, version_id)
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)

    response = api_client.post(f"/api/v1/tasks/{task_id}/asr/retry", headers=media_studio["owner"])
    assert response.status_code == 409
    assert response.json()["detail"]["error_code"] == "ASR_RETRY_INVALID"


def test_retry_rejects_non_asr_tasks(api_client, media_env, media_studio, mock_asr) -> None:
    response = api_client.post("/api/v1/tasks/task_not_exist/asr/retry", headers=media_studio["owner"])
    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# 数据隔离
# --------------------------------------------------------------------------- #


def test_transcripts_are_not_visible_across_projects(
    api_client, media_env, media_studio, other_user, mock_asr
) -> None:
    _task_id, raw_id, _detail = _transcript_after_asr(api_client, media_studio)
    assert api_client.get(f"/api/v1/transcripts/{raw_id}", headers=other_user).status_code in {403, 404}
    assert (
        api_client.get(f"/api/v1/transcripts/{raw_id}/export", headers=other_user).status_code
        in {403, 404}
    )
    assert (
        api_client.post(f"/api/v1/transcripts/{raw_id}/approve", json={"status": "APPROVED"}, headers=other_user).status_code
        in {403, 404}
    )
    assert (
        api_client.get(
            f"/api/v1/projects/{media_studio['project_id']}/transcripts/search",
            params={"q": "父亲"},
            headers=other_user,
        ).status_code
        == 404
    )


def test_deleted_source_hides_its_transcripts(api_client, media_env, media_studio, mock_asr) -> None:
    source_id, version_id = _ready_recording(api_client, media_studio)
    submitted = submit_asr(api_client, media_studio, version_id)
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)
    raw_id = drain_asr(api_client, media_studio, task_id)["asr"]["transcript_id"]
    assert raw_id

    removed = api_client.delete(
        f"/api/v1/projects/{media_studio['project_id']}/sources/{source_id}",
        headers=media_studio["owner"],
    )
    assert removed.status_code == 204, removed.text
    response = api_client.get(f"/api/v1/transcripts/{raw_id}", headers=media_studio["owner"])
    assert response.status_code == 404
    assert response.json()["detail"]["error_code"] == "SOURCE_DELETED"
