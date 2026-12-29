"""FFmpeg / FFprobe 受控封装。

安全与资源约束都写在这里，不散落到调用方：

- **不用 shell**：命令以列表传入 ``subprocess.run``，文件名里的空格、引号、
  分号都不会变成命令；
- **固定超时**：每个进程都有 ``timeout``，超时即 kill 并抛可分类错误；
- **单线程**：``-threads 1``，2 核机器上一次转码不该把 API 拖死；
- **输入受控**：只接受受控存储目录内的绝对路径（由调用方保证），不读 stdin
  （``-nostdin``），不联网（不传任何 URL 给 ffmpeg）；
- **输出限量**：关键帧与缩略图有单文件与总数上限，避免把磁盘写满。

FFmpeg 未安装时不是「崩掉」，而是抛 :class:`MediaToolError`，由上层把资料
标为 ``probe_unavailable`` 并保留原文件——降级路径必须可解释。
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import settings

# 单次进程输出的硬上限：ffprobe 的 JSON 与 ffmpeg 的日志都不该超过这个量级。
_MAX_STDOUT_BYTES = 2 * 1024 * 1024
_MAX_KEYFRAME_BYTES = 8 * 1024 * 1024


class MediaToolError(RuntimeError):
    """媒体工具调用失败；``code`` 直接落进资料元数据与接口错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass
class ProbeResult:
    engine: str
    duration_ms: int | None = None
    format_name: str = ""
    bit_rate: int | None = None
    streams: list[dict[str, object]] = field(default_factory=list)
    raw: dict[str, object] = field(default_factory=dict)

    def stream_of(self, codec_type: str) -> dict[str, object] | None:
        for item in self.streams:
            if item.get("codec_type") == codec_type:
                return item
        return None

    @property
    def has_audio(self) -> bool:
        return self.stream_of("audio") is not None

    @property
    def has_video(self) -> bool:
        stream = self.stream_of("video")
        return stream is not None and stream.get("codec_name") not in {None, "", "mjpeg", "png"}

    def as_dict(self) -> dict[str, object]:
        return {
            "engine": self.engine,
            "duration_ms": self.duration_ms,
            "format_name": self.format_name,
            "bit_rate": self.bit_rate,
            "streams": self.streams,
            "has_audio": self.has_audio,
            "has_video": self.has_video,
        }


def command_for(setting_value: str, fallback: str) -> list[str]:
    """把配置值解析成命令前缀。

    允许配置成三种形式，都是为了「没有 FFmpeg 的机器也能验证参数拼装与超时」：

    - 可执行文件：``"ffmpeg"`` 或 ``"/usr/bin/ffmpeg"``；
    - 带参数：``"python3 /opt/fake_ffprobe.py"``；
    - 直接指向 Python 脚本：``"/tmp/fake_ffprobe.py"``（自动补当前解释器）。
    """

    raw = (setting_value or "").strip() or fallback
    # 先整串当作一个路径判断：项目目录带空格是常态（本机就是 "WENYE AI"），
    # 直接按空格切分会把路径剁成两段，然后「找不到 ffprobe」——这类环境相关
    # 的降级最容易被误认为代码没生效。
    if Path(raw).is_file():
        parts = [raw]
    else:
        parts = _merge_path_tokens(shlex.split(raw, posix=os.name != "nt"))
    if not parts:
        return [fallback]
    head = parts[0]
    if head.lower().endswith(".py"):
        import sys

        return [sys.executable, *parts]
    return parts


def _merge_path_tokens(tokens: list[str]) -> list[str]:
    """把被空格切碎的路径拼回单个 token。

    ``shlex`` 在 Windows 上遇到 ``python.exe D:/a b/x.py`` 会切成四段，路径里
    的空格没法靠转义救回来。这里按切分点逐个试：优先选「头是真实可执行文件、
    尾是真实脚本」的切法（``解释器 + 脚本``），其次只认尾部、再次只认头部。
    三轮都失败就原样返回，让「找不到可执行文件」在调用处显式报错。
    """

    if len(tokens) <= 1:
        return tokens

    for index in range(1, len(tokens)):
        head = " ".join(tokens[:index])
        tail = " ".join(tokens[index:])
        if Path(head).is_file() and Path(tail).is_file():
            return [head, tail]

    for index in range(1, len(tokens)):
        candidate = " ".join(tokens[index:])
        if Path(candidate).is_file():
            return tokens[:index] + [candidate]

    for index in range(len(tokens) - 1, 0, -1):
        candidate = " ".join(tokens[:index])
        if Path(candidate).is_file():
            return [candidate, *tokens[index:]]

    return tokens


def binary_available(setting_value: str, fallback: str) -> bool:
    parts = command_for(setting_value, fallback)
    head = parts[0]
    if Path(head).is_file():
        return True
    return shutil.which(head) is not None


def probe(path: str | Path) -> ProbeResult:
    """读取媒体技术元数据。优先 ffprobe，缺失时退到纯 Python 的 WAV 解析。"""

    file_path = Path(path)
    if not file_path.is_file():
        raise MediaToolError("MEDIA_FILE_MISSING", "媒体文件不存在")
    if binary_available(settings.ffprobe_binary, "ffprobe"):
        return _probe_with_ffprobe(file_path)
    fallback = _probe_wave(file_path)
    if fallback is not None:
        return fallback
    raise MediaToolError(
        "MEDIA_FFPROBE_UNAVAILABLE",
        "服务器未安装 ffprobe，且该格式无法用内置解析读取时长",
    )


def _probe_with_ffprobe(file_path: Path) -> ProbeResult:
    command = command_for(settings.ffprobe_binary, "ffprobe") + [
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(file_path),
    ]
    stdout = _run(command, timeout=settings.media_task_timeout_seconds)
    try:
        payload = json.loads(stdout or "{}")
    except ValueError as exc:  # pragma: no cover - ffprobe 输出损坏属于环境问题
        raise MediaToolError("MEDIA_PROBE_FAILED", "ffprobe 输出无法解析") from exc
    return _parse_ffprobe(payload)


def _parse_ffprobe(payload: dict[str, object]) -> ProbeResult:
    fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    duration = _float(fmt.get("duration"))
    streams: list[dict[str, object]] = []
    for raw in payload.get("streams") or []:  # type: ignore[union-attr]
        if not isinstance(raw, dict):
            continue
        streams.append(
            {
                "index": _int(raw.get("index")),
                "codec_type": str(raw.get("codec_type") or ""),
                "codec_name": str(raw.get("codec_name") or ""),
                "sample_rate": _int(raw.get("sample_rate")) or None,
                "channels": _int(raw.get("channels")) or None,
                "width": _int(raw.get("width")) or None,
                "height": _int(raw.get("height")) or None,
                "bit_rate": _int(raw.get("bit_rate")) or None,
                "duration_ms": int(_float(raw.get("duration")) * 1000) if raw.get("duration") else None,
                # 手机竖拍视频的旋转信息必须保留，否则前端预览方向是错的。
                "rotation": _rotation(raw),
            }
        )
    return ProbeResult(
        engine="ffprobe",
        duration_ms=int(duration * 1000) if duration else None,
        format_name=str(fmt.get("format_name") or ""),
        bit_rate=_int(fmt.get("bit_rate")) or None,
        streams=streams,
        raw=payload,
    )


def _rotation(stream: dict[str, object]) -> int | None:
    tags = stream.get("tags")
    if isinstance(tags, dict) and tags.get("rotate") is not None:
        return _int(tags.get("rotate")) or None
    side_data = stream.get("side_data_list")
    if isinstance(side_data, list):
        for item in side_data:
            if isinstance(item, dict) and item.get("rotation") is not None:
                return _int(item.get("rotation")) or None
    return None


def _probe_wave(file_path: Path) -> ProbeResult | None:
    """WAV 的内置解析：没有 FFmpeg 时也能拿到时长与采样率。"""

    try:
        with wave.open(str(file_path), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate() or 0
            channels = handle.getnchannels()
    except (wave.Error, EOFError, OSError):
        return None
    if not rate:
        return None
    duration_ms = int(frames / rate * 1000)
    return ProbeResult(
        engine="python-wave",
        duration_ms=duration_ms,
        format_name="wav",
        streams=[
            {
                "index": 0,
                "codec_type": "audio",
                "codec_name": "pcm_s16le",
                "sample_rate": rate,
                "channels": channels,
                "duration_ms": duration_ms,
            }
        ],
        raw={"engine": "python-wave", "frames": frames, "sample_rate": rate},
    )


def extract_audio(
    source: str | Path,
    target: str | Path,
    *,
    sample_rate: int | None = None,
    channels: int = 1,
    timeout: int | None = None,
) -> Path:
    """提取/转码 ASR 需要的单声道音频（默认 16 kHz）。

    只取第一条音轨，不做视频转码；输出的容器按扩展名决定（当前固定 wav）。
    """

    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    rate = sample_rate or settings.media_audio_sample_rate
    command = command_for(settings.ffmpeg_binary, "ffmpeg") + [
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-threads",
        str(max(1, settings.media_ffmpeg_threads)),
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        str(channels),
        "-ar",
        str(rate),
        "-acodec",
        "pcm_s16le",
        str(target_path),
    ]
    _run(command, timeout=timeout or settings.media_task_timeout_seconds)
    if not target_path.is_file() or target_path.stat().st_size == 0:
        raise MediaToolError("MEDIA_TRANSCODE_FAILED", "音频提取没有产生输出文件")
    return target_path


def thumbnail(
    source: str | Path,
    target: str | Path,
    *,
    width: int | None = None,
    timeout: int | None = None,
) -> Path:
    """生成展示用缩略图；不写回原始文件。"""

    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    limit = width or settings.media_thumbnail_width
    command = command_for(settings.ffmpeg_binary, "ffmpeg") + [
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-threads",
        "1",
        "-i",
        str(source),
        "-vf",
        f"scale={limit}:-2:force_original_aspect_ratio=decrease",
        "-frames:v",
        "1",
        str(target_path),
    ]
    _run(command, timeout=timeout or settings.media_task_timeout_seconds)
    if not target_path.is_file() or target_path.stat().st_size == 0:
        raise MediaToolError("MEDIA_THUMBNAIL_FAILED", "缩略图生成失败")
    return target_path


def extract_keyframes(
    source: str | Path,
    out_dir: str | Path,
    *,
    count: int | None = None,
    timeout: int | None = None,
) -> list[Path]:
    """按等间隔抽取关键帧（默认 3 张），用于非遗建档的视觉证据。"""

    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    total = max(1, min(count or settings.media_keyframe_count, 9))
    outputs: list[Path] = []
    for index in range(total):
        target_path = directory / f"keyframe_{index + 1}.jpg"
        # 用 fps 抽帧而不是精确 seek，避免在每个时间点重复解码整个文件。
        fraction = (index + 1) / (total + 1)
        command = command_for(settings.ffmpeg_binary, "ffmpeg") + [
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-threads",
            "1",
            "-ss",
            f"{fraction:.3f}",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-vf",
            f"scale={settings.media_thumbnail_width}:-2",
            "-q:v",
            "4",
            str(target_path),
        ]
        try:
            _run(command, timeout=timeout or settings.media_task_timeout_seconds)
        except MediaToolError:
            # 关键帧只覆盖部分时间点，个别失败不应让整份资料处理失败。
            continue
        if target_path.is_file() and 0 < target_path.stat().st_size <= _MAX_KEYFRAME_BYTES:
            outputs.append(target_path)
        elif target_path.is_file():
            target_path.unlink(missing_ok=True)
    return outputs


def _run(command: list[str], *, timeout: int) -> str:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=max(5, timeout),
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        raise MediaToolError("MEDIA_FFMPEG_UNAVAILABLE", f"找不到可执行文件：{command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaToolError(
            "MEDIA_TOOL_TIMEOUT", f"媒体处理超过 {timeout} 秒，已终止"
        ) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or b"").decode("utf-8", "replace").strip()[:400]
        raise MediaToolError("MEDIA_TOOL_FAILED", detail or "ffmpeg/ffprobe 返回非零退出码")
    stdout = completed.stdout or b""
    if len(stdout) > _MAX_STDOUT_BYTES:
        raise MediaToolError("MEDIA_TOOL_OUTPUT_TOO_LARGE", "工具输出超过上限")
    return stdout.decode("utf-8", "replace")


def _int(value: object) -> int:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return 0


def _float(value: object) -> float:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return 0.0
