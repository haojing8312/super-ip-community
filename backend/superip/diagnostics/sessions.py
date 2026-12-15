"""One restart-scoped, expiring technical capture shared with managed processes.

Producers consult memory only. The diagnostics worker refreshes the small lease;
business threads never read the filesystem to decide whether to record details.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
import uuid

from .quota import QuotaStore, QuotaUnavailable
from .safe_io import read_json

MODULES = {'service', 'speech', 'desktop', 'customer', 'updater'}
_CACHE = {}
_LOCK = threading.RLock()


def lease_path(root):
    return Path(root) / 'diagnostics/capture-session.json'


def refresh(root):
    value, _ = read_json(Path(root), lease_path(root), 4096)
    value = value or {}
    try:
        import psutil
        if not (value.get('module') in MODULES and type(value.get('expires')) in {int, float}
                and 0 < value['expires'] - time.time() <= 1801
                and psutil.Process(value['pid']).create_time() == value['created']):
            value = {}
    except (KeyError, TypeError, ValueError, OSError, psutil.Error):
        value = {}
    with _LOCK:
        _CACHE[str(Path(root).absolute())] = value


def active(root, fields):
    with _LOCK:
        value = _CACHE.get(str(Path(root).absolute()), {})
        if value.get('expires', 0) <= time.time():
            return None
        module = fields.get('component') or fields.get('process_role') or 'service'
        operation = fields.get('operation', '')
        selected = value.get('module')
        matches = (module == selected or
                   selected == 'speech' and ('/setup' in operation or 'speech' in module) or
                   selected == 'customer' and ('/customer' in operation or 'customer' in module) or
                   selected == 'updater' and '/update' in operation)
        return value.get('id') if matches else None


class CaptureSession:
    def __init__(self, root):
        import psutil
        self.root = Path(root).absolute()
        self.identity = {'pid': os.getpid(), 'created': psutil.Process().create_time()}
        self.lock = threading.RLock()
        self.value = {}
        self.deadline = 0
        # A new service always revokes a lease from a previous service run.
        self.stop()

    def _save(self):
        from .safe_io import safe_path
        from .quota import QuotaUnavailable
        quota = QuotaStore(self.root)
        deadline = time.monotonic() + 1
        # User control is not lossy telemetry. Retry brief quota/read-handle
        # collisions here; business event producers still do no disk wait.
        while True:
            try:
                with quota.locked(timeout=min(.1, max(.001, deadline-time.monotonic()))):
                    destination = lease_path(self.root)
                    if not safe_path(self.root, destination):
                        raise QuotaUnavailable('unsafe')
                    temporary = destination.with_name('.capture-state-' + uuid.uuid4().hex + '.tmp')
                    try:
                        temporary.write_text(json.dumps(self.value), encoding='utf-8')
                        os.replace(temporary, destination)
                    finally:
                        temporary.unlink(missing_ok=True)
                break
            except (QuotaUnavailable, OSError) as exc:
                if str(exc) == 'unsafe' or time.monotonic() >= deadline:
                    raise
                time.sleep(.02)
        with _LOCK:
            _CACHE[str(self.root)] = dict(self.value)

    def start(self, module, minutes=30, native_dump=False):
        if module not in MODULES or type(minutes) is not int or not 1 <= minutes <= 30:
            raise ValueError('invalid_capture')
        if native_dump:
            import ctypes
            if module != 'speech' or os.name != 'nt' or ctypes.sizeof(ctypes.c_void_p) != 8:
                raise ValueError('invalid_dump_scope')
        with self.lock:
            if self.value.get('expires', 0) > time.time():
                raise ValueError('capture_busy')
            self.value = {**self.identity, 'id': uuid.uuid4().hex, 'module': module,
                          'started': time.time(), 'expires': time.time() + minutes * 60, 'native_dump': native_dump}
            self.deadline = time.monotonic() + minutes * 60
            try:
                self._save()
            except Exception:
                self.value = {}
                raise
            threading.Thread(target=self._sample, args=(self.value['id'],), daemon=True,
                             name='superip-detailed-capture').start()
            return self.status()

    def _sample(self, capture_id):
        try:
            while True:
                with self.lock:
                    if self.value.get('id') != capture_id:
                        return
                    if time.monotonic() >= self.deadline or self.value['expires'] <= time.time():
                        self.stop()
                        return
                time.sleep(min(5, max(.01, self.deadline - time.monotonic())))
        except Exception:
            pass

    def stop(self):
        with self.lock:
            self.value = {}
            with _LOCK:
                _CACHE[str(self.root)] = {}
            self._save()
            return {'active': False}

    def status(self):
        with self.lock:
            if self.value.get('expires', 0) <= time.time() or self.deadline <= time.monotonic():
                return {'active': False}
            return {'active': True, 'id': self.value['id'], 'module': self.value['module'],
                    'native_dump': self.value.get('native_dump') is True,
                    'remaining_seconds': max(0, int(self.value['expires'] - time.time()))}


def claim_dump(root):
    """Only one explicit self-test child per consent; no other Python process."""
    root = Path(root).absolute()
    quota = QuotaStore(root)
    refresh(root)  # Validate identity before entering the brief writer lock.
    with _LOCK:
        checked = dict(_CACHE.get(str(root), {}))
    if not checked:
        return False
    try:
        with quota.locked():
            value, _ = read_json(root, lease_path(root), 4096)
            value = value or {}
            if value.get('id') != checked.get('id') or value.get('expires', 0) <= time.time():
                return False
            if not (value.get('module') == 'speech' and value.get('native_dump') is True and not value.get('dump_claimed')):
                return False
            value['dump_claimed'] = True
            # Coordinator is already held; close the fixed lease before releasing it.
            lease_path(root).write_text(json.dumps(value), encoding='utf-8')
            with _LOCK:
                _CACHE[str(root)] = value
            return True
    except (QuotaUnavailable, OSError):
        # Uncertain admission never grants a dump or delays ordinary self-tests.
        return False
