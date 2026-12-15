"""Platform creation-result parsing, independently maintained with the connector."""
import re
from urllib.parse import urlsplit

from .defaults import RECEIPT_SPECS


def rejection_error(platform, payload, code):
    from ..diagnostics.error_details import redact_error
    # Only platform error text is eligible: never persist arbitrary response
    # bodies, cookies, upload grants, debug objects or signed URLs.
    message = next((payload[key] for key in ("error_msg", "msg", "message", "errMsg", "status_msg", "err_msg")
                    if isinstance(payload.get(key), str) and payload[key].strip()), "")
    message = " ".join(redact_error(message).split())
    name = {"xhs": "小红书", "kuaishou": "快手", "douyin": "抖音", "wxSph": "视频号", "bilibili": "B站"}[platform]
    detail = {"operation": "submit"}
    if type(code) is int:
        detail["platform_code"] = code
    label = f"{name}拒绝提交" + (f"（错误码 {code}）" if type(code) is int else "")
    return {"code": "platform_submit_rejected", "message": label + "：" + (
        message or "平台未提供具体说明，请在官方创作中心核对账号与作品状态"), "diagnostic": detail}


def receipt_from_response(platform, url, method, payload):
    spec = RECEIPT_SPECS.get(platform)
    if not spec:
        return None
    parsed = urlsplit(url)
    allowed_hosts = {spec["receipt_host"]}
    if platform == "xhs":
        allowed_hosts.add("creator.xiaohongshu.com")
    if method != "POST" or parsed.hostname not in allowed_hosts or parsed.path.rstrip("/") not in {
            path.rstrip("/") for path in spec["submit_paths"]} or not isinstance(payload, dict):
        return None
    code_name = {"douyin": "status_code", "wxSph": "errCode", "kuaishou": "result"}.get(platform, "code")
    code = payload.get(code_name)
    success_code = 1 if platform == "kuaishou" else 0
    accepted = type(code) is int and code == success_code
    if platform == "xhs" and payload.get("success") is True:
        accepted = accepted or code is None
    if not accepted:
        explicit_failure = (type(code) is int and code != success_code) or (platform == "xhs" and payload.get("success") is False and code is None)
        data = payload.get("data") or {}
        has_work = isinstance(data, dict) and any(data.get(key) for key in ("aweme_id", "item_id", "item_id_str", "note_id", "noteId", "id", "objectId", "object_id", "photoId", "photo_id", "aid", "bvid"))
        has_work = has_work or any(payload.get(key) for key in ("aweme_id", "item_id", "item_id_str", "aid", "bvid", "photoId", "photo_id"))
        has_work = has_work or bool(isinstance(payload.get("aweme"), dict) and payload["aweme"].get("aweme_id"))
        has_work = has_work or bool(isinstance(data, dict) and isinstance(data.get("aweme"), dict) and data["aweme"].get("aweme_id"))
        if explicit_failure and not has_work:
            return {"status": "failed", "error": rejection_error(platform, payload, code)}
        return {"status": "unknown", "error": "暂时无法确认发布结果，请先在平台检查作品状态，避免重复提交"}
    data = payload.get("data") or payload
    if not isinstance(data, dict):
        return {"status": "unknown", "error": "平台响应格式暂时无法核对，请勿重复发布"}
    work_id, work_url = None, None
    if platform == "douyin":
        # create_v2 uses item_id while older create responses use aweme_id.
        # Never mistake a request/creation identifier for a published work ID.
        candidates = []
        for container in (payload, data, payload.get("aweme"), data.get("aweme")):
            if isinstance(container, dict):
                candidates.extend(container[key] for key in ("aweme_id", "item_id", "item_id_str") if container.get(key) is not None)
        valid = {str(item) for item in candidates if type(item) in (str, int) and str(item)}
        if len(valid) > 1 or any(type(item) not in (str, int) for item in candidates):
            return {"status": "unknown", "error": "抖音返回的作品编号不一致，请先在抖音核对，避免重复发表"}
        work_id = next(iter(valid), None)
        if work_id: work_url = f"https://www.douyin.com/video/{work_id}"
    elif platform == "xhs":
        work_id = data.get("id") or data.get("note_id") or data.get("noteId")
        if work_id: work_url = f"https://www.xiaohongshu.com/explore/{work_id}"
    elif platform == "bilibili":
        work_id = data.get("bvid")
        if work_id: work_url = f"https://www.bilibili.com/video/{work_id}"
        else: work_id = data.get("aid")
    elif platform == "kuaishou":
        work_id = data.get("photoId") or data.get("photo_id")
    else:
        work_id = data.get("objectId") or data.get("object_id") or (data.get("object") or {}).get("id")
    if platform == "wxSph":
        base = data.get("baseResp") or data.get("base_resp") or {}
        if not isinstance(base, dict):
            return {"status": "unknown", "error": "视频号提交结果待核对，请勿重复发布"}
        codes = [base.get(key) for key in ("errcode", "errCode", "ret") if key in base]
        codes += [data.get(key) for key in ("errcode", "errCode") if key in data]
        if any(type(code) is not int for code in codes):
            return {"status": "unknown", "error": "视频号提交结果待核对，请勿重复发布"}
        if any(code != 0 for code in codes):
            if work_id:
                return {"status": "unknown", "error": "视频号返回的发布状态不一致，请先在视频号检查作品状态"}
            return {"status": "failed", "error": "视频号拒绝提交，请检查平台提示"}
    if platform in {"wxSph", "kuaishou"} and not work_id:
        return {"status": "submitted", "message": "平台已接受提交，正在关联作品编号"}
    if type(work_id) not in (str, int):
        return {"status": "unknown", "error": "平台作品编号暂时无法核对，请勿重复发布"}
    pattern = r"[A-Za-z0-9_/-]{1,1024}" if platform == "wxSph" else r"[A-Za-z0-9_-]{1,128}"
    if not work_id or not re.fullmatch(pattern, str(work_id)):
        return {"status": "unknown", "error": "平台已响应，但未返回可核验的作品编号；请勿重复发布"}
    # A successful creation response can still be pending moderation.
    return {"status": "processing", "work_id": str(work_id), "work_url": work_url,
            "message": "平台已接受，等待审核与可见性核验"}
