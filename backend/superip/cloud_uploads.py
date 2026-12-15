"""Durable, non-billing COS input transfers shared by every local caller."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit, quote
import hashlib
import json
import math
import threading
import time

import httpx
from .cloud_media import CloudMediaError, CloudAuthenticationError
from .private_transport import private_transfer

NONBLOCKING = ContextVar("nonblocking_asset_preparation", default=False)
PREPARATION_STOPPED = ContextVar("asset_preparation_stopped", default=None)

def check_preparation():
    stopped = PREPARATION_STOPPED.get()
    if stopped and stopped():
        raise CloudMediaError("upload_paused", "上传已暂停，可继续原任务。", 409)

class DirectUploads:
    def __init__(self, cloud):
        self.cloud = cloud
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cloud-input-upload")
        self.lock = threading.RLock()
        self.futures = {}
        self.controls = {}
        self.stopping = threading.Event()
        self.capabilities = {}
        with cloud._db(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS cloud_media_upload_sessions(
                user_key TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,
                remote_id TEXT,value TEXT NOT NULL,PRIMARY KEY(user_key,request_id))""")
            db.execute("CREATE TABLE IF NOT EXISTS cloud_upload_parents(user_key TEXT NOT NULL,parent_id TEXT NOT NULL,request_id TEXT NOT NULL,PRIMARY KEY(user_key,parent_id,request_id))")
            db.execute("CREATE TABLE IF NOT EXISTS cloud_upload_controls(user_key TEXT NOT NULL,request_id TEXT NOT NULL,mode TEXT NOT NULL,PRIMARY KEY(user_key,request_id))")
            db.execute("CREATE TABLE IF NOT EXISTS cloud_upload_services(user_key TEXT NOT NULL,request_id TEXT NOT NULL,identity TEXT NOT NULL,PRIMARY KEY(user_key,request_id))")
            db.execute("CREATE INDEX IF NOT EXISTS ix_cloud_upload_input ON cloud_media_upload_sessions(user_key,payload)")

    def close(self):
        self.stopping.set()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def _read(self, user, request):
        with self.cloud._db() as db:
            row = db.execute("SELECT * FROM cloud_media_upload_sessions WHERE user_key=? AND request_id=?", (user, request)).fetchone()
        return dict(row) if row else None

    def _save(self, user, request, payload, remote, value):
        safe = {k: value[k] for k in ("id", "requestId", "kind", "name", "size", "sha256", "status", "generation", "partSize", "completedParts", "expiresAt", "updatedAt", "asset", "error", "bytesDone") if k in value}
        with self.cloud._db(write=True) as db:
            db.execute("INSERT INTO cloud_media_upload_sessions VALUES(?,?,?,?,?) ON CONFLICT(user_key,request_id) DO UPDATE SET remote_id=excluded.remote_id,value=excluded.value",
                       (user, request, payload, remote, json.dumps(safe, ensure_ascii=False)))

    def supported(self, user, request):
        if self._read(user, request):
            return True  # An accepted direct session never silently becomes a legacy upload.
        cached = self.capabilities.get(user)
        if cached is None or time.monotonic() - cached[1] > 10:
            spec = self.cloud.capabilities(user).get("directUpload", {})
            self.capabilities[user] = (spec.get("enabled") is True and spec.get("protocol") == "direct_upload_v1", time.monotonic())
        return self.capabilities[user][0]

    def related_request(self, user, request, payload):
        """UI retries may carry a new intent ID; the immutable input keeps its upload."""
        with self.cloud._db() as db:
            current = db.execute("SELECT request_id FROM cloud_media_upload_sessions WHERE user_key=? AND request_id=?", (user, request)).fetchone()
            if current:
                return request
            row = db.execute("SELECT request_id FROM cloud_media_upload_sessions WHERE user_key=? AND payload=? ORDER BY rowid LIMIT 1", (user, payload)).fetchone()
        return row[0] if row else request

    def progress(self, user, request):
        row = self._read(user, request)
        if not row:
            return None
        value = json.loads(row["value"])
        return {k: value[k] for k in ("id", "status", "size", "bytesDone", "error", "updatedAt") if k in value}

    def parent_progress(self, user, parent):
        with self.cloud._db() as db:
            rows = db.execute("SELECT s.value FROM cloud_media_upload_sessions s JOIN cloud_upload_parents p ON p.user_key=s.user_key AND p.request_id=s.request_id WHERE p.user_key=? AND p.parent_id=?", (user, parent)).fetchall()
        values = [json.loads(row[0]) for row in rows]
        if not values:
            return None
        total = sum(int(v.get("size", 0)) for v in values)
        done = sum(int(v.get("size", 0)) if v.get("status") in {"completing", "validating", "ready"} else int(v.get("bytesDone", 0)) for v in values)
        phase = "validating" if done >= total else "uploading"
        return {"phase": phase, "bytesDone": min(done, total), "bytesTotal": total}

    def obtain(self, user, request, payload, path):
        check_preparation()
        headers, _ = self.cloud._request_credentials(user)
        identity = self.cloud.base_url + "|tenant=" + headers.get("tenant-id", "")
        with self.cloud._db(write=True) as db:
            existing = db.execute("SELECT identity FROM cloud_upload_services WHERE user_key=? AND request_id=?", (user, request)).fetchone()
            if existing and existing[0] != identity:
                raise CloudMediaError("upload_service_changed", "原上传所属服务已变化，请先恢复原账号和服务。", 409)
            db.execute("INSERT OR IGNORE INTO cloud_upload_services VALUES(?,?,?)", (user, request, identity))
        from .cloud_quote_preparations import PARENT
        parent = PARENT.get()
        if parent:
            with self.cloud._db(write=True) as db:
                db.execute("INSERT OR IGNORE INTO cloud_upload_parents VALUES(?,?,?)", (user, parent, request))
        with self.lock:
            row = self._read(user, request)
            with self.cloud._db() as db:
                mode = db.execute("SELECT mode FROM cloud_upload_controls WHERE user_key=? AND request_id=?", (user, request)).fetchone()
            if mode and mode[0] != "active" and not (row and json.loads(row["value"]).get("status") == "ready"):
                raise CloudMediaError("upload_" + mode[0], "上传已暂停或取消，请从原任务继续。", 409)
            if row and row["payload"] != payload:
                raise CloudMediaError("idempotency_conflict", "相同上传编号的素材内容不一致", 409)
            future = self.futures.get((user, request))
            if future is None or future.done():
                if future is not None:
                    try:
                        return future.result()
                    except CloudMediaError as exc:
                        if exc.code == "upload_paused":
                            self.futures.pop((user, request), None)
                        elif exc.status >= 500:
                            self.futures.pop((user, request), None)
                            raise
                        else:
                            raise
                stop = threading.Event()
                self.controls[(user, request)] = stop
                if row is None:
                    self._save(user, request, payload, None, {"status": "created", "size": json.loads(payload)["size"], "bytesDone": 0})
                future = self.pool.submit(self._run, user, request, payload, Path(path), stop)
                self.futures[(user, request)] = future
        if NONBLOCKING.get() and not future.done():
            failure = CloudMediaError("asset_preparing", "正在上传或检查素材，完成后继续制作。", 409)
            failure.preparation_future = future
            raise failure
        return future.result()

    def resume(self, user, request):
        with self.lock:
            future = self.futures.get((user, request))
            if future and not future.done():
                return
            self.futures.pop((user, request), None)

    def control_parent(self, user, parent, action):
        with self.cloud._db() as db:
            rows = db.execute("SELECT request_id FROM cloud_upload_parents WHERE user_key=? AND parent_id=?", (user, parent)).fetchall()
        for row in rows:
            self.control(user, row[0], action)

    def control(self, user, request, action):
        if action not in {"pause", "resume", "cancel"}:
            raise CloudMediaError("invalid_request", "上传操作无效", 400)
        with self.lock:
            row = self._read(user, request)
            if row and json.loads(row["value"]).get("status") == "ready":
                return self.progress(user, request)
            with self.cloud._db(write=True) as db:
                db.execute("INSERT INTO cloud_upload_controls VALUES(?,?,?) ON CONFLICT(user_key,request_id) DO UPDATE SET mode=excluded.mode", (user, request, {"pause": "paused", "resume": "active", "cancel": "cancelled"}[action]))
            stop = self.controls.get((user, request))
            if stop and action != "resume":
                stop.set()
            if action == "resume":
                if row and row["remote_id"]:
                    endpoint = "/api/v1/media/uploads/" + quote(row["remote_id"], safe="")
                    value = self.cloud._json_request(user, "GET", endpoint)
                    if value.get("status") in {"failed", "cancelled", "expired"}:
                        value = self.cloud._json_request(user, "POST", endpoint + "/resume", json={"generation": value["generation"]})
                    self._save(user, request, row["payload"], row["remote_id"], value)
                self.resume(user, request)
            if row and action == "cancel" and row["remote_id"]:
                value = json.loads(row["value"])
                result = self.cloud._json_request(user, "POST", "/api/v1/media/uploads/" + quote(row["remote_id"], safe="") + "/cancel", json={"generation": value["generation"]})
                self._save(user, request, row["payload"], row["remote_id"], result)
            return self.progress(user, request)

    def _run(self, user, request, payload, path, stop):
        body = json.loads(payload)
        headers, stamp = self.cloud._request_credentials(user)
        def check():
            if self.stopping.is_set() or stop.is_set():
                raise CloudMediaError("upload_paused", "上传已暂停，可继续原任务。", 409)
            current_headers, current = self.cloud._request_credentials(user)
            if current != stamp or current_headers.get("tenant-id") != headers.get("tenant-id"):
                raise CloudAuthenticationError("session_changed", "登录状态已变化，请重新读取原任务。", 409)
        row = self._read(user, request)
        remote = row["remote_id"] if row else None
        value = json.loads(row["value"]) if row else {"status": "created", "size": body["size"], "bytesDone": 0}
        self._save(user, request, payload, remote, value)
        try:
            check()
            if remote:
                value = self.cloud._json_request(user, "GET", "/api/v1/media/uploads/" + quote(remote, safe=""))
            else:
                value = self.cloud._json_request(user, "POST", "/api/v1/media/uploads", json={"requestId": request, **{k: body[k] for k in ("kind", "name", "size", "sha256")}})
                remote = value.get("id")
            if not isinstance(remote, str) or len(remote) > 128:
                raise CloudMediaError("cloud_response_invalid", "上传状态响应异常", 502)
            endpoint = "/api/v1/media/uploads/" + quote(remote, safe="")
            started = time.monotonic()
            resumed_remote = False
            while time.monotonic() - started < 24 * 3600:
                check()
                if any(value.get(k) != body[k] for k in ("kind", "name", "size", "sha256")):
                    raise CloudMediaError("asset_hash_mismatch", "上传记录与当前素材不一致", 409)
                self._save(user, request, payload, remote, value)
                state = value.get("status")
                if state == "ready":
                    return self.cloud._asset(value.get("asset"))
                if state == "failed" and (value.get("error") or {}).get("code") == "upload_prepare_failed" and not resumed_remote:
                    value = self.cloud._json_request(user, "POST", endpoint + "/resume", json={"generation": value["generation"]})
                    resumed_remote = True
                    continue
                if state in {"failed", "cancelled", "expired"}:
                    code = (value.get("error") or {}).get("code", "upload_not_ready")
                    raise CloudMediaError(code, "素材准备未完成，请查看原任务后继续。", 503 if code == "upload_prepare_failed" else 409)
                if state == "uploading":
                    part_size = value.get("partSize")
                    if type(part_size) is not int or not 1024 * 1024 <= part_size <= 16 * 1024 * 1024:
                        raise CloudMediaError("cloud_response_invalid", "上传分片信息异常", 502)
                    count = math.ceil(body["size"] / part_size) if body["size"] > part_size else 1
                    parts = {int(p["number"]): p for p in value.get("completedParts", []) if isinstance(p, dict) and type(p.get("number")) is int}
                    missing = [p for p in range(1, count + 1) if p not in parts] if count > 1 else ([] if value.get("bytesDone") == body["size"] else [0])
                    def transfer(part):
                        check()
                        offset = (part - 1) * part_size if part else 0
                        required = min(part_size, body["size"] - offset) if part else body["size"]
                        with path.open("rb") as source:
                            source.seek(offset); data = source.read(required)
                        if len(data) != required:
                            raise CloudMediaError("asset_changed", "当前素材已变化，请重新选择", 409)
                        signed = self.cloud._json_request(user, "POST", endpoint + "/sign", json={"generation": value["generation"], "partNumber": part})["ticket"]
                        parsed = urlsplit(signed.get("url", ""))
                        if (signed.get("method") != "PUT" or parsed.scheme != "https" or parsed.port not in {None, 443}
                                or parsed.username or parsed.password or parsed.fragment or not parsed.hostname
                                or not __import__("re").fullmatch(r"[a-z0-9.-]+\.cos\.[a-z0-9-]+\.myqcloud\.com", parsed.hostname)):
                            raise CloudMediaError("cloud_response_invalid", "上传地址未通过检查", 502)
                        headers = signed.get("headers", {})
                        if (not isinstance(headers, dict) or any(k.lower() not in {"content-length", "content-md5", "content-type", "x-cos-acl"} for k in headers)
                                or int(next((v for k, v in headers.items() if k.lower() == "content-length"), -1)) != required):
                            raise CloudMediaError("cloud_response_invalid", "上传授权信息异常", 502)
                        # A separate client prevents application Authorization/Cookie forwarding.
                        with private_transfer(), httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(120, connect=10), transport=getattr(self.cloud, "upload_transport", None)) as storage:
                            response = storage.put(signed["url"], content=data, headers=headers)
                            if response.status_code not in {200, 201}:
                                raise CloudMediaError("upload_transport_failed", "文件上传中断，请继续原任务。", 503)
                        return required
                    done = sum(int(p.get("size", 0)) for p in parts.values()) if count > 1 else (body["size"] if not missing else 0)
                    with ThreadPoolExecutor(max_workers=2) as transfer_pool:
                        from concurrent.futures import wait, FIRST_COMPLETED
                        remaining = iter(missing)
                        pending = set()
                        try:
                            while True:
                                check()
                                while len(pending) < 2:
                                    part = next(remaining, None)
                                    if part is None:
                                        break
                                    pending.add(transfer_pool.submit(transfer, part))
                                if not pending:
                                    break
                                finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                                for completed in finished:
                                    done += completed.result()
                                    value["bytesDone"] = done
                                    self._save(user, request, payload, remote, value)
                        finally:
                            for pending_part in pending:
                                pending_part.cancel()
                    check()
                    # Recheck the entire immutable local input, not only a stat timestamp.
                    with path.open("rb") as source:
                        if hashlib.file_digest(source, "sha256").hexdigest() != body["sha256"]:
                            raise CloudMediaError("asset_changed", "当前素材已变化，请重新选择", 409)
                    check()
                    value = self.cloud._json_request(user, "POST", endpoint + "/complete", json={"generation": value["generation"]})
                    continue
                if self.stopping.wait(1):
                    check()
                value = self.cloud._json_request(user, "GET", endpoint)
            raise CloudMediaError("upload_expired", "上传已暂停，请继续原任务。", 409)
        except Exception as exc:
            retained_state = "paused"
            if remote and type(value.get("generation")) is int:
                with self.cloud._db() as db:
                    mode = db.execute("SELECT mode FROM cloud_upload_controls WHERE user_key=? AND request_id=?", (user, request)).fetchone()
                if mode and mode[0] == "cancelled":
                    try:
                        value = self.cloud._json_request(user, "POST", "/api/v1/media/uploads/" + quote(remote, safe="") + "/cancel", json={"generation": value["generation"]})
                        if value.get("status") in {"ready", "cancelled"}:
                            retained_state = value["status"]
                    except Exception:
                        pass  # An uncertain control is recovered under the same original session.
            value.update(status=retained_state, error={"code": getattr(exc, "code", "upload_transport_failed"), "message": "素材准备中断，可继续原任务。"})
            self._save(user, request, payload, remote, value)
            if isinstance(exc, CloudMediaError):
                raise
            raise CloudMediaError("upload_transport_failed", "素材上传暂时中断，请继续原任务。", 503) from None
