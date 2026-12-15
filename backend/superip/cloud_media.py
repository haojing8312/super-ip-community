"""Authenticated Admin media client shared by desktop, CLI and MCP.

The adapter never talks to a media vendor. Durable records contain the local
account key and Admin IDs, never a session token. A failed job submission is
recovered by reading Admin jobs; it is never silently submitted a second time.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Callable
from urllib.parse import quote as url_quote, urlsplit
import uuid

from .http_retry import read_retry_delay

import httpx


_CHUNK = 64 * 1024
_JSON_LIMIT = 2 * 1024 * 1024
_STATUSES = {"queued", "submitting", "running", "succeeded", "failed", "reconciliation_required"}
_TERMINAL = {"succeeded", "failed", "reconciliation_required"}
_KINDS = {"voice_sample", "avatar_video", "avatar_image", "audio", "image", "video"}
_LEGACY_OPERATIONS = {"voice_clone", "tts", "lip_sync", "photo_avatar", "economy_avatar"}
_GENERATION_OPERATIONS = {"image_generate", "image_edit", "audio_generate", "audio_transform", "video_generate", "video_transform", "media_analyze"}
_SPEECH_OPERATIONS = {"speech_transcribe", "speech_align"}
_OPERATIONS = _LEGACY_OPERATIONS | _GENERATION_OPERATIONS | _SPEECH_OPERATIONS
_MESSAGES = {
    "harness_report_conflict": "这条剪辑统计已存在。",
    "source_access_unavailable": "素材读取校验未通过，本次生成尚未提交，请查看任务状态和积分结算记录。",
    "image_upload_too_large": "图片提交过大，生成未开始，本次处理已结束，请查看积分结算记录。",
    "delivery_timeout_refunded": "任务已超时结束，未结算冻结积分已释放，已有结果保留，可继续未完成部分。",
    "avatar_style_updated": "衣服和场景已更新，请刷新后重新确认。",
    "avatar_style_invalid": "所选衣服、场景或补充要求不完整，请检查后重试。",
    "avatar_style_not_published": "衣服和场景尚未配置，请联系管理员。",
    "avatar_style_unavailable": "形象素材暂时无法读取，请稍后重试。",
    "photo_segments_unavailable": "长配音暂未开放，请稍后再试",
    "photo_assembly_failed": "片段已保存，可免费重试合成，不会重新生成片段。",
    "photo_parts_failed": "部分片段未完成，已完成片段已保留；费用核对完成后可继续生成未完成部分。",
    "economy_unavailable": "当前数字人生成服务暂不可用，请稍后再试",
    "template_in_progress": "同一形象正在创建模板，请完成后再提交，避免重复花费",
    "template_audio_unavailable": "短配音准备失败，请稍后重试，本次尚未开始生成",
    "economy_video_failed": "视频未完成，形象模板已保存，可使用模板重试；已完成部分按实际费用结算",
    "economy_assembly_failed": "片段已保存，完整视频尚未合成。可免费重试合成，不会重新生成片段。",
    "economy_template_failed": "形象模板未生成，完整视频尚未提交，冻结积分已退回",
    "billing_confirmation_required": "结果已保存，正在自动结算积分",
    "billing_cost_pending": "生成结果已保存，正在确认本次所需积分",
    "invalid_session": "会话已失效，请重新登录",
    "account_disabled": "账号已停用，请联系管理员",
    "session_refreshed": "登录状态已恢复，本次尚未提交，请重新确认后重试",
    "insufficient_points": "可用积分不足，请在顶部“积分”中购买积分后重试",
    "quote_expired": "积分报价已过期，请重新确认",
    "quote_amount_mismatch": "确认的积分与报价不一致，请重新确认",
    "quote_not_found": "积分报价不存在，请重新确认",
    "asset_not_found": "云端素材不存在或无法访问",
    "voice_not_found": "云端声音不存在或无法访问",
    "job_not_found": "云端任务不存在或无法访问",
    "not_found": "云端记录不存在或无法访问",
    "invalid_request": "提交的信息不完整或格式有误，请检查后重试",
    "idempotency_conflict": "内容已修改，请重新确认本次生成",
    "provider_unavailable": "云端生成暂时不可用，请稍后重试",
    "media_unavailable": "云端生成暂时不可用，请稍后重试",
    "invalid_media": "素材无法解码，请更换可播放的音视频",
    "photo_result_invalid": "图片数字人成片未通过校验，冻结积分已退回",
    "photo_failed": "图片数字人生成失败，冻结积分已退回",
    "photo_rejected": "图片数字人请求被云端拒绝，冻结积分已退回",
    "invalid_asset": "素材信息不合法，请重新导入并获取报价",
    "asset_changed": "报价素材已变化，请重新导入并获取报价",
    "input_changed": "报价输入已变化，请重新获取报价",
    "source_not_current": "请选择使用当前稿件生成的可用配音",
    "invalid_duration": "声音样本需要为 10–30 秒",
    "asset_too_large": "素材超过云端上传大小限制",
    "voice_clone_failed": "声音克隆失败，请检查声音样本",
    "tts_failed": "配音生成失败，请检查声音和文本",
    "speech_generation_failed": "配音未能完成，请查看原任务及费用状态后再决定是否重试",
    "speech_generation_timeout": "配音等待超时，请先核对原任务，避免重复提交",
    "speech_result_invalid": "语音结果不完整，请查看原任务及费用状态后再决定是否重试",
    "voice_sample_unavailable": "原声音录音不可用，请重新上传声音后生成",
    "speech_unavailable": "云端语音服务暂不可用，请稍后重试",
    "generation_failed": "云端生成未能完成，积分已退回，请重新生成",
    "admin_review_failed": "任务未能完成，积分已退回，可重新生成",
    "invalid_text": "配音文本超出当前模型支持范围，请缩短或分段生成",
    "lip_sync_failed": "数字人生成失败，请检查形象视频和配音",
    "video_retry_exhausted": "视频生成失败，已达到本次自动尝试上限。请联系管理员，并提供任务编号以便排查。",
    "video_result_unavailable": "视频结果暂时无法保存，请联系管理员并提供任务编号。",
    "reconciliation_required": "云端任务需要核对，请联系管理员；积分暂时冻结",
    "cloud_task_timeout": "云端任务超过本次等待时限，正在核对原任务；积分暂时冻结，请勿重复提交。晚到结果仍可恢复。",
    "cloud_task_not_submitted": "任务在提交前已超时，冻结积分已退回",
    "invalid_timeout_config": "数字人超时配置无效，请联系管理员检查提醒与超时分钟数",
}


class CloudMediaError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, *, uncertain: bool = False):
        self.code, self.message, self.status, self.uncertain = code, message, status, uncertain
        super().__init__(message)


class CloudAuthenticationError(CloudMediaError):
    """Missing, expired or disabled customer session."""


class CloudInsufficientPointsError(CloudMediaError):
    """Admin rejected the reservation without spending points."""


class CloudUnavailableError(CloudMediaError):
    """A safe GET can be retried; a write may already have reached Admin."""


class CloudSubmissionUncertainError(CloudMediaError):
    """Keep the request ID and recover the accepted job before doing more work."""


class CloudTrackingCancelled(CloudMediaError):
    """Only local tracking was stopped; the remote job is preserved."""


class CloudIntegrityError(CloudMediaError):
    """Downloaded or uploaded bytes did not match Admin's verified metadata."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _encoded(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _identifier(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or any(ord(c) < 32 for c in value):
        raise CloudMediaError("invalid_request", f"{label}格式不合法")
    return value


def _points(value) -> str:
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError()
        number = Decimal(str(value))
        if not number.is_finite() or number < 0:
            raise ValueError()
        return format(number.normalize(), "f")
    except (InvalidOperation, ValueError, TypeError):
        raise CloudMediaError("invalid_request", "积分数值不合法") from None


def _billing(value):
    if isinstance(value, dict) and value.get("mode") in ("duration_v1", "speech_actual_v1"):
        result = {"mode": value["mode"]}
        for key in ("reservedPoints", "finalPoints", "pointsPerMinute", "additionalPoints"):
            if key in value:
                result[key] = _points(value[key])
        if "status" in value:
            if value["status"] not in {"reserved", "captured", "awaiting_funds"}:
                raise CloudUnavailableError("cloud_response_invalid", "语音账单状态无效", 502)
            result["status"] = value["status"]
        seconds = value.get("durationSeconds")
        if type(seconds) not in (int, float) or not 0 < seconds <= 7200:
            raise CloudUnavailableError("cloud_response_invalid", "语音账单时长无效", 502)
        result.update(durationSeconds=seconds, unit="minute", rounding="ceil_0.01_points")
        return result
    if isinstance(value, dict) and value.get("mode") == "composite_v1":
        result = {"mode": "composite_v1"}
        status = value.get("status")
        if status is not None:
            if status not in {"reserved", "captured", "awaiting_cost", "awaiting_funds"}:
                raise CloudUnavailableError("cloud_response_invalid", "云端结算状态异常", 502)
            result["status"] = status
        for key in ("reservedPoints", "frozenPoints", "finalPoints"):
            if key in value:
                result[key] = _points(value[key])
        if status == "captured" and "finalPoints" not in result:
            raise CloudUnavailableError("cloud_response_invalid", "云端账单不完整", 502)
        return result
    if not isinstance(value, dict) or value.get("mode") != "actual_cost_v1":
        return None
    # Legacy media quotes now use the same member-only billing projection as
    # generation quotes. Private prices/costs may be absent, including on old
    # jobs being recovered; they never determine what the client submits.
    result = {"mode": "actual_cost_v1"}
    status = value.get("status")
    if status is not None:
        if status not in {"reserved", "captured", "awaiting_cost", "awaiting_confirmation", "awaiting_funds"}:
            raise CloudUnavailableError("cloud_response_invalid", "云端结算状态异常", 502)
        result["status"] = status
    for key in ("reservedPoints", "finalPoints", "additionalPoints"):
        if key in value:
            try:
                amount = _points(value[key])
            except CloudMediaError:
                # A malformed accepted response is uncertain, not proof that
                # Admin rejected the paid request. Preserve original recovery.
                raise CloudUnavailableError("cloud_response_invalid", "云端账单金额异常，请稍后重试", 502) from None
            if Decimal(amount) > 1000000:
                raise CloudUnavailableError("cloud_response_invalid", "云端结算金额异常", 502)
            result[key] = amount
    if status in {"captured", "awaiting_confirmation", "awaiting_funds"} and "finalPoints" not in result:
        raise CloudUnavailableError("cloud_response_invalid", "云端账单不完整", 502)
    return result


def _sha(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise CloudIntegrityError("invalid_hash", "缺少有效的素材校验信息", 502)
    return value.lower()


_SPEECH_ERROR_MESSAGES = {
    "speech_result_invalid": "云端{action}结果不完整，原任务已保留，请查看故障资料或联系支持",
    "speech_unavailable": "云端{action}暂不可用，请稍后重试或联系管理员",
    "speech_failed": "云端{action}未完成，请查看原任务及费用状态后再决定是否重试",
    "speech_timeout": "云端{action}等待超时，请核对原任务，避免重复提交",
    "speech_provider_failed": "云端{action}服务处理失败，请保留原任务并联系支持",
    "speech_provider_rejected": "云端{action}请求未被接受，请联系管理员检查服务配置",
    "speech_provider_timeout": "云端{action}服务暂未返回结果，请先查询原任务",
    "speech_provider_unavailable": "云端{action}服务暂不可用，请稍后重试",
    "speech_provider_unauthorized": "云端{action}服务授权不可用，请联系管理员检查配置",
    "speech_resource_unavailable": "云端{action}能力未开通或暂不可用，请联系管理员",
    "speech_audio_unavailable": "用于{action}的音轨暂不可用，请检查原素材或联系支持",
    "invalid_audio": "用于{action}的音轨无效，请检查原视频是否有可用声音",
    "invalid_duration": "用于{action}的音轨时长不符合要求，请检查原素材",
    "invalid_text": "对齐文字不符合要求，请检查是否与原声对应",
    "provider_unavailable": "云端{action}服务暂不可用，请稍后重试",
    "generation_failed": "云端{action}未完成，请查看原任务及费用状态后再决定是否重试",
}


def _remote_error(code, status: int, operation=None) -> CloudMediaError:
    # Upstream messages may include URLs, input content, or credentials. Only
    # known codes and our own user-facing messages leave this boundary.
    code = code if isinstance(code, str) and (code in _MESSAGES or code in _SPEECH_ERROR_MESSAGES) else "cloud_request_rejected"
    if status == 401 or code in {"invalid_session", "account_disabled"}:
        code = code if code in {"invalid_session", "account_disabled"} else "invalid_session"
        return CloudAuthenticationError(code, _MESSAGES[code], status)
    if code == "insufficient_points":
        return CloudInsufficientPointsError(code, _MESSAGES[code], status)
    message = _MESSAGES.get(code, "云端服务拒绝请求，请检查输入后重试")
    if code in _SPEECH_ERROR_MESSAGES and (operation in _SPEECH_OPERATIONS or code not in _MESSAGES):
        action = {"speech_transcribe": "语音转写", "speech_align": "逐字对齐"}.get(operation, "语音处理")
        message = _SPEECH_ERROR_MESSAGES[code].format(action=action)
    return CloudMediaError(code, message, status)


class _LimitedFile:
    """HTTPX multipart can seek for size; actual reads still obey our limit."""

    def __init__(self, stream, limit: int):
        self.stream, self.limit = stream, limit

    def fileno(self):
        return self.stream.fileno()

    def tell(self):
        return self.stream.tell()

    def seek(self, offset, whence=0):
        return self.stream.seek(offset, whence)

    def read(self, size=-1):
        remaining = self.limit - self.stream.tell()
        data = self.stream.read(min(_CHUNK, remaining + 1) if size < 0 else min(size, remaining + 1))
        if len(data) > remaining:
            raise CloudMediaError("asset_too_large", _MESSAGES["asset_too_large"], 413)
        return data


def is_database_busy(exc):
    """Only SQLite's retryable lock codes, including their extended variants."""
    code = getattr(exc, "sqlite_errorcode", None)
    return (isinstance(exc, sqlite3.OperationalError) and type(code) is int
            and (code & 0xff) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})


class CloudMediaService:
    """Synchronous adapter for backend worker threads.

    ``session_provider(user_key)`` returns a backend-owned session dictionary
    containing ``token`` or the application's existing ``access_token``. The
    provider must reject an account switch; tokens are resolved for each call.
    Admin JSON objects are returned directly. ``wait_job`` returns all terminal
    job states, including failure/reconciliation, for the caller to handle.
    ``download_result`` returns the verified destination Path; an optional
    ``validate_media(Path)`` callback runs before the atomic replacement.
    """

    def __init__(self, base_url: str, session_provider: Callable[[str], dict],
                 db_path: Path, output_dir: Path, *, transport=None,
                 timeout: float = 30, poll_interval: float = 2,
                 poll_timeout: float = 3600, upload_limit_bytes: int = 200 * 1024 ** 2,
                 download_limit_bytes: int = 512 * 1024 ** 2):
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Admin base URL is invalid")
        if timeout <= 0 or poll_interval < 0 or poll_timeout <= 0 or upload_limit_bytes < 1 or download_limit_bytes < 1:
            raise ValueError("Cloud media limits must be positive")
        self.base_url = base_url.rstrip("/")
        self.session_provider = session_provider
        self.db_path, self.output_dir = Path(db_path), Path(output_dir)
        self.poll_interval, self.poll_timeout = poll_interval, poll_timeout
        self.upload_limit_bytes, self.download_limit_bytes = upload_limit_bytes, download_limit_bytes
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._locks_lock = threading.Lock()
        self._request_locks: dict[tuple[str, str, str], threading.RLock] = {}
        self.client = httpx.Client(base_url=self.base_url, transport=transport, follow_redirects=False,
                                   trust_env=False, timeout=httpx.Timeout(timeout, connect=min(10, timeout),
                                   read=max(timeout, 120), write=max(timeout, 120), pool=min(10, timeout)))
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cloud_media_asset_mappings (
                    user_key TEXT NOT NULL,local_asset_id TEXT NOT NULL,kind TEXT NOT NULL,
                    sha256 TEXT NOT NULL,remote_asset_id TEXT NOT NULL,value TEXT NOT NULL,
                    PRIMARY KEY(user_key,local_asset_id,kind,sha256));
                CREATE TABLE IF NOT EXISTS cloud_media_asset_requests (
                    user_key TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,
                    value TEXT,PRIMARY KEY(user_key,request_id));
                CREATE TABLE IF NOT EXISTS cloud_media_quotes (
                    user_key TEXT NOT NULL,quote_id TEXT NOT NULL,payload TEXT NOT NULL,
                    value TEXT NOT NULL,PRIMARY KEY(user_key,quote_id));
                CREATE TABLE IF NOT EXISTS cloud_media_job_requests (
                    user_key TEXT NOT NULL,request_id TEXT NOT NULL,quote_id TEXT NOT NULL,
                    accepted_points TEXT NOT NULL,status TEXT NOT NULL,remote_job_id TEXT,
                    error TEXT,updated_at TEXT NOT NULL,PRIMARY KEY(user_key,request_id));
                CREATE TABLE IF NOT EXISTS cloud_media_remote_jobs (
                    user_key TEXT NOT NULL,remote_job_id TEXT NOT NULL,request_id TEXT NOT NULL,
                    value TEXT NOT NULL,tracking_status TEXT NOT NULL,updated_at TEXT NOT NULL,
                    PRIMARY KEY(user_key,remote_job_id),UNIQUE(user_key,request_id));
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(cloud_media_job_requests)")}
            # Existing records were created after local validation and before
            # the HTTP submission, so retain that conservative recovery meaning.
            if "input_validated" not in columns:
                db.execute("ALTER TABLE cloud_media_job_requests ADD COLUMN input_validated INTEGER NOT NULL DEFAULT 1")
            if "submission_started" not in columns:
                db.execute("ALTER TABLE cloud_media_job_requests ADD COLUMN submission_started INTEGER NOT NULL DEFAULT 1")

    @contextmanager
    def _db(self, *, write=False):
        db = sqlite3.connect(str(self.db_path), timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        observer = None
        if write:
            try:
                from .diagnostics.tasks import TaskObserver
                from .support_diagnostics import SupportDiagnostics
                if not hasattr(self, '_diagnostic_log'):
                    self._diagnostic_log = SupportDiagnostics(self.db_path.parent)
                observer = TaskObserver(db, self._diagnostic_log)
            except Exception:
                pass
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            if observer is not None:
                from .diagnostics.tasks import ObservedConnection
                yield ObservedConnection(db, observer)
            else:
                yield db
            db.commit()
            if observer is not None:
                try:
                    observer.committed()
                except Exception:
                    pass
        except BaseException:
            db.rollback()
            if observer is not None:
                try:
                    observer.rollback()
                except Exception:
                    pass
            raise
        finally:
            db.close()

    def close(self):
        if hasattr(self, "uploads"):
            self.uploads.close()
        self.client.close()
        if hasattr(self, '_diagnostic_log'):
            self._diagnostic_log.close()

    def _request_lock(self, user_key, category, request_id):
        with self._locks_lock:
            return self._request_locks.setdefault((user_key, category, request_id), threading.RLock())

    def _request_credentials(self, user_key: str) -> tuple[dict, str | None]:
        _identifier(user_key, "账号编号")
        try:
            session = self.session_provider(user_key)
        except CloudMediaError:
            raise
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code in {"invalid_session", "account_disabled", "login_required", "unauthenticated"}:
                raise _remote_error(code if code in _MESSAGES else "invalid_session", 403 if code == "account_disabled" else 401) from None
            raise CloudUnavailableError("session_unavailable", "账号状态暂时无法核验，请稍后重试", 503) from None
        if not isinstance(session, dict):
            raise _remote_error("invalid_session", 401)
        if session.get("user_key", user_key) != user_key:
            raise _remote_error("invalid_session", 401)
        user = session.get("user", {})
        if session.get("disabled") is True or (isinstance(user, dict) and (user.get("disabled") is True or user.get("enabled") is False)):
            raise _remote_error("account_disabled", 403)
        token = session.get("token") or session.get("access_token")
        if not isinstance(token, str) or not token or len(token) > 4096 or any(c.isspace() or ord(c) < 32 for c in token):
            raise _remote_error("invalid_session", 401)
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
                   "X-SuperIP-Media-Features": "photo_avatar,economy_avatar,economy_parallel,photo_segments_v1,media_generation_v1,initial_hold_v1,cloud_speech_v1,avatar_scene_routing_v1,economy_continuation_v1"}
        if "tenant_id" in session:
            tenant = session["tenant_id"]
            if not isinstance(tenant, int) or isinstance(tenant, bool) or tenant < 0:
                raise _remote_error("invalid_session", 401)
            headers["tenant-id"] = str(tenant)
        return headers, session.get("session_id")

    def _headers(self, user_key: str) -> dict:
        return self._request_credentials(user_key)[0]

    @staticmethod
    def _read_json(response: httpx.Response):
        data = bytearray()
        limit = _JSON_LIMIT
        try:
            if re.fullmatch(r"/api/v1/media/jobs/[^/]+", response.request.url.path):
                limit = 20 * 1024 * 1024
        except RuntimeError:
            pass
        for chunk in response.iter_bytes(_CHUNK):
            data.extend(chunk)
            if len(data) > limit:
                raise CloudUnavailableError("cloud_response_invalid", "云端服务响应异常，请稍后重试", 502)
        try:
            return json.loads(data)
        except (ValueError, UnicodeError):
            raise CloudUnavailableError("cloud_response_invalid", "云端服务响应异常，请稍后重试", 502) from None

    def _check_response(self, response: httpx.Response, *, write=False, operation=None):
        if response.is_redirect or response.status_code >= 500 or response.status_code == 429:
            failure = CloudUnavailableError("cloud_unavailable", "云端服务暂时不可用，请稍后重试", 503, uncertain=write)
            failure.retry_after = response.headers.get("Retry-After")
            failure.retryable = not response.is_redirect
            raise failure
        if response.status_code >= 400:
            code = None
            try:
                value = self._read_json(response)
                if isinstance(value, dict) and isinstance(value.get("error"), dict):
                    code = value["error"].get("code")
            except CloudMediaError:
                pass
            raise _remote_error(code, response.status_code, operation)

    @contextmanager
    def _request_stream(self, user_key, method, path, *, byte_range_headers=None, range_request=False, **kwargs):
        write = method not in {"GET", "HEAD"}
        extra = byte_range_headers or {}
        if extra.keys() - {"Range", "If-Range", "Accept-Encoding"}:
            raise ValueError("Unexpected download header")
        headers, session_id = self._request_credentials(user_key)
        for attempt in range(2):
            with self.client.stream(method, path, headers={**headers, **extra}, **kwargs) as response:
                try:
                    if not (range_request and method == "GET" and response.status_code == 416):
                        payload = kwargs.get("json")
                        self._check_response(response, write=write, operation=payload.get("operation") if isinstance(payload, dict) else None)
                except CloudAuthenticationError as exc:
                    if exc.status != 401 or attempt:
                        raise
                    current, current_session_id = self._request_credentials(user_key)
                    if (not session_id or current_session_id != session_id
                            or current.get("tenant-id") != headers.get("tenant-id")
                            or current["Authorization"] == headers["Authorization"]):
                        raise
                    # Refresh can revoke a token after this request captured
                    # it. Replay only a read within the same local session.
                    if write:
                        raise CloudMediaError("session_refreshed", _MESSAGES["session_refreshed"], 409) from None
                    headers = current
                    continue
                yield response
                return

    def _json_request(self, user_key, method, path, **kwargs):
        write = method != "GET"
        if not write:
            configured = getattr(self.client, "timeout", None)
            kwargs.setdefault("timeout", httpx.Timeout(
                min(10, getattr(configured, "read", None) or 10),
                connect=min(5, getattr(configured, "connect", None) or 5)))
        # A transient read failure must not terminate a paid task whose remote
        # job already exists. Writes retain the original uncertainty protocol.
        for attempt in range(1 if write else 3):
            retry_after = None
            try:
                with self._request_stream(user_key, method, path, **kwargs) as response:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        return self._read_json(response)
                    except CloudUnavailableError as exc:
                        exc.uncertain = write
                        raise
            except httpx.HTTPError:
                failure = CloudUnavailableError("cloud_unavailable", "无法连接云端服务，请检查网络后重试", 503, uncertain=write)
            except CloudUnavailableError as exc:
                failure = exc
                retry_after = getattr(exc, "retry_after", retry_after)
            delay = read_retry_delay(attempt, retry_after)
            if (write or attempt == 2 or delay is None or not getattr(failure, "retryable", True)
                    or failure.code not in {"cloud_unavailable", "cloud_response_invalid"}):
                raise failure from None
            time.sleep(delay)

    @staticmethod
    def _object(value, required: tuple[str, ...]) -> dict:
        if not isinstance(value, dict) or any(key not in value for key in required):
            raise CloudUnavailableError("cloud_response_invalid", "云端服务响应异常，请稍后重试", 502)
        return value

    @classmethod
    def _asset(cls, value) -> dict:
        cls._object(value, ("id", "kind", "sha256", "size", "status"))
        _identifier(value["id"], "云端素材编号")
        _sha(value["sha256"])
        if not isinstance(value["size"], int) or isinstance(value["size"], bool) or value["size"] < 1:
            raise CloudUnavailableError("cloud_response_invalid", "云端素材大小异常", 502)
        return {key: value[key] for key in ("id", "kind", "name", "size", "sha256", "durationSeconds", "mime", "status") if key in value}

    @classmethod
    def _job(cls, value) -> dict:
        cls._object(value, ("id", "requestId", "operation", "status", "points"))
        _identifier(value["id"], "云端任务编号")
        _identifier(value["requestId"], "请求编号")
        if not isinstance(value["status"], str) or value["status"] not in _STATUSES or not isinstance(value["operation"], str) or value["operation"] not in _OPERATIONS:
            raise CloudUnavailableError("cloud_response_invalid", "云端任务状态异常", 502)
        _points(value["points"])
        result = {key: value[key] for key in ("id", "requestId", "operation", "status", "points")}
        from .task_timing import instant
        for field in ("createdAt", "startedAt", "finishedAt"):
            if instant(value.get(field)):
                result[field] = value[field]
        if isinstance(value.get("execution"), dict):
            from .task_timing import public_execution
            execution = public_execution(value["execution"])
            if execution:
                result["execution"] = execution
        if value["operation"] in {"photo_avatar", "lip_sync", "economy_avatar"} and value["status"] in {"queued", "submitting", "running", "reconciliation_required"}:
            from .cloud_progress import node_progress, dispatch_progress
            progress = node_progress(value.get("progress")) if value["operation"] == "photo_avatar" else dispatch_progress(value.get("progress"))
            if progress: result["progress"] = progress
        if value.get("result") is not None:
            cls._object(value["result"], ())
            result["result"] = {key: value["result"][key] for key in ("voiceId", "assetId", "durationSeconds", "sha256", "mime", "size", "templateAssetId", "stage") if key in value["result"]}
            parts = value["result"]
            if "totalParts" in parts or "completedParts" in parts:
                if (value["operation"] not in {"economy_avatar", "photo_avatar"} or type(parts.get("totalParts")) is not int
                        or type(parts.get("completedParts")) is not int
                        or not 2 <= parts["totalParts"] <= (70 if value["operation"] == "photo_avatar" else 12)
                        or not 0 <= parts["completedParts"] <= parts["totalParts"]):
                    raise CloudUnavailableError("cloud_response_invalid", "云端视频进度异常", 502)
                result["result"].update(totalParts=parts["totalParts"], completedParts=parts["completedParts"])
                if "slowParts" in parts:
                    if type(parts["slowParts"]) is not int or not 0 <= parts["slowParts"] <= parts["totalParts"] - parts["completedParts"]:
                        raise CloudUnavailableError("cloud_response_invalid", "云端视频进度异常", 502)
                    result["result"]["slowParts"] = parts["slowParts"]
            if "canRetryAssembly" in parts:
                if type(parts["canRetryAssembly"]) is not bool or (parts["canRetryAssembly"] and (
                        parts.get("totalParts") is None or parts.get("completedParts") != parts.get("totalParts")
                        or parts.get("assetId"))):
                    raise CloudUnavailableError("cloud_response_invalid", "云端视频状态异常", 502)
                result["result"]["canRetryAssembly"] = parts["canRetryAssembly"]
            if "canRetryGeneration" in parts:
                if (type(parts["canRetryGeneration"]) is not bool or value["operation"] not in {"photo_avatar", "economy_avatar"}
                        or parts["canRetryGeneration"] and (value["status"] != "failed" or parts.get("assetId"))):
                    raise CloudUnavailableError("cloud_response_invalid", "云端视频恢复状态异常", 502)
                result["result"]["canRetryGeneration"] = parts["canRetryGeneration"]
            if "sourceJobId" in parts:
                result["result"]["sourceJobId"] = _identifier(parts["sourceJobId"], "原任务编号")
            if "continuationJobId" in parts:
                result["result"]["continuationJobId"] = _identifier(parts["continuationJobId"], "继续生成任务编号")
        if value["operation"] in _GENERATION_OPERATIONS and value.get("result") is not None:
            from .cloud_generation import public_result
            result["result"] = public_result(value["result"])
        if value["operation"] in _SPEECH_OPERATIONS and (value["status"] == "succeeded" or isinstance(value.get("result"), dict) and value["result"].get("speech") is not None):
            from .cloud_speech_result import public_result
            from .media_runner import MediaFailure
            try:
                speech = public_result((value.get("result") or {}).get("speech"))
                result.setdefault("result", {})["speech"] = speech
            except MediaFailure:
                raise CloudUnavailableError("cloud_response_invalid", "云语音结果格式无效，原任务已保留", 502) from None
        if isinstance(value.get("result"), dict) and value["result"].get("billing") is not None:
            from .cloud_generation import public_billing
            billing = public_billing(value["result"]["billing"]) if value["operation"] in _GENERATION_OPERATIONS else _billing(value["result"]["billing"])
            if billing: result["result"]["billing"] = billing
        if value.get("error") is not None:
            error = _remote_error(value["error"].get("code") if isinstance(value["error"], dict) else None, 400, value["operation"])
            result["error"] = {"code": error.code, "message": error.message}
        if value.get("timing") is not None:
            timing = value["timing"]
            if (not isinstance(timing, dict)
                    or type(timing.get("warningMinutes")) is not int or type(timing.get("timeoutMinutes")) is not int
                    or not 1 <= timing["warningMinutes"] < timing["timeoutMinutes"] <= 1440
                    or type(timing.get("slow")) is not bool or type(timing.get("timedOut")) is not bool):
                raise CloudUnavailableError("cloud_response_invalid", "云端任务时限信息异常", 502)
            for name in ("createdAt", "deadlineAt"):
                stamp = timing.get(name)
                try:
                    if not isinstance(stamp, str) or len(stamp) > 64 or datetime.fromisoformat(stamp.replace("Z", "+00:00")).tzinfo is None:
                        raise ValueError()
                except ValueError:
                    raise CloudUnavailableError("cloud_response_invalid", "云端任务时限信息异常", 502) from None
            result["timing"] = {key: timing[key] for key in ("warningMinutes", "timeoutMinutes", "createdAt", "deadlineAt", "slow", "timedOut")}
        return result

    def confirm_billing(self, user_key, job_id, accepted_points):
        job_id = _identifier(job_id, "任务编号")
        amount = _points(accepted_points)
        result = self._job(self._json_request(user_key, "POST", "/api/v1/media/jobs/" + url_quote(job_id, safe="") + "/confirm-billing", json={"acceptedPoints": amount}))
        if result["id"] != job_id:
            raise CloudUnavailableError("cloud_response_invalid", "结算任务编号异常", 502)
        self._cache_job(user_key, result)
        return result

    def balance(self, user_key: str) -> dict:
        result = self._object(self._json_request(user_key, "GET", "/api/v1/account/points"), ("balance", "frozen", "available"))
        for key in ("balance", "frozen", "available"):
            _points(result[key])
        return {key: result[key] for key in ("balance", "frozen", "available")}

    def retry_assembly(self, user_key: str, job_id: str) -> dict:
        job_id = _identifier(job_id, "任务编号")
        result = self._job(self._json_request(user_key, "POST", "/api/v1/media/jobs/" + url_quote(job_id, safe="") + "/retry-assembly", json={}))
        if result["id"] != job_id or result["operation"] not in {"economy_avatar", "photo_avatar"}:
            raise CloudUnavailableError("cloud_response_invalid", "视频合成任务编号异常", 502)
        self._cache_job(user_key, result)
        return result

    def capabilities(self, user_key: str) -> dict:
        value = self._object(self._json_request(user_key, "GET", "/api/v1/media/capabilities"), ("provider", "enabled", "operations"))
        if value["provider"] not in {"aihotbear", "tenant-configured"} or not isinstance(value["enabled"], bool) or not isinstance(value["operations"], dict):
            raise CloudUnavailableError("cloud_response_invalid", "云端服务响应异常，请稍后重试", 502)
        operations = {}
        for operation, spec in value["operations"].items():
            if operation in _SPEECH_OPERATIONS and isinstance(spec, dict):
                operations[operation] = {key: spec[key] for key in ("enabled", "pointsPerMinute", "maxDurationSeconds", "requiresConfirmation") if key in spec}
            elif operation in _LEGACY_OPERATIONS and isinstance(spec, dict):
                operations[operation] = {key: spec[key] for key in ("enabled", "points", "pointsPerCharacter", "minPoints", "pointsPerSecond", "ultraPointsPerSecond", "billingMode", "costMultiplier", "provider", "maxDurationSeconds", "maxSide") if key in spec}
                if operation == "tts":
                    if type(spec.get("ordinaryEnabled")) is bool:
                        operations[operation]["ordinaryEnabled"] = spec["ordinaryEnabled"]
                    if spec.get("defaultModel") in {"rh-indextts2", "provider-default"}:
                        operations[operation]["defaultModel"] = spec["defaultModel"]
                if operation in {"economy_avatar", "photo_avatar"}:
                    for key in ("acceptsVideoTemplate", "segmentedGeneration"):
                        if type(spec.get(key)) is bool:
                            operations[operation][key] = spec[key]
        result = {"provider": value["provider"], "enabled": value["enabled"], "operations": operations}
        direct = value.get("directUpload")
        if isinstance(direct, dict) and type(direct.get("enabled")) is bool and direct.get("protocol") == "direct_upload_v1":
            result["directUpload"] = {"enabled": direct["enabled"], "protocol": "direct_upload_v1"}
        return result

    def list_assets(self, user_key: str, kind: str | None = None) -> list[dict]:
        if kind is not None and kind not in _KINDS:
            raise CloudMediaError("invalid_request", "云端素材类型不合法")
        values = self._json_request(user_key, "GET", "/api/v1/media/assets", params={"kind": kind} if kind else None)
        if not isinstance(values, list):
            raise CloudUnavailableError("cloud_response_invalid", "云端素材列表异常", 502)
        return [self._asset(value) for value in values]

    def save_avatar_template(self, user_key: str, job_id: str, name: str) -> dict:
        job_id = _identifier(job_id, "云端任务编号")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 150:
            raise CloudMediaError("invalid_request", "请填写不超过150字的模板名称")
        return self._asset(self._json_request(user_key, "POST", f"/api/v1/media/jobs/{job_id}/avatar-template", json={"name": name.strip()}))

    def list_voices(self, user_key: str) -> list[dict]:
        values = self._json_request(user_key, "GET", "/api/v1/media/voices")
        if not isinstance(values, list):
            raise CloudUnavailableError("cloud_response_invalid", "云端声音列表异常", 502)
        result = []
        for value in values:
            self._object(value, ("id", "name", "status", "sampleAssetId"))
            result.append({key: value[key] for key in ("id", "name", "status", "sampleAssetId")})
        return result

    def register_asset(self, user_key: str, local_asset_id: str, path: Path,
                       kind: str, name: str, request_id: str | None = None) -> dict:
        from .cloud_uploads import NONBLOCKING, check_preparation
        check_preparation()
        if NONBLOCKING.get():
            return self._register_asset_once(user_key, local_asset_id, path, kind, name, request_id)
        token = NONBLOCKING.set(True)
        try:
            while True:
                check_preparation()
                try:
                    return self._register_asset_once(user_key, local_asset_id, path, kind, name, request_id)
                except CloudMediaError as exc:
                    if exc.code != "asset_preparing":
                        raise
                    future = getattr(exc, "preparation_future", None)
                    while future is not None and not future.done():
                        check_preparation()
                        if self.uploads.stopping.wait(.25):
                            raise CloudMediaError("upload_paused", "上传已暂停，可继续原任务。", 409) from None
                    if future is not None:
                        try:
                            future.result()
                        except CloudMediaError as interrupted:
                            if interrupted.code == "upload_paused" and not self.uploads.stopping.is_set():
                                continue
                            raise
                    elif self.uploads.stopping.wait(.25):
                        raise CloudMediaError("upload_paused", "上传已暂停，可继续原任务。", 409) from None
        finally:
            NONBLOCKING.reset(token)

    def _register_asset_once(self, user_key: str, local_asset_id: str, path: Path,
                       kind: str, name: str, request_id: str | None = None) -> dict:
        _identifier(local_asset_id, "本地素材编号")
        _identifier(name, "素材名称")
        if kind not in _KINDS:
            raise CloudMediaError("invalid_request", "云端素材类型不合法")
        self._headers(user_key)
        source = Path(path)
        kind_limit = 10 * 1024 ** 2 - 1 if kind == "voice_sample" else 20 * 1024 ** 2 if kind in {"avatar_image", "image"} else 200 * 1024 ** 2
        limit = min(self.upload_limit_bytes, kind_limit)
        too_large = "云端声音样本必须小于 10 MB" if kind == "voice_sample" else f"云端{'图片' if kind in {'avatar_image', 'image'} else '视频或音频'}上传不能超过 {limit / 1024 ** 2:g} MB"
        digest, size = hashlib.sha256(), 0
        try:
            with source.open("rb") as stream:
                if not source.is_file():
                    raise OSError()
                if source.stat().st_size > limit:
                    raise CloudMediaError("asset_too_large", too_large, 413)
                while data := stream.read(_CHUNK):
                    size += len(data)
                    if size > limit:
                        raise CloudMediaError("asset_too_large", too_large, 413)
                    digest.update(data)
        except OSError:
            raise CloudMediaError("asset_not_found", "本地素材不存在或无法读取", 404) from None
        if size == 0:
            raise CloudMediaError("invalid_media", "素材文件为空")
        sha = digest.hexdigest()
        payload = _encoded({"localAssetId": local_asset_id, "kind": kind, "name": name, "sha256": sha, "size": size})
        request_id = _identifier(request_id or "asset-" + hashlib.sha256(payload.encode()).hexdigest()[:48], "请求编号")
        with self._request_lock(user_key, "asset", request_id):
            with self._db(write=True) as db:
                prior = db.execute("SELECT payload,value FROM cloud_media_asset_requests WHERE user_key=? AND request_id=?", (user_key, request_id)).fetchone()
                if prior and prior["payload"] != payload:
                    raise CloudMediaError("idempotency_conflict", _MESSAGES["idempotency_conflict"], 409)
                mapped = db.execute("SELECT value FROM cloud_media_asset_mappings WHERE user_key=? AND local_asset_id=? AND kind=? AND sha256=?", (user_key, local_asset_id, kind, sha)).fetchone()
                if not prior:
                    db.execute("INSERT INTO cloud_media_asset_requests VALUES(?,?,?,NULL)", (user_key, request_id, payload))
                cached = json.loads(prior["value"]) if prior and prior["value"] else (json.loads(mapped["value"]) if mapped else None)
            if cached:
                # Reading the scoped list also checks an account disabled after
                # the original upload, and avoids using a removed remote asset.
                for asset in self.list_assets(user_key, kind):
                    if asset["id"] == cached["id"] and _sha(asset["sha256"]) == sha and asset["status"] == "ready":
                        return asset
                raise CloudMediaError("asset_not_found", _MESSAGES["asset_not_found"], 404)
            try:
                if not hasattr(self, "uploads"):
                    from .cloud_uploads import DirectUploads
                    with self._locks_lock:
                        if not hasattr(self, "uploads"):
                            self.uploads = DirectUploads(self)
                with self._request_lock(user_key, "asset-input", hashlib.sha256(payload.encode()).hexdigest()):
                    upload_request = self.uploads.related_request(user_key, request_id, payload)
                    if self.uploads.supported(user_key, upload_request):
                        value = self.uploads.obtain(user_key, upload_request, payload, source)
                    else:
                        with source.open("rb") as stream:
                            value = self._json_request(user_key, "POST", "/api/v1/media/assets",
                                data={"kind": kind, "name": name, "requestId": request_id},
                                files={"file": (source.name, _LimitedFile(stream, limit), mimetypes.guess_type(source.name)[0] or "application/octet-stream")})
            except OSError:
                raise CloudMediaError("asset_not_found", "本地素材不存在或无法读取", 404) from None
            asset = self._asset(value)
            if _sha(asset["sha256"]) != sha or asset["size"] != size:
                raise CloudIntegrityError("asset_hash_mismatch", "上传的素材发生变化，请重新导入后上传", 409)
            if asset["kind"] != kind or asset["status"] != "ready":
                raise CloudMediaError("invalid_media", "云端素材尚未通过校验", 409)
            with self._db(write=True) as db:
                db.execute("INSERT INTO cloud_media_asset_mappings VALUES(?,?,?,?,?,?) ON CONFLICT(user_key,local_asset_id,kind,sha256) DO UPDATE SET remote_asset_id=excluded.remote_asset_id,value=excluded.value", (user_key, local_asset_id, kind, sha, asset["id"], _encoded(asset)))
                db.execute("UPDATE cloud_media_asset_requests SET value=? WHERE user_key=? AND request_id=?", (_encoded(asset), user_key, request_id))
            return asset

    def quote(self, user_key: str, operation: str, *, speech_actual=False, **inputs) -> dict:
        if operation not in _LEGACY_OPERATIONS | _SPEECH_OPERATIONS:
            raise CloudMediaError("invalid_request", "云端生成类型不合法")
        allowed = {"requestId", "name", "sampleAssetId", "voiceId", "text", "videoAssetId", "imageAssetId", "audioAssetId", "speechModel"}
        if inputs.keys() - allowed:
            raise CloudMediaError("invalid_request", "云端报价字段不合法")
        if "speechModel" in inputs and (operation != "tts" or inputs["speechModel"] != "aihotbear-tts"):
            raise CloudMediaError("invalid_request", "所选声音模型不适用于当前操作")
        payload = {"operation": operation, **inputs}
        if operation in {"photo_avatar", "lip_sync"}: payload["billingVersion"] = "actual_cost_v1"
        if speech_actual and operation in _SPEECH_OPERATIONS: payload["billingVersion"] = "speech_actual_v1"
        payload["requestId"] = _identifier(payload.get("requestId") or str(uuid.uuid4()), "请求编号")
        value = self._object(self._json_request(user_key, "POST", "/api/v1/media/quotes", json=payload), ("id", "operation", "points", "expiresAt", "inputDigest"))
        _identifier(value["id"], "报价编号")
        _points(value["points"])
        _sha(value["inputDigest"])
        if value["operation"] != operation:
            raise CloudUnavailableError("cloud_response_invalid", "云端报价类型异常", 502)
        value = {key: value[key] for key in ("id", "operation", "points", "expiresAt", "inputDigest", "billing") if key in value}
        if value.get("billing") is not None: value["billing"] = _billing(value["billing"])
        with self._db(write=True) as db:
            db.execute("INSERT INTO cloud_media_quotes VALUES(?,?,?,?) ON CONFLICT(user_key,quote_id) DO UPDATE SET payload=excluded.payload,value=excluded.value", (user_key, value["id"], _encoded(payload), _encoded(value)))
        return value

    def retry_photo_quote(self, user_key: str, job_id: str, request_id: str) -> dict:
        job_id = _identifier(job_id, "原任务编号")
        payload = {"requestId": _identifier(request_id, "请求编号")}
        value = self._object(self._json_request(user_key, "POST", "/api/v1/media/jobs/" + url_quote(job_id, safe="") + "/retry-photo-quote", json=payload),
                             ("id", "operation", "points", "expiresAt", "inputDigest"))
        _identifier(value["id"], "报价编号")
        _points(value["points"])
        _sha(value["inputDigest"])
        if value["operation"] not in {"photo_avatar", "economy_avatar"}:
            raise CloudUnavailableError("cloud_response_invalid", "云端报价类型异常", 502)
        value = {key: value[key] for key in ("id", "operation", "points", "expiresAt", "inputDigest", "billing") if key in value}
        if value.get("billing") is not None:
            value["billing"] = _billing(value["billing"])
        with self._db(write=True) as db:
            db.execute("INSERT INTO cloud_media_quotes VALUES(?,?,?,?) ON CONFLICT(user_key,quote_id) DO UPDATE SET payload=excluded.payload,value=excluded.value",
                       (user_key, value["id"], _encoded({**payload, "sourceJobId": job_id}), _encoded(value)))
        return value

    def generation_models(self, user_key):
        from .cloud_generation import generation_models
        return generation_models(self, user_key)

    def avatar_scene_capabilities(self, user_key):
        from .cloud_avatar_scenes import capabilities
        return capabilities(self, user_key)

    def avatar_scene_quote(self, user_key, reference_asset_id, prompt, aspect_ratio, request_id, *, style=None):
        from .cloud_avatar_scenes import quote
        return quote(self, user_key, reference_asset_id, prompt, aspect_ratio, request_id, style=style)

    def generation_quote(self, user_key, model_code, parameters, assets, request_id):
        from .cloud_generation import generation_quote
        return generation_quote(self, user_key, model_code, parameters, assets, request_id)

    def _cache_job(self, user_key, job):
        with self._db(write=True) as db:
            known = db.execute("SELECT remote_job_id,accepted_points FROM cloud_media_job_requests WHERE user_key=? AND request_id=?", (user_key, job["requestId"])).fetchone()
            if known and known["remote_job_id"] and known["remote_job_id"] != job["id"]:
                raise CloudUnavailableError("cloud_response_invalid", "云端请求对应的任务发生变化，请联系管理员核对", 502)
            if known and known["accepted_points"] != _points(job["points"]):
                raise CloudSubmissionUncertainError("submission_uncertain", "任务积分需要核对，请联系管理员", 409, uncertain=True)
            mapped = db.execute("SELECT remote_job_id,value FROM cloud_media_remote_jobs WHERE user_key=? AND request_id=?", (user_key, job["requestId"])).fetchone()
            if mapped and mapped["remote_job_id"] != job["id"]:
                raise CloudUnavailableError("cloud_response_invalid", "云端请求对应的任务发生变化，请联系管理员核对", 502)
            # Preserve known public times across partial responses. Observation is
            # deliberately separate from server execution time, including imports.
            previous = json.loads(mapped["value"]) if mapped else {}
            from .task_timing import public_execution
            execution = public_execution({**previous.get("execution", {}), **job.get("execution", {})})
            if job["status"] in {"queued", "running", "submitting"}:
                execution.pop("finishedAt", None)
            if execution:
                job["execution"] = execution
            for field in ("createdAt", "startedAt", "finishedAt"):
                if field == "finishedAt" and job["status"] not in {"succeeded", "failed"}:
                    job.pop(field, None)
                    continue
                if previous.get(field) and not job.get(field):
                    job[field] = previous[field]
            observed = dict(previous.get("_history_observed") or {})
            observed.setdefault("first_seen_at", _now())
            if job["status"] in {"succeeded", "failed"}:
                observed.setdefault("terminal_seen_at", _now())
            else:
                observed.pop("terminal_seen_at", None)
            cached = {**job, "_history_observed": observed}
            db.execute("INSERT INTO cloud_media_remote_jobs VALUES(?,?,?,?,?,?) ON CONFLICT(user_key,remote_job_id) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (user_key, job["id"], job["requestId"], _encoded(cached), "active", _now()))
            db.execute("UPDATE cloud_media_job_requests SET status='accepted',remote_job_id=?,error=NULL,input_validated=1,submission_started=1,updated_at=? WHERE user_key=? AND request_id=?", (job["id"], _now(), user_key, job["requestId"]))

    def get_job(self, user_key: str, job_id: str) -> dict:
        _identifier(job_id, "云端任务编号")
        job = self._job(self._json_request(user_key, "GET", "/api/v1/media/jobs/" + url_quote(job_id, safe="")))
        if job["id"] != job_id:
            raise CloudUnavailableError("cloud_response_invalid", "云端任务编号异常", 502)
        self._cache_job(user_key, job)
        return job

    def list_jobs(self, user_key: str) -> list[dict]:
        values = self._json_request(user_key, "GET", "/api/v1/media/jobs")
        if not isinstance(values, list):
            raise CloudUnavailableError("cloud_response_invalid", "云端任务列表异常", 502)
        jobs = [self._job(value) for value in values]
        for job in jobs:
            self._cache_job(user_key, job)
        return jobs

    def request_state(self, user_key: str, request_id: str) -> dict | None:
        """Read durable, account-scoped submission state without a remote write."""
        self._headers(user_key)
        _identifier(request_id, "请求编号")
        with self._db() as db:
            row = db.execute("SELECT r.*,q.value AS quote_value FROM cloud_media_job_requests r LEFT JOIN cloud_media_quotes q ON q.user_key=r.user_key AND q.quote_id=r.quote_id WHERE r.user_key=? AND r.request_id=?", (user_key, request_id)).fetchone()
        if not row:
            return None
        quoted = json.loads(row["quote_value"]) if row["quote_value"] else {}
        failure = json.loads(row["error"]) if row["error"] else None
        public_error = _remote_error(failure.get("code"), failure.get("status", 502), quoted.get("operation")) if failure else None
        return {"request_id": row["request_id"], "quote_id": row["quote_id"], "points": row["accepted_points"], "operation": quoted.get("operation"), "status": row["status"], "remote_job_id": row["remote_job_id"], "input_validated": bool(row["input_validated"]), "submission_started": bool(row["submission_started"]),
                "error": {"code": public_error.code, "message": public_error.message} if public_error else None}

    def reserve_submission_intent(self, user_key, quote_id, accepted_points, request_id):
        """Atomically gate the member and persist intent before local hashing."""
        self._headers(user_key)
        _identifier(request_id, "请求编号")
        _identifier(quote_id, "报价编号")
        points = _points(accepted_points)
        with self._db(write=True) as db:
            prior = db.execute("SELECT quote_id,accepted_points FROM cloud_media_job_requests WHERE user_key=? AND request_id=?", (user_key, request_id)).fetchone()
            if prior:
                if prior["quote_id"] != quote_id or prior["accepted_points"] != points:
                    raise CloudMediaError("idempotency_conflict", _MESSAGES["idempotency_conflict"], 409)
            else:
                pending = db.execute("SELECT 1 FROM cloud_media_job_requests WHERE user_key=? AND status IN ('submitting','unknown') AND remote_job_id IS NULL LIMIT 1", (user_key,)).fetchone()
                if pending:
                    raise CloudSubmissionUncertainError("unresolved_submission", "有一笔云端提交尚未确认，请先恢复该提交后再生成新任务", 409, uncertain=True)
                local_quote = db.execute("SELECT value FROM cloud_media_quotes WHERE user_key=? AND quote_id=?", (user_key, quote_id)).fetchone()
                if local_quote and _points(json.loads(local_quote["value"])["points"]) != points:
                    raise CloudMediaError("quote_amount_mismatch", _MESSAGES["quote_amount_mismatch"], 409)
                db.execute("INSERT INTO cloud_media_job_requests(user_key,request_id,quote_id,accepted_points,status,updated_at,input_validated,submission_started) VALUES(?,?,?,?,?,?,0,0)", (user_key, request_id, quote_id, points, "submitting", _now()))
        return self.request_state(user_key, request_id)

    def mark_intent_validated(self, user_key, request_id):
        self._headers(user_key)
        with self._db(write=True) as db:
            db.execute("UPDATE cloud_media_job_requests SET input_validated=1,updated_at=? WHERE user_key=? AND request_id=? AND submission_started=0 AND status='submitting'", (_now(), user_key, request_id))

    def reject_unvalidated_intent(self, user_key, request_id, error: CloudMediaError):
        with self._db(write=True) as db:
            db.execute("UPDATE cloud_media_job_requests SET status='rejected',error=?,updated_at=? WHERE user_key=? AND request_id=? AND input_validated=0 AND submission_started=0", (_encoded({"code": error.code, "status": error.status}), _now(), user_key, request_id))

    def unresolved_submissions(self, user_key: str) -> list[dict]:
        self._headers(user_key)
        with self._db() as db:
            rows = db.execute("SELECT r.request_id,r.quote_id,r.accepted_points,r.status,q.value AS quote_value FROM cloud_media_job_requests r LEFT JOIN cloud_media_quotes q ON q.user_key=r.user_key AND q.quote_id=r.quote_id WHERE r.user_key=? AND r.status IN ('submitting','unknown') AND r.remote_job_id IS NULL ORDER BY r.updated_at", (user_key,)).fetchall()
        return [{"request_id": row["request_id"], "quote_id": row["quote_id"], "points": row["accepted_points"], "operation": (json.loads(row["quote_value"]) if row["quote_value"] else {}).get("operation"), "status": row["status"]} for row in rows]

    def _perform_submission(self, user_key, quote_id, points, request_id):
        try:
            # This performs exactly one request. Both first submission and an
            # explicit recovery use Admin's same customer idempotency key.
            job = self._job(self._json_request(user_key, "POST", "/api/v1/media/jobs", json={"requestId": request_id, "quoteId": quote_id, "acceptedPoints": points}))
            if job["requestId"] != request_id or _points(job["points"]) != points:
                raise CloudUnavailableError("cloud_response_invalid", "暂时无法确认生成是否已开始，请稍后查看任务，避免重复提交", 502, uncertain=True)
            self._cache_job(user_key, job)
            return job
        except CloudMediaError as exc:
            uncertain = exc.uncertain or isinstance(exc, (CloudUnavailableError, CloudIntegrityError))
            with self._db(write=True) as db:
                db.execute("UPDATE cloud_media_job_requests SET status=?,error=?,updated_at=? WHERE user_key=? AND request_id=?", ("unknown" if uncertain else "rejected", _encoded({"code": exc.code, "status": exc.status}), _now(), user_key, request_id))
            raise

    def recover_submission(self, user_key: str, request_id: str) -> dict:
        """Explicit user recovery; never mint a new quote or request identifier.

        Query first. If Admin has no owned matching job, replay once to Admin's
        idempotent customer endpoint with the exact stored payload. Automatic
        polling and normal ``submit_job`` never enter this replay branch.
        """
        self._headers(user_key)
        _identifier(request_id, "请求编号")
        with self._request_lock(user_key, "job", request_id):
            with self._db() as db:
                row = db.execute("SELECT * FROM cloud_media_job_requests WHERE user_key=? AND request_id=?", (user_key, request_id)).fetchone()
            if not row:
                raise CloudMediaError("submission_not_found", "待恢复的提交不存在或不属于当前账号", 404)
            if row["remote_job_id"]:
                return self.get_job(user_key, row["remote_job_id"])
            if row["status"] == "rejected":
                error = json.loads(row["error"])
                raise _remote_error(error["code"], error["status"])
            if not row["input_validated"]:
                raise CloudMediaError("submission_not_validated", "提交尚未完成本地素材校验，请通过工作台恢复原提交", 409)
            for job in self.list_jobs(user_key):
                if job["requestId"] == request_id:
                    return job
            with self._db(write=True) as db:
                db.execute("UPDATE cloud_media_job_requests SET status='submitting',error=NULL,submission_started=1,updated_at=? WHERE user_key=? AND request_id=?", (_now(), user_key, request_id))
            return self._perform_submission(user_key, row["quote_id"], row["accepted_points"], request_id)

    def submit_job(self, user_key: str, quote_id: str, accepted_points,
                   request_id: str) -> dict:
        _identifier(quote_id, "报价编号")
        _identifier(request_id, "请求编号")
        points = _points(accepted_points)
        self._headers(user_key)
        with self._request_lock(user_key, "job", request_id):
            with self._db(write=True) as db:
                prior = db.execute("SELECT * FROM cloud_media_job_requests WHERE user_key=? AND request_id=?", (user_key, request_id)).fetchone()
                if prior and (prior["quote_id"] != quote_id or prior["accepted_points"] != points):
                    raise CloudMediaError("idempotency_conflict", _MESSAGES["idempotency_conflict"], 409)
                local_quote = db.execute("SELECT value FROM cloud_media_quotes WHERE user_key=? AND quote_id=?", (user_key, quote_id)).fetchone()
                if local_quote and _points(json.loads(local_quote["value"])["points"]) != points:
                    raise CloudMediaError("quote_amount_mismatch", _MESSAGES["quote_amount_mismatch"], 409)
                if not prior:
                    db.execute("INSERT INTO cloud_media_job_requests(user_key,request_id,quote_id,accepted_points,status,updated_at) VALUES(?,?,?,?,?,?)", (user_key, request_id, quote_id, points, "submitting", _now()))
                first_validated_intent = bool(prior and prior["status"] == "submitting" and prior["input_validated"] and not prior["submission_started"])
                if first_validated_intent:
                    db.execute("UPDATE cloud_media_job_requests SET submission_started=1,updated_at=? WHERE user_key=? AND request_id=?", (_now(), user_key, request_id))
                elif prior and not prior["input_validated"] and prior["status"] != "rejected":
                    raise CloudMediaError("submission_not_validated", "提交尚未完成本地素材校验，请通过工作台恢复原提交", 409)
            if prior and not first_validated_intent:
                if prior["remote_job_id"]:
                    return self.get_job(user_key, prior["remote_job_id"])
                if prior["status"] == "rejected":
                    error = json.loads(prior["error"])
                    raise _remote_error(error["code"], error["status"])
                for job in self.list_jobs(user_key):
                    if job["requestId"] == request_id:
                        if _points(job["points"]) != points:
                            raise CloudSubmissionUncertainError("submission_uncertain", "任务积分需要核对，请联系管理员", 409, uncertain=True)
                        return job
                raise CloudSubmissionUncertainError("submission_uncertain", "尚未确认云端是否接收任务，请保留请求编号并稍后查询；请勿重复扣费提交", 503, uncertain=True)
            return self._perform_submission(user_key, quote_id, points, request_id)

    def _tracking(self, user_key, job_id, status):
        with self._db(write=True) as db:
            db.execute("UPDATE cloud_media_remote_jobs SET tracking_status=?,updated_at=? WHERE user_key=? AND remote_job_id=?", (status, _now(), user_key, job_id))

    def wait_job(self, user_key: str, job_id: str,
                 callback: Callable[[dict], None] | None = None,
                 cancel_event: threading.Event | None = None) -> dict:
        _identifier(user_key, "账号编号")
        _identifier(job_id, "云端任务编号")
        cancel_event = cancel_event if cancel_event is not None else threading.Event()
        started = time.monotonic()
        deadline = started + self.poll_timeout
        server_deadline_applied = False
        tracking_started = False

        def stop_tracking():
            try:
                self._tracking(user_key, job_id, "stopped")
            except sqlite3.OperationalError as exc:
                if not is_database_busy(exc):
                    raise

        while True:
            if cancel_event.is_set():
                stop_tracking()
                raise CloudTrackingCancelled("local_tracking_stopped", "已停止本地跟踪，云端任务继续执行，可稍后查询结果", 409)
            if time.monotonic() >= deadline:
                stop_tracking()
                raise CloudMediaError("cloud_tracking_timeout", "云端任务尚未结束，请稍后继续查询同一任务", 504)
            try:
                if not tracking_started:
                    self._tracking(user_key, job_id, "active")
                    tracking_started = True
                job = self.get_job(user_key, job_id)
                if not server_deadline_applied and job.get("timing"):
                    # Apply the original server deadline once, never extend it
                    # because of a failed local progress/cache write.
                    due = datetime.fromisoformat(job["timing"]["deadlineAt"].replace("Z", "+00:00"))
                    remaining = max(0, (due - datetime.now(timezone.utc)).total_seconds())
                    deadline = max(deadline, started + min(remaining + 120, 86400 + 120))
                    server_deadline_applied = True
                if callback:
                    callback(job)
                if job["status"] in _TERMINAL:
                    self._tracking(user_key, job_id, "completed")
                    return job
            except (CloudUnavailableError, sqlite3.OperationalError) as exc:
                if isinstance(exc, sqlite3.OperationalError):
                    if not is_database_busy(exc):
                        raise
                    try:
                        from .diagnostics.context import owner_key
                        self._diagnostic_log.record("cloud_tracking_retry", component="cloud",
                            task_id=job_id, visibility="member", owner_key=owner_key(user_key),
                            error_type=type(exc).__name__, code=f"SQLITE_{exc.sqlite_errorcode}")
                    except Exception:
                        pass
                # Polling is read-only and safe to resume through a transient
                # outage or local write contention. Never replay paid submission.
                cancel_event.wait(min(self.poll_interval or .01, max(0, deadline - time.monotonic())))
                continue
            except CloudMediaError:
                stop_tracking()
                raise
            cancel_event.wait(min(self.poll_interval, max(0, deadline - time.monotonic())))

    def download_result(self, user_key: str, asset_id: str,
                        destination: Path | None = None, expected_sha256: str | None = None,
                        *, expected_size: int | None = None, expected_mime: str | None = None,
                        validate_media: Callable[[Path], object] | None = None,
                        cancel_event: threading.Event | None = None,
                        on_progress: Callable[[dict], None] | None = None) -> Path:
        _identifier(asset_id, "云端素材编号")
        if expected_mime is not None and (not isinstance(expected_mime, str) or len(expected_mime) > 128):
            raise CloudIntegrityError("asset_mime_mismatch", "素材媒体类型校验信息不合法", 502)
        if expected_sha256 is None:
            asset = next((asset for asset in self.list_assets(user_key) if asset["id"] == asset_id), None)
            if asset is None:
                raise CloudMediaError("asset_not_found", _MESSAGES["asset_not_found"], 404)
            expected_sha256, expected_size = asset["sha256"], asset["size"]
            expected_mime = expected_mime or asset.get("mime")
        sha = _sha(expected_sha256)
        if expected_size is not None and (not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size < 1):
            raise CloudIntegrityError("invalid_size", "素材大小校验信息不合法", 502)
        if expected_size is not None and expected_size > self.download_limit_bytes:
            raise CloudIntegrityError("asset_too_large", "云端结果超过下载大小限制", 413)
        if destination is None:
            owner_dir = self.output_dir / hashlib.sha256(user_key.encode()).hexdigest()[:24]
            suffix = mimetypes.guess_extension(expected_mime or "") or ".bin"
            destination = owner_dir / (sha + suffix)
        destination = Path(destination)
        from .media_download import download
        scope = hashlib.sha256((asset_id + "\n" + str(destination.resolve())).encode()).hexdigest()
        with self._request_lock(user_key, "download", scope):
            return download(self, user_key, asset_id, destination, sha, expected_size=expected_size,
                            expected_mime=expected_mime, validate_media=validate_media,
                            cancel_event=cancel_event, on_progress=on_progress)
