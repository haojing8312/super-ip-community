"""Native Douyin VOD upload: fresh STS, AWS-v4 signed apply/commit, CRC parts."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import quote, urlencode, urlsplit
import zlib

import httpx

from ..browser_publish_platforms import BrowserPublishError


def vod_headers(method, params, body, token, *, now=None, service="vod"):
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    date = stamp[:8]
    headers = {"x-amz-date": stamp, "x-amz-security-token": token["SessionToken"]}
    hashed = hashlib.sha256(body).hexdigest()
    if body:
        headers["x-amz-content-sha256"] = hashed
    signed = ";".join(sorted(headers))
    canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
    query = "&".join(f"{quote(str(k), safe='-_.~')}={quote(str(v), safe='-_.~')}" for k, v in sorted(params.items()))
    canonical = f"{method}\n/\n{query}\n{canonical_headers}\n{signed}\n{hashed}"
    scope = f"{date}/cn-north-1/{service}/aws4_request"
    to_sign = f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    key = ("AWS4" + token["SecretAccessKey"]).encode()
    for value in (date, "cn-north-1", service, "aws4_request"):
        key = hmac.new(key, value.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    access_key = token.get("AccessKeyID") or token["AccessKeyId"]
    headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={signature}"
    return headers


class DouyinUpload:
    def __init__(self, permit, *, guard, path, checkpoint, uid, client=None):
        self.guard, self.path, self.checkpoint, self.uid = guard, Path(path), checkpoint, uid
        try:
            self.token = json.loads(permit["auth"])
            self.expires = datetime.fromisoformat(self.token["ExpiredTime"].replace("Z", "+00:00")).timestamp()
            issued = datetime.fromisoformat(self.token["CurrentTime"].replace("Z", "+00:00")).timestamp()
            self.server_offset = issued - permit.get("_received_at_epoch", issued)
        except (KeyError, ValueError, TypeError):
            raise BrowserPublishError("upload_permit_invalid", "平台未返回有效的上传凭证，请重试") from None
        # Server time is captured when the permit is issued; don't recalculate a
        # stale offset after resuming. Local clock is used unless skew is large.
        self.server_offset = checkpoint.get("clock_offset", self.server_offset if abs(self.server_offset) > 60 else 0)
        self.client = client or httpx.Client(trust_env=False, follow_redirects=False, timeout=120)
        self.owns_client = client is None

    def close(self):
        if self.owns_client:
            self.client.close()

    def _send(self, method, url, *, params=None, headers=None, data=b"", retry=False):
        for attempt in range(3 if retry else 1):
            self.guard()
            if self.expires <= time.time() + self.server_offset + 30:
                raise BrowserPublishError("upload_permit_expired", "上传凭证已过期，请重新准备此账号")
            try:
                response = self.client.request(method, url, params=params, headers=headers, content=data)
                if response.status_code in {408, 429, 500, 502, 503, 504} and retry and attempt < 2:
                    time.sleep(0.5 * 2 ** attempt)
                    continue
                if response.status_code in {401, 403}:
                    raise BrowserPublishError("upload_permit_expired", "上传凭证已失效，请重新准备此账号")
                if not 200 <= response.status_code < 300:
                    raise BrowserPublishError("upload_request_rejected", "平台未接受视频上传，请稍后重试")
                value = response.json()
                if not isinstance(value, dict):
                    raise ValueError()
                return value
            except httpx.TransportError:
                if not retry or attempt == 2:
                    raise BrowserPublishError("upload_connection_lost", "视频上传连接中断，已保存上传进度") from None
                time.sleep(0.5 * 2 ** attempt)
            except ValueError:
                raise BrowserPublishError("upload_response_changed", "平台上传结果暂时无法识别，请检查平台连接更新后重试") from None

    def _vod(self, action, *, extra=None, payload=None):
        params = {"Action": action, "Version": "2020-11-19", "SpaceName": "aweme", "app_id": "2906", "user_id": self.uid, **(extra or {})}
        body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else b""
        method = "POST" if payload is not None else "GET"
        headers = vod_headers(method, params, body, self.token,
                              now=datetime.fromtimestamp(time.time() + self.server_offset, timezone.utc))
        headers.update({"origin": "https://creator.douyin.com", "referer": "https://creator.douyin.com/", "content-type": "application/json"})
        result = self._send(method, "https://vod.bytedanceapi.com/", params=params, headers=headers, data=body)
        if not isinstance(result.get("Result"), dict) or (result.get("ResponseMetadata") or {}).get("Error"):
            raise BrowserPublishError("upload_request_rejected", "平台未接受视频上传，请稍后重试")
        return result["Result"]

    def _tos(self, method, params, data=b"", *, crc=None, retry=False):
        node = self.checkpoint["node"]
        host = node["UploadHost"]
        parsed = urlsplit(host if "://" in host else "https://" + host)
        if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                or not any((parsed.hostname or "").endswith("." + suffix) for suffix in ("douyin.com", "snssdk.com", "bytedancevod.com"))):
            raise BrowserPublishError("upload_service_changed", "平台上传地址暂时无法确认，请检查平台连接更新后重试")
        info = node["StoreInfos"][0]
        oid = info["StoreUri"]
        if not re.fullmatch(r"[A-Za-z0-9_/-]+", oid) or ".." in oid:
            raise BrowserPublishError("upload_permit_invalid", "平台未返回有效的上传凭证，请重试")
        headers = {"Authorization": info["Auth"], "X-Storage-U": quote(str(self.uid), safe=""),
                   "Content-Type": "application/octet-stream", "Origin": "https://creator.douyin.com"}
        if crc is not None:
            headers["Content-CRC32"] = crc
        result = self._send(method, f"https://{parsed.hostname}/upload/v1/{oid}", params=params, headers=headers, data=data, retry=retry)
        if type(result.get("code")) is not int or result["code"] != 2000 or not isinstance(result.get("data"), dict):
            raise BrowserPublishError("upload_request_rejected", "平台未接受视频上传，请稍后重试")
        return result["data"]

    def put_part(self, upload_id, number, data):
        crc = f"{zlib.crc32(data):08x}"
        result = self._tos("POST", {"uploadid": upload_id, "part_number": number, "phase": "transfer",
                                    "part_offset": (number - 1) * self.checkpoint["chunk_size"]}, data, crc=crc, retry=True)
        actual = str(result.get("crc32", "")).lower().zfill(8)
        if actual != crc:
            raise BrowserPublishError("upload_checksum_failed", "平台返回的视频校验不一致，请重试")
        return crc

    def upload(self, path, checkpoint, save, progress, *, chunk_size=4 * 1024 * 1024):
        path = Path(path)
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        size = path.stat().st_size
        identity = {"sha256": digest, "size": size, "chunk_size": chunk_size, "uid": self.uid}
        if checkpoint and any(checkpoint.get(k) != v for k, v in identity.items()):
            raise BrowserPublishError("upload_file_changed", "视频或上传记录已变化，请重新准备此账号")
        if checkpoint.get("completed"):
            return checkpoint["completed"]
        if checkpoint.get("completing") and not checkpoint.get("merge_receipt"):
            raise BrowserPublishError("upload_completion_unknown", "平台上传结果待核对，请重新准备此账号")
        if checkpoint.get("committing") and not checkpoint.get("commit_receipt"):
            raise BrowserPublishError("upload_completion_unknown", "平台上传结果待核对，请重新准备此账号")
        if not checkpoint.get("node"):
            result = self._vod("ApplyUploadInner", extra={"FileType": "video", "IsInner": "1", "FileSize": str(size)})
            nodes = (result.get("InnerUploadAddress") or {}).get("UploadNodes")
            if not isinstance(nodes, list) or not nodes or len(nodes[0].get("StoreInfos", [])) != 1:
                raise BrowserPublishError("upload_response_changed", "平台上传结果暂时无法识别，请检查平台连接更新后重试")
            checkpoint.update(identity, node=nodes[0], parts={}, clock_offset=self.server_offset)
            save(checkpoint)
        if not checkpoint.get("upload_id"):
            result = self._tos("POST", {"uploadmode": "part", "phase": "init"})
            if not isinstance(result.get("uploadid"), str) or not result["uploadid"]:
                raise BrowserPublishError("upload_response_changed", "平台未返回上传编号，请重试")
            checkpoint["upload_id"] = result["uploadid"]
            save(checkpoint)
        with path.open("rb") as stream:
            for number in range(1, math.ceil(size / chunk_size) + 1):
                self.guard()
                data = stream.read(chunk_size)
                crc = f"{zlib.crc32(data):08x}"
                # Only parts whose server CRC acknowledgement was durably saved
                # may be reused. The final merge rechecks the whole CRC manifest.
                if checkpoint["parts"].get(str(number)) != crc:
                    crc = self.put_part(checkpoint["upload_id"], number, data)
                    checkpoint["parts"][str(number)] = crc
                    save(checkpoint)
                progress(min(number * chunk_size, size), size)
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise BrowserPublishError("upload_file_changed", "上传期间视频发生变化，请重新准备此账号")
        if not checkpoint.get("merge_receipt"):
            checkpoint["completing"] = True
            save(checkpoint)
            manifest = ",".join(f"{n}:{checkpoint['parts'][str(n)]}" for n in range(1, math.ceil(size / chunk_size) + 1)).encode()
            checkpoint["merge_receipt"] = self._tos("POST", {"uploadmode": "part", "phase": "finish", "uploadid": checkpoint["upload_id"]}, manifest)
            save(checkpoint)
        merged = checkpoint["merge_receipt"]
        # The merge result has a newly assigned storage key, not StoreUri. Its
        # provenance is the exact granted object URL + upload ID + CRC manifest.
        if not isinstance(merged.get("key"), str) or not merged["key"]:
            raise BrowserPublishError("upload_completion_unknown", "平台上传结果待核对，请重新准备此账号")
        if not checkpoint.get("commit_receipt"):
            checkpoint["committing"] = True
            save(checkpoint)
            checkpoint["commit_receipt"] = self._vod("CommitUploadInner", payload={"SessionKey": checkpoint["node"]["SessionKey"], "Functions": [{"name": "GetMeta"}]})
            save(checkpoint)
        result = checkpoint["commit_receipt"]
        rows = result.get("Results")
        if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("Vid") != checkpoint["node"]["Vid"] or (rows[0].get("VideoMeta") or {}).get("Size") != size:
            raise BrowserPublishError("upload_completion_unknown", "平台上传结果待核对，请重新准备此账号")
        completed = {"file_id": rows[0]["Vid"], "video_meta": rows[0]["VideoMeta"]}
        checkpoint.update(completing=False, completed=completed)
        save(checkpoint)
        return completed


class DouyinImageUpload(DouyinUpload):
    """ImageX is separate from VOD, with its own grant and commit response."""

    def _imagex(self, action, payload=None):
        params = {"Action": action, "Version": "2018-08-01", "ServiceId": "jm8ajry58r", "app_id": "2906", "user_id": self.uid}
        body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else b""
        method = "POST" if payload is not None else "GET"
        headers = vod_headers(method, params, body, self.token, service="imagex",
                              now=datetime.fromtimestamp(time.time() + self.server_offset, timezone.utc))
        headers.update({"origin": "https://creator.douyin.com", "content-type": "application/json"})
        result = self._send(method, "https://imagex.bytedanceapi.com/", params=params, headers=headers, data=body)
        if not isinstance(result.get("Result"), dict) or (result.get("ResponseMetadata") or {}).get("Error"):
            raise BrowserPublishError("cover_upload_rejected", "平台未接受封面上传，请稍后重试")
        return result["Result"]

    def upload(self, path, checkpoint, save, progress, **kwargs):
        data = Path(path).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if checkpoint and checkpoint.get("sha256") != digest:
            raise BrowserPublishError("upload_file_changed", "封面已变化，请重新准备此账号")
        if checkpoint.get("completed"):
            return checkpoint["completed"]
        if checkpoint.get("committing") and not checkpoint.get("commit_receipt"):
            raise BrowserPublishError("upload_completion_unknown", "封面上传结果待核对，请重新准备此账号")
        if not checkpoint.get("node"):
            result = self._imagex("ApplyImageUpload")
            nodes = (result.get("InnerUploadAddress") or {}).get("UploadNodes")
            if not isinstance(nodes, list) or not nodes or len(nodes[0].get("StoreInfos", [])) != 1:
                raise BrowserPublishError("cover_upload_rejected", "平台未返回有效的封面上传地址，请重试")
            checkpoint.update(sha256=digest, node=nodes[0], clock_offset=self.server_offset)
            save(checkpoint)
        if not checkpoint.get("uploaded"):
            crc = f"{zlib.crc32(data):08x}"
            received = self._tos("POST", {}, data, crc=crc, retry=True)
            if str(received.get("crc32", "")).lower().zfill(8) != crc:
                raise BrowserPublishError("upload_checksum_failed", "平台返回的封面校验不一致，请重试")
            checkpoint["uploaded"] = True
            save(checkpoint)
        progress(len(data), len(data))
        if not checkpoint.get("commit_receipt"):
            checkpoint["committing"] = True
            save(checkpoint)
            checkpoint["commit_receipt"] = self._imagex("CommitImageUpload", {"SessionKey": checkpoint["node"]["SessionKey"]})
            save(checkpoint)
        result = checkpoint["commit_receipt"]
        rows = result.get("Results")
        key = checkpoint["node"]["StoreInfos"][0]["StoreUri"]
        if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("Uri") != key or rows[0].get("UriStatus") != 2000:
            raise BrowserPublishError("upload_completion_unknown", "封面上传结果待核对，请重新准备此账号")
        completed = {"file_id": key}
        checkpoint["completed"] = completed
        save(checkpoint)
        return completed
