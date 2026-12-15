"""Direct creator-site publishing. No password collection or simulated receipts.

Platform entry points and selectors were checked against AiToEarn and
dreammis/social-auto-upload. See LICENSE.social-auto-upload and publishing-guide.
Never silently omit a requested cover, truncate text, or repeat a submit click.
"""
from __future__ import annotations

import re
import json
import time
from urllib.parse import urlsplit


REGION = "local-browser-v1"
PRIMARY_PLATFORMS = ("douyin", "xhs", "wxSph")
PLATFORMS = {
    "douyin": {"name": "抖音", "url": "https://creator.douyin.com/creator-micro/content/upload",
        "identity": "https://creator.douyin.com/web/api/media/user/info/", "title_max": 30,
        "submit_paths": ("/web/api/media/aweme/create/", "/web/api/media/aweme/create_v2/"),
        "receipt_host": "creator.douyin.com"},
    "xhs": {"name": "小红书", "url": "https://creator.xiaohongshu.com/publish/publish?from=homepage&target=video",
        "identity": "https://creator.xiaohongshu.com/api/galaxy/user/info", "title_max": 20,
        "submit_paths": ("/web_api/sns/v2/note", "/web_api/sns/v1/note", "/api/galaxy/creator/note/publish"),
        "receipt_host": "edith.xiaohongshu.com"},
    "bilibili": {"name": "B站", "url": "https://member.bilibili.com/platform/upload/video/frame",
        "identity": "https://api.bilibili.com/x/web-interface/nav", "title_max": 80, "body_max": 2000,
        "submit_paths": ("/x/vu/web/add/v3", "/x/vu/web/add", "/x/vu/client/add"),
        "receipt_host": "member.bilibili.com"},
    "wxSph": {"name": "视频号", "url": "https://channels.weixin.qq.com/platform/post/create",
        "identity": "https://channels.weixin.qq.com/cgi-bin/mmfinderassistant-bin/auth/auth_data", "title_max": 500, "title_field": False,
        "submit_paths": ("/cgi-bin/mmfinderassistant-bin/post/post_create", "/micro/content/cgi-bin/mmfinderassistant-bin/post/post_create"),
        "receipt_host": "channels.weixin.qq.com"},
    "kuaishou": {"name": "快手", "url": "https://cp.kuaishou.com/article/publish/video",
        "identity": "https://cp.kuaishou.com/rest/pc/authority/account/current", "identity_method": "POST",
        "identity_paths": ("/rest/pc/authority/account/current", "/rest/v2/creator/pc/authority/account/current"),
        "identity_domain": "cp.kuaishou.com", "title_max": 0, "title_field": False, "body_max": 500,
        "submit_paths": ("/rest/cp/works/v2/video/pc/submit",), "receipt_host": "cp.kuaishou.com"},
    "toutiao": {"name": "头条号", "url": "https://mp.toutiao.com/profile_v4/xigua/upload-video",
        "identity": "https://mp.toutiao.com/mp/agw/creator_center/user_info",
        "identity_paths": ("/mp/agw/creator_center/user_info",), "identity_domain": "mp.toutiao.com",
        "title_max": 30, "video_supported": False, "reason": "此平台暂未开放自动视频发布，可先授权账号"},
    "weixin": {"name": "微信公众号", "url": "https://mp.weixin.qq.com/",
        "identity": None, "identity_paths": (), "identity_domain": "mp.weixin.qq.com",
        "title_max": 64, "video_supported": False, "reason": "此平台暂未开放自动发布，可先授权账号"},
}

BILIBILI_STATEMENTS = ("内容无需标注", "含AI生成内容", "含虚构演绎内容", "内容含营销信息", "个人观点，仅供参考", "内容为转载")

# Generation, editing and native validation consume the same field contract.
from .publishing_rules import rule_for as _channel_rule
for _platform in PRIMARY_PLATFORMS:
    _rule = _channel_rule(_platform)
    if _rule:
        PLATFORMS[_platform].update({key: _rule[key] for key in ("title_max", "title_field")})
        if _rule.get("body_max") is not None: PLATFORMS[_platform]["body_max"] = _rule["body_max"]


class BrowserPublishError(Exception):
    def __init__(self, code, message, *, uncertain=False):
        super().__init__(message)
        self.code, self.message, self.status, self.uncertain = code, message, 409, uncertain


def open_creator(page, url):
    """Retry only page navigation, never an upload or a submission."""
    for attempt in range(2):
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=35000)
            if response is not None and response.status >= 400:
                raise BrowserPublishError("platform_connection_failed", "官方创作者页面暂时无法连接，请稍后重试")
            return
        except Exception:
            if attempt:
                raise BrowserPublishError("platform_connection_failed", "官方创作者页面连接超时或不可用，请稍后重试") from None
            page.wait_for_timeout(1000)


def identity_from_response(platform, value):
    if not isinstance(value, dict):
        return None
    if platform == "douyin" and value.get("status_code") == 0:
        user = value.get("user") or {}
        uid, name = user.get("uid") or user.get("sec_uid"), user.get("nickname")
    elif platform == "bilibili" and value.get("code") == 0:
        user = value.get("data") or {}
        uid, name = (user.get("mid"), user.get("uname")) if user.get("isLogin") is True else (None, None)
    elif platform == "wxSph" and value.get("errCode") == 0:
        user = (value.get("data") or {}).get("finderUser") or {}
        uid, name = user.get("uniqId") or user.get("username"), user.get("nickname")
    elif platform == "xhs" and (value.get("success") is True or value.get("code") == 0):
        user = value.get("data") or {}
        user = user.get("userInfo") or user.get("user_info") or user
        uid = user.get("user_id") or user.get("userId") or user.get("userid")
        name = user.get("nickname") or user.get("nickName") or user.get("userName")
    elif platform == "kuaishou" and value.get("result") == 1:
        user = value.get("data") or value
        if not isinstance(user, dict):
            return None
        uid, name = user.get("userId"), user.get("userName")
    elif platform == "toutiao" and (value.get("code") == 0 or value.get("message") == "success"):
        data = value.get("data") or value
        if not isinstance(data, dict):
            return None
        user = data.get("media") or data
        if not isinstance(user, dict):
            return None
        uid, name = user.get("user_id_str") or user.get("user_id"), user.get("screen_name")
    else:
        return None
    if type(uid) not in (str, int) or str(uid).strip() in {"", "0", "null", "undefined"} or (type(uid) is int and uid <= 0) or not isinstance(name, str) or not name.strip():
        return None
    return {"uid": str(uid), "nickname": name[:200]}


def read_identity(page, platform):
    spec = PLATFORMS[platform]
    try:
        if platform == "weixin":
            parsed = urlsplit(page.url)
            if parsed.hostname != "mp.weixin.qq.com" or not parsed.path.startswith("/cgi-bin/"):
                return None
            user = page.evaluate("""() => { const data=[window.wx?.data, window.wx?.commonData?.data, window.wx?.commonData]
                .find(value => typeof value?.user_name === 'string' && typeof value?.nick_name === 'string');
                return data ? {uid:data.user_name, nickname:data.nick_name} : null; }""")
            if isinstance(user, dict) and isinstance(user.get("uid"), str) and user["uid"].startswith("gh_") and isinstance(user.get("nickname"), str) and user["nickname"].strip():
                return {"uid": user["uid"], "nickname": user["nickname"][:200]}
            return None
        response = (page.context.request.post(spec["identity"], data={}, timeout=12000)
                    if platform == "wxSph" or spec.get("identity_method") == "POST" else page.context.request.get(spec["identity"], timeout=12000))
        if response.ok:
            return identity_from_response(platform, response.json())
    except Exception:
        pass
    return None


def observe_identity(page, platform):
    """Use the site's own signed requests, especially for Xiaohongshu."""
    result = {}
    paths = {
        "douyin": ("/web/api/media/user/info/",),
        "xhs": ("/api/galaxy/user/info", "/api/sns/web/v2/user/me", "/api/galaxy/creator/home/personal_info"),
        "wxSph": ("/cgi-bin/mmfinderassistant-bin/auth/auth_data",),
        "bilibili": ("/x/web-interface/nav",),
    }
    spec = PLATFORMS[platform]
    expected_paths = paths.get(platform, spec.get("identity_paths", ()))
    domain = spec.get("identity_domain")
    suffix = {"douyin": ".douyin.com", "xhs": ".xiaohongshu.com", "wxSph": ".weixin.qq.com", "bilibili": ".bilibili.com"}.get(platform)
    def capture(response):
        parsed = urlsplit(response.url)
        trusted = parsed.hostname == domain if domain else bool(suffix and (parsed.hostname or "").endswith(suffix))
        if not trusted or parsed.path not in expected_paths:
            return
        try:
            identity = identity_from_response(platform, response.json())
            if identity: result.update(identity)
        except Exception:
            pass
    page.on("response", capture)
    return result


def wait_identity(page, platform, observed, guard, *, timeout=20):
    """The SPA's signed identity response can arrive after DOMContentLoaded."""
    deadline = time.monotonic() + timeout
    actual = read_identity(page, platform) or observed
    while not actual:
        guard()
        if time.monotonic() >= deadline:
            return None
        page.wait_for_timeout(250)
        actual = (read_identity(page, platform) if platform == "weixin" else None) or observed
    return actual


def open_media_entry(page, platform, guard=None, *, timeout=20):
    # Video Channel can redirect a direct create URL to its list. This button
    # opens the upload form; the eventual submitting button is "发表".
    if platform != "wxSph":
        return
    deadline = time.monotonic() + timeout
    while not any(frame.locator('input[type="file"]').count() for frame in page.frames):
        if guard:
            guard()
        entry = _visible(page, 'button:text-is("发表视频")')
        if entry is not None:
            entry.click(timeout=15000)
            return
        if time.monotonic() >= deadline:
            return
        page.wait_for_timeout(250)


def first_visible(page, selectors, *, timeout=20000):
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        for frame in page.frames:
            for selector in selectors:
                locator = frame.locator(selector)
                for index in range(min(locator.count(), 12)):
                    item = locator.nth(index)
                    if item.is_visible():
                        return item
        page.wait_for_timeout(250)
    raise BrowserPublishError("platform_layout_changed", "平台页面未出现所需控件；已停止，请更新发布组件后重试")


def file_input(page, *, image=False, timeout=30000):
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        for frame in page.frames:
            fields = frame.locator('input[type="file"]')
            for index in range(fields.count()):
                field = fields.nth(index)
                accept = (field.get_attribute("accept") or "").lower()
                is_image = "image" in accept or ".png" in accept or ".jpg" in accept
                if image == is_image:
                    return field
        page.wait_for_timeout(250)
    raise BrowserPublishError("upload_control_missing", "没有找到平台的素材上传控件，尚未提交作品")


def _normalized_text(value, *, rich=False):
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    if rich:
        # Editor caret/empty-paragraph markers are not submitted content.
        # Keep ZWJ intact: it belongs to emoji sequences.
        value = value.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
        value = re.sub(r"\n+", "\n", value)
    return value.strip()


def _read_text(field, rich):
    if not rich:
        return field.input_value()
    # innerText depends on layout and can hide an empty paragraph behind a
    # zero-width caret marker. Read actual editor blocks and BRs instead.
    return field.evaluate("""e => {
        const blocks = new Set(['P','DIV','LI']);
        const read = node => {
            if (node.nodeType === Node.TEXT_NODE) return node.textContent;
            if (node.nodeType !== Node.ELEMENT_NODE) return '';
            if (node.tagName === 'BR') return '\\n';
            let text = '';
            for (const child of node.childNodes) {
                const block = blocks.has(child.nodeName);
                if (block && text && !text.endsWith('\\n')) text += '\\n';
                text += read(child);
                if (block && !text.endsWith('\\n')) text += '\\n';
            }
            return text;
        };
        return read(e);
    }""")


def verify_text(field, value, *, label="标题或简介", timeout=2000):
    rich = field.evaluate("e => e.isContentEditable")
    expected = _normalized_text(value, rich=rich)
    deadline = time.monotonic() + timeout / 1000
    while True:
        if _normalized_text(_read_text(field, rich), rich=rich) == expected:
            return
        if time.monotonic() >= deadline:
            raise BrowserPublishError("text_not_applied", f"平台未完整保留{label}，作品尚未提交，请检查内容后重试")
        field.page.wait_for_timeout(100)


def _finish_text(field, rich):
    if rich:
        # Tab can accept a hashtag suggestion and change the requested text.
        # Move the caret away from the last hashtag before leaving the editor.
        field.press("ControlOrMeta+Home")
        field.press("Escape")
    field.evaluate("e => e.blur()")
    field.page.wait_for_timeout(250)


def fill_text(field, value, *, label="标题或简介", timeout=2000):
    rich = field.evaluate("e => e.isContentEditable")
    field.fill(value)
    _finish_text(field, rich)
    try:
        verify_text(field, value, label=label, timeout=timeout)
    except BrowserPublishError:
        if not rich:
            raise
        # Only retry editor input, never upload or submit. Use the site's
        # beforeinput/keyboard handling rather than assign DOM HTML/state.
        field.click()
        field.press("ControlOrMeta+A")
        field.press("Backspace")
        for index, line in enumerate(value.replace("\r\n", "\n").replace("\r", "\n").split("\n")):
            if index:
                field.press("Enter")
            if line:
                field.page.keyboard.insert_text(line)
        _finish_text(field, rich)
        verify_text(field, value, label=label, timeout=timeout)


def _visible(page, selector):
    for frame in page.frames:
        items = frame.locator(selector)
        for index in range(min(items.count(), 20)):
            if items.nth(index).is_visible():
                return items.nth(index)
    return None


def _button_ready(button):
    return bool(button is not None and button.is_enabled()
                and "disabled" not in (button.get_attribute("class") or "").lower()
                and button.get_attribute("aria-disabled") != "true")


class XhsPublishButton:
    """Read the site's closed-shadow control and use one native mouse click.

    Never click the host's center: it contains both draft and publish buttons.
    CDP is read-only here; platform state and submission requests stay native.
    """
    def __init__(self, page):
        self.page = page
        self.cdp = page.context.new_cdp_session(page)

    def _node(self):
        root = self.cdp.send("DOM.getDocument", {"depth": 0})["root"]["nodeId"]
        host = self.cdp.send("DOM.querySelector", {"nodeId": root, "selector": "xhs-publish-btn"})["nodeId"]
        if not host:
            raise BrowserPublishError("publish_control_missing", "没有找到小红书发布按钮，作品尚未提交")
        tree = self.cdp.send("DOM.describeNode", {"nodeId": host, "depth": -1, "pierce": True})["node"]
        def text(node):
            return node.get("nodeValue", "") + "".join(text(child) for child in node.get("children", []))
        candidates = []
        def visit(node):
            attrs = dict(zip(node.get("attributes", [])[::2], node.get("attributes", [])[1::2]))
            if node.get("nodeName") == "BUTTON" and text(node).strip() == "发布":
                candidates.append((node, attrs))
            for child in node.get("children", []) + node.get("shadowRoots", []):
                visit(child)
        visit(tree)
        if len(candidates) != 1:
            raise BrowserPublishError("publish_control_changed", "小红书发布按钮暂时无法确认，作品尚未提交")
        return candidates[0]

    def get_attribute(self, name):
        return self._node()[1].get(name)

    def is_enabled(self):
        _, attrs = self._node()
        return "disabled" not in attrs and attrs.get("aria-disabled") != "true" and attrs.get("aria-busy") != "true" and "disabled" not in attrs.get("class", "").lower()

    def _quad(self, node):
        quads = self.cdp.send("DOM.getContentQuads", {"backendNodeId": node["backendNodeId"]}).get("quads", [])
        if len(quads) != 1 or len(quads[0]) != 8:
            raise BrowserPublishError("publish_control_changed", "小红书发布按钮位置暂时无法确认，作品尚未提交")
        quad = quads[0]
        if max(quad[::2]) - min(quad[::2]) < 2 or max(quad[1::2]) - min(quad[1::2]) < 2:
            raise BrowserPublishError("publish_control_hidden", "小红书发布按钮尚未就绪，作品尚未提交")
        return quad

    def click(self, *, timeout=15000):
        node, attrs = self._node()
        if "disabled" in attrs or attrs.get("aria-disabled") == "true" or attrs.get("aria-busy") == "true" or "disabled" in attrs.get("class", "").lower():
            raise BrowserPublishError("publish_control_disabled", "小红书发布按钮尚不可用，作品尚未提交")
        quad = self._quad(node)
        x, y = sum(quad[::2]) / 4, sum(quad[1::2]) / 4
        # Stop if another dialog covers the specific button. Do not force a
        # click through an overlay or invoke a JavaScript submit handler.
        hit = self.cdp.send("DOM.getNodeForLocation", {"x": int(x), "y": int(y), "includeUserAgentShadowDOM": True})
        allowed = set()
        def collect(current):
            allowed.add(current["backendNodeId"])
            for child in current.get("children", []): collect(child)
        collect(node)
        if hit.get("backendNodeId") not in allowed:
            raise BrowserPublishError("publish_control_obscured", "小红书发布按钮被其他提示遮挡，请先处理平台提示")
        self.page.mouse.click(x, y)

    def close(self):
        try:
            self.cdp.detach()
        except Exception:
            # Navigation/closure can already detach the session. Cleanup must
            # never replace an observed platform receipt with an exception.
            pass


def upload_percentage(page, platform):
    """Read real visible upload progress only; never derive it from elapsed time."""
    selectors = {
        "douyin": '[class^="long-card"] [role="progressbar"], [class^="long-card"] [class*="progress"]',
        "xhs": '.cover-container [role="progressbar"], .cover-container',
        "wxSph": '[class*="video"] [role="progressbar"], [class*="upload"] [class*="progress"]',
    }
    if platform not in selectors:
        return None
    nodes = page.locator(selectors[platform])
    for index in range(nodes.count()):
        node = nodes.nth(index)
        if not node.is_visible():
            continue
        raw = node.get_attribute("aria-valuenow")
        if raw is not None:
            try:
                percentage = float(raw)
                if 0 <= percentage <= 100:
                    return round(percentage, 1)
            except ValueError:
                pass
        text = node.inner_text()
        match = re.search(r"(?:上传(?:中)?|处理(?:中)?)\D{0,15}(\d{1,3}(?:\.\d+)?)\s*%", text)
        if match and 0 <= float(match.group(1)) <= 100:
            return float(match.group(1))
    return None


def wait_upload(page, platform, guard, *, timeout=900, progress=None):
    """Wait for the platform's media state, not Douyin's always-active submit."""
    deadline = time.monotonic() + timeout
    previous_percentage = None
    while True:
        guard()
        percentage = upload_percentage(page, platform) if progress else None
        if percentage is not None and percentage != previous_percentage:
            progress("uploading", f"正在上传视频（{percentage:g}%）")
            previous_percentage = percentage
        error = _visible(page, 'div.progress-div:has-text("上传失败"), div.status-msg.error, [role="alert"]:has-text("上传失败")')
        if error is not None:
            raise BrowserPublishError("media_upload_failed", "平台视频上传失败，作品尚未提交，请检查网络和视频文件后重试")
        if platform == "douyin":
            ready = _visible(page, '[class^="long-card"] :text-is("重新上传")') is not None
        elif platform == "wxSph":
            ready = _button_ready(_visible(page, 'div.form-btns button:has-text("发表")'))
        elif platform == "xhs":
            ready = _visible(page, 'input[placeholder*="填写标题"]') is not None
            busy = _visible(page, '.cover-container:has-text("上传中"), .cover-container:has-text("处理中"), :text-is("视频处理中"), :text-is("正在上传")')
            ready = ready and busy is None
        else:
            # Bilibili still performs its final enabled-button gate below.
            return
        if ready:
            if progress:
                progress("uploading", "正在填写发布内容")
            return
        if time.monotonic() >= deadline:
            raise BrowserPublishError("upload_timeout", "视频上传或处理超时，作品尚未提交，可检查网络后重试")
        page.wait_for_timeout(1000)


def set_cover(page, platform, path):
    if platform == "xhs":
        if _visible(page, '.cover-plugin-preview .cover-edit-entry') is None:
            first_visible(page, ['.cover-plugin-preview div.default:not(.operator)', '.cover-plugin-preview']).hover()
        first_visible(page, ['.cover-plugin-preview .cover-edit-entry', "div.upload-cover", "div.cover-plugin-preview div.default.pointer"]).click()
        modal = first_visible(page, ['.main-cover-editor-modal', '.d-modal:has-text("上传封面")'])
        if modal.evaluate("e => e.classList.contains('main-cover-editor-modal')"):
            modal.locator('input[type="file"][accept*="image"]').set_input_files(str(path))
            modal.get_by_role('button', name='完成', exact=True).click(timeout=30000)
            modal.wait_for(state="hidden", timeout=30000)
        else:
            first_visible(page, ['text="上传封面"']).click()
            file_input(page, image=True).set_input_files(str(path))
            first_visible(page, ['div.d-modal-footer :text-is("确定")']).click()
            page.locator("div.d-modal:visible").wait_for(state="hidden", timeout=20000)
    elif platform == "douyin":
        # Hashtag suggestions can stay over the cover after the editor blurs.
        # Dismiss them through normal UI actions; do not delete site DOM.
        page.keyboard.press("Escape")
        heading = _visible(page, ':text-is("基础信息")')
        if heading is not None:
            heading.click(timeout=5000)
        suggestions = _visible(page, '[class*="publish-mention-wrapper"]')
        # Some site versions keep this dropdown open despite Escape/blur.
        # Only the non-submitting cover entry may bypass that known overlay.
        first_visible(page, ['[class*="cover-"]:has(img)']).hover(force=suggestions is not None)
        first_visible(page, ['text="编辑封面"', 'text="选择封面"', 'text="设置封面"']).click(force=suggestions is not None)
        modal = first_visible(page, [
            'div.dy-creator-content-modal-content:has(input[type="file"][accept*="image"]):has(button:has-text("完成"))',
            '.semi-modal-content:has(input[type="file"][accept*="image"]):has(button:has-text("完成"))',
            '[role="dialog"]:has(input[type="file"][accept*="image"]):has(button:has-text("完成"))',
        ])
        # The other uploader is an AI reference image, not the chosen cover.
        upload = modal.locator('.semi-upload:has(.semi-upload-drag-area-main-text) input.semi-upload-hidden-input').first
        upload.wait_for(state="attached", timeout=15000)
        upload.set_input_files(str(path))
        modal.get_by_role("button", name="完成", exact=True).click(timeout=30000)
        # The site may offer an additional horizontal cover after accepting
        # this requested portrait cover. This is a cover-only confirmation.
        deadline = time.monotonic() + 20
        while modal.is_visible() and time.monotonic() < deadline:
            optional = _visible(page, '[class*="modal"]:has-text("横封面") button:has-text("暂不设置")')
            if optional is not None:
                optional.click(timeout=5000)
                break
            page.wait_for_timeout(250)
        modal.wait_for(state="hidden", timeout=20000)
    elif platform == "wxSph":
        first_visible(page, ['div.vertical-cover-wrap:has-text("3:4")', 'div.horizontal-cover-wrap:has-text("4:3")']).click()
        modal = first_visible(page, ['div.weui-desktop-dialog:has-text("编辑个人主页卡片")',
                                     'div.weui-desktop-dialog:has-text("编辑视频号动态封面")',
                                     'div.weui-desktop-dialog:has-text("编辑封面")'])
        modal.locator('.single-cover-uploader-wrap input[type="file"]').set_input_files(str(path))
        modal.locator('button.weui-desktop-btn_primary:has-text("确认")').click(timeout=30000)
        modal.wait_for(state="hidden", timeout=20000)
    else:
        first_visible(page, ['text="更换封面"', 'text="上传封面"', '.cover-upload']).click()
        file_input(page, image=True).set_input_files(str(path))
        first_visible(page, ['.cover-cropper :text-is("完成")', '.cover-cropper :text-is("确认")',
                             '.bcc-dialog :text-is("完成")', '.bcc-dialog :text-is("确认")']).click(timeout=30000)


def receipt_from_response(platform, url, method, payload):
    # Keep existing browser callers on the same parser as the native connector.
    from .publishing_native.response import receipt_from_response as parse
    return parse(platform, url, method, payload)


def publish(page, platform, identity, target, video, cover, guard, before_submit, progress):
    spec = PLATFORMS[platform]
    if spec.get("video_supported") is False:
        raise BrowserPublishError("platform_unavailable", spec["reason"])
    title, body, option = target["title"], target["body"], target.get("option") or {}
    if spec.get("title_field", True) and len(title.encode("utf-16-le", errors="surrogatepass")) // 2 > spec["title_max"]:
        raise BrowserPublishError("title_too_long", f"{spec['name']}标题超过{spec['title_max']}字，请修改")
    if platform in {"douyin", "xhs", "wxSph"}:
        from .publishing_native.payloads import validate_text
        validate_text(platform, target)
    observed = observe_identity(page, platform)
    open_creator(page, spec["url"])
    actual = wait_identity(page, platform, observed, guard)
    if not actual or actual["uid"] != identity["uid"]:
        raise BrowserPublishError("platform_login_required", "无法核验当前平台账号，请刷新或在工作台重新授权")
    guard()
    open_media_entry(page, platform, guard)
    progress("uploading", "正在上传视频")
    file_input(page).set_input_files(str(video), timeout=60000)
    progress("uploading", "正在等待平台完成视频处理")
    wait_upload(page, platform, guard, progress=progress)
    fields = []
    def apply(selectors, value, label, *, timeout=20000):
        field = first_visible(page, selectors, timeout=timeout)
        fill_text(field, value, label=label)
        fields.append((field, value, label))
    if platform == "douyin":
        apply(['input[placeholder*="填写作品标题"]', 'input[placeholder*="填写标题"]'], title, "标题", timeout=120000)
        apply(['.zone-container[contenteditable="true"]', '.zone-container [contenteditable="true"]', '[contenteditable="true"]'], body, "简介")
        submit = lambda: first_visible(page, ['button:text-is("发布")'])
    elif platform == "xhs":
        apply(['input[placeholder*="填写标题"]'], title, "标题", timeout=120000)
        apply(['.tiptap[contenteditable="true"]', '#post-textarea', '[contenteditable="true"]'], body, "正文")
        shadow_button = XhsPublishButton(page) if page.locator("xhs-publish-btn").count() else None
        submit = lambda: shadow_button or first_visible(page, ['button:text-is("发布")'])
    elif platform == "wxSph":
        apply(['div.input-editor[contenteditable]:not([contenteditable="false"])', '[contenteditable="true"]'], body, "描述", timeout=120000)
        short_title = option["short_title"] if "short_title" in option else title
        if short_title:
            apply(['input[placeholder*="填写短标题"]'], short_title, "短标题")
        else:
            field = _visible(page, 'input[placeholder*="短标题"]')
            if field is not None:
                fill_text(field, "", label="短标题")
                fields.append((field, "", "短标题"))
        submit = lambda: first_visible(page, ['div.form-btns button:text-is("发表")'])
    else:
        apply(['input[placeholder*="标题"]'], title, "标题", timeout=120000)
        apply(['textarea[placeholder*="简介"]', '.ql-editor[contenteditable="true"]', '[contenteditable="true"]'], body, "简介")
        # The partition comes from the user's selection, never a fabricated category ID.
        category = str(option.get("category") or "").strip()
        if not category:
            raise BrowserPublishError("category_required", "请选择B站投稿分区")
        first_visible(page, ['.type-container .select-item-cont', '.type-container .bcc-select', '.select-item-cont:has-text("分区")']).click()
        for label in category.split("/"):
            first_visible(page, ["text=" + json.dumps(label.strip(), ensure_ascii=False)]).click()
        tags = str(option.get("tags") or "").strip()
        if not tags:
            raise BrowserPublishError("tags_required", "请填写B站投稿标签")
        tag_input = first_visible(page, ['input[placeholder*="标签"]'])
        for tag in re.split(r"[,，\s]+", tags):
            if tag:
                tag_input.fill(tag)
                tag_input.press("Enter")
        submit = lambda: first_visible(page, ['button:text-is("立即投稿")', '.submit-add:text-is("立即投稿")'])
    guard()
    progress("uploading", "正在设置封面")
    set_cover(page, platform, cover)
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        guard()
        button = submit()
        if _button_ready(button):
            break
        page.wait_for_timeout(1000)
    else:
        raise BrowserPublishError("upload_timeout", "素材上传或平台检查超时，作品尚未提交")
    receipts = []
    def capture(response):
        try:
            result = receipt_from_response(platform, response.url, response.request.method, response.json())
            if result is not None: receipts.append(result)
        except Exception:
            pass
    page.on("response", capture)
    guard()
    try:
        # Cover changes and upload completion may rerender the editor. Never
        # submit a stale or reset title/body just because it matched earlier.
        for field, expected, label in fields:
            verify_text(field, expected, label=label)
        # The service holds its session/outbound locks across this one click.
        before_submit(lambda: button.click(timeout=15000))
        deadline = time.monotonic() + 90
        while not receipts and time.monotonic() < deadline:
            page.wait_for_timeout(500)
        if not receipts:
            raise BrowserPublishError("result_unknown", "暂时无法确认是否发布成功，请先在平台检查作品状态，避免重复发布", uncertain=True)
        return receipts[-1]
    finally:
        page.remove_listener("response", capture)
        if platform == "xhs" and shadow_button is not None:
            shadow_button.close()
