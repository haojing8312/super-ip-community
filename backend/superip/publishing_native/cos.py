"""COS-compatible multipart transport used by the current XHS ROS upload service.

Implemented from the published COS REST signature contract and observed creator
requests. No platform signing service or extracted third-party implementation.
Only granted object keys are writable; this module cannot publish a post.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import math
from pathlib import Path
import re
import time
from urllib.parse import quote, urlencode, urlsplit
from xml.etree import ElementTree as ET

import httpx

from ..browser_publish_platforms import BrowserPublishError


def _canonical(values):
    pairs = sorted((quote(str(k).lower(), safe="-_.~"), quote(str(v), safe="-_.~")) for k, v in values.items())
    return ";".join(k for k, _ in pairs), "&".join(f"{k}={v}" for k, v in pairs)


def cos_authorization(method, path, params, headers, secret_id, secret_key, start, expiry):
    key_time = f"{int(start)};{int(expiry)}"
    param_names, query = _canonical(params)
    header_names, header_string = _canonical(headers)
    http_string = f"{method.lower()}\n{path}\n{query}\n{header_string}\n"
    to_sign = f"sha1\n{key_time}\n{hashlib.sha1(http_string.encode()).hexdigest()}\n"
    sign_key = hmac.new(secret_key.encode(), key_time.encode(), hashlib.sha1).hexdigest()
    signature = hmac.new(sign_key.encode(), to_sign.encode(), hashlib.sha1).hexdigest()
    return (f"q-sign-algorithm=sha1&q-ak={quote(secret_id, safe='')}&q-sign-time={key_time}"
            f"&q-key-time={key_time}&q-header-list={header_names}&q-url-param-list={param_names}&q-signature={signature}")


def xml_value(root, name):
    return next((node.text for node in root.iter() if node.tag.rsplit('}', 1)[-1] == name), None)


class CosUpload:
    def __init__(self, permit, *, guard, client=None):
        self.permit, self.guard = permit, guard
        raw = permit.get("uploadAddr", "")
        parsed = urlsplit(raw if "://" in raw else "https://" + raw)
        host = parsed.hostname or ""
        # Hosts are fixed service destinations, never arbitrary permit URLs.
        if (parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                or host not in {"ros-upload.xiaohongshu.com", "ros-upload-d4.xhscdn.com"}):
            raise BrowserPublishError("upload_service_changed", "平台上传地址暂时无法确认，请检查平台连接更新后重试")
        keys = permit.get("fileIds")
        if not isinstance(keys, list) or len(keys) != 1 or not isinstance(keys[0], str) or not re.fullmatch(r"spectrum/[A-Za-z0-9_./-]+", keys[0]) or ".." in keys[0]:
            raise BrowserPublishError("upload_permit_invalid", "平台未返回有效的上传凭证，请重试")
        if not isinstance(permit.get("token"), str) or not permit["token"] or type(permit.get("expireTime")) is not int:
            raise BrowserPublishError("upload_permit_invalid", "平台未返回有效的上传凭证，请重试")
        self.host, self.key = host, keys[0]
        self.path = "/" + self.key
        self.client = client or httpx.Client(trust_env=False, follow_redirects=False, timeout=60)
        self.owns_client = client is None

    def close(self):
        if self.owns_client:
            self.client.close()

    def _request(self, method, params=None, data=b"", *, retry=False, content_type="application/octet-stream"):
        params = params or {}
        for attempt in range(3 if retry else 1):
            self.guard()
            expiry = int(self.permit.get("expireTime", 0)) // 1000
            if expiry <= time.time() + 30:
                raise BrowserPublishError("upload_permit_expired", "上传凭证已过期，请重新准备此账号")
            headers = {"host": self.host}
            if method in {"PUT", "POST"}:
                headers.update({"content-type": content_type, "content-md5": base64.b64encode(hashlib.md5(data).digest()).decode()})
            authorization = cos_authorization(method, self.path, params, headers,
                self.permit.get("secretId") or "null", self.permit.get("secretKey") or "null",
                int(time.time()) - 5, min(expiry, int(time.time()) + 600))
            headers.update({"authorization": authorization, "x-cos-security-token": self.permit["token"],
                            "origin": "https://creator.xiaohongshu.com", "referer": "https://creator.xiaohongshu.com/"})
            try:
                response = self.client.request(method, f"https://{self.host}{self.path}", params=params, headers=headers, content=data)
                if response.status_code in {408, 429, 500, 502, 503, 504} and retry and attempt < 2:
                    time.sleep(0.5 * 2 ** attempt)
                    continue
                if response.status_code in {401, 403}:
                    raise BrowserPublishError("upload_permit_expired", "上传凭证已失效，请重新准备此账号")
                if not 200 <= response.status_code < 300:
                    raise BrowserPublishError("upload_request_rejected", "平台未接受视频上传，请稍后重试")
                return response
            except httpx.TransportError:
                if not retry or attempt == 2:
                    raise BrowserPublishError("upload_connection_lost", "视频上传连接中断，已保存上传进度") from None
                time.sleep(0.5 * 2 ** attempt)

    def initialize(self):
        response = self._request("POST", {"uploads": ""})
        try:
            upload_id = xml_value(ET.fromstring(response.content), "UploadId")
            if not upload_id:
                raise ValueError()
            return upload_id
        except (ET.ParseError, ValueError):
            raise BrowserPublishError("upload_response_changed", "平台上传结果暂时无法识别，请检查平台连接更新后重试") from None

    def list_parts(self, upload_id):
        parts, marker = {}, ""
        for _ in range(100):
            response = self._request("GET", {"uploadId": upload_id, "part-number-marker": marker}, retry=True)
            try:
                root = ET.fromstring(response.content)
                for node in root.iter():
                    if node.tag.rsplit('}', 1)[-1] == "Part":
                        number, size, etag = int(xml_value(node, "PartNumber")), int(xml_value(node, "Size")), xml_value(node, "ETag")
                        if not etag or number in parts or number < 1 or size < 1:
                            raise ValueError()
                        parts[number] = {"etag": etag.strip('"'), "size": size}
                if xml_value(root, "IsTruncated") != "true":
                    return parts
                next_marker = xml_value(root, "NextPartNumberMarker")
                if not next_marker or next_marker == marker:
                    raise ValueError()
                marker = next_marker
            except (ET.ParseError, TypeError, ValueError):
                raise BrowserPublishError("upload_parts_invalid", "无法核对已上传的视频片段，请重新准备此账号") from None
        raise BrowserPublishError("upload_parts_invalid", "已上传片段过多，暂时无法核对")

    def put_part(self, upload_id, number, data):
        response = self._request("PUT", {"uploadId": upload_id, "partNumber": number}, data, retry=True)
        etag = response.headers.get("etag", "").strip('"')
        if not etag or etag.lower() != hashlib.md5(data).hexdigest():
            raise BrowserPublishError("upload_checksum_failed", "平台返回的视频校验不一致，请重试")
        return etag

    def complete(self, upload_id, parts):
        root = ET.Element("CompleteMultipartUpload")
        for number, etag in sorted(parts.items()):
            part = ET.SubElement(root, "Part")
            ET.SubElement(part, "PartNumber").text = str(number)
            ET.SubElement(part, "ETag").text = f'"{etag}"'
        response = self._request("POST", {"uploadId": upload_id}, ET.tostring(root), content_type="application/xml")
        try:
            result = ET.fromstring(response.content)
            if result.tag.rsplit('}', 1)[-1] != "CompleteMultipartUploadResult" or xml_value(result, "Key") != self.key:
                raise ValueError()
        except (ET.ParseError, ValueError):
            raise BrowserPublishError("upload_completion_unknown", "平台上传结果待核对，请勿重复提交作品") from None
        return {"file_id": self.key, "etag": xml_value(result, "ETag"),
                "preview_url": response.headers.get("x-ros-preview-url", ""),
                "video_id": response.headers.get("x-ros-video-id", "")}

    def upload(self, path, checkpoint, save, progress, *, chunk_size=4 * 1024 * 1024):
        path = Path(path)
        if chunk_size < 1024 * 1024 or chunk_size > 64 * 1024 * 1024:
            raise ValueError("invalid chunk size")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        size = path.stat().st_size
        if not size or math.ceil(size / chunk_size) > 10000:
            raise BrowserPublishError("upload_file_invalid", "视频大小不符合上传要求")
        identity = {"sha256": digest, "size": size, "chunk_size": chunk_size, "file_id": self.key}
        if checkpoint and any(checkpoint.get(k) != v for k, v in identity.items()):
            raise BrowserPublishError("upload_file_changed", "视频或上传记录已变化，请重新准备此账号")
        if checkpoint.get("completed"):
            return checkpoint["completed"]
        if checkpoint.get("completing"):
            raise BrowserPublishError("upload_completion_unknown", "平台上传结果待核对，请重新准备此账号")
        upload_id = checkpoint.get("upload_id")
        remote = self.list_parts(upload_id) if upload_id else {}
        if not upload_id:
            upload_id = self.initialize()
            checkpoint.update(identity, upload_id=upload_id, parts={})
            save(checkpoint)
        parts = {}
        with path.open("rb") as stream:
            for number in range(1, math.ceil(size / chunk_size) + 1):
                self.guard()
                chunk = stream.read(chunk_size)
                expected = hashlib.md5(chunk).hexdigest()
                received = remote.get(number)
                if received and received == {"etag": expected, "size": len(chunk)}:
                    etag = expected
                else:
                    etag = self.put_part(upload_id, number, chunk)
                parts[number] = etag
                checkpoint["parts"][str(number)] = etag
                save(checkpoint)
                progress(min(number * chunk_size, size), size)
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise BrowserPublishError("upload_file_changed", "上传期间视频发生变化，请重新准备此账号")
        checkpoint["completing"] = True
        save(checkpoint)
        result = self.complete(upload_id, parts)
        checkpoint.update(completing=False, completed=result)
        save(checkpoint)
        return result
