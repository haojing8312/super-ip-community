"""Explicitly requested, content-addressed sample videos; never catalog prefetch."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import time
import uuid

import httpx

from .feature_trust import checked_path, FeatureError
from .feature_updates import _process_lock
from .media_runner import MediaFailure

ORIGIN = "https://community.invalid/downloads/previews/"


def legacy_preview_url(spec):
    if (not isinstance(spec, dict) or not isinstance(spec.get("sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", spec["sha256"])
            or type(spec.get("bytes")) is not int or not 0 < spec["bytes"] <= 64 * 1024 * 1024
            or not isinstance(spec.get("file"), str) or not spec["file"].endswith(".mp4")):
        raise MediaFailure("edit_effect_sample_unavailable", "效果预览信息不完整")
    return ORIGIN + spec["sha256"] + ".mp4"


def preview_url(spec):
    from .public_distribution import sources
    original = legacy_preview_url(spec)
    return sources("previews", spec["sha256"], spec["sha256"] + ".mp4", original)[0].url


def _valid(path, spec):
    if not path.is_file() or path.stat().st_size != spec["bytes"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == spec["sha256"]


@contextmanager
def _wait_lock(path):
    started = time.monotonic()
    while True:
        guard = _process_lock(path)
        try:
            guard.__enter__()
            break
        except FeatureError as error:
            if error.code != "feature_update_busy" or time.monotonic() - started > 90:
                raise
            time.sleep(.1)
    try:
        yield
    finally:
        guard.__exit__(None, None, None)


def preview_path(spec, data_dir, *, download=False, transport=None):
    from .public_distribution import sources
    candidates = sources("previews", spec["sha256"], spec["sha256"] + ".mp4", legacy_preview_url(spec))
    if data_dir is None:
        raise MediaFailure("edit_effect_sample_unavailable", "效果预览尚未缓存")
    root = Path(data_dir).absolute() / "previews"
    target = checked_path(root, spec["sha256"] + ".mp4")
    if _valid(target, spec):
        return target
    if not download:
        raise MediaFailure("edit_effect_sample_unavailable", "首次预览需要联网获取样片")
    temporary = checked_path(root, "attempts/" + spec["sha256"] + "-" + uuid.uuid4().hex + ".partial")
    started = time.monotonic()
    try:
        with _wait_lock(checked_path(root, spec["sha256"] + ".lock")):
            if _valid(target, spec):
                return target
            temporary.parent.mkdir(parents=True, exist_ok=True)
            failure = None
            for source in candidates:
                count, hashed = 0, hashlib.sha256()
                try:
                    with httpx.Client(timeout=httpx.Timeout(20, connect=10), trust_env=False, follow_redirects=False,
                                      transport=transport) as client, client.stream("GET", source.url, headers={"Accept-Encoding": "identity"}) as response:
                        if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                            raise ValueError("Unexpected preview response")
                        with temporary.open("wb") as output:
                            for chunk in response.iter_bytes(256 * 1024):
                                count += len(chunk)
                                if count > spec["bytes"] or time.monotonic() - started > 120:
                                    raise ValueError("Preview size or time limit exceeded")
                                hashed.update(chunk); output.write(chunk)
                            output.flush(); os.fsync(output.fileno())
                    if count != spec["bytes"] or hashed.hexdigest() != spec["sha256"]:
                        raise ValueError("Preview content does not match its pinned identity")
                    failure = None
                    break
                except (httpx.HTTPError, ValueError) as exc:
                    failure = exc
            if failure is not None:
                raise failure
            os.replace(temporary, target)
        return target
    except Exception as error:
        # Keep partial bytes and the exact failure stage/type for diagnosis;
        # no provider credentials or arbitrary download URLs are involved.
        import json
        root.mkdir(parents=True, exist_ok=True)
        record = {"sha256": spec["sha256"], "stage": "preview-download", "error_type": type(error).__name__,
                  "message": str(error) if isinstance(error, (ValueError, FeatureError)) else "Preview network transfer failed",
                  "seconds": round(time.monotonic() - started, 3)}
        with checked_path(root, "failures.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(record, ensure_ascii=False) + "\n")
        raise MediaFailure("edit_preview_download_failed", "预览暂时无法加载，请检查网络后重试；已选效果会保留") from error
