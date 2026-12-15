"""Async quote preparation; no generation confirmation or paid submission."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
import json
import threading
from uuid import uuid4

PARENT = ContextVar("cloud_asset_preparation_parent", default=None)

class QuotePreparations:
    def __init__(self, helper, error):
        self.helper, self.error = helper, error
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="quote-preparation")
        self.lock, self.active = threading.RLock(), {}
        self.schema_store = None
        self.stopping = False

    @property
    def store(self):
        store = self.helper.store
        with self.lock:
            if self.schema_store is not store:
                with store.transaction() as db:
                    db.execute("""CREATE TABLE IF NOT EXISTS cloud_quote_preparations(
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,
                payload TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))""")
                self.schema_store = store
        return store

    def close(self):
        self.stopping = True
        self.pool.shutdown(wait=False, cancel_futures=True)

    def start(self, user, body, asset=False):
        payload = body.model_dump() if hasattr(body, "model_dump") else dict(body)
        if asset:
            payload["_asset_preparation"] = True
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        request = payload["request_id"]
        with self.lock:
            row = self.store.one("SELECT id,payload FROM cloud_quote_preparations WHERE user_id=? AND request_id=?", (user, request))
            if row and row["payload"] != encoded:
                raise self.error(409, "idempotency_conflict", "同一请求编号的制作配置不一致")
            identifier = row["id"] if row else str(uuid4())
            if not row:
                with self.store.transaction() as db:
                    db.execute("INSERT INTO cloud_quote_preparations VALUES(?,?,?,?,?)", (identifier, user, request, encoded, json.dumps({"id": identifier, "status": "preparing"})))
            value = self.read(user, identifier)
            return value

    def _run(self, user, identifier, body, attempt):
        from .cloud_uploads import PREPARATION_STOPPED
        token = PARENT.set(identifier)
        stopped = PREPARATION_STOPPED.set(lambda: self.stopping or self.active.get(identifier) != attempt)
        try:
            if body.get("_asset_preparation"):
                result = self.helper.register_asset(user, body["asset_id"], body["kind"], body["request_id"])
                value = {"id": identifier, "status": "ready", "asset": result}
            else:
                result = self.helper.prepare_quote(user, body)
                value = {"id": identifier, "status": "ready", "quote": result}
        except Exception as exc:
            value = {"id": identifier, "status": "failed", "error": {"code": getattr(exc, "code", "quote_preparation_failed"), "message": getattr(exc, "message", "素材准备暂时中断，请继续原任务。")}}
        finally:
            PARENT.reset(token)
            PREPARATION_STOPPED.reset(stopped)
        with self.lock:
            if not self.stopping and self.active.get(identifier) == attempt:
                with self.store.transaction() as db:
                    db.execute("UPDATE cloud_quote_preparations SET value=? WHERE id=? AND user_id=?", (json.dumps(value, ensure_ascii=False), identifier, user))
                self.active.pop(identifier, None)

    def read(self, user, identifier):
        # Read and recovery scheduling share the completion lock. A stale
        # "preparing" read must not launch a second worker after ready commits.
        with self.lock:
            return self._read(user, identifier)

    def _read(self, user, identifier):
        row = self.store.one("SELECT value,payload FROM cloud_quote_preparations WHERE id=? AND user_id=?", (identifier, user))
        if not row:
            raise self.error(404, "not_found", "素材准备记录不存在或不属于当前账号")
        value = json.loads(row["value"])
        with self.lock:
            if value["status"] == "preparing" and identifier not in self.active and not self.stopping:
                attempt = uuid4().hex
                self.active[identifier] = attempt
                self.pool.submit(self._run, user, identifier, json.loads(row["payload"]), attempt)
        uploads = getattr(self.helper.cloud, "uploads", None)
        if value["status"] == "preparing" and uploads:
            progress = uploads.parent_progress(user, identifier)
            if progress:
                value["progress"] = progress
        return value

    def control(self, user, identifier, action):
        with self.lock:
            value = self.read(user, identifier)
            if value["status"] == "ready":
                return value
            uploads = getattr(self.helper.cloud, "uploads", None)
            if uploads:
                uploads.control_parent(user, identifier, action)
            self.active.pop(identifier, None)
            value = {"id": identifier, "status": {"pause": "paused", "cancel": "cancelled", "resume": "preparing"}[action]}
            with self.store.transaction() as db:
                db.execute("UPDATE cloud_quote_preparations SET value=? WHERE id=? AND user_id=?", (json.dumps(value), identifier, user))
            if action == "resume":
                row = self.store.one("SELECT payload FROM cloud_quote_preparations WHERE id=? AND user_id=?", (identifier, user))
                return self.start(user, json.loads(row["payload"]))
            return value
