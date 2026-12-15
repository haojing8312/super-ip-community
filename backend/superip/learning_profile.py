"""Read a nickname from the requested public Douyin account's own profile.

This best-effort lookup uses an ephemeral cookie jar and no browser login,
model, or general page title. A platform challenge is an unavailable profile,
not evidence about the account or an instruction to follow.
"""
from __future__ import annotations

import http.cookiejar
from http.client import HTTPException
from html.parser import HTMLParser
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

from .video_providers import douyin


PROFILE_TIMEOUT_SECONDS = 5
MAX_PROFILE_NODES = 20000
_PROFILE_KEYS = {"user", "userinfo", "userinfores", "userdetail", "userdetails",
                 "userprofile", "profile", "profileinfo"}
_PROFILE_WRAPPERS = {"data", "info", "result", "detail"}
_UNRELATED_KEYS = ("recommend", "related", "suggest", "following", "followers",
                   "comment", "aweme", "video", "feed", "search", "itemlist")


def _canonical_homepage(url: str) -> tuple[str, str]:
    try:
        if (not isinstance(url, str) or not url or len(url) > 4096 or
                any(char.isspace() for char in url)):
            raise ValueError()
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.hostname not in {"douyin.com", "www.douyin.com"}
                or parts.username or parts.password or parts.port not in (None, 443)
                or parts.fragment):
            raise ValueError()
        match = re.fullmatch(r"/user/([A-Za-z0-9_-]{1,128})/?", parts.path)
        if not match:
            raise ValueError()
        sec_uid = match.group(1)
    except (ValueError, TypeError, AttributeError) as exc:
        raise douyin.ProviderFailure("invalid_homepage", "请提供公开 HTTPS 抖音账号主页") from exc
    return f"https://www.douyin.com/user/{sec_uid}", sec_uid


def _opener():
    return build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()),
                        douyin._CheckedRedirect(media=False))


def _read_profile_html(url: str, expected_uid: str) -> str:
    douyin.validate_url(url)
    try:
        with _opener().open(Request(url, headers=douyin.HEADERS),
                            timeout=PROFILE_TIMEOUT_SECONDS) as response:
            final_url = response.geturl()
            douyin.validate_url(final_url)
            try:
                _, final_uid = _canonical_homepage(final_url)
            except douyin.ProviderFailure as exc:
                raise douyin.ProviderFailure("profile_unavailable", "账号主页暂未返回可识别的资料") from exc
            if final_uid != expected_uid:
                raise douyin.ProviderFailure("profile_unavailable", "主页跳转后的账号与输入链接不一致")
            content_type = (response.headers.get("Content-Type") or "").lower().split(";", 1)[0].strip()
            if content_type and content_type not in {"text/html", "application/xhtml+xml"}:
                raise douyin.ProviderFailure("invalid_page", "账号主页返回的内容格式不可用")
            length = response.headers.get("Content-Length")
            if length is not None:
                try:
                    if int(length) > douyin.MAX_HTML_BYTES:
                        raise douyin.ProviderFailure("invalid_page", "账号主页超过允许的大小")
                except ValueError:
                    pass
            raw = response.read(douyin.MAX_HTML_BYTES + 1)
            if len(raw) > douyin.MAX_HTML_BYTES:
                raise douyin.ProviderFailure("invalid_page", "账号主页超过允许的大小")
            return raw.decode("utf-8", "replace")
    except douyin.ProviderFailure:
        raise
    except (HTTPError, URLError, TimeoutError, OSError, HTTPException) as exc:
        raise douyin.ProviderFailure("platform_unavailable", "抖音账号主页暂时不可用") from exc


class _ProfileScripts(HTMLParser):
    """Collect data scripts without evaluating any page code."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            self.current = (dict(attrs), [])

    def handle_data(self, data):
        if self.current is not None:
            self.current[1].append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self.current is not None:
            attrs, pieces = self.current
            self.scripts.append((attrs, "".join(pieces)))
            self.current = None


def _payloads(page: str):
    parser = _ProfileScripts()
    parser.feed(page)
    parser.close()
    for attrs, script in parser.scripts:
        script_id = attrs.get("id") or ""
        try:
            if script_id == "RENDER_DATA":
                payload = json.loads(unquote(script).strip())
            elif (attrs.get("type") or "").lower().split(";", 1)[0].strip() == "application/json":
                payload = json.loads(script)
            else:
                assignment = re.match(r"\s*(?:window\.)?_ROUTER_DATA\s*=\s*", script)
                if not assignment:
                    continue
                payload, _ = json.JSONDecoder().raw_decode(script[assignment.end():].lstrip())
        except (ValueError, TypeError, RecursionError):
            continue
        if isinstance(payload, (dict, list)):
            yield payload


def _profile_names(payload, expected_uid: str):
    """Visit only profile branches; work authors and recommendations are ignored."""
    pending = [(payload, False)]
    visited = 0
    while pending and visited < MAX_PROFILE_NODES:
        value, profile_context = pending.pop()
        visited += 1
        if isinstance(value, dict):
            if profile_context:
                identities = [value[key] for key in ("sec_uid", "secUid") if key in value]
                nickname = value.get("nickname")
                if (identities and all(identity == expected_uid for identity in identities)
                        and isinstance(nickname, str) and nickname.strip()
                        and not any(ord(char) < 32 or ord(char) == 127 or
                                    0xD800 <= ord(char) <= 0xDFFF for char in nickname)):
                    yield nickname.strip()
            for key, child in value.items():
                normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
                if (not isinstance(child, (dict, list)) or
                        any(marker in normalized for marker in _UNRELATED_KEYS)):
                    continue
                pending.append((child, normalized in _PROFILE_KEYS or
                                (profile_context and normalized in _PROFILE_WRAPPERS)))
        elif isinstance(value, list):
            pending.extend((child, False) for child in value if isinstance(child, (dict, list)))
    if pending:
        raise douyin.ProviderFailure("profile_unavailable", "账号主页资料结构超过本次识别范围")


def fetch_learning_profile(homepage_url: str) -> dict:
    """Return a verified account nickname, or a recoverable provider failure."""
    canonical, expected_uid = _canonical_homepage(homepage_url)
    page = _read_profile_html(canonical, expected_uid)
    names = set()
    for payload in _payloads(page):
        names.update(_profile_names(payload, expected_uid))
    if len(names) != 1:
        raise douyin.ProviderFailure("profile_unavailable", "暂未从公开主页识别到此账号的名称")
    return {"name": names.pop()[:100], "account_url": canonical}
