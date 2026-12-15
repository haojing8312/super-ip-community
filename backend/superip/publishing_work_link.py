"""Associate an ambiguous submission only after account-bound platform proof.

The supplied link identifies a candidate, never a publication result. This path
only reads the platform and cannot upload, submit, or unlock a retry.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import http.client
import ipaddress
import json
import math
import re
import socket
import ssl
import time
from urllib.parse import urljoin, urlsplit

from fastapi import Depends
from pydantic import Field

from .ip_profile import StrictInput


_HOSTS = {"v.douyin.com", "www.douyin.com", "iesdouyin.com", "www.iesdouyin.com"}
_WORK = r"([1-9][0-9]{9,24})"


class WorkLinkInput(StrictInput):
    expected_version: int = Field(ge=1)
    snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    work_url: str = Field(min_length=10, max_length=4096)


def _error(code, message, status=409):
    from .publishing import PublishingError
    return PublishingError(code, message, status)


def _address(url):
    try:
        address = urlsplit(url)
        if (address.scheme != "https" or address.hostname not in _HOSTS
                or address.username is not None or address.password is not None or address.port not in (None, 443)
                or address.fragment or "\\" in url or any(ord(c) < 33 for c in url)):
            raise ValueError()
        if address.hostname == "v.douyin.com":
            valid = re.fullmatch(r"/[A-Za-z0-9_-]{1,100}/?", address.path)
        else:
            prefix = r"/video/" if address.hostname == "www.douyin.com" else r"/share/video/"
            valid = re.fullmatch(prefix + _WORK + r"/?", address.path)
        if not valid:
            raise ValueError()
        return address
    except ValueError:
        raise _error("invalid_work_link", "请粘贴这条抖音作品的分享链接。", 400) from None


def _fetch_redirect(url, timeout):
    """Read headers only, pin the connection to validated public DNS addresses.

    No platform credentials, proxies, response body, or automatic redirects are
    used. TLS still validates the official hostname instead of the pinned IP.
    """
    address = _address(url)
    addresses = socket.getaddrinfo(address.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise _error("unsafe_work_link", "作品链接暂时无法安全打开，请复制抖音作品的完整链接后重试。", 400)

    class PinnedConnection(http.client.HTTPSConnection):
        def connect(self):
            raw = socket.create_connection((addresses[0][4][0], 443), timeout=timeout)
            try:
                self.sock = self._context.wrap_socket(raw, server_hostname=address.hostname)
            except BaseException:
                raw.close()
                raise

    connection = PinnedConnection(address.hostname, timeout=timeout, context=ssl.create_default_context())
    try:
        path = address.path + (("?" + address.query) if address.query else "")
        connection.request("GET", path, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"})
        response = connection.getresponse()
        return response.status, response.getheader("Location")
    finally:
        connection.close()


def resolve_work_url(source, *, guard=lambda: None, fetch=None):
    candidates = list(dict.fromkeys(match.group(0).rstrip('.,;!?:)]}>，。；！？：）】')
        for match in re.finditer(r"https?://[^\s<>]+", source)))
    if len(candidates) != 1:
        raise _error("invalid_work_link", "请只粘贴一条抖音作品链接或含有该链接的分享文案。", 400)
    current, deadline = candidates[0], time.monotonic() + 25
    fetch = fetch or _fetch_redirect
    visited = set()
    for _ in range(5):
        guard()
        address = _address(current)
        if address.hostname != "v.douyin.com":
            return address.path.rstrip("/").rsplit("/", 1)[-1]
        remaining = deadline - time.monotonic()
        if current in visited or remaining <= 0:
            break
        visited.add(current)
        try:
            status, location = fetch(current, min(8, remaining))
        except (OSError, http.client.HTTPException):
            raise _error("work_link_unavailable", "抖音分享链接暂时无法打开，请稍后重试或使用作品完整链接。", 502) from None
        if status not in {301, 302, 303, 307, 308} or not isinstance(location, str) or len(location) > 4096:
            break
        # Validate every next hop before it can be requested, including a
        # relative redirect that attempts to leave the official work paths.
        current = urljoin(current, location)
    raise _error("work_link_unavailable", "抖音分享链接暂时无法解析，请打开作品后复制完整链接。", 502)


def read_linked_work(service, user_id, account_id, account_uid, work_id):
    from .browser_publish_platforms import observe_identity, wait_identity
    from .publishing_native.receipts import read_douyin_work

    updates = getattr(service, "connector_updates", None)
    if updates is not None:
        manager = updates.manager
        # Pin the reader for this verification. A concurrent component update
        # cannot alter the interpretation halfway through reading one work.
        read_douyin_work = manager.load(manager.snapshot("douyin")).read_douyin_work

    def guard():
        service._auth(user_id)
        if service.closing_requested.is_set():
            raise _error("service_stopping", "工作台正在退出，请重新打开后操作。")

    with service.browser_accounts.session(user_id, account_id) as (page, account):
        if account.get("platform") != "douyin" or str(account.get("uid")) != account_uid:
            raise _error("account_mismatch", "发布账号已变化，请刷新账号后重新核对。")
        guard()
        observed = observe_identity(page, "douyin")
        page.goto("https://creator.douyin.com/creator-micro/content/manage", wait_until="domcontentloaded", timeout=45000)
        actual = wait_identity(page, "douyin", observed, guard)
        if not actual or str(actual.get("uid")) != account_uid:
            raise _error("platform_login_required", "请先重新登录这个抖音账号，再核对作品。")
        return read_douyin_work(page, work_id, account_uid, guard)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _proof(data, batch, target, account_uid, work_id):
    from .browser_publish_platforms import _normalized_text
    from .publishing_native.receipts import visible_douyin_work
    if visible_douyin_work({"status_code": 0, "aweme_detail": data}, work_id, account_uid) is None:
        raise _error("work_unverified", "暂时无法确认这条作品属于当前账号且已发布，请在抖音检查后重试。")
    text = lambda value: re.sub(r"\s+", "", _normalized_text(value, rich=True))
    title, body, description = target.get("title"), target.get("body"), data.get("desc")
    if (not isinstance(title, str) or not title.strip() or not isinstance(body, str)
            or not isinstance(description, str) or text(description) != text(title + " " + body)):
        raise _error("work_content_mismatch", "链接中的作品内容与这条发布记录不同，请检查是否复制了正确作品。")
    submitted = target.get("submitted_at_epoch")
    if not _number(submitted):
        try:
            moment = datetime.fromisoformat(batch.get("confirmed_at", ""))
            submitted = moment.timestamp() if moment.tzinfo is not None else None
        except (ValueError, TypeError):
            submitted = None
    created = data.get("create_time")
    if not _number(submitted) or not _number(created):
        raise _error("work_time_unverified", "暂时无法核对这条作品的发布时间，请在抖音查看原作品。")
    if not submitted - 120 <= created <= submitted + 1800:
        raise _error("work_time_mismatch", "这条作品的发布时间与原记录不符，请检查是否复制了正确作品。")
    expected_duration = (batch.get("video_metadata") or {}).get("duration")
    video = data.get("video")
    duration = video.get("duration") if isinstance(video, dict) else None
    if _number(expected_duration):
        if not _number(duration):
            raise _error("work_duration_unverified", "暂时无法核对作品时长，请稍后重试。")
        if abs(duration / 1000 - expected_duration) > max(1.5, expected_duration * .01):
            raise _error("work_duration_mismatch", "链接中的视频时长与原视频不同，请检查是否复制了正确作品。")
    return {"work_id": work_id, "created_at_epoch": created,
        **({"duration_ms": duration} if _number(duration) else {}),
        "content_sha256": hashlib.sha256(text(description).encode()).hexdigest()}


def _owned_state(db, user_id, batch_id, target_id, body):
    from .publishing import ACTIVE_STATES, BROWSER_REGION
    row = db.execute("SELECT value FROM publishing_batches WHERE id=? AND user_id=?", (batch_id, user_id)).fetchone()
    target_row = db.execute("SELECT value FROM publishing_targets WHERE id=? AND batch_id=? AND user_id=?",
        (target_id, batch_id, user_id)).fetchone()
    if not row or not target_row:
        raise _error("not_found", "发布记录不存在。", 404)
    batch, target = json.loads(row["value"]), json.loads(target_row["value"])
    if batch["version"] != body.expected_version or batch["snapshot_hash"] != body.snapshot_hash:
        raise _error("version_conflict", "发布记录已变化，请刷新后重新核对。")
    if batch.get("provider_region") != BROWSER_REGION or batch["status"] in ACTIVE_STATES | {"scheduled"}:
        raise _error("resolution_unavailable", "这条记录仍可能继续提交，请先等待提交结束。")
    if (target.get("platform") != "douyin" or target["status"] != "unknown"
            or any(target.get(key) for key in ("work_id", "task_id", "record_id", "status_conflict"))):
        raise _error("resolution_unavailable", "这条记录已有明确结果或平台编号，请按原记录核对。")
    account = db.execute("SELECT id,platform,uid FROM publishing_browser_accounts WHERE id=? AND user_id=?",
        (target["account_id"], user_id)).fetchone()
    if not account or account["platform"] != "douyin" or not account["uid"]:
        raise _error("account_not_found", "请先登录原发布记录中的抖音账号。")
    return batch, target, dict(account)


def resolve_work_link(service, user_id, batch_id, target_id, body, *, verifier=None, resolver=None):
    from .browser_publish_platforms import BrowserPublishError
    from .publishing import PublishingError, encoded, now
    service._auth(user_id)
    lock = service.refresh_locks[hash(batch_id) % len(service.refresh_locks)]
    with lock:
        with service.store.transaction() as db:
            batch, target, account = _owned_state(db, user_id, batch_id, target_id, body)
        guard = lambda: service._auth(user_id)
        work_id = (resolver or resolve_work_url)(body.work_url, guard=guard)
        if not isinstance(work_id, str) or not re.fullmatch(_WORK, work_id):
            raise _error("invalid_work_link", "作品链接未包含有效的作品编号。", 400)
        try:
            data = (verifier or read_linked_work)(service, user_id, account["id"], str(account["uid"]), work_id)
        except (PublishingError, BrowserPublishError):
            raise
        except Exception:
            raise _error("work_unavailable", "抖音作品暂时无法读取，原发布记录已保留，请稍后重试。", 502) from None
        proof = _proof(data, batch, target, str(account["uid"]), work_id)
        with service.outbound_lock, service.session_lock:
            service._auth(user_id)
            with service.store.transaction() as db:
                # Serialize the compare-and-update across service instances too.
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                fresh, current, current_account = _owned_state(db, user_id, batch_id, target_id, body)
                if current != target or current_account != account or fresh != batch:
                    raise _error("version_conflict", "发布记录或账号已变化，请刷新后重新核对。")
                for row in db.execute("SELECT value FROM publishing_targets WHERE user_id=? AND id<>?", (user_id, target_id)):
                    other = json.loads(row["value"])
                    if other.get("platform") == "douyin" and str(other.get("work_id")) == work_id:
                        raise _error("work_already_linked", "这条抖音作品已对应另一条发布记录，请查看原记录。")
                stamp = now()
                proof.update(source="douyin_public_work", verified_at=stamp)
                current.update(status="published", work_id=work_id, work_url="https://www.douyin.com/video/" + work_id,
                    error=None, message="已确认这条视频在抖音发布成功。", checked_at=stamp, verified_work=proof)
                db.execute("UPDATE publishing_targets SET status='published',value=? WHERE id=? AND user_id=?",
                    (encoded(current), target_id, user_id))
                fresh.update(version=fresh["version"] + 1, updated_at=stamp)
                if fresh["status"] in {"unknown", "failed"}:
                    # Target states now explain the outcome accurately. Keep
                    # independent account errors and any paused queue intact.
                    fresh.update(status="submitted", error=None)
                db.execute("UPDATE publishing_batches SET status=?,version=?,value=?,updated_at=? WHERE id=? AND user_id=?",
                    (fresh["status"], fresh["version"], encoded(fresh), stamp, batch_id, user_id))
                db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                    (batch_id, target_id, "platform_work_verified", encoded({"status": "published", "work_id": work_id,
                        "previous_status": "unknown", "user_id": user_id, **proof}), stamp))
    return service.get(user_id, batch_id)


def register_work_link(router, app, authenticated, invoke):
    @router.post("/batches/{batch_id}/targets/{target_id}/verify-work")
    def verify_work(batch_id: str, target_id: str, body: WorkLinkInput, auth=Depends(authenticated)):
        return {"batch": invoke(lambda user_id: resolve_work_link(
            app.state.publishing, user_id, batch_id, target_id, body), auth)}
