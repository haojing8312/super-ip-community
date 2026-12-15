"""Offline browser verification. No platform traffic, accounts or private fixtures."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from superip.browser_extract import DOM_SCRIPT
from superip.community_runtime.lead_browser import comment_script
from superip.community_runtime import lead_publish, lead_actions
from superip.community_runtime.lead_xhs import NoteActions

NOTE = "https://www.xiaohongshu.com/explore/abc123"
PERSON = "https://www.xiaohongshu.com/user/profile/visitor"
SIGN = sha256(b"owner").hexdigest()
PAGE = """<main class="note-container" data-note-id="abc123">
<div class="author-wrapper"><a href="/user/profile/visitor">小林</a></div>
<div class="comment-item" id="comment-123"><div class="author"><a href="/user/profile/guest">小米</a></div>
<div class="content"><span class="note-text">求价</span></div><div class="date">昨天<span>上海</span></div></div>
<div class="engage-bar"><textarea id="content-textarea"></textarea>
<button onclick="const el=document.createElement('div');el.className='comment-item';const msg=document.createElement('div');msg.className='content';msg.textContent=document.querySelector('textarea').value;el.append(msg);this.parentElement.append(el);document.querySelector('textarea').value=''">发送</button>
<button aria-label="点赞" aria-pressed="false" onclick="this.setAttribute('aria-pressed','true')">点赞</button>
<button aria-label="收藏" aria-pressed="false" onclick="this.setAttribute('aria-pressed','true')">收藏</button>
<button aria-label="分享" onclick="this.nextElementSibling.hidden=false">分享</button>
<button hidden onclick="this.textContent='已复制链接'">复制链接</button></div></main>"""
PROFILE = """<div class="user-info">
<button onclick="this.textContent='已关注'">关注</button>
<button onclick="document.querySelector('section').hidden=false">私信</button></div>
<div class="feeds-container"><div class="note-item"><a class="cover" href="/explore/abc123">笔记</a></div></div>
<section hidden role="dialog"><header><a href="/user/profile/visitor">小林</a></header>
<textarea></textarea><button onclick="const msg=document.createElement('p');msg.textContent=document.querySelector('textarea').value;this.parentElement.append(msg);document.querySelector('textarea').value=''">发送</button></section>"""
EDITOR = """<input placeholder="填写标题"><div contenteditable="true" class="tiptap"></div>
<div class="image-list"><img width="40" height="40" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="></div>
<button onclick="fetch('https://edith.xiaohongshu.com/web_api/sns/v2/note',{method:'POST'})">发布</button>"""


def reject(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("expected refusal")


def check(browser):
    context = browser.new_context(offline=True, service_workers="block")
    page = context.new_page()
    receipts = []
    who = {"success": True, "data": {"user_id": "owner", "guest": False}}

    def route(r):
        url = r.request.url
        if url == "https://www.xiaohongshu.com/api/sns/web/v2/user/me":
            return r.fulfill(json=who)
        if url == "https://edith.xiaohongshu.com/web_api/sns/v2/note":
            receipts.append(url)
            return r.fulfill(
                headers={"Access-Control-Allow-Origin": "*"},
                json={"code": 0, "success": True, "data": {"id": "abcdef1234567890abcdef12"}},
            )
        html = {
            NOTE: PAGE,
            PERSON: PROFILE,
            "https://creator.xiaohongshu.com/publish/publish?target=image": EDITOR,
        }.get(url)
        if html:
            return r.fulfill(content_type="text/html; charset=utf-8", body=html)
        r.abort()

    context.route("**/*", route)
    page.goto(NOTE)
    comments = json.loads(page.evaluate(comment_script(DOM_SCRIPT, NOTE)))["lead_comments"]
    assert (
        len(comments) == 1
        and comments[0]["text"] == "求价"
        and comments[0]["comment_id"] == "123"
        and comments[0]["region"] == "上海"
    ), comments
    assert not json.loads(page.evaluate(comment_script(DOM_SCRIPT, NOTE + "2"))).get("lead_comments")
    client = NoteActions(page, SIGN, lambda: None, threading.Event())
    writes = []

    def before():
        writes.append(1)

    for channel in ["私信", "关注", "评论", "首作评论", "首作点赞", "首作收藏", "互动"]:
        row = dict(
            channel=channel, url=NOTE if channel in ("评论", "互动") else PERSON, name="小林", text="欢迎咨询"
        )
        client.visit(row)
        for part in ["浏览", "点赞", "收藏", "分享"] if channel == "互动" else [channel]:
            n = len(writes)
            client.perform(row, part, True, before, 0)
            assert len(writes) == n
            if part == "私信":
                page.locator("textarea").fill("保留草稿")
                reject(lambda: client.perform(row, part, False, before, 0))
                assert page.locator("textarea").input_value() == "保留草稿"
                client.visit(row)
            client.perform(row, part, False, before, 0)
            assert len(writes) == n + (part != "浏览"), part
    who["data"]["user_id"] = "changed"
    reject(lambda: client.visit(row))
    assert len(writes) == 9
    print("XHS note, comment, recipient, first note, reactions, preview and identity passed", flush=True)

    @contextmanager
    def session(*args, **kwargs):
        yield context, page, lambda: None

    docs = {}
    profiles = SimpleNamespace(get=lambda *a: dict(platform="xhs"), identity_hash=lambda *a: SIGN)
    sessions = SimpleNamespace(page=session, visible=lambda _: False, profiles=profiles)
    desk = SimpleNamespace(
        browser=SimpleNamespace(sessions=sessions),
        closing=threading.Event(),
        get=lambda *args: docs.get(args[1]),
        put=lambda *args: docs.update({args[1]: args[2]}),
    )
    item = SimpleNamespace(
        platform="xhs",
        id="user",
        account_tag=lead_actions.tag("user", SIGN),
        request="example",
        op="publish_open",
        verified=False,
        title="演示笔记",
        text="模拟内容",
    )

    def action():
        return lead_publish.operate(desk, "local", item)

    with (
        patch.object(lead_publish, "select"),
        patch.object(lead_publish.platform, "read_identity", return_value={"uid": "owner"}),
    ):
        action()
        page.wait_for_load_state("load")
        item.op = "publish_fill"
        action()
        item.op = "publish_submit"
        reject(action)
        item.verified = True
        page.locator("input").fill("变化的标题")
        try:
            action()
        except (ValueError, lead_publish.platform.BrowserPublishError):
            pass
        assert not receipts
        page.locator("input").fill(item.title)
        action()
        reject(action)
        assert len(receipts) == 1 and docs["publish"]["phase"] == "submitted"
    print("XHS photo post: separate approval, title mutation, receipt and replay passed")
    context.close()


if __name__ == "__main__":
    root = Path(os.environ["TEMP"]).resolve()
    assert root.drive.upper() == "E:"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.getenv("SIP_QA_BROWSER"),
            headless=True,
            args=[
                "--disable-background-networking",
                "--disable-component-update",
                "--disk-cache-dir=" + str(root / "xhs-cache"),
            ],
        )
        try:
            check(browser)
        finally:
            browser.close()
