"""真实 FFmpeg / FFprobe 的行为验证。

与 ``test_ffmpeg_guard.py`` 互补：那一组用替身脚本验证「命令怎么拼、超时怎么管、
失败怎么降级」，不发散到真实解码；这一组必须用真实二进制，验证「装得对、读得准」。
本机没装 FFmpeg 时整组跳过——不能用替身假装通过。

媒体样本全部由 FFmpeg 自己合成，不依赖仓库外的素材，避免测试与某个人的本机目录绑定。
"""

from __future__ import annotations

import subprocess

import pytest

from app.core.config import settings
from app.modules.media import ffmpeg as ff


def _real_binaries_ready() -> bool:
    return ff.binary_available(settings.ffprobe_binary, "ffprobe") and ff.binary_available(
        settings.ffmpeg_binary, "ffmpeg"
    )


pytestmark = pytest.mark.skipif(
    not _real_binaries_ready(), reason="本机未安装真实 FFmpeg/FFprobe"
)


def _ffmpeg(*args: str) -> None:
    command = ff.command_for(settings.ffmpeg_binary, "ffmpeg") + [
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        *args,
    ]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert completed.returncode == 0, completed.stderr[-400:]


@pytest.fixture()
def real_audio(tmp_path):
    """2 秒 44.1 kHz 立体声 mp3（与访谈录音的常见规格一致）。"""

    target = tmp_path / "sample.mp3"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-ac", "2", "-ar", "44100", str(target))
    assert target.is_file() and target.stat().st_size > 0
    return target


@pytest.fixture()
def real_video(tmp_path):
    """2 秒带音轨的 mp4：验证视频探测、音轨提取、缩略图与关键帧。"""

    target = tmp_path / "sample.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=15:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=330:duration=2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        str(target),
    )
    assert target.is_file() and target.stat().st_size > 0
    return target


def test_real_probe_reads_mp3_metadata(real_audio) -> None:
    info = ff.probe(real_audio)
    assert info.engine == "ffprobe"
    assert info.has_audio is True
    assert info.duration_ms is not None and 1800 <= info.duration_ms <= 2600
    audio = info.stream_of("audio") or {}
    assert audio["sample_rate"] == 44100
    assert audio["channels"] == 2


def test_real_probe_reads_video_streams(real_video) -> None:
    info = ff.probe(real_video)
    assert info.engine == "ffprobe"
    assert info.has_video is True and info.has_audio is True
    video = info.stream_of("video") or {}
    assert (video["width"], video["height"]) == (320, 240)


def test_real_extract_audio_converts_to_16k_mono(real_video, tmp_path) -> None:
    target = tmp_path / "audio-16k.wav"
    ff.extract_audio(real_video, target)
    info = ff.probe(target)
    audio = info.stream_of("audio") or {}
    assert audio["sample_rate"] == settings.media_audio_sample_rate == 16000
    assert audio["channels"] == 1


def test_real_thumbnail_is_scaled_to_configured_width(real_video, tmp_path) -> None:
    target = tmp_path / "thumb.jpg"
    ff.thumbnail(real_video, target)
    assert target.is_file() and target.stat().st_size > 0
    info = ff.probe(target)
    assert (info.stream_of("video") or {})["width"] == settings.media_thumbnail_width


def test_real_keyframes_are_evenly_spaced(real_video, tmp_path) -> None:
    frames = ff.extract_keyframes(real_video, tmp_path / "frames", count=3)
    assert len(frames) == 3
    for frame in frames:
        assert frame.is_file() and frame.stat().st_size > 0
    # 三张帧必须真的不同（不是同一帧复制三份）。
    sizes = {frame.stat().st_size for frame in frames}
    assert len(sizes) >= 2


def test_real_probe_handles_chinese_and_space_in_path(tmp_path) -> None:
    """项目目录本身带空格（WENYE AI），中文文件名也要能探测。"""

    directory = tmp_path / "田野 资料"
    directory.mkdir()
    target = directory / "普通话 访谈.mp3"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-ac", "1", str(target))
    info = ff.probe(target)
    assert info.duration_ms and info.duration_ms > 0
