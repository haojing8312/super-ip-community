"""Bilibili UPOS multipart uploads; no creator cookies leave the browser."""
from pathlib import Path
from urllib.parse import urlsplit
import re
import hashlib
import xml.etree.ElementTree as ET

import httpx

from ..browser_publish_platforms import BrowserPublishError


def upload_address(value):
    if not isinstance(value, str):
        raise BrowserPublishError("upload_address_invalid", "平台返回的上传地址无效")
    parsed = urlsplit("https:" + value if value.startswith("//") else value)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not any(host == suffix or host.endswith("." + suffix) for suffix in ("bilivideo.com", "bilibili.com"))
            or parsed.query or parsed.fragment):
        raise BrowserPublishError("upload_address_invalid", "平台返回的上传地址无效")
    return parsed.geturl().rstrip("/")


class BilibiliUpload:
    def __init__(self, permit, guard, *, client=None):
        uri = permit.get("upos_uri")
        if not isinstance(uri, str) or not re.fullmatch(r"upos://[A-Za-z0-9_./-]+", uri) or ".." in uri.split("/"):
            raise BrowserPublishError("upload_permit_unavailable", "B站没有返回有效的视频上传信息")
        self.url = upload_address(permit.get("endpoint")) + "/" + uri.removeprefix("upos://")
        self.permit, self.guard = permit, guard
        if not isinstance(permit.get("auth"), str) or not permit["auth"]:
            raise BrowserPublishError("upload_permit_unavailable", "B站没有返回视频上传许可")
        self.owned = client is None
        self.client = client or httpx.Client(timeout=60, follow_redirects=False, trust_env=False)

    def close(self):
        if self.owned:
            self.client.close()

    def request(self, method, params, **kwargs):
        self.guard()
        try:
            r = self.client.request(method, self.url, params=params,
                headers={"X-Upos-Auth": self.permit["auth"]}, **kwargs)
        except httpx.HTTPError:
            raise BrowserPublishError("media_upload_failed", "B站视频上传中断，请检查网络后重试") from None
        if r.status_code in (401, 403):
            raise BrowserPublishError("upload_permit_expired", "B站上传许可已失效，请重新准备发布")
        if method == "GET" and r.status_code == 404:
            raise BrowserPublishError("upload_session_missing", "B站原上传进度已失效，需要重新上传素材")
        if not 200 <= r.status_code < 300:
            raise BrowserPublishError("media_upload_failed", "B站未接受视频上传，请稍后重试")
        return r

    def upload(self, path, checkpoint, save, progress, *, chunk_size=4194304):
        path = Path(path)
        total = path.stat().st_size
        size = self.permit.get("chunk_size", chunk_size)
        if type(size) is not int or not 1024 <= size <= 64 * 1024 * 1024:
            raise BrowserPublishError("upload_permit_unavailable", "B站返回的视频分片信息无效")
        state = dict(checkpoint)
        if state.get("size") not in (None, total) or state.get("chunk_size") not in (None, size):
            raise BrowserPublishError("upload_checkpoint_invalid", "视频或上传配置已变化，请重新准备发布")
        if state.get("complete"):
            return state["result"]
        identifier = state.get("upload_id")
        resumed = bool(identifier)
        if not identifier:
            result = self.request("POST", {"uploads": "", "output": "json"}).json()
            identifier = result.get("upload_id")
            if not isinstance(identifier, str) or not identifier:
                raise BrowserPublishError("upload_permit_unavailable", "B站未创建视频上传，请稍后重试")
            state.update(upload_id=identifier, size=total, chunk_size=size, parts={})
            save(state)
        # Always reconcile remote parts after a restart before trusting local bytes.
        parts = []
        if resumed:
            response = self.request("GET", {"uploadId": identifier})
            try:
                remote = response.json()
                parts = remote.get("parts", remote.get("Parts"))
            except ValueError:
                try:
                    tree = ET.fromstring(response.text)
                    parts = [{"partNumber": int(p.findtext("{*}PartNumber")), "eTag": p.findtext("{*}ETag"),
                              "size": int(p.findtext("{*}Size"))} for p in tree.findall("{*}Part")]
                except (ValueError, TypeError, ET.ParseError):
                    parts = None
        if not isinstance(parts, list):
            raise BrowserPublishError("upload_resume_unavailable", "暂时无法核对B站已上传的片段，请稍后重试")
        confirmed = {}
        for part in parts:
            if not isinstance(part, dict):
                raise BrowserPublishError("upload_checkpoint_invalid", "B站上传进度格式无法核对")
            number, etag = part.get("partNumber", part.get("PartNumber")), part.get("eTag", part.get("ETag"))
            if type(number) is int and 1 <= number <= (total + size - 1) // size and isinstance(etag, str) and etag:
                # Remote existence alone is insufficient: only locally acknowledged parts may be reused.
                local = state.get("parts", {}).get(str(number))
                if local and local.get("etag") == etag and local.get("size") == part.get("size", part.get("Size", local.get("size"))):
                    confirmed[str(number)] = local
        state["parts"] = confirmed
        count = (total + size - 1) // size
        with path.open("rb") as stream:
            for index in range(count):
                number, start = index + 1, index * size
                length = min(size, total - start)
                if str(number) not in confirmed:
                    stream.seek(start)
                    blob = stream.read(length)
                    r = self.request("PUT", {"uploadId": identifier, "partNumber": number, "chunk": index,
                        "chunks": count, "size": length, "start": start, "end": start + length, "total": total}, content=blob)
                    etag = r.headers.get("ETag") or "etag"
                    # UPOS uses a placeholder ETag in its own web client. Bind local
                    # reuse to the exact bytes as well as the server's part identity.
                    confirmed[str(number)] = {"etag": etag, "size": length, "md5": hashlib.md5(blob).hexdigest()}
                    save(state)
                progress(sum(item["size"] for item in confirmed.values()), total)
        state["completing"] = True
        save(state)
        r = self.request("POST", {"uploadId": identifier, "output": "json", "name": path.name,
            "profile": "ugcupos/bup", "biz_id": self.permit.get("biz_id", "")},
            json={"parts": [{"partNumber": n, "eTag": confirmed[str(n)]["etag"]} for n in range(1, count + 1)]}).json()
        if r.get("OK") != 1:
            raise BrowserPublishError("video_processing_failed", "B站尚未确认完整视频，请稍后重试")
        filename = self.permit["upos_uri"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
        result = {"filename": filename, "cid": self.permit.get("biz_id")}
        state.update(complete=True, completing=False, result=result)
        save(state)
        return result


def payload(target, video, cover, config):
    option = target["option"]
    statement = option.get("creation_statement", "内容无需标注")
    # Statement IDs are account-specific platform data, never inferred enum values.
    marks = (config.get("neutral_mark") or {}).get("mark_list") or []
    matches = [m for m in marks if isinstance(m, dict) and m.get("content") == statement]
    if len(matches) != 1 or type(matches[0].get("id")) is not int:
        raise BrowserPublishError("statement_unavailable", "B站当前创作声明选项已变化，请重新选择后再发布")
    if not isinstance(cover.get("url"), str) or urlsplit(cover["url"]).scheme != "https":
        raise BrowserPublishError("cover_upload_failed", "B站尚未确认封面上传，请稍后重试")
    result = {"copyright": int(option["copyright"]), "source": option.get("source", ""),
        "tid": int(option["category"]), "title": target["title"], "desc": target["body"],
        "tag": ",".join(split_tags(option["tags"])), "cover": cover["url"],
        "videos": [{"filename": video["filename"], "title": target["title"], "desc": "", "cid": video.get("cid", 0)}],
        "creation_statement": {"id": matches[0]["id"]}, "recreate": 0, "no_reprint": 0, "dynamic": ""}
    if config.get("type_mode"):
        result["human_type2"] = int(option["human_type2"])
    return result


def split_tags(value):
    value = value.strip()
    if value.startswith(("#", "＃")):
        # In pasted hashtags, spaces belong to the topic until the next #.
        # Preserve names such as “AI 剪辑”, “超级 IP 工作台”, and “C#”.
        groups = re.split(r"(?:^|[\s,，]+)[#＃]", value)
        parts = [part.strip() for group in groups for part in re.split(r"[,，]+", group)]
    else:
        parts = re.split(r"[,，\s]+", value)
    return list(dict.fromkeys(part for part in parts if part))


def categories(metadata):
    def build(rows, depth=0):
        if depth > 5 or not isinstance(rows, list):
            return []
        result = []
        for row in rows:
            if not isinstance(row, dict) or row.get("show") is False or type(row.get("id")) is not int or not isinstance(row.get("name"), str):
                continue
            item = {"value": row["id"], "label": row["name"]}
            children = build(row.get("children"), depth + 1)
            if children:
                item.update(children=children, disabled=True)
            result.append(item)
        return result
    return build(metadata.get("typelist"))


def human_categories(value):
    if isinstance(value, dict):
        value = value.get("list", value.get("type_list", []))
    if not isinstance(value, list):
        return []
    return [{"value": row["id"], "label": row.get("name") or row.get("type_name")}
            for row in value if isinstance(row, dict) and type(row.get("id")) is int
            and isinstance(row.get("name") or row.get("type_name"), str)]
