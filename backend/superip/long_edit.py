"""Durable whole-video coordination around independent native editing engines.

Only explicit service submissions enter this module. Reading a manifest never
starts a model. Segment projects and completed files survive failed attempts.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import shutil
import threading
import time
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .media_runner import MediaFailure, probe_media, verify_video_decode

MAX_SOURCE_SECONDS = 1800
SEGMENT_MAX_SECONDS = 180
TARGET_SEGMENT_SECONDS = 60
MANIFEST = "long-edit.json"
FINISHED = "long-edit.finished"
_locks_guard = threading.Lock()
_analysis_locks = {}


class TargetTimeRange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError("End must follow start")
        return self


def capabilities():
    return {"max_seconds": MAX_SOURCE_SECONDS, "supports_segmentation": True,
            "segment_max_seconds": SEGMENT_MAX_SECONDS,
            "target_segment_seconds": TARGET_SEGMENT_SECONDS}


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    from .atomic_json import replace_with_retry
    replace_with_retry(temp, path)


def now():
    return datetime.now(timezone.utc).isoformat()


def _check(stop):
    if stop.is_set():
        raise MediaFailure("cancelled", "剪辑已停止，已完成的片段和工程已保留")


def _safe(root, relative):
    root = Path(root).resolve()
    value = Path(relative)
    if value.is_absolute() or ".." in value.parts:
        raise MediaFailure("edit_cache_changed", "剪辑文件位置已变化，请重新剪辑")
    target = root / value
    if not target.resolve().is_relative_to(root) or any(p.is_symlink() for p in (target, *target.parents) if p.is_relative_to(root)):
        raise MediaFailure("edit_cache_changed", "剪辑文件位置已变化，请重新剪辑")
    return target


def _copy(source, target, digest=None):
    source, target = Path(source), Path(target)
    if not source.is_file() or source.is_symlink() or (digest and sha(source) != digest):
        raise MediaFailure("input_changed", "原视频或已完成片段已变化，请重新选择")
    expected = digest or sha(source)
    if target.exists():
        if target.is_symlink() or not target.is_file() or sha(target) != expected:
            raise MediaFailure("edit_cache_changed", "已有剪辑文件校验未通过，请保留工程并重新剪辑")
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + "." + uuid4().hex + ".tmp")
    shutil.copyfile(source, temp)
    if sha(temp) != expected:
        raise MediaFailure("input_changed", "复制过程中视频已变化，请重新选择")
    temp.replace(target)
    return target


def _identity(user, job, digest):
    inputs = job["_runner_inputs"]
    options = {key: inputs.get(key) for key in ("engine", "effect_id", "effect_revision", "instruction",
               "target_time_range", "subtitle_options", "style", "title", "subtitle", "music", "bgm",
               "voice_volume", "bgm_volume", "remove_silence", "brand", "source_title", "text",
               "article_long", "article_source", "required_article_images") if key in inputs}
    dependencies = {key: deepcopy(inputs.get(key)) for key in ("visual_candidates", "music_candidates", "studio_context", "source_guard")}
    return {"schema": 1, "owner": str(user), "project_id": job.get("project_id"),
            "source_job_id": job.get("source_job_id"), "source_version": job.get("source_version"),
            "source_guard": job.get("source_guard"), "source_sha256": digest,
            "method": job.get("_edit_method_snapshot") or job.get("_effect") or job.get("_edit_method"),
            "options": options,
            "dependencies_sha256": hashlib.sha256(json.dumps(dependencies, sort_keys=True, ensure_ascii=False).encode()).hexdigest()}


def compatible(previous, identity):
    return all(previous.get(key) == identity.get(key) for key in
               ("owner", "project_id", "source_job_id", "source_version", "source_guard", "source_sha256", "method"))


def _timing(app, user, source, inputs, config, stop):
    from .editing_speech_timing import transcribe_timed
    from .prepared_speech import prepared_timing
    supplied = prepared_timing(inputs, source=source)
    if supplied is not None:
        if not supplied:
            raise MediaFailure("transcript_required", "当前视频缺少可用的口播文字，请先完成转写")
        return deepcopy(supplied)
    # Owner-scoped content cache is shared across selected methods, never across
    # members. Provider credentials/configurations are not serialized here.
    signature = {}  # Preserve the existing cloud cache identity; no local runtime probing.
    key = hashlib.sha256(json.dumps([sha(source), signature], sort_keys=True).encode()).hexdigest()
    owner = hashlib.sha256(str(user).encode()).hexdigest()[:24]
    cache = app.state.settings.data_dir / "editing-analysis" / owner / key
    with _locks_guard:
        lock = _analysis_locks.setdefault(str(cache), threading.Lock())
    while not lock.acquire(timeout=.25):
        _check(stop)
    try:
        _check(stop)
        record = cache / "completed.json"
        if record.is_file():
            saved = read(record)
            if saved.get("key") == key and saved.get("rows_sha256") == sha(cache / "rows.json"):
                return read(cache / "rows.json")
            raise MediaFailure("edit_cache_changed", "口播时间文件校验未通过，请重新准备转写")
        cache.mkdir(parents=True, exist_ok=True)
        rows = transcribe_timed(source, cache / ("attempt-" + uuid4().hex), stop, config=config)
        write(cache / "rows.json", rows)
        write(record, {"key": key, "rows_sha256": sha(cache / "rows.json")})
        return rows
    finally:
        lock.release()


def public_state(manifest):
    rows = []
    for part in manifest.get("segments", []):
        row = {key: deepcopy(part[key]) for key in ("id", "index", "start", "end", "role", "status", "progress", "error") if key in part}
        if (part.get("result") or {}).get("project_unavailable"):
            row["project_unavailable"] = True
        rows.append(row)
    complete = sum(row.get("status") == "succeeded" for row in rows)
    return {"schema": 1, "status": manifest.get("status", "preparing"),
            "source_duration": manifest.get("source_duration"), "segments": rows,
            "completed_segments": complete, "total_segments": len(rows),
            "failed_segments": sum(row.get("status") in {"failed", "interrupted"} for row in rows),
            "resumable": manifest.get("status") in {"failed", "interrupted", "cancelled"}}


def _cached(directory, part, *, for_revision=False):
    record = part.get("result")
    if not record:
        return None
    media = [record["video"], *record.get("stems", [])]
    if for_revision:
        if record.get("project_unavailable"):
            raise MediaFailure("edit_project_unavailable", "原编辑工程暂不可用。已完成的视频可继续使用；如需修改，请选择工程完整的版本。")
        if record.get("source"):
            media.append(record["source"])
    for item in media:
        path = _safe(directory, item["path"])
        if not path.is_file() or sha(path) != item["sha256"]:
            raise MediaFailure("edit_cache_changed", "已完成片段校验未通过，请保留工程并重新剪辑")
    if for_revision:
        for folder, expected in record.get("project_files", {}).items():
            if _inventory(_safe(directory, folder)) != expected:
                raise MediaFailure("edit_project_changed", "这段的原工程已变化。已完成的视频可以使用，请恢复原工程后再修改这一段。")
    return record


def _inventory(folder):
    folder = Path(folder)
    if not folder.is_dir() or folder.is_symlink():
        raise MediaFailure("edit_project_unavailable", "这段视频的编辑工程暂不可用，请重新剪辑")
    result = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise MediaFailure("edit_project_changed", "这段视频的编辑工程位置已变化，请重新剪辑")
        if path.is_file():
            result[path.relative_to(folder).as_posix()] = sha(path)
    return result


def _project_snapshot(attempt, directory):
    try:
        project = attempt / "project"
        folders = (project, attempt / "input-assets", attempt / "source-assets")
        return {"project": project.relative_to(directory).as_posix() if project.is_dir() else None,
                "project_files": {folder.relative_to(directory).as_posix(): _inventory(folder)
                                  for folder in folders if folder.is_dir()}}
    except (OSError, MediaFailure):
        return {"project": None, "project_files": {}, "project_unavailable": True}


def _import_cached(previous_root, part, directory, index):
    record = _cached(previous_root, part)
    target = directory / "segments" / part["id"] / ("reused-" + uuid4().hex)
    target.mkdir(parents=True, exist_ok=False)
    new = deepcopy(record)
    for item in [new["video"], *new.get("stems", [])]:
        old = _safe(previous_root, item["path"])
        destination = target / ("asset-" + hashlib.sha256(item["path"].encode()).hexdigest()[:12] + old.suffix)
        _copy(old, destination, item["sha256"])
        item["path"] = destination.relative_to(directory).as_posix()
    new["project"] = None
    new["project_files"] = {}
    original_source = new.pop("source", None)
    try:
        if original_source:
            old = _safe(previous_root, original_source["path"])
            destination = target / ("original" + old.suffix)
            _copy(old, destination, original_source["sha256"])
            new["source"] = {**original_source, "path": destination.relative_to(directory).as_posix()}
        for folder, files in record.get("project_files", {}).items():
            original = _safe(previous_root, folder)
            destination = target / original.name
            destination.mkdir(exist_ok=True)
            for relative, digest in files.items():
                _copy(_safe(original, relative), _safe(destination, relative), digest)
            copied = destination.relative_to(directory).as_posix()
            new["project_files"][copied] = files
            if folder == record.get("project"):
                new["project"] = copied
        if record.get("project") and not new["project"]:
            new["project_unavailable"] = True
    except (MediaFailure, OSError):
        # The verified video and mix stems can still be reused in full.
        new.update(project=None, project_files={}, project_unavailable=True)
    return new


def _stems(output, attempt, directory, engine):
    audio = output.get("long_edit_audio")
    if (not isinstance(audio, dict) or audio.get("schema") != 1 or not audio.get("sfx")
            or audio.get("clock") != "segment-local" or audio.get("music_policy") != "global-only"):
        raise MediaFailure("edit_audio_unavailable", "这段视频缺少连续合成所需的音频，请重新剪辑")
    result = []
    for key in ("sfx", "show_audio"):
        if not audio.get(key):
            continue
        source = Path(audio[key]).resolve()
        digest = audio.get(key + "_sha256")
        if (not source.is_relative_to(attempt.resolve()) or not source.is_file()
                or not digest or sha(source) != digest):
            raise MediaFailure("edit_audio_changed", "这段视频的音频校验未通过，请重新剪辑")
        result.append({"path": source.relative_to(directory).as_posix(), "sha256": digest, "kind": key,
                       "volume": .5 if key == "sfx" and engine == "adu" else 1,
                       "highpass_hz": 60 if key == "sfx" and engine == "adu" else 0})
    return result


def _whole_music(inputs):
    music = inputs.get("music")
    if music and music.get("mode") == "track":
        return {"path": music["path"], "sha256": music.get("sha256"), "offset": music.get("offset", 0), "volume": music.get("volume", .07), "loop": True}
    asset = inputs.get("bgm")
    if asset:
        return {"path": asset.get("path") or asset.get("_path"), "sha256": asset.get("sha256"), "offset": 0,
                "volume": inputs.get("bgm_volume", .07), "loop": True}
    return None


def _freeze_inputs(inputs, directory, stop):
    frozen = deepcopy(inputs)
    for index, asset in enumerate(frozen.get("visual_candidates", [])):
        _check(stop)
        if asset.get("material_snapshot"):
            # Managed content-addressed files are already pinned for this task.
            # Each native renderer verifies/copies only the candidates it uses.
            continue
        key = "path" if asset.get("path") else "_path"
        if not asset.get(key):
            raise MediaFailure("invalid_asset", "所选画面素材无法读取，请重新选择")
        source = Path(asset[key])
        destination = directory / "long-assets" / (str(index) + source.suffix.lower())
        _copy(source, destination, asset.get("sha256"))
        asset.update({key: str(destination), "sha256": sha(destination)})
    return frozen


def _finished_output(directory, manifest):
    saved = read(directory / FINISHED)
    final = _safe(directory, manifest["final"]["path"])
    output = saved.get("output")
    if (saved.get("manifest_sha256") != sha(directory / MANIFEST)
            or saved.get("final") != manifest["final"] or not final.is_file()
            or sha(final) != manifest["final"]["sha256"]
            or not isinstance(output, dict) or output.get("sha256") != manifest["final"]["sha256"]):
        raise MediaFailure("edit_cache_changed", "完整视频校验未通过，请保留工程并重新剪辑")
    return {**output, "path": str(final)}


def render_long_edit(app, user, job, directory, stop, progress, *, update=None, render_segment, article=False):
    from .long_edit_timeline import plan_segments, slice_transcript, split_source, split_narration, combine_segments, target_segments, video_timeline_duration, _verify_frames
    directory = Path(directory).resolve()
    inputs, config = job["_runner_inputs"], job["_config"]
    def check_source():
        _check(stop)
        current = job.get("_long_source_current")
        if current is not None and not current():
            raise MediaFailure("input_changed", "原视频或剪辑内容已变化，已停止后续片段并保留已有工程")
    check_source()
    if inputs.get("remove_silence"):
        raise MediaFailure("long_edit_trim_required", "请先在逐字剪辑中处理停顿，再对当前视频应用剪辑效果")
    config = {**config, "ffmpeg": config.get("ffmpeg") or "ffmpeg", "ffprobe": config.get("ffprobe") or "ffprobe"}
    directory.mkdir(parents=True, exist_ok=True)
    _check(stop)
    original = Path(inputs["video"].get("path") or inputs["video"].get("_path")).resolve()
    required = original.stat().st_size * 2 + 256 * 1024 ** 2
    if shutil.disk_usage(directory).free < required:
        raise MediaFailure("edit_disk_full", "磁盘空间不足，请腾出空间后继续剪辑，已有工程会保留")
    source = _copy(original, directory / ("long-narration" + original.suffix if article else "long-source.mp4"),
                   inputs["video"]["sha256"])
    inputs = _freeze_inputs(inputs, directory, stop)
    job = {**job, "_runner_inputs": inputs}
    music = _whole_music(inputs)
    if music:
        track = Path(music["path"])
        track = _copy(track, directory / ("long-music" + track.suffix.lower()), music.get("sha256"))
        music.update(path=str(track), sha256=sha(track))
    info = probe_media(source, config["ffprobe"])
    if article:
        from .edit_media_clock import probe
        clock = probe(source, config["ffprobe"])
        audio = clock["tracks"].get("audio")
        duration = audio["duration"] if audio else 0
        if not info["has_audio"] or info["has_video"] or not .8 <= duration <= MAX_SOURCE_SECONDS:
            raise MediaFailure("invalid_audio", "请选择本次稿件的有效配音。")
        info["duration"] = math.ceil(duration * 60 - 1e-7) / 60
    else:
        info["duration"] = video_timeline_duration(source, config)
        if not info["has_audio"] or not info["has_video"] or not .8 <= info["duration"] <= MAX_SOURCE_SECONDS:
            raise MediaFailure("invalid_video", "请选择包含人声且不超过三十分钟的视频")
    identity = _identity(user, job, sha(source))
    path = directory / MANIFEST
    previous_root = Path(job["_long_previous_directory"]).resolve() if job.get("_long_previous_directory") else None
    previous = read(previous_root / MANIFEST) if previous_root else None
    if previous and (not compatible(previous["identity"], identity) or previous.get("status") != "succeeded"):
        raise MediaFailure("invalid_edit_reference", "所选修改版本与本次视频或剪辑方式不一致")
    if previous:
        _finished_output(previous_root, previous)
    if path.is_file():
        manifest = read(path)
        if manifest.get("identity") != identity:
            raise MediaFailure("input_changed", "本次剪辑的输入已变化，请重新创建剪辑任务")
        rows = read(_safe(directory, manifest["transcript_path"]))
        if sha(_safe(directory, manifest["transcript_path"])) != manifest["transcript_sha256"]:
            raise MediaFailure("edit_cache_changed", "口播时间文件校验未通过，请重新剪辑")
        if inputs.get("timed_sentences") is not None and inputs["timed_sentences"] != rows:
            raise MediaFailure("input_changed", "本次口播文字或时间已变化，请重新创建剪辑任务")
        if manifest.get("status") == "succeeded" and (directory / FINISHED).is_file():
            return _finished_output(directory, manifest)
    else:
        progress("正在理解整段口播并寻找自然停顿", 4)
        rows = _timing(app, user, source, inputs, config, stop)
        if previous:
            previous_rows = _safe(previous_root, previous["transcript_path"])
            if (not previous_rows.is_file() or sha(previous_rows) != previous["transcript_sha256"]
                    or read(previous_rows) != rows):
                raise MediaFailure("input_changed", "口播文字或时间已变化，请先建立新的剪辑来源")
        fps = 60 if article or inputs.get("engine") == "adu" else 30
        plan = previous["segments"] if previous else plan_segments(rows, info["duration"], fps=fps)
        target = inputs.get("target_time_range")
        affected = {item["id"] for item in target_segments(plan, target)} if target else {item["id"] for item in plan}
        if target and not previous:
            raise MediaFailure("invalid_edit_reference", "请选择一个已完成的长视频版本，再指定修改范围")
        write(directory / "long-transcript.json", rows)
        manifest = {"schema": 1, "identity": identity, "source_duration": info["duration"],
                    "fps": previous["fps"] if previous else fps, "created_at": now(), "status": "running",
                    "transcript_path": "long-transcript.json", "transcript_sha256": sha(directory / "long-transcript.json"),
                    "segments": []}
        required_images = inputs.get("required_article_images") or []
        for index, item in enumerate(plan):
            part = {key: deepcopy(item[key]) for key in ("id", "index", "start", "end", "start_frame", "end_frame", "role", "sentence_ids") if key in item}
            part.update(status="queued", progress=0, error=None, attempts=[])
            if article:
                part["required_article_images"] = required_images[index::len(plan)]
            if previous and item["id"] not in affected:
                part["reuse_from_previous"] = True
            manifest["segments"].append(part)
        write(path, manifest)

    def publish():
        write(path, manifest)
        if update:
            update(job["id"], agent_edit={"engine": inputs.get("engine"), "long_edit": public_state(manifest)})

    manifest.update(status="running", updated_at=now())
    publish()
    try:
        outline = []
        for section in manifest["segments"]:
            texts = [row["text"] for row in rows if row["end"] > section["start"] and row["start"] < section["end"]]
            outline.append({"id": section["id"], "start": section["start"], "end": section["end"],
                            "opening_sentence": texts[0] if texts else "", "closing_sentence": texts[-1] if texts else ""})
        style = {"method": inputs.get("effect_id"), "revision": inputs.get("effect_revision"),
                 "brand": inputs.get("brand"), "subtitle_options": inputs.get("subtitle_options"),
                 "subtitle_style": inputs.get("style"), "music": "whole-film-only", "preserve_voice": True,
                 "palette": "native-template" if article or inputs.get("engine") == "adu" else ["#1f202a", "#e0c58b", "#f3f0e8"],
                 "font_family": "native-template" if article or inputs.get("engine") == "adu" else "Microsoft YaHei",
                 "chapter_numbering": "whole-film-continuous"}
        # Reject any invalid handoff before spending time on earlier segments.
        # Native engines still validate each actual cut's measured duration.
        from .long_edit_engine import segment_context
        contexts = {}
        for part in manifest["segments"]:
            context = {"schema": 1, "segment_id": part["id"], "index": part["index"],
                "count": len(manifest["segments"]), "global_start": part["start"], "global_end": part["end"],
                "role": part["role"], "global_outline": outline, "style": style,
                "instruction": inputs.get("instruction", ""), "source_total_duration": info["duration"],
                "timeline_fps": manifest["fps"]}
            try:
                contexts[part["id"]] = segment_context({"_long_edit_context": context}, part["end"]-part["start"])
            except MediaFailure as exc:
                part.update(status="failed", error={"code": exc.code, "message": exc.message})
                raise
        previous_parts = {part["id"]: part for part in previous["segments"]} if previous else {}
        for part in manifest["segments"]:
            check_source()
            if part.get("status") == "succeeded":
                if not _cached(directory, part):
                    raise MediaFailure("edit_cache_changed", "已完成片段的记录不完整，已保留工程，请核对后继续。")
                continue
            if part.get("reuse_from_previous"):
                previous_part = previous_parts.get(part["id"])
                if previous_part is None:
                    raise MediaFailure("invalid_edit_reference", "未修改片段的原工程暂不可用，请重新选择版本")
                part.update(status="succeeded", progress=100,
                            result=_import_cached(previous_root, previous_part, directory, part["index"]), reused=True)
                publish()
                continue
            # Same-task retries used to retain the failed native project on disk
            # but never pass it to the next attempt, forcing the model to restart.
            # Completed segments still use _cached; only this unfinished segment
            # is eligible, and native preparation rechecks source/context identity.
            attempt = directory / "segments" / part["id"] / ("attempt-" + uuid4().hex)
            attempt.mkdir(parents=True, exist_ok=False)
            record = {"id": uuid4().hex, "directory": attempt.relative_to(directory).as_posix(),
                      "started_at": now(), "status": "running"}
            part.setdefault("attempts", []).append(record)
            part.update(status="running", progress=0, error=None)
            publish()
            local_source = attempt / ("segment.wav" if article else "segment.mp4")
            prior = previous_parts.get(part["id"])
            prior_result = _cached(previous_root, prior, for_revision=True) if prior else None
            if prior_result and prior_result.get("source"):
                _copy(_safe(previous_root, prior_result["source"]["path"]), local_source, prior_result["source"]["sha256"])
            elif article:
                split_narration(source, local_source, part["start"], part["end"], config, stop)
            else:
                split_source(source, local_source, part["start"], part["end"], config, stop, fps=manifest["fps"])
            child_inputs = {**deepcopy(inputs), "video": {"path": str(local_source), "sha256": sha(local_source)},
                            "timed_sentences": slice_transcript(rows, part["start"], part["end"]),
                            "music": {"mode": "none", "explicit": True}, "music_candidates": [],
                            "bgm": None, "remove_silence": False}
            child_inputs["text"] = "".join(row["text"] for row in child_inputs["timed_sentences"])
            if inputs.get("prepared_speech") is not None:
                from .prepared_speech import manifest as speech_manifest
                child_inputs["prepared_speech"] = speech_manifest(
                    child_inputs["timed_sentences"], child_inputs["video"]["sha256"],
                    part["end"] - part["start"],
                    analysis_id=inputs["prepared_speech"]["analysis_id"])
            child_inputs.pop("target_time_range", None)
            child_inputs.pop("studio_previous_job", None)
            if article:
                required_here = part["required_article_images"]
                child_inputs.pop("article_long", None)
                child_inputs["required_article_images"] = required_here
                for asset in child_inputs["visual_candidates"]:
                    if asset.get("article_usage") == "required" and asset["id"] not in required_here:
                        asset["article_usage"] = "candidate"
            child = {key: value for key, value in job.items() if key not in {"_long_previous_directory", "_native_previous_project", "_studio_previous_project"}}
            child.update(_runner_inputs=child_inputs, _long_edit_child=True,
                _long_edit_context=deepcopy(contexts[part["id"]]))
            if prior_result and prior_result.get("project"):
                key = "_native_previous_project"
                child[key] = str(_safe(previous_root, prior_result["project"]))
            completed = sum(p["status"] == "succeeded" for p in manifest["segments"])
            def child_progress(message, percent):
                check_source()
                part["progress"] = min(99, max(0, int(percent)))
                progress(f"正在剪辑第 {part['index'] + 1} / {len(manifest['segments'])} 段：{message}",
                         8 + int(78 * (completed + part["progress"] / 100) / len(manifest["segments"])))
                publish()
            def child_update(identifier, **changes):
                if "agent_edit" in changes:
                    part["engine_stage"] = changes["agent_edit"].get("events", [])[-1:]
                publish()
            try:
                output = render_segment(app, user, child, attempt, stop, child_progress, update=child_update)
                video = Path(output["path"]).resolve()
                if not video.is_relative_to(attempt) or not video.is_file():
                    raise MediaFailure("invalid_output", "这段视频未能完整保存，请继续剪辑")
                actual = probe_media(video, config["ffprobe"])
                if (not actual["has_audio"] or not actual["has_video"]
                        or abs(actual["duration"] - (part["end"] - part["start"])) > max(.15, 2 / manifest["fps"])):
                    raise MediaFailure("invalid_output", "这段视频的音画或时长不完整，请继续剪辑")
                verify_video_decode(video, config["ffmpeg"])
                if article:
                    _verify_frames(video, part["end_frame"] - part["start_frame"], Fraction(manifest["fps"]), config, stop)
                stems = [] if article else _stems(output, attempt, directory, inputs.get("engine"))
                part["result"] = {"video": {"path": video.relative_to(directory).as_posix(), "sha256": sha(video)},
                                  "source": {"path": local_source.relative_to(directory).as_posix(), "sha256": sha(local_source)},
                                  "stems": stems, "duration": actual["duration"],
                                  **_project_snapshot(attempt, directory)}
                record.update(status="succeeded", finished_at=now())
                part.update(status="succeeded", progress=100, error=None)
                publish()
            except BaseException as exc:
                from .edit_task_support import record_task_failure
                record_task_failure(attempt, exc)
                state = "cancelled" if stop.is_set() else "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
                record.update(status=state, finished_at=now())
                part.update(status=state, error={"code": getattr(exc, "code", "segment_failed"),
                    "message": getattr(exc, "message", "这段视频剪辑未完成，已完成的片段已保留")})
                raise
        check_source()
        manifest["status"] = "assembling"
        publish()
        progress("正在合成完整视频并检查接缝", 89)
        parts, stems = [], []
        for part in manifest["segments"]:
            result = _cached(directory, part)
            parts.append(_safe(directory, result["video"]["path"]))
            stems.extend({**item, "path": str(_safe(directory, item["path"])), "start": part["start"]} for item in result["stems"])
        final = directory / ("complete-" + uuid4().hex + ".mp4")
        combine_segments(parts, source, final, config, stop, fps=manifest["fps"], duration=info["duration"],
                         frame_counts=[p["end_frame"] - p["start_frame"] for p in manifest["segments"]],
                         sfx=stems, music=music)
        verify_video_decode(final, config["ffmpeg"])
        from .edit_media_clock import verify_output
        verify_output(final,config['ffprobe'],info['duration'],fps=manifest['fps'])
        final_info = probe_media(final, config["ffprobe"])
        if not final_info["has_audio"] or abs(final_info["duration"] - info["duration"]) > max(.15, 2 / manifest["fps"]):
            raise MediaFailure("invalid_output", "完整视频的音画或时长校验未通过，请继续剪辑")
        check_source()
        # The assembler uses the continuous original voice and frozen stems.
        # Comparing the mixed waveform with dry speech rejects legitimate SFX.
        # Decode, duration, frame counts and source identity remain hard checks.
        from .edit_delivery_reports import save_reports
        report_data = save_reports(directory, {"QA.md": (
            "# 成片检查\n\n"
            + f"完整视频：{info['duration']:.3f} 秒，共 {len(manifest['segments'])} 段。\n\n"
            + "已检查片段顺序、总帧数、音视频轨道、时长和完整文件解码。\n\n"
            + ("合成使用同一条完整配音。配图效果请预览成片确认。\n" if article else
               "合成使用完整原片音轨与已保存的音效。听感、画面风格、内容表达及接缝观感请预览确认。\n")),
            "SHOTBOOK.md": "# 剪辑段落\n\n" + "\n".join(
            f"- 第 {part['index'] + 1} 段：{part['start']:.3f}–{part['end']:.3f} 秒。"
            for part in manifest["segments"]) + "\n"})
        # These are the actual frozen inputs of the just-completed continuous mix.
        # Keep the original master mix for routes with extra event audio.
        if not stems:
            manifest["studio_audio"] = {"voice": {"file": source.relative_to(directory).as_posix(),
                                                   "sha256": inputs["video"]["sha256"]}}
            if music:
                manifest["studio_audio"]["music"] = {
                    **{k: v for k, v in music.items() if k != "path"},
                    "file": Path(music["path"]).relative_to(directory).as_posix()}
        manifest.update(status="succeeded", finished_at=now(), final={"path": final.name, "sha256": sha(final)},
                        verification={"decode": True, "audio_track": True,
                                      "duration": final_info["duration"],
                                      "joins": [p["start"] for p in manifest["segments"][1:]]})
        publish()
        output = {"path": str(final), "sha256": sha(final), **final_info,
                  "engine": "motiongit-harness" if article else "adu-motion-video",
                  "effect_id": inputs.get("effect_id"), "effect_revision": inputs.get("effect_revision"),
                  "long_edit": public_state(manifest), "final_transcript": rows,
                  "summary": "完整视频已剪辑完成，可看片、修改或选用。", "artifact_names": ["QA.md", "SHOTBOOK.md"], **report_data}
        write(directory / FINISHED, {"schema": 1, "manifest_sha256": sha(path), "final": manifest["final"],
                                    "output": {key: value for key, value in output.items() if key != "path"}})
        return output
    except BaseException as exc:
        state = "cancelled" if stop.is_set() else "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
        for part in manifest["segments"]:
            if part["status"] == "running":
                part.update(status=state, error={"code": getattr(exc, "code", "segment_failed"),
                    "message": getattr(exc, "message", "这段视频剪辑未完成，已完成的片段已保留")})
                if part.get("attempts"):
                    part["attempts"][-1].update(status=state, finished_at=now())
        manifest.update(status=state, updated_at=now())
        publish()
        raise
