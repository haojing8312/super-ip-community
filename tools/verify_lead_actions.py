"""Simulated WebView UI, fresh offline Chromium profile; no messages leave the fixture."""

from pathlib import Path
from hashlib import sha256
import os
import tempfile
import threading
from types import SimpleNamespace
from contextlib import contextmanager
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from superip.community_runtime.lead_page import PageActions
from superip.community_runtime import lead_publish, lead_actions

PROFILE = "https://www.douyin.com/user/fictional"
VIDEO = "https://www.douyin.com/video/1234567"
HTML = """<!doctype html><meta charset="utf-8">
<button data-e2e="user-info-follow-btn" onclick="this.textContent='已关注'">关注</button>
<button data-e2e="user-info-chat-btn" onclick="document.querySelector('section').hidden=false">私信</button>
<section data-e2e="msg-panel" hidden><header><a href="/user/fictional">小苗</a></header>
<div id="inputbox" contenteditable="true" data-slate-editor="true"></div>
<button data-e2e="msg-send" onclick="const el=document.createElement('p');el.textContent=inputbox.innerText;this.parentElement.append(el);inputbox.textContent=''">发送</button></section>
<main data-e2e="video-detail" data-video-id="1234567"><video controls></video>
<button data-e2e="video-player-digg" data-e2e-state="no-digged" onclick="this.dataset.e2eState='digged'">点赞</button>
<button data-e2e="video-player-collect" aria-pressed="false" onclick="this.setAttribute('aria-pressed','true')">收藏</button>
<button data-e2e="video-player-share" onclick="this.nextElementSibling.hidden=false">分享</button>
<button hidden onclick="this.textContent='已复制链接'">复制链接</button></main>"""


def check_creator(browser):
    context = browser.new_context(offline=True, service_workers="block")
    page = context.new_page()
    count = []

    def route(r):
        if r.request.url == "https://creator.douyin.com/creator-micro/content/upload":
            return r.fulfill(
                status=200,
                content_type="text/html; charset=utf-8",
                body="""
            <input type="file"><input placeholder="添加作品标题">
            <div contenteditable="true" data-slate-editor="true"></div>
            <button onclick="fetch('/web/api/media/aweme/create/',{method:'POST'})">发布</button>""",
            )
        if r.request.url == "https://creator.douyin.com/web/api/media/aweme/create/":
            count.append(1)
            return r.fulfill(status=200, json={"status_code": 0, "data": {"aweme_id": "20261214"}})
        r.abort()

    context.route("**/*", route)

    @contextmanager
    def session(*args, **kwargs):
        yield context, page, lambda: None

    docs = {}
    profiles = SimpleNamespace(get=lambda *a: dict(platform="douyin"), identity_hash=lambda *a: signature)
    sessions = SimpleNamespace(page=session, visible=lambda _: False, profiles=profiles)
    desk = SimpleNamespace(
        browser=SimpleNamespace(sessions=sessions),
        closing=threading.Event(),
        get=lambda *args: docs.get(args[1]),
        put=lambda *args: docs.update({args[1]: args[2]}),
    )
    signature = sha256(b"1234").hexdigest()
    item = SimpleNamespace(
        id="account",
        account_tag=lead_actions.tag("account", signature),
        request="demo",
        op="publish_open",
        verified=False,
        title="隔离作品",
        text="本机编辑器测试",
    )

    def action():
        return lead_publish.operate(desk, "local", item)

    def reject():
        try:
            action()
        except ValueError:
            return
        raise AssertionError("unsafe submission")

    with (
        patch.object(lead_publish, "select"),
        patch.object(lead_publish.platform, "read_identity", return_value={"uid": "1234"}),
    ):
        action()
        item.op = "publish_fill"
        reject()

        def file(name):
            page.locator("input[type=file]").set_input_files(
                {"name": name, "mimeType": "video/mp4", "buffer": b"fixture"}
            )

        file("sample.mp4")
        action()
        assert not count
        item.op = "publish_submit"
        reject()
        item.verified = True
        file("changed.mp4")
        reject()
        assert not count
        item.op = "publish_fill"
        action()
        item.op = "publish_submit"
        assert "20261214" in action()["message"]
        reject()
        assert len(count) == 1
    context.close()
    print(
        "Offline creator: open, fill, changed video, separate confirmation, receipt and duplicate checks passed."
    )


def check(browser):
    context = browser.new_context(offline=True, service_workers="block")

    def route(r):
        url = r.request.url
        if url in (PROFILE, VIDEO):
            return r.fulfill(status=200, content_type="text/html; charset=utf-8", body=HTML)
        if url.startswith("https://www.douyin.com/aweme/v1/web/user/profile/self/"):
            return r.fulfill(
                status=200, json={"status_code": 0, "user": {"uid": "1234", "nickname": "测试账号"}}
            )
        r.abort()

    context.route("**/*", route)
    page = context.new_page()
    client = PageActions(page, sha256(b"1234").hexdigest(), lambda: None, threading.Event())
    writes = []
    dm = {"url": PROFILE, "name": "小苗", "channel": "私信", "text": "测试文字，不会对外发送"}
    video = {"url": VIDEO, "channel": "互动"}

    def block(action):
        try:
            action()
        except ValueError:
            return
        raise AssertionError("expected refusal")

    def perform(row, part, preview=False):
        return client.perform(row, part, preview, lambda: writes.append(part), 1)

    client.visit(dm)
    perform(dm, "私信", True)
    assert not writes and page.locator("#inputbox").inner_text() == ""
    client.visit(dm)
    page.locator("#inputbox").evaluate("el=>el.textContent='原草稿'")
    block(lambda: perform(dm, "私信"))
    assert page.locator("#inputbox").inner_text() == "原草稿"
    client.visit(dm)
    page.locator("header a").evaluate("el=>el.href='/user/different'")
    block(lambda: perform(dm, "私信"))
    client.visit(dm)
    page.locator("header").evaluate(
        """el=>{el.textContent="另一位";el.parentElement.insertAdjacentHTML("beforeend","<p>小苗</p>")}"""
    )
    block(lambda: perform(dm, "私信"))
    client.visit(dm)
    page.evaluate("document.body.insertAdjacentHTML('beforeend','<div class=captcha>验证</div>')")
    block(lambda: perform(dm, "关注"))
    assert not writes
    client.visit(dm)
    perform(dm, "私信")
    assert page.locator("section p").inner_text() == dm["text"]
    client.visit(dm)
    perform(dm, "关注")
    perform(dm, "关注")
    client.visit(video)
    for kind in ["浏览", "点赞", "收藏", "点赞", "收藏", "分享"]:
        perform(video, kind)
    assert writes == ["私信", "关注", "点赞", "收藏", "分享"], writes
    client.actor = "different"
    block(lambda: client.visit(dm))
    context.close()
    print(
        "Offline browser: preview, drafts, recipient, identity, verification, send, follow, view, like, save, share and idempotency passed."
    )


if __name__ == "__main__":
    base = Path(os.environ["TEMP"]).resolve()
    assert base.drive.upper() == "E:"
    with tempfile.TemporaryDirectory(dir=base) as folder, sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.getenv("SIP_QA_BROWSER"),
            headless=True,
            args=[
                "--disable-background-networking",
                "--disable-component-update",
                "--disk-cache-dir=" + folder,
            ],
        )
        try:
            check(browser)
            check_creator(browser)
        finally:
            browser.close()
