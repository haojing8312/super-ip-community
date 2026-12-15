"""Shared audio/video verification helpers and a non-executing retired narration entry."""
from __future__ import annotations

import hashlib
from functools import wraps
import json
import math
import os
from pathlib import Path
import shutil
import threading
from typing import Callable
from uuid import uuid4

from .media_runner import MediaFailure, run_command

Progress = Callable[[str, int], None]

# Apply only inside our Python children. The unmodified Skill spawns another
# Python runner and ffmpeg; propagate the launcher to that runner too so none of
# those console programs opens a window. No installation/sitecustomize changes.
_WINDOWLESS_LAUNCHER = '''import os, pathlib, runpy, subprocess, sys
launcher = str(pathlib.Path(__file__).resolve())
original_popen = subprocess.Popen
class HiddenPopen(original_popen):
    def __init__(self, args, *positional, **kwargs):
        if os.name == "nt":
            kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
            startup = kwargs.get("startupinfo") or subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
            kwargs["startupinfo"] = startup
            if isinstance(args, (list, tuple)) and args:
                command = list(args)
                name = pathlib.Path(str(command[0])).name.lower()
                if name in ("python", "python.exe", "python3", "pythonw.exe"):
                    i = 1
                    while i < len(command) and str(command[i]) in ("-B", "-s", "-u"):
                        i += 1
                    if i < len(command) and str(command[i]) != launcher and (str(command[i]) == "-m" or str(command[i]).endswith(".py")):
                        command.insert(i, launcher)
                args = command
        super().__init__(args, *positional, **kwargs)
subprocess.Popen = HiddenPopen
target = sys.argv[1:]
import faulthandler
faulthandler.enable(all_threads=True)
if target[0] == "-m":
    module = target[1]
    sys.argv = target[1:]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
else:
    sys.argv = target
    sys.path.insert(0, str(pathlib.Path(target[0]).resolve().parent))
    runpy.run_path(target[0], run_name="__main__")
'''


def _cancel(stop: threading.Event) -> None:
    if stop.is_set():
        raise MediaFailure("cancelled", "制作任务已取消")


def _media_errors(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except OSError as exc:
            raise MediaFailure("media_io_failed", "无法读取素材或写入任务目录，请检查文件状态及权限") from exc
    return guarded


def _execute(args, directory: Path, env: dict, stop: threading.Event,
             *, timeout: int = 1800, log: Path | None = None, stdout_path: Path | None = None) -> None:
    _cancel(stop)
    try:
        run_command(args, cwd=directory, env=env, log=log or directory / "runtime.log",
                    stop=stop, timeout=timeout,
                    **({"stdout_path": stdout_path} if stdout_path is not None else {}))
    except MediaFailure as exc:
        if stop.is_set() or exc.code == "interrupted":
            raise MediaFailure("cancelled", "制作任务已取消") from exc
        raise
    _cancel(stop)


def _python_command(python: str, target: list[str], directory: Path) -> list[str]:
    if os.name != "nt":
        return [python, *target]
    launcher = directory / "windowless-python.py"
    if not launcher.exists():
        launcher.write_text(_WINDOWLESS_LAUNCHER, encoding="utf-8")
    return [python, "-B", str(launcher), *target]


def _directory(workdir: Path, prefix: str) -> Path:
    directory = Path(workdir).resolve() / f"{prefix}-{uuid4().hex}"
    directory.mkdir(parents=True, exist_ok=False)
    return directory


def _executable(value: str) -> bool:
    return bool(value and (Path(value).is_file() if Path(value).is_absolute() else shutil.which(value)))


def _source(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8") if path.stat().st_size < 2 * 1024 * 1024 else ""
    except (OSError, UnicodeError):
        return ""


def supported_capabilities(config: dict) -> dict:
    """The retired local synthesis capability, without inspecting any runtime."""
    return {"engine": None, "model": None, "configured": False, "execution_verified": False,
            "retired": True, "message": "本机配音已停止支持，请使用云端配音；历史音频仍可试听和下载。",
            "speed": {"supported": False, "min": 0.5, "max": 2.0},
            "emotion": {"supported": False, "mode": "text", "default": "neutral"}}



def _asset_path(asset: dict) -> Path:
    path = Path(asset.get("path") or "").expanduser()
    if not path.is_absolute() or not path.is_file():
        raise MediaFailure("invalid_asset", "素材必须是存在的本地绝对路径")
    return path.resolve()


def _sha256(path: Path, stop: threading.Event) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            _cancel(stop)
            digest.update(chunk)
    _cancel(stop)
    return digest.hexdigest()


def _copy_asset(asset: dict, directory: Path, name: str, stop: threading.Event) -> tuple[Path, str]:
    source = _asset_path(asset)
    before = source.stat()
    if any(asset.get(key) is not None and asset[key] != value for key, value in
           (("size", before.st_size), ("mtime_ns", before.st_mtime_ns))):
        raise MediaFailure("asset_changed", "素材已发生变化，请重新创建任务")
    target = directory / (name + source.suffix.lower())
    digest = hashlib.sha256()
    with source.open("rb") as reader, target.open("xb") as writer:
        while chunk := reader.read(1024 * 1024):
            _cancel(stop)
            writer.write(chunk)
            digest.update(chunk)
    after = source.stat()
    actual = digest.hexdigest()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or (
            asset.get("sha256") and str(asset["sha256"]).lower() != actual):
        raise MediaFailure("asset_changed", "素材文件已变化，请重新创建任务")
    _cancel(stop)
    return target, actual


def _probe(path: Path, config: dict, directory: Path, env: dict, stop: threading.Event) -> dict:
    if not path.is_file() or path.stat().st_size <= 0:
        raise MediaFailure("missing_output", "未生成有效的媒体文件")
    log = directory / f"probe-{uuid4().hex}.json"
    try:
        _execute([config.get("ffprobe") or "ffprobe", "-v", "error", "-show_streams",
                  "-show_format", "-of", "json", str(path)], directory, env, stop, timeout=30, log=log)
        payload = json.loads(log.read_text(encoding="utf-8"))
        streams = payload.get("streams", [])
        durations = [float(value) for value in [payload.get("format", {}).get("duration"),
                     *[stream.get("duration") for stream in streams]] if value not in (None, "N/A", "")]
        duration = max(durations, default=0)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError()
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
        stream_durations = {}
        for kind, stream in (("audio", audio), ("video", video)):
            value = stream.get("duration")
            if value not in (None, "N/A", ""):
                number = float(value)
                if not math.isfinite(number) or number <= 0:
                    raise ValueError()
                stream_durations[kind + "_duration"] = number
        return {"duration": duration, "has_audio": bool(audio), "has_video": bool(video),
                "width": int(video.get("width", 0)), "height": int(video.get("height", 0)),
                "sample_rate": int(audio.get("sample_rate", 0)), "channels": int(audio.get("channels", 0)),
                **stream_durations}
    except (ValueError, TypeError, OSError) as exc:
        raise MediaFailure("invalid_output", "无法读取有效的媒体流与时长") from exc


def _decode(path: Path, config: dict, directory: Path, env: dict, stop: threading.Event,
            *, video: bool = False, audio: bool = True) -> None:
    command = [config.get("ffmpeg") or "ffmpeg", "-nostdin", "-v", "error", "-xerror",
               "-err_detect", "explode", "-i", str(path)]
    if video:
        command += ["-map", "0:v:0"]
    if audio:
        command += ["-map", "0:a:0"]
    try:
        _execute([*command, "-f", "null", "-"], directory, env, stop, timeout=600)
    except MediaFailure as exc:
        if exc.code == "runtime_failed":
            raise MediaFailure("invalid_output", "生成文件不完整或无法播放，请重新生成") from exc
        raise


def _media_environment(config: dict) -> dict:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
               PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    ffmpeg = Path(config.get("ffmpeg") or "ffmpeg")
    if ffmpeg.is_absolute():
        env["PATH"] = str(ffmpeg.parent) + os.pathsep + env.get("PATH", "")
    return env


@_media_errors
def render_narration(inputs: dict, workdir: Path, config: dict, stop: threading.Event,
                     progress: Progress) -> dict:
    _cancel(stop)
    raise MediaFailure("local_speech_retired", "本机配音已停止支持；历史音频仍可使用。需要重新配音时，请新建云端任务并确认费用。")
