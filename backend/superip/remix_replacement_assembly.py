"""Restore the reference timeline and its original soundtrack after visual edits."""
from fractions import Fraction
import json
import math
from pathlib import Path
import shutil

from .media import load_config, now
from .media_runner import media_input_path
from .remix import archive_execution
from .remix_composition import _command
from .remix_replacement_media import failure, inspect_video, sha


def assemble(generation, user, batch, *, retry=False):
    context = batch.get("_replacement")
    if not context or batch["status"] != "succeeded":
        return
    assembly = context.setdefault("assembly", {"status": "queued"})
    if assembly["status"] == "succeeded" or (assembly["status"] == "failed" and not retry) or generation._stop.is_set():
        return
    jid, bid = batch["job_id"], batch["id"]
    directory = generation._directory(jid, bid)
    directory.mkdir(parents=True, exist_ok=True)
    root = generation.remix.root / jid
    source = root / "reference.mp4"
    config = load_config(generation.store, user)
    rate = Fraction(context["source"]["fps"])
    width = context["source"]["width"] + context["source"]["width"] % 2
    height = context["source"]["height"] + context["source"]["height"] % 2
    valid = lambda: generation._owned(user, jid).get("generation_batch_id") == bid
    try:
        if sha(source) != context["source"]["sha256"] or not valid():
            raise failure("reference_changed", "参考视频已变化，已生成片段会保留，请重新检查")
        if assembly["status"] != "publishing":
            assembly.update(status="running", started_at=assembly.get("started_at") or now(), error=None)
            batch["_needs_refresh"] = True
            generation._write(user, batch)
            job = generation._owned(user, jid)
            if job.get("execution_id") != bid:
                archive_execution(job)
            generation.remix.update(user, jid, execution_history=job.get("execution_history", []),
                status="running", stage="正在合成替换后的视频", execution_id=bid,
                execution_business_number=batch.get("business_number"), started_at=assembly["started_at"],
                finished_at=None, elapsed_seconds=None, build_id=None, build_submission_pending=False,
                composition_run={"id": bid, "status": "running"}, error=None, progress=0)
            pieces = []
            for index, window in enumerate(context["windows"]):
                shot_id = f"replace-{index+1}"
                from .remix_replacement import completed_piece
                found = completed_piece(generation, user, jid, batch, shot_id)
                if not found:
                    raise failure("replacement_incomplete", "仍有片段未完成，已完成的视频会保留")
                owner, shot = found
                path = generation._result_file(user, owner, shot)
                info = inspect_video(path, config)
                original_ratio = context["source"]["width"] / context["source"]["height"]
                if abs(math.log((info["width"] / info["height"]) / original_ratio)) > .04:
                    raise failure("replacement_aspect_changed", "生成片段改变了参考视频的画幅，已保留片段供查看；本次未自动合成")
                expected = float(Fraction(window["frames"]) / rate)
                if abs(info["duration"] - expected) > max(.12, 2/float(rate)):
                    raise failure("replacement_duration_changed", "生成片段的时长与原视频不一致，请查看片段；不要重新提交已完成的生成")
                target = directory / f"timeline-{index}.mp4"
                if not target.exists():
                    temporary = target.with_suffix(".partial.mp4")
                    _command([config["ffmpeg"], "-y", "-v", "error", "-i", media_input_path(path), "-map", "0:v:0",
                        "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={rate},tpad=stop_mode=clone:stop_duration=0.12",
                        "-frames:v", str(window["frames"]), "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(temporary)], generation._stop, valid, directory)
                    temporary.replace(target)
                pieces.append(target)
            listing = directory / "timeline.txt"
            listing.write_text("".join(f"file 'timeline-{i}.mp4'\n" for i in range(len(pieces))), encoding="utf-8")
            visual = directory / "replacement-picture.mp4"
            _command([config["ffmpeg"], "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                      "-an", "-c:v", "copy", "-movflags", "+faststart", str(visual)], generation._stop, valid, directory)
            final = directory / "replacement-final.mp4"
            length = float(Fraction(context["source"]["frames"]) / rate)
            args = [config["ffmpeg"], "-y", "-v", "error", "-i", str(visual)]
            if context["source"]["has_audio"]:
                args += ["-i", media_input_path(source), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-ar", "48000"]
            else:
                args += ["-map", "0:v:0", "-an"]
            _command([*args, "-t", str(length), "-c:v", "copy", "-movflags", "+faststart", str(final)], generation._stop, valid, directory)
            measured = inspect_video(final, config)
            if abs(measured["duration"] - length) > .08 or measured["has_audio"] != context["source"]["has_audio"]:
                raise failure("replacement_invalid", "合成视频的时长或声音不完整，原片段会保留")
            _command([config["ffmpeg"], "-v", "error", "-xerror", "-i", str(final), "-f", "null", "-"], generation._stop, valid, directory)
            assembly.update(status="publishing", result={"path": str(final), "sha256": sha(final), "size": final.stat().st_size,
                "duration": measured["duration"], "width": measured["width"], "height": measured["height"],
                "has_audio": measured["has_audio"], "has_video": True})
            generation._write(user, batch)
        result = assembly["result"]
        final = Path(result["path"])
        if not valid() or sha(final) != result["sha256"]:
            raise failure("replacement_invalid", "已生成的视频需要重新检查，原片段会保留")
        published = root / "final.mp4"
        if published.exists() and sha(published) != result["sha256"]:
            history = root / "history"
            history.mkdir(exist_ok=True)
            backup = history / (sha(published) + ".mp4")
            if not backup.exists():
                shutil.copy2(published, backup)
        temporary = root / "replacement-final.partial.mp4"
        shutil.copyfile(final, temporary)
        if sha(temporary) != result["sha256"]:
            raise failure("replacement_invalid", "保存视频未完成，请继续查看原任务")
        temporary.replace(published)
        from .remix_generation import _stamp
        finished = now()
        duration = max(0, round((_stamp(finished) - _stamp(assembly["started_at"])).total_seconds(), 3))
        generation.remix.update(user, jid, status="succeeded", stage="替换视频已完成", progress=100,
            output_path=str(published), output_info={k: result[k] for k in ("duration", "width", "height", "has_audio", "has_video")},
            finished_at=finished, elapsed_seconds=duration, replacement_batch_id=bid,
            composition_run={"id": bid, "status": "succeeded"}, error=None)
        assembly.update(status="succeeded", finished_at=finished, elapsed_seconds=duration, error=None)
    except Exception as exc:
        message = getattr(exc, "message", "视频合成尚未完成，已生成的片段会保留，请重试合成")
        assembly.update(status="failed", error={"code": getattr(exc, "code", "replacement_assembly_failed"), "message": message})
        generation.remix.update(user, jid, status="interrupted" if generation._stop.is_set() else "failed", stage="视频合成未完成",
                                composition_run={"id": bid, "status": "failed"}, error=assembly["error"])
    generation._status(batch)
    generation._write(user, batch)
