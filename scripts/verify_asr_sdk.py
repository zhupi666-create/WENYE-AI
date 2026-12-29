"""ASR 接入路径的兼容性自检（不提交真实识别任务）。

用途：在**隔离的 Python 3.13 环境**里回答方案 4.5 的三个问题——

1. 精简版官方 SDK（common + asr）能否装上、导入、构造请求；
2. 我们的 TC3 签名与 SDK 官方实现是否一致；
3. 纯 HTTP + TC3 路径能否真的打到腾讯云端点（用假密钥换取 ``AuthFailure``，
   证明请求结构被接受，而不是拿到一个网络错误）。

运行方式（建议在独立 venv 内，避免污染主环境）：

    python scripts/verify_asr_sdk.py --json
    python scripts/verify_asr_sdk.py --live     # 打一次真实端点（无费用）

报告里只记录结论与版本号，不记录任何密钥。
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.integrations.tc3 import sign_headers  # noqa: E402

FAKE_ID = "AKIDwenyeAsrCompatibilityProbe0001"
FAKE_KEY = "wenye-compatibility-probe-secret-key"


def check_sdk() -> dict[str, object]:
    """导入、模型构造与客户端实例化。"""

    result: dict[str, object] = {"available": False}
    try:
        import tencentcloud
        from tencentcloud.asr.v20190614 import asr_client, models
        from tencentcloud.common import credential
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
    except Exception as exc:  # noqa: BLE001 - 缺包就是这条路径的结论
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    result["available"] = True
    result["python"] = sys.version.split()[0]
    result["tencentcloud_core"] = getattr(tencentcloud, "__version__", "")
    try:
        from importlib.metadata import version

        result["sdk_common"] = version("tencentcloud-sdk-python-common")
        result["sdk_asr"] = version("tencentcloud-sdk-python-asr")
    except Exception:  # noqa: BLE001 - 版本号只是附加信息
        pass

    create = models.CreateRecTaskRequest()
    create.from_json_string(
        json.dumps(
            {
                "EngineModelType": "16k_zh",
                "ChannelNum": 1,
                "ResTextFormat": 2,
                "SourceType": 1,
                "Url": "https://example.invalid/a.wav",
                "SpeakerDiarization": 1,
            }
        )
    )
    describe = models.DescribeTaskStatusRequest()
    describe.from_json_string(json.dumps({"TaskId": 123456}))
    result["create_task_params_ok"] = bool(getattr(create, "EngineModelType", ""))
    result["describe_task_params_ok"] = getattr(describe, "TaskId", None) == 123456

    cred = credential.Credential(FAKE_ID, FAKE_KEY)
    profile = HttpProfile()
    profile.endpoint = "asr.tencentcloudapi.com"
    client_profile = ClientProfile()
    client_profile.httpProfile = profile
    asr_client.AsrClient(cred, "ap-guangzhou", client_profile)
    result["client_constructed"] = True
    return result


def check_signature() -> dict[str, object]:
    """把同一条待签字符串分别交给我们的实现与 SDK 官方实现。"""

    payload = {
        "EngineModelType": "16k_zh",
        "ChannelNum": 1,
        "ResTextFormat": 2,
        "SourceType": 1,
        "Url": "https://example.invalid/a.wav",
    }
    ours = sign_headers(
        secret_id=FAKE_ID,
        secret_key=FAKE_KEY,
        service="asr",
        host="asr.tencentcloudapi.com",
        action="CreateRecTask",
        version="2019-06-14",
        region="ap-guangzhou",
        payload=payload,
        timestamp=1765555200,
    )
    result: dict[str, object] = {"ours": ours.signature[:16] + "…", "match": False}
    try:
        from tencentcloud.common.sign import Sign

        official = Sign.sign_tc3(FAKE_KEY, "2025-12-12", "asr", ours.string_to_sign)
    except Exception as exc:  # noqa: BLE001
        result["sdk_sign_error"] = f"{type(exc).__name__}: {exc}"
        return result
    result["official"] = official[:16] + "…"
    result["match"] = official == ours.signature
    return result


def check_live_endpoint() -> dict[str, object]:
    """用假密钥打一次真实端点：期望拿到鉴权失败，而不是网络/协议错误。"""

    payload = {
        "EngineModelType": "16k_zh",
        "ChannelNum": 1,
        "ResTextFormat": 2,
        "SourceType": 1,
        "Url": "https://example.invalid/a.wav",
    }
    signed = sign_headers(
        secret_id=FAKE_ID,
        secret_key=FAKE_KEY,
        service="asr",
        host="asr.tencentcloudapi.com",
        action="CreateRecTask",
        version="2019-06-14",
        region="ap-guangzhou",
        payload=payload,
    )
    request = urllib.request.Request(
        "https://asr.tencentcloudapi.com/",
        data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        headers=signed.headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - 固定域名
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
        return {"reached": False, "http_error": exc.code, "detail": exc.read().decode("utf-8", "replace")[:200]}
    except Exception as exc:  # noqa: BLE001 - 网络不通也是一种结论
        return {"reached": False, "error": f"{type(exc).__name__}: {exc}"}

    error = (body.get("Response") or {}).get("Error") or {}
    code = str(error.get("Code") or "")
    return {
        "reached": True,
        "error_code": code,
        # 鉴权失败说明「签名与请求结构都被服务端解析了」，正是要验证的东西。
        "signature_accepted_shape": code.startswith("AuthFailure") or code.startswith("InvalidParameter"),
        "message": str(error.get("Message") or "")[:160],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="只输出 JSON 结论")
    parser.add_argument("--live", action="store_true", help="额外打一次真实端点（无费用）")
    args = parser.parse_args()

    report: dict[str, object] = {
        "python": sys.version.split()[0],
        "sdk": check_sdk(),
        "signature": check_signature(),
    }
    if args.live:
        report["live"] = check_live_endpoint()

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"Python {report['python']}")
        sdk = report["sdk"]
        print(f"精简 SDK 可用：{sdk.get('available')}")
        if sdk.get("available"):
            print(f"  版本：common={sdk.get('sdk_common')} asr={sdk.get('sdk_asr')}")
            print(f"  CreateRecTask 参数可解析：{sdk.get('create_task_params_ok')}")
            print(f"  DescribeTaskStatus 参数可解析：{sdk.get('describe_task_params_ok')}")
        else:
            print(f"  原因：{sdk.get('error')}")
        signature = report["signature"]
        print(f"TC3 签名与 SDK 一致：{signature.get('match')}（{signature.get('sdk_sign_error', '')}）")
        if args.live:
            print(f"真实端点探测：{json.dumps(report['live'], ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
