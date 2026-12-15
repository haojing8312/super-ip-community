"""Use the workbench's WebView2 lease, account guard and read queue."""

from __future__ import annotations
import json
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4

from ..browser_service import BrowserRead, platform_url

# Only read a comment after the platform has rendered it on the selected work.
COMMENT_JS = r"""
const root=document.querySelector('[data-e2e="comment-list"],[data-e2e="comment-list-container"]') || document;
const rowSelector='[data-e2e="comment-item"],[data-e2e="comment-level-1"],[data-e2e="comment-level-2"],.comment-item,[class*="CommentItem_"]';
const rows=[...root.querySelectorAll(rowSelector)];
if(!rows.length && !window.__sipOpenedComments) {
 const button=document.querySelector('[data-e2e="feed-comment-icon"],[data-e2e="video-comment"]');
 if(button && !root.querySelector('[data-e2e="comment-input"]')){window.__sipOpenedComments=true;button.click();}
}
const val=n=>(n?.innerText || n?.textContent || '').trim();
result.lead_comments=rows.filter(r=>r.getClientRects().length).slice(0,120).map(row=>{
 const own=sel=>[...row.querySelectorAll(sel)].find(n=>n.closest(rowSelector)===row);
 const author=own('.comment-item-info-wrap a[href*="/user/"]')||own('a[href*="/user/"]');
 const nickname=val(own('[data-e2e="comment-username"]'))||val(author);
 const content=own('[data-e2e="comment-content"],[data-e2e="comment-text"],[class*="comment-content"],[class*="commentContent"],[class*="CommentText"]');
 const stamp=val(own('[data-e2e="comment-time"],[class*="comment-time"]'));
 let text=val(content);
 if(!text && nickname){
   const nodes=document.createTreeWalker(row,NodeFilter.SHOW_TEXT), fragments=[];
   while(nodes.nextNode()){
     const el=nodes.currentNode.parentElement;
     if(el.closest(rowSelector)!==row||el.closest('a,button,script,style,svg,.comment-item-info-wrap,.comment-item-avatar,[data-e2e="comment-time"]'))continue;
     const piece=nodes.currentNode.textContent.trim();
     if(/^(?:刚刚|昨天|前天|\d+\s*(?:分钟|天|小时|秒)前|\d{1,4}[-/]\d{1,2})/.test(piece))break;
     if(piece && ![nickname,'作者','置顶','分享','回复','展开'].includes(piece))fragments.push(piece);
   }
   text=fragments.join(' ').trim();
 }
 return {nickname:nickname.slice(0,80),profile:author?.href||'',text:text.slice(0,650),region:stamp.split('·')[1]?.trim().slice(0,30)||'',stamp:stamp.slice(0,60)};
}).filter(r=>r.text && r.nickname);
"""


def link(value, kind="video"):
    try:
        p = urlsplit(platform_url("douyin", str(value)))
        path = p.path.rstrip("/")
        if p.hostname in ("www.douyin.com", "douyin.com") and re.fullmatch(
            r"/video/\d{1,24}" if kind == "video" else r"/user/[a-zA-Z0-9_-]{1,180}", path
        ):
            return "https://www.douyin.com" + path
    except ValueError:
        pass
    return ""


def comment_script(script, url):
    target = link(url)
    if not target:
        return script
    return (
        """(()=>{const result=JSON.parse("""
        + script
        + """);
    if(location.origin+location.pathname.replace(/\\/$/,'')==="""
        + json.dumps(target)
        + """ && !result.access?.verification_required && !result.access?.login_required){
    """
        + COMMENT_JS
        + """}
    return JSON.stringify(result)})()"""
    )


def capture(job, data):
    expected = job["_profile"].get("expected_identity_hash")
    actual = data.get("lead_identity")
    if (
        not data.get("login_verified")
        or not isinstance(actual, str)
        or not re.fullmatch("[a-f0-9]{64}", actual)
        or expected
        and actual != expected
    ):
        raise ValueError("抖音登录身份不一致，请在原账号完成验证。")
    result = {"identity": actual, "comments": []}
    if job["input"]["operation"] != "work":
        return result
    target = link(job["input"]["url"])
    if not target or link(data.get("url")) != target:
        raise ValueError("当前抖音作品与所选作品不同，未保存评论。")
    rows = data.get("lead_comments", [])
    if not isinstance(rows, list):
        raise ValueError("未识别评论内容。")
    for item in rows[:120]:
        if not isinstance(item, dict):
            continue
        fields = {
            k: str(item.get(k) or "").strip()[:limit]
            for k, limit in [("nickname", 80), ("text", 650), ("region", 30), ("stamp", 60)]
        }
        if fields["nickname"] and fields["text"]:
            result["comments"].append(dict(fields, profile=link(item.get("profile"), "user")))
    return result


def accounts(browser, owner):
    store = browser.store
    choices = []
    for row in store.all(
        """SELECT p.id,a.id AS account_id,a.value,d.profile_id=p.id AS preferred FROM native_browser_profiles p
        JOIN native_browser_bindings b ON p.id=b.profile_id AND p.platform=b.platform AND p.user_id=b.user_id
        JOIN publishing_browser_accounts a ON b.account_id=a.id AND b.user_id=a.user_id AND b.uid=a.uid
        LEFT JOIN native_browser_defaults d ON d.user_id=p.user_id AND d.platform=p.platform
        WHERE p.user_id=? AND p.platform='douyin' AND p.initialized=2""",
        (owner,),
    ):
        choices.append(
            dict(
                id=row["id"],
                account=row["account_id"],
                name=json.loads(row["value"]).get("nickname") or "抖音账号",
                selected=bool(row["preferred"]),
            )
        )
    found = {r["id"] for r in choices}
    for row in store.all(
        """SELECT m.profile_id AS id,m.id AS account_id,m.label FROM manual_browser_accounts m JOIN native_browser_profiles p
        ON p.id=m.profile_id AND p.user_id=m.owner_id WHERE m.owner_id=? AND p.platform='douyin' AND m.platform='douyin'""",
        (owner,),
    ):
        if row["id"] not in found:
            choices.append(
                dict(
                    id=row["id"], account=row["account_id"], name=row["label"] + " · 人工发布", selected=False
                )
            )
            found.add(row["id"])
    default = store.one(
        "SELECT profile_id FROM native_browser_defaults WHERE user_id=? AND platform='douyin'", (owner,)
    )
    if default and default["profile_id"] not in found:
        choices.append(dict(id=default["profile_id"], name="工作台抖音账号", selected=True))
    return choices


def select(browser, owner, identifier):
    items = accounts(browser, owner)
    if identifier:
        selected = next((r for r in items if r["id"] == identifier), None)
        if not selected:
            raise ValueError("所选账号已失效，请重新选择。")
        return selected
    if len(items) == 1:
        return items[0]
    if items:
        for item in items:
            if item["selected"]:
                return item
        raise ValueError("请选择要使用的抖音账号。")
    profile = browser.sessions.profiles.for_reading(owner, "douyin")
    return dict(id=profile["id"], name="工作台抖音账号")


def read(browser, owner, run, operation, target, stop, progress):
    body = BrowserRead(
        request_id=str(uuid4()),
        operation=operation,
        platform="douyin",
        keyword=target if operation == "search" else "",
        url=target if operation in ("work", "account") else "",
        limit=run["config"]["videos"],
        background=operation != "connect",
    )
    job = browser.start(owner, body, lead=run)
    deadline = time.monotonic() + 600
    try:
        last = None
        while job["status"] in ("queued", "reading", "waiting_user"):
            if last != job["status"]:
                last = job["status"]
                progress(job["message"], job["id"], last == "waiting_user")
            if stop.wait(0.7) or time.monotonic() > deadline:
                raise ValueError("平台读取已停止或超时。")
            job = browser.get(owner, job["id"])
    finally:
        if job["status"] in ("queued", "reading", "waiting_user"):
            browser.cancel(owner, job["id"])
    if job["status"] not in ("partial", "succeeded"):
        raise ValueError(job["message"])
    with browser.store.transaction() as db:
        value = browser._row(db, owner, job["id"])
        info = value.pop("_lead", None)
        if info:
            browser._save(db, value)
    if not info or (run.get("identity") and run["identity"] != info["identity"]):
        raise ValueError("请核对原抖音账号。")
    run["identity"] = info["identity"]
    progress("已核对抖音登录")
    return job.get("result") or {}, info["comments"]
