"""阶段三：FFmpeg / FFprobe 受控封装。

本机不一定装了 FFmpeg，所以这里用**替身脚本**验证「命令是怎么拼的、资源边界
是怎么兜的」，而不是让整组用例挂 ``skipif``。要证明的是：

1. 命令以 argv 列表传入，绝不经 shell——文件名里的空格、分号、``&&`` 都只是
   普通字符；
2. 每次调用都带 ``-nostdin``、``-threads``、固定超时与输出上限；
3. 二进制缺失、超时、非零退出、输出过大都有**可分类**的错误码，而不是裸
   ``CalledProcessError`` 冒到接口层；
4. 关键帧部分失败不让整份资料失败，但超限的输出文件必须删掉。
"""

from __future__ import annotations

import json
import sys
import time
import wave
from pathlib import Path

import pytest

from app.core.config import settings
from app.modules.media import ffmpeg as media_ffmpeg
from app.modules.media.ffmpeg import (
    MediaToolError,
    ProbeResult,
    command_for,
    extract_audio,
    extract_keyframes,
    probe,
    thumbnail,
)


# --------------------------------------------------------------------------- #
# 替身工具
# --------------------------------------------------------------------------- #

RECORDER = '''\
import json, sys, wave, os
from pathlib import Path

args = sys.argv[1:]
log = Path(os.environ["FFMPEG_CALL_LOG"])
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args, ensure_ascii=False) + "\\n")

mode = os.environ.get("FFMPEG_FAKE_MODE", "ok")
if mode == "sleep":
    import time
    time.sleep(30)
    raise SystemExit(0)
if mode == "fail":
    sys.stderr.write("fake failure: could not open codec")
    raise SystemExit(1)
if mode == "huge":
    sys.stdout.write("x" * (3 * 1024 * 1024))
    raise SystemExit(0)
if mode == "empty_output":
    # 正常退出但不产生文件，用来验证「没有输出就算失败」。
    raise SystemExit(0)
if mode == "partial" and "-ss" in args:
    if args[args.index("-ss") + 1].startswith("0.500"):
        sys.stderr.write("fake: keyframe at middle is unreadable")
        raise SystemExit(1)

if "ffprobe" in Path(sys.argv[0]).name:
    duration = 1.0
    try:
        with wave.open(args[-1], "rb") as handle:
            duration = handle.getnframes() / (handle.getframerate() or 1)
    except Exception:
        duration = 2.5
    print(json.dumps({
        "format": {"format_name": "wav", "duration": str(duration), "bit_rate": "256000"},
        "streams": [
            {"index": 0, "codec_type": "audio", "codec_name": "pcm_s16le",
             "sample_rate": "16000", "channels": 1, "duration": str(duration)},
        ],
    }))
    raise SystemExit(0)

target = args[-1]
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
    with open(target, "wb") as handle:
        handle.write(b"\\xff\\xd8\\xff\\xe0" + b"\\x00" * 64 + b"\\xff\\xd9")
'''


@pytest.fixture()
def toolbox(tmp_path, monkeypatch):
    """生成替身工具并接管提示器/转码器配置，同时记录每次调用的 argv。

    两个替身脚本内容相同、文件名不同：封装里靠脚本名区分「这是探测器还是
    转码器」，替身也必须遵守同一个约定，否则会把音频文件当成输出目标覆盖掉。
    """

    directory = tmp_path / "tools"
    directory.mkdir()
    probe_script = directory / "fake_ffprobe.py"
    encode_script = directory / "fake_ffmpeg.py"
    probe_script.write_text(RECORDER, encoding="utf-8")
    encode_script.write_text(RECORDER, encoding="utf-8")
    log = directory / "calls.jsonl"

    monkeypatch.setenv("FFMPEG_CALL_LOG", str(log))
    monkeypatch.setenv("FFMPEG_FAKE_MODE", "ok")
    monkeypatch.setattr(settings, "ffprobe_binary", str(probe_script), raising=False)
    monkeypatch.setattr(settings, "ffmpeg_binary", str(encode_script), raising=False)
    monkeypatch.setattr(settings, "media_task_timeout_seconds", 60, raising=False)
    monkeypatch.setattr(settings, "media_ffmpeg_threads", 1, raising=False)
    monkeypatch.setattr(settings, "media_audio_sample_rate", 16000, raising=False)
    monkeypatch.setattr(settings, "media_thumbnail_width", 480, raising=False)
    monkeypatch.setattr(settings, "media_keyframe_count", 3, raising=False)

    class _Box:
        def __init__(self) -> None:
            self.script = probe_script
            self.encoder = encode_script
            self.log = log
            self.dir = directory

        def calls(self) -> list[list[str]]:
            if not log.is_file():
                return []
            return [
                json.loads(line)
                for line in log.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]

        def mode(self, value: str) -> None:
            monkeypatch.setenv("FFMPEG_FAKE_MODE", value)

    return _Box()


def _wav(path: Path, seconds: float = 1.0) -> Path:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * int(16000 * seconds))
    return path


# --------------------------------------------------------------------------- #
# 命令解析
# --------------------------------------------------------------------------- #


def test_command_for_plain_binary_name() -> None:
    assert command_for("ffmpeg", "ffmpeg") == ["ffmpeg"]


def test_command_for_empty_setting_falls_back() -> None:
    assert command_for("", "ffprobe") == ["ffprobe"]
    assert command_for("   ", "ffprobe") == ["ffprobe"]


def test_command_for_absolute_binary(tmp_path) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_text("", encoding="utf-8")
    assert command_for(str(binary), "ffmpeg") == [str(binary)]


def test_command_for_keeps_paths_with_spaces_whole(tmp_path) -> None:
    """项目目录叫「WENYE AI」，按空格切分就会把路径剁成两段。"""

    spaced = tmp_path / "WENYE AI tools"
    spaced.mkdir()
    script = spaced / "fake_ffprobe.py"
    script.write_text("print('{}')", encoding="utf-8")

    parsed = command_for(str(script), "ffprobe")
    assert parsed[0] == sys.executable
    assert parsed[1] == str(script)


def test_command_for_splits_arguments_but_not_paths(tmp_path) -> None:
    script = tmp_path / "fake.py"
    script.write_text("", encoding="utf-8")
    parsed = command_for(f"{sys.executable} {script}", "ffprobe")
    assert parsed == [sys.executable, str(script)]


def test_command_for_prepends_interpreter_for_scripts(tmp_path) -> None:
    script = tmp_path / "probe.py"
    script.write_text("print('{}')", encoding="utf-8")
    parsed = command_for(str(script), "ffprobe")
    assert Path(parsed[0]).name.lower().startswith("python")
    assert parsed[1] == str(script)


# --------------------------------------------------------------------------- #
# 探测
# --------------------------------------------------------------------------- #


def test_probe_records_streams_and_duration(toolbox, tmp_path) -> None:
    audio = _wav(tmp_path / "访谈 录音;rm -rf.wav", seconds=2.0)
    result = probe(audio)

    assert isinstance(result, ProbeResult)
    assert result.engine == "ffprobe"
    assert result.has_audio is True
    assert result.has_video is False
    assert result.duration_ms == pytest.approx(2000, abs=60)
    assert result.stream_of("audio")["sample_rate"] == 16000
    assert result.as_dict()["format_name"] == "wav"


def test_probe_passes_json_flags_and_never_uses_a_shell(toolbox, tmp_path) -> None:
    audio = _wav(tmp_path / "录音; echo pwned && rm -rf x.wav")
    probe(audio)

    argv = toolbox.calls()[-1]
    assert "-print_format" in argv and argv[argv.index("-print_format") + 1] == "json"
    assert "-show_streams" in argv
    # 危险文件名作为**单个** argv 元素出现，说明没有经过 shell 拼接。
    assert str(audio) in argv
    assert all("echo pwned && rm -rf x.wav" not in part or part == str(audio) for part in argv)


def test_probe_falls_back_to_wave_parser_without_ffprobe(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "ffprobe_binary", str(tmp_path / "missing-ffprobe"), raising=False)
    result = probe(_wav(tmp_path / "a.wav", seconds=3.0))
    assert result.engine == "python-wave"
    assert result.duration_ms == pytest.approx(3000, abs=60)
    assert result.has_audio is True


def test_probe_reports_unavailable_for_unsupported_formats(tmp_path, monkeypatch) -> None:
    """没有 ffprobe、又不是 WAV：明确说「读不出时长」，而不是假装成功。"""

    monkeypatch.setattr(settings, "ffprobe_binary", str(tmp_path / "missing-ffprobe"), raising=False)
    stub = tmp_path / "clip.mp4"
    stub.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 256)
    with pytest.raises(MediaToolError) as excinfo:
        probe(stub)
    assert excinfo.value.code == "MEDIA_FFPROBE_UNAVAILABLE"


def test_probe_rejects_missing_file(tmp_path) -> None:
    with pytest.raises(MediaToolError) as excinfo:
        probe(tmp_path / "not-there.wav")
    assert excinfo.value.code == "MEDIA_FILE_MISSING"


def test_probe_surfaces_non_zero_exit_as_classified_error(toolbox, tmp_path) -> None:
    toolbox.mode("fail")
    with pytest.raises(MediaToolError) as excinfo:
        probe(_wav(tmp_path / "a.wav"))
    assert excinfo.value.code == "MEDIA_TOOL_FAILED"
    assert "codec" in excinfo.value.message


def test_probe_rejects_oversized_tool_output(toolbox, tmp_path) -> None:
    toolbox.mode("huge")
    with pytest.raises(MediaToolError) as excinfo:
        probe(_wav(tmp_path / "a.wav"))
    assert excinfo.value.code == "MEDIA_TOOL_OUTPUT_TOO_LARGE"


# --------------------------------------------------------------------------- #
# 音轨转码
# --------------------------------------------------------------------------- #


def test_extract_audio_builds_a_single_threaded_command(toolbox, tmp_path) -> None:
    source = _wav(tmp_path / "原片.wav", seconds=2.0)
    target = tmp_path / "out" / "asr.wav"
    extract_audio(source, target, sample_rate=16000, channels=1)

    argv = toolbox.calls()[-1]
    assert argv[argv.index("-threads") + 1] == "1"
    assert "-nostdin" in argv
    assert argv[argv.index("-map") + 1] == "0:a:0"
    assert "-vn" in argv
    assert argv[argv.index("-ac") + 1] == "1"
    assert argv[argv.index("-ar") + 1] == "16000"
    assert argv[argv.index("-acodec") + 1] == "pcm_s16le"
    assert argv[-1] == str(target)
    assert target.is_file() and target.stat().st_size > 0


def test_extract_audio_respects_configured_sample_rate(toolbox, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "media_audio_sample_rate", 8000, raising=False)
    extract_audio(_wav(tmp_path / "a.wav"), tmp_path / "out.wav")
    argv = toolbox.calls()[-1]
    assert argv[argv.index("-ar") + 1] == "8000"


def test_thread_count_is_never_below_one(toolbox, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "media_ffmpeg_threads", 0, raising=False)
    extract_audio(_wav(tmp_path / "a.wav"), tmp_path / "out.wav")
    argv = toolbox.calls()[-1]
    assert argv[argv.index("-threads") + 1] == "1"


def test_extract_audio_fails_when_no_output_is_produced(toolbox, tmp_path) -> None:
    toolbox.mode("empty_output")
    with pytest.raises(MediaToolError) as excinfo:
        extract_audio(_wav(tmp_path / "a.wav"), tmp_path / "out.wav")
    assert excinfo.value.code == "MEDIA_TRANSCODE_FAILED"


def test_timeout_is_enforced_and_classified(toolbox, tmp_path) -> None:
    toolbox.mode("sleep")
    started = time.time()
    with pytest.raises(MediaToolError) as excinfo:
        extract_audio(_wav(tmp_path / "a.wav"), tmp_path / "out.wav", timeout=1)
    elapsed = time.time() - started
    assert excinfo.value.code == "MEDIA_TOOL_TIMEOUT"
    # 封装里把下限固定为 5 秒，避免配置写 0 之后变成「立刻超时」。
    assert 4 <= elapsed <= 25


def test_missing_binary_is_reported_as_unavailable(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "ffmpeg_binary", str(tmp_path / "no-such-ffmpeg"), raising=False)
    with pytest.raises(MediaToolError) as excinfo:
        extract_audio(_wav(tmp_path / "a.wav"), tmp_path / "out.wav")
    assert excinfo.value.code == "MEDIA_FFMPEG_UNAVAILABLE"


# --------------------------------------------------------------------------- #
# 缩略图与关键帧
# --------------------------------------------------------------------------- #


def test_thumbnail_writes_one_frame(toolbox, tmp_path) -> None:
    target = tmp_path / "thumb" / "cover.jpg"
    thumbnail(_wav(tmp_path / "a.wav"), target, width=320)
    argv = toolbox.calls()[-1]
    assert argv[argv.index("-frames:v") + 1] == "1"
    assert "scale=320:-2" in argv[argv.index("-vf") + 1]
    assert argv[argv.index("-threads") + 1] == "1"
    assert target.is_file() and target.stat().st_size > 0


def test_thumbnail_failure_is_classified(toolbox, tmp_path) -> None:
    toolbox.mode("empty_output")
    with pytest.raises(MediaToolError) as excinfo:
        thumbnail(_wav(tmp_path / "a.wav"), tmp_path / "cover.jpg")
    assert excinfo.value.code == "MEDIA_THUMBNAIL_FAILED"


def test_keyframes_are_evenly_spaced(toolbox, tmp_path) -> None:
    out = tmp_path / "frames"
    produced = extract_keyframes(_wav(tmp_path / "a.wav"), out, count=3)
    assert len(produced) == 3
    seeks = [
        argv[argv.index("-ss") + 1] for argv in toolbox.calls() if "-ss" in argv
    ]
    assert seeks == ["0.250", "0.500", "0.750"]
    assert all(item.is_file() for item in produced)


def test_keyframe_count_is_clamped(toolbox, tmp_path) -> None:
    produced = extract_keyframes(_wav(tmp_path / "a.wav"), tmp_path / "frames", count=99)
    assert len(produced) == 9

    # count 传 0/None 表示「用配置里的默认值」，不是「一张都不抽」。
    extract_keyframes(_wav(tmp_path / "b.wav"), tmp_path / "frames0", count=0)
    assert len(list((tmp_path / "frames0").glob("*.jpg"))) == settings.media_keyframe_count


def test_partial_keyframe_failure_does_not_abort(toolbox, tmp_path) -> None:
    """关键帧只是视觉证据，个别时间点解不出来不该让整份资料失败。"""

    toolbox.mode("partial")
    produced = extract_keyframes(_wav(tmp_path / "a.wav"), tmp_path / "frames", count=3)
    assert len(produced) == 2
    assert {item.name for item in produced} == {"keyframe_1.jpg", "keyframe_3.jpg"}


def test_oversized_keyframe_is_deleted(toolbox, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(media_ffmpeg, "_MAX_KEYFRAME_BYTES", 32, raising=False)
    produced = extract_keyframes(_wav(tmp_path / "a.wav"), tmp_path / "frames", count=1)
    assert produced == []
    assert list((tmp_path / "frames").glob("*.jpg")) == []


# --------------------------------------------------------------------------- #
# 探测结果的语义
# --------------------------------------------------------------------------- #


def test_cover_art_is_not_treated_as_video() -> None:
    """带封面的 MP3 有一条 mjpeg 视频流，那不是「视频资料」。"""

    result = ProbeResult(
        engine="ffprobe",
        streams=[
            {"codec_type": "audio", "codec_name": "mp3"},
            {"codec_type": "video", "codec_name": "mjpeg"},
        ],
    )
    assert result.has_audio is True
    assert result.has_video is False


def test_real_video_stream_is_detected() -> None:
    result = ProbeResult(
        engine="ffprobe",
        streams=[{"codec_type": "video", "codec_name": "h264", "width": 1920}],
    )
    assert result.has_video is True
    assert result.has_audio is False


def test_rotation_is_preserved_for_phone_videos() -> None:
    payload = {
        "format": {"format_name": "mov", "duration": "3.0"},
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "h264",
                "duration": "3.0",
                "tags": {"rotate": "90"},
            },
            {
                "index": 1,
                "codec_type": "video",
                "codec_name": "h264",
                "side_data_list": [{"rotation": -90}],
            },
        ],
    }
    result = media_ffmpeg._parse_ffprobe(payload)
    assert result.streams[0]["rotation"] == 90
    assert result.streams[1]["rotation"] == -90
    assert result.duration_ms == 3000
