"""ASR 适配器接口、结果规范化与模拟实现。

三条实现路径（精简 SDK / 纯 HTTP+TC3 / 模拟）共用这里的契约：

- ``submit_task``：提交并返回供应商任务号（字符串）；
- ``describe_task``：查询一次，返回 :class:`AsrResult`；
- ``normalize_result``：把供应商原始响应转成统一的句级片段。

上层 Task、转写版本与前端契约只认这三个方法，因此「SDK 装不上改纯 HTTP」
不会改动任何上层代码。原始响应始终整段保留在 ``AsrResult.raw`` 里，
规范化过程中不得丢失 ``StartMs`` / ``EndMs`` / ``SpeakerId`` / ``Words``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence
from uuid import uuid4

# 供应商状态 → 内部状态。腾讯云 StatusStr 与 Status 数字都接受，先看字符串。
PROCESSING_STATUSES = {"waiting", "doing", "processing", "queued", "pending"}
SUCCESS_STATUSES = {"success", "succeeded", "finished", "done"}
FAILED_STATUSES = {"failed", "failure", "error"}


class AsrError(RuntimeError):
    """ASR 调用层的可分类错误；``code`` 直接进 Task.error_code。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass
class AsrSegment:
    start_ms: int
    end_ms: int
    text: str
    speaker_label: str = ""
    words: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text": self.text,
            "speaker_label": self.speaker_label,
            "words": list(self.words),
        }


@dataclass
class AsrResult:
    # processing / success / failed
    status: str
    text: str = ""
    segments: list[AsrSegment] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    provider_task_id: str = ""
    error_code: str = ""
    error_message: str = ""
    duration_ms: int | None = None

    @property
    def is_success(self) -> bool:
        return self.status == "success"

    @property
    def is_failed(self) -> bool:
        return self.status == "failed"


class AsrProvider(Protocol):
    name: str

    def submit_task(
        self,
        *,
        media_url: str = "",
        media_data: bytes | None = None,
        engine: str,
        speaker_diarization: bool = True,
        callback_url: str = "",
    ) -> str: ...

    def describe_task(self, provider_task_id: str) -> AsrResult: ...


# --------------------------------------------------------------------------- #
# 结果规范化
# --------------------------------------------------------------------------- #


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _words(raw_words: Sequence[Any], *, base_ms: int = 0) -> list[dict[str, Any]]:
    """词级时间戳。

    腾讯云的词级时间是**句内偏移**（``OffsetStartMs`` / ``OffsetEndMs``），不是
    整段绝对时间；直接当成绝对时间会让每个词都落在 0 毫秒，前端点词跳转就全跳
    到开头。这里统一加上所在句的起点，输出一律是绝对时间。
    """

    words: list[dict[str, Any]] = []
    for item in raw_words or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("Word") or item.get("word") or "").strip()
        if not text:
            continue
        if item.get("OffsetStartMs") is not None or item.get("OffsetEndMs") is not None:
            offset_start = _int(item.get("OffsetStartMs"))
            start = base_ms + offset_start
            end = base_ms + _int(item.get("OffsetEndMs"), offset_start)
        else:
            start = _int(item.get("StartMs") or item.get("OffsetMs"))
            end = _int(item.get("EndMs"), start)
        words.append({"word": text, "start_ms": start, "end_ms": max(end, start)})
    return words


def normalize_result(payload: Any) -> AsrResult:
    """把 DescribeTaskStatus 的响应转成统一结果。

    腾讯云把业务数据放在 ``Response.Data``，错误放在 ``Response.Error``；
    两种结构都可能出现，所以先判错误、再判状态、最后取句子。
    """

    response = payload.get("Response") if isinstance(payload, dict) else None
    response = response if isinstance(response, dict) else {}
    error = response.get("Error") or {}
    if error:
        return AsrResult(
            status="failed",
            raw=_as_dict(payload),
            error_code=str(error.get("Code") or "ASR_PROVIDER_ERROR"),
            error_message=str(error.get("Message") or "供应商返回错误"),
        )

    data = response.get("Data") if isinstance(response.get("Data"), dict) else {}
    status_text = str(data.get("StatusStr") or "").strip().lower()
    status_number = data.get("Status")
    provider_task_id = str(data.get("TaskId") or "")

    if status_text in FAILED_STATUSES or (status_number == 3 and status_text != "success"):
        return AsrResult(
            status="failed",
            raw=_as_dict(payload),
            provider_task_id=provider_task_id,
            error_code="ASR_TASK_FAILED",
            error_message=str(data.get("ErrorMsg") or "供应商识别失败"),
        )
    if status_text and status_text not in SUCCESS_STATUSES:
        return AsrResult(
            status="processing",
            raw=_as_dict(payload),
            provider_task_id=provider_task_id,
        )

    details = data.get("ResultDetail")
    segments: list[AsrSegment] = []
    if isinstance(details, list):
        for item in details:
            if not isinstance(item, dict):
                continue
            text = str(item.get("FinalSentence") or item.get("Text") or "").strip()
            start = _int(item.get("StartMs"))
            end = _int(item.get("EndMs"), start)
            speaker = item.get("SpeakerId")
            if not text:
                continue
            segments.append(
                AsrSegment(
                    start_ms=start,
                    end_ms=max(end, start),
                    text=text,
                    speaker_label="" if speaker is None else str(speaker),
                    words=_words(item.get("Words") or [], base_ms=start),
                )
            )

    plain = str(data.get("Result") or "").strip()
    if not segments and plain:
        # 没有句级明细时不要假装有时间轴：整段作为一条，起止时间留空。
        segments = [AsrSegment(start_ms=0, end_ms=0, text=plain)]

    if not segments:
        return AsrResult(
            status="failed",
            raw=_as_dict(payload),
            provider_task_id=provider_task_id,
            error_code="ASR_RESULT_EMPTY",
            error_message="供应商返回成功但没有可用文本",
        )

    duration = max((item.end_ms for item in segments), default=0)
    return AsrResult(
        status="success",
        text="".join(item.text for item in segments),
        segments=segments,
        raw=_as_dict(payload),
        provider_task_id=provider_task_id,
        duration_ms=duration or None,
    )


def _as_dict(payload: Any) -> dict[str, Any]:
    return payload if isinstance(payload, dict) else {"payload": str(payload)[:2000]}


# --------------------------------------------------------------------------- #
# 模拟实现
# --------------------------------------------------------------------------- #


DEFAULT_MOCK_SEGMENTS: list[dict[str, Any]] = [
    {
        "start_ms": 0,
        "end_ms": 4200,
        "text": "您好，我想先了解一下您是从什么时候开始学这门手艺的？",
        "speaker_label": "0",
        "words": [
            {"word": "您好", "start_ms": 0, "end_ms": 420},
            {"word": "从什么时候", "start_ms": 1800, "end_ms": 2600},
        ],
    },
    {
        "start_ms": 4300,
        "end_ms": 12800,
        "text": "我十几岁就跟着我父亲学，那时候家里靠这个吃饭。",
        "speaker_label": "1",
        "words": [
            {"word": "十几岁", "start_ms": 4300, "end_ms": 5100},
            {"word": "跟着我父亲", "start_ms": 5200, "end_ms": 6200},
        ],
    },
    {
        "start_ms": 12900,
        "end_ms": 18600,
        "text": "现在年轻人愿意学的少了，主要是收入不稳定。",
        "speaker_label": "1",
        "words": [],
    },
]


class MockAsrProvider:
    """不发任何网络请求的模拟实现，用于本地联调与自动化测试。

    刻意保留「先 processing 再 success」的状态推进，否则轮询、重试与超时
    这几条代码路径永远不会被走到。
    """

    name = "mock"

    def __init__(
        self,
        *,
        segments: Sequence[dict[str, Any]] | None = None,
        pending_polls: int = 1,
        fail_with: str | None = None,
        never_finish: bool = False,
    ) -> None:
        self._segments = [dict(item) for item in (segments or DEFAULT_MOCK_SEGMENTS)]
        self.pending_polls = pending_polls
        self.fail_with = fail_with
        self.never_finish = never_finish
        self._polls: dict[str, int] = {}
        self.submitted: list[dict[str, Any]] = []

    def submit_task(
        self,
        *,
        media_url: str = "",
        media_data: bytes | None = None,
        engine: str,
        speaker_diarization: bool = True,
        callback_url: str = "",
    ) -> str:
        task_ref = f"mock-{uuid4().hex[:12]}"
        self._polls[task_ref] = 0
        self.submitted.append(
            {
                "provider_task_id": task_ref,
                "media_url": media_url,
                "submit_mode": "inline" if media_data else "url",
                "media_bytes": len(media_data) if media_data else 0,
                "engine": engine,
                "speaker_diarization": speaker_diarization,
                "callback_url": callback_url,
            }
        )
        return task_ref

    def describe_task(self, provider_task_id: str) -> AsrResult:
        polls = self._polls.get(provider_task_id, 0)
        self._polls[provider_task_id] = polls + 1
        if self.never_finish or polls < self.pending_polls:
            return AsrResult(
                status="processing",
                provider_task_id=provider_task_id,
                raw={"Response": {"Data": {"TaskId": provider_task_id, "StatusStr": "doing"}}},
            )
        if self.fail_with:
            return AsrResult(
                status="failed",
                provider_task_id=provider_task_id,
                error_code="ASR_TASK_FAILED",
                error_message=self.fail_with,
                raw={"Response": {"Data": {"TaskId": provider_task_id, "StatusStr": "failed"}}},
            )
        segments = [
            AsrSegment(
                start_ms=_int(item.get("start_ms")),
                end_ms=_int(item.get("end_ms")),
                text=str(item.get("text") or ""),
                speaker_label=str(item.get("speaker_label") or ""),
                words=_words(item.get("words") or []),
            )
            for item in self._segments
        ]
        return AsrResult(
            status="success",
            text="".join(item.text for item in segments),
            segments=segments,
            provider_task_id=provider_task_id,
            duration_ms=max((item.end_ms for item in segments), default=0) or None,
            raw={
                "Response": {
                    "Data": {
                        "TaskId": provider_task_id,
                        "StatusStr": "success",
                        "Result": "".join(item.text for item in segments),
                    }
                },
                "mock": True,
            },
        )


# 测试与本地脚本可以在这里注入一个配置好的模拟实现，避免每个用例重复 monkeypatch。
_override: AsrProvider | None = None

# 模拟提供方必须是**进程内单例**：它靠 ``_polls`` 计数把「提交 → doing → success」
# 推进下去，每次调用都新建一个实例会让计数每轮归零，任务永远停在 waiting_provider。
_mock_instance: MockAsrProvider | None = None


def set_provider_override(provider: AsrProvider | None) -> None:
    global _override
    _override = provider


def get_provider() -> AsrProvider:
    """按配置返回适配器实例。

    真实路径要求「开关打开 + 密钥齐备 + 月度额度已核定」三者同时成立，缺一项
    就抛 ``ASR_NOT_CONFIGURED``，而不是带病提交。
    """

    from app.core.config import settings

    if _override is not None:
        return _override
    if settings.asr_provider == "mock":
        global _mock_instance
        if _mock_instance is None:
            _mock_instance = MockAsrProvider()
        return _mock_instance
    if not settings.asr_enabled:
        raise AsrError("ASR_NOT_CONFIGURED", "ASR 未启用（TENCENT_ASR_ENABLED=false）")
    if not settings.tencent_secret_id or not settings.tencent_secret_key:
        raise AsrError("ASR_NOT_CONFIGURED", "腾讯云密钥未配置，无法提交识别任务")

    from app.integrations.tencent_asr import TencentAsrClient

    return TencentAsrClient()
