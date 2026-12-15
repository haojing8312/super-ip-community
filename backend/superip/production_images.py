"""Bounded local image inspection and adaptation; source files stay untouched."""
from __future__ import annotations

import json
import math
from pathlib import Path
from uuid import uuid4

from .media_runner import MediaFailure
from .production_audio import _cancel, _decode, _execute, _media_environment

MAX_IMAGE_PIXELS = 16_000_000
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_SOURCE_PIXELS = 64_000_000
MAX_SOURCE_BYTES = 100 * 1024 * 1024
_MIMES = {"png": "image/png", "mjpeg": "image/jpeg", "webp": "image/webp"}


def _probe_image(path, directory, config, stop):
    _cancel(stop)
    path, directory = Path(path), Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    # Each probe owns one structured output; diagnostics use a separate log.
    result = directory / f"image-probe-{uuid4().hex}.json"
    try:
        _execute([config.get("ffprobe") or "ffprobe", "-v", "error", "-select_streams", "v:0",
                  "-show_entries", "stream=width,height,codec_name,pix_fmt", "-of", "json", str(path)],
                 directory, _media_environment(config), stop, timeout=30,
                 log=result.with_suffix(".log"), stdout_path=result)
    except MediaFailure as exc:
        if exc.code == "runtime_failed":
            raise MediaFailure("image_unreadable", "无法读取这张图片，请检查文件是否完整或更换图片") from exc
        raise
    try:
        streams = json.loads(result.read_text(encoding="utf-8"))["streams"]
        if not streams:
            raise MediaFailure("image_unreadable", "图片没有可读取的画面，请更换图片")
        stream = streams[0]
        width, height = int(stream["width"]), int(stream["height"])
        codec = stream["codec_name"]
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise MediaFailure("image_probe_failed", "暂时无法检查图片信息，请重试；原图片已保留") from exc
    if codec not in _MIMES:
        raise MediaFailure("image_format_unsupported", "图片格式暂不支持，请使用 PNG、JPEG 或 WebP 图片")
    if min(width, height) < 1:
        raise MediaFailure("image_unreadable", "图片内容不完整或无法解码，请更换图片")
    return {"width": width, "height": height, "has_video": True, "has_audio": False,
            "mime_type": _MIMES[codec]}


def inspect_image(path, directory, config, stop, *, max_pixels=MAX_IMAGE_PIXELS):
    _cancel(stop)
    info = _probe_image(path, directory, config, stop)
    if info["width"] * info["height"] > max_pixels:
        raise MediaFailure("image_dimensions_exceeded", "图片尺寸超过处理上限，请缩小图片后重试")
    try:
        _decode(path, config, directory, _media_environment(config), stop, video=True, audio=False)
    except MediaFailure as exc:
        if exc.code == "invalid_output":
            raise MediaFailure("image_unreadable", "图片内容不完整或无法解码，请更换图片") from exc
        raise
    return info


def prepare_image(path, directory, config, stop, *, size=None, png=False,
                  max_pixels=MAX_IMAGE_PIXELS, max_bytes=MAX_IMAGE_BYTES):
    """Return a checked source or a separate FFmpeg copy, fitting without cropping.

    The larger source limits bound decoding. Byte adaptation is finite and keeps
    PNG/WebP transparency by using PNG; JPEG sources can retain JPEG encoding.
    """
    _cancel(stop)
    path = Path(path)
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise MediaFailure("image_source_too_large", "图片文件过大，请选择不超过 100MB 的图片")
    info = _probe_image(path, directory, config, stop)
    width, height = info["width"], info["height"]
    if width * height > MAX_SOURCE_PIXELS:
        raise MediaFailure("image_source_too_large", "图片尺寸过大，请选择不超过 6400 万像素的图片")
    if not size and not png and width * height <= max_pixels and path.stat().st_size <= max_bytes:
        return path, inspect_image(path, directory, config, stop, max_pixels=max_pixels)
    if size:
        width, height = size
        if not all(isinstance(n, int) and n > 0 for n in size) or width * height > max_pixels:
            raise MediaFailure("invalid_image_size", "封面目标尺寸无效，请重新选择")
    else:
        factor = min(1, math.sqrt(max_pixels / (width * height)))
        width, height = max(1, int(width * factor)), max(1, int(height * factor))
    work = Path(directory) / f"image-adapt-{uuid4().hex}"
    work.mkdir(parents=True, exist_ok=False)
    use_jpeg = info["mime_type"] == "image/jpeg" and not png
    # Keep each attempt for diagnostics and never overwrite a source or an
    # earlier result. One frame prevents animation from expanding the workload.
    for attempt in range(8):
        _cancel(stop)
        target = work / f"image-{attempt}.{'jpg' if use_jpeg else 'png'}"
        filters = (f"format=rgba,scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
                   f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x181b1c,setsar=1")
        encode = (["-c:v", "mjpeg", "-pix_fmt", "yuvj444p", "-q:v", str(min(12, 2 + attempt * 2))] if use_jpeg else
                  ["-c:v", "png", "-compression_level", "9", "-pix_fmt", "rgba"])
        try:
            _execute([config.get("ffmpeg") or "ffmpeg", "-nostdin", "-v", "error", "-xerror",
                      "-err_detect", "explode", "-i", str(path), "-map", "0:v:0", "-an",
                      "-vf", filters, "-frames:v", "1", *encode, "-update", "1", str(target)],
                     work, _media_environment(config), stop, timeout=120, log=work / f"encode-{attempt}.log")
        except MediaFailure as exc:
            if exc.code == "runtime_failed":
                raise MediaFailure("image_adaptation_failed", "图片自动处理未完成，原图片已保留，请重试或更换图片") from exc
            raise
        checked = inspect_image(target, work, config, stop, max_pixels=max_pixels)
        if 0 < target.stat().st_size <= max_bytes:
            return target, checked
        # Start with optimal encoding, then reduce dimensions proportionally.
        factor = min(.85, math.sqrt(max_bytes / target.stat().st_size) * .92)
        width, height = max(1, int(width * factor)), max(1, int(height * factor))
    raise MediaFailure("image_adaptation_failed", "图片自动压缩后仍过大，原图片已保留，请更换图片")
