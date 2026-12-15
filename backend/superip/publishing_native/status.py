"""Read-only platform result checks, distributed with each signed connector."""
import hashlib
import math
import re
import time
from urllib.parse import urlsplit

from ..browser_publish_platforms import observe_identity, wait_identity
from .receipts import read_douyin_work
from ..publishing_moderation import observation, xhs_list_observation


def xhs_work_link_matches(value, work_id):
    try:
        address = urlsplit(value)
        return (address.scheme == "https" and address.hostname in {"www.xiaohongshu.com", "xiaohongshu.com"}
                and not address.username and not address.password and address.port in {None, 443}
                and address.path.rstrip("/") in {"/explore/" + work_id, "/discovery/item/" + work_id})
    except (ValueError, TypeError):
        return False


def refresh_target(page, platform, account, target, batch, guard):
    work_id = target.get("work_id")
    guard()
    if platform in {"bilibili", "kuaishou"}:
        return refresh_creator_target(page, platform, account, target, guard)
    if platform == "douyin" and work_id:
        if read_douyin_work(page, work_id, account["uid"], guard) is not None:
            return {"status": "published", "work_url": "https://www.douyin.com/video/" + work_id, "error": None}
        return None
    if platform not in {"wxSph", "xhs"}:
        return None
    observed = observe_identity(page, platform)
    url = ("https://channels.weixin.qq.com/platform/post/list" if platform == "wxSph"
           else "https://creator.xiaohongshu.com/new/note-manager")
    captured = []
    def capture(response):
        parsed = urlsplit(response.url)
        if parsed.hostname == "creator.xiaohongshu.com" and parsed.path in {"/api/galaxy/creator/note/user/posted", "/api/galaxy/v2/creator/note/user/posted"}:
            try:
                if response.status == 200 and len(response.text()) <= 2 * 1024 * 1024:
                    captured.append(response.json())
            except Exception:
                pass
    if platform == "xhs": page.on("response", capture)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        actual = wait_identity(page, platform, observed, guard)
        if platform == "xhs" and actual and str(actual["uid"]) == str(account["uid"]):
            deadline = time.monotonic() + 12
            while not captured and time.monotonic() < deadline:
                guard()
                page.wait_for_timeout(200)
    finally:
        if platform == "xhs": page.remove_listener("response", capture)
    if not actual or actual["uid"] != account["uid"]:
        return None
    guard()
    if platform == "xhs":
        if not isinstance(work_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", work_id):
            return None
        for response in reversed(captured):
            moderation = xhs_list_observation(response, work_id, account["uid"])
            if moderation:
                return {"moderation": moderation, "status": "published" if moderation["state"] == "approved" else "processing",
                        "work_id": work_id, "error": None}
        candidates = page.locator(f'a[href*="{work_id}"]')
        anchors = [candidates.nth(index) for index in range(min(candidates.count(), 100))
                   if xhs_work_link_matches(candidates.nth(index).get_attribute("href"), work_id)]
        if len(anchors) != 1:
            return None
        anchor = anchors[0]
        card = anchor.locator('xpath=ancestor::*[self::article or contains(@class,"note-item") or contains(@class,"note-card")][1]')
        if card.count() == 1:
            labels = card.locator('[class*="status"], [class*="audit"], [class*="violation"], [class*="permission"], [class*="reason"]').all_text_contents()
            moderation = observation(labels, source="creator_work_card")
            if moderation:
                return {"status": "published" if moderation["state"] == "approved" else "processing",
                        "work_id": work_id, "moderation": moderation, "error": None,
                        "work_url": "https://www.xiaohongshu.com/explore/" + work_id}
        return None
    result = page.context.request.post("https://channels.weixin.qq.com/cgi-bin/mmfinderassistant-bin/post/post_list",
        data={"pageSize": 50, "currentPage": 1, "scene": 7, "reqScene": 7}, timeout=20000).json()
    if not isinstance(result, dict) or type(result.get("errCode")) is not int or result["errCode"] != 0:
        return None
    data = result.get("data")
    rows = data.get("list") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    if work_id:
        matched = [row for row in rows if isinstance(row, dict) and row.get("objectId") == work_id]
    else:
        submitted = target.get("submitted_at_epoch")
        if type(submitted) not in (int, float) or not math.isfinite(submitted):
            return None
        with open(batch["video_path"], "rb") as stream:
            digest = hashlib.file_digest(stream, "md5").hexdigest()
        matched = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                created = float(row.get("createTime") or 0)
                media = (row.get("desc") or {}).get("media", [])
                if submitted - 5 <= created <= submitted + 1800 and any(
                        isinstance(item, dict) and item.get("md5sum") == digest for item in media):
                    matched.append(row)
            except (TypeError, ValueError, AttributeError):
                continue
    if len(matched) != 1:
        return None
    row = matched[0]
    identifier = row.get("objectId")
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_/-]{1,1024}", identifier):
        return None
    updates = {"work_id": identifier, "status": "processing", "error": None}
    description = row.get("statusDesc") or row.get("status_desc") or row.get("statusText")
    if description in {"已发表", "已发布", "发表成功", "发布成功"}:
        updates["status"] = "published"
    elif description in {"审核不通过", "审核失败", "发布失败"}:
        updates.update(status="failed", error=description)
    return updates


def creator_result(platform, value, account, target):
    """Match immutable upload/work identifiers; never match a caption alone."""
    if not isinstance(value, dict):
        return None
    name, success = ("code", 0) if platform == "bilibili" else ("result", 1)
    if type(value.get(name)) is not int or value[name] != success:
        return None
    data = value.get("data")
    if not isinstance(data, dict):
        return None
    rows = data.get("arc_audits") if platform == "bilibili" else data.get("list", data.get("photoList"))
    if not isinstance(rows, list):
        return None
    found = []
    work_id, upload = target.get("work_id"), target.get("upload_identity") or {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        row = item.get("Archive", item.get("archive", item)) if platform == "bilibili" else item
        if not isinstance(row, dict):
            continue
        owner = row.get("mid") if platform == "bilibili" else row.get("userId")
        if owner is not None and str(owner) != str(account["uid"]):
            continue
        ids = {str(row.get(k)) for k in (("aid", "bvid") if platform == "bilibili" else ("photoId", "photo_id")) if row.get(k)}
        if work_id:
            matches = str(work_id) in ids
        elif platform == "kuaishou":
            matches = bool(upload.get("fileId") and str(row.get("fileId")) == str(upload["fileId"]))
        else:
            videos = item.get("videos", row.get("videos", []))
            matches = bool(upload.get("filename") and isinstance(videos, list) and any(
                isinstance(v, dict) and v.get("filename") == upload["filename"] for v in videos))
        if matches and ids:
            found.append(row)
    if len(found) != 1:
        return None
    row = found[0]
    identifier = row.get("bvid") or row.get("aid") if platform == "bilibili" else row.get("photoId") or row.get("photo_id")
    if type(identifier) not in (str, int) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", str(identifier)):
        return None
    result = {"work_id": str(identifier), "status": "processing", "error": None}
    if platform == "bilibili":
        if type(row.get("state")) is int and row["state"] == 0:
            result.update(status="published", work_url="https://www.bilibili.com/video/" + (str(identifier) if str(identifier).startswith("BV") else "av" + str(identifier)))
        elif row.get("state") in (-2, -4):
            result.update(status="failed", error="B站未通过审核，请在B站创作中心查看原因")
    else:
        labels = [row.get("statusDesc"), row.get("statusText")]
        tags = row.get("photoStatusTags") or []
        if isinstance(tags, list):
            labels.extend(t.get("tagText") for t in tags if isinstance(t, dict))
        visibility = {1: "public", 2: "private", 4: "friends"}.get(row.get("photoStatus"))
        moderation = observation(labels, visibility=visibility, source="creator_work_list")
        if moderation:
            result["moderation"] = moderation
            if moderation["state"] in {"restricted", "rejected", "removed", "pending"}:
                return result
        if any(label in {"审核不通过", "审核失败", "发布失败", "作品违规"} for label in labels):
            result.update(status="failed", error="快手未通过审核，请在快手创作者中心查看原因")
        elif row.get("pending") is False or any(label in {"已发布", "发布成功", "审核通过"} for label in labels):
            requested = (target.get("option") or {}).get("visibility")
            expected = {"public": 1, "private": 2, "friends": 4}.get(requested)
            if expected is not None and row.get("photoStatus") == expected:
                result.update(status="published")
                if requested == "public":
                    result["work_url"] = "https://www.kuaishou.com/short-video/" + str(identifier)
    return result


def refresh_creator_target(page, platform, account, target, guard):
    from .creator_api import CreatorHTTP
    from ..browser_publish_platforms import PLATFORMS, open_creator
    if platform == "kuaishou":
        return read_kuaishou_manager(page, account, target, guard)
    observed = observe_identity(page, platform)
    open_creator(page, PLATFORMS[platform]["url"])
    actual = wait_identity(page, platform, observed, guard)
    if not actual or str(actual["uid"]) != str(account["uid"]):
        return None
    client = CreatorHTTP(page, platform, guard)
    query = ({"status": "is_pubing,pubed,not_pubed", "pn": 1, "ps": 50}
             if platform == "bilibili" else {"cursor": "", "limit": 50, "queryType": 0})
    return creator_result(platform, client.request("list", query), account, target)


def read_kuaishou_manager(page, account, target, guard):
    """Use the actual page's time range/query schema, not obsolete empty cursors."""
    from ..browser_publish_platforms import open_creator
    captured = []
    def capture(response):
        address = urlsplit(response.url)
        if address.hostname == "cp.kuaishou.com" and address.path == "/rest/cp/works/v2/video/pc/photo/list":
            try:
                if response.status == 200 and len(response.text()) <= 2 * 1024 * 1024:
                    captured.append(response.json())
            except Exception:
                pass
    observed = observe_identity(page, "kuaishou")
    page.on("response", capture)
    try:
        open_creator(page, "https://cp.kuaishou.com/article/manage/video")
        actual = wait_identity(page, "kuaishou", observed, guard)
        if not actual or str(actual["uid"]) != str(account["uid"]): return None
        deadline = time.monotonic() + 12
        while not captured and time.monotonic() < deadline:
            guard(); page.wait_for_timeout(200)
        guard()
        for value in reversed(captured):
            result = creator_result("kuaishou", value, account, target)
            if result is not None: return result
        if captured and isinstance(captured[-1], dict) and captured[-1].get("result") != 1:
            from ..browser_publish_platforms import BrowserPublishError
            from ..diagnostics.error_details import redact_error
            value = captured[-1]
            code = value.get("result")
            message = value.get("error_msg") or value.get("message") or "请检查官方页面提示"
            raise BrowserPublishError("platform_read_failed", "快手作品状态读取失败" +
                (f"（错误码 {code}）" if type(code) is int else "") + "：" + redact_error(message))
        return None
    finally:
        page.remove_listener("response", capture)
