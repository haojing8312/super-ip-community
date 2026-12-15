"""Video Channel DFS multipart transport, verified against its creator SDK.

Only media bytes are uploaded here. Public post creation is a separate boundary.
"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import time
from urllib.parse import quote, urlsplit
import uuid

import httpx

from ..browser_publish_platforms import BrowserPublishError
from .cos import CosUpload


class WechatUpload(CosUpload):
    def __init__(self, permit, *, guard, path, checkpoint, client=None, image=False):
        self.permit, self.guard = permit, guard
        self.file = Path(path)
        self.key = checkpoint.get("file_id") or str(uuid.uuid4())
        self.host = "finderassistancea.video.qq.com"
        self.file_type = "pictureFileType" if image else "videoFileType"
        self.trans_flag = checkpoint.get("trans_flag", "")
        if not isinstance(permit.get("authKey"), str) or not permit.get("uin") or type(permit.get(self.file_type)) is not int:
            raise BrowserPublishError("upload_permit_invalid", "平台未返回有效的上传凭证，请重试")
        self.client = client or httpx.Client(trust_env=False, follow_redirects=False, timeout=120)
        self.owns_client = client is None

    def _dfs_request(self, method, path, *, params=None, data=None, content=None, md5="null", retry=False):
        permit = self.permit
        arguments = (f"apptype={permit['appType']}&filetype={permit[self.file_type]}&weixinnum={permit['uin']}"
                     f"&filekey={quote(self.file.name, safe='')}&filesize={self.file.stat().st_size}&taskid={self.key}&scene={permit.get('scene', 0)}")
        headers = {"Authorization": permit["authKey"], "X-Arguments": arguments, "Content-MD5": md5,
                   "Origin": "https://channels.weixin.qq.com", "Referer": "https://channels.weixin.qq.com/"}
        if content is not None:
            headers["Content-Type"] = "application/octet-stream"
        for attempt in range(3 if retry else 1):
            self.guard()
            try:
                response = self.client.request(method, f"https://{self.host}/{path}", params=params,
                                               json=data, content=content, headers=headers)
                if response.status_code in {408, 429, 500, 502, 503, 504} and retry and attempt < 2:
                    time.sleep(0.5 * 2 ** attempt)
                    continue
                if response.status_code in {401, 403}:
                    raise BrowserPublishError("upload_permit_expired", "上传凭证已失效，请重新准备此账号")
                if not 200 <= response.status_code < 300:
                    raise BrowserPublishError("upload_request_rejected", "平台未接受视频上传，请稍后重试")
                value = response.json()
                if not isinstance(value, dict) or value.get("X-Errno", 0) != 0:
                    raise ValueError()
                return value
            except httpx.TransportError:
                if not retry or attempt == 2:
                    raise BrowserPublishError("upload_connection_lost", "视频上传连接中断，已保存上传进度") from None
                time.sleep(0.5 * 2 ** attempt)
            except ValueError:
                raise BrowserPublishError("upload_response_changed", "平台上传结果暂时无法识别，请检查平台连接更新后重试") from None

    def initialize(self):
        size = self.file.stat().st_size
        count = math.ceil(size / self.chunk_size)
        value = self._dfs_request("PUT", "applyuploaddfs", data={"BlockSum": count,
            "BlockPartLength": [min((i + 1) * self.chunk_size, size) for i in range(count)]})
        upload_id = value.get("UploadID")
        if not isinstance(upload_id, str) or not upload_id:
            raise BrowserPublishError("upload_response_changed", "平台未返回上传编号，请重试")
        return upload_id

    def list_parts(self, upload_id):
        parts, marker = {}, 0
        for _ in range(100):
            value = self._dfs_request("PUT", "applyuploaddfs", params={"UploadID": upload_id, "PartNumberMarker": marker}, data={}, retry=True)
            result = value.get("ListPartsResult")
            if not isinstance(result, dict) or not isinstance(result.get("Part", []), list):
                raise BrowserPublishError("upload_parts_invalid", "无法核对已上传的视频片段，请重新准备此账号")
            for part in result.get("Part", []):
                number = int(part["PartNumber"])
                if number < 1 or number in parts:
                    raise BrowserPublishError("upload_parts_invalid", "无法核对已上传的视频片段，请重新准备此账号")
                parts[number] = {"etag": part["ETag"].strip('"'),
                                 "size": min(self.chunk_size, self.file.stat().st_size - (number - 1) * self.chunk_size)}
            if result.get("IsTruncated") not in (True, "true"):
                return parts
            new_marker = result.get("NextPartNumberMarker")
            if not new_marker or marker == new_marker:
                break
            marker = new_marker
        raise BrowserPublishError("upload_parts_invalid", "无法核对已上传的视频片段，请重新准备此账号")

    def put_part(self, upload_id, number, data):
        md5 = hashlib.md5(data).hexdigest()
        result = self._dfs_request("PUT", "uploadpartdfs", params={"UploadID": upload_id, "PartNumber": number, "QuickUpload": 0},
                                   content=data, md5=md5, retry=True)
        etag = str(result.get("ETag", "")).strip('"')
        if etag.lower() != md5:
            raise BrowserPublishError("upload_checksum_failed", "平台返回的视频校验不一致，请重试")
        self.trans_flag = result.get("TransFlag") or self.trans_flag
        return etag

    def complete(self, upload_id, parts):
        result = self._dfs_request("POST", "completepartuploaddfs", params={"UploadID": upload_id},
            data={"TransFlag": self.trans_flag, "PartInfo": [{"PartNumber": n, "ETag": tag} for n, tag in sorted(parts.items())]})
        url = result.get("DownloadURL")
        parsed = urlsplit(url) if isinstance(url, str) else None
        if parsed and parsed.hostname == "wxapp.tc.qq.com" and parsed.scheme == "http":
            url = "https://finder.video.qq.com" + url[len("http://wxapp.tc.qq.com"):]
            parsed = urlsplit(url)
        if not parsed or parsed.scheme not in {"http", "https"} or not (parsed.hostname or "").endswith(".video.qq.com"):
            raise BrowserPublishError("upload_completion_unknown", "平台上传结果待核对，请重新准备此账号")
        return {"file_id": upload_id, "download_url": url}

    def upload(self, path, checkpoint, save, progress, *, chunk_size=4 * 1024 * 1024):
        self.chunk_size = chunk_size
        def remember(value):
            value["trans_flag"] = self.trans_flag
            save(value)
        return super().upload(path, checkpoint, remember, progress, chunk_size=chunk_size)
