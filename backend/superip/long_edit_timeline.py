"""Frame-exact long-edit planning and media assembly, without model calls.

Measured transcript times are never inferred. Segment audio is useful only to
the local editor: final assembly always decodes the original voice once.
"""
from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import unicodedata

from .media_runner import MediaFailure, child_options, probe_media, run_command


def _fail(code, message):
    raise MediaFailure(code, message)


def _number(value):
    if isinstance(value, bool):
        _fail("invalid_timeline", "视频时间无效，请重新读取视频和字幕。")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        _fail("invalid_timeline", "视频时间无效，请重新读取视频和字幕。")
    if not math.isfinite(result):
        _fail("invalid_timeline", "视频时间无效，请重新读取视频和字幕。")
    return result


def _rate(fps):
    try:
        value = Fraction(str(fps)).limit_denominator(100000)
    except (ValueError, ZeroDivisionError):
        _fail("invalid_timeline", "视频帧率无效，请重新读取视频。")
    if not 1 <= value <= 240:
        _fail("invalid_timeline", "视频帧率无效，请重新读取视频。")
    return value


def _punctuation(text):
    return all(char.isspace() or unicodedata.category(char).startswith("P") for char in text)


def _word_map(row):
    """Return measured words with exact source-text spans, or None if ambiguous."""
    words, text = row.get("words"), row["text"]
    if not isinstance(words, list) or not words:
        return None
    result, cursor, previous_end = [], 0, row["start"]
    for index, word in enumerate(words):
        if not isinstance(word, dict):
            return None
        raw = word.get("text", word.get("word"))
        if not isinstance(raw, str) or not raw.strip():
            return None
        raw = raw.strip()
        try:
            start, end = float(word["start"]), float(word["end"])
        except (ValueError, TypeError, KeyError, OverflowError):
            return None
        if (not math.isfinite(start) or not math.isfinite(end) or start < previous_end - 1e-7
                or end <= start or start < row["start"] - 1e-7 or end > row["end"] + 1e-7):
            return None
        position = text.find(raw, cursor)
        if position < 0 or not _punctuation(text[cursor:position]):
            return None
        result.append({"word": word, "start": start, "end": end, "position": position, "index": index})
        previous_end, cursor = end, position + len(raw)
    if not _punctuation(text[cursor:]):
        return None
    for index, item in enumerate(result):
        item["text_start"] = 0 if index == 0 else item["position"]
        item["text_end"] = result[index + 1]["position"] if index + 1 < len(result) else len(text)
    return result


def _rows(rows, duration=None):
    if not isinstance(rows, (list, tuple)):
        _fail("invalid_transcript", "字幕时间无效，请重新识别字幕。")
    result, previous_end = [], 0.0
    for index, source in enumerate(rows):
        if not isinstance(source, dict) or not isinstance(source.get("text"), str):
            _fail("invalid_transcript", "字幕内容无效，请重新识别字幕。")
        row = deepcopy(source)
        row["start"], row["end"] = _number(row.get("start")), _number(row.get("end"))
        if (row["start"] < 0 or row["end"] <= row["start"] or row["start"] < previous_end - 1e-7
                or duration is not None and row["end"] > duration + 1e-6):
            _fail("invalid_transcript", "字幕时间重叠或超出视频，请重新识别字幕。")
        row.setdefault("id", f"sentence-{index + 1}")
        row["_words"] = _word_map(row)
        result.append(row)
        previous_end = row["end"]
    return result


def _safe_cut(rows, moment):
    for row in rows:
        if row["start"] + 1e-7 < moment < row["end"] - 1e-7:
            words = row["_words"]
            if words is None:
                return False
            if any(word["start"] + 1e-7 < moment < word["end"] - 1e-7 for word in words):
                return False
    return True


def plan_segments(rows, duration, *, fps=30, target=60, max_seconds=120):
    """Globally choose natural boundaries, each represented by an integer frame.

    Long sentences may split only at measured, text-mapped word gaps. An unsafe
    sentence is kept whole; if no path respects max_seconds, fail explicitly.
    """
    duration, target, maximum = _number(duration), _number(target), _number(max_seconds)
    rate = _rate(fps)
    if duration <= 0 or target <= 0 or maximum <= 0 or maximum > 180 or target > maximum:
        _fail("invalid_timeline", "分段时长无效，每段最长不能超过180秒。")
    total = round(duration * rate)
    if total < 1:
        _fail("invalid_timeline", "视频时长不足一帧。")
    normalized = _rows(rows, duration)
    costs = {0: 0.0, total: 0.0}

    def gap(left, right, penalty):
        first = max(1, math.ceil(left * rate - 1e-7))
        last = min(total - 1, math.floor(right * rate + 1e-7))
        if first > last:
            return
        candidates = {first, last, (first + last) // 2}
        # Silence can span minutes: retain natural cuts near each soft target.
        step = max(1, round(target * rate))
        candidates.update(range(((first + step - 1) // step) * step, last + 1, step))
        for frame in candidates:
            if _safe_cut(normalized, frame / float(rate)):
                costs[frame] = min(costs.get(frame, math.inf), penalty + .03 / (1 + max(0, right - left)))

    previous = 0.0
    for row in normalized:
        gap(previous, row["start"], 0)
        words = row["_words"]
        if words:
            gap(row["start"], words[0]["start"], .7)
            for left, right in zip(words, words[1:]):
                gap(left["end"], right["start"], .7)
            gap(words[-1]["end"], row["end"], .7)
        previous = row["end"]
    gap(previous, duration, 0)
    frames = sorted(costs)
    score, parents = [math.inf] * len(frames), [-1] * len(frames)
    score[0] = 0
    for finish in range(1, len(frames)):
        for begin in range(finish - 1, -1, -1):
            seconds = (frames[finish] - frames[begin]) / float(rate)
            if seconds > maximum + 1e-7:
                break
            if not math.isfinite(score[begin]):
                continue
            # Convex cost redistributes tiny tails globally, not greedily.
            cost = (seconds / target - 1) ** 2 + .12
            if seconds < .75 * target and duration > .75 * target:
                cost += 5 * (.75 - seconds / target) ** 2
            if seconds > 1.5 * target:
                cost += 2 * (seconds / target - 1.5) ** 2
            candidate = score[begin] + cost + costs[frames[finish]]
            if candidate < score[finish]:
                score[finish], parents[finish] = candidate, begin
    if not math.isfinite(score[-1]):
        _fail("unsafe_long_edit_split", "这段视频缺少可安全分段的字词时间，请重新识别字幕，或在完整句子之间缩短视频后再剪辑。")
    path, cursor = [total], len(frames) - 1
    while cursor:
        cursor = parents[cursor]
        path.append(frames[cursor])
    path.reverse()
    result = []
    for index, (start, end) in enumerate(zip(path, path[1:])):
        left, right = start / float(rate), end / float(rate)
        digest = hashlib.sha256(f"{rate}:{start}:{end}".encode()).hexdigest()[:16]
        result.append({"id": "seg-" + digest, "index": index, "start": left, "end": right,
                       "start_frame": start, "end_frame": end,
                       "role": "whole" if len(path) == 2 else "opening" if index == 0 else "ending" if index == len(path) - 2 else "middle",
                       "sentence_ids": [row["id"] for row in normalized if row["start"] < right - 1e-7 and row["end"] > left + 1e-7]})
    return result


def slice_transcript(rows, start, end):
    """Slice without estimating word times or losing punctuation at safe cuts."""
    start, end = _number(start), _number(end)
    if start < 0 or end <= start:
        _fail("invalid_edit_range", "请选择视频内有效的开始和结束时间。")
    result = []
    for row in _rows(rows):
        if row["start"] >= end - 1e-7 or row["end"] <= start + 1e-7:
            continue
        partial = row["start"] < start - 1e-7 or row["end"] > end + 1e-7
        words = row.pop("_words")
        if partial and words is None:
            _fail("unsafe_long_edit_split", "所选位置位于句子中间，且缺少准确字词时间，请选择句子之间的位置或重新识别字幕。")
        selected = [word for word in words or [] if word["start"] < end - 1e-7 and word["end"] > start + 1e-7]
        if any(word["start"] < start - 1e-7 or word["end"] > end + 1e-7 for word in selected):
            _fail("unsafe_long_edit_split", "所选位置位于正在说出的字词中间，请选择字词之间的位置。")
        if partial and not selected:
            continue
        if selected:
            row["text"] = row["text"][selected[0]["text_start"]:selected[-1]["text_end"]]
            local_words = []
            for item in selected:
                word = deepcopy(item["word"])
                word.setdefault("id", f"{row['id']}:word-{item['index'] + 1}")
                word.update(global_start=item["start"], global_end=item["end"],
                            start=max(0.0, item["start"] - start), end=item["end"] - start)
                local_words.append(word)
            row["words"] = local_words
        elif words is None:
            # Keep an unmapped whole sentence intact; unverified word annotations
            # cannot safely be consumed as measured local times.
            row.pop("words", None)
        row.update(global_start=row["start"], global_end=row["end"],
                   start=max(row["start"], start) - start, end=min(row["end"], end) - start)
        result.append(row)
    return result


def validate_target_range(plan, target):
    if not plan or not isinstance(target, dict):
        _fail("invalid_edit_range", "请选择视频内有效的开始和结束时间。")
    start, end = _number(target.get("start")), _number(target.get("end"))
    if start < 0 or end <= start or start < plan[0]["start"] - 1e-7 or end > plan[-1]["end"] + 1e-7:
        _fail("invalid_edit_range", "请选择视频内有效的开始和结束时间。")
    return start, end


def target_segments(plan, target):
    start, end = validate_target_range(plan, target)
    return [deepcopy(segment) for segment in plan if segment["start"] < end and segment["end"] > start]


def _path(source):
    path = Path(source).resolve()
    if not path.is_file():
        _fail("invalid_asset", "视频或音频文件不存在，请重新选择。")
    return path


def _run_output(target, config, stop, arguments, *, timeout=3600, verify=None):
    """Only a fresh temporary sibling is overwritten; publishing is no-clobber."""
    target = Path(target).resolve()
    if target.exists():
        _fail("output_exists", "目标文件已存在，请另存为新版本。")
    if stop.is_set():
        _fail("cancelled", "剪辑已取消。")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".long-edit-", suffix=target.suffix or ".mp4", dir=target.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        run_command([str(config.get("ffmpeg") or "ffmpeg"), "-hide_banner", "-nostdin", "-y", *arguments, str(temporary)],
                    cwd=target.parent, env=dict(os.environ), log=temporary.with_suffix(".log"),
                    stop=stop, timeout=timeout)
        if stop.is_set():
            _fail("cancelled", "剪辑已取消。")
        if not temporary.is_file() or temporary.stat().st_size == 0:
            _fail("invalid_output", "视频没有完整保存，请重新剪辑。")
        if verify is not None:
            verify(temporary)
        try:
            os.link(temporary, target)
        except FileExistsError:
            _fail("output_exists", "目标文件已存在，请另存为新版本。")
        return target
    except MediaFailure as exc:
        if stop.is_set():
            raise MediaFailure("cancelled", "剪辑已取消。") from exc
        raise
    finally:
        temporary.unlink(missing_ok=True)


def _encoding(width, height):
    return ["-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt",
            "yuv420p" if width % 2 == height % 2 == 0 else "yuv444p", "-movflags", "+faststart"]


def _stream_duration(stream):
    value = stream.get("duration")
    try:
        if value not in (None, "N/A"):
            result = float(value)
            if math.isfinite(result) and result > 0:
                return result
        tag = (stream.get("tags") or {}).get("DURATION")
        if tag:
            hours, minutes, seconds = tag.split(":")
            result = float(hours) * 3600 + float(minutes) * 60 + float(seconds)
            if math.isfinite(result) and result > 0:
                return result
    except (ValueError, TypeError):
        pass
    return None


def video_timeline_duration(path, config):
    """Picture-grid policy over shared track facts; retain the existing 100ms tail gate."""
    from .edit_media_clock import probe
    clock=probe(_path(path),str(config.get('ffprobe') or 'ffprobe'))
    video=clock['tracks'].get('video')
    if not video:_fail('invalid_asset','所选文件没有画面，请选择视频。')
    if video['start']-clock['origin']>1e-6:
        _fail('source_video_offset','原视频的声音与画面起点不一致，请先校对素材后继续。')
    audio=clock['tracks'].get('audio')
    if audio and audio['end']>video['end']+.1:
        _fail('source_audio_exceeds_video','原视频的声音比画面长，直接剪辑会截掉末尾声音，请先补齐画面或调整视频后重试。')
    return video['duration']


def _video_frames(path, config, stop):
    # Source directories can be read-only libraries; probes never write there.
    with tempfile.TemporaryDirectory(prefix="superip-long-edit-count-") as directory:
        output = Path(directory) / "frames.json"
        run_command([str(config.get("ffprobe") or "ffprobe"), "-v", "error", "-select_streams", "v:0",
                     "-count_frames", "-show_entries", "stream=nb_read_frames,avg_frame_rate", "-of", "json", str(path)],
                    cwd=directory, env=dict(os.environ), log=output, stop=stop, timeout=3600)
        try:
            stream = json.loads(output.read_text(encoding="utf-8"))["streams"][0]
            return int(stream["nb_read_frames"]), Fraction(stream["avg_frame_rate"])
        except (ValueError, KeyError, IndexError, ZeroDivisionError):
            _fail("invalid_edit_segments", "无法确认视频片段是否完整，请重新剪辑。")


def _verify_frames(path, expected, rate, config, stop):
    actual, actual_rate = _video_frames(path, config, stop)
    if actual != expected or abs(float(actual_rate - rate)) > 1e-6:
        _fail("edit_segment_frame_mismatch", "视频片段长度或帧率与原片不一致，请重新剪辑该段，已完成的其他片段会保留。")


def split_source(source, target, start, end, config, stop, fps=30):
    source, rate = _path(source), _rate(fps)
    info = probe_media(source, config.get("ffprobe") or "ffprobe")
    start, end = _number(start), _number(end)
    first, last = round(start * rate), round(end * rate)
    if start < 0 or end <= start or end > info["duration"] + 1 / float(rate) or last <= first or not info["has_video"]:
        _fail("invalid_edit_range", "请选择视频内有效的开始和结束时间。")
    filters = [f"[0:v]setpts=PTS-STARTPTS,fps={rate},trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS[v]"]
    maps = ["-map", "[v]"]
    if info["has_audio"]:
        filters.append(f"[0:a]asetpts=PTS-STARTPTS,atrim=start={first / float(rate):.12f}:end={last / float(rate):.12f},asetpts=PTS-STARTPTS[a]")
        maps += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    return _run_output(target, config, stop, ["-i", str(source), "-filter_complex", ";".join(filters), *maps,
        "-frames:v", str(last - first), *_encoding(info["width"], info["height"])],
        verify=lambda path: _verify_frames(path, last - first, rate, config, stop))


def split_narration(source, target, start, end, config, stop):
    # A frame boundary at 60 fps is also an exact 48 kHz sample boundary.
    first, last = round(start * 48000), round(end * 48000)
    return _run_output(target, config, stop, ["-i", str(_path(source)), "-map", "0:a:0",
        "-af", f"aresample=48000,apad=whole_len={last},atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS",
        "-c:a", "pcm_s16le"])


def concatenate_visuals(paths, target, config, stop, *, fps=30, frame_counts=None):
    rate = _rate(fps)
    if not paths:
        _fail("invalid_edit_segments", "没有可合并的视频片段。")
    paths = [_path(path) for path in paths]
    if frame_counts is not None:
        if len(frame_counts) != len(paths) or any(type(count) is not int or count < 1 for count in frame_counts):
            _fail("invalid_edit_segments", "视频分段长度无效，请重新剪辑。")
        for path, count in zip(paths, frame_counts):
            _verify_frames(path, count, rate, config, stop)
    infos = [probe_media(path, config.get("ffprobe") or "ffprobe") for path in paths]
    width, height = infos[0]["width"], infos[0]["height"]
    if any(not info["has_video"] or (info["width"], info["height"]) != (width, height) for info in infos):
        _fail("incompatible_edit_segments", "视频片段尺寸不一致，请使用相同画面尺寸重新剪辑。")
    args = [item for path in paths for item in ("-i", str(path))]
    filters = [f"[{index}:v]setpts=PTS-STARTPTS,fps={rate},setsar=1[v{index}]" for index in range(len(paths))]
    filters.append("".join(f"[v{index}]" for index in range(len(paths))) + f"concat=n={len(paths)}:v=1:a=0[v]")
    return _run_output(target, config, stop, [*args, "-filter_complex", ";".join(filters), "-map", "[v]", "-an", *_encoding(width, height)],
        verify=(lambda path: _verify_frames(path, sum(frame_counts), rate, config, stop)) if frame_counts is not None else None)


def assemble_audio(visuals, source, target, config, stop, *, fps=30, duration, sfx=(), music=None):
    """Keep a single continuous original voice; event tails span segment cuts."""
    visuals, source, rate = _path(visuals), _path(source), _rate(fps)
    duration = _number(duration)
    if duration <= 0:
        _fail("invalid_timeline", "视频时长无效，请重新读取视频。")
    info = probe_media(source, config.get("ffprobe") or "ffprobe")
    if not info["has_audio"]:
        _fail("missing_original_audio", "原视频没有声音，请选择带声音的视频。")
    if duration > info["duration"] + 1 / float(rate):
        _fail("invalid_timeline", "合并时长超出原视频，请重新读取视频。")
    _verify_frames(visuals, round(duration * rate), rate, config, stop)
    args = ["-i", str(visuals), "-i", str(source)]
    filters = [f"[1:a]asetpts=PTS-STARTPTS,atrim=duration={duration:.12f}[voice]"]
    labels = ["[voice]"]
    events = list(sfx or ())
    if music is not None:
        events.append({**music, "start": 0, "kind": "music"})
    for index, event in enumerate(events, start=2):
        path = _path(event["path"])
        digest = event.get("sha256")
        if digest:
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    _fail("asset_changed", "音效文件已变化，请重新选择。")
        start = _number(event.get("start", 0))
        offset = _number(event.get("offset", 0))
        volume = _number(event.get("volume", 1 if event.get("kind") == "show_audio" else .15 if event.get("kind") == "music" else .5))
        if start < 0 or start >= duration or offset < 0 or not 0 <= volume <= 5:
            _fail("invalid_edit_audio", "音效时间或音量无效，请调整后重试。")
        if event.get("kind") == "music" and event.get("loop", True):
            args += ["-stream_loop", "-1"]
        args += ["-i", str(path)]
        chain = f"[{index}:a]asetpts=PTS-STARTPTS,atrim=start={offset:.12f},asetpts=PTS-STARTPTS,volume={volume}"
        highpass = _number(event.get("highpass_hz", 0))
        if highpass < 0 or highpass > 20000:
            _fail("invalid_edit_audio", "音效设置无效，请调整后重试。")
        if highpass:
            chain += f",highpass=f={highpass}"
        if event.get("kind") == "music":
            fade = min(_number(event.get("fade_seconds", 1)), duration / 2)
            if fade < 0:
                _fail("invalid_edit_audio", "配乐淡入淡出时间无效，请调整后重试。")
            if fade:
                chain += f",afade=t=in:st=0:d={fade:.12f},afade=t=out:st={duration - fade:.12f}:d={fade:.12f}"
        # Sample units work on older supported FFmpeg versions too; seconds
        # suffixes may silently be read as milliseconds by those releases.
        chain += f",aresample=48000,adelay=delays={round(start * 48000)}S:all=1[fx{index}]"
        filters.append(chain)
        labels.append(f"[fx{index}]")
    if len(labels) > 1:
        filters.append("".join(labels) + f"amix=inputs={len(labels)}:normalize=0:duration=first,atrim=duration={duration:.12f}[audio]")
    else:
        filters.append("[voice]anull[audio]")
    return _run_output(target, config, stop, [*args, "-filter_complex", ";".join(filters), "-map", "0:v:0", "-map", "[audio]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{duration:.12f}", "-movflags", "+faststart"],
        verify=lambda path: _verify_frames(path, round(duration * rate), rate, config, stop))


def combine_segments(parts, source, target, config, stop, *, fps=30, duration, sfx=(), music=None, frame_counts=None):
    if frame_counts is not None:
        if any(type(count) is not int or count < 1 for count in frame_counts) or sum(frame_counts) != round(_number(duration) * _rate(fps)):
            _fail("invalid_edit_segments", "分段总时长与原视频不一致，请重新读取视频后剪辑。")
    target = Path(target).resolve()
    if target.exists():
        _fail("output_exists", "目标文件已存在，请另存为新版本。")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".long-edit-join-", dir=target.parent) as directory:
        visuals = concatenate_visuals(parts, Path(directory) / "visuals.mp4", config, stop, fps=fps, frame_counts=frame_counts)
        return assemble_audio(visuals, source, target, config, stop, fps=fps, duration=duration, sfx=sfx, music=music)
