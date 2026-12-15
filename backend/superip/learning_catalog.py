"""Bounded account-work discovery; page metadata is a lead, never a transcript.

Uses the account's public page in a fresh browser session. It observes the
page's own responses and stops at login/challenges; no cookie import, signature
emulation, captcha handling, or external data vendor is involved.
"""
from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from .learning_profile import _canonical_homepage, _payloads
from .video_providers.douyin import ProviderFailure

MAX_CATALOG_ITEMS = 30
MAX_CATALOG_NODES = 30000
METRIC_FIELDS = {"likes": "digg_count", "comments": "comment_count",
                 "shares": "share_count", "saves": "collect_count"}
_ASSET_DOMAINS = ("douyin.com", "iesdouyin.com", "douyinstatic.com", "byteimg.com",
                  "bytedance.com", "bytecdn.cn", "snssdk.com", "ibytedtos.com",
                  "ttwstatic.com", "amemv.com", "toutiao.com", "bdstatic.com")


def browser_profile(data_dir, user_id):
    return Path(data_dir) / "research-browser" / hashlib.sha256(str(user_id).encode()).hexdigest()[:32]


def profile_in_use(profile_dir):
    """Check only the dedicated profile path; never inspect browsing content."""
    if os.name != "nt" or profile_dir is None:
        return False
    import psutil
    target = os.path.normcase(str(Path(profile_dir).resolve()))
    for process in psutil.process_iter(["name"]):
        try:
            if (process.info.get("name") or "").lower() != "msedge.exe":
                continue
            args = process.cmdline()
            for index, arg in enumerate(args):
                value = arg.partition("=")[2] if arg.startswith("--user-data-dir=") else (
                    args[index + 1] if arg == "--user-data-dir" and index + 1 < len(args) else "")
                if value and os.path.normcase(str(Path(value.strip('"')).resolve())) == target:
                    return True
        except (psutil.Error, OSError, ValueError):
            continue
    return False


def open_account_browser(data_dir, user_id, homepage_url):
    canonical, _ = _canonical_homepage(homepage_url)
    candidates = [Path(os.environ.get(base, "C:/Program Files")) / relative
                  for base in ("PROGRAMFILES(X86)", "PROGRAMFILES")
                  for relative in ("Microsoft/Edge/Application/msedge.exe",)]
    executable = next((path for path in candidates if path.is_file()), None)
    if executable is None:
        raise ValueError("未找到 Microsoft Edge，请安装后再连接抖音。")
    profile = browser_profile(data_dir, user_id)
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([str(executable), f"--user-data-dir={profile}", "--no-first-run", canonical],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"status": "awaiting_login", "message": "请在专用浏览器完成抖音登录，关闭该浏览器窗口后重新分析；日常浏览器的登录资料不会导入。"}


def _count(value):
    return value if type(value) is int and 0 <= value <= 10**15 else None


def account_works(payload, homepage_url, *, observed_at=None, limit=MAX_CATALOG_ITEMS):
    """Extract only explicit work objects whose author ID matches this account."""
    canonical, uid = _canonical_homepage(homepage_url)
    observed_at = observed_at or datetime.now(timezone.utc).isoformat()
    pending, found, visited = [payload], {}, 0
    while pending and visited < MAX_CATALOG_NODES and len(found) < min(limit, MAX_CATALOG_ITEMS):
        value = pending.pop()
        visited += 1
        if isinstance(value, dict):
            author = value.get("author")
            work_id = value.get("aweme_id") or value.get("awemeId")
            identities = [author[key] for key in ("sec_uid", "secUid") if key in author] if isinstance(author, dict) else []
            if (isinstance(author, dict) and isinstance(work_id, str)
                    and re.fullmatch(r"[0-9]{10,25}", work_id)
                    and identities and all(identity == uid for identity in identities)):
                stats = value.get("statistics") if isinstance(value.get("statistics"), dict) else {}
                video = value.get("video") if isinstance(value.get("video"), dict) else {}
                duration = video.get("duration")
                duration = (round(duration / 1000, 3) if type(duration) in (int, float)
                            and math.isfinite(duration) and 0 < duration < 86400000 else None)
                created = value.get("create_time")
                published = None
                if type(created) is int and 0 < created < 10**11:
                    try:
                        published = datetime.fromtimestamp(created, timezone.utc).isoformat()
                    except (ValueError, OSError, OverflowError):
                        pass
                caption = value.get("desc")
                metrics = {name: _count(stats.get(key)) for name, key in METRIC_FIELDS.items()}
                # Public play_count=0 commonly means hidden, not zero views.
                views = _count(stats.get("play_count"))
                metrics["views"] = views if views else None
                found.setdefault(work_id, {"id": work_id,
                    "url": f"https://www.douyin.com/video/{work_id}",
                    "title": caption[:300] if isinstance(caption, str) else "",
                    "account_url": canonical, "account_match": True, "published_at": published,
                    "duration_seconds": duration, "metrics": metrics, "observed_at": observed_at,
                    "provenance": "douyin_account_page", "text_available": False})
            pending.extend(child for child in value.values() if isinstance(child, (dict, list)))
        elif isinstance(value, list):
            pending.extend(reversed(value[:MAX_CATALOG_NODES]))
    return list(found.values())


def plan_samples(items, target=5):
    """Use high/middle/low observed likes plus recency; missing is never zero."""
    items = list({item["id"]: item for item in items}.values())[:MAX_CATALOG_ITEMS]
    metric_items = sorted((item for item in items if _count(item.get("metrics", {}).get("likes")) is not None),
                          key=lambda item: (item["metrics"]["likes"], item["id"]), reverse=True)
    selected = []
    def add(pool, reason):
        available = [item for item in pool if item["id"] not in {r["id"] for r in selected}]
        if available and len(selected) < target:
            # Prefer a shorter member within a stratum, not a different stratum.
            item = min(available, key=lambda r: (r.get("duration_seconds") is None or r["duration_seconds"] > 300,
                                                r.get("duration_seconds") or 301, r["id"]))
            selected.append({"id": item["id"], "url": item["url"], "reason": reason})
    if len(metric_items) >= 6:
        third = max(1, len(metric_items) // 3)
        add(metric_items[:third], "observed_high_likes")
        add(metric_items[third:2 * third], "observed_middle_likes")
        add(metric_items[2 * third:], "observed_low_likes")
    recent = sorted((item for item in items if item.get("published_at")), key=lambda item: item["published_at"], reverse=True)
    add(recent[:max(1, len(recent) // 3)], "recent_work")
    while len(selected) < min(target, len(items)):
        add(items, "remaining_bounded_sample")
    return {"items": selected, "pool_count": len(items), "metric_count": len(metric_items),
            "stratified": len(metric_items) >= 6,
            "limitations": ["候选池只包含本次页面实际返回的作品，不代表账号全部作品。",
                "抽样优先读取同层较短作品以保留分析时间，存在时长选择偏差。",
                "高低分层仅表示本次池内点赞数，不能据此认定流量、涨粉或因果。"]}


def allowed_browser_url(url):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (parsed.scheme == "https" and not parsed.username and not parsed.password
                and parsed.port in (None, 443)
                and any(host == domain or host.endswith("." + domain) for domain in _ASSET_DOMAINS))
    except ValueError:
        return False


async def discover_account_works(homepage_url, *, timeout=40, stop=None, profile_dir=None):
    canonical, expected_uid = _canonical_homepage(homepage_url)
    result = {"status": "blocked", "items": [], "account_url": canonical,
              "observed_at": datetime.now(timezone.utc).isoformat(), "complete_account": False}
    if stop and stop.is_set():
        return {**result, "code": "cancelled", "message": "已停止发现账号作品。"}
    if timeout <= 0:
        return {**result, "code": "sample_budget_exhausted", "message": "补样本时间已用完，请根据已保存证据完成有限报告。"}
    if profile_in_use(profile_dir):
        return {**result, **browser_failure(Exception("profile appears to be in use"), "launch")}
    try:
        from playwright.async_api import async_playwright, Error as BrowserError
    except ImportError:
        return {**result, "code": "browser_unavailable", "message": "账号作品发现组件不可用，可先补充具体作品链接。"}
    found, tasks = {}, set()
    browser = None
    stage = "launch"
    try:
        async with asyncio.timeout(max(.01, timeout)):
            async with async_playwright() as playwright:
                if profile_dir is not None:
                    context = await playwright.chromium.launch_persistent_context(str(profile_dir),
                        channel="msedge" if os.name == "nt" else None, headless=True, timeout=12000,
                        accept_downloads=False, service_workers="block")
                    browser = context
                else:
                    browser = await playwright.chromium.launch(channel="msedge" if os.name == "nt" else None,
                                                                headless=True, timeout=12000)
                    context = await browser.new_context(accept_downloads=False, service_workers="block")
                async def route_request(route):
                    request = route.request
                    if not allowed_browser_url(request.url) or request.resource_type in {"media", "font"}:
                        await route.abort()
                    else:
                        await route.continue_()
                await context.route("**/*", route_request)
                page = await context.new_page()
                stage = "navigation"
                async def capture(response):
                    parts = urlsplit(response.url)
                    if (parts.hostname not in {"douyin.com", "www.douyin.com"}
                            or parts.path != "/aweme/v1/web/aweme/post/" or response.status != 200):
                        return
                    try:
                        length = response.headers.get("content-length")
                        if length and int(length) > 5_000_000:
                            return
                        raw = await response.body()
                        if len(raw) > 5_000_000:
                            return
                        import json
                        payload = json.loads(raw)
                        for item in account_works(payload, canonical, observed_at=result["observed_at"]):
                            if len(found) < MAX_CATALOG_ITEMS:
                                found.setdefault(item["id"], item)
                    except (ValueError, RecursionError, BrowserError):
                        return
                def observe(response):
                    task = asyncio.create_task(capture(response))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                page.on("response", observe)
                await page.goto(canonical, wait_until="domcontentloaded", timeout=18000)
                stage = "collection"
                unchanged = 0
                for _ in range(5):
                    if stop and stop.is_set():
                        result.update(code="cancelled", message="已停止发现账号作品。")
                        break
                    await page.wait_for_timeout(1800)
                    try:
                        same_account = _canonical_homepage(page.url)[1] == expected_uid
                    except (ValueError, ProviderFailure):
                        same_account = False
                    if not same_account:
                        result.update(code="platform_verification_required", message="平台要求验证，未继续读取账号作品。")
                        break
                    content = await page.content()
                    for payload in _payloads(content if len(content) <= 5_000_000 else ""):
                        for item in account_works(payload, canonical, observed_at=result["observed_at"]):
                            if len(found) < MAX_CATALOG_ITEMS:
                                found.setdefault(item["id"], item)
                    previous = len(found)
                    if previous >= MAX_CATALOG_ITEMS:
                        break
                    challenge = await page.locator('iframe[src*="captcha"], .captcha_verify_container').count()
                    if challenge:
                        result.update(code="platform_verification_required", message="平台要求登录或验证，已停止；可补充具体作品链接。")
                        break
                    await page.mouse.wheel(0, 1600)
                    await page.wait_for_timeout(1000)
                    unchanged = unchanged + 1 if len(found) == previous else 0
                    if unchanged >= 2:
                        break
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                await browser.close()
                browser = None
    except TimeoutError:
        result.update(code="discovery_timeout", message="账号作品发现超时，已保留此前取得的候选。")
    except BrowserError as exc:
        result.update(browser_failure(exc, stage))
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if browser is not None:
            try:
                await asyncio.wait_for(browser.close(), 5)
            except (TimeoutError, BrowserError):
                pass
    result["items"] = list(found.values())
    if found:
        result["status"] = "completed"
    elif "code" not in result:
        result.update(code="account_works_unavailable", message="公开主页未返回归属可核验的作品，可能需要登录或平台验证；可补充具体作品链接。")
    return result


def browser_failure(exc, stage):
    """Keep actionable categories, never raw browser logs, paths or credentials."""
    detail = str(exc).lower()
    if any(marker in detail for marker in ("processsingleton", "profile appears to be in use", "user data directory is already in use")):
        code, message = "browser_profile_busy", "专用抖音浏览器仍被占用。请关闭它的所有窗口后重新分析，已有样本已保留。"
    elif any(marker in detail for marker in ("executable doesn't exist", "executable does not exist", "distribution 'msedge' is not found")):
        code, message = "browser_missing", "未找到可用的 Microsoft Edge，请安装或修复 Edge 后重新分析。"
    elif stage == "navigation":
        code, message = "page_navigation_failed", "浏览器已启动，但未能打开账号主页。请在专用浏览器检查该主页的网络访问及平台提示后重新分析。"
    elif stage == "launch":
        code, message = "browser_launch_failed", "专用浏览器启动失败，尚未读取账号主页。请关闭专用窗口后重试；持续失败时检查 Edge 是否可正常启动。"
    else:
        code, message = "browser_disconnected", "读取作品时浏览器连接中断，已有样本已保留，请重新分析。"
    return {"code": code, "message": message, "diagnostic": {"stage": stage, "category": code}}
