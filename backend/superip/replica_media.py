"""Prepare private, hashed replica inputs and adopt complete video results."""
import json
import math
from pathlib import Path
import shutil
import uuid

from .ip_profile import encoded
from .media import load_config, now
from .media_runner import media_input_path
from .remix_replacement_media import command, picture, register_local, sha
from .replica_contract import fail


def source(generation, user, identifier, *, expected=None):
    row = generation.store.one("SELECT value FROM media_assets WHERE user_id=? AND id=?", (user, identifier))
    if not row and generation.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_assets'"):
        row = generation.store.one("SELECT value FROM production_assets WHERE user_id=? AND id=?", (user, identifier))
    if not row:
        raise fail("not_found", "素材不存在或不属于当前账号", 404)
    asset = json.loads(row["value"])
    kind = "image" if asset["kind"] in {"avatar_image", "image"} else "video" if asset["kind"] in {"avatar", "reference_video", "video"} else "audio" if asset["kind"] in {"voice", "reference_audio", "audio"} else None
    if kind is None or expected and kind != expected:
        raise fail("invalid_asset", "素材类型不符合所选位置")
    snapshot = generation._snapshot(user, identifier, {"kind": kind, "max_size": 200 * 1024**2})
    return {**asset, **snapshot, "original_kind": asset["kind"], "kind": kind}


def image(generation, user, asset, directory):
    directory.mkdir(parents=True, exist_ok=True)
    return picture(generation.store, user, {**asset, "kind": asset["original_kind"]}, directory, load_config(generation.store, user))


def clip(generation, user, job, draft, directory):
    source_path = generation.remix.root / job["id"] / "reference.mp4"
    info = generation._probe(user, source_path)
    duration = info.get("duration", 0)
    end = draft.start_seconds + draft.duration_seconds
    if not info.get("has_video") or not math.isfinite(duration) or end > duration + .06:
        raise fail("invalid_duration", "所选片段超出原视频时长，请调整起点或时长")
    original_sha = sha(source_path)
    if job["reference"].get("sha256", original_sha) != original_sha:
        raise fail("reference_changed", "参考视频已变化，请重新导入")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "reference.mp4"
    config = load_config(generation.store, user)
    if not target.is_file():
        temporary = target.with_suffix(".partial.mp4")
        args = [config["ffmpeg"], "-nostdin", "-y", "-v", "error", "-ss", str(draft.start_seconds),
                "-i", media_input_path(source_path), "-t", str(draft.duration_seconds), "-map", "0:v:0",
                "-vf", "scale='min(2048,iw)':'min(2048,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
                "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-maxrate", "3M", "-bufsize", "6M",
                "-threads", "2", "-movflags", "+faststart"]
        args += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "128k"] if draft.sound == "original" else ["-an"]
        command(args + [str(temporary)])
        temporary.replace(target)
    result = generation._probe(user, target)
    if not result.get("has_video") or abs(result["duration"] - draft.duration_seconds) > .12:
        raise fail("invalid_duration", "片段准备后的时长不一致，请重新选择")
    if sha(source_path) != original_sha:
        raise fail("reference_changed", "参考视频在准备时发生变化，请重新导入")
    return register_local(generation.store, user, target, "reference_video", "本次参考片段",
                          {"sha256": original_sha, "start": draft.start_seconds, "duration": draft.duration_seconds})


def adopt(generation, user, job, batch):
    if not batch.get("_scenario") or len(batch["shots"]) != 1 or batch["status"] != "succeeded":
        raise fail("result_not_ready", "请先完成这次视频制作")
    asset = generation.completed_assets(user, job["id"], batch["id"])[0]
    directory = generation.remix.root / job["id"]
    config = load_config(generation.store, user)
    temp = directory / ("selected-" + uuid.uuid4().hex + ".mp4")
    sound = batch["_scenario"]["draft"]["sound"]
    raw = Path(asset["path"])
    if batch["_scenario"].get("recipe") == "walking_presenter":
        info = generation._probe(user, raw)
        expected = batch["_scenario"]["narration_duration"]
        if not info.get("has_audio") or abs(info.get("duration", 0) - expected) > max(.35, expected * .03):
            raise fail("narration_mismatch", "生成的视频与所选配音长度或音轨不符，原结果已保留，请核对后再选用")
    args = [config["ffmpeg"], "-nostdin", "-y", "-v", "error", "-i", media_input_path(raw)]
    if sound == "original":
        original = Path(batch["_scenario"]["reference_path"])
        reference = generation._probe(user, original)
        if reference.get("has_audio"):
            if abs(asset["duration"] - reference["duration"]) > .2:
                raise fail("duration_mismatch", "新视频与原声音时长不同，无法直接保留原声。可下载生成结果后，在AI剪辑中添加声音")
            args += ["-i", media_input_path(original), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac"]
        else:
            args += ["-map", "0:v:0", "-c:v", "copy", "-an"]
    elif sound == "silent":
        args += ["-map", "0:v:0", "-c:v", "copy", "-an"]
    else:
        args += ["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy"]
    try:
        command(args + ["-movflags", "+faststart", str(temp)])
        info = generation._probe(user, temp)
        if not info.get("has_video") or info.get("duration", 0) <= 0:
            raise fail("invalid_result", "生成的视频无法完整读取，请查询原结果")
        command([config["ffmpeg"], "-nostdin", "-v", "error", "-xerror", "-i", str(temp), "-f", "null", "-"], timeout=300)
        final = directory / "final.mp4"
        if final.is_file():
            history = directory / "selected-history"
            history.mkdir(exist_ok=True)
            shutil.copy2(final, history / (uuid.uuid4().hex + ".mp4"))
        temp.replace(final)
        replica = {**job["replica"], "selected_batch_id": batch["id"]}
        job.update(replica=replica, version=job["version"] + 1, status="succeeded", stage="视频已保存", progress=100,
                   error=None, output_path=str(final), output_info=info, updated_at=now())
        with generation.store.transaction() as db:
            db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?", (encoded(job), job["id"], user))
        return job
    finally:
        temp.unlink(missing_ok=True)
