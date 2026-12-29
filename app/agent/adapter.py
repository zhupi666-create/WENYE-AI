import logging
from collections.abc import Callable
from typing import Any

import httpx

from app.core.config import settings


class LLMError(RuntimeError):
    """A safe, user-facing model failure without exposing credentials."""


class LLMAdapter:
    """统一模型适配器；未配置模型时返回 None，由运行时提供透明的本地回退。"""

    def __init__(self, usage_recorder: Callable[[int], None] | None = None) -> None:
        self.enabled = bool(settings.llm_api_key and settings.llm_base_url and settings.llm_model)
        self.usage_recorder = usage_recorder
        # 最近一次调用的结束原因。``length`` 表示输出在上限处被截断，
        # 结构化生成必须据此判断「JSON 不合法」还是「篇幅不够」。
        self.last_finish_reason: str = ""

    async def generate(
        self,
        *,
        system: str,
        user: str,
        response_format: str | None = None,
        max_tokens: int | None = None,
    ) -> str | None:
        if not self.enabled:
            return None
        url = settings.llm_base_url.rstrip("/") + "/chat/completions"
        payload: dict[str, Any] = {
            "model": settings.llm_model,
            "temperature": settings.llm_temperature,
            "max_tokens": max_tokens if max_tokens and max_tokens > 0 else settings.llm_max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if response_format == "json_object":
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {settings.llm_api_key}"}
        try:
            async with httpx.AsyncClient(timeout=settings.llm_request_timeout_seconds) as client:
                response = await client.post(url, json=payload, headers=headers)
                response.raise_for_status()
                body = response.json()
            content = body["choices"][0]["message"]["content"]
            self.last_finish_reason = str(body["choices"][0].get("finish_reason") or "")
            usage = body.get("usage") or {}
            total_tokens = int(usage.get("total_tokens") or 0)
            if total_tokens and self.usage_recorder:
                try:
                    self.usage_recorder(total_tokens)
                except Exception:
                    # Usage accounting must never turn a valid model answer into
                    # an HTTP 500 for the end user.
                    logging.getLogger(__name__).exception("token usage recording failed")
        except httpx.TimeoutException as exc:
            raise LLMError(f"模型请求超时（>{settings.llm_request_timeout_seconds} 秒），请稍后重试。") from exc
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            if status_code in {401, 403}:
                message = "模型服务认证失败，请检查服务器端 LLM_API_KEY。"
            elif status_code == 429:
                message = "模型服务请求频率受限，请稍后重试。"
            elif status_code >= 500:
                message = "模型服务暂时不可用，请稍后重试。"
            else:
                message = f"模型服务返回 HTTP {status_code}。"
            raise LLMError(message) from exc
        except (httpx.RequestError, ValueError, KeyError, TypeError) as exc:
            raise LLMError("模型服务响应异常，请检查 API Base URL、模型名称和网络连接。") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMError("模型服务返回了空内容，未生成可核验的研究结果。")
        return content.strip()
