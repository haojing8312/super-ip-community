"""Allowlisted advisory node progress; never a billing or completion signal."""
from datetime import datetime, timezone
import json
import re


def node_progress(value):
    if not isinstance(value, dict) or value.get("phase") not in {"running", "finalizing", "queued", "preparing"}:
        return None
    stamp = value.get("updatedAt")
    try:
        if not isinstance(stamp, str) or len(stamp) > 64:
            return None
        updated = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if updated.tzinfo is None or type(value.get("stale")) is not bool:
            return None
    except ValueError:
        return None
    age = (datetime.now(timezone.utc) - updated).total_seconds()
    result = {"phase": value["phase"], "updatedAt": stamp, "stale": value["stale"] or age > 120 or age < -60}
    started = value.get("startedAt")
    if isinstance(started, str) and len(started) <= 64:
        try:
            if datetime.fromisoformat(started.replace("Z", "+00:00")).tzinfo: result["startedAt"] = started
        except ValueError: pass
    reason = value.get("waitingReason")
    if value["phase"] == "queued" and reason in {"normal_capacity", "total_capacity", "backup_capacity", "unresolved_backlog", "recovery_paused"}:
        result["waitingReason"] = reason
    for field in ("acceptedSubmissions", "uncertainSubmissions"):
        if type(value.get(field)) is int and 0 <= value[field] <= 4:
            result[field] = value[field]
    if value["phase"] in {"finalizing", "queued", "preparing"}:
        return result
    node = value.get("nodeId")
    if node is None and value.get("value") is None and value.get("max") is None: return result
    if not isinstance(node, str) or not re.fullmatch(r"[A-Za-z0-9_:.-]{1,128}", node):
        return None
    result["nodeId"] = node
    current, maximum = value.get("value"), value.get("max")
    if current is not None or maximum is not None:
        if type(current) is not int or type(maximum) is not int or not 0 <= current <= maximum <= 1_000_000_000 or maximum == 0:
            return None
        result.update(value=current, max=maximum, percent=round(current * 100 / maximum, 1))
    return result


def dispatch_progress(value):
    if not isinstance(value, dict):
        return None
    reason = value.get("waitingReason")
    counts = any(type(value.get(field)) is int and 0 <= value[field] <= 4 for field in ("acceptedSubmissions", "uncertainSubmissions"))
    if reason not in {"normal_capacity", "total_capacity", "backup_capacity", "unresolved_backlog", "recovery_paused"} and not counts:
        return None
    safe = {key: value[key] for key in ("phase", "updatedAt", "startedAt", "stale", "waitingReason", "acceptedSubmissions", "uncertainSubmissions") if key in value}
    return node_progress(safe)


def cached_production_progress(db, user, job):
    """Reuse the account-scoped polling cache without a network request per UI read."""
    if job.get("execution") != "cloud" or job.get("status") not in {"queued", "running", "reconciliation_required"}:
        return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_media_remote_jobs'").fetchone():
        return None
    from .production_cloud_recovery import request_binding
    row = db.execute("SELECT value FROM cloud_media_remote_jobs WHERE user_key=? AND request_id=?",
                     (user, request_binding(job)[0])).fetchone()
    if not row:
        return None
    try:
        remote = json.loads(row["value"])
        if remote.get("operation") not in {"photo_avatar", "lip_sync", "economy_avatar"} or remote.get("status") not in {"queued", "submitting", "running", "reconciliation_required"}:
            return None
        return node_progress(remote.get("progress")) if remote.get("operation") == "photo_avatar" else dispatch_progress(remote.get("progress"))
    except (ValueError, TypeError, AttributeError):
        return None
