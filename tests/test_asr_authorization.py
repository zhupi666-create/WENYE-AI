"""阶段三：三条独立授权、预算闸门与费用保护。

这一组用例回答的是「什么情况下**不允许**把资料送出去」——比「能识别」更重要：

1. ``allow_cloud``（出域识别）、``allow_llm``（送模型）、``allow_display``（播放）
   是三条互不推导的同意，任何一条被撤回都必须立刻生效；
2. 额度未核定（``MONTHLY_MINUTE_CAP=0``）时拒绝真实提交，不先跑再算钱；
3. 免费额度耗尽且后付费关闭时停住，绝不自动转为付费；
4. 真实供应商缺少公网回源地址时拒绝提交，不留下永远下不完的任务；
5. 缺密钥/欠费类错误要归一到可读的 ``error_code``，而不是把 SDK 异常直接抛给前端。
"""

from __future__ import annotations

import math

import pytest

from app.core.config import settings
from app.core.db_models import AsrJob
from app.core.database import SessionLocal
from app.integrations.asr import AsrResult, MockAsrProvider, normalize_result, set_provider_override
from app.modules.transcription import asr_tasks, service as transcript_service
from app.modules.s0_shared.materials import PURPOSE_CLOUD, PURPOSE_DISPLAY, PURPOSE_LLM
from tests.media_fixtures import (
    drain_asr,
    grant_policy,
    open_audio,
    submit_asr,
    wait_asr_submitted,
)


def _recording(client, studio, *, cloud: bool = False, llm: bool = False, seconds: float = 1.0):
    source_id, version_id = open_audio(client, studio, seconds=seconds)
    assert grant_policy(client, studio, source_id, cloud=cloud, llm=llm).status_code == 200
    return source_id, version_id


def _completed_transcript(client, studio) -> tuple[str, str]:
    """跑完一次识别（已授权出域），返回 ``(source_id, transcript_id)``。"""

    source_id, version_id = _recording(client, studio, cloud=True)
    submitted = submit_asr(client, studio, version_id)
    assert submitted.status_code == 202, submitted.text
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(client, studio, task_id)
    detail = drain_asr(client, studio, task_id)
    assert detail["status"] == "SUCCEEDED", detail
    return source_id, detail["asr"]["transcript_id"]


# --------------------------------------------------------------------------- #
# 出域识别授权
# --------------------------------------------------------------------------- #


def test_submission_is_refused_without_cloud_authorization(
    api_client, media_env, media_studio, mock_asr
) -> None:
    """没授权出域就点「识别」，必须在入队前就拒绝。"""

    source_id, version_id = open_audio(api_client, media_studio)
    # 默认策略是「拒绝」：没有策略记录时不出域。
    response = submit_asr(api_client, media_studio, version_id)
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["error_code"] == "ASR_CLOUD_NOT_AUTHORIZED"

    # 明确撤回同意，仍然拒绝。
    assert grant_policy(api_client, media_studio, source_id, cloud=False, consent="denied").status_code == 200
    again = submit_asr(api_client, media_studio, version_id)
    assert again.status_code == 403
    assert again.json()["detail"]["error_code"] == "ASR_CLOUD_NOT_AUTHORIZED"


def test_revoking_cloud_authorization_blocks_inflight_submit(
    api_client, media_env, media_studio, mock_asr
) -> None:
    """授权在「已入队但还没提交」的窗口期内被撤回，任务必须失败而不是照旧出域。"""

    source_id, version_id = _recording(api_client, media_studio, cloud=True)
    submitted = submit_asr(api_client, media_studio, version_id)
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)

    # 撤权后重试路径会重新走一遍授权校验，这里直接用服务层验证闸门仍在生效。
    grant_policy(api_client, media_studio, source_id, cloud=False)
    from app.core.database import SessionLocal
    from app.modules.transcription.asr_tasks import AsrTaskError, submit

    with SessionLocal() as db:
        from app.core.db_models import Task

        task = db.get(Task, task_id)
        with pytest.raises(AsrTaskError) as excinfo:
            submit(db, task)
    assert excinfo.value.code == "ASR_CLOUD_NOT_AUTHORIZED"


def test_llm_authorization_is_independent_of_cloud(
    api_client, media_env, media_studio, mock_asr
) -> None:
    """「允许云端识别」不等于「允许把文本发给大模型」。"""

    _source_id, transcript_id = _completed_transcript(api_client, media_studio)

    from app.core.database import SessionLocal
    from app.core.db_models import Transcript

    with SessionLocal() as db:
        transcript = db.get(Transcript, transcript_id)
        with pytest.raises(transcript_service.TranscriptError) as excinfo:
            transcript_service.assert_transcript_llm_allowed(db, transcript)
    assert excinfo.value.code == "TRANSCRIPT_LLM_NOT_AUTHORIZED"
    assert excinfo.value.status_code == 403


def test_llm_gate_opens_only_after_explicit_grant(api_client, media_env, media_studio, mock_asr) -> None:
    source_id, transcript_id = _completed_transcript(api_client, media_studio)
    assert grant_policy(api_client, media_studio, source_id, cloud=True, llm=True).status_code == 200

    from app.core.database import SessionLocal
    from app.core.db_models import Transcript

    with SessionLocal() as db:
        transcript = db.get(Transcript, transcript_id)
        allowed = transcript_service.assert_transcript_llm_allowed(db, transcript)
    assert allowed["policy"]["allow_llm"] is True
    assert allowed["char_count"] > 0
    assert "父亲" in allowed["text"]
    # 文本里带说话人显示名，而不是裸编号——下游模型不应看到「0:」这种标记。
    assert "说话人 1：" in allowed["text"]


def test_llm_gate_closes_again_after_revocation(api_client, media_env, media_studio, mock_asr) -> None:
    """已经转写成功不等于永久可用：撤权后必须立刻停止向模型发送。"""

    source_id, transcript_id = _completed_transcript(api_client, media_studio)
    grant_policy(api_client, media_studio, source_id, cloud=True, llm=True)

    from app.core.database import SessionLocal
    from app.core.db_models import Transcript

    with SessionLocal() as db:
        transcript = db.get(Transcript, transcript_id)
        assert transcript_service.assert_transcript_llm_allowed(db, transcript)["char_count"] > 0

    grant_policy(api_client, media_studio, source_id, cloud=True, llm=False)
    with SessionLocal() as db:
        transcript = db.get(Transcript, transcript_id)
        with pytest.raises(transcript_service.TranscriptError) as excinfo:
            transcript_service.assert_transcript_llm_allowed(db, transcript)
    assert excinfo.value.code == "TRANSCRIPT_LLM_NOT_AUTHORIZED"


def test_llm_gate_rejects_deleted_source(api_client, media_env, media_studio, mock_asr) -> None:
    source_id, transcript_id = _completed_transcript(api_client, media_studio)
    assert api_client.delete(
        f"/api/v1/projects/{media_studio['project_id']}/sources/{source_id}",
        headers=media_studio["owner"],
    ).status_code == 204

    from app.core.database import SessionLocal
    from app.core.db_models import Transcript

    with SessionLocal() as db:
        transcript = db.get(Transcript, transcript_id)
        with pytest.raises(transcript_service.TranscriptError) as excinfo:
            transcript_service.assert_transcript_llm_allowed(db, transcript)
    assert excinfo.value.code == "TRANSCRIPT_SOURCE_GONE"


def test_display_authorization_is_independent(api_client, media_env, media_studio, mock_asr) -> None:
    source_id, version_id = _recording(api_client, media_studio, cloud=True, llm=True)
    url = f"/api/v1/source-versions/{version_id}/media"
    assert api_client.get(url, headers=media_studio["owner"]).status_code == 200

    # 只撤展示，识别与模型授权不受影响。
    grant_policy(api_client, media_studio, source_id, cloud=True, llm=True, display=False)
    blocked = api_client.get(url, headers=media_studio["owner"])
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["error_code"] == "MEDIA_DISPLAY_DENIED"


# --------------------------------------------------------------------------- #
# 预算与费用保护
# --------------------------------------------------------------------------- #


def test_uncapped_budget_blocks_real_submission(
    api_client, media_env, media_studio, mock_asr, monkeypatch
) -> None:
    """``MONTHLY_MINUTE_CAP=0`` 表示「还没核定」，不是「无限额」。"""

    monkeypatch.setattr(settings, "tencent_asr_monthly_minute_cap", 0, raising=False)
    _source_id, version_id = _recording(api_client, media_studio, cloud=True)
    response = submit_asr(api_client, media_studio, version_id)
    assert response.status_code == 409, response.text
    body = response.json()["detail"]
    assert body["error_code"] == "ASR_BUDGET_NOT_CONFIGURED"
    assert body["budget"]["monthly_minute_cap"] == 0
    assert body["budget"]["within_budget"] is False


def test_quota_endpoint_reports_budget_and_asr_switch(api_client, media_env, media_studio) -> None:
    response = api_client.get(
        f"/api/v1/projects/{media_studio['project_id']}/media/quota", headers=media_studio["owner"]
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["asr_budget"]["within_budget"] is True
    assert body["asr"]["provider"] == "mock"
    assert body["asr"]["free_tier_only"] is True
    assert body["asr"]["allow_postpaid"] is False
    assert body["asr"]["public_base_configured"] is False


def test_free_tier_exhaustion_does_not_fall_through_to_postpaid(
    api_client, media_env, media_studio, mock_asr, monkeypatch
) -> None:
    """额度用完就停住。宁可让用户看到「额度不足」，也不静默产生账单。

    月度台账是**全部署共用**的一个数（腾讯云按账号计费，不是按用户），同一轮
    测试里前面的用例已经占用了一些分钟，所以额度要按「当前已用」推算，而不是
    写死一个绝对值。
    """

    from app.core.database import SessionLocal

    with SessionLocal() as db:
        used = asr_tasks.monthly_used_minutes(db)
    # 每份 65 秒录音按 2 分钟计费：额度只留 2 分钟余量，第二份必然不够。
    cap = max(2, math.ceil(used + 2))
    monkeypatch.setattr(settings, "tencent_asr_monthly_minute_cap", cap, raising=False)
    monkeypatch.setattr(settings, "tencent_asr_free_tier_only", True, raising=False)
    monkeypatch.setattr(settings, "tencent_asr_allow_postpaid", False, raising=False)

    _source_a, version_a = _recording(api_client, media_studio, cloud=True, seconds=65)
    first = submit_asr(api_client, media_studio, version_a)
    assert first.status_code == 202, first.text
    task_id = first.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)
    # 先让第一份跑完：媒体任务每用户只允许 1 个在跑，否则第二份会被并发闸门拦下，
    # 就测不到「额度不足」这条路径了。
    assert drain_asr(api_client, media_studio, task_id)["status"] == "SUCCEEDED"

    # 台账已计入本月，第二份 65 秒录音必然超出剩余额度。换一份录音是因为同一
    # 份资料的相同请求是幂等的（会命中原任务），这里要测的是「新的提交」。
    _source_b, version_b = _recording(api_client, media_studio, cloud=True, seconds=65)
    second = submit_asr(api_client, media_studio, version_b)
    assert second.status_code == 409, second.text
    body = second.json()["detail"]
    assert body["error_code"] == "ASR_FREE_TIER_EXHAUSTED"
    assert body["budget"]["allow_postpaid"] is False
    assert body["budget"]["estimated_minutes"] == 2


def test_budget_snapshot_counts_failed_jobs(api_client, media_env, media_studio, mock_asr) -> None:
    """失败任务也计入台账：供应商可能已经计费，本地宁可高估。"""

    from app.core.database import SessionLocal
    from app.core.db_models import Task

    mock_asr.script(pending_polls=1, fail_with="引擎失败但仍计费")
    _source_id, version_id = _recording(api_client, media_studio, cloud=True)
    submitted = submit_asr(api_client, media_studio, version_id)
    task_id = submitted.json()["task_id"]
    wait_asr_submitted(api_client, media_studio, task_id)
    detail = drain_asr(api_client, media_studio, task_id)
    assert detail["status"] == "FAILED"

    with SessionLocal() as db:
        task = db.get(Task, task_id)
        used = asr_tasks.monthly_used_minutes(db)
        snapshot = asr_tasks.budget_snapshot(db, duration_ms=60_000)
    assert used > 0
    assert snapshot["used_minutes"] == used
    assert task.error_code == "ASR_TASK_FAILED"


def test_media_longer_than_limit_is_refused(api_client, media_env, media_studio, mock_asr, monkeypatch) -> None:
    monkeypatch.setattr(settings, "media_max_duration_seconds", 1, raising=False)
    # 3 秒录音、1 秒上限：入队后由执行边界拦下，任务落到 FAILED 且原因可读。
    _source_id, version_id = _recording(api_client, media_studio, cloud=True, seconds=3)
    response = submit_asr(api_client, media_studio, version_id)
    assert response.status_code == 202, response.text
    detail = wait_asr_submitted(api_client, media_studio, response.json()["task_id"])
    assert detail["status"] == "FAILED", detail
    assert detail["error_code"] == "ASR_TOO_LONG"


# --------------------------------------------------------------------------- #
# 真实供应商前置条件
# --------------------------------------------------------------------------- #


def test_real_provider_without_public_base_is_refused(
    api_client, media_env, media_studio, monkeypatch
) -> None:
    """真实腾讯云回源需要 HTTPS 公网地址；没配就拒绝，别建一个永远下不完的任务。

    刻意不用 ``mock_asr``：这一条要验证的正是真实适配器分支。密钥是假的，但把
    直传上限压到 1 字节，音频必然走回源路径，于是「先查公网地址、再调供应商」
    的顺序保证不会真的发出请求——用例因此不依赖网络。
    """

    monkeypatch.setattr(settings, "asr_provider", "tencent", raising=False)
    monkeypatch.setattr(settings, "asr_enabled", True, raising=False)
    monkeypatch.setattr(settings, "asr_inline_max_bytes", 1, raising=False)
    monkeypatch.setattr(settings, "asr_public_base_url", "", raising=False)
    monkeypatch.setattr(settings, "tencent_secret_id", "AKIDphase3-fake", raising=False)
    monkeypatch.setattr(settings, "tencent_secret_key", "phase3-fake-key", raising=False)

    _source_id, version_id = _recording(api_client, media_studio, cloud=True)
    response = submit_asr(api_client, media_studio, version_id)
    assert response.status_code == 202, response.text

    detail = wait_asr_submitted(api_client, media_studio, response.json()["task_id"])
    assert detail["status"] == "FAILED", detail
    assert detail["error_code"] == "ASR_PUBLIC_BASE_MISSING"
    assert "公网回源" in (detail["error_message"] or "")


def test_asr_disabled_switch_is_reported(api_client, media_env, media_studio, monkeypatch) -> None:
    monkeypatch.setattr(settings, "asr_provider", "tencent", raising=False)
    monkeypatch.setattr(settings, "asr_enabled", False, raising=False)
    _source_id, version_id = _recording(api_client, media_studio, cloud=True)
    response = submit_asr(api_client, media_studio, version_id)
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["error_code"] == "ASR_NOT_CONFIGURED"


def test_estimate_reports_every_gate_before_submitting(api_client, media_env, media_studio) -> None:
    """前端点「识别」前的预检必须把授权、额度、引擎一次说清。"""

    from app.core.database import SessionLocal

    source_id, version_id = open_audio(api_client, media_studio)
    with SessionLocal() as db:
        info = asr_tasks.estimate(db, source_version_id=version_id)
    assert info["supported"] is True
    assert info["allow_cloud"] is False
    assert info["allow_llm"] is False
    assert info["consent_status"] == "unknown"
    assert info["engine"] == settings.tencent_asr_engine
    assert info["budget"]["within_budget"] is True
    assert info["public_base_configured"] is False

    grant_policy(api_client, media_studio, source_id, cloud=True)
    with SessionLocal() as db:
        info = asr_tasks.estimate(db, source_version_id=version_id)
    assert info["allow_cloud"] is True
    assert info["consent_status"] == "granted"


def test_document_cannot_be_transcribed(api_client, media_env, media_studio) -> None:
    response = api_client.post(
        f"/api/v1/projects/{media_studio['project_id']}/sources/text",
        json={"title": "访谈笔记", "text": "这是一段文字材料。", "source_type": "interview"},
        headers=media_studio["owner"],
    )
    assert response.status_code == 201, response.text
    version_id = response.json()["source_version_id"]
    submit = submit_asr(api_client, media_studio, version_id)
    assert submit.status_code == 415
    assert submit.json()["detail"]["error_code"] == "ASR_UNSUPPORTED_MEDIA"


# --------------------------------------------------------------------------- #
# 适配器契约
# --------------------------------------------------------------------------- #


def test_normalize_result_keeps_timeline_and_speakers() -> None:
    payload = {
        "Response": {
            "Data": {
                "TaskId": 1234567,
                "Status": 2,
                "StatusStr": "success",
                "ResultDetail": [
                    {
                        "FinalSentence": "我十几岁就跟着父亲学。",
                        "StartMs": 4300,
                        "EndMs": 12800,
                        "SpeakerId": 1,
                        "Words": [
                            {"Word": "十几岁", "StartMs": 4300, "EndMs": 5100},
                        ],
                    }
                ],
            }
        }
    }
    result = normalize_result(payload)
    assert result.status == "success"
    assert result.provider_task_id == "1234567"
    assert result.segments[0].speaker_label == "1"
    assert result.segments[0].start_ms == 4300
    assert result.segments[0].words[0]["word"] == "十几岁"
    assert result.duration_ms == 12800


def test_normalize_result_marks_provider_error_as_failure() -> None:
    result = normalize_result(
        {"Response": {"Error": {"Code": "AuthFailure.SecretIdNotFound", "Message": "密钥不存在"}}}
    )
    assert result.status == "failed"
    assert result.error_code == "AuthFailure.SecretIdNotFound"
    assert "密钥" in result.error_message


def test_normalize_result_does_not_invent_a_timeline() -> None:
    """只有整段文本、没有句级明细时，不要把整段伪装成一条带时间轴的句子。"""

    result = normalize_result(
        {"Response": {"Data": {"TaskId": "t1", "StatusStr": "success", "Result": "整段文本"}}}
    )
    assert result.status == "success"
    assert result.segments[0].start_ms == 0
    assert result.segments[0].end_ms == 0
    assert result.duration_ms is None


def test_normalize_result_treats_empty_success_as_failure() -> None:
    result = normalize_result({"Response": {"Data": {"TaskId": "t1", "StatusStr": "success"}}})
    assert result.status == "failed"
    assert result.error_code == "ASR_RESULT_EMPTY"


def test_mock_provider_satisfies_the_protocol() -> None:
    provider = MockAsrProvider(pending_polls=1)
    task_ref = provider.submit_task(media_url="mock://x", engine="16k_zh")
    first = provider.describe_task(task_ref)
    second = provider.describe_task(task_ref)
    assert first.status == "processing"
    assert second.status == "success"
    assert provider.submitted[0]["media_url"] == "mock://x"
    assert second.segments


def test_never_finishing_provider_stays_processing() -> None:
    provider = MockAsrProvider(never_finish=True)
    task_ref = provider.submit_task(media_url="mock://x", engine="16k_zh")
    for _ in range(5):
        assert provider.describe_task(task_ref).status == "processing"


def test_provider_override_is_scoped_to_the_fixture(mock_asr) -> None:
    """模拟适配器只在用例内生效，跑完必须把真实工厂还回去。"""

    from app.integrations.asr import get_provider

    assert get_provider().name == "mock"
    assert isinstance(get_provider(), MockAsrProvider)
    assert isinstance(AsrResult(status="processing"), AsrResult)


# --------------------------------------------------------------------------- #
# 并发闸门：等结果的识别任务不该堵住本机转码
# --------------------------------------------------------------------------- #


def _hold_task(owner_user_id: str, project_id: str, suffix: str, task_type: str, status: str = "RUNNING") -> str:
    """直接在库里放一条「正在进行」的任务，用来占住对应闸门。"""

    from app.core.database import SessionLocal
    from app.core.db_models import Task

    task_id = f"task_hold_{task_type}_{suffix}"
    with SessionLocal() as db:
        db.add(
            Task(
                task_id=task_id,
                owner_user_id=owner_user_id,
                project_id=project_id,
                task_type=task_type,
                input_versions=[],
                request_payload={},
                idempotency_key=f"hold:{task_type}:{suffix}",
                status=status,
                progress=10,
                phase="waiting_provider" if task_type == "asr_transcription" else "probing",
                attempt_count=1,
                trace_id=f"trace_hold_{suffix}",
            )
        )
        db.commit()
    return task_id


def test_waiting_asr_task_does_not_block_local_probe(
    api_client, media_env, media_studio, monkeypatch
) -> None:
    """识别任务在等供应商时只占一个 HTTP 长轮询，不该把 ffmpeg 闸门也占住。

    否则一条 20 分钟的录音会让整个项目组在这 20 分钟里连缩略图都生成不了。
    """

    from tests.media_fixtures import upload_media, wav_bytes

    monkeypatch.setattr(settings, "media_concurrent_tasks", 1, raising=False)
    _hold_task(media_studio["owner"]["X-User-Id"], media_studio["project_id"], "blk1", "asr_transcription")

    response = upload_media(api_client, media_studio, name="闸门检查.wav", data=wav_bytes(0.3), mime="audio/wav")
    assert response.status_code == 201, response.text
    # 资料入库并正常起探测任务：说明识别任务没有占用转码闸门。
    assert response.json()["task_id"]


def _active_asr_tasks() -> int:
    """当前库里正在跑的识别任务数（测试库是共享的，额度要按实际占用推算）。"""

    from sqlalchemy import func, select

    from app.core.database import SessionLocal
    from app.core.db_models import Task

    with SessionLocal() as db:
        return int(
            db.scalar(
                select(func.count(Task.task_id)).where(
                    Task.status.in_(["QUEUED", "RUNNING"]), Task.task_type == "asr_transcription"
                )
            )
            or 0
        )


def test_local_probe_does_not_block_asr_submission(
    api_client, media_env, media_studio, mock_asr, monkeypatch
) -> None:
    """反向同理：正在转码的资料不该让识别提交排队（两者等的不是同一种资源）。"""

    from tests.media_fixtures import grant_policy, open_audio, submit_asr

    monkeypatch.setattr(settings, "asr_concurrent_tasks", _active_asr_tasks() + 1, raising=False)
    source_id, version_id = open_audio(api_client, media_studio)
    grant_policy(api_client, media_studio, source_id, cloud=True)
    _hold_task(media_studio["owner"]["X-User-Id"], media_studio["project_id"], "blk2", "media_probe")

    response = submit_asr(api_client, media_studio, version_id)
    assert response.status_code == 202, response.text
    assert response.json()["task_id"]


def test_asr_concurrency_itself_is_still_bounded(api_client, media_env, media_studio, mock_asr, monkeypatch) -> None:
    """拆成两档不等于放开：识别并发仍有上限，占满后照样 429。"""

    from tests.media_fixtures import grant_policy, open_audio, submit_asr

    active = _active_asr_tasks()
    monkeypatch.setattr(settings, "asr_concurrent_tasks", max(1, active), raising=False)
    source_id, version_id = open_audio(api_client, media_studio)
    grant_policy(api_client, media_studio, source_id, cloud=True)

    response = submit_asr(api_client, media_studio, version_id)
    if active >= 1:
        assert response.status_code == 429, response.text
        assert "识别" in response.json()["detail"]
    else:
        # 没有别的任务占位时，1 个额度能让第一份通过——上限是「1 而不是 0」。
        assert response.status_code == 202, response.text


# --------------------------------------------------------------------------- #
# 直传 / 回源双路径：小音频不该被迫要求公网回源
# --------------------------------------------------------------------------- #


class _FakeTencentProvider(MockAsrProvider):
    """装成真实供应商，用来观察编排层选了哪条提交路径。"""

    name = "tencent"


def _patch_provider(monkeypatch, provider: _FakeTencentProvider) -> _FakeTencentProvider:
    from app.modules.transcription import asr_tasks

    monkeypatch.setattr(asr_tasks, "get_provider", lambda: provider)
    return provider


def _job_of(task_id: str, *, timeout: float = 8.0):
    """等作业落库：提交发生在工作线程里，返回 202 时作业可能还没写进去。"""

    import time

    from app.core.database import SessionLocal
    from app.modules.transcription import asr_tasks

    deadline = time.time() + timeout
    while time.time() < deadline:
        with SessionLocal() as db:
            job = asr_tasks.latest_job(db, task_id)
            if job is not None:
                db.expunge(job)
                return job
        time.sleep(0.1)
    return None


def test_small_audio_goes_inline_without_public_base(
    api_client, media_env, media_studio, monkeypatch
) -> None:
    """≤5 MB 的录音用 SourceType=1 直传：没有公网地址也能跑真实识别。"""

    monkeypatch.setattr(settings, "asr_inline_max_bytes", 5 * 1024 * 1024, raising=False)
    monkeypatch.setattr(settings, "asr_public_base_url", "", raising=False)
    provider = _patch_provider(monkeypatch, _FakeTencentProvider())

    source_id, version_id = _recording(api_client, media_studio, cloud=True)
    response = submit_asr(api_client, media_studio, version_id)
    assert response.status_code == 202, response.text
    task_id = response.json()["task_id"]

    job = _job_of(task_id)
    assert job is not None
    assert job.request_payload["submit_mode"] == "inline"
    assert job.request_payload["inline_bytes"] > 0
    # 直传不签发回源凭据，库里不该留下一个可复用的下载 token。
    assert job.token_jti is None
    assert provider.submitted[0]["submit_mode"] == "inline"
    assert provider.submitted[0]["media_bytes"] > 0

    # 没有回源链接，就不该能「补发」一个出来。
    refreshed = api_client.get(f"/api/v1/tasks/{task_id}/media-url", headers=media_studio["owner"])
    assert refreshed.status_code == 409
    assert refreshed.json()["detail"]["error_code"] == "ASR_INLINE_NO_URL"


def test_large_audio_requires_public_base(
    api_client, media_env, media_studio, monkeypatch
) -> None:
    """超过直传上限又没有公网地址：明确失败，不建一个永远传不完的任务。"""

    monkeypatch.setattr(settings, "asr_inline_max_bytes", 1024, raising=False)
    monkeypatch.setattr(settings, "asr_public_base_url", "", raising=False)
    _patch_provider(monkeypatch, _FakeTencentProvider())

    _source_id, version_id = _recording(api_client, media_studio, cloud=True)
    response = submit_asr(api_client, media_studio, version_id)
    assert response.status_code == 202, response.text
    detail = wait_asr_submitted(api_client, media_studio, response.json()["task_id"])
    assert detail["status"] == "FAILED"
    assert detail["error_code"] == "ASR_PUBLIC_BASE_MISSING"


def test_large_audio_uses_signed_url_when_base_configured(
    api_client, media_env, media_studio, monkeypatch
) -> None:
    """有公网地址时，大文件走回源：签发短时链接，仍不留永久公开地址。"""

    monkeypatch.setattr(settings, "asr_inline_max_bytes", 1024, raising=False)
    monkeypatch.setattr(settings, "asr_public_base_url", "https://field.example.org", raising=False)
    provider = _patch_provider(monkeypatch, _FakeTencentProvider())

    _source_id, version_id = _recording(api_client, media_studio, cloud=True)
    response = submit_asr(api_client, media_studio, version_id)
    assert response.status_code == 202, response.text
    task_id = response.json()["task_id"]

    job = _job_of(task_id)
    assert job is not None
    assert job.request_payload["submit_mode"] == "url"
    assert job.token_jti
    sent_url = provider.submitted[0]["media_url"]
    assert sent_url.startswith("https://field.example.org/api/v1/public/media/")
    # 链接里必须带签名 token，而不是直接暴露存储路径。
    assert "/storage/" not in sent_url and "projects" not in sent_url
