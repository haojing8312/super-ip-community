"""Local scheduling and controls for frozen, explicitly confirmed publications.

Scheduling never creates a platform-specific draft or assumes the platform has
accepted a timed post. Only the existing publishing worker performs writes.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import threading
import time

log = logging.getLogger(__name__)
MAX_LATENESS = timedelta(minutes=15)


def publication_time(value):
    from .publishing import PublishingError
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError, OverflowError):
        raise PublishingError("invalid_publish_time", "请选择有效的提交时间，时间须包含时区", 400) from None


def validate_publication_time(value, *, current=None):
    from .publishing import PublishingError
    parsed = publication_time(value)
    if parsed is not None:
        current = current or datetime.now(timezone.utc)
        if parsed < current + timedelta(minutes=1):
            raise PublishingError("publish_time_too_soon", "定时提交至少需要提前一分钟，请重新选择时间", 409)
        if parsed > current + timedelta(days=30):
            raise PublishingError("publish_time_too_late", "定时提交最多提前30天，请重新选择时间", 409)
    return parsed.isoformat() if parsed else None


class PublishingQueue:
    def __init__(self, service):
        self.service = service
        self.wake = threading.Event()
        self.pending_receipts = set()
        self.receipt_lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, name="publishing-queue", daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        self.wake.set()
        self.thread.join(timeout=10)

    def _run(self):
        receipt_due = time.monotonic() + 30
        while not self.service.closing_requested.is_set():
            try:
                self.dispatch_due()
                if time.monotonic() >= receipt_due:
                    self.recheck_receipts()
                    receipt_due = time.monotonic() + 30
            except Exception:
                # A failing row must not silently kill future scheduled work.
                log.exception("Publishing queue check failed")
            self.wake.wait(5)
            self.wake.clear()

    def dispatch_due(self, *, current=None):
        if getattr(self.service, 'manual_only', False):
            return
        from .publishing import PublishingError, encoded, now
        service = self.service
        current = current or datetime.now(timezone.utc)
        for row in service.store.all("SELECT id,user_id,value FROM publishing_batches WHERE status='scheduled' ORDER BY created_at,id"):
            if service.closing_requested.is_set():
                return
            value = json.loads(row["value"])
            try:
                due = publication_time(value.get("publish_at"))
                if due is None:
                    raise PublishingError("invalid_publish_time", "定时提交时间已失效，请重新核对并确认", 409)
                if due > current:
                    continue
                if current - due > MAX_LATENESS:
                    raise PublishingError("schedule_missed", "已错过定时提交时间，任务已暂停；请核对后确认立即提交", 409)
                service._auth(row["user_id"])
            except PublishingError as exc:
                with service.outbound_lock:
                    if service.closing_requested.is_set():
                        return
                    fresh = service._read_batch(row["user_id"], row["id"])[0]
                    if fresh["status"] == "scheduled":
                        service._set_batch(row["id"], status="paused_auth", error={"code": exc.code, "message": exc.message})
                continue
            with service.outbound_lock, service.store.transaction() as db:
                if service.closing_requested.is_set():
                    return
                fresh = db.execute("SELECT value FROM publishing_batches WHERE id=? AND status='scheduled'", (row["id"],)).fetchone()
                if fresh is None:
                    continue
                value = json.loads(fresh["value"])
                value.update(status="queued", updated_at=now())
                db.execute("UPDATE publishing_batches SET status='queued',value=?,updated_at=? WHERE id=?",
                           (encoded(value), value["updated_at"], row["id"]))
                db.execute("INSERT INTO publishing_events(batch_id,kind,value,created_at) VALUES(?,?,?,?)",
                           (row["id"], "schedule_due", encoded({"publish_at": value["publish_at"]}), now()))
                service.pool.submit(service._execute, row["user_id"], row["id"])

    def recheck_receipts(self):
        if getattr(self.service, 'manual_only', False):
            return
        service = self.service
        # Include stopped/partially completed browser batches: a missing submit
        # acknowledgement is a read-only reconciliation job, never a new write.
        rows = service.store.all("SELECT DISTINCT b.id,b.user_id FROM publishing_batches b "
            "JOIN publishing_targets t ON t.batch_id=b.id WHERE t.status IN ('submitted','processing','unknown') OR ("
            "t.status IN ('published','failed') AND json_extract(t.value,'$.platform') IN ('xhs','kuaishou') "
            "AND json_extract(t.value,'$.work_id') IS NOT NULL "
            "AND COALESCE(json_extract(t.value,'$.moderation.last_attempt_at_epoch'),0) < ?) "
            "ORDER BY COALESCE(json_extract(b.value,'$.receipt_checked_at'),''),b.id LIMIT 100", (time.time() - 7200,))
        for row in rows:
            if service.closing_requested.is_set():
                return
            with self.receipt_lock:
                if row["id"] in self.pending_receipts:
                    continue
                self.pending_receipts.add(row["id"])
            try:
                service.recheck_pool.submit(self._recheck, row["user_id"], row["id"])
            except RuntimeError:
                with self.receipt_lock:
                    self.pending_receipts.discard(row["id"])

    def _recheck(self, user_id, batch_id):
        try:
            if not self.service.closing_requested.is_set():
                from .publishing import encoded, now
                with self.service.store.transaction() as db:
                    row = db.execute("SELECT value FROM publishing_batches WHERE id=? AND user_id=?", (batch_id, user_id)).fetchone()
                    if row:
                        value = json.loads(row["value"])
                        value["receipt_checked_at"] = now()
                        db.execute("UPDATE publishing_batches SET value=? WHERE id=?", (encoded(value), batch_id))
                self.service._refresh_after_restart(user_id, batch_id)
        finally:
            with self.receipt_lock:
                self.pending_receipts.discard(batch_id)

    def control(self, user_id, batch_id, action, expected_version):
        from .publishing import BROWSER_REGION, PublishingError, encoded, now
        service = self.service
        service._auth(user_id)
        if action not in {"pause", "cancel"}:
            raise PublishingError("invalid_control", "请选择暂停或取消未提交账号", 400)
        # Shares the submit boundary: if a click has started, we record its real
        # receipt and only stop the accounts that have not crossed that boundary.
        with service.outbound_lock, service.store.transaction() as db:
            value, targets, _ = service._read_batch(user_id, batch_id)
            next_status = "paused" if action == "pause" else "cancelled"
            if value["status"] == next_status:
                return service.get(user_id, batch_id)
            if value["version"] != expected_version:
                raise PublishingError("version_conflict", "发布记录已变化，请刷新后重试", 409)
            if value["status"] not in {"scheduled", "queued", "uploading", "paused", "paused_auth"} and not (value.get("provider_region") == BROWSER_REGION and value["status"] == "submitted"):
                raise PublishingError("control_unavailable", "当前任务没有可暂停或取消的提交，请刷新查看结果", 409)
            # AiToEarn uploads/Flow creation have a separate all-target boundary;
            # its running remote tasks cannot be represented as locally stopped.
            if value.get("provider_region") != BROWSER_REGION and value["status"] not in {"scheduled", "queued", "paused", "paused_auth"}:
                raise PublishingError("control_unavailable", "平台正在接收任务，请等待提交结果后核对", 409)
            if value.get("flow_id") or db.execute("SELECT id FROM publishing_attempts WHERE batch_id=? AND kind='create_flow' LIMIT 1", (batch_id,)).fetchone():
                raise PublishingError("already_submitted", "平台已接收或正在接收任务，请先核对结果", 409)
            pending = []
            for target in targets:
                attempted = db.execute("SELECT id FROM publishing_attempts WHERE batch_id=? AND kind=? LIMIT 1",
                    (batch_id, "browser_submit:" + target["id"])).fetchone()
                if target["status"] in {"draft", "queued"} and not attempted:
                    pending.append(target)
            if not pending:
                raise PublishingError("no_pending_targets", "没有尚未提交的账号，请刷新查看平台结果", 409)
            value.update(status=next_status, version=value["version"] + 1, updated_at=now(), error=None)
            db.execute("UPDATE publishing_batches SET status=?,version=?,value=?,updated_at=? WHERE id=?",
                       (next_status, value["version"], encoded(value), value["updated_at"], batch_id))
            for target in pending:
                if action == "cancel":
                    target.update(status="cancelled", progress_message=None, error=None)
                    db.execute("UPDATE publishing_targets SET status='cancelled',value=? WHERE id=?", (encoded(target), target["id"]))
            db.execute("INSERT INTO publishing_events(batch_id,kind,value,created_at) VALUES(?,?,?,?)",
                       (batch_id, "user_" + action, encoded({"target_ids": [t["id"] for t in pending]}), now()))
        self.wake.set()
        return service.get(user_id, batch_id)
