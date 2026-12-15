"""Read actual delivery frames using the packaged native-edit vision runtime."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .media_runner import MediaFailure, run_command
from .read_verification import file_digest

# Run in the verified portable component, which ships OpenCV and NumPy.
# Sample decoded output pixels; plans and agent reports are not appearance evidence.
CHECK_FRAMES = r"""
import json
import subprocess
import sys

import cv2
import numpy as np

cv2.setNumThreads(2)
ffmpeg, video, manifest, report = sys.argv[1:]
with open(manifest, encoding='utf-8') as f:
    pending = json.load(f)
sift = cv2.SIFT_create(nfeatures=1400)
matcher = cv2.BFMatcher()
references = {}
for identifier, path in pending.items():
    photo = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if photo is None:
        continue
    scale = min(1, 700 / max(photo.shape))
    if scale < 1:
        photo = cv2.resize(photo, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    keys, features = sift.detectAndCompute(photo, None)
    if features is not None and len(keys) >= 12:
        references[identifier] = (photo, keys, features)


def visible(reference, frame, keys, features):
    photo, source_keys, source_features = reference
    matches = [pair[0] for pair in matcher.knnMatch(source_features, features, k=2)
               if len(pair) == 2 and pair[0].distance < .72 * pair[1].distance]
    if len(matches) < 12:
        return False
    source = np.float32([source_keys[m.queryIdx].pt for m in matches])
    target = np.float32([keys[m.trainIdx].pt for m in matches])
    matrix, mask = cv2.findHomography(source, target, cv2.RANSAC, 3)
    if matrix is None or mask is None or mask.sum() < 12:
        return False
    h, w = photo.shape
    hits = source[mask.ravel() == 1]
    if cv2.contourArea(cv2.convexHull(hits)) < .08 * w * h:
        return False
    corners = cv2.perspectiveTransform(np.float32([[[0, 0], [w, 0], [w, h], [0, h]]]), matrix)[0]
    if not np.isfinite(corners).all() or not cv2.isContourConvex(corners):
        return False
    if cv2.contourArea(corners, oriented=True) < .04 * frame.size:
        return False
    if (corners.min(axis=0) < -3).any() or (corners.max(axis=0) > np.array(frame.shape[::-1]) + 3).any():
        return False
    # Check appearance across the whole image as well as local keypoints.
    warped = cv2.warpPerspective(frame, matrix, (w, h), flags=cv2.WARP_INVERSE_MAP | cv2.INTER_LINEAR)
    source = cv2.resize(photo, (96, 64), interpolation=cv2.INTER_AREA)
    target = cv2.resize(warped, (96, 64), interpolation=cv2.INTER_AREA)
    source, target = source[3:-3, 3:-3], target[3:-3, 3:-3]
    score = cv2.matchTemplate(target, source, cv2.TM_CCOEFF_NORMED)[0, 0]
    return bool(score >= .88 and cv2.absdiff(target, source).mean() <= 30)


found = {}
size = 960 * 540
with subprocess.Popen([ffmpeg, '-nostdin', '-v', 'error', '-i', video, '-an',
                       '-vf', 'fps=4:start_time=0,scale=960:540', '-pix_fmt', 'gray',
                       '-f', 'rawvideo', '-'], stdout=subprocess.PIPE) as child:
    n = 0
    while references:
        data = child.stdout.read(size)
        if not data:
            if child.wait() != 0:
                raise RuntimeError('Delivery frame decoding failed')
            break
        if len(data) != size:
            raise RuntimeError('Incomplete decoded frame')
        frame = np.frombuffer(data, np.uint8).reshape(540, 960)
        keys, features = sift.detectAndCompute(frame, None)
        if features is not None and len(keys) >= 12:
            for identifier in list(references):
                if visible(references[identifier], frame, keys, features):
                    found[identifier] = n / 4
                    del references[identifier]
        n += 1
    if child.poll() is None:
        child.terminate()
        child.wait()
with open(report, 'w', encoding='utf-8') as f:
    json.dump({'seconds_by_id': found}, f)
"""


def verify(executor, video, required):
    inputs = executor.job["_runner_inputs"]
    executor.progress("正在核对最终成片中的指定画面", 98)
    verify_rendered(video, required, inputs.get("visual_candidates", []), python=executor.runtime.python,
                    ffmpeg=executor.runtime.config["ffmpeg"], env=executor.runtime.env,
                    directory=executor.directory, logs=executor.logs, stop=executor.stop)


def verify_rendered(video, required, visual_candidates, *, python, ffmpeg, env, directory, logs, stop):
    candidates = {item["id"]: item for item in visual_candidates
                  if item.get("article_usage") == "required"}
    images = {}
    for identifier in required:
        item = candidates.get(identifier)
        if not item or item.get("kind") != "image":
            raise MediaFailure("article_picture_changed", "指定画面缺少冻结的原图，请重新选择后再制作。")
        path = Path(item["_path"])
        if not path.is_file() or file_digest(path) != item["sha256"]:
            raise MediaFailure("article_picture_changed", "指定画面的原图已变化，当前成片未交付。")
        images[identifier] = str(path)
    with TemporaryDirectory(prefix="article-picture-", dir=directory) as temp:
        request, report = Path(temp) / "images.json", Path(temp) / "frames.json"
        request.write_text(json.dumps(images), encoding="utf-8")
        try:
            run_command([str(python), "-I", "-B", "-c", CHECK_FRAMES, str(ffmpeg), str(video), str(request), str(report)],
                        cwd=directory, env=env, log=logs / "article-pictures.log", stop=stop, timeout=1800, owned_tree=True)
            observed = json.loads(report.read_text(encoding="utf-8"))["seconds_by_id"]
        except (MediaFailure, OSError, ValueError, KeyError) as exc:
            if stop.is_set():
                raise
            raise MediaFailure("article_picture_check_failed", "暂时无法核对指定画面，当前成片未交付。") from exc
    missing = [candidates[key]["name"] for key in images if key not in observed]
    (logs / "article-picture-verification.json").write_text(
        json.dumps({"output_sha256": file_digest(video), "seconds_by_id": observed, "missing_count": len(missing)}),
        encoding="utf-8")
    if missing:
        raise MediaFailure("article_picture_missing", "最终成片中未核对到指定画面：" + "、".join(missing),
                           details={"missing_count": len(missing)})
