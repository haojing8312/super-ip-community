"""Public Douyin H5 extraction adapted from video-downloader-enhanced.

Upstream: SyanChen7/video-downloader-enhanced@72b692f12e7519d93f9f5c391179e81a9285538a
License and attribution are in this directory. The primary route uses an
ephemeral public-page cookie jar. Verified work IDs can use an isolated browser
and yt-dlp metadata fallback; personal browser cookies are never imported.
"""
from __future__ import annotations

import http.cookiejar
from http.client import IncompleteRead
import base64
import ipaddress
import json
import os
import re
import socket
import ssl
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import (HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request,
                            build_opener, proxy_bypass)

from ..http_retry import TRANSIENT_HTTP, read_retry_delay
from .network_diagnostics import MAX_EVENTS, address, append as record_network, exception_details


MAX_VIDEO_BYTES = 500 * 1024 * 1024
MAX_HTML_BYTES = 5 * 1024 * 1024
MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
             "Mobile/15E148 Safari/604.1")
HEADERS = {"User-Agent": MOBILE_UA, "Referer": "https://www.iesdouyin.com/"}
_SHARE_HOSTS = {"v.douyin.com", "www.douyin.com", "douyin.com",
                "www.iesdouyin.com", "iesdouyin.com", "jingxuan.douyin.com"}
_MEDIA_SUFFIXES = ("douyinvod.com", "ydycdn.com", "snssdk.com",
                   "bytecdn.cn", "bytedance.com", "byteimg.com",
                   "sjxydc.com", "xhscdn.com")  # XHS only enters through verified native work detail.
_PKOPLINK_MEDIA_HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.v1d\.pkoplink\.com")
_LOCAL_TRANSPARENT_PROXY_RANGE = ipaddress.ip_network("198.18.0.0/15")


class ProviderFailure(Exception):
    def __init__(self, code: str, message: str, *, diagnostics=None, work_id=None):
        self.code, self.message = code, message
        # Host/status only: never keep cookies, signed URLs, or raw exception text.
        self.diagnostics = list(diagnostics or [])[-MAX_EVENTS:]
        self.work_id = work_id
        super().__init__(message)


def _host_allowed(host: str, *, media: bool) -> bool:
    host = host.lower().rstrip(".")
    if host in _SHARE_HOSTS:
        return True
    return media and (bool(_PKOPLINK_MEDIA_HOST.fullmatch(host)) or
                      any(host == suffix or host.endswith("." + suffix)
                          for suffix in _MEDIA_SUFFIXES))


def validate_url(url: str, *, media: bool = False) -> str:
    """Allow only public, HTTPS Douyin hosts and verified delivery domains."""
    reason = 'malformed_url'
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
        for invalid, cause in (
                (parsed.scheme != 'https', 'https_required'),
                (bool(parsed.username or parsed.password), 'credentials_forbidden'),
                (bool(parsed.fragment), 'fragment_forbidden'),
                (not host or not _host_allowed(host, media=media), 'host_not_allowed')):
            if invalid:
                reason = cause
                raise ValueError()
        if host == "jingxuan.douyin.com" and (
                not re.fullmatch(r"/m/video/[0-9]{10,25}/?", parsed.path) or parsed.query):
            reason = 'path_not_allowed'
            raise ValueError()
        if port not in (None, 443) and not (media and host.endswith(".ydycdn.com") and port == 58001):
            reason = 'port_not_allowed'
            raise ValueError()
        addresses = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
        # Some desktop networks resolve public allowlisted hosts through a local
        # transparent proxy using the RFC 2544 benchmark range. Those synthetic
        # addresses are allowed only after the exact hostname allowlist above.
        if not addresses:
            raise socket.gaierror(socket.EAI_NONAME, 'empty DNS response')
        if any(not (ipaddress.ip_address(entry[4][0]).is_global or
                                     ipaddress.ip_address(entry[4][0]) in _LOCAL_TRANSPARENT_PROXY_RANGE)
                                for entry in addresses):
            reason = 'non_public_address'
            raise ValueError()
    except OSError as exc:
        details = {**address(url), **exception_details(exc), 'check': 'dns',
                   'reason': 'dns_resolution_failed', 'error_kind': 'dns'}
        raise ProviderFailure('dns_resolution_failed',
            f"无法解析视频地址的域名（{details.get('host', '未知域名')}），请检查网络后重试。",
            diagnostics=[details]) from exc
    except (ValueError, OverflowError, TypeError) as exc:
        details = {**address(url), 'check': 'url_validation', 'reason': reason, 'error_kind': 'url_policy'}
        explanations = {'https_required': '跳转使用了非 HTTPS 地址', 'host_not_allowed': '该域名尚未受支持',
                        'credentials_forbidden': '地址包含账号信息', 'fragment_forbidden': '地址格式不受支持',
                        'port_not_allowed': '地址端口不受支持', 'path_not_allowed': '作品地址格式不受支持',
                        'non_public_address': '域名解析到了非公开网络地址', 'malformed_url': '地址格式无效'}
        raise ProviderFailure('unsafe_url',
            f"链接或跳转目标不是允许的公开 HTTPS 视频地址：{explanations[reason]}（{details.get('host', '未知域名')}）。",
            diagnostics=[details]) from exc
    return url


def _canonical_h5_url(url: str) -> str | None:
    """Map exact public work links to the H5 page that exposes the item payload."""
    parsed = urlsplit(url)
    try:
        if (parsed.scheme != "https" or parsed.username or parsed.password or
                parsed.fragment or parsed.port not in (None, 443)):
            return None
    except ValueError:
        return None
    host = (parsed.hostname or "").lower().rstrip(".")
    if host == "jingxuan.douyin.com":
        if parsed.query:
            return None
        match = re.fullmatch(r"/m/video/([0-9]{10,25})", parsed.path.rstrip("/"))
        return f"https://www.iesdouyin.com/share/video/{match.group(1)}/" if match else None
    if host not in {"douyin.com", "www.douyin.com"}:
        return None
    path = parsed.path.rstrip("/")
    item_id = None
    if path == "/jingxuan":
        values = parse_qs(parsed.query, keep_blank_values=True).get("modal_id", [])
        if len(values) != 1 or not re.fullmatch(r"[0-9]{10,25}", values[0]):
            raise ProviderFailure("invalid_source", "精选链接缺少有效的作品编号")
        item_id = values[0]
    else:
        match = re.fullmatch(r"/(?:share/)?video/([0-9]{10,25})", path)
        if match:
            item_id = match.group(1)
    return f"https://www.iesdouyin.com/share/video/{item_id}/" if item_id else None


def _expected_work_id(url: str) -> str | None:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host in {"iesdouyin.com", "www.iesdouyin.com"}:
        match = re.fullmatch(r"/share/video/([0-9]{10,25})", parsed.path.rstrip("/"))
        return match.group(1) if match else None
    canonical = _canonical_h5_url(url)
    return canonical.rstrip("/").rsplit("/", 1)[-1] if canonical else None


def extract_share_url(source_input: str) -> str:
    candidates = [match.group(0).rstrip('.,;!?:)]}>，。；！？：）】')
                  for match in re.finditer(r"https?://[^\s<>]+", source_input)]
    unique = list(dict.fromkeys(candidates))
    if len(unique) != 1:
        raise ProviderFailure("invalid_source", "请粘贴含有唯一抖音链接的分享文案")
    validated = validate_url(unique[0])
    return _canonical_h5_url(validated) or validated


class _CheckedRedirect(HTTPRedirectHandler):
    def __init__(self, media: bool):
        self.media = media
        self.count = 0
        self.trace = None
        self.context = {}
        self.last_url = None
        self.route_for = None

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.count += 1
        self.last_url = newurl
        origin = address(req.full_url) if req is not None else {}
        details = {**self.context, **address(newurl), 'check': 'redirect', 'http_status': code,
                   'redirect_count': self.count, 'from_host': origin.get('host'),
                   'from_url_sha256': origin.get('url_sha256')}
        if self.route_for is not None:
            details['route'] = self.route_for(newurl)
        if self.count > 8:
            record_network(self.trace, {**details, 'reason': 'redirect_limit'})
            if fp is not None: fp.close()
            raise ProviderFailure("too_many_redirects", "视频页面跳转次数过多", diagnostics=self.trace)
        try:
            validate_url(newurl, media=self.media)
        except ProviderFailure as exc:
            exc.diagnostics = [{**row, **details} for row in exc.diagnostics]
            if fp is not None: fp.close()
            raise
        record_network(self.trace, {**details, 'result': 'allowed'})
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(media: bool = False, *, direct: bool = False):
    handlers = [HTTPCookieProcessor(http.cookiejar.CookieJar()), _CheckedRedirect(media)]
    if direct:
        handlers.insert(0, ProxyHandler({}))
    return build_opener(*handlers)


def _proxy_route(opener, url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return 'direct'  # validate_url reports malformed input before any I/O.
    for handler in getattr(opener, 'handlers', []):
        if not isinstance(handler, ProxyHandler):
            continue
        proxy = handler.proxies.get(parsed.scheme)
        if not proxy or proxy_bypass(parsed.hostname or ''):
            continue
        try:
            host = urlsplit(proxy if '://' in proxy else 'http://' + proxy).hostname
            if host == 'localhost' or ipaddress.ip_address(host or '').is_loopback:
                return 'local_proxy'
        except ValueError:
            pass
        return 'proxy'
    return 'direct'


def _open(opener, url: str, *, media: bool = False, stop=None, diagnostics=None, headers=None):
    trace = diagnostics if diagnostics is not None else []
    phase = "video_stream" if media else "public_page"
    route = _proxy_route(opener, url)
    switched = False
    for attempt in range(3):
        if stop and stop.is_set():
            raise ProviderFailure("cancelled", "下载已取消", diagnostics=trace)
        # Each request has its own redirect budget, including a retried request.
        redirect = None
        context = {'stage': phase, 'attempt': attempt + 1, 'route': route}
        for handler in getattr(opener, "handlers", []):
            if isinstance(handler, _CheckedRedirect):
                handler.count = 0
                handler.trace, handler.context, handler.last_url = trace, context, url
                handler.route_for = lambda target: _proxy_route(opener, target)
                redirect = handler
        check = 'request'
        started = time.monotonic()
        try:
            validate_url(url, media=media)
            response = opener.open(Request(url, headers=headers or HEADERS), timeout=12)
            try:
                check = 'response'
                validate_url(response.geturl(), media=media)
            except Exception:
                response.close()
                raise
            if switched:
                record_network(trace, {**context, **address(response.geturl()), 'result': 'connected'})
            return response
        except (ProviderFailure, HTTPError, URLError, TimeoutError, OSError) as exc:
            if isinstance(exc, ProviderFailure) and exc.code != 'dns_resolution_failed':
                for row in exc.diagnostics:
                    record_network(trace, {**context, 'check': check, **row})
                exc.diagnostics = list(trace)[-MAX_EVENTS:]
                raise
            status = exc.code if isinstance(exc, HTTPError) else None
            reason = exc.__cause__ if isinstance(exc, ProviderFailure) else exc.reason if isinstance(exc, URLError) else exc
            certificate_error = isinstance(reason, ssl.SSLCertVerificationError)
            retryable = (status in TRANSIENT_HTTP if status is not None else
                         not certificate_error and isinstance(reason, (OSError, TimeoutError)))
            delay = read_retry_delay(attempt, exc.headers.get("Retry-After")
                                     if isinstance(exc, HTTPError) and exc.headers else None)
            retry = retryable and attempt < 2 and delay is not None
            kind = ('tls' if certificate_error else 'dns' if isinstance(reason, socket.gaierror)
                    else 'timeout' if isinstance(reason, TimeoutError) else 'http' if status else 'connection')
            current_url = redirect.last_url if redirect and redirect.last_url else url
            actual_route = _proxy_route(opener, current_url)
            details = exc.diagnostics[-1] if isinstance(exc, ProviderFailure) and exc.diagnostics else address(current_url)
            record_network(trace, {**context, **details, **exception_details(reason), 'http_status': status,
                                   'route': actual_route, 'error_kind': kind, 'retry': retry,
                                   'elapsed_ms': round((time.monotonic() - started) * 1000)})
            if isinstance(exc, HTTPError):
                exc.close()
            if not retry:
                subject = "抖音视频下载" if media else "抖音链接解析"
                detail = f"HTTP {status}" if status else "证书校验失败" if certificate_error else "域名解析失败" if kind == 'dns' else "连接超时" if isinstance(reason, TimeoutError) else "网络连接失败"
                guidance = "请在平台确认作品可访问。" if status in {401, 403, 404, 410} else "请稍后重试，或导入本地视频。"
                raise ProviderFailure("platform_unavailable", f"{subject}失败（{detail}，{details.get('host', '未知域名')}，已尝试 {attempt + 1} 次）。{guidance}", diagnostics=trace) from exc
            # Only replay-safe public media GETs may recover from a loopback
            # desktop proxy's transport failure. Never bypass a remote proxy,
            # certificate error, HTTP denial, or any URL/address policy check.
            if media and actual_route == 'local_proxy' and kind in {'timeout', 'connection'}:
                opener = _opener(media=True, direct=True)
                route, switched = 'direct', True
            if stop:
                if stop.wait(delay):
                    raise ProviderFailure("cancelled", "下载已取消", diagnostics=trace)
            else:
                time.sleep(delay)


def _read_html(opener, url, *, stop=None, diagnostics=None):
    trace = diagnostics if diagnostics is not None else []
    for attempt in range(2):
        response_url = url
        try:
            with _open(opener, url, stop=stop, diagnostics=trace) as response:
                response_url = response.geturl()
                expected_size = None
                if response.headers.get("Content-Length"):
                    try:
                        expected_size = int(response.headers["Content-Length"])
                        if expected_size > MAX_HTML_BYTES:
                            raise ProviderFailure("invalid_page", "分享页面超过允许的大小")
                    except ValueError:
                        pass
                raw = response.read(MAX_HTML_BYTES + 1)
                if len(raw) > MAX_HTML_BYTES:
                    raise ProviderFailure("invalid_page", "分享页面超过允许的大小")
                if expected_size is not None and expected_size > len(raw):
                    raise IncompleteRead(raw, expected_size - len(raw))
                if stop and stop.is_set():
                    raise ProviderFailure("cancelled", "下载已取消", diagnostics=trace)
                return raw.decode("utf-8", "replace"), response.geturl()
        except (OSError, IncompleteRead) as exc:
            record_network(trace, {**address(response_url), **exception_details(exc),
                          "stage": "public_page", "check": "body", "attempt": attempt + 1,
                          "error_kind": "body_interrupted", "retry": attempt == 0})
            if attempt:
                raise ProviderFailure("platform_unavailable", "抖音页面读取中断，请稍后重试", diagnostics=trace) from exc
            delay = read_retry_delay(attempt)
            if stop:
                if stop.wait(delay):
                    raise ProviderFailure("cancelled", "下载已取消", diagnostics=trace)
            else:
                time.sleep(delay)


def _extract_item(html: str) -> dict | None:
    match = re.search(r"window\._ROUTER_DATA\s*=\s*", html)
    if not match:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(html[match.end():].lstrip())
        loader = data.get("loaderData") if isinstance(data, dict) else None
        if not isinstance(loader, dict):
            return None
        for key, value in loader.items():
            if "video" not in key or not isinstance(value, dict):
                continue
            info = value.get("videoInfoRes")
            items = info.get("item_list") if isinstance(info, dict) else None
            if isinstance(items, list) and items and isinstance(items[0], dict):
                return items[0]
    except (ValueError, TypeError, IndexError):
        return None
    return None


def _author_account(author: dict | None) -> dict:
    """Keep only an explicit platform identity; a nickname is never an identity."""
    sec_uid = author.get("sec_uid") if isinstance(author, dict) else None
    if not isinstance(sec_uid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sec_uid):
        return {}
    return {"author_sec_uid": sec_uid,
            "account_url": f"https://www.douyin.com/user/{sec_uid}"}


def _media_candidates(values):
    """Keep only platform-owned HTTPS candidates; DNS is checked at execution."""
    result = []
    if not isinstance(values, (list, tuple)):
        return result
    for value in values[:200]:
        if not isinstance(value, str) or len(value) > 8192:
            continue
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment
                    or not _host_allowed(parsed.hostname or "", media=True)
                    or parsed.port not in (None, 443)):
                continue
        except ValueError:
            continue
        if value not in result:
            result.append(value)
        if len(result) == 3:
            break
    return result


def _model_media_urls(model):
    urls = []
    videos = model.get("video_list") if isinstance(model, dict) else None
    for video in list(videos.values())[:12] if isinstance(videos, dict) else []:
        if not isinstance(video, dict):
            continue
        for key in ("main_url", "backup_url_1", "backup_url_2"):
            value = video.get(key)
            if not isinstance(value, str) or len(value) > 12000:
                continue
            if not value.startswith("https://"):
                try:
                    value = base64.b64decode(value, validate=True).decode("utf-8")
                except (ValueError, UnicodeError):
                    continue
            urls.append(value)
    return _media_candidates(urls)


def _extract_jingxuan(html: str, expected_id: str) -> dict | None:
    """Read only the requested work from the public Jingxuan SSR detail payload."""
    assignment = re.search(r"window\._SSR_DATA\s*=\s*", html)
    if not assignment:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(html[assignment.end():].lstrip())
        result = data["data"]["storeState"]["detail"]["videoData"]["result"]
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    if not isinstance(result, dict):
        return None
    if str(result.get("gid") or "") != expected_id:
        raise ProviderFailure("parse_failed", "精选页面中的作品编号与分享链接不一致")
    resource_id = result.get("video_id")
    if not isinstance(resource_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{4,128}", resource_id):
        raise ProviderFailure("parse_failed", "精选作品缺少有效视频资源编号")
    model = result.get("video_model")
    try:
        parsed_model = json.loads(model) if isinstance(model, str) else None
    except (ValueError, TypeError):
        parsed_model = None
    if not isinstance(parsed_model, dict) or parsed_model.get("video_id") != resource_id:
        raise ProviderFailure("parse_failed", "精选作品的视频资源信息不一致")
    author = result.get("media_user")
    caption = result.get("title")
    return {"platform": "douyin", "platform_video_id": expected_id,
            "source_url": f"https://www.iesdouyin.com/share/video/{expected_id}/",
            "post_caption": caption[:20000] if isinstance(caption, str) else "",
            "author": str(author.get("screen_name") or "") if isinstance(author, dict) else "",
            "resource_id": resource_id, **_author_account(author),
            **({"media_urls": _model_media_urls(parsed_model)} if _model_media_urls(parsed_model) else {})}


def fetch_source(url: str, *, stop=None) -> dict:
    """Read only the public page; a second request may populate SSR after ttwid."""
    opener = _opener()
    diagnostics = []
    expected_id = _expected_work_id(url)
    requested = _canonical_h5_url(url) or url
    item = None
    try:
        html, final_url = _read_html(opener, requested, stop=stop, diagnostics=diagnostics)
        expected_id = expected_id or _expected_work_id(final_url)
        item = _extract_item(html)
        if item is None and not (stop and stop.is_set()):
            canonical_final = _canonical_h5_url(final_url)
            if canonical_final and canonical_final != requested:
                expected_id = expected_id or _expected_work_id(canonical_final)
                html, final_url = _read_html(opener, canonical_final, stop=stop, diagnostics=diagnostics)
                item = _extract_item(html)
        if item is None and not (stop and stop.is_set()):
            html, final_url = _read_html(opener, final_url, stop=stop, diagnostics=diagnostics)
            item = _extract_item(html)
    except ProviderFailure as exc:
        if not expected_id or exc.code not in {"platform_unavailable", "invalid_page"}:
            raise
    if stop and stop.is_set():
        raise ProviderFailure("cancelled", "下载已取消")
    if item is None:
        if expected_id:
            jingxuan_url = f"https://jingxuan.douyin.com/m/video/{expected_id}"
            try:
                jingxuan_html, _ = _read_html(opener, jingxuan_url, stop=stop, diagnostics=diagnostics)
            except ProviderFailure as exc:
                exc.work_id = expected_id
                raise
            if stop and stop.is_set():
                raise ProviderFailure("cancelled", "下载已取消")
            jingxuan_source = _extract_jingxuan(jingxuan_html, expected_id)
            if jingxuan_source is not None:
                if diagnostics:
                    jingxuan_source["diagnostics"] = diagnostics
                return jingxuan_source
        raise ProviderFailure("parse_failed", "未能从公开抖音页面提取作品信息", diagnostics=diagnostics, work_id=expected_id)
    video = item.get("video") or {}
    if not isinstance(video, dict):
        raise ProviderFailure("parse_failed", "作品视频信息结构无效", work_id=expected_id)
    play_addr = video.get("play_addr") or {}
    if not isinstance(play_addr, dict):
        raise ProviderFailure("parse_failed", "作品播放地址结构无效", work_id=expected_id)
    play_urls = play_addr.get("url_list") or []
    if not isinstance(play_urls, list):
        play_urls = []
    play_url = play_urls[0] if play_urls else ""
    if not isinstance(play_url, str):
        play_url = ""
    resource_id = (parse_qs(urlsplit(play_url).query).get("video_id") or [None])[0]
    resource_id = resource_id or play_addr.get("uri")
    if not isinstance(resource_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{4,128}", resource_id):
        raise ProviderFailure("parse_failed", "作品缺少有效视频资源编号")
    item_id = str(item.get("aweme_id") or "")
    if not re.fullmatch(r"[0-9]{10,25}", item_id):
        raise ProviderFailure("parse_failed", "作品缺少有效平台编号")
    if expected_id and item_id != expected_id:
        raise ProviderFailure("parse_failed", "分享链接与公开页面中的作品编号不一致")
    caption = item.get("desc") if isinstance(item.get("desc"), str) else ""
    author = item.get("author") if isinstance(item.get("author"), dict) else {}
    nickname = author.get("nickname") if isinstance(author.get("nickname"), str) else ""
    media_urls = _media_candidates(play_urls)
    return {"platform": "douyin", "platform_video_id": item_id,
            "source_url": f"https://www.iesdouyin.com/share/video/{item_id}/",
            "post_caption": caption[:20000],
            "author": nickname[:200],
            "resource_id": resource_id, **_author_account(author),
            **({"media_urls": media_urls} if media_urls else {}),
            **({"diagnostics": diagnostics} if diagnostics else {})}


def download(source: dict, destination: Path, *, stop, progress):
    resource_id = source.get("resource_id")
    candidates = _media_candidates(source.get("media_urls") or [])
    verified_media = (source.get("_verified_media_only") is True and candidates
                      and re.fullmatch(r"[0-9]{10,25}", str(source.get("platform_video_id") or "")))
    xhs=source.get('platform')=='xiaohongshu'
    if xhs:
        from ..browser_extract import xhs_media_url
        verified_media=bool(source.get('_verified_media_only') is True and candidates and
            re.fullmatch(r'[a-fA-F0-9]{24}',str(source.get('platform_video_id') or '')) and all(xhs_media_url(u) for u in candidates))
        if not verified_media:raise ProviderFailure('parse_failed','未取得与当前笔记对应的视频资源')
    if not verified_media and (not isinstance(resource_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{4,128}", resource_id)):
        raise ProviderFailure("parse_failed", "视频资源编号无效")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Download destination already exists")
    if not verified_media:
        primary = "https://aweme.snssdk.com/aweme/v1/play/?" + urlencode(
            {"video_id": resource_id, "ratio": "1080p", "line": "0"})
        candidates.insert(0, primary)
    diagnostics = source.setdefault("diagnostics", [])
    deadline = time.monotonic() + 300
    last_error = None
    for candidate in candidates:
        for attempt in range(2):
            try:
                _download_stream(candidate, destination, stop=stop, progress=progress,
                                 deadline=deadline, diagnostics=diagnostics, headers=source.get("_http_headers"))
                return
            except ProviderFailure as exc:
                last_error = exc
                if exc.code not in {"platform_unavailable", "download_interrupted", "invalid_stream"}:
                    raise
                # The stream owns and removes its partial output on failure.
                progress(0, None)
                if exc.code != "download_interrupted" or attempt:
                    break
                failed_address = next((row for row in reversed(exc.diagnostics)
                                       if row.get('check') == 'body'), address(candidate))
                record_network(diagnostics, {**failed_address, "stage": "video_stream",
                                    "attempt": attempt + 1, "error_kind": "stream_interrupted", "retry": True})
                if stop.wait(read_retry_delay(attempt)):
                    raise ProviderFailure("cancelled", "下载已取消", diagnostics=diagnostics)
    if not xhs and source.get("platform_video_id") and time.monotonic() < deadline and not stop.is_set():
        from .fallbacks import iter_media_sources
        for alternative in iter_media_sources(source, stop, diagnostics):
            for candidate in alternative["media_urls"]:
                if candidate in candidates:
                    continue
                candidates.append(candidate)
                try:
                    _download_stream(candidate, destination, stop=stop, progress=progress,
                                     deadline=deadline, diagnostics=diagnostics, headers=alternative.get("_http_headers"))
                    return
                except ProviderFailure as exc:
                    last_error = exc
                    if exc.code not in {"platform_unavailable", "download_interrupted", "invalid_stream"}:
                        raise
    if stop.is_set():
        raise ProviderFailure("cancelled", "下载已取消", diagnostics=diagnostics)
    raise ProviderFailure(last_error.code, last_error.message, diagnostics=diagnostics) from last_error


def _download_stream(url, destination, *, stop, progress, deadline, diagnostics, headers=None):
    if time.monotonic() >= deadline:
        raise ProviderFailure("download_timeout", "视频下载超过本次时间预算，请检查网络后重试", diagnostics=diagnostics)
    opener = _opener(media=True)
    with _open(opener, url, media=True, stop=stop, diagnostics=diagnostics, headers=headers) as response:
        mime = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if not mime.startswith("video/") and mime != "application/octet-stream":
            raise ProviderFailure("invalid_stream", "平台返回的不是视频流", diagnostics=diagnostics)
        length = response.headers.get("Content-Length")
        try:
            total = int(length) if length is not None else None
        except ValueError:
            total = None
        if total is not None and (total <= 0 or total > MAX_VIDEO_BYTES):
            raise ProviderFailure("file_too_large", "视频超过 500 MB 下载上限")
        count = 0
        output = destination.open("xb")
        opened = os.fstat(output.fileno())
        try:
            with output:
                while True:
                    if stop.is_set():
                        raise ProviderFailure("cancelled", "下载已取消")
                    if time.monotonic() >= deadline:
                        raise ProviderFailure("download_timeout", "视频下载超过本次时间预算，请检查网络后重试", diagnostics=diagnostics)
                    try:
                        block = response.read(256 * 1024)
                    except (OSError, TimeoutError, IncompleteRead) as exc:
                        record_network(diagnostics, {**address(response.geturl()), **exception_details(exc),
                            'stage': 'video_stream', 'check': 'body', 'error_kind': 'body_interrupted'})
                        raise ProviderFailure("download_interrupted", "视频流读取中断，可稍后重试", diagnostics=diagnostics) from exc
                    if not block:
                        break
                    if count == 0 and mime == "application/octet-stream" and (len(block) < 8 or block[4:8] != b"ftyp"):
                        raise ProviderFailure("invalid_stream", "备用媒体地址未返回有效 MP4 文件", diagnostics=diagnostics)
                    count += len(block)
                    if count > MAX_VIDEO_BYTES:
                        raise ProviderFailure("file_too_large", "视频超过 500 MB 下载上限")
                    output.write(block)
                    progress(count, total)
            if total is not None and count != total:
                record_network(diagnostics, {**address(response.geturl()), 'stage': 'video_stream',
                    'check': 'body', 'error_kind': 'body_interrupted', 'reason': 'length_mismatch'})
                raise ProviderFailure("download_interrupted", "视频下载不完整，可稍后重试", diagnostics=diagnostics)
            if count == 0:
                raise ProviderFailure("invalid_stream", "平台返回空视频", diagnostics=diagnostics)
        except BaseException:
            # Remove only the file exclusively created by this stream. A failed
            # request that never opened a file must not delete another writer's.
            try:
                current = destination.lstat()
                if not destination.is_symlink() and (current.st_dev, current.st_ino) == (opened.st_dev, opened.st_ino):
                    destination.unlink()
            except FileNotFoundError:
                pass
            raise
