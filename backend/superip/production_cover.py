"""Frame selection and deterministic cover typography using installed FFmpeg."""
from __future__ import annotations

import math
from pathlib import Path
import struct
from threading import Event

from .media_runner import MediaFailure, probe_media
from .production_edit import _color, _drawtext, _freeze, _number, _prepare_font, _run, _text, _wrap


CAPABILITIES = {
    "frame_selection": True, "local_background": True, "text_layers": True,
    "rotation": True, "rounded_mask": True,
    "templates": ["default", "dark", "yellow", "card"],
    "coordinate_system": "pixel_center", "cover_video": False,
}


def run_cover_attempts(inputs, directory, stop, progress, render, retryable):
    limit = 3 if inputs.get("_generation_attempts") == 3 else 1
    for attempt in range(1, limit + 1):
        if stop.is_set():
            raise MediaFailure("cancelled", "封面生成已停止")
        work = Path(directory)
        if attempt > 1:
            work = work / f"cover-attempt-{attempt}"
            work.mkdir()
            progress(f"正在重试封面（第 {attempt} 次生成）", 10)
        try:
            return render(work)
        except MediaFailure as exc:
            if attempt == limit or exc.code not in retryable:
                raise


def render_cover(inputs: dict, workdir: Path, config: dict, stop: Event, progress) -> dict:
    return run_cover_attempts(inputs, workdir, stop, progress,
                              lambda work: _render_cover(inputs, work, config, stop, progress),
                              {"runtime_failed"})


def _render_cover(inputs: dict, workdir: Path, config: dict, stop: Event, progress) -> dict:
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    cover = inputs.get("cover", inputs)
    ffmpeg, ffprobe = config.get("ffmpeg") or "ffmpeg", config.get("ffprobe") or "ffprobe"
    width = _number(cover.get("width", 1080), "封面宽度", 64, 4096)
    height = _number(cover.get("height", 1920), "封面高度", 64, 4096)
    if width != int(width) or height != int(height) or width * height > 12000000:
        raise MediaFailure("invalid_input", "封面尺寸必须为整数且最多 1200 万像素")
    width, height = int(width), int(height)
    template = cover.get("template", "default")
    if template not in CAPABILITIES["templates"]:
        raise MediaFailure("invalid_input", "封面模板无效")
    raw_layers = cover.get("layers", [])
    if not isinstance(raw_layers, list) or len(raw_layers) > 30:
        raise MediaFailure("invalid_input", "文字图层必须为列表，最多 30 层")
    layers = []
    for layer in raw_layers:
        if not isinstance(layer, dict):
            raise MediaFailure("invalid_input", "文字图层格式无效")
        text = _text(layer.get("text"), "图层文字")
        from .text_script import TEXT_POLICY, simplified
        if inputs.get("_text_policy") == TEXT_POLICY:
            text = simplified(text)
        layers.append({
            "text": text,
            "x": _number(layer.get("x", width / 2), "图层 X 坐标", 0, width),
            "y": _number(layer.get("y", height / 2), "图层 Y 坐标", 0, height),
            "font_size": _number(layer.get("font_size", width * .09), "图层字号", 8, 500),
            "color": _color(layer.get("color", "#FFE044" if template == "yellow" else "#FFFFFF")),
            "rotation": _number(layer.get("rotation", 0), "旋转角度", -360, 360),
        })
    mask = cover.get("mask") or {}
    if not isinstance(mask, dict) or not isinstance(mask.get("enabled", False), bool):
        raise MediaFailure("invalid_input", "遮罩设置无效")
    opacity = _number(mask.get("opacity", .45), "遮罩透明度", 0, 1)
    mask_color = _color(mask.get("color", "#000000"))
    radius = _number(mask.get("roundness", 0), "遮罩圆角", 0, min(width, height) / 2)
    progress("校验封面输入并提取选定画面", 5)
    source, digest = _freeze(cover.get("video"), workdir, "cover-source", stop)
    info = probe_media(source, ffprobe)
    if not info["has_video"]:
        raise MediaFailure("missing_video", "封面来源没有视频流")
    at = _number(cover.get("at", 0), "封面选帧时间", 0, info["duration"])
    if at >= info["duration"]:
        raise MediaFailure("invalid_input", "选帧时间必须早于视频结束")
    background_sha256 = None
    if cover.get("background"):
        background, background_sha256 = _freeze(cover["background"], workdir, "background", stop)
        frame_args = ["-i", background]
    else:
        frame_args = ["-i", source, "-ss", f"{at:.6f}"]
    frame = workdir / "frame.png"
    fit = cover.get("background_fit", "cover")
    if fit not in {"cover", "contain", "contain_blur"}:
        raise MediaFailure("invalid_input", "封面适配方式不可用")
    frame_filter = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
                    if cover.get("background") and fit == "contain" else
                    f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1")
    if cover.get("background") and fit == "contain_blur":
        from .manual_cover_assets import adapt_cover
        from .publishing import PublishingError
        try:
            frame.write_bytes(adapt_cover(Path(background).read_bytes(), (width, height),
                                          legacy=not bool(cover.get('_cover_asset_fit'))))
        except PublishingError as exc:
            raise MediaFailure(exc.code, exc.message) from exc
    else:
        _run([ffmpeg, "-y", "-v", "error", "-nostdin", *frame_args,
              "-vf", frame_filter,
              "-frames:v", "1", "-update", "1", frame], workdir, config, stop)
    if not frame.is_file() or frame.stat().st_size < 32:
        raise MediaFailure("invalid_frame", "该时间点没有可提取的视频画面")
    font, font_path = _prepare_font(cover.get("font"), workdir) if layers else (None, None)
    graph = []
    if template == "dark":
        graph.append(f"[0:v]drawbox=x=0:y=0:w=iw:h=ih:color=#101015:t=fill,format=rgba[base]")
    elif template == "card":
        margin = max(4, int(width * .04))
        graph.append(f"[0:v]drawbox=x={margin}:y={margin}:w=iw-{2 * margin}:h=ih-{2 * margin}:"
                     f"color=white@0.85:t={max(2, int(width * .008))},format=rgba[base]")
    else:
        graph.append("[0:v]format=rgba[base]")
    current = "base"
    if mask.get("enabled"):
        # Rounded rectangle alpha, kept independent from text layers.
        distance = (f"pow(max(abs(X-W/2)-(W/2-{radius:g}),0),2)+"
                    f"pow(max(abs(Y-H/2)-(H/2-{radius:g}),0),2)")
        alpha = f"if(lte({distance},{radius * radius:g}),{255 * opacity:g},0)"
        graph.append(f"color=c={mask_color}:s={width}x{height}:d=1,format=rgba,"
                     f"geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='{alpha}'[mask]")
        graph.append("[base][mask]overlay=0:0:format=auto[masked]")
        current = "masked"
    for index, layer in enumerate(layers):
        text = _wrap(layer["text"], width * .9, layer["font_size"])
        size = layer["font_size"]
        stroke = max(1, size * (.055 if template == "yellow" else .025))
        # A full-size transparent canvas keeps exact center anchoring for multiline text.
        # Rotation expands its canvas; overlay offsets account for that expansion.
        text_filter = _drawtext(workdir, f"cover-text-{index}", text, font, size,
                                layer["color"], stroke, "#101010", "(w-text_w)/2", "(h-text_h)/2")
        angle = layer["rotation"] * math.pi / 180
        graph.append(f"color=c=black@0:s={width}x{height}:d=1,format=rgba,{text_filter},"
                     f"rotate={angle:.10f}:ow=rotw({angle:.10f}):oh=roth({angle:.10f}):c=none[layer{index}]")
        graph.append(f"[{current}][layer{index}]overlay=x={layer['x']:g}-overlay_w/2:"
                     f"y={layer['y']:g}-overlay_h/2:format=auto[composed{index}]")
        current = f"composed{index}"
    graph.append(f"[{current}]format=rgb24[out]")
    filter_graph = ";\n".join(graph)
    (workdir / "cover-filter.txt").write_text(filter_graph, encoding="utf-8")
    output = workdir / "cover.png"
    progress("渲染封面文字与遮罩", 40)
    # FFmpeg 9 removed -filter_complex_script. The bounded (30-layer) graph fits
    # one argument; -filter_complex also supports older configured runtimes.
    _run([ffmpeg, "-y", "-hide_banner", "-nostdin", "-i", frame,
          "-filter_complex", filter_graph, "-map", "[out]", "-frames:v", "1",
          "-update", "1", output], workdir, config, stop)
    progress("校验封面图片", 90)
    if not output.is_file():
        raise MediaFailure("invalid_output", "封面没有生成图片文件")
    with output.open("rb") as stream:
        header = stream.read(24)
    if len(header) != 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", header[16:24]) != (width, height):
        raise MediaFailure("invalid_output", "封面 PNG 格式或尺寸检查失败")
    _run([ffmpeg, "-v", "error", "-xerror", "-err_detect", "explode", "-i", output,
          "-frames:v", "1", "-f", "null", "-"], workdir, config, stop, timeout=60)
    progress("封面图片已完成", 100)
    return {"path": str(output), "width": width, "height": height, "mime_type": "image/png",
            "source_sha256": digest, "background_sha256": background_sha256, "at": at,
            "font_path": font_path, "template": template, "capabilities": CAPABILITIES}
