"""Audio-driven HeyGem adapter using the installed, unchanged Easegen bridge."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import threading

from .media_runner import MediaFailure
from .production_audio import (Progress, _cancel, _copy_asset, _decode, _directory,
    _executable, _execute, _media_environment, _media_errors, _probe, _python_command, _sha256, _source)

MAX_SHOTS = 32
MIN_SHOT_SECONDS = 0.25
TIMELINE_TOLERANCE = 0.05
FPS = 30


def _bridge_output(shotdir):
    """Native CPython extensions still obey MAX_PATH in the upstream runtime.

    Keep its disposable workspace short; saved results remain in the actual
    owned task directory. Do not change or recursively clean upstream files.
    """
    if os.name != "nt":
        return shotdir / "presenter.mp4"
    base = Path(tempfile.gettempdir()).resolve() / "SuperIPWorkbench" / "avatar"
    base.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="av-", dir=base)).resolve()
    if directory.parent != base.resolve():
        raise MediaFailure("invalid_runtime_path", "本机视频运行目录不可用，请检查目录设置")
    (shotdir / "runtime-location.txt").write_text(str(directory), encoding="utf-8")
    return directory / "presenter.mp4"


def supported_capabilities(config: dict) -> dict:
    skill = Path(config.get("skill_root") or ".") / "scripts"
    runtime = Path(config.get("dh_engine_root") or ".")
    model_dir = runtime / "landmark2face_wy" / "checkpoints" / "anylang"
    fp16 = model_dir / "dinet_v1_20240131_wrapped_fp16.onnx"
    fp32 = model_dir / "dinet_v1_20240131_wrapped.onnx"
    source = _source(skill / "heygem_win_onnx_bridge.py") if config.get("skill_root") else ""
    model = "DINet ONNX FP16" if fp16.is_file() else "DINet ONNX FP32" if fp32.is_file() else "DINet ONNX"
    required = [runtime / "py39" / "python.exe", runtime / "service" / "trans_dh_service.cp310-win_amd64.pyd",
                *[skill / name for name in ("heygem_win_onnx_bridge.py", "heygem_win_onnx_runner.py",
                    "win_onnx_workspace.py", "win_process_job.py", "win_onnx_native.py", "win_onnx_media.py")]]
    configured = bool(os.name == "nt" and config.get("dh_engine_root")
                      and _executable(config.get("python_executable", ""))
                      and all(path.is_file() for path in required) and (fp16.is_file() or fp32.is_file())
                      and all(marker in source for marker in ("--audio", "--avatar", "--output"))
                      and all(_executable(config.get(key) or key) for key in ("ffmpeg", "ffprobe")))
    return {"engine": "heygem-win-onnx", "model": model, "configured": configured,
            "execution_verified": False, "audio_input": True, "multi_shot": True,
            "max_shots": MAX_SHOTS, "min_shot_seconds": MIN_SHOT_SECONDS,
            "timeline_tolerance_seconds": TIMELINE_TOLERANCE}


def _positive(value, message: str) -> float:
    try:
        result = float(value)
    except (ValueError, TypeError) as exc:
        raise MediaFailure("invalid_input", message) from exc
    if isinstance(value, bool) or not math.isfinite(result) or result <= 0:
        raise MediaFailure("invalid_input", message)
    return result


def _bridge_receipt(log: Path, output: Path) -> dict:
    with log.open("rb") as reader:
        reader.seek(max(0, log.stat().st_size - 128 * 1024))
        tail = reader.read().decode("utf-8", errors="replace")
    for line in reversed(tail.splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if not isinstance(value, dict) or "success" not in value:
            continue
        if (value.get("success") is not True or not value.get("output")
                or Path(value["output"]).resolve() != output.resolve()
                or not isinstance(value.get("runtime"), dict)
                or value.get("runtime", {}).get("status") != "ok"):
            raise MediaFailure("invalid_output", "数字人引擎没有确认当前镜头输出成功")
        return value
    raise MediaFailure("invalid_output", "数字人引擎没有返回可核验的执行结果")


@_media_errors
def render_avatar(inputs: dict, workdir: Path, config: dict, stop: threading.Event,
                  progress: Progress) -> dict:
    _cancel(stop)
    shots = inputs.get("shots")
    if not isinstance(shots, list) or not 1 <= len(shots) <= MAX_SHOTS:
        raise MediaFailure("invalid_input", f"请选择 1 到 {MAX_SHOTS} 个数字人镜头")
    durations = []
    for shot in shots:
        if not isinstance(shot, dict) or not isinstance(shot.get("avatar"), dict):
            raise MediaFailure("invalid_input", "每个镜头必须选择形象")
        duration = _positive(shot.get("duration"), "镜头时长必须大于零")
        if duration < MIN_SHOT_SECONDS:
            raise MediaFailure("invalid_input", f"每个镜头至少需要 {MIN_SHOT_SECONDS} 秒")
        durations.append(duration)
    audio_input = inputs.get("audio")
    if not isinstance(audio_input, dict):
        raise MediaFailure("invalid_input", "数字人制作需要已生成的完整音频")
    expected = _positive(audio_input.get("duration"), "完整音频缺少有效时长")
    capabilities = supported_capabilities(config)
    if not capabilities["configured"]:
        raise MediaFailure("runtime_unavailable", "请配置可用的 Easegen HeyGem Windows ONNX 运行环境")
    directory = _directory(workdir, "avatar")
    env = _media_environment(config)
    ffmpeg = config.get("ffmpeg") or "ffmpeg"
    progress("校验完整音频与镜头素材", 5)
    audio, audio_hash = _copy_asset(audio_input, directory, "complete-audio", stop)
    audio_info = _probe(audio, config, directory, env, stop)
    if not audio_info["has_audio"] or audio_info["has_video"]:
        raise MediaFailure("invalid_asset", "数字人输入必须是已生成的纯音频")
    total = audio_info["duration"]
    if abs(total - expected) > 0.1:
        raise MediaFailure("asset_changed", "配音时长与提交时不一致，请重新选择配音")
    if abs(sum(durations) - total) > TIMELINE_TOLERANCE + 1e-8:
        raise MediaFailure("invalid_timeline", "所有镜头时长之和必须覆盖完整音频")
    durations[-1] += total - sum(durations)
    if durations[-1] < MIN_SHOT_SECONDS:
        raise MediaFailure("invalid_timeline", "最后一个镜头时长不足")
    _decode(audio, config, directory, env, stop)
    prepared = []
    for index, shot in enumerate(shots):
        avatar, digest = _copy_asset(shot["avatar"], directory, f"avatar-{index:03d}", stop)
        info = _probe(avatar, config, directory, env, stop)
        if not info["has_video"] or min(info["width"], info["height"]) < 2:
            raise MediaFailure("invalid_asset", "形象素材缺少有效视频画面")
        _decode(avatar, config, directory, env, stop, video=True, audio=False)
        prepared.append((avatar, digest, info))
    width, height = prepared[0][2]["width"], prepared[0][2]["height"]
    width, height = width - width % 2, height - height % 2
    bridge = Path(config["skill_root"]) / "scripts" / "heygem_win_onnx_bridge.py"
    runtime = Path(config["dh_engine_root"])
    offset = 0.0
    frame_start = 0
    results = []
    normalized = []
    for index, ((avatar, avatar_hash, _), duration) in enumerate(zip(prepared, durations)):
        _cancel(stop)
        shotdir = directory / f"shot-{index:03d}"
        shotdir.mkdir()
        segment = shotdir / "audio.wav"
        end = total if index == len(shots) - 1 else offset + duration
        _execute([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(audio),
                  "-map", "0:a:0", "-af", f"atrim=start={offset:.9f}:end={end:.9f},asetpts=PTS-STARTPTS",
                  "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(segment)],
                 shotdir, env, stop, timeout=600)
        segment_info = _probe(segment, config, shotdir, env, stop)
        if not segment_info["has_audio"] or abs(segment_info["duration"] - duration) > 0.02:
            raise MediaFailure("invalid_output", "镜头音频切分时长不正确")
        output = shotdir / "presenter.mp4"
        progress(f"生成数字人镜头 {index + 1}/{len(shots)}", 10 + int(index / len(shots) * 70))
        attempts = 3 if inputs.get("_generation_attempts") == 3 else 1
        for attempt in range(1, attempts + 1):
            _cancel(stop)
            attempt_dir = shotdir
            if attempt > 1:
                attempt_dir = shotdir / f"attempt-{attempt}"
                attempt_dir.mkdir()
                progress(f"正在重试第 {index + 1} 个镜头（第 {attempt} 次生成）", 10 + int(index / len(shots) * 70))
            native_output = _bridge_output(attempt_dir)
            log = attempt_dir / "bridge.log"
            command = _python_command(config["python_executable"], [str(bridge),
                "--runtime-root", str(runtime), "--runtime-python", str(runtime / "py39" / "python.exe"),
                "--audio", str(segment), "--avatar", str(avatar), "--output", str(native_output),
                "--gpu", "0", "--batch-size", "1", "--timeout", "1800"], attempt_dir)
            try:
                _execute(command, attempt_dir, env, stop, timeout=1920, log=log)
                receipt = _bridge_receipt(log, native_output)
                break
            except MediaFailure as exc:
                if attempt == attempts or exc.code not in {"runtime_failed", "invalid_output"}:
                    raise
        if native_output != output:
            shutil.copy2(native_output, output)
        info = _probe(output, config, shotdir, env, stop)
        if (not info["has_video"] or not info["has_audio"]
                or any(abs(info.get(key, info["duration"]) - duration) > 0.25
                       for key in ("duration", "audio_duration", "video_duration"))):
            raise MediaFailure("invalid_output", "数字人镜头音视频或时长校验失败")
        output_hash = _sha256(output, stop)
        if output_hash == avatar_hash:
            raise MediaFailure("invalid_output", "数字人输出与原形象视频完全相同")
        _decode(output, config, shotdir, env, stop, video=True)
        # Round cumulative frame boundaries, avoiding per-shot accumulated drift.
        frame_end = math.ceil(total * FPS) if index == len(shots) - 1 else round(end * FPS)
        frames = frame_end - frame_start
        target = directory / f"normalized-{index:03d}.mp4"
        video_filter = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                        f"fps={FPS},tpad=stop_mode=clone:stop_duration=0.3,"
                        f"trim=end_frame={frames},setpts=PTS-STARTPTS")
        _execute([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(output),
                  "-map", "0:v:0", "-an", "-vf", video_filter, "-frames:v", str(frames),
                  "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", str(target)],
                 directory, env, stop, timeout=1800)
        normalized.append(target)
        results.append({"index": index, "start": offset, "duration": duration,
                        "avatar_id": shots[index]["avatar"].get("id"),
                        "avatar_version": shots[index]["avatar"].get("version"),
                        "avatar_sha256": avatar_hash, "path": str(output), "sha256": output_hash,
                        "engine": receipt.get("backend", "heygem-win-onnx"), "frames": frames})
        offset, frame_start = end, frame_end
    progress("合并镜头并保留完整配音", 85)
    concat = directory / "shots.txt"
    concat.write_text("\n".join(f"file '{path.name}'" for path in normalized) + "\n", encoding="utf-8")
    final = directory / "avatar.mp4"
    # Only the original complete audio is mapped. Bridge segment soundtracks
    # are discarded; no TTS, per-shot audio concatenation, or silent padding.
    _execute([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-f", "concat", "-safe", "1", "-i", str(concat),
              "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
              "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.9f}", "-movflags", "+faststart", str(final)],
             directory, env, stop, timeout=1800)
    progress("校验完整成片", 95)
    info = _probe(final, config, directory, env, stop)
    if (not info["has_video"] or not info["has_audio"]
            or any(abs(info.get(key, info["duration"]) - total) > 0.1
                   for key in ("duration", "audio_duration", "video_duration"))):
        raise MediaFailure("invalid_output", "完整视频时长与原配音不一致")
    _decode(final, config, directory, env, stop, video=True)
    result = {"path": str(final), **info, "sha256": _sha256(final, stop),
              "engine": "heygem-win-onnx", "model": capabilities["model"],
              "audio_sha256": audio_hash, "audio_duration": total, "audio_reused": True,
              "shots": results}
    _cancel(stop)
    progress("数字人视频已完成", 100)
    return result
