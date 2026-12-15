"""Account-scoped, durable video publishing through AiToEarn.

Preparing a batch is local. Only confirm queues external upload and Flow creation.
The first Flow call is recorded before it is sent; a missing acknowledgement is
never retried automatically because AiToEarn has no documented idempotency key.
"""
from __future__ import annotations

import base64
import binascii
from collections import OrderedDict
from contextlib import ExitStack
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any
from urllib.parse import urlsplit
import uuid

from fastapi import APIRouter, Depends, Query, Response
from .business_number_store import assign_number
from .local_files import file_route
from .read_timing import measure

from fastapi.responses import FileResponse
from pydantic import Field, field_validator

from .integrations import IntegrationError
from .aitoe_publish import AiToEarnPublishError
from .ip_profile import StrictInput
from .media import load_config
from .media_runner import MediaFailure, child_options, verify_video_decode
from .browser_publish_platforms import REGION as BROWSER_REGION, BrowserPublishError
from .browser_publish_accounts import BrowserAccounts, BrowserCatalogClient


MAX_COVER_BYTES = 10 * 1024 * 1024
MAX_COVER_DIMENSION = 8192
MAX_COVER_PIXELS = 40_000_000
MAX_BATCH_COVER_BYTES = 50 * 1024 * 1024
MAX_TARGETS = 20
MAX_ACTIVE_DRAFTS = 5
MAX_ACTIVE_DRAFT_BYTES = 12 * 1024 * 1024 * 1024
MIN_FREE_AFTER_COPY = 1024 * 1024 * 1024
ACTIVE_STATES = {"queued", "uploading", "creating_flow"}
REMOTE_STATES = {"draft", "queued", "submitted", "processing", "needs_user_action", "published", "failed", "unknown", "cancelled"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def encoded(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_cover(path: Path, mime: str, ffprobe: str, ffmpeg: str) -> dict:
    """Read dimensions and decode the complete still image before freezing it."""
    try:
        probe = subprocess.run([ffprobe or "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,codec_name", "-of", "json", str(path)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
            shell=False, **child_options())
        if probe.returncode:
            raise ValueError()
        streams = json.loads(probe.stdout).get("streams")
        if not isinstance(streams, list) or len(streams) != 1 or not isinstance(streams[0], dict):
            raise ValueError()
        stream = streams[0]
        width, height = stream.get("width"), stream.get("height")
        codec = stream.get("codec_name")
        if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
            raise ValueError()
        if width > MAX_COVER_DIMENSION or height > MAX_COVER_DIMENSION or width * height > MAX_COVER_PIXELS:
            raise PublishingError("cover_too_large", "封面像素过大，请压缩到 8192 像素以内后重试", 409)
        if codec != ("png" if mime == "image/png" else "mjpeg"):
            raise ValueError()
        decoded = subprocess.run([ffmpeg or "ffmpeg", "-v", "error", "-xerror", "-i", str(path),
            "-frames:v", "1", "-f", "null", "-"], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
            check=False, shell=False, **child_options())
        if decoded.returncode:
            raise ValueError()
        return {"width": width, "height": height, "size": path.stat().st_size, "mime": mime}
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        raise PublishingError("invalid_cover", "封面无法完整解码，请选择有效的 JPEG 或 PNG 图片", 409) from None


class PublishingError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, details=None):
        self.code, self.message, self.status = code, message, status
        self.details = details
        super().__init__(message)


class PublishTargetInput(StrictInput):
    platform: str = Field(min_length=1, max_length=100)
    account_id: str = Field(min_length=1, max_length=200)
    title: str | None = Field(default=None, max_length=500)
    body: str | None = Field(default=None, max_length=20000)
    cover_data_url: str | None = None
    option: dict[str, Any] = Field(default_factory=dict)

    @field_validator("platform", "account_id")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("blank target")
        return value.strip()


class PublishCreateInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=64)
    media_job_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=500)
    body: str = Field(default="", max_length=20000)
    cover_data_url: str | None = None
    publish_at: str | None = Field(default=None, max_length=64)
    targets: list[PublishTargetInput] = Field(min_length=1, max_length=MAX_TARGETS)
    workflow_run_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("request_id")
    @classmethod
    def valid_uuid(cls, value: str) -> str:
        try:
            return str(uuid.UUID(value))
        except ValueError as exc:
            raise ValueError("request_id must be a UUID") from exc

    @field_validator("media_job_id", "title")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("blank field")
        return value.strip()


class PublishConfirmInput(StrictInput):
    expected_version: int = Field(ge=1)
    snapshot_hash: str = Field(min_length=64, max_length=64)
    confirm: bool


class PublishRetryInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=64)
    target_ids: list[str] = Field(min_length=1, max_length=MAX_TARGETS)

    @field_validator("request_id")
    @classmethod
    def valid_uuid(cls, value: str) -> str:
        try:
            return str(uuid.UUID(value))
        except ValueError as exc:
            raise ValueError("request_id must be a UUID") from exc


class PublishDiscardInput(StrictInput):
    confirm: bool


class PublishManyInput(StrictInput):
    items: list[PublishCreateInput] = Field(min_length=1, max_length=5)


class PublishManyConfirmItem(PublishConfirmInput):
    batch_id: str = Field(min_length=1, max_length=64)


class PublishManyConfirmInput(StrictInput):
    items: list[PublishManyConfirmItem] = Field(min_length=1, max_length=5)


class BrowserGroupInput(StrictInput):
    group: str = Field(max_length=40)


class PublishDraftTargetInput(StrictInput):
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(max_length=500)
    body: str = Field(max_length=20000)
    option: dict[str, Any] = Field(default_factory=dict)


class PublishDraftUpdateInput(StrictInput):
    expected_version: int = Field(ge=1)
    snapshot_hash: str = Field(min_length=64, max_length=64)
    targets: list[PublishDraftTargetInput] = Field(min_length=1, max_length=MAX_TARGETS)
    publish_at: str | None = Field(default=None, max_length=64)


class PublishControlInput(StrictInput):
    action: str
    expected_version: int = Field(ge=1)
    confirm: bool


class BrowserLoginInput(StrictInput):
    account_id: str | None = Field(default=None, max_length=200)
    platform: str = Field(min_length=1, max_length=30)


def _cover_bytes(data_url: str) -> tuple[bytes, str]:
    if not isinstance(data_url, str) or len(data_url) > (MAX_COVER_BYTES * 4 // 3 + 100):
        raise PublishingError("invalid_cover", "封面不得超过 10 MiB")
    prefix, separator, raw = data_url.partition(",")
    mime = {"data:image/jpeg;base64": "image/jpeg", "data:image/png;base64": "image/png"}.get(prefix.lower())
    if not separator or not mime:
        raise PublishingError("invalid_cover", "封面须为 JPEG 或 PNG 图片")
    try:
        content = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise PublishingError("invalid_cover", "封面图片数据无效") from None
    if not content or len(content) > MAX_COVER_BYTES:
        raise PublishingError("invalid_cover", "封面不得超过 10 MiB")
    if mime == "image/jpeg" and not content.startswith(b"\xff\xd8\xff"):
        raise PublishingError("invalid_cover", "JPEG 封面数据无效")
    if mime == "image/png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise PublishingError("invalid_cover", "PNG 封面数据无效")
    return content, mime


def _public_batch(value: dict, targets: list[dict], events: list[dict] | None = None) -> dict:
    public = {key: value.get(key) for key in (
        "id", "request_id", "media_job_id", "status", "version", "snapshot_hash",
        "title", "body", "created_at", "updated_at", "preview_url", "cover_url",
        "checks", "flow_id", "error", "parent_batch_id", "retry_of_target_ids",
        "media_released", "publish_at", "confirmed_at") if key in value}
    private_target_keys = {"cover_path", "cover_sha256", "cover_mime", "cover_metadata"}
    public["targets"] = [{key: item for key, item in target.items() if key not in private_target_keys}
        for target in targets]
    public["provider"] = "browser" if value.get("provider_region") == BROWSER_REGION else "aitoearn"
    if events is not None:
        public["events"] = events
    counts = {status: sum(target["status"] == status for target in targets) for status in REMOTE_STATES}
    public["counts"] = counts
    if any((t.get("moderation") or {}).get("state") in {"rejected", "restricted", "removed"} for t in targets):
        display = {}
        for target in targets:
            state = (target.get("moderation") or {}).get("state")
            key = "moderation_" + state if state in {"rejected", "restricted", "removed"} else target["status"]
            display[key] = display.get(key, 0) + 1
        public["display_counts"] = display
    return public


class PublishService:
    def __init__(self, store, data_dir, integrations, media, auth_check, transport=None, session_lock=None, manual_only=False):
        self.manual_only = manual_only
        self.store, self.integrations, self.media = store, integrations, media
        self.auth_check, self.transport = auth_check, transport
        self.root = (Path(data_dir) / "publishing").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="superip-publishing")
        self.recheck_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="superip-publishing-recheck")
        self.stop = threading.Event()
        self.closing_requested = threading.Event()
        self.outbound_lock = threading.RLock()
        self.session_lock = session_lock or threading.RLock()
        self.refresh_locks = [threading.RLock() for _ in range(32)]
        self.prepare_lock = threading.RLock()
        self.catalog_lock = threading.Lock()
        self.catalog_snapshots = OrderedDict()
        self.browser_accounts = BrowserAccounts(store, self._auth, self.closing_requested)
        from .publishing_handoff import OfficialHandoffs
        self.handoffs = OfficialHandoffs(self)
        from .publishing_connector_service import PublishingConnectorService
        self.connector_updates = PublishingConnectorService(self.root, self._auth)
        self._recover_discard()
        self._recover()
        if not self.manual_only:
            self._schedule_rechecks()
        from .publishing_queue import PublishingQueue
        self.queue = PublishingQueue(self)
        self.queue.start()

    def close(self):
        self.closing_requested.set()
        with self.outbound_lock:
            self.stop.set()
        self.queue.close()
        self.handoffs.close()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.recheck_pool.shutdown(wait=True, cancel_futures=True)
        self.connector_updates.close()
        self.browser_accounts.close()

    def _recover(self):
        """Preserve ambiguous Flow calls and require renewed consent after restart."""
        with self.store.transaction() as db:
            for row in db.execute("SELECT id,status,value FROM publishing_batches WHERE status IN ('queued','uploading','creating_flow')"):
                value = json.loads(row["value"])
                if value.get("provider_region") == BROWSER_REGION:
                    value.update(status="paused_auth", updated_at=now(),
                                 error={"code": "session_recheck_required", "message": "服务中断，未提交账号需重新确认；已提交账号不会重发"})
                    db.execute("UPDATE publishing_batches SET status=?,value=?,updated_at=? WHERE id=?",
                               (value["status"], encoded(value), value["updated_at"], row["id"]))
                    for target_row in db.execute("SELECT id,value FROM publishing_targets WHERE batch_id=?", (row["id"],)).fetchall():
                        target = json.loads(target_row["value"])
                        attempted = db.execute("SELECT id FROM publishing_attempts WHERE batch_id=? AND kind=? LIMIT 1",
                            (row["id"], "browser_submit:" + target_row["id"])).fetchone()
                        if attempted and target["status"] in {"queued", "unknown"}:
                            target.update(status="unknown", error="提交时服务中断，请先核对平台作品，禁止重复发布")
                            db.execute("UPDATE publishing_targets SET status=?,value=? WHERE id=?", ("unknown", encoded(target), target_row["id"]))
                    continue
                attempt = db.execute(
                    "SELECT id FROM publishing_attempts WHERE batch_id=? AND kind='create_flow' ORDER BY created_at DESC LIMIT 1",
                    (row["id"],),
                ).fetchone()
                value["status"] = ("submitted" if value.get("flow_id") else
                    "unknown" if attempt else "paused_auth")
                value["updated_at"] = now()
                value["error"] = (None if value["status"] == "submitted" else
                    {"code": "result_unknown" if value["status"] == "unknown" else "session_recheck_required",
                     "message": "平台提交结果待核对，请勿重复发布" if value["status"] == "unknown" else "服务重启后需重新登录并确认发布"})
                db.execute("UPDATE publishing_batches SET status=?,value=?,updated_at=? WHERE id=?",
                    (value["status"], encoded(value), value["updated_at"], row["id"]))
                if value["status"] == "unknown":
                    for target_row in db.execute("SELECT id,value FROM publishing_targets WHERE batch_id=?", (row["id"],)).fetchall():
                        target = json.loads(target_row["value"])
                        if target["status"] in ("draft", "queued"):
                            target.update(status="unknown", error="平台提交结果待核对，请勿重复发布")
                            db.execute("UPDATE publishing_targets SET status=?,value=? WHERE id=?",
                                ("unknown", encoded(target), target_row["id"]))
                db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                    (row["id"], None, value["status"], encoded(value["error"]), now()))

    def _recover_discard(self):
        """Resolve crashes during draft discard or explicit media release."""
        for staged in self.root.iterdir():
            kind = "discard" if staged.name.startswith(".discard-") else (
                "released" if staged.name.startswith(".released-") else None)
            if kind is None or staged.is_symlink() or not staged.is_dir():
                continue
            prefix = f".{kind}-"
            try:
                batch_id = str(uuid.UUID(staged.name[len(prefix):len(prefix) + 36]))
            except ValueError:
                continue
            if not staged.name.startswith(f"{prefix}{batch_id}-") or staged.resolve().parent != self.root:
                continue
            original = (self.root / batch_id).resolve()
            if original.parent != self.root:
                continue
            row = self.store.one("SELECT status,value FROM publishing_batches WHERE id=?", (batch_id,))
            restore = (row and not original.exists() and (
                (kind == "discard" and row["status"] == "draft") or
                (kind == "released" and not json.loads(row["value"]).get("media_released"))))
            if restore:
                try:
                    staged.rename(original)
                except OSError:
                    pass
            else:
                shutil.rmtree(staged, ignore_errors=True)
        with self.store.transaction() as db:
            for row in db.execute("SELECT id,value FROM publishing_batches WHERE status='draft'").fetchall():
                value = json.loads(row["value"])
                folder = (self.root / row["id"]).resolve()
                video, cover = Path(value.get("video_path", "")), Path(value.get("cover_path", ""))
                if folder.parent == self.root and folder.is_dir() and video.is_file() and cover.is_file():
                    continue
                value.update(status="failed", error={"code": "media_unavailable",
                    "message": "草稿素材已丢失，请重新准备发布"}, updated_at=now())
                db.execute("UPDATE publishing_batches SET status=?,value=?,updated_at=? WHERE id=?",
                    ("failed", encoded(value), value["updated_at"], row["id"]))
                for target_row in db.execute("SELECT id,value FROM publishing_targets WHERE batch_id=?",
                        (row["id"],)).fetchall():
                    target = json.loads(target_row["value"])
                    target.update(status="failed", error="草稿素材已丢失，请重新准备发布")
                    db.execute("UPDATE publishing_targets SET status=?,value=? WHERE id=?",
                        ("failed", encoded(target), target_row["id"]))
                db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                    (row["id"], None, "draft_media_missing", encoded(value["error"]), now()))

    def _schedule_rechecks(self):
        """After a restart, query acknowledged Flow IDs when this session still permits it."""
        rows = self.store.all("SELECT id,user_id,value FROM publishing_batches WHERE status='submitted' "
            "ORDER BY created_at DESC LIMIT 20")
        for row in rows:
            value = json.loads(row["value"])
            if not value.get("flow_id") and value.get("provider_region") != BROWSER_REGION:
                continue
            pending = self.store.one("SELECT id FROM publishing_targets WHERE batch_id=? "
                "AND status IN ('queued','submitted','processing','needs_user_action','unknown') LIMIT 1", (row["id"],))
            if pending:
                self.recheck_pool.submit(self._refresh_after_restart, row["user_id"], row["id"])

    def _refresh_after_restart(self, user_id: str, batch_id: str):
        if self.stop.is_set():
            return
        try:
            self.refresh(user_id, batch_id)
        except PublishingError:
            # The user can refresh explicitly after signing in or fixing the Key.
            return

    def require_legacy_execution(self, user_id):
        self._auth(user_id)
        if self.manual_only:
            raise PublishingError('manual_publishing_required', '新版使用人工发布清单，请前往官方页面发布；旧记录保留，可登记实际结果', 409)

    def _auth(self, user_id: str):
        try:
            summary = self.auth_check()
            if not isinstance(summary, dict) or str(summary.get("user", {}).get("id")) != user_id:
                raise PublishingError("session_changed", "当前工作台账号已改变，请重新登录", 403)
        except PublishingError:
            raise
        except Exception as exc:
            status, code = getattr(exc, "status", None), getattr(exc, "code", None)
            messages = {
                "login_required": "请先在工作台登录",
                "invalid_session": "会话已失效，请重新登录",
                "account_disabled": "账号已停用，请联系管理员",
            }
            if status in (401, 403) and code in messages:
                raise PublishingError(code, messages[code], status) from None
            raise PublishingError("session_unavailable", "账号状态暂时无法核验，请稍后重试", 503) from None

    def _credentials(self, user_id: str, region: str | None = None):
        if region == BROWSER_REGION:
            return self.browser_accounts.credentials(user_id)
        return self.integrations.publisher_credentials(user_id)

    def _client(self, user_id: str, region: str | None = None):
        self._auth(user_id)
        if region == BROWSER_REGION:
            return BrowserCatalogClient(self.browser_accounts, user_id), self._credentials(user_id, region)
        try:
            credentials = self.integrations.publisher_credentials(user_id)
        except IntegrationError as exc:
            raise PublishingError(exc.code, exc.message, exc.status) from None
        from .aitoe_publish import AiToEarnPublishClient
        try:
            client = AiToEarnPublishClient(credentials["base_url"], credentials["api_key"], transport=self.transport)
        except AiToEarnPublishError as exc:
            raise PublishingError(exc.code, exc.message, exc.status) from None
        return client, credentials

    @staticmethod
    def _close_client(client):
        close = getattr(client, "close", None)
        if close:
            close()

    def _provider_call(self, fn, *args):
        try:
            return fn(*args)
        except (IntegrationError, AiToEarnPublishError, BrowserPublishError) as exc:
            raise PublishingError(exc.code, exc.message, exc.status) from None
        except PublishingError:
            raise
        except Exception:
            raise PublishingError("provider_unavailable", "AiToEarn 响应异常，请稍后重试", 502) from None

    def _read_batch(self, user_id: str, batch_id: str, *, events: bool = False):
        row = self.store.one("SELECT value FROM publishing_batches WHERE id=? AND user_id=?", (batch_id, user_id))
        if row is None:
            raise PublishingError("not_found", "发布记录不存在", 404)
        value = json.loads(row["value"])
        targets = [json.loads(item["value"]) for item in self.store.all(
            "SELECT value FROM publishing_targets WHERE batch_id=? AND user_id=? ORDER BY rowid", (batch_id, user_id))]
        items = None
        if events:
            items = [{"kind": item["kind"], "target_id": item["target_id"], "created_at": item["created_at"],
                **json.loads(item["value"])} for item in self.store.all(
                "SELECT kind,target_id,value,created_at FROM publishing_events WHERE batch_id=? ORDER BY id", (batch_id,))]
        return value, targets, _public_batch(value, targets, items)

    def _set_batch(self, batch_id: str, **updates):
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM publishing_batches WHERE id=?", (batch_id,)).fetchone()
            if row is None:
                return None
            value = json.loads(row["value"])
            value.update(updates, updated_at=now())
            db.execute("UPDATE publishing_batches SET status=?,version=?,value=?,updated_at=? WHERE id=?",
                (value["status"], value["version"], encoded(value), value["updated_at"], batch_id))
            db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                (batch_id, None, value["status"], encoded({"status": value["status"]}), now()))
        return value

    def _set_target(self, batch_id: str, target_id: str, **updates):
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM publishing_targets WHERE id=? AND batch_id=?", (target_id, batch_id)).fetchone()
            if row is None:
                return
            value = json.loads(row["value"])
            next_status = updates.get("status")
            if value.get("status_conflict"):
                if next_status != "published":
                    return
                updates = {**updates, "status_conflict": False}
            if value["status"] == "published" and next_status not in (None, "published"):
                return
            if value["status"] in {"failed", "cancelled"} and next_status not in (
                    None, value["status"], "published"):
                updates = {**updates, "status": "unknown",
                    "status_conflict": True,
                    "error": "平台当前状态与之前记录不一致，请先在平台检查作品状态，暂时不要重复提交"}
            value.update(updates)
            db.execute("UPDATE publishing_targets SET status=?,value=? WHERE id=?", (value["status"], encoded(value), target_id))
            safe = {key: value.get(key) for key in ("status", "task_id", "record_id", "work_id", "work_url", "action_url", "error", "moderation", "handoff") if key in value}
            db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                (batch_id, target_id, "target_updated", encoded(safe), now()))

    def _attempt(self, batch_id: str, kind: str) -> str:
        attempt_id = str(uuid.uuid4())
        with self.store.transaction() as db:
            db.execute("INSERT INTO publishing_attempts(id,batch_id,kind,status,created_at) VALUES(?,?,?,?,?)",
                (attempt_id, batch_id, kind, "started", now()))
        return attempt_id

    def _finish_attempt(self, attempt_id: str, status: str, detail: str | None = None):
        with self.store.transaction() as db:
            db.execute("UPDATE publishing_attempts SET status=?,finished_at=?,detail=? WHERE id=?",
                (status, now(), detail, attempt_id))

    def _record_flow_accepted(self, batch_id: str, flow_id: str, tasks: list[dict], attempt_id: str):
        """Expose a Flow only after all target task IDs are committed atomically."""
        by_target = {(str(task.get("platform")), str(task.get("accountId"))): task
            for task in tasks if isinstance(task, dict)}
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM publishing_batches WHERE id=?", (batch_id,)).fetchone()
            if row is None:
                raise PublishingError("not_found", "发布记录不存在", 404)
            batch = json.loads(row["value"])
            if batch["status"] != "creating_flow" or batch.get("flow_id"):
                raise PublishingError("flow_conflict", "发布任务状态已变化，请核对历史", 409)
            target_rows = db.execute("SELECT id,value FROM publishing_targets WHERE batch_id=? ORDER BY rowid",
                (batch_id,)).fetchall()
            for target_row in target_rows:
                target = json.loads(target_row["value"])
                match = by_target.get((target["platform"], target["account_id"]))
                if match and match.get("id") is not None:
                    target.update(task_id=str(match["id"]), record_id=str(match["id"]),
                        status="submitted", error=None)
                else:
                    target.update(status="unknown", error="平台未返回该账号的任务编号，请刷新核对")
                db.execute("UPDATE publishing_targets SET status=?,value=? WHERE id=?",
                    (target["status"], encoded(target), target_row["id"]))
                db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                    (batch_id, target_row["id"], "target_updated",
                     encoded({"status": target["status"], "task_id": target.get("task_id"),
                         "record_id": target.get("record_id"), "error": target.get("error")}), now()))
            batch.update(status="submitted", flow_id=flow_id, error=None, updated_at=now())
            db.execute("UPDATE publishing_batches SET status=?,value=?,updated_at=? WHERE id=?",
                ("submitted", encoded(batch), batch["updated_at"], batch_id))
            db.execute("UPDATE publishing_attempts SET status='succeeded',finished_at=?,detail=? WHERE id=?",
                (now(), flow_id, attempt_id))
            db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                (batch_id, None, "submitted", encoded({"flow_id": flow_id}), now()))

    def _catalog_scope(self, user_id):
        try:
            credentials = self.integrations.publisher_credentials(user_id)
        except IntegrationError as exc:
            raise PublishingError(exc.code, exc.message, exc.status) from None
        session = self.store.get_session() or {}
        # The key stays private. It changes with login, tenant, connection Key,
        # connection generation and work directory, including a same-user login.
        identity = ({key: session.get(key) for key in ('session_id', 'tenant_id')} if session.get('session_id')
                    else {key: session.get(key) for key in ('access_token', 'expires_at', 'tenant_id')})
        scope = [user_id, str(self.root), credentials, identity]
        return hashlib.sha256(encoded(scope).encode()).hexdigest()

    def cached_catalog(self, user_id):
        self._auth(user_id)
        row = self.integrations._row(user_id, 'aitoearn')
        if not row or not row.get('secret'):
            return {'cached': False}
        scope = self._catalog_scope(user_id)
        with self.catalog_lock:
            saved = self.catalog_snapshots.get(scope)
            if saved is None or time.monotonic() - saved[0] > 300:
                self.catalog_snapshots.pop(scope, None)
                return {'cached': False}
            self.catalog_snapshots.move_to_end(scope)
            return {'cached': True, **deepcopy(saved[1])}

    def catalog(self, user_id: str):
        self._auth(user_id)
        row = self.integrations._row(user_id, "aitoearn")
        if not row or not row.get("secret"):
            return {"configured": False, "region": None, "accounts": [], "platforms": []}
        scope = self._catalog_scope(user_id)
        client, credentials = self._client(user_id)
        try:
            with measure('publishing_platforms'):
                platforms = self._provider_call(client.platforms)
            with measure('publishing_accounts'):
                accounts = self._provider_call(client.accounts)
            if not isinstance(platforms, list) or not isinstance(accounts, list):
                raise PublishingError("provider_invalid_response", "AiToEarn 平台或账号列表格式异常", 502)
            value = {"configured": True, "region": credentials["base_url"], "accounts": accounts,
                     "platforms": platforms}
            self._auth(user_id)
            if scope != self._catalog_scope(user_id):
                raise PublishingError('connection_changed', '发布连接已变化，请重新读取账号', 409)
            with self.catalog_lock:
                self.catalog_snapshots[scope] = (time.monotonic(), deepcopy(value))
                self.catalog_snapshots.move_to_end(scope)
                while len(self.catalog_snapshots) > 32:
                    self.catalog_snapshots.popitem(last=False)
            return value
        finally:
            self._close_client(client)

    def options(self, user_id: str, platform: str, account_id: str, mode: str = ""):
        if not platform or not account_id:
            raise PublishingError("invalid_request", "请选择平台和账号")
        client, _ = self._client(user_id, BROWSER_REGION if account_id.startswith("browser:") else None)
        try:
            accounts = self._provider_call(client.accounts)
            if not any(str(item.get("id")) == account_id and str(item.get("platform")) == platform
                    and item.get("selectable") is True for item in accounts):
                raise PublishingError("account_unavailable", "目标平台账号不可发布，请重新授权", 409)
            if mode == "official_page" and account_id.startswith("browser:"):
                from .publishing_official_page import option_schema
                result = option_schema(platform)
            else:
                result = self._provider_call(client.options, platform, account_id)
            validated = self._validate_option_schema(result)
            if account_id.startswith("browser:"):
                from .publishing_rules import rule_for
                if rule_for(platform): validated["copy_rules"] = rule_for(platform)
            return validated
        finally:
            self._close_client(client)

    @staticmethod
    def _validate_option_schema(value):
        fields = value.get("fields") if isinstance(value, dict) else None
        if not isinstance(fields, list):
            raise PublishingError("unsupported_option", "平台发布选项无法识别，不能安全提交", 409)
        for field in fields:
            if not isinstance(field, dict) or not isinstance(field.get("name"), str) or not field["name"]:
                raise PublishingError("unsupported_option", "平台发布选项无法识别，不能安全提交", 409)
            if field.get("required") and field.get("value_type") not in {"list", "tree", "text", "number", "boolean"}:
                raise PublishingError("unsupported_option", "平台存在暂不支持的必填选项", 409)
        return {"fields": fields}

    @staticmethod
    def _option_checks(target_id: str, selected: dict, fields: list[dict]):
        checks = []
        known = {field["name"] for field in fields}
        for name in selected:
            if name not in known:
                checks.append({"target_id": target_id, "level": "error", "code": "unknown_option",
                    "message": f"平台选项 {name} 无法识别"})
        for field in fields:
            name = field["name"]
            if field.get("required") and selected.get(name) in (None, "", []):
                checks.append({"target_id": target_id, "level": "error", "code": "required_option",
                    "message": f"请填写平台选项：{field.get('label') or name}"})
                continue
            if name not in selected:
                continue
            value = selected[name]
            kind = field.get("value_type")
            valid = ((kind in ("list", "tree") and isinstance(value, (str, int, list)))
                or (kind == "text" and isinstance(value, str))
                or (kind == "number" and isinstance(value, (int, float)) and not isinstance(value, bool))
                or (kind == "boolean" and isinstance(value, bool)))
            if not valid:
                checks.append({"target_id": target_id, "level": "error", "code": "invalid_option",
                    "message": f"平台选项 {field.get('label') or name} 的值不合法"})
            if valid and kind == "text" and (value or field.get("required")):
                if field.get("pattern"):
                    import re
                    if not re.fullmatch(field["pattern"], value):
                        checks.append({"target_id": target_id, "level": "error", "code": "invalid_option",
                            "message": f"{field.get('label') or name}包含平台不支持的字符，请调整"})
                length = len(value.encode("utf-16-le", errors="surrogatepass")) // 2
                minimum, maximum = field.get("min_length"), field.get("max_length")
                if isinstance(minimum, int) and not isinstance(minimum, bool) and length < minimum:
                    checks.append({"target_id": target_id, "level": "error", "code": "option_too_short",
                        "message": f"{field.get('label') or name}至少需要{minimum}字，当前{length}字"})
                if isinstance(maximum, int) and not isinstance(maximum, bool) and length > maximum:
                    checks.append({"target_id": target_id, "level": "error", "code": "option_too_long",
                        "message": f"{field.get('label') or name}最多{maximum}字，当前{length}字，请缩短后再提交"})
            choices = field.get("choices")
            if choices and valid and kind in ("list", "tree"):
                def leaves(rows):
                    values = set()
                    for choice in rows:
                        if not isinstance(choice, dict):
                            continue
                        children = choice.get("children")
                        if isinstance(children, list) and children:
                            # Group headings are disabled to prevent selecting
                            # the heading itself, not their enabled descendants.
                            values.update(leaves(children))
                        elif choice.get("disabled") is not True and choice.get("value") is not None:
                            values.add(str(choice["value"]))
                    return values
                allowed = leaves(choices)
                values = value if isinstance(value, list) else [value]
                if any(str(item) not in allowed for item in values):
                    checks.append({"target_id": target_id, "level": "error", "code": "invalid_option",
                        "message": f"平台选项 {field.get('label') or name} 已失效，请重新选择"})
        return checks

    @staticmethod
    def _media_checks(target_id: str, title: str, body: str, metadata: dict, size: int,
                      cover: dict, platform: dict):
        checks = []
        def error(code, message):
            checks.append({"target_id": target_id, "level": "error", "code": code, "message": message})
        limits = platform.get("content_limits") or {}
        rules = platform.get("media_rules") or {}
        if not isinstance(limits, dict) or not isinstance(rules, dict):
            error("platform_rules_unknown", "平台内容或视频规格无法识别")
            return checks
        length = lambda text: len(text.encode("utf-16-le", errors="surrogatepass")) // 2 if limits.get("length_unit") == "utf16" else len(text)
        for text, label, key in ((title, "标题", "title_max"), (body, "正文", "body_max")):
            if key == "body_max" and limits.get("body_length_unit") == "wechat-weighted":
                from .publishing_rules import body_length
                measured = body_length("wxSph", text)
            else:
                measured = length(text)
            maximum = limits.get(key)
            if isinstance(maximum, int) and maximum >= 0 and measured > maximum:
                error("content_too_long", f"{label}超过平台 {maximum} 字限制")
        if not body.strip() and platform.get("auth_type") != "browser":
            error("body_required", "AiToEarn 发布正文不能为空")
        maximum = limits.get("total_text_max")
        if isinstance(maximum, int) and maximum >= 0 and length(title) + length(body) > maximum:
            error("content_too_long", f"标题和正文合计超过平台 {maximum} 字限制")
        formats = rules.get("video_formats")
        if "video_formats" in rules:
            if not isinstance(formats, list) or not all(isinstance(item, str) for item in formats):
                error("platform_rules_unknown", "平台视频格式规则无法识别")
            elif not any(item.lower().lstrip(".") in ("mp4", "video/mp4") for item in formats):
                error("video_format_unsupported", "该平台当前不接受 MP4 成片")
        for key, actual, label in (("max_bytes", size, "文件大小"),
            ("max_duration", metadata.get("duration"), "视频时长")):
            if key in rules:
                maximum = rules[key]
                if type(maximum) not in (int, float) or not math.isfinite(maximum) or maximum <= 0 \
                        or type(actual) not in (int, float) or not math.isfinite(actual):
                    error("platform_rules_unknown", f"无法核验平台{label}限制")
                elif actual > maximum:
                    error("media_rule_failed", f"{label}超过平台限制")
        if "min_duration" in rules:
            minimum = rules["min_duration"]
            actual = metadata.get("duration")
            if type(minimum) not in (int, float) or not math.isfinite(minimum) or minimum <= 0 \
                    or type(actual) not in (int, float) or not math.isfinite(actual):
                error("platform_rules_unknown", "无法核验平台视频时长下限")
            elif actual < minimum:
                error("media_rule_failed", "视频时长低于平台要求")
        def check_ratio(rule_key, dimensions, label, failure_code):
            if rule_key not in rules:
                return
            ratio_rule = rules[rule_key]
            width, height = dimensions.get("width"), dimensions.get("height")
            if not isinstance(ratio_rule, dict) or not any(key in ratio_rule for key in ("min", "max")) \
                    or type(width) not in (int, float) or type(height) not in (int, float) \
                    or not math.isfinite(width) or not math.isfinite(height) or width <= 0 or height <= 0:
                error("platform_rules_unknown", f"无法核验平台{label}画幅限制")
                return
            ratio = width / height
            for key, direction in (("min", "低于"), ("max", "超过")):
                if key not in ratio_rule:
                    continue
                bound = ratio_rule[key]
                if type(bound) not in (int, float) or not math.isfinite(bound) or bound <= 0:
                    error("platform_rules_unknown", f"平台{label}画幅规则无法识别")
                elif (key == "min" and ratio < bound) or (key == "max" and ratio > bound):
                    error(failure_code, f"{label}宽高比{direction}平台限制")
        # AiToEarn's generic aspectRatio sits with image dimensions; only a
        # specifically named video rule may constrain the video itself.
        check_ratio("aspect_ratio", cover, "封面", "cover_rule_failed")
        check_ratio("video_aspect_ratio", metadata, "视频", "media_rule_failed")
        cover_rule_keys = {"image_formats", "max_image_bytes", "min_image_width", "min_image_height",
            "max_image_width", "max_image_height"}
        if cover_rule_keys.intersection(rules):
            if not isinstance(cover, dict) or any(cover.get(key) is None for key in ("mime", "size", "width", "height")):
                error("cover_rule_unknown", "无法读取封面规格，请重新选择封面")
            else:
                image_formats = rules.get("image_formats")
                if "image_formats" in rules:
                    if not isinstance(image_formats, list) or not all(isinstance(item, str) for item in image_formats):
                        error("platform_rules_unknown", "平台封面格式规则无法识别")
                    else:
                        accepted = {item.lower().lstrip(".") for item in image_formats}
                        actual = "png" if cover["mime"] == "image/png" else "jpeg"
                        aliases = {"jpg", "jpeg", "image/jpeg"} if actual == "jpeg" else {"png", "image/png"}
                        if accepted.isdisjoint(aliases):
                            error("cover_format_unsupported", "该平台当前不接受所选封面格式")
                for key, actual, label, direction in (
                    ("max_image_bytes", cover["size"], "封面大小", "max"),
                    ("min_image_width", cover["width"], "封面宽度", "min"),
                    ("min_image_height", cover["height"], "封面高度", "min"),
                    ("max_image_width", cover["width"], "封面宽度", "max"),
                    ("max_image_height", cover["height"], "封面高度", "max")):
                    if key not in rules:
                        continue
                    bound = rules[key]
                    if type(bound) not in (int, float) or not math.isfinite(bound) or bound <= 0 \
                            or type(actual) not in (int, float) or not math.isfinite(actual) or actual <= 0:
                        error("cover_rule_unknown", f"无法核验平台{label}限制")
                    elif (direction == "min" and actual < bound) or (direction == "max" and actual > bound):
                        error("cover_rule_failed", f"{label}不符合平台限制")
        return checks

    def _verify_media(self, user_id: str, media_job_id: str, target_dir: Path, cover_count: int = 1):
        row = self.store.one("SELECT value,status FROM media_jobs WHERE id=? AND user_id=?", (media_job_id, user_id))
        if not row or row["status"] != "succeeded":
            raise PublishingError("media_unavailable", "请选择当前账号已完成的成片", 409)
        job = json.loads(row["value"])
        from .media_files import media_output_path
        source = media_output_path(self.media.root, job)
        if source is None:
            raise PublishingError("media_unavailable", "成片文件已移动或不可读取", 409)
        config = load_config(self.store, user_id)
        try:
            before = source.stat()
            self._check_storage_budget(user_id, before.st_size + MAX_COVER_BYTES * cover_count)
            frozen = target_dir / "video.mp4"
            shutil.copyfile(source, frozen)
            after = source.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise PublishingError("media_changed", "成片校验期间发生变化，请重新准备发布", 409)
            if file_hash(source) != file_hash(frozen):
                raise PublishingError("media_changed", "成片校验期间发生变化，请重新准备发布", 409)
            verify_video_decode(frozen, config["ffmpeg"])
            metadata = self.media.probe(str(frozen), config["ffprobe"])
            if not metadata.get("has_video") or not metadata.get("has_audio") or not metadata.get("duration"):
                raise PublishingError("invalid_media", "成片缺少有效画面、声音或时长", 409)
            return frozen, file_hash(frozen), metadata, frozen.stat().st_size, config
        except MediaFailure as exc:
            raise PublishingError(exc.code, exc.message, 409) from None
        except OSError:
            raise PublishingError("media_unavailable", "无法读取或冻结成片，请检查磁盘空间", 409) from None

    def _check_storage_budget(self, user_id: str, required_bytes: int):
        """Bound new snapshots without removing historical publishing records."""
        if type(required_bytes) is not int or required_bytes <= 0:
            raise PublishingError("media_unavailable", "待发布文件大小无效", 409)
        try:
            free = shutil.disk_usage(self.root).free
        except OSError:
            raise PublishingError("disk_unavailable", "无法核验发布包可用磁盘空间", 409) from None
        if free < required_bytes + MIN_FREE_AFTER_COPY:
            raise PublishingError("insufficient_disk", "磁盘剩余空间不足，无法保存发布副本；请腾出空间后重试", 409)
        rows = self.store.all("SELECT value FROM publishing_batches WHERE user_id=? "
            "AND status IN ('draft','paused_auth','paused','scheduled')", (user_id,))
        total = 0
        for row in rows:
            value = json.loads(row["value"])
            snapshot_bytes = value.get("snapshot_bytes")
            if type(snapshot_bytes) is int and snapshot_bytes > 0:
                total += snapshot_bytes
                continue
            video_size = value.get("video_size", 0)
            cover_size = (value.get("cover_metadata") or {}).get("size", 0)
            if type(video_size) is int and video_size > 0:
                total += video_size
            if type(cover_size) is int and cover_size > 0:
                total += cover_size
        if len(rows) >= MAX_ACTIVE_DRAFTS or total + required_bytes > MAX_ACTIVE_DRAFT_BYTES:
            raise PublishingError("draft_limit", "待确认发布草稿已达本机上限；请先处理已有草稿再继续", 409)

    def _make_cover(self, video: Path, target_dir: Path, config: dict, data_url: str | None,
                    prefix: str = "cover"):
        if data_url is not None:
            data, mime = _cover_bytes(data_url)
            cover = target_dir / (prefix + (".png" if mime == "image/png" else ".jpg"))
            cover.write_bytes(data)
            return cover, mime, file_hash(cover), probe_cover(cover, mime, config["ffprobe"], config["ffmpeg"])
        cover = target_dir / (prefix + ".jpg")
        try:
            result = subprocess.run([config.get("ffmpeg") or "ffmpeg", "-v", "error", "-y", "-ss", "0",
                "-i", str(video), "-frames:v", "1", str(cover)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
                check=False, shell=False, **child_options())
            if result.returncode or not cover.is_file() or not cover.read_bytes().startswith(b"\xff\xd8\xff"):
                raise PublishingError("cover_failed", "无法从成片提取封面，请上传 JPEG 或 PNG 封面", 409)
        except (OSError, subprocess.TimeoutExpired):
            raise PublishingError("cover_failed", "无法从成片提取封面，请检查 ffmpeg 设置", 409) from None
        if cover.stat().st_size > MAX_COVER_BYTES:
            raise PublishingError("invalid_cover", "封面不得超过 10 MiB", 409)
        return cover, "image/jpeg", file_hash(cover), probe_cover(cover, "image/jpeg", config["ffprobe"], config["ffmpeg"])

    def _remote_checks(self, client, targets: list[dict], metadata: dict, size: int, cover: dict):
        platforms = self._provider_call(client.platforms)
        accounts = self._provider_call(client.accounts)
        if not isinstance(platforms, list) or not isinstance(accounts, list):
            raise PublishingError("provider_invalid_response", "AiToEarn 平台或账号列表格式异常", 502)
        platform_by_id = {str(item.get("id")): item for item in platforms if isinstance(item, dict)}
        account_by_key = {(str(item.get("platform")), str(item.get("id"))): item
            for item in accounts if isinstance(item, dict)}
        checks = []
        for target in targets:
            target_id, platform_id, account_id = target["id"], target["platform"], target["account_id"]
            platform = platform_by_id.get(platform_id)
            account = account_by_key.get((platform_id, account_id))
            if not platform or platform.get("video_supported") is not True:
                checks.append({"target_id": target_id, "level": "error", "code": "video_unsupported",
                    "message": "此平台暂未开放自动视频发布，请选择其他平台"})
                continue
            if not account or account.get("selectable") is not True:
                checks.append({"target_id": target_id, "level": "error", "code": "account_unavailable",
                    "message": "账号暂不可选择，请刷新账号或重新授权"})
                continue
            target["account_name"] = str(account.get("nickname") or account_id)[:200]
            target["platform_name"] = str(platform.get("name") or platform_id)[:200]
            if account_id.startswith("browser:") and platform_id in {"bilibili", "kuaishou"}:
                target["publishing_contract"] = platform.get("execution_contract")
            checks.extend(self._media_checks(target_id, target["title"], target["body"], metadata, size,
                target.get("cover_metadata") or cover, platform))
            from .publishing_official_page import is_official, option_schema as official_options
            option_schema = self._validate_option_schema(official_options(platform_id)
                if is_official(target) and account_id.startswith("browser:") else
                self._provider_call(client.options, platform_id, account_id))
            target["option_labels"] = {field["name"]: field["label"] for field in option_schema["fields"]}
            checks.extend(self._option_checks(target_id, target["option"], option_schema["fields"]))
            if platform_id == "bilibili" and str(target["option"].get("copyright")) == "2" \
                    and not str(target["option"].get("source") or "").strip():
                checks.append({"target_id": target_id, "level": "error", "code": "required_option",
                    "message": "B站转载视频须填写来源"})
            if platform_id == "bilibili" and isinstance(target["option"].get("tags"), str):
                from .publishing_native.bilibili import split_tags
                count = len(split_tags(target["option"]["tags"]))
                if count == 0 and target["option"]["tags"].strip():
                    checks.append({"target_id": target_id, "level": "error", "code": "required_option",
                        "message": "B站投稿标签须填写有效文字，不能只有话题标记"})
                if count > 10:
                    checks.append({"target_id": target_id, "level": "error", "code": "invalid_option",
                        "message": "B站投稿标签最多10个，请删减后重新检查"})
        return checks

    def prepare(self, user_id: str, payload: dict | PublishCreateInput):
        self.require_legacy_execution(user_id)
        body = payload if isinstance(payload, PublishCreateInput) else PublishCreateInput.model_validate(payload)
        def workflow_reference(db):
            if not body.workflow_run_id:
                return
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_runs'").fetchone():
                raise PublishingError("workflow_not_found", "原制作任务不存在或不属于当前账号", 404)
            row = db.execute("SELECT value FROM production_runs WHERE id=? AND user_id=?", (body.workflow_run_id, user_id)).fetchone()
            run = json.loads(row[0]) if row else {}
            if not run:
                raise PublishingError("workflow_not_found", "原制作任务不存在或不属于当前账号", 404)
            if run.get("control_mode") != "manual":
                raise PublishingError("run_active", "请先转为逐步制作，再准备本次发布", 409)
            from .production import _workspace, _read, _stale
            selected = _workspace(db, user_id, run["project_id"])["selected"].get("edit")
            failure = lambda status, code, message: PublishingError(code, message, status)
            job = _read(db, "production_jobs", selected or "", user_id, failure)
            if (job["status"] != "succeeded" or job["project_id"] != run["project_id"]
                    or (job.get("output") or {}).get("media_job_id") != body.media_job_id or _stale(db, user_id, job, failure)):
                raise PublishingError("publication_source_changed", "请选择当前制作任务中已选用的有效成片", 409)
            from .workflow_execution_publish import workflow_source_fingerprint
            return workflow_source_fingerprint(db, user_id, run)
        with self.store.transaction() as db:
            workflow_fingerprint = workflow_reference(db)
        encoded_cover_chars = sum(len(item) for item in [body.cover_data_url,
            *(target.cover_data_url for target in body.targets)] if item is not None)
        if encoded_cover_chars > MAX_BATCH_COVER_BYTES * 4 // 3 + 1000:
            raise PublishingError("cover_batch_limit", "本次选择的封面合计超过 50 MiB，请减少或压缩图片", 409)
        incoming = body.model_dump(exclude={"workflow_run_id"})
        if body.workflow_run_id:
            incoming["workflow_run_id"] = body.workflow_run_id
        input_hash = digest(incoming)
        with self.prepare_lock:
            old = self.store.one(
                "SELECT id,payload_hash FROM publishing_batches WHERE user_id=? AND request_id=?",
                (user_id, body.request_id),
            )
            if old:
                if old["payload_hash"] != input_hash:
                    raise PublishingError("idempotency_conflict", "该请求编号已用于另一条发布内容", 409)
                return self.get(user_id, old["id"])
            self._auth(user_id)
            from .publishing_queue import validate_publication_time
            publish_at = validate_publication_time(body.publish_at)
            browser_targets = [target.account_id.startswith("browser:") for target in body.targets]
            if any(browser_targets) and not all(browser_targets):
                raise PublishingError("mixed_publish_channels", "请分别提交本机授权账号与旧版 AiToEarn 账号", 409)
            client, credentials = self._client(user_id, BROWSER_REGION if all(browser_targets) else None)
            batch_id = str(uuid.uuid4())
            target_dir = (self.root / batch_id).resolve()
            if target_dir.parent != self.root:
                raise PublishingError("invalid_batch", "发布包位置无效", 500)
            target_dir.mkdir(parents=True, exist_ok=False)
            persisted = False
            try:
                frozen, video_sha, metadata, size, config = self._verify_media(user_id, body.media_job_id,
                    target_dir, min(1 + len(body.targets), 6))
                cover, cover_mime, cover_sha, cover_metadata = self._make_cover(frozen, target_dir, config, body.cover_data_url)
                covers_by_sha = {cover_sha: (cover, cover_mime, cover_metadata)}
                targets = []
                from .publishing_official_page import new_options
                seen = set()
                for requested in body.targets:
                    if requested.account_id in seen:
                        raise PublishingError("duplicate_target", "同一平台账号只能选择一次", 400)
                    seen.add(requested.account_id)
                    target_id = str(uuid.uuid4())
                    selected_cover, selected_mime, selected_sha, selected_metadata = (
                        cover, cover_mime, cover_sha, cover_metadata)
                    if requested.cover_data_url is not None:
                        candidate, candidate_mime, candidate_sha, candidate_metadata = self._make_cover(
                            frozen, target_dir, config, requested.cover_data_url, f"target-{target_id}")
                        if candidate_sha in covers_by_sha:
                            candidate.unlink()
                            selected_cover, selected_mime, selected_metadata = covers_by_sha[candidate_sha]
                        else:
                            selected_cover, selected_mime, selected_metadata = candidate, candidate_mime, candidate_metadata
                            covers_by_sha[candidate_sha] = (candidate, candidate_mime, candidate_metadata)
                        selected_sha = candidate_sha
                    targets.append({"id": target_id, "platform": requested.platform,
                        "account_id": requested.account_id, "account_name": requested.account_id,
                        "title": requested.title if requested.title is not None else body.title,
                        "body": requested.body if requested.body is not None else body.body,
                        "option": new_options(requested.platform, requested.account_id, requested.option,
                            title=requested.title if requested.title is not None else body.title,
                            body=requested.body if requested.body is not None else body.body), "status": "draft",
                        "cover_path": str(selected_cover), "cover_mime": selected_mime,
                        "cover_sha256": selected_sha, "cover_metadata": selected_metadata,
                        "cover_url": f"/api/publishing/batches/{batch_id}/targets/{target_id}/cover"})
                if sum(asset[2]["size"] for asset in covers_by_sha.values()) > MAX_BATCH_COVER_BYTES:
                    raise PublishingError("cover_batch_limit", "本次封面文件合计超过 50 MiB，请减少或压缩图片", 409)
                from .publishing_native.bilibili_defaults import with_tags
                for target in targets:
                    target["option"] = with_tags(target["platform"], target["account_id"], target["option"], target["body"])
                checks = self._remote_checks(client, targets, metadata, size, cover_metadata)
                if not body.body.strip() and credentials["base_url"] != BROWSER_REGION:
                    checks.append({"level": "error", "code": "body_required",
                        "message": "请填写统一发布正文"})
                stamp = now()
                snapshot = {"user_id": user_id, "request_id": body.request_id,
                    "media_job_id": body.media_job_id, "video_sha256": video_sha,
                    "cover_sha256": cover_sha, "provider_generation": credentials["generation"],
                    "provider_region": credentials["base_url"],
                    "targets": [{key: target[key] for key in ("platform", "account_id", "title", "body", "option", "cover_sha256")}
                        for target in targets]}
                if publish_at:
                    snapshot["publish_at"] = publish_at
                value = {"id": batch_id, "request_id": body.request_id, "media_job_id": body.media_job_id,
                    "status": "draft", "version": 1, "snapshot_hash": digest(snapshot),
                    "title": body.title, "body": body.body, "created_at": stamp, "updated_at": stamp,
                    "preview_url": f"/api/publishing/batches/{batch_id}/video",
                    "cover_url": f"/api/publishing/batches/{batch_id}/cover", "checks": checks,
                    "video_path": str(frozen), "video_sha256": video_sha, "video_size": size,
                    "snapshot_bytes": size + sum(item[2]["size"] for item in covers_by_sha.values()),
                    "video_metadata": metadata, "cover_path": str(cover), "cover_mime": cover_mime,
                    "cover_metadata": cover_metadata,
                    "cover_sha256": cover_sha, "provider_generation": credentials["generation"],
                    "provider_region": credentials["base_url"], "flow_id": None}
                if body.workflow_run_id:
                    value["_workflow_origin"] = {"run_id": body.workflow_run_id, "source_fingerprint": workflow_fingerprint}
                if publish_at:
                    value["publish_at"] = publish_at
                with self.store.transaction() as db:
                    if workflow_reference(db) != workflow_fingerprint:
                        raise PublishingError("publication_source_changed", "制作内容在准备期间已有变化，请重新查看后确认", 409)
                    assign_number(db, "publishing_batches", user_id, value)
                    db.execute("INSERT INTO publishing_batches(id,user_id,request_id,payload_hash,status,version,value,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)", (batch_id, user_id, body.request_id, input_hash,
                            "draft", 1, encoded(value), stamp, stamp))
                    for target in targets:
                        assign_number(db, "publishing_targets", user_id, target)
                        db.execute("INSERT INTO publishing_targets(id,batch_id,user_id,status,value) VALUES(?,?,?,?,?)",
                            (target["id"], batch_id, user_id, target["status"], encoded(target)))
                    db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                        (batch_id, None, "draft_created", encoded({"checks": checks}), stamp))
                    if body.workflow_run_id:
                        db.execute("INSERT INTO workflow_publications VALUES(?,?,?)", (user_id, body.workflow_run_id, batch_id))
                persisted = True
                return _public_batch(value, targets)
            finally:
                self._close_client(client)
                if not persisted and target_dir.parent == self.root:
                    shutil.rmtree(target_dir, ignore_errors=True)

    def prepare_many(self, user_id: str, items: list[PublishCreateInput]):
        self._auth(user_id)
        results = []
        for item in items:
            # Stable request IDs retain drafts across partial preparation failures.
            try:
                batch = self.prepare(user_id, item)
                results.append({"request_id": item.request_id, "batch": batch})
            except PublishingError as exc:
                if exc.status in {401, 403} or exc.code == "session_unavailable":
                    raise
                results.append({"request_id": item.request_id, "error": {"code": exc.code, "message": exc.message}})
        return {"items": results}

    def update_draft(self, user_id: str, batch_id: str, body: PublishDraftUpdateInput):
        """Recheck editable text/options without changing a submitted snapshot."""
        from .publishing_drafts import update_draft
        return update_draft(self, user_id, batch_id, body)

    def _verify_frozen(self, user_id: str, value: dict, targets: list[dict]):
        expected_dir = (self.root / value["id"]).resolve()
        if expected_dir.parent != self.root:
            raise PublishingError("media_changed", "发布包位置无效", 409)
        for key, name, hash_key in (("video_path", "video.mp4", "video_sha256"),
            ("cover_path", Path(value["cover_path"]).name, "cover_sha256")):
            path = Path(value[key]).resolve()
            if path.parent != expected_dir or path.name != name or not path.is_file() or file_hash(path) != value[hash_key]:
                raise PublishingError("media_changed", "待发布素材发生变化，请重新准备", 409)
        verified_covers = {str(Path(value["cover_path"]).resolve()): value["cover_sha256"]}
        for target in targets:
            path = Path(target.get("cover_path") or value["cover_path"]).resolve()
            cover_sha = target.get("cover_sha256") or value["cover_sha256"]
            allowed_names = {"cover.jpg", "cover.png"} | {
                f"target-{item['id']}{suffix}" for item in targets
                if (item.get("cover_sha256") or value["cover_sha256"]) == cover_sha
                for suffix in (".jpg", ".png")}
            if path.parent != expected_dir or path.name not in allowed_names or not path.is_file():
                raise PublishingError("media_changed", "目标账号封面发生变化，请重新准备", 409)
            known = verified_covers.get(str(path))
            if known is not None and known != cover_sha:
                raise PublishingError("media_changed", "目标账号封面发生变化，请重新准备", 409)
            if known is None and file_hash(path) != cover_sha:
                raise PublishingError("media_changed", "目标账号封面发生变化，请重新准备", 409)
            verified_covers[str(path)] = cover_sha
        if value.get("parent_batch_id"):
            return
        row = self.store.one("SELECT value,status FROM media_jobs WHERE id=? AND user_id=?",
            (value["media_job_id"], user_id))
        if not row or row["status"] != "succeeded":
            raise PublishingError("media_changed", "原成片状态发生变化，请重新准备", 409)
        job = json.loads(row["value"])
        from .media_files import media_output_path
        source = media_output_path(self.media.root, job)
        if source is None or file_hash(source) != value["video_sha256"]:
            raise PublishingError("media_changed", "原成片发生变化，请重新准备", 409)

    @staticmethod
    def _assert_retry_lineage(db, user_id: str, selected: list[dict], current_batch_id: str | None = None):
        rows = db.execute("SELECT t.id,t.value,b.id AS batch_id,b.created_at FROM publishing_targets t "
            "JOIN publishing_batches b ON b.id=t.batch_id WHERE t.user_id=?", (user_id,)).fetchall()
        records = [{"target": json.loads(row["value"]), "batch_id": row["batch_id"],
            "created_at": row["created_at"]} for row in rows]
        by_id = {record["target"]["id"]: record for record in records}

        def origin(target):
            if target.get("origin_target_id"):
                return target["origin_target_id"]
            current = target
            seen = set()
            while current.get("retry_of_target_id"):
                parent_id = current["retry_of_target_id"]
                if parent_id in seen:
                    raise PublishingError("retry_lineage_invalid", "发布重试记录关联异常", 409)
                seen.add(parent_id)
                parent = by_id.get(parent_id)
                if parent is None:
                    raise PublishingError("retry_lineage_invalid", "发布重试来源不存在", 409)
                current = parent["target"]
            return current["id"]

        current_created = None
        if current_batch_id:
            current = next((record for record in records if record["batch_id"] == current_batch_id), None)
            current_created = current["created_at"] if current else None
        blocked = {"draft", "queued", "submitted", "processing", "needs_user_action", "published", "unknown"}
        for target in selected:
            ancestor_id = target.get("retry_of_target_id")
            visited_ancestors = set()
            while ancestor_id:
                if ancestor_id in visited_ancestors or ancestor_id not in by_id:
                    raise PublishingError("retry_lineage_invalid", "发布重试来源关联异常", 409)
                visited_ancestors.add(ancestor_id)
                ancestor = by_id[ancestor_id]["target"]
                if ancestor["status"] != "failed":
                    raise PublishingError("retry_source_changed", "原发布任务已不再确定失败，请刷新记录后重新核对", 409)
                ancestor_id = ancestor.get("retry_of_target_id")
            root_id = origin(target)
            for record in records:
                candidate = record["target"]
                if not candidate.get("retry_of_target_id") or record["batch_id"] == current_batch_id \
                        or candidate["status"] not in blocked or origin(candidate) != root_id:
                    continue
                if current_created and candidate["status"] == "draft" and record["created_at"] > current_created:
                    continue
                raise PublishingError("retry_lineage_conflict",
                    "该失败账号已有待确认或已提交的重试任务，请查看发布记录", 409)

    def _recheck_retry_sources(self, user_id: str, targets: list[dict]):
        """Refresh every acknowledged ancestor Flow before another external write."""
        checked_batches = set()
        for target in targets:
            ancestor_id = target.get("retry_of_target_id")
            seen = set()
            while ancestor_id:
                if ancestor_id in seen:
                    raise PublishingError("retry_lineage_invalid", "发布重试来源关联异常", 409)
                seen.add(ancestor_id)
                row = self.store.one("SELECT t.value,b.id AS batch_id,b.value AS batch_value "
                    "FROM publishing_targets t JOIN publishing_batches b ON b.id=t.batch_id "
                    "WHERE t.id=? AND t.user_id=?", (ancestor_id, user_id))
                if not row:
                    raise PublishingError("retry_lineage_invalid", "发布重试来源不存在", 409)
                source_batch = json.loads(row["batch_value"])
                if source_batch.get("flow_id") and row["batch_id"] not in checked_batches:
                    self.refresh(user_id, row["batch_id"])
                    checked_batches.add(row["batch_id"])
                    row = self.store.one("SELECT t.value,b.id AS batch_id,b.value AS batch_value "
                        "FROM publishing_targets t JOIN publishing_batches b ON b.id=t.batch_id "
                        "WHERE t.id=? AND t.user_id=?", (ancestor_id, user_id))
                    if not row:
                        raise PublishingError("retry_lineage_invalid", "发布重试来源不存在", 409)
                ancestor = json.loads(row["value"])
                if ancestor["status"] != "failed":
                    raise PublishingError("retry_source_changed", "原发布任务已不再确定失败，不能重复提交", 409)
                ancestor_id = ancestor.get("retry_of_target_id")

    def confirm(self, user_id: str, batch_id: str, expected_version: int,
                snapshot_hash: str, *, workflow_control=None):
        self.require_legacy_execution(user_id)
        self._auth(user_id)
        value, targets, public = self._read_batch(user_id, batch_id)
        def workflow_confirmation(db, current):
            guard = current.get("_workflow_control") or current.get("_workflow_origin")
            if not guard:
                return False
            row = db.execute("SELECT value FROM production_runs WHERE user_id=? AND id=?", (user_id, guard["run_id"])).fetchone()
            run = json.loads(row[0]) if row else {}
            if workflow_control is not None:
                from .workflow_execution_control import require_control
                if workflow_control != guard:
                    raise PublishingError("workflow_control_changed", "本次自动发布范围已变化，请重新确认", 409)
                require_control(db, user_id, guard["project_id"], lambda status, code, message: PublishingError(code, message, status), workflow_control)
                return False
            if run.get("control_mode") != "manual" or guard.get("project_id") not in {None, run.get("project_id")}:
                raise PublishingError("run_active", "请先转为逐步制作，再确认本次发布", 409)
            from .workflow_execution_publish import current_publication_matches
            if guard.get("source_fingerprint"):
                from .workflow_execution_publish import workflow_source_fingerprint
                if workflow_source_fingerprint(db, user_id, run) != guard["source_fingerprint"]:
                    raise PublishingError("publication_source_changed", "制作内容在发布准备后已有变化，请重新查看当前内容", 409)
            actual_targets = [json.loads(row[0]) for row in db.execute("SELECT value FROM publishing_targets WHERE user_id=? AND batch_id=?", (user_id, current["id"]))]
            if not current_publication_matches(db, user_id, run, current, actual_targets, compare_copy=bool(guard.get("project_id"))):
                raise PublishingError("publication_source_changed", "当前成片、文案或封面已变化，原计划仍保留，请重新准备当前内容", 409)
            return True
        with self.store.transaction() as db:
            workflow_confirmation(db, value)
        if snapshot_hash != value["snapshot_hash"]:
            raise PublishingError("snapshot_changed", "发布内容已变化，请重新核对", 409)
        if value["status"] not in ("draft", "paused_auth", "paused"):
            # A repeated click may not create another Flow, even after process restart.
            if expected_version in (1, value["version"]):
                return public
            raise PublishingError("version_conflict", "发布记录版本已变化", 409)
        if expected_version != value["version"]:
            raise PublishingError("version_conflict", "发布记录版本已变化", 409)
        from .publishing_queue import validate_publication_time, publication_time
        scheduled = value.get("publish_at") and publication_time(value["publish_at"]) > datetime.now(timezone.utc)
        if value["status"] == "draft" or scheduled:
            validate_publication_time(value.get("publish_at"))
        if any(item.get("level") == "error" for item in value.get("checks") or []):
            raise PublishingError("preflight_failed", "发布前检查未通过，请查看逐账号提示", 409)
        try:
            credentials = self._credentials(user_id, value.get("provider_region"))
        except IntegrationError as exc:
            raise PublishingError(exc.code, exc.message, exc.status) from None
        if credentials["generation"] != value["provider_generation"] or credentials["base_url"] != value["provider_region"]:
            raise PublishingError("integration_changed", "AiToEarn 密钥或区域已更换，请重新准备发布", 409)
        with self.store.transaction() as db:
            row = db.execute("SELECT status,version,value FROM publishing_batches WHERE id=? AND user_id=?",
                (batch_id, user_id)).fetchone()
            if not row:
                raise PublishingError("not_found", "发布记录不存在", 404)
            current = json.loads(row["value"])
            manual_confirmation = workflow_confirmation(db, current)
            if current["snapshot_hash"] != snapshot_hash:
                raise PublishingError("snapshot_changed", "发布内容已变化，请重新核对", 409)
            if row["status"] not in ("draft", "paused_auth", "paused"):
                return self.get(user_id, batch_id)
            if row["version"] != expected_version:
                raise PublishingError("version_conflict", "发布记录版本已变化，请刷新后重试", 409)
            _, targets, _ = self._read_batch(user_id, batch_id)
            if current.get("parent_batch_id"):
                self._assert_retry_lineage(db, user_id, targets, batch_id)
            pending = [target for target in targets if target["status"] in {"draft", "queued"}]
            if not pending:
                raise PublishingError("no_pending_targets", "没有尚未提交的账号，请刷新查看平台结果", 409)
            from .publishing_duplicates import assert_no_duplicate
            assert_no_duplicate(db,user_id,batch_id,current,targets)
            if value.get("provider_region") == BROWSER_REGION:
                for target in pending:
                    if db.execute("SELECT id FROM publishing_attempts WHERE batch_id=? AND kind=? LIMIT 1",
                        (batch_id, "browser_submit:" + target["id"])).fetchone():
                        raise PublishingError("result_unknown", "部分账号已有提交尝试，请先核对平台结果", 409)
            next_status = "scheduled" if scheduled else "queued"
            if manual_confirmation:
                current["_workflow_origin"] = current.pop("_workflow_control", current.get("_workflow_origin"))
            current.update(status=next_status, version=current["version"] + 1,
                error=None, updated_at=now(), confirmed_at=now())
            db.execute("UPDATE publishing_batches SET status=?,version=?,value=?,updated_at=? WHERE id=?",
                (next_status, current["version"], encoded(current), current["updated_at"], batch_id))
            for target in targets:
                if value.get("provider_region") == BROWSER_REGION and target["status"] not in {"draft", "queued"}:
                    continue
                target["status"] = "queued"
                db.execute("UPDATE publishing_targets SET status=?,value=? WHERE id=? AND batch_id=?",
                    ("queued", encoded(target), target["id"], batch_id))
            db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                (batch_id, None, "confirmed", encoded({"target_count": len(targets)}), now()))
            if manual_confirmation:
                db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                    (batch_id, None, "workflow_manual_confirmation", encoded({"run_id": current["_workflow_origin"]["run_id"]}), now()))
        if next_status == "queued":
            self.pool.submit(self._execute, user_id, batch_id)
        else:
            self.queue.wake.set()
        return self.get(user_id, batch_id)

    def confirm_many(self, user_id: str, items: list[PublishManyConfirmItem]):
        self._auth(user_id)
        # Check ownership/consent for the entire displayed list before queuing.
        if len({item.batch_id for item in items}) != len(items):
            raise PublishingError("duplicate_batch", "同一发布任务只能确认一次", 400)
        for item in items:
            if item.confirm is not True:
                raise PublishingError("confirmation_required", "请核对完整清单并明确确认提交", 400)
            self._read_batch(user_id, item.batch_id)
        results = []
        for item in items:
            try:
                batch = self.confirm(user_id, item.batch_id, item.expected_version, item.snapshot_hash)
                results.append({"batch_id": item.batch_id, "batch": batch})
            except PublishingError as exc:
                if exc.status in {401, 403} or exc.code == "session_unavailable":
                    raise
                results.append({"batch_id": item.batch_id, "error": {"code": exc.code, "message": exc.message}})
        return {"items": results}

    def _fresh_remote(self, user_id: str, value: dict, targets: list[dict]):
        if self.stop.is_set() or self.closing_requested.is_set():
            raise PublishingError("service_stopping", "工作台正在退出，请重新登录并确认发布", 409)
        client, credentials = self._client(user_id, value.get("provider_region"))
        try:
            if credentials["generation"] != value["provider_generation"] or credentials["base_url"] != value["provider_region"]:
                raise PublishingError("integration_changed", "AiToEarn 密钥或区域已更换", 409)
            checks = self._remote_checks(client, targets, value["video_metadata"], value["video_size"], value.get("cover_metadata") or {})
            if not value["body"].strip() and credentials["base_url"] != BROWSER_REGION:
                checks.append({"level": "error", "code": "body_required", "message": "请填写统一发布正文"})
            self._set_batch(value["id"], checks=checks)
            if any(item["level"] == "error" for item in checks):
                raise PublishingError("preflight_failed", "目标账号或平台选项已变化，请重新准备", 409)
            self._verify_frozen(user_id, value, targets)
            return client
        except BaseException:
            self._close_client(client)
            raise

    def _outbound_ready(self, user_id: str, value: dict):
        """Narrow the account/key race to the instant before an outbound write."""
        if self.stop.is_set() or self.closing_requested.is_set():
            raise PublishingError("service_stopping", "工作台正在退出，请重新登录并确认发布", 409)
        current = self._read_batch(user_id, value["id"])[0]
        if current["status"] in {"paused", "cancelled"} or current["version"] != value["version"]:
            raise PublishingError("publish_controlled", "任务已暂停或取消，未提交账号已停止", 409)
        guard = current.get("_workflow_control")
        if guard:
            # Outbound callers already hold outbound_lock. Read only the Store
            # here; never acquire the orchestration manager lock in reverse.
            row = self.store.one("SELECT value FROM production_runs WHERE user_id=? AND id=?", (user_id, guard.get("run_id")))
            run = json.loads(row["value"]) if row else {}
            if (run.get("project_id") != guard.get("project_id") or run.get("status") != "running"
                    or run.get("control_mode", "automatic") != "automatic" or run.get("control_version", 1) != guard.get("control_version")):
                raise PublishingError("publish_controlled", "自动发布已停止，已提交账号仍会继续查询结果", 409)
            expires = (run.get("configuration", {}).get("authorization") or {}).get("expires_at")
            try:
                valid = expires and datetime.fromisoformat(expires.replace("Z", "+00:00")) > datetime.now(timezone.utc)
            except (ValueError, TypeError):
                valid = False
            if not valid:
                raise PublishingError("authorization_expired", "本次发布授权已到期，请重新确认后继续", 409)
        self._auth(user_id)
        try:
            credentials = self._credentials(user_id, value.get("provider_region"))
        except IntegrationError as exc:
            raise PublishingError(exc.code, exc.message, exc.status) from None
        if credentials["generation"] != value["provider_generation"] or credentials["base_url"] != value["provider_region"]:
            raise PublishingError("integration_changed", "AiToEarn 密钥或区域已更换，请重新准备发布", 409)

    def _execute(self, user_id: str, batch_id: str):
        if self.stop.is_set():
            return
        initial, _, _ = self._read_batch(user_id, batch_id)
        if initial.get("provider_region") == BROWSER_REGION:
            from .browser_publish_worker import execute
            execute(self, user_id, batch_id)
            return
        flow_attempt = None
        try:
            value, targets, _ = self._read_batch(user_id, batch_id)
            if value["status"] != "queued":
                return
            if value.get("parent_batch_id"):
                self._recheck_retry_sources(user_id, targets)
            client = self._fresh_remote(user_id, value, targets)
            try:
                self._set_batch(batch_id, status="uploading")
                assets = [("video", value["video_path"], "video/mp4", None)]
                seen_covers = set()
                for target in targets:
                    cover_sha = target.get("cover_sha256") or value["cover_sha256"]
                    if cover_sha not in seen_covers:
                        seen_covers.add(cover_sha)
                        assets.append(("cover", target.get("cover_path") or value["cover_path"],
                            target.get("cover_mime") or value["cover_mime"], cover_sha))
                for kind, path, mime, cover_sha in assets:
                    value, targets, _ = self._read_batch(user_id, batch_id)
                    uploaded_covers = dict(value.get("uploaded_covers") or {})
                    if cover_sha == value["cover_sha256"] and value.get("uploaded_cover_url"):
                        uploaded_covers.setdefault(cover_sha, value["uploaded_cover_url"])
                    if (kind == "video" and value.get("video_url")) or (cover_sha and cover_sha in uploaded_covers):
                        continue
                    with self.outbound_lock:
                        with self.session_lock:
                            self._outbound_ready(user_id, value)
                            attempt = self._attempt(batch_id, "upload_" + kind)
                        try:
                            url = self._provider_call(client.upload, path, mime)
                        except BaseException:
                            self._finish_attempt(attempt, "failed")
                            raise
                    if not isinstance(url, str) or not url.startswith("https://"):
                        raise PublishingError("upload_invalid_response", "素材上传结果无效", 502)
                    if kind == "video":
                        self._set_batch(batch_id, video_url=url)
                    else:
                        uploaded_covers[cover_sha] = url
                        changes = {"uploaded_covers": uploaded_covers}
                        if cover_sha == value["cover_sha256"]:
                            changes["uploaded_cover_url"] = url
                        self._set_batch(batch_id, **changes)
                    self._finish_attempt(attempt, "succeeded")
            finally:
                self._close_client(client)
            value, targets, _ = self._read_batch(user_id, batch_id)
            if value.get("parent_batch_id"):
                self._recheck_retry_sources(user_id, targets)
            client = self._fresh_remote(user_id, value, targets)
            try:
                uploaded_covers = value.get("uploaded_covers") or {}
                content = {"title": value["title"], "body": value["body"],
                    "video_url": value["video_url"],
                    "cover_url": uploaded_covers.get(value["cover_sha256"]) or value.get("uploaded_cover_url")}
                items = [{"platform": target["platform"], "account_id": target["account_id"],
                    "title": target["title"], "body": target["body"], "option": target["option"],
                    "video_url": value["video_url"], "cover_url": uploaded_covers.get(
                        target.get("cover_sha256") or value["cover_sha256"])}
                    for target in targets]
                payload = self._provider_call(client.prepare_flow, content, items)
                with self.outbound_lock:
                    with self.session_lock:
                        self._outbound_ready(user_id, value)
                        self._set_batch(batch_id, status="creating_flow")
                        flow_attempt = self._attempt(batch_id, "create_flow")
                        result = self._provider_call(client.submit_flow, payload)
                flow_id = result.get("flowId") if isinstance(result, dict) else None
                if not isinstance(flow_id, (str, int)) or not str(flow_id):
                    raise PublishingError("flow_unknown", "平台未返回可核验的发布任务编号", 502)
                flow_id = str(flow_id)
                tasks = result.get("tasks") if isinstance(result.get("tasks"), list) else []
                self._record_flow_accepted(batch_id, flow_id, tasks, flow_attempt)
                flow_attempt = None
            finally:
                self._close_client(client)
        except PublishingError as exc:
            if exc.code == "publish_controlled":
                return
            value, _, _ = self._read_batch(user_id, batch_id)
            if value.get("flow_id"):
                return
            if flow_attempt:
                self._finish_attempt(flow_attempt, "unknown")
            if value["status"] == "creating_flow" or flow_attempt:
                status = "unknown"
                message = "平台任务提交结果待核对，请勿重复发布"
            elif exc.code.startswith("session_") or exc.code == "service_stopping":
                status = "paused_auth"
                message = exc.message
            else:
                status = "failed"
                message = exc.message
            self._set_batch(batch_id, status=status, error={"code": exc.code, "message": message})
            if status in ("unknown", "failed"):
                for target in self._read_batch(user_id, batch_id)[1]:
                    if target["status"] in ("draft", "queued"):
                        self._set_target(batch_id, target["id"], status=status, error=message)
        except Exception:
            value, _, _ = self._read_batch(user_id, batch_id)
            if value.get("flow_id"):
                return
            if flow_attempt:
                self._finish_attempt(flow_attempt, "unknown")
            ambiguous = value["status"] == "creating_flow" or bool(flow_attempt)
            self._set_batch(batch_id, status="unknown" if ambiguous else "failed",
                error={"code": "result_unknown" if ambiguous else "publishing_failed",
                    "message": "平台提交结果待核对，请勿重复发布" if ambiguous else "发布准备失败，请查看连接和素材状态"})
            for target in self._read_batch(user_id, batch_id)[1]:
                if target["status"] in ("draft", "queued"):
                    self._set_target(batch_id, target["id"], status="unknown" if ambiguous else "failed",
                        error="平台提交结果待核对，请勿重复发布" if ambiguous else "发布准备失败")

    @staticmethod
    def _safe_url(value):
        if not isinstance(value, str) or len(value) > 2048:
            return None
        try:
            parsed = urlsplit(value)
        except ValueError:
            return None
        return value if parsed.scheme == "https" and parsed.netloc and not parsed.username and not parsed.password else None

    def _remote_status(self, task: dict, record: dict | None):
        source = record or task
        status = source.get("status")
        try:
            number = int(status) if not isinstance(status, bool) else None
        except (TypeError, ValueError):
            number = None
        work_id = source.get("platformWorkId") or task.get("platformWorkId")
        work_url = self._safe_url(source.get("workLink") or task.get("workLink"))
        result = {"work_id": str(work_id)[:300] if work_id is not None else None,
            "work_url": work_url, "remote_status": str(status)[:100] if status is not None else None,
            "checked_at": now(), "error": None, "action_url": None, "action_expires_at": None}
        if number == 1 and (result["work_id"] or work_url):
            result["status"] = "published"
        elif number == 1:
            result["status"] = "processing"
            result["error"] = "平台显示成功，作品编号或链接尚未返回；继续刷新核对"
        elif number == 8:
            result["status"] = "needs_user_action"
        elif number in (-1, 5):
            result["status"] = "failed"
            result["error"] = str(source.get("errorMsg") or task.get("errorMsg") or "平台发布失败")[:500]
        elif number == 9:
            result["status"] = "cancelled"
        elif number is None:
            result["status"] = "unknown"
            result["error"] = "平台返回无法识别的任务状态，请人工核对"
        else:
            result["status"] = "processing"
        return result

    def refresh(self, user_id: str, batch_id: str):
        with self.refresh_locks[hash(batch_id) % len(self.refresh_locks)]:
            return self._refresh_unlocked(user_id, batch_id)

    def _refresh_unlocked(self, user_id: str, batch_id: str):
        if self.manual_only:
            return self.get(user_id, batch_id)
        self._auth(user_id)
        value, targets, public = self._read_batch(user_id, batch_id)
        if value.get("provider_region") == BROWSER_REGION:
            from .browser_publish_worker import refresh
            return refresh(self, user_id, value, targets)
        if not value.get("flow_id"):
            return public
        client, credentials = self._client(user_id)
        try:
            if credentials["base_url"] != value["provider_region"]:
                raise PublishingError("integration_changed", "AiToEarn 服务区域已更换，无法核对原发布任务", 409)
            flow = self._provider_call(client.flow, value["flow_id"])
            if not isinstance(flow, dict) or str(flow.get("flowId")) != value["flow_id"] or not isinstance(flow.get("tasks"), list):
                raise PublishingError("provider_invalid_response", "AiToEarn 发布任务详情格式异常", 502)
            expected = {(target["platform"], target["account_id"]) for target in targets}
            actual = {(str(task.get("platform")), str(task.get("accountId"))) for task in flow["tasks"]
                if isinstance(task, dict)}
            if expected != actual or len(flow["tasks"]) != len(targets):
                raise PublishingError("flow_mismatch", "远端发布任务与已确认账号不一致，请人工核对", 409)
            records = self._provider_call(client.records, value["flow_id"], flow["tasks"])
            if not isinstance(records, list):
                raise PublishingError("provider_invalid_response", "AiToEarn 发布记录格式异常", 502)
            by_task = {str(record.get("taskId")): record for record in records
                if isinstance(record, dict) and record.get("taskId") is not None}
            by_identity = {(str(task.get("platform")), str(task.get("accountId"))): task
                for task in flow["tasks"] if isinstance(task, dict)}
            for target in targets:
                task = next((task for task in flow["tasks"] if isinstance(task, dict)
                    and target.get("task_id") and str(task.get("id")) == target["task_id"]), None)
                if task is None:
                    task = by_identity.get((target["platform"], target["account_id"]))
                if task is None or task.get("id") is None:
                    self._set_target(batch_id, target["id"], status="unknown",
                        error="平台任务详情中未找到该账号，请人工核对", checked_at=now())
                    continue
                task_id = str(task["id"])
                record = by_task.get(task_id)
                updated = self._remote_status(task, record)
                updated.update(task_id=task_id, record_id=task_id)
                if updated["status"] == "needs_user_action":
                    record_id = str(record.get("recordId") or task_id) if record else task_id
                    updated["record_id"] = record_id
                    try:
                        action = self._provider_call(client.user_action, record_id)
                    except PublishingError:
                        updated["error"] = "请在对应平台完成操作；手机操作链接暂不可用，请稍后刷新"
                    else:
                        if isinstance(action, dict):
                            updated["action_url"] = self._safe_url(action.get("actionUrl") or action.get("url")
                                or action.get("shortUrl") or action.get("shortLink"))
                            updated["action_expires_at"] = action.get("expiresAt") or action.get("expireAt")
                self._set_target(batch_id, target["id"], **updated)
            self._set_batch(batch_id, last_checked_at=now())
        finally:
            self._close_client(client)
        return self.get(user_id, batch_id)

    def discard(self, user_id: str, batch_id: str):
        """Remove a never-sent draft and its private frozen files only."""
        self._auth(user_id)
        with self.prepare_lock:
            value, _, _ = self._read_batch(user_id, batch_id)
            if value["status"] != "draft" or value.get("flow_id"):
                raise PublishingError("discard_unavailable", "只能删除尚未提交的发布草稿", 409)
            folder = (self.root / batch_id).resolve()
            moved = (self.root / f".discard-{batch_id}-{uuid.uuid4()}").resolve()
            if folder.parent != self.root or moved.parent != self.root or not folder.is_dir():
                raise PublishingError("media_unavailable", "草稿文件不存在，无法安全删除", 409)
            with self.store.transaction() as db:
                row = db.execute("SELECT status,value FROM publishing_batches WHERE id=? AND user_id=?",
                    (batch_id, user_id)).fetchone()
                attempt = db.execute("SELECT id FROM publishing_attempts WHERE batch_id=? LIMIT 1", (batch_id,)).fetchone()
                if not row or row["status"] != "draft" or attempt or json.loads(row["value"]).get("flow_id"):
                    raise PublishingError("discard_unavailable", "此草稿已有外部动作或状态已变化，不能删除", 409)
                try:
                    folder.rename(moved)
                except OSError:
                    raise PublishingError("discard_failed", "无法移动草稿文件，请关闭预览后重试", 409) from None
                try:
                    db.execute("DELETE FROM publishing_events WHERE batch_id=?", (batch_id,))
                    db.execute("DELETE FROM publishing_targets WHERE batch_id=? AND user_id=?", (batch_id, user_id))
                    db.execute("DELETE FROM publishing_batches WHERE id=? AND user_id=?", (batch_id, user_id))
                except BaseException:
                    moved.rename(folder)
                    raise
            if moved.parent == self.root:
                try:
                    shutil.rmtree(moved)
                except OSError:
                    raise PublishingError("discard_cleanup_failed", "草稿记录已删除，但文件清理失败，请检查本机发布目录", 500) from None
            return {"removed": True}

    def release_media(self, user_id: str, batch_id: str):
        """Keep receipts while explicitly removing a completed batch's local media."""
        self._auth(user_id)
        with ExitStack() as locks:
            locks.enter_context(self.prepare_lock)
            locks.enter_context(self.refresh_locks[hash(batch_id) % len(self.refresh_locks)])
            value, targets, _ = self._read_batch(user_id, batch_id)
            if value.get("media_released"):
                return {"released": True}
            terminal = {"published", "failed", "cancelled"}
            if value["status"] not in {"submitted", "failed", "cancelled"} or not targets or any(
                    target["status"] not in terminal for target in targets):
                raise PublishingError("release_unavailable",
                    "平台任务尚未全部结束，不能清理本地发布副本", 409)
            folder = (self.root / batch_id).resolve()
            moved = (self.root / f".released-{batch_id}-{uuid.uuid4()}").resolve()
            if folder.parent != self.root or moved.parent != self.root or not folder.is_dir():
                raise PublishingError("media_unavailable", "发布副本不存在，请刷新记录后重试", 409)
            with self.store.transaction() as db:
                row = db.execute("SELECT status,value FROM publishing_batches WHERE id=? AND user_id=?",
                    (batch_id, user_id)).fetchone()
                current_targets = db.execute("SELECT id,status,value FROM publishing_targets "
                    "WHERE batch_id=? AND user_id=?", (batch_id, user_id)).fetchall()
                if not row or not current_targets or row["status"] not in {"submitted", "failed"} or any(
                        item["status"] not in terminal for item in current_targets):
                    raise PublishingError("release_unavailable", "发布任务状态已变化，请刷新后重试", 409)
                current = json.loads(row["value"])
                if current.get("media_released"):
                    return {"released": True}
                try:
                    folder.rename(moved)
                except OSError:
                    raise PublishingError("release_failed", "无法移动发布副本，请关闭预览后重试", 409) from None
                try:
                    current.update(media_released=True, preview_url=None, cover_url=None, updated_at=now())
                    db.execute("UPDATE publishing_batches SET value=?,updated_at=? WHERE id=? AND user_id=?",
                        (encoded(current), current["updated_at"], batch_id, user_id))
                    for item in current_targets:
                        target = json.loads(item["value"])
                        target["cover_url"] = None
                        db.execute("UPDATE publishing_targets SET value=? WHERE id=?",
                            (encoded(target), item["id"]))
                    db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) "
                        "VALUES(?,?,?,?,?)", (batch_id, None, "media_released", encoded({"released": True}), now()))
                except BaseException:
                    moved.rename(folder)
                    raise
            try:
                shutil.rmtree(moved)
            except OSError:
                raise PublishingError("release_cleanup_failed",
                    "发布记录已保留，但本机副本清理未完成；重启工作台后会继续清理", 500) from None
            return {"released": True}

    def retry(self, user_id: str, batch_id: str, request_id: str, target_ids: list[str]):
        self.require_legacy_execution(user_id)
        """Create a new local draft from failed targets. Never resend the old Flow."""
        validated = PublishRetryInput.model_validate({"request_id": request_id, "target_ids": target_ids})
        request_id, target_ids = validated.request_id, validated.target_ids
        self._auth(user_id)
        if len(set(target_ids)) != len(target_ids) or not all(isinstance(item, str) and item for item in target_ids):
            raise PublishingError("invalid_targets", "请选择需要重新发布的失败账号", 400)
        with self.prepare_lock:
            original, targets, _ = self._read_batch(user_id, batch_id)
            if original.get("media_released"):
                raise PublishingError("retry_unavailable", "此发布记录的本地媒体副本已清理，无法重试", 409)
            selected = [target for target in targets if target["id"] in target_ids]
            if len(selected) != len(target_ids):
                raise PublishingError("invalid_targets", "发布目标不存在或不属于该记录", 404)
            signature = digest({"parent_batch_id": batch_id, "snapshot_hash": original["snapshot_hash"],
                "target_ids": sorted(target_ids)})
            old = self.store.one("SELECT id,payload_hash FROM publishing_batches WHERE user_id=? AND request_id=?",
                (user_id, request_id))
            if old:
                if old["payload_hash"] != signature:
                    raise PublishingError("idempotency_conflict", "该请求编号已用于另一条发布内容", 409)
                return self.get(user_id, old["id"])
            browser_retry = original.get("provider_region") == BROWSER_REGION
            if original["status"] == "unknown" and not browser_retry:
                raise PublishingError("result_unknown", "原发布结果尚未明确，不能重新提交", 409)
            if browser_retry:
                if original["status"] in ACTIVE_STATES | {"scheduled"}:
                    raise PublishingError("retry_unavailable", "原发布仍在进行，请等待当前提交结束后重试失败账号", 409)
                if any(target.get("status_conflict") for target in selected):
                    raise PublishingError("result_unknown", "所选账号的发布结果存在冲突，请先核对平台作品", 409)
            elif original.get("flow_id"):
                self.refresh(user_id, batch_id)
                original, targets, _ = self._read_batch(user_id, batch_id)
                selected = [target for target in targets if target["id"] in target_ids]
            elif original["status"] != "failed":
                raise PublishingError("retry_unavailable", "原发布任务尚未明确失败", 409)
            elif self.store.one("SELECT id FROM publishing_attempts WHERE batch_id=? AND kind='create_flow' LIMIT 1",
                    (batch_id,)):
                raise PublishingError("result_unknown", "原平台提交结果可能未返回，不能重新提交", 409)
            if any(target["status"] != "failed" for target in selected):
                raise PublishingError("retry_unavailable", "只能重新准备确认失败的账号", 409)
            if any(t["platform"] in {"xhs", "kuaishou"} and t.get("work_id") for t in selected):
                raise PublishingError("work_already_exists", "平台已有这条作品，请核对审核或申诉结果，不要重复发表", 409)
            with self.store.transaction() as db:
                self._assert_retry_lineage(db, user_id, selected)
            old_dir = (self.root / batch_id).resolve()
            old_video = Path(original["video_path"]).resolve()
            old_cover = Path(original["cover_path"]).resolve()
            if old_dir.parent != self.root or old_video != old_dir / "video.mp4" or old_cover.parent != old_dir \
                    or old_cover.name not in ("cover.png", "cover.jpg"):
                raise PublishingError("media_changed", "原发布包位置无效", 409)
            if not old_video.is_file() or not old_cover.is_file() or file_hash(old_video) != original["video_sha256"] \
                    or file_hash(old_cover) != original["cover_sha256"]:
                raise PublishingError("media_changed", "原发布素材已变化，不能安全重试", 409)
            source_covers = {original["cover_sha256"]: (old_cover, original["cover_mime"])}
            for target in selected:
                sha = target.get("cover_sha256") or original["cover_sha256"]
                source = Path(target.get("cover_path") or original["cover_path"]).resolve()
                allowed = {"cover.jpg", "cover.png"} | {
                    f"target-{item['id']}{suffix}" for item in targets
                    if (item.get("cover_sha256") or original["cover_sha256"]) == sha
                    for suffix in (".jpg", ".png")}
                if source.parent != old_dir or source.name not in allowed or not source.is_file() or file_hash(source) != sha:
                    raise PublishingError("media_changed", "原账号封面已变化，不能安全重试", 409)
                source_covers.setdefault(sha, (source, target.get("cover_mime") or original["cover_mime"]))
            self._check_storage_budget(user_id, old_video.stat().st_size + sum(
                asset[0].stat().st_size for asset in source_covers.values()))
            client, credentials = self._client(user_id, original.get("provider_region"))
            new_id = str(uuid.uuid4())
            new_dir = (self.root / new_id).resolve()
            if new_dir.parent != self.root:
                raise PublishingError("invalid_batch", "发布包位置无效", 500)
            new_dir.mkdir(parents=True, exist_ok=False)
            persisted = False
            try:
                new_video, new_cover = new_dir / "video.mp4", new_dir / old_cover.name
                # A hardlink would let changes to the old snapshot alter this
                # retry. Keep independent bytes and hashes for both records.
                shutil.copyfile(old_video, new_video)
                shutil.copyfile(old_cover, new_cover)
                if file_hash(new_video) != original["video_sha256"] or file_hash(new_cover) != original["cover_sha256"]:
                    raise PublishingError("media_changed", "复制原发布素材时内容发生变化", 409)
                config = load_config(self.store, user_id)
                try:
                    verify_video_decode(new_video, config["ffmpeg"])
                    metadata = self.media.probe(str(new_video), config["ffprobe"])
                except MediaFailure as exc:
                    raise PublishingError(exc.code, exc.message, 409) from None
                cover_metadata = probe_cover(new_cover, original["cover_mime"], config["ffprobe"], config["ffmpeg"])
                copied_covers = {original["cover_sha256"]: (new_cover, original["cover_mime"], cover_metadata)}
                new_targets = []
                from .publishing_official_page import new_options
                for item in selected:
                    new_target_id = str(uuid.uuid4())
                    sha = item.get("cover_sha256") or original["cover_sha256"]
                    if sha not in copied_covers:
                        source, mime = source_covers[sha]
                        suffix = ".png" if mime == "image/png" else ".jpg"
                        target_cover = new_dir / f"target-{new_target_id}{suffix}"
                        shutil.copyfile(source, target_cover)
                        if file_hash(target_cover) != sha:
                            raise PublishingError("media_changed", "复制原账号封面时内容发生变化", 409)
                        copied_covers[sha] = (target_cover, mime,
                            probe_cover(target_cover, mime, config["ffprobe"], config["ffmpeg"]))
                    target_cover, target_mime, target_metadata = copied_covers[sha]
                    new_targets.append({"id": new_target_id, "platform": item["platform"],
                        "account_id": item["account_id"], "account_name": item["account_name"],
                        "platform_name": item.get("platform_name", item["platform"]),
                        "title": item["title"], "body": item["body"], "option": new_options(item["platform"], item["account_id"], item["option"], title=item["title"], body=item["body"]),
                        "status": "draft", "retry_of_target_id": item["id"],
                        "origin_target_id": item.get("origin_target_id") or item["id"],
                        "cover_path": str(target_cover), "cover_mime": target_mime,
                        "cover_sha256": sha, "cover_metadata": target_metadata,
                        "cover_url": f"/api/publishing/batches/{new_id}/targets/{new_target_id}/cover"})
                checks = self._remote_checks(client, new_targets, metadata, new_video.stat().st_size, cover_metadata)
                if not original["body"].strip():
                    checks.append({"level": "error", "code": "body_required", "message": "请填写统一发布正文"})
                stamp = now()
                snapshot = {"user_id": user_id, "request_id": request_id,
                    "parent_batch_id": batch_id, "retry_of_target_ids": sorted(target_ids),
                    "video_sha256": original["video_sha256"], "cover_sha256": original["cover_sha256"],
                    "provider_generation": credentials["generation"], "provider_region": credentials["base_url"],
                    "targets": [{key: item[key] for key in ("platform", "account_id", "title", "body", "option", "cover_sha256")}
                        for item in new_targets]}
                value = {"id": new_id, "request_id": request_id, "media_job_id": original["media_job_id"],
                    "parent_batch_id": batch_id, "retry_of_target_ids": target_ids,
                    "status": "draft", "version": 1, "snapshot_hash": digest(snapshot),
                    "title": original["title"], "body": original["body"],
                    "created_at": stamp, "updated_at": stamp,
                    "preview_url": f"/api/publishing/batches/{new_id}/video",
                    "cover_url": f"/api/publishing/batches/{new_id}/cover", "checks": checks,
                    "video_path": str(new_video), "video_sha256": original["video_sha256"],
                    "video_size": new_video.stat().st_size, "video_metadata": metadata,
                    "snapshot_bytes": new_video.stat().st_size + sum(asset[2]["size"] for asset in copied_covers.values()),
                    "cover_path": str(new_cover), "cover_mime": original["cover_mime"],
                    "cover_metadata": cover_metadata,
                    "cover_sha256": original["cover_sha256"],
                    "provider_generation": credentials["generation"],
                    "provider_region": credentials["base_url"], "flow_id": None}
                with self.store.transaction() as db:
                    self._assert_retry_lineage(db, user_id, selected)
                    assign_number(db, "publishing_batches", user_id, value)
                    db.execute("INSERT INTO publishing_batches(id,user_id,request_id,payload_hash,status,version,value,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)", (new_id, user_id, request_id, signature,
                            "draft", 1, encoded(value), stamp, stamp))
                    for item in new_targets:
                        assign_number(db, "publishing_targets", user_id, item)
                        db.execute("INSERT INTO publishing_targets(id,batch_id,user_id,status,value) VALUES(?,?,?,?,?)",
                            (item["id"], new_id, user_id, "draft", encoded(item)))
                    db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                        (new_id, None, "retry_draft_created", encoded({"parent_batch_id": batch_id,
                            "retry_of_target_ids": target_ids}), stamp))
                persisted = True
                return _public_batch(value, new_targets)
            finally:
                self._close_client(client)
                if not persisted and new_dir.parent == self.root:
                    shutil.rmtree(new_dir, ignore_errors=True)

    def list(self, user_id: str, limit: int = 50, offset: int = 0, status: str = "", query: str = "", platform: str = ""):
        self._auth(user_id)
        if not 1 <= limit <= 100 or offset < 0:
            raise PublishingError("invalid_request", "发布记录分页参数无效", 400)
        from .publishing_records import record_filter
        where, args = record_filter(user_id, status, query, platform)
        total_row = self.store.one("SELECT COUNT(*) AS total FROM publishing_batches b WHERE " + where, tuple(args))
        rows = self.store.all("SELECT b.id,b.status,b.value FROM publishing_batches b WHERE " + where +
            " ORDER BY b.created_at DESC,b.id DESC LIMIT ? OFFSET ?", tuple(args + [limit, offset]))
        counts_by_batch = {}
        display_by_batch = {}
        if rows:
            placeholders = ",".join("?" for _ in rows)
            for count_row in self.store.all(
                    f"SELECT batch_id,status,COUNT(*) AS count FROM publishing_targets "
                    f"WHERE batch_id IN ({placeholders}) GROUP BY batch_id,status",
                    tuple(row["id"] for row in rows)):
                counts_by_batch.setdefault(count_row["batch_id"], {})[count_row["status"]] = count_row["count"]
            for target_row in self.store.all(f"SELECT batch_id,value FROM publishing_targets WHERE batch_id IN ({placeholders})", tuple(row["id"] for row in rows)):
                target = json.loads(target_row["value"])
                state = (target.get("moderation") or {}).get("state")
                key = "moderation_" + state if state in {"rejected", "restricted", "removed"} else target["status"]
                bucket = display_by_batch.setdefault(target_row["batch_id"], {})
                bucket[key] = bucket.get(key, 0) + 1
        items = []
        for row in rows:
            value = json.loads(row["value"])
            items.append({"id": row["id"], "status": row["status"],
                "title": value.get("title", ""), "created_at": value.get("created_at"),
                "updated_at": value.get("updated_at"), "counts": counts_by_batch.get(row["id"], {}),
                "media_released": bool(value.get("media_released")),
                "publish_at": value.get("publish_at"),
                "targets": []})
            display = display_by_batch.get(row["id"], {})
            if any(k.startswith("moderation_") for k in display): items[-1]["display_counts"] = display
        return {"items": items, "total": total_row["total"] if total_row else 0,
            "limit": limit, "offset": offset}

    def get(self, user_id: str, batch_id: str):
        self._auth(user_id)
        result = self._read_batch(user_id, batch_id, events=True)[2]
        manual = getattr(self, 'manual_service', None)
        if manual:
            records = manual.legacy_records(user_id, batch_id)
            for target in result['targets']:
                if target['id'] in records: target['manual_record'] = records[target['id']]
        return result

    def cover(self, user_id: str, batch_id: str):
        self._auth(user_id)
        value, _, _ = self._read_batch(user_id, batch_id)
        if value.get("media_released"):
            raise PublishingError("media_released", "本地发布副本已清理", 410)
        path = Path(value["cover_path"]).resolve()
        expected = (self.root / batch_id).resolve()
        if expected.parent != self.root or path.parent != expected or not path.is_file() or file_hash(path) != value["cover_sha256"]:
            raise PublishingError("cover_unavailable", "封面文件不存在或已变化", 404)
        return path, value["cover_mime"]

    def target_cover(self, user_id: str, batch_id: str, target_id: str):
        self._auth(user_id)
        value, targets, _ = self._read_batch(user_id, batch_id)
        if value.get("media_released"):
            raise PublishingError("media_released", "本地发布副本已清理", 410)
        target = next((item for item in targets if item["id"] == target_id), None)
        if target is None:
            raise PublishingError("not_found", "发布目标不存在", 404)
        path = Path(target.get("cover_path") or value["cover_path"]).resolve()
        expected = (self.root / batch_id).resolve()
        sha = target.get("cover_sha256") or value["cover_sha256"]
        allowed = {"cover.jpg", "cover.png"} | {
            f"target-{item['id']}{suffix}" for item in targets
            if (item.get("cover_sha256") or value["cover_sha256"]) == sha
            for suffix in (".jpg", ".png")}
        if expected.parent != self.root or path.parent != expected or path.name not in allowed \
                or not path.is_file() or file_hash(path) != sha:
            raise PublishingError("cover_unavailable", "账号封面不存在或已变化", 404)
        return path, target.get("cover_mime") or value["cover_mime"]

    def video(self, user_id: str, batch_id: str):
        self._auth(user_id)
        value, _, _ = self._read_batch(user_id, batch_id)
        if value.get("media_released"):
            raise PublishingError("media_released", "本地发布副本已清理", 410)
        path = Path(value["video_path"]).resolve()
        expected = (self.root / batch_id).resolve()
        if expected.parent != self.root or path != expected / "video.mp4" or not path.is_file() \
                or file_hash(path) != value["video_sha256"]:
            raise PublishingError("media_unavailable", "待发布成片不存在或已变化", 404)
        return path


def create_publishing_router(app, authenticated, ApiError):
    from .publishing_connectors import ConnectorError
    router = APIRouter(prefix="/api/publishing")

    def invoke(method, auth, *args):
        try:
            return method(str(auth["user"]["id"]), *args)
        except (PublishingError, BrowserPublishError, ConnectorError) as exc:
            error = ApiError(exc.status, exc.code, exc.message)
            error.details = getattr(exc, "details", None)
            raise error from None

    @router.get("/browser/catalog")
    def browser_catalog(auth=Depends(authenticated)):
        return invoke(app.state.publishing.browser_accounts.catalog, auth)

    @router.post("/browser/logins", status_code=202)
    def browser_login(body: BrowserLoginInput, auth=Depends(authenticated)):
        if body.account_id is None:
            return invoke(app.state.publishing.browser_accounts.start_login, auth, body.platform)
        return invoke(app.state.publishing.browser_accounts.start_login, auth, body.platform, body.account_id)

    @router.get("/browser/logins/{login_id}")
    def browser_login_status(login_id: str, auth=Depends(authenticated)):
        return invoke(app.state.publishing.browser_accounts.login_status, auth, login_id)

    @router.delete("/browser/logins/{login_id}")
    def browser_login_cancel(login_id: str, auth=Depends(authenticated)):
        return invoke(app.state.publishing.browser_accounts.cancel_login, auth, login_id)

    @router.post("/browser/accounts/{account_id}/check")
    def browser_account_check(account_id: str, auth=Depends(authenticated)):
        return invoke(app.state.publishing.browser_accounts.check, auth, account_id)

    @router.get("/catalog")
    def catalog(cached_only: bool = False, auth=Depends(authenticated)):
        return invoke(app.state.publishing.cached_catalog if cached_only else app.state.publishing.catalog, auth)

    @router.patch("/browser/accounts/{account_id}/group")
    def browser_account_group(account_id: str, body: BrowserGroupInput, auth=Depends(authenticated)):
        return invoke(app.state.publishing.browser_accounts.set_group, auth, account_id, body.group)

    @router.get("/options")
    def options(platform: str, account_id: str, mode: str = "", auth=Depends(authenticated)):
        return invoke(app.state.publishing.options, auth, platform, account_id, mode)

    @router.post("/batches")
    def prepare(body: PublishCreateInput, auth=Depends(authenticated)):
        return {"batch": invoke(app.state.publishing.prepare, auth, body)}

    @router.post("/batches/prepare-many")
    def prepare_many(body: PublishManyInput, auth=Depends(authenticated)):
        return invoke(app.state.publishing.prepare_many, auth, body.items)

    @router.post("/batches/confirm-many", status_code=202)
    def confirm_many(body: PublishManyConfirmInput, auth=Depends(authenticated)):
        return invoke(app.state.publishing.confirm_many, auth, body.items)

    @router.post("/batches/{batch_id}/confirm", status_code=202)
    def confirm(batch_id: str, body: PublishConfirmInput, auth=Depends(authenticated)):
        if body.confirm is not True:
            raise ApiError(400, "confirmation_required", "请核对内容并明确确认提交")
        return {"batch": invoke(app.state.publishing.confirm, auth, batch_id,
            body.expected_version, body.snapshot_hash)}

    @router.get("/batches")
    def listing(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                status: str = "", query: str = Query("", max_length=100), platform: str = Query("", max_length=100),
                auth=Depends(authenticated)):
        return invoke(app.state.publishing.list, auth, limit, offset, status, query, platform)

    @router.get("/records.csv")
    def export_records(status: str = "", query: str = Query("", max_length=100), platform: str = Query("", max_length=100),
                       auth=Depends(authenticated)):
        from .publishing_records import export_receipts
        content = invoke(lambda user_id: export_receipts(app.state.publishing, user_id, status, query, platform), auth)
        return Response(content=content, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="publishing-records.csv"', "Cache-Control": "no-store"})

    @router.get("/batches/{batch_id}")
    def detail(batch_id: str, auth=Depends(authenticated)):
        return {"batch": invoke(app.state.publishing.get, auth, batch_id)}

    @router.patch("/batches/{batch_id}")
    def update_draft(batch_id: str, body: PublishDraftUpdateInput, auth=Depends(authenticated)):
        return {"batch": invoke(app.state.publishing.update_draft, auth, batch_id, body)}

    @router.post("/batches/{batch_id}/refresh")
    def refresh(batch_id: str, auth=Depends(authenticated)):
        return {"batch": invoke(app.state.publishing.refresh, auth, batch_id)}

    @router.post("/batches/{batch_id}/control")
    def control(batch_id: str, body: PublishControlInput, auth=Depends(authenticated)):
        if body.confirm is not True:
            raise ApiError(400, "confirmation_required", "请明确确认本次操作")
        return {"batch": invoke(app.state.publishing.queue.control, auth, batch_id, body.action, body.expected_version)}

    @router.post("/batches/{batch_id}/retry")
    def retry(batch_id: str, body: PublishRetryInput, auth=Depends(authenticated)):
        return {"batch": invoke(app.state.publishing.retry, auth, batch_id,
            body.request_id, body.target_ids)}

    @router.delete("/batches/{batch_id}")
    def discard(batch_id: str, body: PublishDiscardInput, auth=Depends(authenticated)):
        if body.confirm is not True:
            raise ApiError(400, "confirmation_required", "请确认删除尚未提交的草稿")
        return invoke(app.state.publishing.discard, auth, batch_id)

    @router.post("/batches/{batch_id}/release-media")
    def release_media(batch_id: str, body: PublishDiscardInput, auth=Depends(authenticated)):
        if body.confirm is not True:
            raise ApiError(400, "confirmation_required", "请确认清理本机发布副本")
        return invoke(app.state.publishing.release_media, auth, batch_id)

    @file_route(router, app, "/batches/{batch_id}/cover")
    def cover(batch_id: str, auth=Depends(authenticated)):
        path, mime = invoke(app.state.publishing.cover, auth, batch_id)
        return FileResponse(path, media_type=mime)

    @file_route(router, app, "/batches/{batch_id}/targets/{target_id}/cover")
    def target_cover(batch_id: str, target_id: str, auth=Depends(authenticated)):
        path, mime = invoke(app.state.publishing.target_cover, auth, batch_id, target_id)
        return FileResponse(path, media_type=mime)

    @file_route(router, app, "/batches/{batch_id}/video")
    def video(batch_id: str, auth=Depends(authenticated)):
        path = invoke(app.state.publishing.video, auth, batch_id)
        return FileResponse(path, media_type="video/mp4")

    from .publishing_resolution import register_resolution
    register_resolution(router, app, authenticated, invoke)
    from .publishing_connector_service import register_connector_updates
    register_connector_updates(router, app, authenticated, invoke)
    from .publishing_work_link import register_work_link
    register_work_link(router, app, authenticated, invoke)
    from .publishing_handoff import register_handoffs
    register_handoffs(router, app, authenticated, invoke)
    from .publishing_preferences import register_preferences
    register_preferences(router, app, authenticated, invoke)
    from .publication_materials import register_materials
    register_materials(router, app, authenticated, invoke)
    return router
