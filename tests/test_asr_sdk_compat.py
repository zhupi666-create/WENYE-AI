"""阶段三：TC3-HMAC-SHA256 签名固定向量、真实适配器与 SDK 一致性。

签名错了不会报错，只会得到 401——所以这里锁三件事：

1. **固定向量**：一组固定的密钥/时间戳/请求，签名值必须与腾讯云官方算法逐位
   一致。任何人改动派生顺序都会让这条用例立刻失败。
2. **UTC 日期**：凭证范围里的日期取 ``gmtime``，不是本地时间。东八区凌晨的
   时间戳如果用本地日期，签名会与请求头里的 ``X-TC-Timestamp`` 不配套。
3. **错误归一**：欠费、网络、非 JSON、HTTP 4xx 都要变成可分类的 ``error_code``，
   不然前端没法区分「重试有用」和「必须先去充值」。

第 4 组是可选交叉验证：环境里装得上腾讯云精简 SDK 时，直接把同一个待签串
交给官方 ``Sign.sign_tc3`` 比对；装不上就跳过，不影响主回归。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import httpx
import pytest

from app.core.config import settings
from app.integrations.asr import AsrError, normalize_result
from app.integrations.tc3 import ALGORITHM, sign_headers
from app.integrations.tencent_asr import TencentAsrClient, sdk_available

# --------------------------------------------------------------------------- #
# 固定向量（已与官方 SDK 交叉核对）
# --------------------------------------------------------------------------- #

SECRET_ID = "AKIDwenyePhase3TestSecretId"
SECRET_KEY = "wenye-phase3-test-secret-key"
HOST = "asr.tencentcloudapi.com"
FIXED_TS = 1700000000  # 2023-11-14T22:13:20Z，东八区已是 15 日凌晨

FIXED_PAYLOAD = {
    "EngineModelType": "16k_zh",
    "ChannelNum": 1,
    "ResTextFormat": 2,
    "SourceType": 1,
}

# sha256(compact_json(FIXED_PAYLOAD))
EXPECTED_BODY_HASH = "ca012ddafcbffd392894866674f31c26cf51af8a5e2e2af91c79bd523b9db89e"
EXPECTED_CANONICAL_REQUEST = (
    "POST\n"
    "/\n"
    "\n"
    "content-type:application/json; charset=utf-8\n"
    "host:asr.tencentcloudapi.com\n"
    "\n"
    "content-type;host\n"
    f"{EXPECTED_BODY_HASH}"
)
EXPECTED_STRING_TO_SIGN = (
    "TC3-HMAC-SHA256\n"
    "1700000000\n"
    "2023-11-14/asr/tc3_request\n"
    "9cf8910b52a8b2656a3592c91e58785b430d8d741adba3dadd7a9962e83022c9"
)
EXPECTED_SIGNATURE = "00f03092e570ac8c17035fdf75af1f139fe72653c5fe6231636ba9ec4c44b9d8"


def _signed(**overrides):
    params = {
        "secret_id": SECRET_ID,
        "secret_key": SECRET_KEY,
        "service": "asr",
        "host": HOST,
        "action": "CreateRecTask",
        "version": "2019-06-14",
        "region": "ap-guangzhou",
        "payload": FIXED_PAYLOAD,
        "timestamp": FIXED_TS,
    }
    params.update(overrides)
    return sign_headers(**params)


# --------------------------------------------------------------------------- #
# 固定向量
# --------------------------------------------------------------------------- #


def test_fixed_vector_signature_matches_reference() -> None:
    signed = _signed()
    assert signed.signature == EXPECTED_SIGNATURE
    assert signed.canonical_request == EXPECTED_CANONICAL_REQUEST
    assert signed.string_to_sign == EXPECTED_STRING_TO_SIGN


def test_authorization_header_shape() -> None:
    signed = _signed()
    expected = (
        f"{ALGORITHM} Credential={SECRET_ID}/2023-11-14/asr/tc3_request, "
        f"SignedHeaders=content-type;host, Signature={EXPECTED_SIGNATURE}"
    )
    assert signed.headers["Authorization"] == expected
    assert signed.headers["X-TC-Action"] == "CreateRecTask"
    assert signed.headers["X-TC-Version"] == "2019-06-14"
    assert signed.headers["X-TC-Region"] == "ap-guangzhou"
    assert signed.headers["X-TC-Timestamp"] == str(FIXED_TS)
    assert signed.headers["Host"] == HOST


def test_region_header_is_omitted_when_not_configured() -> None:
    signed = _signed(region="")
    assert "X-TC-Region" not in signed.headers
    # 去掉 region 不改变签名：它不在签名头里。
    assert signed.signature == EXPECTED_SIGNATURE


def test_credential_scope_uses_utc_date_not_local_date() -> None:
    """东八区的 15 日 06:13 对应 UTC 的 14 日 22:13，凭证范围必须写 14 日。"""

    signed = _signed()
    assert "2023-11-14/asr/tc3_request" in signed.string_to_sign
    assert "2023-11-15" not in signed.string_to_sign


def test_signature_chain_order_is_not_commutative() -> None:
    """自己按文档重算一遍：日期密钥 → 服务密钥 → 签名密钥 → 签名。

    如果把任何一步换成字符串拼接或调换顺序，得到的值就不同——这里用独立
    实现对照，防止「代码能跑但签名悄悄错了」。
    """

    def hmac_sha256(key: bytes, message: str) -> bytes:
        return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()

    secret_date = hmac_sha256(("TC3" + SECRET_KEY).encode("utf-8"), "2023-11-14")
    secret_service = hmac_sha256(secret_date, "asr")
    secret_signing = hmac_sha256(secret_service, "tc3_request")
    expected = hmac.new(
        secret_signing, EXPECTED_STRING_TO_SIGN.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    assert expected == EXPECTED_SIGNATURE


def test_signing_is_deterministic() -> None:
    assert _signed().signature == _signed().signature


def test_payload_forms_are_canonicalised_consistently() -> None:
    """dict / str / bytes 三种入参必须落到同一段字节上。"""

    compact = json.dumps(FIXED_PAYLOAD, ensure_ascii=False, separators=(",", ":"))
    from_dict = _signed(payload=FIXED_PAYLOAD)
    from_str = _signed(payload=compact)
    from_bytes = _signed(payload=compact.encode("utf-8"))
    assert from_dict.signature == from_str.signature == from_bytes.signature


def test_empty_payload_hashes_the_empty_string() -> None:
    signed = _signed(payload=None)
    assert signed.canonical_request.endswith(hashlib.sha256(b"").hexdigest())


def test_different_payload_changes_the_signature() -> None:
    other = _signed(payload={**FIXED_PAYLOAD, "ChannelNum": 2})
    assert other.signature != EXPECTED_SIGNATURE


def test_missing_credentials_are_rejected_before_signing() -> None:
    with pytest.raises(ValueError):
        sign_headers(
            secret_id="",
            secret_key=SECRET_KEY,
            service="asr",
            host=HOST,
            action="CreateRecTask",
            version="2019-06-14",
            payload=FIXED_PAYLOAD,
            timestamp=FIXED_TS,
        )


def test_signed_request_serialises_for_audit() -> None:
    payload = _signed().as_dict()
    assert payload["signature"] == EXPECTED_SIGNATURE
    assert payload["timestamp"] == FIXED_TS
    # 审计记录里只出现请求结构与签名，不应出现 secret_key。
    assert SECRET_KEY not in json.dumps(payload, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# 与官方 SDK 的一致性（装不上就跳过）
# --------------------------------------------------------------------------- #


def test_signature_matches_official_sdk_when_available() -> None:
    sign_cls = pytest.importorskip("tencentcloud.common.sign").Sign
    official = sign_cls.sign_tc3(SECRET_KEY, "2023-11-14", "asr", EXPECTED_STRING_TO_SIGN)
    assert official == EXPECTED_SIGNATURE


def test_sdk_availability_probe_returns_boolean() -> None:
    assert isinstance(sdk_available(), bool)


# --------------------------------------------------------------------------- #
# 真实适配器
# --------------------------------------------------------------------------- #


def test_client_refuses_to_build_without_keys(monkeypatch) -> None:
    monkeypatch.setattr(settings, "tencent_secret_id", "", raising=False)
    monkeypatch.setattr(settings, "tencent_secret_key", "", raising=False)
    with pytest.raises(AsrError) as excinfo:
        TencentAsrClient()
    assert excinfo.value.code == "ASR_NOT_CONFIGURED"


def test_client_requires_a_media_url() -> None:
    client = TencentAsrClient(secret_id="id", secret_key="key")
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_url="", engine="16k_zh")
    assert excinfo.value.code == "ASR_MEDIA_SOURCE_MISSING"


def test_submit_payload_uses_only_the_needed_options(monkeypatch) -> None:
    """ResTextFormat=2 拿词级时间戳；增值项一律不开，避免额外计费。"""

    captured: dict[str, object] = {}
    client = TencentAsrClient(secret_id="id", secret_key="key")

    def fake_call(action: str, payload: dict) -> dict:
        captured["action"] = action
        captured["payload"] = payload
        return {"TaskId": 1234567890}

    monkeypatch.setattr(client, "_call", fake_call)
    task_id = client.submit_task(
        media_url="https://example.com/api/v1/public/media/token.sig",
        engine="16k_zh",
        speaker_diarization=True,
    )

    assert task_id == "1234567890"
    assert captured["action"] == "CreateRecTask"
    payload = captured["payload"]
    assert payload["ResTextFormat"] == 2
    # 回源模式：SourceType=0 才表示「语音 URL」。
    assert payload["SourceType"] == 0
    assert payload["ChannelNum"] == 1
    assert payload["SpeakerDiarization"] == 1
    assert payload["Url"].startswith("https://")
    assert "Data" not in payload
    assert "CallbackUrl" not in payload
    # 不接受任何本地路径：传给云端必须是可回源的 URL。
    assert "storage" not in payload["Url"]


def test_submit_inline_mode_sends_base64_without_url(monkeypatch) -> None:
    """小音频走直传：SourceType=1 + Data，不含 Url，本地无需公网回源。"""

    captured: dict[str, object] = {}
    client = TencentAsrClient(secret_id="id", secret_key="key")

    def fake_call(action: str, payload: dict) -> dict:
        captured["payload"] = payload
        return {"TaskId": 998877}

    monkeypatch.setattr(client, "_call", fake_call)
    audio = b"RIFF" + b"\x00" * 4000
    task_id = client.submit_task(media_data=audio, engine="16k_zh")

    payload = captured["payload"]
    assert task_id == "998877"
    assert payload["SourceType"] == 1
    assert "Url" not in payload
    assert base64.b64decode(payload["Data"]) == audio
    assert client.last_submit_mode == "inline"


def test_submit_inline_rejects_payload_over_limit(monkeypatch) -> None:
    """超过直传上限就明确拒绝，不能悄悄截断音频。"""

    monkeypatch.setattr(settings, "asr_inline_max_bytes", 1024, raising=False)
    client = TencentAsrClient(secret_id="id", secret_key="key")
    monkeypatch.setattr(client, "_call", lambda action, payload: {"TaskId": 1})
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_data=b"\x00" * 2048, engine="16k_zh")
    assert excinfo.value.code == "ASR_INLINE_TOO_LARGE"


def test_submit_reports_missing_task_id(monkeypatch) -> None:
    client = TencentAsrClient(secret_id="id", secret_key="key")
    monkeypatch.setattr(client, "_call", lambda action, payload: {})
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh")
    assert excinfo.value.code == "ASR_SUBMIT_FAILED"


def test_describe_task_normalises_provider_data(monkeypatch) -> None:
    client = TencentAsrClient(secret_id="id", secret_key="key")
    monkeypatch.setattr(
        client,
        "_call",
        lambda action, payload: {
            "TaskId": 42,
            "Status": 2,
            "StatusStr": "success",
            "ResultDetail": [
                {
                    "FinalSentence": "我十几岁就跟着父亲学。",
                    "StartMs": 4300,
                    "EndMs": 12800,
                    "SpeakerId": 1,
                    "Words": [{"Word": "十几岁", "StartMs": 4300, "EndMs": 5100}],
                }
            ],
        },
    )
    result = client.describe_task("42")
    assert result.status == "success"
    assert result.segments[0].speaker_label == "1"
    assert result.segments[0].words[0]["word"] == "十几岁"


def test_describe_task_passes_numeric_task_id_as_int(monkeypatch) -> None:
    captured: dict[str, object] = {}
    client = TencentAsrClient(secret_id="id", secret_key="key")

    def fake_call(action: str, payload: dict) -> dict:
        captured.update({"action": action, "payload": payload})
        return {"TaskId": "42", "StatusStr": "doing"}

    monkeypatch.setattr(client, "_call", fake_call)
    client.describe_task("1234567890")
    assert captured["action"] == "DescribeTaskStatus"
    assert captured["payload"] == {"TaskId": 1234567890}


# --------------------------------------------------------------------------- #
# HTTP 路径的错误归一
# --------------------------------------------------------------------------- #


class _FakeResponse:
    def __init__(self, status_code: int, payload, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text or json.dumps(payload, ensure_ascii=False)

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def _http_client() -> TencentAsrClient:
    client = TencentAsrClient(secret_id="id", secret_key="key")
    client.transport = "http"
    return client


def test_http_path_signs_and_posts(monkeypatch) -> None:
    seen: dict[str, object] = {}
    client = _http_client()

    def fake_post(url, *, content, headers, timeout):
        seen.update({"url": url, "content": content, "headers": headers, "timeout": timeout})
        # CreateRecTask 的真实层级：TaskId 在 Response 顶层，不在 Data 里。
        return _FakeResponse(200, {"Response": {"TaskId": 7, "RequestId": "req-1"}})

    monkeypatch.setattr(httpx, "post", fake_post)
    client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh")

    assert seen["url"] == f"https://{HOST}/"
    assert seen["headers"]["Authorization"].startswith("TC3-HMAC-SHA256 Credential=")
    assert b'"EngineModelType":"16k_zh"' in seen["content"]


def test_billing_error_is_classified(monkeypatch) -> None:
    client = _http_client()
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *a, **k: _FakeResponse(
            200,
            {"Response": {"Error": {"Code": "FailedOperation.InsufficientBalance", "Message": "余额不足"}}},
        ),
    )
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh")
    assert excinfo.value.code == "ASR_BILLING_OVERDUE"
    assert "余额不足" in excinfo.value.message


def test_arrears_error_is_classified(monkeypatch) -> None:
    client = _http_client()
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *a, **k: _FakeResponse(
            200, {"Response": {"Error": {"Code": "FailedOperation.ArrearsError", "Message": "欠费"}}}
        ),
    )
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh")
    assert excinfo.value.code == "ASR_BILLING_OVERDUE"


def test_auth_error_keeps_provider_code(monkeypatch) -> None:
    """密钥错要保留原始 Code，别被归一成含糊的「请求失败」。"""

    client = _http_client()
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *a, **k: _FakeResponse(
            200, {"Response": {"Error": {"Code": "AuthFailure.SecretIdNotFound", "Message": "SecretId 不存在"}}}
        ),
    )
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh")
    assert excinfo.value.code == "AuthFailure.SecretIdNotFound"


def test_http_error_status_is_classified(monkeypatch) -> None:
    client = _http_client()
    monkeypatch.setattr(
        httpx, "post", lambda *a, **k: _FakeResponse(502, None, text="bad gateway")
    )
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh")
    assert excinfo.value.code == "ASR_HTTP_ERROR"


def test_non_json_response_is_classified(monkeypatch) -> None:
    client = _http_client()
    monkeypatch.setattr(
        httpx, "post", lambda *a, **k: _FakeResponse(200, None, text="<html>gateway</html>")
    )
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh")
    assert excinfo.value.code == "ASR_BAD_RESPONSE"


def test_network_failure_is_classified(monkeypatch) -> None:
    client = _http_client()

    def boom(*args, **kwargs):
        raise OSError("connection reset")

    monkeypatch.setattr(httpx, "post", boom)
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh")
    assert excinfo.value.code == "ASR_NETWORK_ERROR"


def test_response_without_response_field_is_classified(monkeypatch) -> None:
    client = _http_client()
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _FakeResponse(200, {"weird": True}))
    with pytest.raises(AsrError) as excinfo:
        client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh")
    assert excinfo.value.code == "ASR_BAD_RESPONSE"


def test_two_response_shapes_are_both_understood(monkeypatch) -> None:
    """CreateRecTask 的 TaskId 在顶层，DescribeTaskStatus 在 Data 里。

    传输层曾经固定取 ``Response.Data``，结果提交永远拿不到 TaskId、报「供应商未
    返回 TaskId」——这条用例把两种真实层级都钉住。
    """

    client = _http_client()
    monkeypatch.setattr(
        httpx, "post", lambda *a, **k: _FakeResponse(200, {"Response": {"TaskId": 4242}})
    )
    assert client.submit_task(media_url="https://example.com/a.wav", engine="16k_zh") == "4242"

    monkeypatch.setattr(
        httpx,
        "post",
        lambda *a, **k: _FakeResponse(
            200,
            {
                "Response": {
                    "Data": {
                        "TaskId": 4242,
                        "Status": 2,
                        "StatusStr": "success",
                        "Result": "[0:0,0.5,0] 第一句话。",
                        "ResultDetail": [
                            {"StartMs": 0, "EndMs": 500, "FinalSentence": "第一句话。", "SpeakerId": 0}
                        ],
                    }
                }
            },
        ),
    )
    result = client.describe_task("4242")
    assert result.status == "success"
    assert result.segments and result.segments[0].text == "第一句话。"


def test_word_offsets_are_absolute_not_zero() -> None:
    """腾讯云的词级时间是句内偏移，必须加上句首时间才是绝对时间。

    直接把 ``OffsetStartMs`` 当绝对时间，会让每个词都跳到 0 毫秒——词级定位
    功能看起来「有数据」，实际完全不可用。
    """

    result = normalize_result(
        {
            "Response": {
                "Data": {
                    "TaskId": 1,
                    "Status": 2,
                    "StatusStr": "success",
                    "ResultDetail": [
                        {
                            "StartMs": 1150,
                            "EndMs": 3000,
                            "FinalSentence": "我接受起领。",
                            "SpeakerId": 0,
                            "Words": [
                                {"Word": "我", "OffsetStartMs": 0, "OffsetEndMs": 350},
                                {"Word": "接受", "OffsetStartMs": 350, "OffsetEndMs": 965},
                            ],
                        }
                    ],
                }
            }
        }
    )
    words = result.segments[0].words
    assert [(w["word"], w["start_ms"], w["end_ms"]) for w in words] == [
        ("我", 1150, 1500),
        ("接受", 1500, 2115),
    ]
