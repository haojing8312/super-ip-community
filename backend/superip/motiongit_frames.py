"""Compare decoded frames to the helper's real seek checks, without another AI call."""
import hashlib
import math
from pathlib import Path
import uuid

from PIL import Image
from .media_runner import MediaFailure, run_command


def compare(expected, actual):
    with Image.open(expected) as ref, Image.open(actual) as got:
        if ref.size != got.size:
            return {"passed": False, "reason": "dimensions"}
        ref, got = ref.convert("L"), got.convert("L")
        ref.thumbnail((320, 320), Image.Resampling.LANCZOS)
        got = got.resize(ref.size, Image.Resampling.LANCZOS)
        a, b = bytes(ref.tobytes()), bytes(got.tobytes())
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a) / n
    vb = sum((x - mb) ** 2 for x in b) / n
    rmse = math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)) / n)
    correlation = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / n / math.sqrt(va * vb) if va * vb > .0001 else 0
    passed = rmse <= max(3, math.sqrt(va) * .35) and (va < 1 or correlation >= .92)
    return {"passed": passed, "rmse": round(rmse, 6), "correlation": round(correlation, 6)}


def verify(video, prepared, instance, helper, geo):
    rows = prepared.get("images", [])
    if prepared.get("repeatSeekVerified") is not True or not isinstance(rows, list) or not 1 <= len(rows) <= 6:
        raise MediaFailure("motion_preview_invalid", "模板没有返回完整的画面检查结果。")
    rows = sorted(rows, key=lambda row: row["frame"])
    seen = set()
    for row in rows:
        number, path = row.get("frame"), Path(row.get("file", "")).resolve()
        if type(number) is not int or not 0 <= number < geo["frames"] or number in seen or not path.is_relative_to(instance.resolve()) or not path.is_file():
            raise MediaFailure("motion_preview_invalid", "模板画面检查结果与本任务不一致。")
        seen.add(number)
        if hashlib.sha256(path.read_bytes()).hexdigest() != row.get("sha256"):
            raise MediaFailure("motion_preview_invalid", "模板预览文件已变化，请重新制作。")
    folder = instance / ("frame-check-" + uuid.uuid4().hex[:8])
    folder.mkdir()
    expression = "select=" + "+".join("eq(n\\," + str(row["frame"]) + ")" for row in rows)
    run_command([helper.config["ffmpeg"], "-v", "error", "-n", "-i", str(video), "-vf", expression,
                 "-fps_mode", "passthrough", "-frames:v", str(len(rows)), str(folder / "%03d.png")],
                cwd=helper.cwd, env=helper.env, log=folder / "decode.log", stop=helper.stop, timeout=180, owned_tree=True)
    checks = []
    for index, row in enumerate(rows, 1):
        checks.append({"frame": row["frame"], **compare(row["file"], folder / f"{index:03d}.png")})
    from .edit_template_library import _write
    _write(folder / "result.json", {"frames": checks, "passed": all(x["passed"] for x in checks)})
    if not all(x["passed"] for x in checks):
        raise MediaFailure("motion_frame_mismatch", "成片画面与模板预览不一致，原稿、配音和检查结果已保留，请重试。")
    return checks
