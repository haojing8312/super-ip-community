"""Observed lifecycle timestamps. Never infer completion from an update time."""
from datetime import datetime
import math
import re
from decimal import Decimal, InvalidOperation

TERMINAL = frozenset({"succeeded", "completed", "failed", "cancelled", "interrupted"})


def record_transition(value, previous, now):
    """Only stamp actual transitions, preserving recovery of the same execution."""
    status = value.get("status")
    if status in {"queued", "running", "reconciliation_required"} and previous.get("status") in TERMINAL:
        # Recovery continues this execution; an earlier tracking interruption is
        # not the final completion. User retries have a new task ID.
        value.pop("finished_at", None)
    if status == "running" and previous.get("status") != "running" and not value.get("started_at"):
        value["started_at"] = now
    if status in TERMINAL and previous.get("status") not in TERMINAL and not value.get("finished_at"):
        value["finished_at"] = now


def instant(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo is not None else None
    except ValueError:
        return None


def seconds(start, end):
    a, b = instant(start), instant(end)
    if a is None or b is None or b < a:
        return None
    return round((b - a).total_seconds(), 3)


def timing(value):
    cloud_timing = value.get("timing") if isinstance(value.get("timing"), dict) else {}
    created = value.get("created_at") or value.get("createdAt") or cloud_timing.get("createdAt")
    started = value.get("started_at") or value.get("startedAt")
    finished = value.get("finished_at") or value.get("finishedAt")
    # Import/save timestamps are not a generation lifecycle.
    imported = value.get("origin") in {"import", "imported", "local_import", "workbuddy_skill", "cloud_media", "production_edit"} or value.get("execution") == "import"
    return {
        "created_at": created if instant(created) else None,
        "started_at": started if instant(started) else None,
        "finished_at": finished if instant(finished) else None,
        "queue_seconds": None if imported else seconds(created, started),
        "processing_seconds": None if imported else seconds(started, finished),
        "total_seconds": None if imported else seconds(created, finished),
        "imported": imported,
    }


def nonnegative(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def public_execution(value):
    """Public measurements and settled points; never provider identities or costs."""
    if not isinstance(value, dict):
        return {}
    result = {field: value[field] for field in ("createdAt", "startedAt", "finishedAt") if instant(value.get(field))}
    from .business_numbers import normalize_number
    number = normalize_number(value.get("businessNumber"))
    if number:
        result["businessNumber"] = number
    model = value.get("modelCode")
    if isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model):
        result["modelCode"] = model
    elapsed = nonnegative(value.get("providerRunSeconds"))
    if elapsed is not None and elapsed <= 31536000:
        result["providerRunSeconds"] = elapsed
    raw_points = value.get("actualPoints")
    if not isinstance(raw_points, bool):
        try:
            points = Decimal(str(raw_points))
            if points.is_finite() and 0 <= points <= 1000000:
                result["actualPoints"] = format(points, "f")
        except (InvalidOperation, TypeError, ValueError):
            pass
    return result
