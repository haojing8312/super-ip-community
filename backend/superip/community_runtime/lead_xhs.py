"""Xiaohongshu page operations under the existing account lease."""

import re
from ..browser_extract import identity
from .lead_browser import link
from .lead_page import PageActions, visible, one, active, editor_text

SELF = """async () => {
 const response=await fetch('/api/sns/web/v2/user/me',{credentials:'include',cache:'no-store',redirect:'error',signal:AbortSignal.timeout(7500)});
 const {success,data}=await response.json();
 return {success,data:{user_id:data?.user_id,guest:data?.guest}};
}"""
NOTE = ".note-container,#noteContainer,[data-testid=note-detail]"
BUTTON = {
    "点赞": '.engage-bar .like-wrapper,button[aria-label="点赞"],button[aria-label="取消点赞"]',
    "收藏": '.engage-bar .collect-wrapper,button[aria-label="收藏"],button[aria-label="取消收藏"]',
    "分享": '.engage-bar .share-wrapper,button[aria-label="分享"]',
}


class NoteActions(PageActions):
    platform = "xhs"
    author = ""

    def guard(self, verify=False):
        super().guard(False)
        if verify:
            who = self.page.evaluate(SELF)
            actual = identity("xiaohongshu", "/api/sns/web/v2/user/me", who)
            if not actual["verified"] or actual["identity_hash"] != self.actor:
                raise ValueError("小红书账号发生变化，请重新连接。")
            if self.target.endswith("/user/profile/" + str(who["data"]["user_id"])):
                raise ValueError("不能对自己执行触达。")
            super().guard(False)

    def visit(self, row):
        kind = "video" if row["channel"] in ("互动", "评论") else "user"
        self.author = ""
        self.navigate(link(row["url"], kind, "xhs"))
        if row["channel"].startswith("首作"):
            self.author = self.target
            cards = visible(
                self.page,
                '.feeds-container .note-item a.cover,.feeds-container a[href*="/explore/"],.note-item a.cover',
            )
            self.wait(lambda: cards.count(), "未找到主页首篇公开笔记。")
            self.navigate(link(cards.first.evaluate("a=>a.href"), platform="xhs"))
            self.note()

    def navigate(self, url):
        if not url:
            raise ValueError("未找到准确的小红书链接。")
        self.target = url
        self.check()
        if self.stop.is_set():
            raise ValueError("已停止。")
        self.page.goto(url, wait_until="domcontentloaded", timeout=18000)
        self.guard(True)

    def profile_button(self, channel):
        region = visible(self.page, ".user-info,.user-page-header,[data-testid=user-info]")
        labels = (
            "^(关注|已关注|互相关注|相互关注|回关|[+]关注)$"
            if channel == "关注"
            else "^(私信|发消息|发私信)$"
        )
        return visible(region, "button,[role=button],.follow-btn,.chat-btn").filter(
            has_text=re.compile(labels)
        )

    def note(self):
        self.guard()
        roots = visible(self.page, NOTE)
        note = one(roots, "未能唯一核对笔记。")
        identifier = note.get_attribute("data-note-id")
        if identifier and identifier != self.target.rsplit("/", 1)[-1]:
            raise ValueError("笔记已变化。")
        if self.author:
            authors = visible(
                note, '.author-wrapper a[href*="/user/profile/"],.note-author a[href*="/user/profile/"]'
            ).evaluate_all("ns=>ns.map(n=>n.href)")
            if {link(a, "user", "xhs") for a in authors} != {self.author}:
                raise ValueError("首篇笔记作者与待办不符。")
        return note

    def comment(self, row, preview, before):
        note = self.note()
        box = one(
            visible(note, ".engage-bar [contenteditable=true],.comment-input textarea,#content-textarea"),
            "未找到唯一的评论输入框。",
        )
        if editor_text(box) or not row["text"]:
            raise ValueError("请先核对现有草稿和待发评论。")
        if preview:
            return "已找到评论框，未填写"
        self.guard(True)
        self.note()
        box.fill(row["text"])
        send = one(
            note.get_by_role("button", name="发送", exact=True).filter(visible=True), "未找到唯一的发送按钮。"
        )

        def count():
            return (
                visible(note, ".comment-item .content")
                .filter(has_text=re.compile("^" + re.escape(row["text"]) + "$"))
                .count()
            )

        original = count()
        self.guard(True)
        self.note()
        if editor_text(box) != row["text"]:
            raise ValueError("评论草稿已变化。")
        before()
        send.click(timeout=3500)
        self.wait(lambda: not editor_text(box) and count() > original, "未确认评论结果。")
        return "页面已显示评论"

    def perform(self, row, channel, preview, before, dwell):
        if channel in ("私信", "关注"):
            return super().perform(row, channel, preview, before, dwell)
        channel = channel.removeprefix("首作")
        if channel == "评论":
            return self.comment(row, preview, before)
        note = self.note()
        if channel == "浏览":
            if self.stop.wait(dwell):
                raise ValueError("已停止浏览。")
            self.note()
            return "已浏览"
        button = one(visible(note, BUTTON[channel]), "无法唯一确认互动按钮。")
        if channel != "分享" and active(button):
            return "已" + channel
        if preview:
            return "可以" + channel
        self.guard(True)
        self.note()
        if channel == "分享":
            button.click()
            copy = one(
                self.page.get_by_text("复制链接", exact=True).filter(visible=True), "无法核对复制入口。"
            )
            self.guard(True)
            before()
            copy.click()
            self.wait(
                lambda: self.page.get_by_text(re.compile("复制成功|已复制链接")).filter(visible=True).count(),
                "未确认复制。",
            )
            return "已复制链接"
        if active(button):
            return "已" + channel
        before()
        button.click(timeout=3500)
        self.wait(lambda: active(button), "未确认互动。")
        return channel + "成功"
