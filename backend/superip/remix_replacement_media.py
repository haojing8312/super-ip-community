"""Bounded local preparation of immutable source-timed replacement references."""
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import uuid

from .cloud_media import CloudMediaError
from .ip_profile import encoded
from .media import now
from .media_runner import child_options, media_input_path
from .photo_assets import inspect_portrait


def failure(code, message):
    return CloudMediaError(code, message, 409)


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def command(args, *, timeout=180):
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=timeout, **child_options())
        if result.returncode:
            raise ValueError()
        return result
    except (OSError, subprocess.SubprocessError, ValueError):
        raise failure("reference_prepare_failed", "视频素材未能准备完成，请检查视频文件后重试") from None


def inspect_video(path, config):
    result = command([config["ffprobe"], "-v", "error", "-show_entries",
                      "stream=codec_type,duration,width,height,r_frame_rate:format=duration", "-of", "json", media_input_path(path)], timeout=30)
    try:
        data = json.loads(result.stdout)
        video = next(s for s in data["streams"] if s["codec_type"] == "video")
        audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
        rate = Fraction(video["r_frame_rate"]).limit_denominator(1001)
        duration = float(video.get("duration") or data["format"]["duration"])
        if not 1 <= rate <= 60 or not math.isfinite(duration) or not 0 < duration <= 180:
            raise ValueError()
        if audio and abs(float(audio.get("duration") or duration) - duration) > .3:
            raise ValueError()
        return {"duration": duration, "fps": str(rate), "width": int(video["width"]), "height": int(video["height"]),
                "has_audio": audio is not None, "frames": math.floor(duration * rate + .001)}
    except (KeyError, ValueError, TypeError, StopIteration, ZeroDivisionError):
        raise failure("unsupported_reference", "请选择180秒以内、声音与画面时长一致的视频") from None


def segments(path, info, config, *, minimum, maximum):
    rate = Fraction(info["fps"])
    low, high = math.ceil(minimum * rate), math.floor(maximum * rate)
    total = info["frames"]
    if total < low:
        raise failure("reference_too_short", f"参考视频至少需要{minimum:g}秒，请选择其他视频")
    result = command([config["ffmpeg"], "-hide_banner", "-i", media_input_path(path), "-vf",
                      "scale=160:-2,format=rgb24,select=gt(scene\\,0.35),showinfo", "-an", "-f", "null", "-"], timeout=180)
    cuts = sorted({round(float(t) * rate) for t in re.findall(r"pts_time:([0-9.]+)", result.stderr.decode("utf-8", "replace"))})
    boundaries = [0]
    for cut in cuts:
        if cut - boundaries[-1] >= low and total - cut >= low:
            boundaries.append(cut)
    boundaries.append(total)
    windows = []
    for start, end in zip(boundaries, boundaries[1:]):
        count = math.ceil((end - start) / high)
        for index in range(count):
            a, b = start + (end-start)*index//count, start + (end-start)*(index+1)//count
            if b-a < low:
                raise failure("reference_segments_short", "参考视频中的短镜头暂不适合这项替换，请选择较完整的片段")
            windows.append({"start_frame": a, "frames": b-a, "fps": str(rate), "start": float(a/rate), "duration": float((b-a)/rate)})
    if len(windows) > 20:
        raise failure("too_many_segments", "参考视频镜头较多，请先选择较短的视频片段")
    return windows


def copy_checked(source, target, expected):
    target = Path(target)
    if target.is_file():
        if sha(target) != expected:
            raise failure("reference_changed", "已保存的参考素材不完整，请重新选择素材")
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".part")
    shutil.copyfile(source, temporary)
    if sha(temporary) != expected or sha(source) != expected:
        temporary.unlink(missing_ok=True)
        raise failure("reference_changed", "参考素材在准备时发生变化，请重新选择")
    temporary.replace(target)
    return target


def register_local(store, user, path, kind, name, source):
    path = Path(path).resolve()
    stat, fingerprint = path.stat(), sha(path)
    identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, "replacement/" + user + "/" + str(path) + "/" + fingerprint))
    value = {"id": identifier, "version": 1, "kind": kind, "name": name, "path": str(path),
             "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": fingerprint,
             "created_at": now(), "updated_at": now(), "source": source}
    with store.transaction() as db:
        db.execute("CREATE TABLE IF NOT EXISTS remix_replacement_inputs(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,value TEXT NOT NULL)")
        old = db.execute("SELECT user_id,value FROM remix_replacement_inputs WHERE id=?", (identifier,)).fetchone()
        if old and old["user_id"] != user:
            raise failure("asset_owner_mismatch", "素材归属不一致，请重新选择")
        if old:
            value["created_at"] = json.loads(old["value"])["created_at"]
        db.execute("INSERT INTO remix_replacement_inputs VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value", (identifier, user, encoded(value)))
    return value


def owned_asset(store, user, identifier, *, product=False):
    table = "production_assets" if product else "media_assets"
    row = store.one(f"SELECT value FROM {table} WHERE user_id=? AND id=?", (user, identifier))
    if not row:
        raise failure("asset_missing", "所选素材不存在或不属于当前账号")
    value = json.loads(row["value"])
    if value["kind"] not in ({"image"} if product else {"avatar", "avatar_image"}):
        raise failure("invalid_asset", "请选择自己的形象或商品图片")
    try:
        path = Path(value["path"]).resolve(strict=True)
        stat = path.stat()
        fingerprint = sha(path)
        after = path.stat()
        if (not path.is_file() or value.get("size", stat.st_size) != stat.st_size
                or value.get("mtime_ns", stat.st_mtime_ns) != stat.st_mtime_ns
                or value.get("sha256", fingerprint) != fingerprint
                or after.st_size != stat.st_size or after.st_mtime_ns != stat.st_mtime_ns):
            raise ValueError()
    except (OSError, ValueError, KeyError):
        raise failure("asset_changed", "所选素材已变化，请重新添加后选择") from None
    return {**value, "sha256": fingerprint, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "version": value.get("version", 1)}


def picture(store, user, asset, directory, config):
    directory = Path(directory)
    if asset["kind"] == "avatar":
        target = directory / "person.jpg"
        if not target.exists():
            at = min(.5, float(asset.get("duration") or 1) / 2)
            command([config["ffmpeg"], "-y", "-v", "error", "-ss", str(at), "-i", media_input_path(asset["path"]),
                     "-frames:v", "1", "-vf", "scale=1024:1024:force_original_aspect_ratio=decrease", str(target)])
    else:
        suffix = Path(asset["path"]).suffix.lower()
        target = copy_checked(asset["path"], directory / ("product" + suffix if asset["kind"] == "image" else "person" + suffix), asset["sha256"])
        if asset["kind"] == "avatar_image" and suffix == ".webp":
            converted = directory / "person.jpg"
            if not converted.exists():
                command([config["ffmpeg"], "-y", "-v", "error", "-i", media_input_path(target),
                         "-frames:v", "1", "-vf", "scale=1024:1024:force_original_aspect_ratio=decrease", str(converted)])
            target = converted
    inspect_portrait(target)
    return register_local(store, user, target, "image", asset["name"], {"asset_id": asset["id"], "sha256": asset["sha256"]})


def cut_video(store, user, source, directory, window, index, config):
    path = Path(directory) / f"source-{index}.mp4"
    if not path.is_file():
        temporary = path.with_suffix(".partial.mp4")
        command([config["ffmpeg"], "-y", "-v", "error", "-ss", str(window["start"]), "-i", media_input_path(source),
                 "-map", "0:v:0", "-vf", f"fps={window['fps']},scale=1280:1280:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
                 "-frames:v", str(window["frames"]), "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-movflags", "+faststart", str(temporary)])
        temporary.replace(path)
    return register_local(store, user, path, "reference_video", f"参考片段 {index+1}", {"start": window["start"], "duration": window["duration"]})
