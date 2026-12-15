"""Prepare the real creator page; only the person may press Publish."""
from pathlib import Path

from .browser_publish_platforms import (BrowserPublishError, PLATFORMS, observe_identity,
    open_creator, wait_identity, file_input, first_visible, fill_text, set_cover, wait_upload)

SUPPORTED = {"douyin", "wxSph", "xhs", "kuaishou"}


def option_schema(platform):
    if platform not in SUPPORTED:
        raise BrowserPublishError("platform_unsupported", "此平台暂不支持官方页面发布")
    fields = [{"name": "publish_method", "label": "发布方式", "required": False, "value_type": "list",
               "choices": [{"value": "official_page", "label": "在官方页面确认发布"}]},
              {"name": "creation_statement", "label": "AI 创作声明", "required": True, "value_type": "list",
               "choices": [{"value": "ai", "label": "含 AI 生成合成内容"},
                           {"value": "none", "label": "不含需要声明的 AI 生成合成内容"},
                           {"value": "manual", "label": "在官方页面核对并选择"}]}]
    if platform == "kuaishou":
        fields.append({"name": "visibility", "label": "查看权限", "required": True, "value_type": "list",
                       "choices": [{"value": "public", "label": "所有人可见"},
                                   {"value": "private", "label": "仅自己可见"},
                                   {"value": "friends", "label": "好友可见"}]})
    if platform == "wxSph":
        from .publishing_rules import rule_for
        rule = rule_for(platform)
        fields.append({"name":"short_title", "label":"短标题（选填，填写时6至16个字符）", "required":False,
                       "value_type":"text", "min_length":rule["short_title_min"], "max_length":rule["short_title_max"], "pattern":rule["short_title_pattern"]})
    return {"fields": fields}


def is_official(target):
    return target.get("platform") in SUPPORTED and (target.get("option") or {}).get("publish_method") == "official_page"


def new_options(platform, account_id, options, *, title="", body=""):
    """All new local XHS/Kwai drafts use the human final-submit path."""
    value = dict(options)
    if platform in SUPPORTED and account_id.startswith("browser:"):
        if value.get("creation_statement") not in {"ai", "none", "manual"}:
            value["creation_statement"] = "manual"
        from .publishing_rules import tags_from_body
        needs_topic_review = platform == "douyin" and bool(tags_from_body(title + "\n" + body))
        if platform in {"xhs", "kuaishou"} or value["creation_statement"] != "none" or needs_topic_review:
            value["publish_method"] = "official_page"
        else:
            value.pop("publish_method", None)
    return value


def verify_account(page, account, guard, *, manager=False):
    platform = account["platform"]
    observed = observe_identity(page, platform)
    url = ({"xhs": "https://creator.xiaohongshu.com/new/note-manager", "douyin":"https://creator.douyin.com/creator-micro/content/manage",
            "wxSph":"https://channels.weixin.qq.com/platform/post/list", "kuaishou": "https://cp.kuaishou.com/article/manage/video"}[platform] if manager else PLATFORMS[platform]["url"])
    open_creator(page, url)
    actual = wait_identity(page, platform, observed, guard)
    if not actual or str(actual["uid"]) != str(account["uid"]):
        raise BrowserPublishError("platform_login_required", "请重新登录本次发布的原账号，再打开官方页面")


def select_declaration(page, choice):
    """Use a named real control; no invented API enums or hidden state writes."""
    result = {"choice": choice, "state": "needs_review"}
    if choice != "ai":
        return result
    for label in ("内容为AI生成", "含AI生成内容", "内容由AI生成", "内容由 AI 生成", "含 AI 生成内容"):
        control = page.get_by_label(label, exact=True)
        if control.count() != 1 or not control.is_visible():
            continue
        try:
            control.set_checked(True, timeout=3000)
            if control.is_checked():
                return {**result, "state": "page_selected", "label": label}
        except Exception:
            pass
    return result


def prepare_page(page, account, target, batch, guard):
    """Partial UI preparation is explicit and recoverable by the user."""
    platform = account["platform"]
    verify_account(page, account, guard)
    progress = {"video": "needs_review", "title": "needs_review", "body": "needs_review", "cover": "needs_review"}
    notices = []
    # Do not replace an existing server draft or dismiss its recovery dialog.
    if page.get_by_text("还有上次未发布的视频，是否继续编辑？", exact=True).count():
        return {"preparation": progress, "declaration": {"choice": target.get("option", {}).get("creation_statement", "manual"), "state": "needs_review"},
                "notices": ["官方页面发现上次未发布的视频。请本人核对并处理，工作台没有覆盖或放弃原草稿。", "请用下方本次素材与文案核对，并在官方页面选择 AI 声明和查看权限。"]}
    try:
        guard()
        file_input(page, timeout=10000).set_input_files(str(Path(batch["video_path"])), timeout=60000)
        progress["video"] = "selected"
        if platform == "xhs":
            wait_upload(page, platform, guard, timeout=180)
            progress["video"] = "page_ready"
    except Exception as exc:
        if getattr(exc, "code", "").startswith(("session_", "service_")):
            raise
        notices.append("视频需要在官方页面核对或手动选择")
    fields = ([('title', ['input[placeholder*="填写标题"]']),
               ('body', ['.tiptap[contenteditable="true"]', '#post-textarea', '[contenteditable="true"]'])]
              if platform == "xhs" else [('body', ['textarea[placeholder*="描述"]', 'textarea[placeholder*="介绍"]', '[contenteditable="true"]'])])
    if platform == "douyin":
        fields = [('title',['input[placeholder*="标题"]']), ('body',['[contenteditable="true"]','textarea[placeholder*="描述"]'])]
    if platform == "wxSph":
        fields = [('body',['[contenteditable="true"]'])]
    if platform in {"kuaishou", "wxSph"}:
        progress["title"] = "not_required"
    for key, selectors in fields:
        try:
            guard()
            fill_text(first_visible(page, selectors, timeout=5000), target[key], label="标题" if key == "title" else "正文")
            progress[key] = "page_checked"
        except Exception as exc:
            if getattr(exc, "code", "").startswith(("session_", "service_")):
                raise
            notices.append(("标题" if key == "title" else "正文") + "需要在官方页面核对或粘贴")
    if platform == "wxSph" and target.get("option", {}).get("short_title"):
        try:
            guard()
            fill_text(first_visible(page, ['input[placeholder*="短标题"]'], timeout=5000), target["option"]["short_title"], label="短标题")
            progress["short_title"] = "page_checked"
        except Exception as exc:
            if getattr(exc, "code", "").startswith(("session_", "service_")): raise
            notices.append("短标题需要在官方页面核对或粘贴")
    try:
        guard()
        set_cover(page, platform, target.get("cover_path") or batch["cover_path"])
        # The site may crop a selected cover; selection is not pixel validation.
        progress["cover"] = "selected"
    except Exception as exc:
        if getattr(exc, "code", "").startswith(("session_", "service_")):
            raise
        notices.append("封面需要在官方页面核对或手动选择")
    guard()
    declaration = select_declaration(page, target.get("option", {}).get("creation_statement", "manual"))
    if declaration["state"] != "page_selected":
        notices.append("请在官方页面检查 AI 创作声明，工作台没有代替你确认")
    # Do not guess the site's current enum for public/private/friends.
    if platform == "kuaishou":
        notices.append("请核对官方页面查看权限与本次选择一致")
    notices.append("请按本次作品核对素材授权、原创归属与官方页面版权声明")
    notices.append("请在官方页面核对话题是否正确添加；已填入文案不代表正式话题已关联")
    return {"preparation": progress, "declaration": declaration, "notices": notices}
