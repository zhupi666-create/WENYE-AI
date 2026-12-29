"""腾讯云 ASR（录音文件识别）真实适配器。

两条实现路径共用同一个类，由运行时是否装得上精简版 SDK 决定：

- **SDK 路径**：``tencentcloud-sdk-python-common`` + ``tencentcloud-sdk-python-asr``
  可导入时使用，签名交给 SDK；
- **HTTP 路径**：否则用 ``httpx`` 直连，签名由 :mod:`app.integrations.tc3` 完成。

两条路径的公开方法一致（``submit_task`` / ``describe_task``），因此上层 Task、
转写版本与前端契约都不需要知道当前是哪一条在跑。密钥只从配置读取，
不会写入数据库、日志或审计记录。
"""

from __future__ import annotations

import base64
import logging
from typing import Any

from app.core.config import settings
from app.integrations.asr import AsrError, AsrResult, normalize_result
from app.integrations.tc3 import sign_headers

logger = logging.getLogger(__name__)

SERVICE = "asr"


def sdk_available() -> bool:
    """精简版 SDK 是否可用（不导入全量包）。"""

    try:
        import tencentcloud.asr.v20190614.asr_client  # noqa: F401
        import tencentcloud.common.credential  # noqa: F401
    except Exception:  # noqa: BLE001 - 缺包或缺子模块都走 HTTP 路径
        return False
    return True


class TencentAsrClient:
    name = "tencent"

    def __init__(
        self,
        *,
        secret_id: str | None = None,
        secret_key: str | None = None,
        region: str | None = None,
        endpoint: str | None = None,
        version: str | None = None,
        timeout_seconds: int | None = None,
    ) -> None:
        self.secret_id = secret_id if secret_id is not None else settings.tencent_secret_id
        self.secret_key = secret_key if secret_key is not None else settings.tencent_secret_key
        self.region = region or settings.tencent_asr_region
        self.endpoint = endpoint or settings.tencent_asr_endpoint
        self.version = version or settings.tencent_asr_version
        self.timeout = timeout_seconds or settings.tencent_asr_request_timeout_seconds
        if not self.secret_id or not self.secret_key:
            raise AsrError("ASR_NOT_CONFIGURED", "腾讯云密钥未配置")
        self.transport = "sdk" if sdk_available() else "http"
        # 最近一次提交走的是直传还是回源，供上层记录证据链。
        self.last_submit_mode = ""

    # ------------------------------------------------------------------ #
    # 公开接口
    # ------------------------------------------------------------------ #

    def submit_task(
        self,
        *,
        media_url: str = "",
        media_data: bytes | None = None,
        engine: str,
        speaker_diarization: bool = True,
        callback_url: str = "",
    ) -> str:
        """提交识别任务。

        两条路径按音频大小自动选择，调用方不需要关心：

        - **直传（SourceType=1）**：音频随请求体 base64 上传，不要求腾讯云能
          访问我们的服务器，因此本地机器也能跑通真实识别；
        - **回源（SourceType=0）**：音频放在短时签名 HTTPS 链接后面，由腾讯云
          自行下载，适合超过直传上限的长录音。

        注意 ``SourceType`` 的语义：``1`` 是「语音数据（post body）」，``0`` 才是
        「语音 URL」。两者配错时服务端要么报缺少数据，要么报缺少地址。
        """

        payload: dict[str, Any] = {
            "EngineModelType": engine,
            "ChannelNum": 1,
            # 2 = 词级时间戳 + 标点；4/5/7 等增值项一律不启用，避免额外计费。
            "ResTextFormat": 2,
            "SpeakerDiarization": 1 if speaker_diarization else 0,
        }

        if media_data:
            limit = int(settings.asr_inline_max_bytes or 0)
            if limit and len(media_data) > limit:
                raise AsrError(
                    "ASR_INLINE_TOO_LARGE",
                    f"音频 {len(media_data) // 1024} KB 超过直传上限 {limit // 1024} KB，请改走公网回源链接",
                )
            payload["SourceType"] = 1
            payload["Data"] = base64.b64encode(media_data).decode("ascii")
            self.last_submit_mode = "inline"
        elif media_url:
            payload["SourceType"] = 0
            payload["Url"] = media_url
            self.last_submit_mode = "url"
        else:
            raise AsrError("ASR_MEDIA_SOURCE_MISSING", "既没有音频数据也没有可回源地址")

        if callback_url:
            payload["CallbackUrl"] = callback_url
        data = self._call("CreateRecTask", payload)
        inner = data.get("Data") if isinstance(data.get("Data"), dict) else data
        task_id = inner.get("TaskId")
        if task_id is None:
            raise AsrError("ASR_SUBMIT_FAILED", "供应商未返回 TaskId")
        return str(task_id)

    def describe_task(self, provider_task_id: str) -> AsrResult:
        data = self._call(
            "DescribeTaskStatus",
            {"TaskId": int(provider_task_id)} if str(provider_task_id).isdigit() else {"TaskId": provider_task_id},
        )
        # DescribeTaskStatus 把状态放在 Response.Data 里；CreateRecTask 则把 TaskId
        # 直接放在 Response 顶层。这里兼容两种结构，规范化函数只认一种。
        payload = data.get("Data") if isinstance(data.get("Data"), dict) else data
        return normalize_result({"Response": {"Data": payload}})

    # ------------------------------------------------------------------ #
    # 内部：两条传输路径
    # ------------------------------------------------------------------ #

    def _call(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        """返回腾讯云的 ``Response`` 体（已剔除 Error）。

        两个接口的返回层级并不一样：``CreateRecTask`` 是
        ``Response.TaskId``，``DescribeTaskStatus`` 是 ``Response.Data``。
        因此传输层统一返回整个 ``Response``，由调用方各取所需——之前在传输层
        固定取 ``Data``，结果 CreateRecTask 拿到的永远是空字典，表现为
        「供应商未返回 TaskId」。
        """

        if self.transport == "sdk":
            return self._call_sdk(action, payload)
        return self._call_http(action, payload)

    def _call_sdk(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            from tencentcloud.asr.v20190614 import asr_client, models
            from tencentcloud.common import credential
            from tencentcloud.common.profile.client_profile import ClientProfile
            from tencentcloud.common.profile.http_profile import HttpProfile
        except Exception as exc:  # noqa: BLE001 - 依赖缺失时明确降级而不是崩在 import
            raise AsrError("ASR_SDK_UNAVAILABLE", f"SDK 导入失败：{exc}") from exc

        try:
            cred = credential.Credential(self.secret_id, self.secret_key)
            http_profile = HttpProfile()
            http_profile.endpoint = self.endpoint
            http_profile.reqTimeout = self.timeout
            client_profile = ClientProfile()
            client_profile.httpProfile = http_profile
            client = asr_client.AsrClient(cred, self.region, client_profile)
            request = models.CreateRecTaskRequest() if action == "CreateRecTask" else models.DescribeTaskStatusRequest()
            request.from_json_string(_json(payload))
            response = client.CreateRecTask(request) if action == "CreateRecTask" else client.DescribeTaskStatus(request)
            # SDK 的 to_json_string() 返回的已经是剥掉 "Response" 外层后的响应体，
            # 而 HTTP 路径拿到的 body 还带着外层。两条路径在 _call 出口统一成
            # 「响应体」，层级差异就此收敛，上层不必再关心走的是哪条。
            container = _json_loads(response.to_json_string())
            error = container.get("Error")
            if error:
                raw_code = str(error.get("Code") or "ASR_PROVIDER_ERROR")
                raise AsrError(_normalize_code(raw_code), str(error.get("Message") or raw_code))
            return container
        except AsrError:
            raise
        except Exception as exc:  # noqa: BLE001 - SDK 异常统一转成可分类错误
            # SDK 把供应商错误码放在异常的 ``code`` 上。原样保留才能定位
            # 「余额不足 / 任务不存在 / 参数非法」，只对计费类做归一。
            raw_code = str(getattr(exc, "code", "") or "").strip()
            raw_message = str(getattr(exc, "message", "") or "").strip()
            if raw_code:
                raise AsrError(_normalize_code(raw_code), raw_message or raw_code) from exc
            raise AsrError("ASR_REQUEST_FAILED", f"SDK 调用失败：{exc}") from exc

    def _call_http(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        import httpx

        signed = sign_headers(
            secret_id=self.secret_id,
            secret_key=self.secret_key,
            service=SERVICE,
            host=self.endpoint,
            action=action,
            version=self.version,
            region=self.region,
            payload=payload,
        )
        url = f"https://{self.endpoint}/"
        try:
            response = httpx.post(
                url,
                content=_json(payload).encode("utf-8"),
                headers=signed.headers,
                timeout=self.timeout,
            )
        except Exception as exc:  # noqa: BLE001 - 网络层异常也必须可分类
            raise AsrError("ASR_NETWORK_ERROR", f"请求腾讯云失败：{exc}") from exc

        if response.status_code >= 400:
            raise AsrError(
                "ASR_HTTP_ERROR",
                f"腾讯云返回 HTTP {response.status_code}：{response.text[:200]}",
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise AsrError("ASR_BAD_RESPONSE", "腾讯云返回非 JSON 响应") from exc

        response_body = body.get("Response") if isinstance(body, dict) else None
        if not isinstance(response_body, dict):
            raise AsrError("ASR_BAD_RESPONSE", "腾讯云响应缺少 Response 字段")
        error = response_body.get("Error")
        if error:
            code = _normalize_code(str(error.get("Code") or "ASR_PROVIDER_ERROR"))
            message = str(error.get("Message") or "供应商返回错误")
            raise AsrError(code, message)
        # 整个 Response 返回给调用方：CreateRecTask 的 TaskId 在顶层。
        return response_body


def _normalize_code(code: str) -> str:
    """只对「重试无用」的计费类错误归一，其余保留供应商原码。

    保留原码是为了让人一眼看出是密钥失效、任务不存在还是参数非法；把这些
    都压成 ``ASR_REQUEST_FAILED`` 会让真实失败变得无法定位。
    """

    text = (code or "").strip()
    if not text:
        return "ASR_PROVIDER_ERROR"
    lowered = text.lower()
    if "insufficient" in lowered or "arrears" in lowered or "balance" in lowered:
        return "ASR_BILLING_OVERDUE"
    if "requestlimitexceeded" in lowered or lowered.startswith("limitexceeded"):
        return "ASR_RATE_LIMITED"
    return text


def _json(payload: dict[str, Any]) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _json_loads(text: str) -> dict[str, Any]:
    import json

    value = json.loads(text or "{}")
    return value if isinstance(value, dict) else {}
