"""Compose verified local clips before the editable Hypit typography pass."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
import shutil
import subprocess
import uuid
from xml.sax.saxutils import escape

from .media_runner import MediaFailure, child_options, media_input_path, probe_media, terminate_tree


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stream_duration(path, selector, ffprobe):
    try:
        result = subprocess.run([ffprobe, "-v", "error", "-select_streams", selector,
            "-show_entries", "stream=duration", "-of", "json", media_input_path(path)],
            capture_output=True, timeout=30, check=True, **child_options())
        import json
        duration = float(json.loads(result.stdout)["streams"][0]["duration"])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError()
        return duration
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        raise MediaFailure("invalid_duration", "无法确认素材画面或声音的实际时长，请检查视频文件。") from exc


def local_plan(source, duration, title, *, width=720, height=1280):
    """Only known local filenames enter markup; user text is XML-escaped."""
    if source not in {"reference.mp4", "presenter.mp4", "composition-source.mp4"}:
        raise ValueError("unsupported composition source")
    frames = max(1, math.floor(duration * 25))
    heading = escape(title.strip()[:26])
    markup = f'''<?svml using="@hypit/markup@1"?>
<svml>
<import as="time" from="@hypit/timeline-author@1"/>
<import as="spatial" from="@hypit/spatial@1"/>
<import as="asset" from="@hypit/media@1"/>
<import as="pipeline" from="@hypit/media-operations@1"/>
<import as="visual" from="@hypit/visual-track@1"/>
<import as="audio" from="@hypit/audio-track@1"/>
<import as="text" from="@hypit/text-fine@1"/>
<import as="film" from="@hypit/film@1"/>
<import as="render" from="@hypit/html-video@1"/>
<import as="look" source="./remix-look.svs"/>
<time:Clock id="clock" frame-rate="25"/>
<time:Timeline id="program" clock={{clock}} end="whole.end"><time:Window id="whole" from="0f" until="{frames}f"/></time:Timeline>
<spatial:Canvas id="canvas" width="{width}" height="{height}"/>
<spatial:Frame id="picture" within={{canvas.bounds}} left="0px" top="0px" right="{width}px" bottom="{height}px"/>
<spatial:Frame id="heading" within={{canvas.bounds}} left="32px" top="64px" right="{width-32}px" bottom="180px"/>
<asset:Video id="source" src="./{source}"/>
<asset:Font id="font" src="./font.ttf" weight="400" style="normal"/>
<pipeline:Normalize id="normalized" source={{source}} clock={{clock}} video="primary-moving" audio="default" span-authority="video"/>
<visual:Track id="footage" timeline={{program.timeline}}><visual:Clip id="picture-item" frame={{picture}} media={{normalized.media}} during={{program.whole}} z="0" fit="cover"/></visual:Track>
<audio:Track id="voice" timeline={{program.timeline}}><audio:Clip id="voice-item" source={{normalized.media}} during={{program.whole}}/></audio:Track>
<text:Style id="title-style" recipe={{look.text.title}} font={{font}}><text:Stroke color="#151715" width="3" placement="outside"/><text:Fill color="#FFFFFF"/></text:Style>
<text:Flow id="title" within={{heading}} style={{title-style}} timeline={{program.timeline}} during={{program.whole}} z="10" align="center" block-align="center">{heading}</text:Flow>
<film:Film id="main" canvas={{canvas.canvas}} timeline={{program.timeline}} appearance={{look.film.main}}><film:Track source={{footage.visual}}/><film:Track source={{voice.audio}}/><film:Track source={{title.visual}}/></film:Film>
<render:Video id="final" composition={{main.composition}} timeline={{program.timeline}}/>
</svml>'''
    return markup, {"remix-look.svs": '<?svml using="@hypit/recipe@1"?>\n<sheet version="1">\nfilm.main { background: #191B1B; }\ntext.title { size: 38; weight: 400; }\n</sheet>\n'}


def _command(arguments, stop, valid, directory):
    process = None
    try:
        process = subprocess.Popen(arguments, cwd=str(directory), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **child_options())
        deadline = __import__("time").monotonic() + 600
        while process.poll() is None:
            if stop.wait(.2) or not valid():
                raise MediaFailure("interrupted", "视频合成已停止，已生成的素材会保留。")
            if __import__("time").monotonic() > deadline:
                raise MediaFailure("composition_timeout", "整理视频素材超时，已生成的素材会保留，请重试合成。")
        if process.returncode:
            raise MediaFailure("composition_failed", "无法整理视频片段，请检查素材和视频合成环境后重试。")
    except OSError as exc:
        raise MediaFailure("runtime_unavailable", "无法启动视频合成，请检查 FFmpeg 设置。") from exc
    finally:
        if process and process.poll() is None:
            terminate_tree(process)


def compose_clips(directory, clips, presenter, config, stop, valid):
    """Use actual source lengths; never loop, stretch, or invent an absent clip.

    With a presenter, its original full audio is authoritative. Generated shots
    cover the opening in order, and the presenter's remaining footage fills the
    rest. Without a presenter, retain each shot's audio (silence when absent).
    """
    directory = Path(directory)
    work = directory / ("compose-" + uuid.uuid4().hex)
    work.mkdir(parents=True)
    ffmpeg, ffprobe = config["ffmpeg"], config["ffprobe"]
    host = probe_media(presenter, ffprobe) if presenter else None
    if host and not host["has_audio"]:
        raise MediaFailure("presenter_audio_missing", "所选数字人视频没有声音，请换一段带口播的视频。")
    if host:
        video_duration = stream_duration(presenter, "v:0", ffprobe)
        audio_duration = stream_duration(presenter, "a:0", ffprobe)
        if abs(video_duration - audio_duration) > .3:
            raise MediaFailure("presenter_audio_incomplete", "数字人视频的画面与声音时长不一致，请检查或重新选择口播视频。")
        host["duration"] = video_duration
    target_frames = math.floor(host["duration"] * 25) if host else None
    parts, used = [], 0
    # Keep the presenter as the opening shot when no new footage was selected.
    sources = list(clips)
    if not sources and not presenter:
        raise MediaFailure("clips_required", "请先生成镜头或选择已完成的数字人视频。")
    for item in sources:
        path = Path(item["path"])
        if digest(path) != item["sha256"]:
            raise MediaFailure("input_changed", "视频片段已变化，请重新读取素材后合成。")
        info = probe_media(path, ffprobe)
        if not info["has_video"]:
            raise MediaFailure("invalid_clip", "生成结果不包含视频画面。")
        info["duration"] = stream_duration(path, "v:0", ffprobe)
        frames = math.floor(info["duration"] * 25)
        if target_frames is not None:
            frames = min(frames, target_frames - used)
        if frames <= 0:
            break
        parts.append((path, info, 0, frames))
        used += frames
    if presenter and used < target_frames:
        parts.append((Path(presenter), host, used / 25, target_frames - used))
        used = target_frames
    if not parts:
        raise MediaFailure("invalid_duration", "素材时长不足，无法制作视频。")
    width, height = (720, 1280) if parts[0][1]["height"] >= parts[0][1]["width"] else (1280, 720)
    try:
        for index, (path, info, offset, frames) in enumerate(parts):
            audio = info["has_audio"] and not presenter
            args = [ffmpeg, "-y", "-v", "error", "-ss", str(offset), "-i", media_input_path(path)]
            if not audio:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            args += ["-map", "0:v:0", "-map", "0:a:0" if audio else "1:a:0", "-vf",
                     f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=25",
                     "-t", str(frames / 25), "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                     "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-ac", "2",
                     "-video_track_timescale", "12800", "-movflags", "+faststart", str(work / f"part-{index}.mp4")]
            _command(args, stop, valid, work)
        listing = work / "parts.txt"
        listing.write_text("".join(f"file 'part-{i}.mp4'\n" for i in range(len(parts))), encoding="utf-8")
        combined = work / "combined.mp4"
        _command([ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                  "-c", "copy", "-movflags", "+faststart", str(combined)], stop, valid, work)
        final = work / "source.mp4"
        if presenter:
            _command([ffmpeg, "-y", "-v", "error", "-i", str(combined), "-i", media_input_path(presenter),
                      "-map", "0:v:0", "-map", "1:a:0", "-t", str(used / 25), "-c:v", "copy",
                      "-c:a", "aac", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(final)], stop, valid, work)
        else:
            combined.replace(final)
        info = probe_media(final, ffprobe)
        if not info["has_video"] or not info["has_audio"] or abs(info["duration"] - used / 25) > .3:
            raise MediaFailure("invalid_composition", "视频片段的时长或声音不完整，请检查素材后重试。")
        if abs(stream_duration(final, "v:0", ffprobe) - stream_duration(final, "a:0", ffprobe)) > .3:
            raise MediaFailure("invalid_composition", "合成视频的画面与声音时长不一致，请检查素材后重试。")
        if stop.is_set() or not valid():
            raise MediaFailure("interrupted", "视频合成已停止，已生成的素材会保留。")
        target = directory / "composition-source.mp4"
        final.replace(target)
        return {**info, "sha256": digest(target), "size": target.stat().st_size,
                "audio_source": "presenter" if presenter else "generated", "clip_ids": [c["shot_id"] for c in clips]}
    finally:
        # Only our private temporary directory; completed inputs are preserved.
        shutil.rmtree(work, ignore_errors=True)
