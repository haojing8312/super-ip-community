"""Kuaishou's browser upload protocol, with server-reconciled fragments."""
from pathlib import Path
from urllib.parse import urlsplit
import hashlib

import httpx

from ..browser_publish_platforms import BrowserPublishError


def upload_endpoint(value):
    if not isinstance(value, str):
        raise BrowserPublishError("upload_address_invalid", "快手返回的上传地址无效")
    parsed = urlsplit(value if "://" in value else "https://" + value)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or not any(host == domain or host.endswith("." + domain) for domain in
                ("kuaishouzt.com", "kuaishou.com", "gifshow.com", "ksapisrv.com"))):
        raise BrowserPublishError("upload_address_invalid", "快手返回的上传地址无效")
    return parsed.geturl().rstrip("/")


class KuaishouUpload:
    def __init__(self, permit, guard, *, client=None):
        self.permit, self.guard = permit, guard
        endpoints = permit.get("endPoints")
        if not isinstance(endpoints, list) or not endpoints or not isinstance(permit.get("token"), str) or not permit["token"]:
            raise BrowserPublishError("upload_permit_unavailable", "快手没有返回有效的视频上传许可")
        # Never follow server redirects with the upload token.
        self.endpoint = upload_endpoint(endpoints[0])
        self.owned = client is None
        self.client = client or httpx.Client(timeout=60, follow_redirects=False, trust_env=False)

    def close(self):
        if self.owned:
            self.client.close()

    def request(self, method, suffix, params=None, **kwargs):
        self.guard()
        stage = {"resume": "上传进度核对", "fragment": "视频片段上传", "complete": "上传完成确认"}.get(suffix, "视频上传")
        try:
            response = self.client.request(method, self.endpoint + "/api/upload/" + suffix,
                params={"upload_token": self.permit["token"], **(params or {})}, **kwargs)
            if response.status_code in (401, 403):
                raise BrowserPublishError("upload_permit_expired", "快手上传许可已失效，请重新准备发布")
            if not 200 <= response.status_code < 300:
                raise BrowserPublishError("media_upload_failed", f"快手{stage}未完成（HTTP {response.status_code}），已保留上传进度，请稍后重试")
            value = response.json()
            if not isinstance(value, dict) or type(value.get("result")) is not int or value["result"] != 1:
                raise ValueError()
            return value
        except BrowserPublishError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise BrowserPublishError("media_upload_failed", f"快手{stage}未完成（{type(exc).__name__}），已保留上传进度，请检查网络后重试") from None

    def upload(self, path, checkpoint, save, progress, *, chunk_size=4194304):
        path = Path(path)
        total = path.stat().st_size
        state = dict(checkpoint)
        if state.get("size") not in (None, total) or state.get("chunk_size") not in (None, chunk_size):
            raise BrowserPublishError("upload_checkpoint_invalid", "视频或上传配置已变化，请重新准备发布")
        if state.get("complete"):
            return state["result"]
        state.update(size=total, chunk_size=chunk_size)
        resume = self.request("GET", "resume")
        remote = resume.get("fragment_list", resume.get("fragmentList"))
        remote_index = resume.get("fragment_index", resume.get("fragmentIndex"))
        if remote is None and type(remote_index) is int and remote_index >= -1:
            remote = [{"id": i} for i in range(remote_index + 1)]
        if not isinstance(remote, list):
            raise BrowserPublishError("upload_resume_unavailable", "暂时无法核对快手已上传的片段，请稍后重试")
        remote_ids = {part if type(part) is int else part["id"] for part in remote
                      if type(part) is int or isinstance(part, dict) and type(part.get("id")) is int}
        confirmed = {k: v for k, v in state.get("parts", {}).items() if k.isdigit() and int(k) in remote_ids}
        state["parts"] = confirmed
        count = (total + chunk_size - 1) // chunk_size
        with path.open("rb") as stream:
            for index in range(count):
                start, length = index * chunk_size, min(chunk_size, total - index * chunk_size)
                stream.seek(start)
                blob = stream.read(length)
                digest = hashlib.md5(blob).hexdigest()
                if confirmed.get(str(index), {}).get("md5") != digest:
                    self.request("POST", "fragment", {"fragment_id": index, "content_md5": digest}, content=blob,
                        headers={"Content-Type": "application/octet-stream", "X-File-MD5": digest,
                                 "Content-Range": f"bytes {start}-{start + length - 1}/{total}"})
                    confirmed[str(index)] = {"md5": digest, "size": length}
                    save(state)
                progress(sum(p["size"] for p in confirmed.values()), total)
        state["completing"] = True
        save(state)
        self.request("POST", "complete", {"fragment_count": count})
        result = {"fileId": self.permit.get("fileId"), "token": self.permit["token"]}
        state.update(complete=True, completing=False, result=result)
        save(state)
        return result


def finish_body(uploaded, path):
    return {"token": uploaded["token"], "fileName": path.name,
            "fileType": "video/mp4", "fileLength": path.stat().st_size}


def payload(target, uploaded, finished, cover, config=None):
    option = target["option"]
    identifier = uploaded.get("fileId")
    cover_key = cover.get("coverKey")
    if type(identifier) not in (str, int) or not str(identifier).isdigit() or not cover_key:
        raise BrowserPublishError("video_processing_failed", "快手尚未返回完整的视频与封面信息，请稍后重试")
    declaration = option["creation_statement"]
    labels = {"none": {"无声明", "无需声明", "内容无需标注", "不涉及以上内容"}, "ai": {"内容为AI生成"},
              "fiction": {"演绎情节，仅供娱乐"}, "opinion": {"个人观点，仅供参考"}}
    statements = (config or {}).get("authorStatementList")
    if isinstance(statements, list) and statements:
        matches = [s for s in statements if isinstance(s, dict) and
                   (str(s.get("id")) == declaration if declaration.isdecimal() else s.get("text") in labels[declaration])]
        if len(matches) != 1 or type(matches[0].get("id")) is not int:
            raise BrowserPublishError("statement_unavailable", "快手当前创作声明选项已变化，请更新发布连接后重试")
        info = {"statementId": matches[0]["id"]}
    else:
        if declaration not in {"none", "ai", "fiction", "opinion"}:
            raise BrowserPublishError("statement_unavailable", "快手创作声明已变化，请重新选择后再发布")
        info = {} if declaration == "none" else {"source": {"ai": 1, "fiction": 2, "opinion": 3}[declaration]}
    return {"fileId": identifier, "coverKey": cover_key, "coverTimeStamp": 0, "coverType": 1,
        "caption": target["body"], "photoStatus": {"public": 1, "private": 2, "friends": 4}[option["visibility"]],
        "publishTime": 0, "photoType": 0, "collectionId": "", "longitude": "", "latitude": "", "poiId": 0,
        "fileName": finished.get("fileName", ""), "fileSize": finished.get("fileSize", ""),
        "downloadType": 1, "disableNearbyShow": False, "allowSameFrame": True,
        "declareInfo": info, "activityIds": [], "chapters": [], "notifyResult": 0}
