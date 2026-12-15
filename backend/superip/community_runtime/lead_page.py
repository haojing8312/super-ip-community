"""Douyin actions on a leased workbench page. No separate browser or login data."""

from __future__ import annotations

import re
import time
from contextlib import contextmanager

from ..browser_extract import identity
from .lead_browser import link, site

PROFILE = '[data-e2e="user-info"],[data-e2e="user-detail"],[class*="userInfoWrap"]'
PANEL = '[data-e2e="msg-panel"],[data-e2e="message-panel"],[data-e2e="msg-dialog"],[class*="messagePanel"],[class*="MessagePanel"],[class*="chatPanel"],[class*="conversationPanel"],[role="dialog"]'
EDITOR = '[data-slate-editor="true"][contenteditable="true"],.editor-kit-container[contenteditable="true"],[contenteditable][data-placeholder*="消息"],[class*="messageEditor"] [contenteditable="true"],textarea'
VIDEO = '[data-e2e="feed-active-video"],[data-e2e="video-detail"],[data-e2e="video-detail-container"]'
BUTTON = {
    "点赞": '[data-e2e="video-player-digg"],[data-e2e="video-player-digg-v2"]',
    "收藏": '[data-e2e="video-player-collect"]',
    "分享": '[data-e2e="video-player-share"],[data-e2e="video-player-share-icon"]',
}
VERIFY = (
    '[data-e2e="error-page"],[data-e2e="header-login-container"],[class*="captcha"],[class*="verify-center"]'
)
ALERT = re.compile(
    r"验证后继续|请完成验证|操作太频繁|操作频繁|发送失败|暂时无法发送|无法发送消息|对方设置了隐私|账号异常|关注失败|今日.*上限|登录后继续"
)
SELF = """async () => {
 const r=await fetch('/aweme/v1/web/user/profile/self/?aid=6383',{credentials:'include',cache:'no-store',redirect:'error',signal:AbortSignal.timeout(7500)});
 const data=await r.json(), u=data.user||{};
 return {status_code:data.status_code,user:{uid:u.uid,nickname:u.nickname,sec_uid:u.sec_uid}};
}"""


def visible(scope, selector):
    return scope.locator(selector).filter(visible=True)


def one(nodes, reason):
    if nodes.count() != 1:
        raise ValueError(reason)
    return nodes.first


def clean(value):
    return re.sub(r"[\u200b\ufeff]", "", value).strip()


def editor_text(box):
    return clean(box.evaluate("e=>e.value??e.innerText??''"))


def active(button):
    value = (button.get_attribute("data-e2e-state") or "").lower().removeprefix("video-player-")
    if value in (
        "no-digged",
        "no-collect",
        "uncollected",
        "unliked",
        "inactive",
        "not-digged",
        "not-collected",
    ):
        return False
    if value in ("digged", "collected", "collect", "active", "liked"):
        return True
    for key in ("aria-pressed", "aria-checked"):
        state = button.get_attribute(key)
        if state in ("true", "false"):
            return state == "true"
    label = button.get_attribute("aria-label") or ""
    if re.search("已点赞|已收藏|取消点赞|取消收藏", label):
        return True
    if label in ("点赞", "收藏"):
        return False
    raise ValueError("无法确认点赞或收藏状态，未切换。")


class PageActions:
    platform = "douyin"

    def __init__(self, page, actor, check, stop):
        self.page, self.actor, self.check, self.stop = page, actor, check, stop
        self.target = ""
        self.page.set_default_timeout(4500)

    def guard(self, verify=False):
        self.check()
        if self.stop.is_set():
            raise ValueError("已停止本批次。")
        if self.page.url.rstrip("/").split("?", 1)[0].rstrip("/") != self.target:
            raise ValueError("页面目标变化，已停止，请核对账号和作品。")
        if (
            visible(self.page, VERIFY).count()
            or visible(self.page, '[role="alert"],[class*="toast"],[role="dialog"]')
            .filter(has_text=ALERT)
            .count()
        ):
            raise ValueError("平台需要登录、验证或限制了本次操作。请在官方页面核对。")
        if verify:
            who = self.page.evaluate(SELF)
            verified = identity("douyin", "/aweme/v1/web/user/profile/self/", who)
            if not verified or not verified["verified"] or verified["identity_hash"] != self.actor:
                raise ValueError("抖音账号与本批确认的账号不一致，请重新连接。")
            if who["user"].get("sec_uid") == self.target.rsplit("/", 1)[-1]:
                raise ValueError("不能对自己执行触达。")
            self.guard()

    def wait(self, fn, message, seconds=10):
        deadline = time.monotonic() + seconds
        while True:
            self.guard()
            value = fn()
            if value:
                return value
            if time.monotonic() >= deadline:
                raise ValueError(message)
            self.stop.wait(0.25)

    def visit(self, row):
        self.target = link(row["url"], "video" if row["channel"] == "互动" else "user")
        if not self.target:
            raise ValueError("缺少准确的目标链接。")
        self.check()
        if self.stop.is_set():
            raise ValueError("已停止。")
        self.page.goto(self.target, wait_until="domcontentloaded", timeout=18000)
        self.guard(True)

    def profile_button(self, channel):
        selector = (
            '[data-e2e="user-info-follow-btn"]' if channel == "关注" else '[data-e2e="user-info-chat-btn"]'
        )
        nodes = visible(self.page, selector)
        if not nodes.count():
            area = visible(self.page, PROFILE)
            pattern = (
                r"^(\+?\s*关注|已关注|互相关注|相互关注|回关)$"
                if channel == "关注"
                else r"^(私信|发私信|发消息|发送消息|聊一聊)$"
            )
            nodes = visible(
                area, 'button,[role="button"],[data-e2e="follow-btn"],[data-e2e="chat-button"]'
            ).filter(has_text=re.compile(pattern))
        return nodes

    def follow(self, preview, before):
        btn = self.wait(
            lambda: self.profile_button("关注").count()
            and one(self.profile_button("关注"), "存在多个关注按钮。"),
            "未找到主页关注按钮。",
        )

        def state():
            return re.sub(r"\s", "", btn.inner_text())

        followed = {"已关注", "相互关注", "互相关注"}
        if state() in followed:
            return "已关注"
        if state() not in {"关注", "+关注", "回关"}:
            raise ValueError("未识别关注状态。")
        if preview:
            return "可以关注"
        self.guard(True)
        if state() in followed:
            return "已关注"
        if state() not in {"关注", "+关注", "回关"}:
            raise ValueError("关注按钮状态已改变。")
        before()
        btn.click(timeout=3500)
        self.wait(lambda: state() in followed, "未确认关注结果。")
        return "关注成功"

    def chat(self, row, preview, before):
        if visible(self.page, PANEL).filter(has=visible(self.page, EDITOR)).count():
            raise ValueError("已有聊天窗口，请先核对并关闭。")
        btn = self.wait(
            lambda: self.profile_button("私信").count()
            and one(self.profile_button("私信"), "存在多个私信入口。"),
            "未找到主页私信入口。",
        )
        btn.click()
        dialogs = visible(self.page, PANEL).filter(has=visible(self.page, EDITOR))
        self.wait(lambda: dialogs.count(), "未打开聊天窗口。", 18)
        panel = one(dialogs, "无法确定聊天窗口。")
        box = one(visible(panel, EDITOR), "无法确定聊天输入框。")

        def recipient():
            header = visible(
                panel,
                'header,[data-e2e="chat-header"],[class*="chatHeader"],[class*="conversationHeader"],[data-e2e="chat-title"]',
            )
            links = header.locator('a[href*="/user/"]').evaluate_all("nodes=>nodes.map(n=>n.href)")
            if links:
                if set(link(url, "user", self.platform) for url in links) != {self.target}:
                    raise ValueError("会话对象与目标主页不一致。")
            elif (
                self.platform == "xhs"
                or not row["name"]
                or row["name"] == "匿名"
                or not any(clean(label) == row["name"] for label in header.all_inner_texts())
            ):
                raise ValueError("无法核对聊天对象，已停止。")

        recipient()
        if editor_text(box):
            raise ValueError("输入框有未发送草稿，已保留。")
        if preview:
            return "会话已核对"
        text = row["text"].strip()
        self.guard(True)
        recipient()
        box.click()
        if not box.evaluate(
            "el=>el===document.activeElement||el.contains(document.activeElement)"
        ) or editor_text(box):
            raise ValueError("未能确认空白输入框。")
        self.page.keyboard.insert_text(text)
        self.wait(lambda: editor_text(box) == text, "草稿内容不一致，未发送。", 4)

        def count():
            return panel.evaluate(
                """(el,text)=>Array.from(el.querySelectorAll('div,span,p,[data-e2e="message-item"]')).filter(n=>
            n.getClientRects().length && !n.closest('textarea,[contenteditable]') && !n.querySelector('textarea,[contenteditable]') &&
            (n.innerText||'').trim()===text && !Array.from(n.children).some(c=>c.innerText?.trim()===text)).length""",
                text,
            )

        send = visible(
            panel,
            '[data-e2e="msg-send"],[data-e2e="message-send"],button[class*="send-btn"],[class*="e2e-send-msg-btn"]',
        )
        if not send.count():
            send = panel.get_by_role("button", name="发送", exact=True)
        self.guard(True)
        recipient()
        if editor_text(box) != text or send.count() > 1:
            raise ValueError("发送前会话状态变化，未发送。")
        original = count()
        before()
        if send.count():
            send.first.click(timeout=3500)
        else:
            box.press("Enter")
        self.wait(lambda: not editor_text(box) and count() > original, "无法确认发送结果，请检查平台会话。")
        self.stop.wait(0.6)
        self.guard()
        if panel.get_by_text(re.compile("发送失败|拒收|无法发送|不能发送|对方设置了隐私")).count():
            raise ValueError("平台未确认发送。")
        return "会话已显示消息"

    def video(self, channel, preview, before, dwell):
        def scope():
            target = visible(self.page, '[data-e2e="feed-active-video"]')
            if not target.count():
                target = visible(self.page, VIDEO)
            if not target.count():
                return None
            container = one(target, "当前作品不唯一。")
            identifier = container.get_attribute("data-aweme-id") or container.get_attribute("data-video-id")
            if identifier and identifier != self.target.rsplit("/", 1)[-1]:
                raise ValueError("作品发生切换，已停止。")
            return container

        video = self.wait(scope, "未找到作品。")
        if channel == "浏览":
            self.wait(lambda: visible(video, "video").count(), "未找到视频。")
            if self.stop.wait(dwell):
                raise ValueError("已停止浏览。")
            self.guard()
            if scope() is None:
                raise ValueError("未能确认当前作品。")
            return "已浏览"
        button = one(visible(video, BUTTON[channel]), "未定位唯一的互动按钮。")
        if channel != "分享" and active(button):
            return "已" + channel
        if preview:
            return "可以" + channel
        self.guard(True)
        if scope() is None:
            raise ValueError("原作品已切换。")
        if channel == "分享":
            button.click(timeout=3500)
            copy = self.page.get_by_text(re.compile(r"^复制(分享)?链接$")).filter(visible=True)
            self.wait(lambda: copy.count(), "未找到复制链接入口。")
            self.guard()
            one(copy, "无法确定复制入口。")
            before()
            copy.first.click(timeout=3500)
            self.wait(
                lambda: self.page.get_by_text(re.compile("复制成功|链接已复制|已复制链接"))
                .filter(visible=True)
                .count(),
                "未确认链接复制结果。",
                4,
            )
            return "已复制分享链接"
        if active(button):
            return "已" + channel
        before()
        button.click(timeout=3500)
        self.wait(lambda: active(button), "未确认互动结果。")
        return channel + "成功"

    def perform(self, row, channel, preview, before, dwell):
        self.guard()
        if channel == "私信":
            return self.chat(row, preview, before)
        if channel == "关注":
            return self.follow(preview, before)
        return self.video(channel, preview, before, dwell)


@contextmanager
def session(desk, user, run):
    sessions = desk.browser.sessions
    profile = sessions.profiles.get(user, run["profile"])
    if profile["platform"] != site(run.get("config", {})):
        raise ValueError("请选择本批指定的平台账号。")
    with sessions.page(user, profile, operation="acquisition", stop=desk.stop) as (_, page, check):
        adapter = PageActions
        if profile["platform"] == "xhs":
            from .lead_xhs import NoteActions

            adapter = NoteActions
        yield adapter(page, run["identity"], check, desk.stop)
