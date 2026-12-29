"""腾讯云 API 3.0 签名（TC3-HMAC-SHA256）。

单独成模块、并且只依赖标准库，是为了两件事：

1. 可以在「没有安装任何第三方包」的解释器里跑签名自检——阶段三要求的
   精简 SDK 兼容性测试就是拿它当对照组的；
2. 签名逻辑不依赖 ``httpx``，因此单元测试不需要起网络。

实现严格按腾讯云文档的派生顺序：日期密钥 → 服务密钥 → 签名密钥 → 签名，
任何一步改用字符串拼接都会得到能跑但静默错误的结果，这里不做「简化」。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Mapping

ALGORITHM = "TC3-HMAC-SHA256"


def _sha256_hex(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


@dataclass(frozen=True)
class SignedRequest:
    """签名结果：调用方只需要把 ``headers`` 原样带上。"""

    headers: dict[str, str]
    canonical_request: str
    string_to_sign: str
    signature: str
    timestamp: int

    def as_dict(self) -> dict[str, object]:
        return {
            "headers": dict(self.headers),
            "canonical_request": self.canonical_request,
            "string_to_sign": self.string_to_sign,
            "signature": self.signature,
            "timestamp": self.timestamp,
        }


def sign_headers(
    *,
    secret_id: str,
    secret_key: str,
    service: str,
    host: str,
    action: str,
    version: str,
    payload: Mapping[str, object] | str | bytes | None = None,
    region: str = "",
    timestamp: int | None = None,
    content_type: str = "application/json; charset=utf-8",
) -> SignedRequest:
    """对一次 POST 请求签名。

    ``timestamp`` 可显式传入，便于用固定向量做回归测试；生产路径一律取当前
    时间，不接受调用方自定义。
    """

    if not secret_id or not secret_key:
        raise ValueError("腾讯云密钥未配置")
    body = _payload_bytes(payload)
    ts = int(timestamp if timestamp is not None else time.time())
    date = time.strftime("%Y-%m-%d", time.gmtime(ts))

    # 1) 规范化请求：方法、URI、查询串、规范化头部、签名头、请求体哈希
    canonical_headers = f"content-type:{content_type}\nhost:{host}\n"
    signed_headers = "content-type;host"
    canonical_request = "\n".join(
        [
            "POST",
            "/",
            "",
            canonical_headers,
            signed_headers,
            _sha256_hex(body),
        ]
    )

    # 2) 待签字符串：算法、时间戳、凭证范围、规范化请求哈希
    credential_scope = f"{date}/{service}/tc3_request"
    string_to_sign = "\n".join(
        [ALGORITHM, str(ts), credential_scope, _sha256_hex(canonical_request.encode("utf-8"))]
    )

    # 3) 逐级派生签名密钥（顺序不可交换）
    secret_date = _hmac(("TC3" + secret_key).encode("utf-8"), date)
    secret_service = _hmac(secret_date, service)
    secret_signing = _hmac(secret_service, "tc3_request")
    signature = hmac.new(
        secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    headers = {
        "Authorization": (
            f"{ALGORITHM} Credential={secret_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
        "Content-Type": content_type,
        "Host": host,
        "X-TC-Action": action,
        "X-TC-Version": version,
        "X-TC-Timestamp": str(ts),
    }
    if region:
        headers["X-TC-Region"] = region
    return SignedRequest(
        headers=headers,
        canonical_request=canonical_request,
        string_to_sign=string_to_sign,
        signature=signature,
        timestamp=ts,
    )


def _payload_bytes(payload: Mapping[str, object] | str | bytes | None) -> bytes:
    if payload is None:
        return b""
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, str):
        return payload.encode("utf-8")
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
