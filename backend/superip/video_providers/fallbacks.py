"""Bounded, ID-matched public-video fallbacks. Never imports personal cookies."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import threading
import subprocess
from urllib.parse import urlsplit

_BROWSER_SLOT = threading.Lock()


class _BrowserSession:
    """Ephemeral, non-JSON data; never put this object into a persisted job."""
    def __init__(self, cookies, user_agent):
        self.cookies, self.user_agent = cookies, user_agent
    def __repr__(self):
        return "<ephemeral product-browser session>"


def open_verification_browser(data_dir, owner, source_url):
    """An explicit GUI action; reuses only this product/account's dedicated profile."""
    from ..learning_catalog import browser_profile
    from .douyin import ProviderFailure, validate_url, _expected_work_id
    validate_url(source_url)
    work_id = _expected_work_id(source_url)
    target = f"https://www.douyin.com/video/{work_id}" if work_id else source_url
    if os.name != "nt":
        raise ProviderFailure("browser_unavailable", "此客户端请在 Windows 桌面打开专用浏览器")
    candidates = [Path(os.environ.get(key, "")) / "Microsoft/Edge/Application/msedge.exe"
                  for key in ("PROGRAMFILES", "PROGRAMFILES(X86)") if os.environ.get(key)]
    executable = next((path for path in candidates if path.is_file()), None)
    if executable is None:
        raise ProviderFailure("browser_missing", "未找到 Microsoft Edge，请安装或修复后重试")
    root = Path(data_dir).resolve()
    profile = browser_profile(root, owner)
    if profile.resolve() != profile or not profile.resolve().is_relative_to(root):
        raise ProviderFailure("browser_profile_invalid", "专用浏览器资料位置异常，请检查工作目录")
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([str(executable), f"--user-data-dir={profile}", "--no-first-run", target],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"status": "awaiting_verification",
            "message": "已打开工作台专用浏览器。请完成平台登录或验证，关闭该浏览器窗口后再重试提取；日常浏览器资料不会导入。"}


def detail_urls(payload, expected_id):
    from .douyin import _media_candidates
    detail = payload.get("aweme_detail") if isinstance(payload, dict) else None
    if not isinstance(detail, dict) or str(detail.get("aweme_id")) != expected_id:
        return []
    video = detail.get("video") or {}
    if not isinstance(video, dict):
        return []
    urls = []
    for name in ("play_addr_h264", "play_addr"):
        address = video.get(name)
        if isinstance(address, dict) and isinstance(address.get("url_list"), list):
            urls.extend(address["url_list"])
    rates = video.get("bit_rate")
    for rate in rates[:12] if isinstance(rates, list) else []:
        address = rate.get("play_addr") if isinstance(rate, dict) else None
        if isinstance(address, dict) and isinstance(address.get("url_list"), list):
            urls.extend(address["url_list"])
    return _media_candidates(urls)


def detail_source(payload, expected_id):
    urls = detail_urls(payload, expected_id)
    if not urls:
        return None
    detail = payload["aweme_detail"]
    author = detail.get("author") or {}
    caption = detail.get("desc")
    return {"platform": "douyin", "platform_video_id": expected_id,
            "source_url": f"https://www.iesdouyin.com/share/video/{expected_id}/",
            "post_caption": caption[:20000] if isinstance(caption, str) else "",
            "author": str(author.get("nickname") or "")[:200] if isinstance(author, dict) else "",
            "media_urls": urls, "_verified_media_only": True}


async def _browser_urls(expected_id, stop, diagnostics, profile_dir=None, source_url=None, details=None, sessions=None):
    from playwright.async_api import async_playwright, Error as BrowserError, TimeoutError as BrowserTimeout
    from ..learning_catalog import allowed_browser_url
    from .douyin import MAX_HTML_BYTES, _expected_work_id
    found, pending = [], set()
    browser = None
    stage = "browser_launch"
    try:
        async with asyncio.timeout(35):
            async with async_playwright() as playwright:
                options = {"channel": "msedge" if os.name == "nt" else None,
                           "headless": True, "timeout": 12000}
                if profile_dir is not None and Path(profile_dir).is_dir():
                    browser = await playwright.chromium.launch_persistent_context(
                        str(profile_dir), **options, accept_downloads=False, service_workers="block")
                    context = browser
                else:
                    browser = await playwright.chromium.launch(**options)
                    context = await browser.new_context(accept_downloads=False, service_workers="block")
                async def route_request(route):
                    request = route.request
                    if request.resource_type in {"media", "image", "font"} or not allowed_browser_url(request.url):
                        await route.abort()
                    else:
                        await route.continue_()
                await context.route("**/*", route_request)
                await context.route_web_socket("**/*", lambda ws: ws.close())
                page = await context.new_page()
                user_agent = await page.evaluate("navigator.userAgent")
                if sessions is not None:
                    # A dedicated profile's existing session is usable even
                    # when a later navigation fails. Never read Chrome's profile.
                    cookies = await context.cookies(["https://www.douyin.com/", "https://www.iesdouyin.com/"])
                    sessions.append(_BrowserSession(cookies[:500], user_agent))
                async def capture(response):
                    if (response.status != 200 or not allowed_browser_url(response.url)
                            or urlsplit(response.url).path != "/aweme/v1/web/aweme/detail/"):
                        return
                    try:
                        if int(response.headers.get("content-length", "0")) > MAX_HTML_BYTES:
                            return
                        body = await response.body()
                        if len(body) <= MAX_HTML_BYTES:
                            import json
                            work_id = expected_id or _expected_work_id(page.url)
                            source = detail_source(json.loads(body), work_id) if work_id else None
                            if source:
                                found[:] = source["media_urls"]
                                if details is not None:
                                    details.update(source)
                                    details["_http_headers"] = {"User-Agent": user_agent,
                                        "Referer": f"https://www.douyin.com/video/{work_id}"}
                    except (ValueError, BrowserError):
                        return
                def received(response):
                    task = asyncio.create_task(capture(response))
                    pending.add(task)
                    task.add_done_callback(pending.discard)
                context.on("response", received)
                stage = "browser_page"
                target = f"https://www.douyin.com/video/{expected_id}" if expected_id else source_url
                for navigation_attempt in range(2):
                    try:
                        # We need the detail response, not fonts/ads or a fully
                        # rendered page. Subsequent responses are observed below.
                        await page.goto(target, wait_until="commit", timeout=12000)
                        break
                    except BrowserError as exc:
                        code = re.search(r"net::(ERR_[A-Z0-9_]+)", str(exc))
                        network_code = code.group(1) if code else None
                        retry = (navigation_attempt == 0 and not stop.is_set() and
                                 (isinstance(exc, BrowserTimeout) or network_code in {
                                     "ERR_CONNECTION_RESET", "ERR_CONNECTION_CLOSED", "ERR_EMPTY_RESPONSE",
                                     "ERR_NETWORK_CHANGED", "ERR_TIMED_OUT", "ERR_HTTP2_PROTOCOL_ERROR"}))
                        diagnostics.append({"stage": stage, "provider": "playwright", "attempt": navigation_attempt + 1,
                                            "network_error": network_code, "retry": retry})
                        if not retry: raise
                if details is not None:
                    details["resolved_id"] = expected_id or _expected_work_id(page.url)
                stage = "browser_detail"
                for _ in range(80):
                    if found or stop.is_set():
                        break
                    await page.wait_for_timeout(250)
                diagnostics.append({"stage": stage, "provider": "playwright",
                                    "result": "resolved" if found else "cancelled" if stop.is_set() else "detail_unavailable"})
                if sessions is not None and not stop.is_set():
                    cookies = await context.cookies(["https://www.douyin.com/", "https://www.iesdouyin.com/"])
                    sessions[:] = [_BrowserSession(cookies[:500], user_agent)]
    except (TimeoutError, BrowserError) as exc:
        # Classify without persisting raw browser logs or profile locations.
        profile_busy = any(marker in str(exc).lower() for marker in ("processsingleton", "user data directory is already in use"))
        code = re.search(r"net::(ERR_[A-Z0-9_]+)", str(exc))
        diagnostics.append({"stage": stage, "provider": "playwright", "error_type": type(exc).__name__,
                            "network_error": code.group(1) if code else None,
                            "result": "profile_busy" if profile_busy else "timeout" if isinstance(exc, (TimeoutError, BrowserTimeout)) else "unavailable"})
    finally:
        for task in tuple(pending): task.cancel()
        if pending: await asyncio.gather(*pending, return_exceptions=True)
        if browser is not None:
            try: await asyncio.wait_for(browser.close(), 5)
            except (TimeoutError, BrowserError): pass
    return found


def yt_dlp_urls(expected_id, stop, diagnostics, details=None, session=None):
    from .douyin import _media_candidates
    try:
        import yt_dlp
    except ImportError:
        diagnostics.append({"stage": "metadata_fallback", "provider": "yt-dlp", "result": "not_installed"})
        return []
    if stop.is_set(): return []
    class Logger:
        def debug(self, *_): pass
        def warning(self, *_): pass
        def error(self, *_): pass
    try:
        headers = ({"User-Agent": session.user_agent} if isinstance(session, _BrowserSession) else {})
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "logger": Logger(), "http_headers": headers,
                              "noplaylist": True, "skip_download": True, "socket_timeout": 10,
                              "retries": 1, "extractor_retries": 1, "cachedir": False}) as downloader:
            if isinstance(session, _BrowserSession):
                from http.cookiejar import Cookie
                for cookie in session.cookies:
                    domain = str(cookie.get("domain") or "")
                    host = domain.lstrip(".")
                    if not any(host == base or host.endswith("." + base) for base in ("douyin.com", "iesdouyin.com")):
                        continue
                    expires = cookie.get("expires", -1)
                    expires = int(expires) if isinstance(expires, (int, float)) and expires > 0 else None
                    downloader.cookiejar.set_cookie(Cookie(0, cookie["name"], cookie["value"], None, False,
                        domain, True, domain.startswith("."), cookie.get("path") or "/", True,
                        bool(cookie.get("secure")), expires, expires is None, None, None, {}))
            info = downloader.extract_info(f"https://www.douyin.com/video/{expected_id}", download=False)
        if not isinstance(info, dict) or str(info.get("id")) != expected_id:
            diagnostics.append({"stage": "metadata_fallback", "provider": "yt-dlp", "result": "id_mismatch"})
            return []
        formats = info.get("formats")
        formats = formats[:200] if isinstance(formats, list) else []
        urls = _media_candidates([info.get("url"), *[f.get("url") for f in formats if isinstance(f, dict)]])
        if urls and details is not None:
            details.update(platform="douyin", platform_video_id=expected_id,
                           source_url=f"https://www.iesdouyin.com/share/video/{expected_id}/",
                           post_caption=str(info.get("description") or info.get("title") or "")[:20000],
                           author=str(info.get("uploader") or "")[:200], media_urls=urls, _verified_media_only=True)
            if headers:
                details["_http_headers"] = {**headers, "Referer": f"https://www.douyin.com/video/{expected_id}"}
        diagnostics.append({"stage": "metadata_fallback", "provider": "yt-dlp", "result": "resolved" if urls else "no_valid_media"})
        return urls if not stop.is_set() else []
    except yt_dlp.utils.DownloadError as exc:
        requires_session = any(word in str(exc).lower() for word in ("cookie", "login", "captcha"))
        diagnostics.append({"stage": "metadata_fallback", "provider": "yt-dlp", "result": "platform_verification_required" if requires_session else "unavailable"})
        return []


def iter_media_sources(source, stop, diagnostics):
    """Yield each independent backend, so an unusable browser URL cannot hide yt-dlp."""
    from .douyin import validate_url
    expected_id = source.get("platform_video_id")
    if expected_id is not None and (not isinstance(expected_id, str) or not re.fullmatch(r"[0-9]{10,25}", expected_id)):
        return
    source_url = source.get("source_url")
    if not isinstance(source_url, str): return
    validate_url(source_url)
    used = list(source.get("_used_fallbacks") or [])
    embedded = source.get('_embedded_resolver')
    if callable(embedded):
        # An embedded session must not silently open a different external profile.
        if 'embedded_webview2' in used or stop.is_set(): return
        used.extend(['embedded_webview2','playwright'])
        value = embedded(expected_id, source_url, stop)
        if value:
            if expected_id and value.get('platform_video_id') != expected_id:
                return
            diagnostics.append({'stage':'browser_detail','provider':'embedded_webview2','result':'resolved'})
            yield {**value, 'diagnostics':diagnostics, '_used_fallbacks':used}
        return
    session = source.get("_browser_session")
    # Serialise expensive browser work; only this attempt's browser is closed.
    if stop.is_set(): return
    details = {}
    sessions = []
    if "playwright" not in used and _BROWSER_SLOT.acquire(blocking=False):
        used.append("playwright")
        try:
            try:
                urls = asyncio.run(_browser_urls(expected_id, stop, diagnostics, source.get("_browser_profile"), source_url, details, sessions))
            except ImportError:
                urls = []
                diagnostics.append({"stage": "browser_launch", "provider": "playwright", "result": "not_installed"})
        finally:
            _BROWSER_SLOT.release()
        expected_id = expected_id or details.get("resolved_id")
        session = sessions[-1] if sessions else session
        if urls:
            yield {**details, "diagnostics": diagnostics, "_used_fallbacks": list(used), "_browser_session": session}
    elif "playwright" not in used:
        diagnostics.append({"stage": "browser_launch", "provider": "playwright", "result": "busy"})
    if expected_id and "yt-dlp" not in used and not stop.is_set():
        used.append("yt-dlp")
        details = {}
        if yt_dlp_urls(expected_id, stop, diagnostics, details, session):
            yield {**details, "diagnostics": diagnostics, "_used_fallbacks": list(used)}
