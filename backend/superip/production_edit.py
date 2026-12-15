"""Deterministic, local FFmpeg editing. Callers own jobs, authorization and storage.

All external assets are copied into the job directory before use. User text is
read through drawtext textfiles with expansion disabled, never interpolated into
a filter expression. SRT files retain the exact, validated timing for inspection.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
from threading import Event
import unicodedata

from .ffmpeg_filters import filter_graph_args
from .media_runner import MediaFailure, probe_media, run_command, timestamp
from .video_asr import AsrFailure, transcribe


CAPABILITIES = {
    "captions": True, "titles": True, "bgm_loop": True, "volume": True,
    "remove_silence": True, "caption_overlays": ["image", "video"],
    "overlay_mode": "full_frame", "templates": ["none", "clean", "warm", "outline"],
    "automatic_music": False, "semantic_material_matching": False,
}


def _number(value, name, low, high):
    if isinstance(value, bool):
        raise MediaFailure("invalid_input", f"{name}必须为数字")
    try:
        result = float(value)
    except (ValueError, TypeError) as exc:
        raise MediaFailure("invalid_input", f"{name}必须为数字") from exc
    if not math.isfinite(result) or not low <= result <= high:
        raise MediaFailure("invalid_input", f"{name}必须在 {low:g} 至 {high:g} 之间")
    return result


def _color(value):
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise MediaFailure("invalid_input", "颜色必须为 #RRGGBB")
    return value


def _text(value, name, *, optional=False):
    if not isinstance(value, str) or (not optional and not value.strip()):
        raise MediaFailure("invalid_input", f"{name}不能为空")
    if len(value) > 4000 or any(ord(c) < 32 and c not in "\n\r\t" for c in value):
        raise MediaFailure("invalid_input", f"{name}过长或含无效控制字符")
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def _cancel(stop):
    if stop.is_set():
        raise MediaFailure("cancelled", "制作任务已取消")


def _run(args, workdir, config, stop, *, log="render.log", timeout=1800):
    _cancel(stop)
    try:
        run_command(args, cwd=workdir, env=None, log=workdir / log,
                    stop=stop, timeout=timeout)
    except MediaFailure as exc:
        if stop.is_set() or exc.code == "interrupted":
            raise MediaFailure("cancelled", "制作任务已取消") from exc
        raise
    _cancel(stop)


def _freeze(asset, workdir, name, stop):
    if not isinstance(asset, dict) or not isinstance(asset.get("path"), str):
        raise MediaFailure("invalid_asset", "请选择存在的本地素材")
    source = Path(asset["path"]).expanduser()
    if not source.is_absolute() or not source.is_file():
        raise MediaFailure("invalid_asset", "素材必须为存在的本地文件绝对路径")
    before = source.stat()
    target = workdir / (name + source.suffix.lower())
    if target.resolve() == source.resolve():
        raise MediaFailure("invalid_asset", "输入素材不能与任务临时文件重名")
    digest = hashlib.sha256()
    with source.open("rb") as src, target.open("wb") as dst:
        while chunk := src.read(1024 * 1024):
            _cancel(stop)
            digest.update(chunk)
            dst.write(chunk)
    after = source.stat()
    if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
        raise MediaFailure("asset_changed", "复制期间素材已变化，请重新生成")
    actual_hash = digest.hexdigest()
    if asset.get("sha256") and str(asset["sha256"]).lower() != actual_hash:
        raise MediaFailure("asset_changed", "素材内容与已保存版本不同，请重新选择")
    return target, actual_hash


def _prepare_font(font, workdir):
    """Resolve a real CJK font, including deterministic common name aliases."""
    aliases = {
        "Microsoft YaHei": "msyh.ttc", "微软雅黑": "msyh.ttc",
        "SimHei": "simhei.ttf", "黑体": "simhei.ttf",
        "SimSun": "simsun.ttc", "宋体": "simsun.ttc",
    }
    value = str(font or "Microsoft YaHei")
    candidate = Path(value).expanduser()
    if candidate.is_absolute():
        choices = [candidate]
    elif value in aliases:
        choices = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / aliases[value]]
        if not font:
            choices += [Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
                        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")]
    else:
        raise MediaFailure("font_unavailable", "请选择已安装的中文字体或字体文件绝对路径")
    resolved = next((p.resolve() for p in choices if p.is_file()), None)
    if resolved is None or resolved.suffix.lower() not in (".ttf", ".ttc", ".otf"):
        raise MediaFailure("font_unavailable", "所选中文字体文件不存在")
    local = workdir / ("font" + resolved.suffix.lower())
    if local.resolve() != resolved:
        shutil.copyfile(resolved, local)
    return local.name, str(resolved)


def _wrap(text, width, font_size):
    """Conservative CJK/Latin line width, preserving explicit newlines."""
    capacity = max(1, int(width / font_size))
    lines = []
    for line in text.split("\n"):
        current, length = "", 0.0
        for char in line:
            size = 1.0 if unicodedata.east_asian_width(char) in "WF" else 0.62
            if current and length + size > capacity:
                lines.append(current)
                current, length = "", 0.0
            current += char
            length += size
        lines.append(current)
    return "\n".join(lines)


def _drawtext(workdir, name, text, font, size, color, outline, outline_color, x, y, enable=""):
    target = workdir / (name + ".txt")
    target.write_text(text, encoding="utf-8")
    # Only controlled relative filenames and validated numeric/color values enter filters.
    result = (f"drawtext=fontfile={font}:textfile={target.name}:expansion=none:"
              f"fontsize={size:g}:fontcolor={color}:borderw={outline:g}:"
              f"bordercolor={outline_color}:line_spacing={max(1, size * .16):g}:x={x}:y={y}")
    return result + (f":enable='{enable}'" if enable else "")


def validate_segments(segments, duration):
    if not isinstance(segments, list) or len(segments) > 1000:
        raise MediaFailure("invalid_alignment", "字幕必须为列表，最多 1000 行")
    result, ids, previous = [], set(), 0.0
    for index, raw in enumerate(segments):
        if not isinstance(raw, dict):
            raise MediaFailure("invalid_alignment", "字幕行格式无效")
        start = _number(raw.get("start"), "字幕开始时间", 0, duration)
        end = _number(raw.get("end"), "字幕结束时间", 0, duration)
        if end <= start or start < previous - .001:
            raise MediaFailure("invalid_alignment", "字幕时间必须递增、不重叠且结束晚于开始")
        text = _text(raw.get("text"), "字幕文字")
        sid = str(raw.get("id", index + 1))
        if not sid or len(sid) > 200 or sid in ids:
            raise MediaFailure("invalid_alignment", "字幕行 ID 必须唯一且非空")
        row = {"id": sid, "start": start, "end": end, "text": text}
        if raw.get("overlay") is not None:
            overlay = raw["overlay"]
            if not isinstance(overlay, dict) or overlay.get("kind") not in ("image", "video"):
                raise MediaFailure("invalid_asset", "字幕素材必须为图片或视频")
            row["overlay"] = dict(overlay)
        result.append(row)
        previous = end
        ids.add(sid)
    return result


def _save_subtitles(segments, workdir):
    content = [f"{i + 1}\n{timestamp(s['start'])} --> {timestamp(s['end'])}\n{s['text']}\n"
               for i, s in enumerate(segments)]
    (workdir / "captions.srt").write_text("\n".join(content), encoding="utf-8")
    (workdir / "captions.json").write_text(json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8")


def generate_captions(inputs: dict, workdir: Path, config: dict, stop: Event, progress) -> dict:
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    edit = inputs.get("edit", inputs)
    progress("校验字幕来源", 5)
    video, digest = _freeze(edit.get("video"), workdir, "caption-source", stop)
    info = probe_media(video, config.get("ffprobe") or "ffprobe")
    provided = edit.get("captions") or inputs.get("segments")
    timestamp_adjustments = []
    if provided:
        segments = validate_segments(provided, info["duration"])
        backend = "existing_alignment"
    else:
        if not info["has_audio"]:
            raise MediaFailure("missing_audio", "当前视频没有音轨，无法生成字幕")
        progress('正在用云语音识别语音和时间戳', 20)
        try:
            transcript = transcribe(video, workdir / "asr", stop, config=config)
        except AsrFailure as exc:
            raise MediaFailure(exc.code, exc.message, details=exc.details) from exc
        # ASR end timestamps can quantize just beyond the media boundary. Validate
        # before clipping, then revalidate strictly; transcript data stays intact.
        # One ULP covers float addition rounding at the inclusive 100 ms limit.
        asr_limit = math.nextafter(info["duration"] + .1, math.inf)
        segments = validate_segments(transcript["segments"], asr_limit)
        if segments and segments[-1]["end"] > info["duration"]:
            last = segments[-1]
            timestamp_adjustments.append({"id": last["id"], "field": "end",
                                          "before": last["end"], "after": info["duration"],
                                          "reason": "asr_end_quantization"})
            last["end"] = info["duration"]
        segments = validate_segments(segments, info["duration"])
        backend = transcript["backend"]
    if not segments:
        raise MediaFailure("empty_transcript", "未获得有效字幕时间戳")
    _cancel(stop)
    _save_subtitles(segments, workdir)
    progress("字幕时间戳已保存", 100)
    return {"segments": segments, "backend": backend, "source_sha256": digest,
            "duration": info["duration"], "path": str(workdir / "captions.json"),
            "timestamp_adjustments": timestamp_adjustments}


def _keep_intervals(log, duration):
    silences, opened = [], None
    for match in re.finditer(r"silence_(start|end):\s*(-?[\d.]+)", log):
        value = min(duration, max(0.0, float(match.group(2))))
        if match.group(1) == "start":
            opened = value
        elif opened is not None:
            silences.append((opened, value))
            opened = None
    if opened is not None:
        silences.append((opened, duration))
    kept, cursor = [], 0.0
    for start, end in silences:
        # Keep 80 ms on each spoken boundary to avoid harsh consonant cuts.
        cut_start = start + (.08 if start > 0 else 0)
        cut_end = end - (.08 if end < duration else 0)
        if cut_end <= cut_start:
            continue
        if cut_start - cursor > .02:
            kept.append((cursor, cut_start))
        cursor = max(cursor, cut_end)
    if duration - cursor > .02:
        kept.append((cursor, duration))
    if not kept:
        raise MediaFailure("empty_audio", "视频全部为静音，无法剪除气口")
    if len(kept) > 300:
        raise MediaFailure("too_many_cuts", "静音切点超过 300 个，请分段处理")
    return kept


def _remap_segments(segments, intervals):
    result, offset = [], 0.0
    for left, right in intervals:
        for row in segments:
            start, end = max(left, row["start"]), min(right, row["end"])
            if end - start >= .01:
                item = {**row, "original_id": row["id"],
                        "start": round(offset + start - left, 6),
                        "end": round(offset + end - left, 6),
                        "overlay_offset": round(start - row["start"], 6)}
                result.append(item)
        offset += right - left
    counts = {}
    for item in result:
        sid = item["id"]
        counts[sid] = counts.get(sid, 0) + 1
        if counts[sid] > 1:
            item["id"] = f"{sid}:part{counts[sid]}"
    return result


def render_edit(inputs: dict, workdir: Path, config: dict, stop: Event, progress) -> dict:
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    edit = inputs.get("edit", inputs)
    ffmpeg, ffprobe = config.get("ffmpeg") or "ffmpeg", config.get("ffprobe") or "ffprobe"
    progress("校验并保存剪辑输入", 5)
    source, digest = _freeze(edit.get("video"), workdir, "source", stop)
    info = probe_media(source, ffprobe)
    if not info["has_video"]:
        raise MediaFailure("missing_video", "剪辑输入必须包含视频流")
    width, height, duration = info["width"], info["height"], info["duration"]
    segments = validate_segments(edit.get("captions", []), duration)
    voice = _number(edit.get("voice_volume", 1), "人声音量", 0, 5)
    music = _number(edit.get("bgm_volume", .3), "背景音乐音量", 0, 5)
    if not isinstance(edit.get("remove_silence", False), bool):
        raise MediaFailure("invalid_input", "剪气口必须为开关值")
    template = edit.get("template", "none")
    if template not in CAPABILITIES["templates"]:
        raise MediaFailure("invalid_input", "剪辑模板无效")
    style = edit.get("style") or {}
    if not isinstance(style, dict):
        raise MediaFailure("invalid_input", "字幕样式格式无效")
    size = _number(style.get("font_size", max(16, width * .045)), "字幕字号", 8, 300)
    color = _color(style.get("color", "#FFE074" if template == "warm" else "#FFFFFF"))
    outline_color = _color(style.get("outline_color", "#121212"))
    outline = _number(style.get("outline_width", 4 if template == "outline" else 2), "描边宽度", 0, 20)
    position = style.get("position", "bottom")
    if position not in ("bottom", "middle", "top"):
        raise MediaFailure("invalid_input", "字幕位置无效")
    title, subtitle = _text(edit.get("title", ""), "主标题", optional=True), _text(edit.get("subtitle", ""), "副标题", optional=True)
    font, font_path = _prepare_font(style.get("font"), workdir) if segments or title or subtitle else (None, None)
    intervals = [(0, duration)]
    if edit.get("remove_silence", False):
        if not info["has_audio"]:
            raise MediaFailure("missing_audio", "没有音轨，无法检测并剪除气口")
        progress("检测静音区间", 15)
        _run([ffmpeg, "-y", "-hide_banner", "-nostdin", "-i", source, "-vn", "-af",
              "silencedetect=noise=-35dB:d=0.45", "-f", "null", "-"], workdir, config, stop, log="silence.log")
        intervals = _keep_intervals((workdir / "silence.log").read_text(encoding="utf-8", errors="replace"), duration)
        segments = _remap_segments(segments, intervals)
    target_duration = sum(end - start for start, end in intervals)
    _save_subtitles(segments, workdir)
    graph, inputs_args = [], ["-i", source]
    if intervals != [(0, duration)]:
        labels = []
        for index, (start, end) in enumerate(intervals):
            graph += [f"[0:v]trim=start={start:.6f}:end={end:.6f},setpts=PTS-STARTPTS[v{index}]",
                      f"[0:a]atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS[a{index}]"]
            labels += [f"[v{index}][a{index}]"]
        graph.append("".join(labels) + f"concat=n={len(intervals)}:v=1:a=1[basev][basea]")
        video_label, audio_label = "basev", "basea"
    else:
        video_label, audio_label = "0:v", "0:a"
    index = 1
    for row in segments:
        if not row.get("overlay"):
            continue
        asset = row["overlay"]
        path, _ = _freeze(asset, workdir, f"overlay-{index}", stop)
        if asset["kind"] == "video":
            overlay_info = probe_media(path, ffprobe)
            if not overlay_info["has_video"]:
                raise MediaFailure("invalid_asset", "绑定的素材没有视频流")
            inputs_args += ["-stream_loop", "-1", "-i", path]
        else:
            inputs_args += ["-loop", "1", "-i", path]
        offset = row.get("overlay_offset", 0)
        graph.append(f"[{index}:v]trim=start={offset:.6f}:duration={row['end']-row['start']:.6f},"
                     f"setpts=PTS-STARTPTS+{row['start']:.6f}/TB,"
                     f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1[ov{index}]")
        graph.append(f"[{video_label}][ov{index}]overlay=0:0:eof_action=pass:"
                     f"enable='gte(t,{row['start']:.6f})*lt(t,{row['end']:.6f})'[over{index}]")
        video_label = f"over{index}"
        index += 1
    filters = []
    if template == "clean":
        filters.append(f"drawbox=x=0:y=ih*0.82:w=iw:h=ih*0.18:color=black@0.25:t=fill")
    margin = max(12, height * .06)
    y = {"bottom": f"h-text_h-{margin:g}", "middle": "(h-text_h)/2", "top": f"{margin:g}"}[position]
    for number, row in enumerate(segments):
        filters.append(_drawtext(workdir, f"caption-{number}", _wrap(row["text"], width * .88, size),
                                font, size, color, outline, outline_color, "(w-text_w)/2", y,
                                f"gte(t,{row['start']:.6f})*lt(t,{row['end']:.6f})"))
    for number, text in enumerate((title, subtitle)):
        if text:
            title_size = width * (.075 if number == 0 else .053)
            filters.append(_drawtext(workdir, f"title-{number}", _wrap(text, width * .90, title_size),
                                    font, title_size, "#FFE074" if template == "warm" else "#FFFFFF",
                                    outline, outline_color, "(w-text_w)/2", f"{height * (.075 if number == 0 else .19):g}"))
    filters += ["pad=ceil(iw/2)*2:ceil(ih/2)*2", "setsar=1", "format=yuv420p"]
    graph.append(f"[{video_label}]" + ",".join(filters) + "[vout]")
    has_audio = info["has_audio"]
    if has_audio:
        graph.append(f"[{audio_label}]volume={voice:g}[voice]")
        audio_label = "voice"
    if edit.get("bgm"):
        bgm, _ = _freeze(edit["bgm"], workdir, "bgm", stop)
        if not probe_media(bgm, ffprobe)["has_audio"]:
            raise MediaFailure("invalid_asset", "背景音乐文件没有音频流")
        inputs_args += ["-stream_loop", "-1", "-i", bgm]
        graph.append(f"[{index}:a]atrim=duration={target_duration:.6f},asetpts=PTS-STARTPTS,volume={music:g}[music]")
        if has_audio:
            graph.append("[voice][music]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.97:level=0:attack=1[aout]")
        else:
            graph.append("[music]alimiter=limit=0.97:level=0:attack=1[aout]")
        has_audio, audio_label = True, "aout"
    if has_audio:
        # Container audio can be slightly shorter than video; retain video duration.
        graph.append(f"[{audio_label}]apad,atrim=duration={target_duration:.6f}[audiofinal]")
    (workdir / "edit-filter.txt").write_text(";\n".join(graph), encoding="utf-8")
    output = workdir / "edited.mp4"
    args = [ffmpeg, "-y", "-hide_banner", "-nostdin", *inputs_args,
            *filter_graph_args(ffmpeg, "edit-filter.txt", ";\n".join(graph)), "-map", "[vout]"]
    if has_audio:
        args += ["-map", "[audiofinal]", "-c:a", "aac", "-b:a", "192k"]
    args += ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-t", f"{target_duration:.6f}",
             "-movflags", "+faststart", output]
    progress("合成字幕、标题、素材与音乐", 35)
    _run(args, workdir, config, stop, timeout=max(1800, duration * 12))
    progress("完整解码验证成片", 90)
    result = probe_media(output, ffprobe)
    if not result["has_video"] or result["has_audio"] != has_audio or abs(result["duration"] - target_duration) > .25:
        raise MediaFailure("invalid_output", "剪辑结果不完整或无法播放，请重新生成")
    _run([ffmpeg, "-v", "error", "-xerror", "-err_detect", "explode", "-i", output,
          "-map", "0:v:0", "-map", "0:a:0?", "-f", "null", "-"], workdir, config, stop,
         timeout=max(300, duration * 3))
    progress("剪辑成片已完成", 100)
    return {"path": str(output), **result, "segments": segments, "source_sha256": digest,
            "font_path": font_path, "removed_duration": round(duration - target_duration, 6),
            "kept_intervals": [{"start": a, "end": b} for a, b in intervals],
            "capabilities": CAPABILITIES, "template": template}
