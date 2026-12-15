"""Strict voice-sample conversion with bounded MP3 metadata compatibility.

Only task-local copies are normalized. Unknown gaps, partial frames and codec
errors remain failures; decoding errors are never globally ignored.
"""
from __future__ import annotations

import json
import math
import mmap
from pathlib import Path
import re
import tempfile
import threading
import time
from uuid import uuid4

from .diagnostics.process_events import ProcessEvents
from .media_runner import MediaFailure
from .production_audio import _cancel, _execute, _media_environment, _probe

MAX_TRAILER = 64 * 1024
MAX_SCAN_BYTES = 512 * 1024 * 1024
MAX_DECODE_BYTES = 512 * 1024 * 1024
SOURCE_FORMATS = "aac,ac3,aiff,amr,ape,asf,avi,flac,matroska,webm,mov,mp3,mpeg,mpegts,ogg,wav"
UNREADABLE = "这份录音无法完整读取，请重新导出或选择其他录音。"


def _frame(header: bytes):
    if len(header) != 4:
        return None
    value = int.from_bytes(header, "big")
    version, layer = (value >> 19) & 3, (value >> 17) & 3
    if value >> 21 != 0x7ff or version == 1 or layer != 1:
        return None
    rate_index, bitrate_index = (value >> 10) & 3, (value >> 12) & 15
    if rate_index == 3 or bitrate_index in (0, 15):
        return None
    rate = (44100, 48000, 32000)[rate_index] // {3: 1, 2: 2, 0: 4}[version]
    bitrates = ((0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
                if version == 3 else (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160))
    return (144000 if version == 3 else 72000) * bitrates[bitrate_index] // rate + ((value >> 9) & 1)


def _id3_size(data):
    if len(data) < 10 or data[:3] != b"ID3" or data[3] not in (2, 3, 4) or any(b & 128 for b in data[6:10]):
        return None
    size = 10 + sum(data[6 + i] << (21 - 7 * i) for i in range(4))
    return size + (10 if data[3] == 4 and data[5] & 16 else 0)


def _metadata_tail(tail, leading=b"", depth=0):
    if not tail or len(tail) > MAX_TRAILER or depth > 4:
        return False
    if tail[-128:-125] == b"TAG":
        return len(tail) == 128 or _metadata_tail(tail[:-128], leading, depth + 1)
    if len(tail) >= 32 and tail[-32:-24] == b"APETAGEX":
        length = int.from_bytes(tail[-20:-16], "little")
        if length == len(tail) or length + 32 == len(tail) and tail.startswith(b"APETAGEX"):
            return True
    if _id3_size(tail) == len(tail):
        return True
    # Some recorders append a numeric waveform list and a signed metadata block
    # outside the MPEG frames. Its prefix can begin in the last frame's ancillary
    # bytes. Require both the typed text suffix and the complete footer signature.
    if len(tail) < 144 or tail[-140:-136] != b"mark" or tail[-132:-128] != b"mark":
        return False
    text = tail[:-140]
    declared = int.from_bytes(tail[-136:-132], "big")
    if not text or not len(text) <= declared <= MAX_TRAILER:
        return False
    try:
        # The footer length includes metadata beginning in ancillary bytes of
        # the final valid frame. Validate that complete object, retain the frame.
        metadata = (leading + text)[-declared:]
        prefix = b"oppoMark//oppoMark\xef\xbf\xb2"
        if metadata.startswith(prefix):
            metadata = metadata[len(prefix):]
        value = json.loads(metadata)
        return (isinstance(value, dict) and bool(value)
                and all(isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_]{1,80}", key)
                        and isinstance(items, list) and all(type(item) in (int, float) for item in items)
                        for key, items in value.items()))
    except (ValueError, UnicodeError):
        return False


def normalize_mp3_copy(source, directory, stop, *, detected_mp3=None):
    """Return the same input unless a contiguous MP3 ends in recognized metadata."""
    is_mp3 = source.suffix.lower() == ".mp3" if detected_mp3 is None else detected_mp3
    if not is_mp3 or not 0 < source.stat().st_size <= MAX_SCAN_BYTES:
        return source, 0
    deadline = time.monotonic() + 10
    with source.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        offset, count, length = 0, 0, len(data)
        if data[:3] == b"ID3":
            size = _id3_size(data[:10])
            if size is None or size >= length:
                return source, 0
            offset = size
        while offset + 4 <= length:
            if count % 256 == 0:
                _cancel(stop)
                if time.monotonic() > deadline:
                    raise MediaFailure("voice_audio_timeout", "读取录音用时较长，本次已停止。请稍后重试或选择其他录音。")
            size = _frame(data[offset:offset + 4])
            if size is None or offset + size > length:
                break
            offset += size
            count += 1
        if count < 3 or offset == length:
            return source, 0
        if length - offset > MAX_TRAILER or not _metadata_tail(data[offset:], data[max(0, offset - MAX_TRAILER):offset]):
            raise MediaFailure("voice_audio_unreadable", UNREADABLE)
        target = directory / "normalized-source.mp3"
        with target.open("xb") as output:
            for position in range(0, offset, 1024 * 1024):
                _cancel(stop)
                output.write(data[position:min(offset, position + 1024 * 1024)])
        return target, length - offset


def _source_info(source, config, directory, env, stop):
    """Probe supported file containers without assuming a live recording has duration."""
    log = directory / f"source-probe-{uuid4().hex}.json"
    _execute([config.get("ffprobe") or "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
              "-format_whitelist", SOURCE_FORMATS, "-show_streams", "-show_format", "-of", "json", str(source)],
             directory, env, stop, timeout=30, log=log)
    try:
        payload = json.loads(log.read_text(encoding="utf-8"))
        audio = next((s for s in payload.get("streams", []) if s.get("codec_type") == "audio"), None)
        video = next((s for s in payload.get("streams", []) if s.get("codec_type") == "video"), {})
        if not audio:
            raise MediaFailure("voice_audio_missing", "这个文件没有可用的声音，请选择包含声音的音视频文件。")
        durations = [float(v) for v in [payload.get("format", {}).get("duration"), audio.get("duration")]
                     if v not in (None, "", "N/A")]
        duration = max(durations, default=0)
        if not math.isfinite(duration) or duration < 0:
            raise ValueError()
        audio_start, format_start = audio.get("start_time"), payload.get("format", {}).get("start_time")
        offset = (0 if audio_start in (None, "", "N/A") else float(audio_start)) - (
            0 if format_start in (None, "", "N/A") else float(format_start))
        if not math.isfinite(offset):
            raise ValueError()
        return {"duration": duration, "has_audio": True, "has_video": bool(video),
                "width": int(video.get("width", 0)), "height": int(video.get("height", 0)),
                "sample_rate": int(audio.get("sample_rate", 0)), "channels": int(audio.get("channels", 0)),
                "format_name": payload.get("format", {}).get("format_name", ""),
                "timeline_offset": round(offset * 24000) / 24000 if video else 0}
    except (ValueError, TypeError, KeyError) as exc:
        raise MediaFailure("voice_audio_unreadable", UNREADABLE) from exc


def _decode_source(source, config, directory, env, stop, deadline):
    target = directory / "decoded-source.wav"
    log = directory / "source-decode.log"
    try:
        _execute([config.get("ffmpeg") or "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
                  "-protocol_whitelist", "file,pipe", "-format_whitelist", SOURCE_FORMATS,
                  "-i", str(source), "-map", "0:a:0", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le",
                  "-fs", str(MAX_DECODE_BYTES), str(target)], directory, env, stop,
                 timeout=max(1, min(180, deadline - time.monotonic())), log=log)
    except MediaFailure as exc:
        if exc.code == "runtime_failed" and log.is_file():
            with log.open("rb") as stream:
                detail = stream.read(64 * 1024).decode("utf-8", errors="replace").lower()
            if "no space left" in detail or "not enough space" in detail:
                raise MediaFailure("voice_audio_storage", "保存声音的磁盘空间不足，请释放工作目录所在磁盘的空间后重试。") from exc
            if "permission denied" in detail or "access is denied" in detail:
                raise MediaFailure("voice_audio_access", "无法读取录音或保存声音，请检查文件和工作目录的访问权限后重试。") from exc
            if "unknown decoder" in detail or "decoder" in detail and "not found" in detail:
                raise MediaFailure("voice_audio_unsupported", "当前组件暂不支持这份录音的编码，请将录音导出为 WAV 或 MP3 后重试。") from exc
        raise
    if log.stat().st_size:
        raise MediaFailure("voice_audio_unreadable", UNREADABLE)
    # -fs can end successfully before EOF; reaching its bound must never count as a complete decode.
    if target.stat().st_size >= MAX_DECODE_BYTES - 4096:
        raise MediaFailure("voice_audio_too_large", "这份录音较长，暂时无法完整处理，请先截取需要的部分再导入。")
    return target, _probe(target, config, directory, env, stop)


def inspect_audio_source(source, config, scratch_root):
    """Import fallback shared by HTTP/CLI/MCP. Keep the original bytes and derive missing duration."""
    scratch_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="audio-", dir=scratch_root) as folder:
        directory, stop, env = Path(folder), threading.Event(), _media_environment(config)
        diagnostic = ProcessEvents(directory, operation="voice_sample", component="media")
        stage = "import_probe"
        try:
            diagnostic.record("voice_sample_stage", stage=stage, status="running")
            info = _source_info(source, config, directory, env, stop)
            if info["duration"] <= 0:
                stage = "import_decode"
                diagnostic.record("voice_sample_stage", stage=stage, status="running")
                normalized, _ = normalize_mp3_copy(source, directory, stop,
                                                  detected_mp3=info["format_name"] == "mp3")
                _, decoded = _decode_source(normalized, config, directory, env, stop, time.monotonic() + 180)
                info["duration"] = max(0, info["timeline_offset"] + decoded["duration"])
                info["audio_duration"] = decoded["duration"]
            diagnostic.record("voice_sample_ready", stage=stage, status="succeeded")
            return {k: v for k, v in info.items() if k not in {"format_name", "timeline_offset"}}
        except MediaFailure as exc:
            diagnostic.record("voice_sample_failed", stage=stage, status="failed", code=exc.code)
            if exc.code in {"runtime_failed", "invalid_output", "missing_output"}:
                raise MediaFailure("voice_audio_unreadable", UNREADABLE) from exc
            if exc.code == "runtime_timeout":
                raise MediaFailure("voice_audio_timeout", "读取录音用时较长，本次已停止。请稍后重试或选择其他录音。") from exc
            raise


def render_voice_sample(source: Path, target: Path, start: float, end: float, config: dict, stop):
    directory, env = target.parent, _media_environment(config)
    diagnostic = ProcessEvents(directory, operation="voice_sample", component="media")
    normalized, stage = source, "source_probe"
    # Reserve a final probe/cleanup window inside the shared CLI's 240s budget.
    deadline = time.monotonic() + 210
    succeeded = False

    def mark(value):
        nonlocal stage
        stage = value
        _cancel(stop)
        if time.monotonic() >= deadline:
            raise MediaFailure("voice_audio_timeout", "读取录音用时较长，本次已停止。请稍后重试或选择其他录音。")
        diagnostic.record("voice_sample_stage", stage=stage, status="running")

    try:
        mark("source_probe")
        original = _source_info(source, config, directory, env, stop)
        mark("normalize")
        normalized, removed = normalize_mp3_copy(source, directory, stop, detected_mp3=original["format_name"] == "mp3")
        if removed:
            diagnostic.record("voice_sample_normalized", stage=stage, code="mp3_metadata_removed")
        mark("source_decode")
        decoded, info = _decode_source(normalized, config, directory, env, stop, deadline)
        offset = original["timeline_offset"]
        if end > max(offset + info["duration"], original["duration"]) + .001:
            raise MediaFailure("invalid_trim", "所选片段超出声音时长，请调整起止时间。")
        actual_start = max(0, start - offset)
        actual_end = min(end - offset, info["duration"])
        if actual_end <= actual_start:
            raise MediaFailure("invalid_trim", "所选片段超出有效录音范围，请调整起止时间。")
        mark("convert")
        _execute([config.get("ffmpeg") or "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
                  "-i", str(decoded), "-map", "0:a:0", "-af",
                  f"atrim=start={actual_start:.9f}:end={actual_end:.9f},asetpts=PTS-STARTPTS",
                  "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(target)],
                 directory, env, stop, timeout=max(1, min(180, deadline - time.monotonic())))
        mark("output_probe")
        output = _probe(target, config, directory, env, stop)
        expected = actual_end - actual_start
        # A successful strict decode to EOF gives the effective audio length;
        # container estimates can also include encoder delay, padding or video.
        # Interior selections must still produce the full requested interval.
        at_end = actual_end >= info["duration"] - .001
        if (not output["has_audio"] or output["duration"] > expected + .05
                or not at_end and expected - output["duration"] > .05):
            raise MediaFailure("voice_audio_unreadable", UNREADABLE)
        mark("output_decode")
        _execute([config.get("ffmpeg") or "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
                  "-i", str(target), "-map", "0:a:0", "-f", "null", "-"], directory, env, stop,
                 timeout=max(1, min(30, deadline - time.monotonic())))
        diagnostic.record("voice_sample_ready", stage=stage, status="succeeded")
        succeeded = True
        return output, offset + actual_start + output["duration"]
    except MediaFailure as exc:
        diagnostic.record("voice_sample_failed", stage=stage,
                          status="cancelled" if exc.code == "cancelled" else "failed", code=exc.code)
        if exc.code in {"runtime_failed", "invalid_output", "missing_output"}:
            raise MediaFailure("voice_audio_unreadable", UNREADABLE) from exc
        if exc.code == "runtime_timeout":
            raise MediaFailure("voice_audio_timeout", "读取录音用时较长，本次已停止。请稍后重试或选择其他录音。") from exc
        raise
    finally:
        (directory / "normalized-source.mp3").unlink(missing_ok=True)
        (directory / "decoded-source.wav").unlink(missing_ok=True)
        if not succeeded:
            target.unlink(missing_ok=True)
