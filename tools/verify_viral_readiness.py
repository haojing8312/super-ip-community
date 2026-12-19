"""Read-only local media and RunningHub contract checks. Never opens a service client."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from superip.community_runtime.generation_catalog import MODELS
from superip.viral_contract import IMAGE_LABELS, IMAGE_LIMITS, VIRAL_RECIPES


class CheckFailed(ValueError):
    """An error safe to report without exposing a filename or command line."""


def local_path(value):
    raw = str(value)
    if "://" in raw or raw.startswith(("\\\\", "//")) or ":" in Path(raw).name:
        raise CheckFailed("仅支持本机文件")
    path = Path(raw).resolve(strict=True)
    if str(path).startswith(("\\\\", "//")) or not path.is_file() or not path.stat().st_size:
        raise CheckFailed("素材文件不可用")
    return path


def connection_info():
    """Only return the existence of the two relevant connections and active preference."""
    file = Path(os.getenv("SIP_COMMUNITY_HOME", "E:/super-ip-community-data")) / "workbench.sqlite"
    try:
        if file.drive.upper() != "E:" or not file.is_absolute() or file.resolve().drive.upper() != "E:":
            return {"state": "invalid_home"}
        if not file.is_file():
            return {"state": "missing"}
        # An immutable connection cannot see pending WAL transactions.
        for suffix in ("-wal", "-journal"):
            sidecar = Path(str(file) + suffix)
            if sidecar.exists() and sidecar.stat().st_size:
                return {"state": "pending_writes"}
        url = local_path(file).as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(url, uri=True, timeout=2)) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA temp_store=MEMORY")
            rows = dict(
                conn.execute("""
                SELECT c.service, d.service IS NOT NULL FROM connections c
                LEFT JOIN direct_services d ON d.service=c.service AND d.revision=c.revision
                WHERE c.service IN ('workbuddy','runninghub') AND c.revision<>''
            """)
            )
    except (OSError, sqlite3.Error, ValueError):
        return {"state": "unavailable"}
    route = "runninghub" if "runninghub" in rows else None
    if "workbuddy" in rows and not rows.get("runninghub"):
        route = "workbuddy"
    return {
        "state": "checked",
        "workbuddy": "workbuddy" in rows,
        "runninghub": "runninghub" in rows,
        "route": route,
    }


def run(executable, args):
    binary = shutil.which(executable)
    if not binary:
        raise CheckFailed(f"未找到 {executable}")
    try:
        result = subprocess.run(
            [binary, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=90,
            check=True,
            env={k: v for k, v in os.environ.items() if k not in {"FFREPORT"}},
        )
    except (OSError, subprocess.SubprocessError):
        raise CheckFailed(f"{executable} 无法读取或解码素材") from None
    return result.stdout


def inspect_video(value, start, seconds, *, result=False):
    path = local_path(value)
    policy = [
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "mov,matroska,avi,flv,mpegts,mpeg",
    ]
    try:
        doc = json.loads(
            run(
                "ffprobe",
                [
                    *policy,
                    "-show_entries",
                    "stream=codec_type,width,height,duration:format=duration",
                    "-of",
                    "json",
                    str(path),
                ],
            )
        )
        video = next(s for s in doc["streams"] if s["codec_type"] == "video")
        duration = float(video.get("duration") or doc["format"]["duration"])
        if not video.get("width") or not video.get("height") or not math.isfinite(duration):
            raise ValueError
    except CheckFailed:
        raise
    except (KeyError, StopIteration, TypeError, ValueError):
        raise CheckFailed("未识别到有效视频或时长") from None
    if result and abs(duration - seconds) > 0.12:
        raise CheckFailed("成片时长与指定片长相差超过 0.12 秒，请核对")
    if not result and start + seconds > duration + 0.06:
        raise CheckFailed("所选片段超出原片")
    cut = [] if result else ["-ss", str(start), "-t", str(seconds)]
    decoded = run(
        "ffmpeg",
        [
            "-nostdin",
            "-xerror",
            *policy,
            *cut,
            "-threads",
            "2",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-progress",
            "pipe:1",
            "-f",
            "null",
            "-",
        ],
    )
    if not any(int(line[6:]) > 0 for line in decoded.splitlines() if line.startswith(b"frame=")):
        raise CheckFailed("未解码到视频帧")
    return {
        "width": video["width"],
        "height": video["height"],
        "seconds": round(duration, 3),
        "has_audio": any(s["codec_type"] == "audio" for s in doc["streams"]),
    }


def inspect_photo(value):
    path = local_path(value)
    try:
        with Image.open(path, formats=("JPEG", "PNG", "WEBP")) as img:
            img.load()
            return {"width": img.width, "height": img.height, "bytes": path.stat().st_size}
    except (OSError, Image.DecompressionBombError, ValueError):
        raise CheckFailed("图片不可读取，请选 JPG、PNG 或 WebP") from None


def inspect_contract(recipe, seconds, count):
    """Check the catalog used by the actual renderer, including optional input positions."""
    spec = VIRAL_RECIPES[recipe]
    model = MODELS.get(spec["model"])
    if not (
        model
        and model["provider_code"] == "runninghub"
        and model["operation"] == "video_generate"
        and "video" in model["output_kinds"]
        and model.get("endpoint")
    ):
        raise CheckFailed("本机视频模型与复刻契约不符")
    slots = {s["slot"]: s for s in model["asset_slots"]}
    sources = {n[2] for n in model["nodes"] or []}
    props = model["parameter_schema"]["properties"]
    if not {"p:prompt", "p:duration"} <= sources or not {"prompt", "duration"} <= props.keys():
        raise CheckFailed("缺少画面或时长节点")
    if not props["duration"]["minimum"] <= seconds <= min(spec["max_seconds"], props["duration"]["maximum"]):
        raise CheckFailed("时长不在当前模型范围")
    images = slots.get("imageUrls", {})
    if images.get("kind") != "image" or images.get("max_count") != IMAGE_LIMITS[recipe]:
        raise CheckFailed("图片槽位与制作方式不匹配")
    if not max(1, images["min_count"]) <= count <= images["max_count"]:
        raise CheckFailed(f"此路线需要 1 至 {images['max_count']} 张参考图")
    required_slots = {"imageUrls": count}
    if spec["reference"]:
        slot = "videoUrl" if recipe == "viral_edit" else "videoUrls"
        if slots.get(slot, {}).get("kind") != "video":
            raise CheckFailed("缺少视频槽位")
        required_slots[slot] = 1
    for slot, num in required_slots.items():
        for i in range(num):
            if not any(source.startswith(f"a:{slot}:{i}:") for source in sources):
                raise CheckFailed(f"缺少 {slot} 第 {i + 1} 个工作流输入")
    return required_slots, images["max_size"]


def inspect_route(args, recipe):
    spec = VIRAL_RECIPES[recipe]
    record = {
        "recipe": recipe,
        "model": spec["model"],
        "seconds": args.seconds,
        "local_ok": False,
        "provider_verified": False,
    }
    try:
        if not math.isfinite(args.start) or args.start < 0:
            raise CheckFailed("起点必须是非负秒数")
        for binary in ("ffmpeg", "ffprobe"):
            if not shutil.which(binary):
                raise CheckFailed(f"未找到 {binary}")
        if args.seconds < 1 or args.seconds > spec["max_seconds"]:
            raise CheckFailed(f"本地制作时长为 1 至 {spec['max_seconds']} 秒")
        if recipe == "viral_story" and not args.products:
            raise CheckFailed("短剧带货需要商品图")
        if len(args.people) > 2:
            raise CheckFailed("人物照片最多两张")
        roles = [(key, path) for key in IMAGE_LABELS for path in getattr(args, key)]
        record["slots"], size_limit = inspect_contract(recipe, args.seconds, len(roles))
        record["images"] = []
        seen = set()
        for role, path in roles:
            key = role, local_path(path)
            if key in seen:
                raise CheckFailed("同一角色中请勿重复添加同一张图")
            seen.add(key)
            meta = inspect_photo(path)
            if meta["bytes"] > size_limit:
                raise CheckFailed("图片大于本机工作流单图上限，请先压缩")
            record["images"].append({"role": role, **meta})
        if spec["reference"]:
            if not args.video:
                raise CheckFailed("请选择视频")
            record["source"] = inspect_video(args.video, args.start, args.seconds)
            record["start"] = args.start
        elif args.recipe != "all" and (args.video or args.start):
            raise CheckFailed("多图成片不接收原视频或片段起点")
        if args.result:
            record["result"] = inspect_video(args.result, 0, args.seconds, result=True)
        record["local_ok"] = True
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
        # Paths, media content and process arguments should never appear in exported reports.
        record["issue"] = str(exc) if isinstance(exc, CheckFailed) else "素材或本机模型目录不可用"
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description="本机检查复刻素材和已下载成片，不上传、不核价。")
    parser.add_argument("--recipe", choices=["all", *VIRAL_RECIPES], default="all")
    parser.add_argument("--video")
    parser.add_argument("--result")
    for flag, role in (
        ("person", "people"),
        ("outfit", "images"),
        ("product", "products"),
        ("background", "store"),
    ):
        parser.add_argument("--" + flag, metavar="IMAGE", action="append", default=[], dest=role)
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--seconds", type=int, default=5)
    parser.add_argument("--check-config", action="store_true")
    args = parser.parse_args(argv)
    if args.result and args.recipe == "all":
        parser.error("验片时请指定一条 --recipe 路线")
    routes = list(VIRAL_RECIPES) if args.recipe == "all" else [args.recipe]
    report = {
        "routes": [inspect_route(args, key) for key in routes],
        "online": "not_tested",
        "review": {
            "quote": None,
            "actual_cost": None,
            "elapsed_seconds": None,
            "identity_and_garment": None,
            "product": None,
            "dialogue": None,
            "usable": None,
        },
    }
    if args.check_config:
        report["configuration"] = connection_info()
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if all(route["local_ok"] for route in report["routes"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
