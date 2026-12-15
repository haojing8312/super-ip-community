"""Bounded capture for machine self-tests only; never use for business stdout."""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time
import uuid
from collections import deque

from ..support_diagnostics import utc_now
from .. import __version__
from .safe_io import safe_path
from .system_info import speech_versions
from .quota import QuotaStore, QuotaUnavailable

_WRITER_SLOTS = threading.BoundedSemaphore(8)


class SpeechCapture:
    def __init__(self, root, run_id, stage):
        self.root = Path(root)
        self.execution_id = uuid.uuid4().hex
        self.stage = stage
        self.record = {"run_id": run_id, "execution_id": self.execution_id, "stage": stage,
                       "started_at": utc_now(), "status": "running", "version": __version__,
                       "packages": speech_versions(self.root)}
        self.directory = self.root / "diagnostic-runs"
        data_root = self.root.parents[1] if self.root.name == 'ai-edit-alignment' and self.root.parent.name == 'runtimes' else self.root
        self.quota = QuotaStore(data_root, speech_root=self.directory)
        self.path = self.directory / (self.execution_id + ".log")
        self.thread = None
        self.truncated = False
        self.condition = threading.Condition()
        self.blocks = deque(maxlen=64)
        self.dirty = True
        self.ending = False
        self.close_deadline = None
        self.available = _WRITER_SLOTS.acquire(blocking=False)
        self.storage_thread = None
        if self.available:
            self.storage_thread = threading.Thread(target=self._store, name='speech-diagnostics', daemon=True)
            self.storage_thread.start()

    def _write(self):
        with self.condition:
            self.dirty = True
            self.condition.notify_all()

    def _store(self):
        failures = 0
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.blocks or self.dirty or self.ending)
                    blocks = list(self.blocks); self.blocks.clear()
                    self.dirty = False
                    snapshot = dict(self.record)
                    if isinstance(snapshot.get('observed_stages'), list):
                        snapshot['observed_stages'] = list(snapshot['observed_stages'])
                if blocks:
                    try:
                        if self.quota.append_artifact(self.path, b''.join(blocks)):
                            self.truncated = True
                    except Exception:
                        self.truncated = True
                snapshot['output_truncated'] = self.truncated
                raw = json.dumps(snapshot).encode()
                saved = True
                for path in (self.directory / (self.execution_id + '.json'), self.root / f'diagnostic-{self.stage}.json'):
                    try:
                        self.quota.replace_artifact(path, raw)
                    except Exception:
                        # A retried metadata write does not truncate captured
                        # output. Missing records are reported by the exporter;
                        # retain the output-loss flag only for actual log loss.
                        saved = False
                with self.condition:
                    if saved:
                        failures = 0
                    else:
                        failures += 1
                        # Quota admission or a brief Windows read lock may deny
                        # just the final update. Retry asynchronously, within
                        # the existing one-second finish bound, never raise
                        # into the successfully completed machine operation.
                        if not self.ending or time.monotonic() < self.close_deadline:
                            self.dirty = True
                            delay = .025 if self.ending else min(.25, .025 * 2**min(failures-1, 4))
                            self.condition.wait(delay)
                    if self.ending and not self.blocks and not self.dirty:
                        return
        except Exception:
            self.truncated = True
        finally:
            _WRITER_SLOTS.release()

    def start(self, process):
        self.record["pid"] = process.pid
        self._write()
        self.thread = threading.Thread(target=self._drain, args=(process.stdout,), daemon=True)
        self.thread.start()

    def _drain(self, pipe):
        import os
        import re
        from .projection import STAGES
        marker_tail = b""
        try:
            while True:
                chunk = os.read(pipe.fileno(), 8192)
                if not chunk:
                    break
                marker_text = marker_tail + chunk
                for match in re.finditer(rb"SUPERIP_DIAGNOSTIC_STAGE ([a-z_]+)(?:\s|$)", marker_text):
                    step = match[1].decode('ascii')
                    if step in STAGES:
                        observed = self.record.setdefault("observed_stages", [])
                        if not observed or observed[-1] != step:
                            observed.append(step)
                            del observed[:-64]
                            self._write()
                marker_tail = marker_text[-128:]
                if self.available:
                    with self.condition:
                        if len(self.blocks) == self.blocks.maxlen:
                            self.truncated = True
                        self.blocks.append(chunk)
                        self.condition.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            pipe.close()

    def finish(self, status, exit_code, duration_ms):
        if self.thread:
            self.thread.join(timeout=2)
        with self.condition:
            self.record.update(status=status, exit_code=exit_code, duration_ms=duration_ms,
                               finished_at=utc_now(), output_truncated=self.truncated)
            self.dirty = True
            self.close_deadline = time.monotonic() + .8
            self.ending = True
            self.condition.notify_all()
        if self.storage_thread:
            self.storage_thread.join(timeout=1)
