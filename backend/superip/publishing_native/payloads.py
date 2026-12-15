"""Explicit creator request schemas. Text and covers are never silently replaced."""
from __future__ import annotations

import json
import re
import uuid

from ..browser_publish_platforms import BrowserPublishError


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def validate_text(platform, target):
    title, body, option = target["title"], target["body"], target.get("option") or {}
    length = lambda text: len(text.encode("utf-16-le", errors="surrogatepass")) // 2
    if not isinstance(title, str) or not isinstance(body, str) or not isinstance(option, dict):
        raise BrowserPublishError("invalid_text", "发布内容格式不正确，请重新填写")
    # Video Channels sends option.short_title; its ordinary title is deliberately
    # empty in the shared form. Do not reject valid content before any upload.
    if platform != "wxSph" and not title.strip():
        name = {"douyin": "抖音", "xhs": "小红书"}[platform]
        raise BrowserPublishError("invalid_text", f"请填写{name}标题")
    from ..publishing_rules import rule_for
    rule = rule_for(platform)
    limit = rule["title_max"]
    if rule["title_field"] and length(title) > limit:
        raise BrowserPublishError("title_too_long", f"标题超过{limit}字，请修改后重试")
    if platform == "xhs" and length(body) > rule["body_max"]:
        raise BrowserPublishError("body_too_long", "小红书正文超过1000字，请修改后重试")
    if platform == "wxSph":
        short = option["short_title"] if "short_title" in option else title
        from ..publishing_rules import copy_issues
        issues = copy_issues(platform, {"title": title, "description": body, "short_title": short, "tags": []})
        if issues:
            raise BrowserPublishError("short_title_required" if "短标题" in issues[0] else "body_too_long", issues[0])
    # Unsupported business options must not be silently dropped on this path.
    allowed = {"short_title"} if platform == "wxSph" else set()
    if platform in {"douyin", "wxSph"} and "creation_statement" in option:
        if option["creation_statement"] != "none":
            raise BrowserPublishError("official_declaration_required", "请到官方页面核对本次AI创作声明")
        allowed.add("creation_statement")
        if platform == "douyin":
            from ..publishing_rules import tags_from_body
            if tags_from_body(title + "\n" + body):
                raise BrowserPublishError("official_topics_required", "请在官方页面核对抖音话题后发表")
    if set(option) - allowed:
        raise BrowserPublishError("platform_option_unsupported", "当前发布方式暂不支持所选设置，请修改后重试")


def xhs_payload(target, video, cover, metadata, cover_size):
    validate_text("xhs", target)
    video_meta, audio_meta = metadata["video"], metadata["audio"]
    original = {"video": video_meta, "audio": audio_meta}
    return {
        "common": {"type": "video", "note_id": "", "source": compact({"type": "web", "ids": "", "extraInfo": compact({"systemId": "web"})}),
            "title": target["title"], "desc": target["body"], "ats": [], "hash_tag": [],
            "business_binds": compact({"version": 1, "noteId": 0, "bizType": 0, "noteOrderBind": {}, "notePostTiming": {},
                "noteCollectionBind": {"id": ""}, "noteSketchCollectionBind": {"id": ""}, "noteCopyBind": {"copyable": True},
                "interactionPermissionBind": {"commentPermission": 0}, "optionRelationList": []}),
            "privacy_info": {"op_type": 1, "type": 0, "user_ids": []}, "goods_info": {}, "biz_relations": [],
            "capa_trace_info": {"contextJson": "{}"}},
        "image_info": None,
        "video_info": {"fileid": video["file_id"], "file_id": video["file_id"], "format_width": video_meta["width"],
            "format_height": video_meta["height"], "video_preview_type": "full_vertical_screen" if video_meta["width"] / video_meta["height"] <= .6 else "",
            "composite_metadata": original, "timelines": [],
            "cover": {"fileid": cover["file_id"], "file_id": cover["file_id"], "width": cover_size[0], "height": cover_size[1],
                "stickers": {"neptune": [], "version": 2}, "fonts": [], "cover_template_id": "",
                "frame": {"ts": 0, "is_upload": True, "is_user_select": True}, "extra_info_json": "{}"},
            "chapters": [], "summary": "", "chapter_sync_text": False,
            "segments": {"count": 1, "need_slice": False, "items": [{"mute": 0, "speed": 1, "start": 0,
                "duration": video_meta["duration"] / 1000, "transcoded": 0, "media_source": 1, "original_metadata": original}]},
            "entrance": "web", "pk_cover_biz_relations": []}}


def douyin_payload(target, video, cover, cover_size, *, creation_id=None):
    validate_text("douyin", target)
    return {"item": {
        "common": {"text": target["title"] + " " + target["body"], "caption": target["body"], "item_title": target["title"],
            "activity": "[]", "text_extra": "[]", "challenges": "[]", "mentions": "[]", "hashtag_source": "", "hot_sentence": "",
            "interaction_stickers": "[]", "visibility_type": 0, "download": 1, "timing": 0,
            "creation_id": creation_id or str(uuid.uuid4()), "media_type": 4, "video_id": video["file_id"], "music_source": 0, "music_id": None},
        "cover": {"custom_cover_image_height": cover_size[1], "custom_cover_image_width": cover_size[0],
            "poster": cover["file_id"], "poster_delay": 0, "cover_tools_extend_info": "{}",
            "cover_tools_info": compact({"video_cover_source": "upload", "cover_timestamp": 0, "is_cover_edit": False, "is_use_cover_edit": 0})},
        "mix": {}, "selected_member": {"is_selected_member_video": False}, "chapter": {"chapter": "[]"},
        "anchor": {}, "sync": {"should_sync": False}, "open_platform": {}, "assistant": {"is_preview": 0, "is_post_assistant": 0}}}


def wechat_payload(target, video, cover, metadata, *, size, md5, clip, client_id=None):
    validate_text("wxSph", target)
    meta = metadata["video"]
    duration = round(meta["duration"] / 1000)
    return {"objectType": 0, "longitude": 0, "latitude": 0, "feedLongitude": 0, "feedLatitude": 0, "originalFlag": 0,
        "topics": list(dict.fromkeys(re.findall(r"#([^\s#]+)", target["body"]))), "isFullPost": 1, "handleFlag": 2,
        "videoClipTaskId": clip["draftId"], "traceInfo": {},
        "objectDesc": {"mpTitle": "", "description": target["body"], "extReading": {}, "mediaType": 4,
            "location": {"latitude": 0, "longitude": 0, "city": "", "poiClassifyId": ""},
            "topic": {"finderTopicInfo": ""}, "event": {}, "mentionedUser": [],
            "media": [{"url": video["download_url"], "fileSize": size, "thumbUrl": cover["download_url"],
                "fullThumbUrl": cover["download_url"], "coverUrl": cover["download_url"], "fullCoverUrl": cover["download_url"],
                "mediaType": 4, "videoPlayLen": duration, "width": meta["width"], "height": meta["height"],
                "md5sum": md5, "cardShowStyle": 0, "urlCdnTaskId": clip["draftId"]}],
            "shortTitle": [{"shortTitle": (target.get("option") or {}).get("short_title", target["title"])}], "member": {}},
        "report": {"clipKey": clip["clipKey"], "draftId": clip["draftId"], "height": meta["height"], "width": meta["width"],
            "duration": duration, "fileSize": size}, "postFlag": 0, "mode": 1, "clientid": client_id or str(uuid.uuid4())}
