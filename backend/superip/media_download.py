"""Private media range downloads with durable, account-bound partial files."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

import httpx


def _atomic_json(path: Path, value: dict) -> None:
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def download(service, user_key, asset_id, destination, sha, *, expected_size=None,
             expected_mime=None, validate_media=None, cancel_event=None, on_progress=None):
    # Imported only after CloudMediaService initialization; the HTTP/auth service
    # remains the single owner of account validation and safe error projection.
    from .cloud_media import (CloudIntegrityError, CloudMediaError,
                              CloudTrackingCancelled, CloudUnavailableError)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    tenant = service._headers(user_key).get("tenant-id", "")
    identity = {"base": service.base_url, "user": user_key, "tenant": tenant,
                "asset": asset_id, "sha256": sha, "size": expected_size,
                "mime": expected_mime, "destination": str(destination.resolve())}
    scope = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    partial = destination.with_name("." + destination.name + "." + scope[:24] + ".part")
    metadata = partial.with_name(partial.name + ".json")
    expected_etag = '"' + sha + '"'
    total = expected_size
    offset = 0
    discard = False
    last_progress = 0.0

    def report(phase, done, *, force=False):
        nonlocal last_progress
        current = time.monotonic()
        if on_progress and (force or current - last_progress >= .25):
            on_progress({"phase": phase, "bytes_done": done, "bytes_total": total})
            last_progress = current

    def fail(code, message):
        nonlocal discard
        discard = True
        raise CloudIntegrityError(code, message, 502)

    try:
        if cancel_event is not None and cancel_event.is_set():
            raise CloudTrackingCancelled("local_tracking_stopped", "已停止本地下载，可稍后继续下载云端结果", 409)
        if partial.is_symlink() or metadata.is_symlink():
            fail("invalid_media", "下载临时文件不可用，请更换保存目录后重试")
        if partial.exists() or metadata.exists():
            try:
                if metadata.stat().st_size > 4096:
                    raise ValueError()
                receipt = json.loads(metadata.read_text(encoding="utf-8"))
                stored_total = receipt["size"]
                if (receipt.get("schema") != 1 or receipt.get("scope") != scope
                        or receipt.get("etag") != expected_etag
                        or type(stored_total) is not int or stored_total < 1
                        or stored_total > service.download_limit_bytes
                        or expected_size is not None and stored_total != expected_size
                        or not partial.is_file()):
                    raise ValueError()
                offset = partial.stat().st_size
                if offset > stored_total:
                    raise ValueError()
                total = stored_total
            except (OSError, ValueError, KeyError, TypeError):
                partial.unlink(missing_ok=True)
                metadata.unlink(missing_ok=True)
                offset = 0
                total = expected_size
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers.update({"Range": f"bytes={offset}-", "If-Range": expected_etag})
        from urllib.parse import quote
        with service._request_stream(user_key, "GET", "/api/v1/media/assets/" + quote(asset_id, safe="") + "/content",
                                     byte_range_headers=headers, range_request=True) as response:
            content_length = response.headers.get("content-length")
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                fail("invalid_encoding", "云端结果传输格式异常")
            if content_length is not None:
                try:
                    content_length = int(content_length)
                except ValueError:
                    fail("invalid_size", "云端结果大小异常")
            status = response.status_code
            if status == 416:
                if (not offset or total != offset or response.headers.get("content-range") != f"bytes */{total}"
                        or response.headers.get("etag") != expected_etag):
                    fail("asset_size_mismatch", "云端结果下载范围已变化，请重新下载")
            else:
                if status not in (200, 206):
                    fail("invalid_range", "云端结果下载响应异常，请稍后重试")
                if status == 206:
                    match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)", response.headers.get("content-range", ""))
                    if not offset or match is None or response.headers.get("etag") != expected_etag:
                        fail("invalid_range", "云端结果续传校验失败，请重新下载")
                    start, end, supplied_total = map(int, match.groups())
                    if start != offset or end != supplied_total - 1 or supplied_total <= offset:
                        fail("invalid_range", "云端结果续传范围不符合请求")
                    if total is not None and supplied_total != total:
                        fail("asset_size_mismatch", "云端结果大小校验失败，请重新下载")
                    total = supplied_total
                    if content_length is not None and content_length != end - start + 1:
                        fail("asset_size_mismatch", "云端结果续传长度异常")
                else:
                    # An older server may ignore Range: restart rather than append.
                    offset = 0
                    partial.unlink(missing_ok=True)
                    if content_length is not None:
                        if total is not None and content_length != total:
                            fail("asset_size_mismatch", "云端结果大小校验失败，请重新下载")
                        total = content_length
                if (total is not None and not 0 < total <= service.download_limit_bytes
                        or content_length is not None and not 0 < content_length <= service.download_limit_bytes):
                    fail("asset_too_large", "云端结果超过下载大小限制")
                mime = response.headers.get("content-type", "").split(";", 1)[0].lower().strip()
                aliases = {"audio/x-wav": "audio/wav", "audio/wave": "audio/wav", "audio/x-m4a": "audio/mp4"}
                if expected_mime and aliases.get(mime, mime) != aliases.get(expected_mime.lower(), expected_mime.lower()):
                    fail("asset_mime_mismatch", "云端结果媒体类型校验失败")
                if total is not None:
                    _atomic_json(metadata, {"schema": 1, "scope": scope, "size": total, "etag": expected_etag})
                report("transferring", offset, force=True)
                received = 0
                mode = "ab" if offset else "xb"
                with partial.open(mode) as stream:
                    for chunk in response.iter_bytes(64 * 1024):
                        if cancel_event is not None and cancel_event.is_set():
                            raise CloudTrackingCancelled("local_tracking_stopped", "已停止本地下载，可稍后继续下载云端结果", 409)
                        received += len(chunk)
                        size = offset + received
                        if size > service.download_limit_bytes or total is not None and size > total:
                            fail("asset_too_large", "云端结果超过下载大小限制")
                        stream.write(chunk)
                        report("transferring", size)
                    stream.flush()
                    os.fsync(stream.fileno())
                if content_length is not None and received != content_length:
                    # Keep the correctly received prefix after a truncated body.
                    raise CloudUnavailableError("cloud_unavailable", "云端结果下载中断，可稍后继续下载", 503)
        size = partial.stat().st_size
        if not size or total is not None and size != total:
            raise CloudUnavailableError("cloud_unavailable", "云端结果下载中断，可稍后继续下载", 503)
        report("verifying", size, force=True)
        with partial.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != sha:
            fail("asset_hash_mismatch", "云端结果校验失败，请重新下载")
        if validate_media:
            try:
                if validate_media(partial) is False:
                    raise ValueError()
            except CloudMediaError:
                discard = True
                raise
            except Exception:
                fail("invalid_media", "云端结果无法解码，请联系管理员")
        os.replace(partial, destination)
        try:
            metadata.unlink(missing_ok=True)
        except OSError:
            pass
        report("completed", size, force=True)
        return destination
    except httpx.HTTPError:
        report("paused", partial.stat().st_size if partial.is_file() else 0, force=True)
        raise CloudUnavailableError("cloud_unavailable", "云端结果下载中断，可稍后继续下载", 503) from None
    except CloudMediaError:
        report("failed" if discard else "paused", 0 if discard else partial.stat().st_size if partial.is_file() else 0, force=True)
        raise
    except OSError:
        report("paused", partial.stat().st_size if partial.is_file() else 0, force=True)
        raise CloudMediaError("cloud_download_failed", "无法保存云端结果，请检查工作目录磁盘空间", 500) from None
    finally:
        if discard:
            partial.unlink(missing_ok=True)
            metadata.unlink(missing_ok=True)
