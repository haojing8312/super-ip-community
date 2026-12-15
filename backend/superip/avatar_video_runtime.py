"""Historical shot timing validation and a non-executing retired pipeline entry."""
from __future__ import annotations

import math
from pathlib import Path
import shutil

from .media_runner import MediaFailure


def resolve_shot_timing(shots, duration):
    if (not isinstance(shots, list) or not 1 <= len(shots) <= 32
            or isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not math.isfinite(duration) or duration <= 0):
        raise MediaFailure("invalid_timeline", "完整配音或镜头配置无效")
    explicit = []
    for shot in shots:
        if not isinstance(shot, dict) or not isinstance(shot.get("avatar"), dict):
            raise MediaFailure("invalid_timeline", "每个镜头都需要选择视频形象")
        seconds = shot.get("duration")
        if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < .25):
            raise MediaFailure("invalid_timeline", "每个镜头至少需要 0.25 秒")
        explicit.append(seconds)
    remaining = duration - sum(value or 0 for value in explicit)
    unset = sum(value is None for value in explicit)
    resolved = [{"avatar": shot["avatar"], "duration": seconds if seconds is not None else remaining / unset}
                for shot, seconds in zip(shots, explicit)]
    if any(shot["duration"] < .25 for shot in resolved) or abs(sum(shot["duration"] for shot in resolved) - duration) >= .05:
        raise MediaFailure("invalid_timeline", "镜头时长须覆盖完整配音，且每个镜头至少 0.25 秒")
    resolved[-1]["duration"] += duration - sum(shot["duration"] for shot in resolved)
    if resolved[-1]["duration"] < .25:
        raise MediaFailure("invalid_timeline", "最后一个镜头不足 0.25 秒，请调整镜头时长")
    return resolved


def run_avatar_video(config, job, root, progress, stop):
    if stop.is_set():
        raise MediaFailure("cancelled", "制作任务已取消")
    raise MediaFailure("local_speech_retired", "旧版本机配音与视频生成已停止支持；历史结果仍可使用。")
