"""阶段三测试用的媒体样本与工具。

刻意用**真实可解析的文件**而不是随机字节：

- WAV 用标准库 ``wave`` 生成，即使机器上没有 FFmpeg，内置解析也能读出时长，
  这样「探测」这条路径在没有 FFmpeg 的环境里也能被验证，而不是一律跳过；
- PNG 是最小合法图，用来验证魔数与分类；
- MP4 只有文件头（``ftyp``），足以让分类器认出视频，但不足以解码——正好用来
  验证「没有 FFmpeg 时降级为可播放但未探测」。

另外提供两个替身可执行文件（Python 脚本）的生成器，用于在没有 FFmpeg 的机器上
验证命令拼装、参数与超时，而不是让整组用例挂 ``skipif``。
"""

from __future__ import annotations

import io
import struct
import time
import wave
import zlib
from pathlib import Path


def wav_bytes(seconds: float = 1.0, rate: int = 16000, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        frames = int(seconds * rate)
        handle.writeframes(b"\x00\x00" * frames * channels)
    return buffer.getvalue()


def png_bytes(width: int = 4, height: int = 4) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def mp4_stub_bytes(seconds: int = 3) -> bytes:
    # ftyp 头 + 一段无意义的负载：能被识别为 mp4，但 ffprobe 无法解码。
    return b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + b"\x00" * (seconds * 64)


FAKE_FFPROBE = '''\
import json, sys, wave

path = sys.argv[-1]
duration = 1.0
try:
    with wave.open(path, "rb") as handle:
        rate = handle.getframerate() or 1
        duration = handle.getnframes() / rate
except Exception:
    duration = 2.5

payload = {
    "format": {"format_name": "wav", "duration": str(duration), "bit_rate": "256000"},
    "streams": [
        {
            "index": 0,
            "codec_type": "audio",
            "codec_name": "pcm_s16le",
            "sample_rate": "16000",
            "channels": 1,
            "duration": str(duration),
        }
    ],
}
print(json.dumps(payload))
'''


FAKE_FFMPEG = '''\
import sys, wave

args = sys.argv[1:]
if "-version" in args or "--help" in args:
    print("fake-ffmpeg")
    raise SystemExit(0)
try:
    source = args[args.index("-i") + 1]
except ValueError:
    source = ""
target = args[-1]
if not target.endswith((".wav", ".jpg", ".jpeg", ".png")):
    raise SystemExit("unexpected target: " + target)

if target.endswith(".wav"):
    rate = 16000
    if "-ar" in args:
        rate = int(args[args.index("-ar") + 1])
    frames = int(rate * 0.5)
    with wave.open(target, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\\x00\\x00" * frames)
else:
    # 最小 JPEG 头，足以让缩略图文件非空。
    with open(target, "wb") as handle:
        handle.write(b"\\xff\\xd8\\xff\\xe0" + b"\\x00" * 64 + b"\\xff\\xd9")
'''


def write_fake_tools(directory: Path) -> tuple[Path, Path]:
    """在工作目录写两个替身脚本，返回 ``(ffprobe, ffmpeg)``。"""

    directory.mkdir(parents=True, exist_ok=True)
    probe = directory / "fake_ffprobe.py"
    encode = directory / "fake_ffmpeg.py"
    probe.write_text(FAKE_FFPROBE, encoding="utf-8")
    encode.write_text(FAKE_FFMPEG, encoding="utf-8")
    return probe, encode


def upload_media(client, studio, *, name: str, data: bytes, mime: str, source_type: str = "interview"):
    """上传一份资料；返回 ``response`` 本体，断言留给调用方。"""

    return client.post(
        f"/api/v1/projects/{studio['project_id']}/media/upload",
        files={"file": (name, data, mime)},
        data={"source_type": source_type, "title": Path(name).stem},
        headers=studio["owner"],
    )


def wait_task(client, headers: dict[str, str], task_id: str, timeout: float = 8.0) -> dict:
    """轮询任务直到终态；超时返回最后一次快照（让失败信息可读）。"""

    deadline = time.time() + timeout
    payload: dict = {}
    while time.time() < deadline:
        response = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return payload
        time.sleep(0.08)
    return payload


def open_audio(client, studio, *, seconds: float = 1.0, name: str = "访谈录音.wav"):
    """上传一段 WAV 并等待探测完成，返回 ``(source_id, source_version_id)``。"""

    response = upload_media(client, studio, name=name, data=wav_bytes(seconds), mime="audio/wav")
    assert response.status_code == 201, response.text
    body = response.json()
    if body.get("task_id"):
        task = wait_task(client, studio["owner"], body["task_id"])
        assert task["status"] == "SUCCEEDED", task
    return body["source_id"], body["source_version_id"]


def grant_policy(
    client,
    studio,
    source_id: str,
    *,
    cloud: bool = True,
    llm: bool = False,
    display: bool = True,
    consent: str = "granted",
):
    """写定一份资料的授权策略；默认只授权「云端处理」，不授权模型处理。"""

    return client.put(
        f"/api/v1/projects/{studio['project_id']}/sources/{source_id}/policy",
        json={
            "consent_status": consent,
            "allow_cloud": cloud,
            "allow_llm": llm,
            "allow_display": display,
            "sensitivity": "normal",
            "note": "阶段三测试",
        },
        headers=studio["owner"],
    )


def submit_asr(client, studio, source_version_id: str, **body):
    payload = {"confirm_cloud": True, "speaker_diarization": True, **body}
    return client.post(
        f"/api/v1/source-versions/{source_version_id}/transcriptions",
        json=payload,
        headers=studio["owner"],
    )


def poll_asr(task_id: str) -> None:
    """手工驱动一次轮询（测试里关闭了自动轮询，保证确定性）。"""

    from app.tasks.media import poll_asr_task

    poll_asr_task(task_id)


def drain_asr(client, studio, task_id: str, *, max_polls: int = 8) -> dict:
    """反复手工轮询直到任务终态。

    模拟适配器刻意保留「先 processing 再 success」，所以一次 ``poll_asr``
    只推进一步；要让任务真正结束，必须驱动到终态为止。
    """

    detail = task_detail(client, studio, task_id)
    for _ in range(max_polls):
        if detail.get("status") in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return detail
        poll_asr(task_id)
        detail = task_detail(client, studio, task_id)
    return detail


def wait_asr_submitted(
    client, studio, task_id: str, timeout: float = 8.0, *, require_task_idle: bool = False
) -> dict:
    """等到 ASR 作业真正落到 ``SUBMITTED``。

    本地执行模式下任务派发在工作线程中进行：``POST /transcriptions`` 返回 202
    时，``submit()`` 里的 ``job.status = "SUBMITTED"`` 可能还没提交。直接请求
    ``/media-url`` 会偶发 409 ``ASR_JOB_NOT_ACTIVE``——这是测试的时序问题，不是
    业务缺陷，所以这里显式等到作业就位，而不是加 ``sleep`` 赌时间。
    """

    deadline = time.time() + timeout
    detail: dict = {}
    while time.time() < deadline:
        detail = task_detail(client, studio, task_id)
        status = (detail.get("asr") or {}).get("status")
        if status in {"SUBMITTED", "PROCESSING", "SUCCEEDED", "FAILED", "CANCELLED"}:
            return detail
        if detail.get("status") in {"FAILED", "CANCELLED"}:
            # 提交阶段就失败了（例如缺签名密钥、缺公网回源），交给调用方断言。
            return detail
        time.sleep(0.05)
    return detail


def task_detail(client, studio, task_id: str) -> dict:
    response = client.get(f"/api/v1/tasks/{task_id}/asr", headers=studio["owner"])
    assert response.status_code == 200, response.text
    return response.json()
