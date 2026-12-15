"""Bounded, technical-only diagnostics; never archive arbitrary application logs."""
import hashlib
import json
import platform
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import __version__

from .diagnostics.context import request_id


def utc_now():
    return datetime.now(timezone.utc).isoformat()


# Values are produced by our code, never exception messages, headers or payloads.
FIELDS = {"event", "operation", "method", "status", "duration_ms", "error_type",
          "code", "provider", "exit_code", "stdout_bytes", "stderr_bytes",
          "output_sha256", "category", "attempt", "request_id", "version"}


class SupportDiagnostics:
    def __init__(self, data_dir, max_bytes=None, *, role='service'):
        self.root = Path(data_dir) / "diagnostics"
        self.max_bytes = max_bytes
        self.lock = threading.RLock()
        self.role = role
        self._sink = None

    def record(self, event, **fields):
        try:
            with self.lock:
                if self._sink is None:
                    from .diagnostics.events import EventSink
                    self._sink = EventSink(self.root.parent, self.role, self.max_bytes)
                self._sink.record(event, **fields)
        except Exception:
            # Diagnostics must not turn a successful business operation into a failure.
            pass

    @staticmethod
    def clean(entry):
        from .diagnostics.event_schema import clean
        return clean(entry)

    def report(self, *, owner=None, task_ids=None):
        from .diagnostics.events import read_events, write_health
        events, read_failed, read_limited = read_events(self.root.parent, owner=owner, task_ids=task_ids)
        return {"schema": 1, "created_at": utc_now(), "report_id": uuid.uuid4().hex,
                "version": __version__, "system": platform.system(), "release": platform.release(),
                "python": platform.python_version(), "read_failed": read_failed,
                "read_limited": read_limited, "write_health": write_health(self.root.parent),
                "events": events[-8000:],
                "contents": "Technical events only; no credentials, account profiles, prompts or media."}

    def close(self):
        if self._sink is not None:
            self._sink.close()


def cli_failure_evidence(stdout, stderr, exit_code):
    """Extract observed error signatures; do not persist arbitrary CLI output."""
    text = (stdout + b"\n" + stderr).decode("utf-8", errors="replace").lower()
    category = "unexpected_reply" if not exit_code else "process_failed"
    for name, pattern in (
        ("login_required", r"not logged in|unauthorized|invalid.?api.?key|authentication.?failed|authentication required|please use /login|请先登录"),
        ("quota_exceeded", r"insufficient.?quota|quota.?exceeded|insufficient.?balance|余额不足|额度不足"),
        ("rate_limited", r"rate.?limit|too many requests"),
        ("model_unavailable", r"model.?not.?found|unknown model|model.*not supported"),
        ("cli_arguments", r"unknown option|unknown argument|unrecognized option|unexpected argument"),
        ("network_error", r"econnrefused|enotfound|etimedout|fetch failed|connection error|certificate"),
    ):
        if re.search(pattern, text):
            category = name
            break
    return {"category": category, "exit_code": exit_code, "stdout_bytes": len(stdout),
            "stderr_bytes": len(stderr), "output_sha256": hashlib.sha256(stdout + b"\0" + stderr).hexdigest()}
