"""Freeze a user-selected recording as the narration source of a confirmed script."""
from pathlib import Path

from .media_runner import MediaFailure
from .production_audio import _cancel, _copy_asset, _decode, _execute, _media_environment, _probe, _sha256


def render_audio_source(inputs, directory, config, stop, progress):
    source = inputs.get("source_audio")
    if not isinstance(source, dict) or inputs.get("audio_source_confirmed") is not True:
        raise MediaFailure("invalid_audio_source", "请先核对并确认要使用的配音")
    root = Path(directory)
    _cancel(stop)
    progress("正在读取所选配音", 5)
    frozen, _ = _copy_asset(source, root, "source-audio", stop)
    env = _media_environment(config)
    info = _probe(frozen, config, root, env, stop)
    if not info.get("has_audio") or info.get("duration", 0) <= 0:
        raise MediaFailure("invalid_audio_source", "所选文件没有可用音轨，请更换音频或视频")
    _decode(frozen, config, root, env, stop)
    target = root / "narration.wav"
    progress("正在保存本次配音", 40)
    _execute([config.get("ffmpeg") or "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(frozen),
              "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(target)],
             root, env, stop, timeout=600)
    result = _probe(target, config, root, env, stop)
    expected = info.get("audio_duration") or info["duration"]
    if not result.get("has_audio") or result.get("has_video") or abs(result["duration"] - expected) > .1:
        raise MediaFailure("invalid_audio_source", "所选配音无法完整保存，请检查文件后重试")
    _decode(target, config, root, env, stop)
    _cancel(stop)
    progress("本次配音已保存", 100)
    return {"path": str(target), **result, "sha256": _sha256(target, stop),
            "engine": "imported_audio", "source_audio_asset_id": source["id"], "source_audio_version": source.get("version")}
