"""User-triggered Douyin creator steps. Never submit on upload or on a timer."""

import hashlib
import time
from urllib.parse import urlsplit

from .. import browser_publish_platforms as platform
from .lead_actions import actor, clock, stamp, tag
from .lead_browser import select
from .lead_page import one, visible

TITLE = 'input[placeholder*="作品标题"],input[placeholder*="填写标题"]'
BODY = '[contenteditable="true"][data-slate-editor="true"],.zone-container[contenteditable="true"],.zone-container [contenteditable="true"]'


def note_editor(page):
    parsed = urlsplit(page.url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "creator.xiaohongshu.com"
        or not parsed.path.startswith("/publish/")
    ):
        raise ValueError("请在小红书创作中心上传图片。")
    title = one(visible(page, 'input[placeholder*="标题"]'), "请核对笔记标题。")
    body = one(visible(page, ".tiptap[contenteditable=true],#post-textarea"), "请核对笔记正文。")
    button = (
        platform.XhsPublishButton(page)
        if page.locator("xhs-publish-btn").count()
        else one(
            page.get_by_role("button", name="发布", exact=True).filter(visible=True), "请核对笔记发布按钮。"
        )
    )
    images = page.evaluate("""()=>{
      if(document.querySelector('.uploading,.upload-failed,.upload-error'))return null;
      const imgs=[...document.querySelectorAll('.img-preview img,.image-list img,.upload-list img,.image-item img')].filter(i=>i.getClientRects().length);
      if(!imgs.length||imgs.some(i=>!i.complete||!i.naturalWidth))return null;
      return [performance.timeOrigin,imgs.map(i=>[i.currentSrc,i.naturalWidth,i.naturalHeight])];
    }""")
    if not images:
        raise ValueError("未能核对已上传图片，请在创作中心检查。")
    return title, body, button, stamp(images)


def editor(page, channel="douyin"):
    if channel == "xhs":
        return note_editor(page)
    parsed = urlsplit(page.url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "creator.douyin.com"
        or not parsed.path.startswith("/creator-micro/content/")
    ):
        raise ValueError("请先在抖音创作者中心完成上传，再返回工作台。")
    title = one(visible(page, TITLE), "未找到唯一的作品标题栏，请等待解析完成。")
    description = one(visible(page, BODY), "未找到唯一的作品简介栏。")
    button = one(
        page.get_by_role("button", name="发布", exact=True).filter(visible=True), "请核对当前作品编辑页。"
    )
    video = page.evaluate("""()=>{
      const files=Array.from(document.querySelectorAll('input[type=file]')).flatMap(e=>Array.from(e.files||[])).filter(f=>f.type.startsWith('video/'));
      const players=Array.from(document.querySelectorAll('video')).filter(v=>v.currentSrc && v.readyState>0 && v.duration>0 && Number.isFinite(v.duration));
      if(files.length>1||players.length>1||(!files.length&&!players.length))return null;
      return [performance.timeOrigin,files.map(f=>[f.name,f.size,f.lastModified]),players.map(v=>[v.currentSrc,v.duration])];
    }""")
    if (
        not video
        or not button.is_enabled()
        or page.get_by_text("上传失败", exact=True).filter(visible=True).count()
    ):
        raise ValueError("当前视频未就绪，请核对上传进度和平台检查。")
    return title, description, button, stamp(video)


def check_account(page, expected, channel="douyin"):
    user = platform.read_identity(page, channel)
    if not user or hashlib.sha256(str(user["uid"]).encode()).hexdigest() != expected:
        raise ValueError("请在创作者中心登录与所选平台账号一致的账号。")


def submit(page, guard, channel="douyin"):
    title, description, button, version = editor(page, channel)
    receipts = []

    def on_response(response):
        try:
            if response.request.method != "POST" or urlsplit(response.url).hostname not in (
                {"edith.xiaohongshu.com", "creator.xiaohongshu.com"}
                if channel == "xhs"
                else {"creator.douyin.com"}
            ):
                return
            result = platform.receipt_from_response(
                channel, response.url, response.request.method, response.json()
            )
            if result:
                receipts.append(result)
        except Exception:
            return

    page.on("response", on_response)
    try:
        guard(title, description, version)
        button.click(timeout=4000)
        deadline = time.monotonic() + 18
        while not receipts and time.monotonic() < deadline:
            page.wait_for_timeout(250)
        return receipts[-1] if receipts else {}
    finally:
        page.remove_listener("response", on_response)


def operate(desk, user, a):
    if not a.id or not a.request:
        raise ValueError("请选择账号。")
    channel = getattr(a, "platform", "douyin")
    select(desk.browser, user, a.id, channel)
    expected = actor(desk, user, a.id)
    if not expected or tag(a.id, expected) != a.account_tag:
        raise ValueError("请先连接并核对发布账号。")
    sessions = desk.browser.sessions
    profile = sessions.profiles.get(user, a.id)
    if profile["platform"] != channel:
        raise ValueError("请选择对应平台的账号。")
    opening = a.op == "publish_open"
    if not opening and (not a.title or len(a.title) > (20 if channel == "xhs" else 60) or not a.text):
        raise ValueError("请填写作品标题及简介。")
    if a.op == "publish_submit" and not a.verified:
        raise ValueError("请单独确认发布作品。")
    with sessions.page(user, profile, operation="lead_publish", visible=opening, stop=desk.closing) as (
        _,
        page,
        lease,
    ):
        page.set_default_timeout(4500)
        if opening and channel == "xhs":
            if urlsplit(page.url).hostname != "creator.xiaohongshu.com" or not urlsplit(
                page.url
            ).path.startswith("/publish/"):
                platform.open_creator(page, "https://creator.xiaohongshu.com/publish/publish?target=image")
            return {"message": "请切到上传图文，选好图片并检查顺序，再返回填写。"}
        if opening:
            if urlsplit(page.url).hostname != "creator.douyin.com" or not urlsplit(page.url).path.startswith(
                "/creator-micro/content/"
            ):
                platform.open_creator(page, platform.PLATFORMS["douyin"]["url"])
            return {"message": "请在官方页面上传并核对作品，上传完成后返回工作台。"}
        lease()
        check_account(page, expected, channel)
        staged = desk.get(user, "publish", a.id, True)

        def validate(title, description, version):
            lease()
            if desk.closing.is_set() or sessions.visible(a.id):
                raise ValueError("请先返回工作台。")
            if (
                not staged
                or staged["phase"] != "prepared"
                or staged["version"] != version
                or staged["proof"] != stamp(expected, a.title, a.text, version)
            ):
                raise ValueError("作品、账号或文案与填写时不符，请重新核对。")
            platform.verify_text(title, a.title, label="标题")
            platform.verify_text(description, a.text, label="简介")
            check_account(page, expected, channel)
            lease()
            if editor(page, channel)[3] != version:
                raise ValueError("作品已更换。")
            staged.update(phase="pending", updated_at=clock())
            desk.put(user, "publish", staged)

        if a.op == "publish_fill":
            title, description, _, version = editor(page, channel)
            if (
                staged
                and staged.get("version") == version
                and staged.get("phase") in ("pending", "submitted")
            ):
                raise ValueError("这份作品已提交或提交结果待核对，请勿重复操作。")
            platform.fill_text(title, a.title, label="标题")
            platform.fill_text(description, a.text, label="简介")
            lease()
            if editor(page, channel)[3] != version:
                raise ValueError("作品已变化，请重新核对。")
            desk.put(
                user,
                "publish",
                dict(
                    id=a.id,
                    phase="prepared",
                    version=version,
                    proof=stamp(expected, a.title, a.text, version),
                ),
            )
            return {"message": "已填写并核对标题和简介，尚未提交。可重新打开官方页面检查。"}
        result = submit(page, validate, channel)
        if result.get("status") == "failed":
            staged.update(phase="failed")
            desk.put(user, "publish", staged)
            raise ValueError("平台未接受作品，请在原页面核对原因。")
        if result.get("status") != "processing" or not result.get("work_id"):
            raise ValueError("提交结果待核对，请在创作者中心查看，切勿重复发布。")
        staged.update(phase="submitted", work_id=result["work_id"])
        desk.put(user, "publish", staged)
        return {"message": "平台已受理，作品编号 " + str(result["work_id"]) + "，请等待审核。"}
