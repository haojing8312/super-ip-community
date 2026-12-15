"""One bounded, single-use SDK process, initialized without a user/model turn.

The process is never returned to the pool after receiving a task. StdIO stays
private; only an initialize control message is sent while it is idle.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import subprocess
import threading
import time
import uuid

from .local_process import _WindowsProcessJob, _reap
from .media_runner import child_options
from .local_text_protocol import BUDGETS, PROFILE_ENV, TextOutputError, initial_metrics, read_records


class PreparedText:
    def __init__(self, command, env, directory):
        self.closed = threading.Event()
        self.events = Queue(maxsize=2)
        self.output_budget = BUDGETS.get(env.get(PROFILE_ENV), BUDGETS['text'])
        self.output_metrics = initial_metrics(self.output_budget)
        self.errors = bytearray()
        self.stderr_bytes = 0
        self.started = time.monotonic()
        self.process = subprocess.Popen(command, cwd=directory, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False, **child_options())
        self.job = None
        self.close_lock = threading.Lock()
        try:
            if os.name == 'nt':
                self.job = _WindowsProcessJob(self.process)
        except BaseException:
            _reap(self.process, None)
            raise
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.error_reader = threading.Thread(target=self._errors, daemon=True)
        self.reader.start()
        self.error_reader.start()
        self.initialized_seconds = None

    def _read(self):
        read_records(self.process.stdout, self.events, self.closed, self.output_budget, self.output_metrics)

    @property
    def stdout_bytes(self):
        return self.output_metrics['stdout_bytes']

    def _errors(self):
        while not self.closed.is_set():
            try:
                chunk = self.process.stderr.read1(4096)
            except (OSError, ValueError):
                return
            if not chunk:
                return
            self.stderr_bytes += len(chunk)
            self.errors.extend(chunk[:max(0, 65536 - len(self.errors))])

    def initialize(self, timeout):
        identifier = 'text-warm-' + uuid.uuid4().hex
        request = {'type': 'control_request', 'request_id': identifier,
                   'request': {'subtype': 'initialize', 'hasPrompt': False, 'hooks': {}, 'sdkMcpServers': []}}
        # A separate writer lets the watchdog reap a child stuck before reading.
        def send():
            try:
                self.process.stdin.write((json.dumps(request) + '\n').encode())
                self.process.stdin.flush()
            except (OSError, ValueError):
                pass
        writer = threading.Thread(target=send, daemon=True)
        writer.start()
        deadline = self.started + timeout
        while not self.closed.is_set() and time.monotonic() < deadline:
            try:
                line = self.events.get(timeout=.1)
            except Empty:
                continue
            if not line or isinstance(line, TextOutputError):
                return False
            try:
                item = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            response = item.get('response') if isinstance(item, dict) else None
            if isinstance(response, dict) and response.get('request_id') == identifier:
                if response.get('subtype') == 'success':
                    self.initialized_seconds = round(time.monotonic() - self.started, 3)
                    return True
                return False
            if isinstance(item, dict) and item.get('type') in {'assistant', 'result', 'error'}:
                return False
        return False

    def close(self):
        with self.close_lock:
            if self.closed.is_set():
                return
            self.closed.set()
            _reap(self.process, self.job)
            for thread in (self.reader, self.error_reader):
                thread.join(timeout=2)
            for handle in (self.process.stdin, self.process.stdout, self.process.stderr):
                try:
                    handle.close()
                except (OSError, ValueError):
                    pass


class TextPrewarm:
    def __init__(self, root, *, timeout=60, ttl=90, factory=PreparedText, allowed=lambda: True):
        self.root = Path(root).resolve()
        self.timeout, self.ttl, self.factory, self.allowed = timeout, ttl, factory, allowed
        self.lock = threading.RLock()
        self.slot = None
        self.closed = False
        self.paused = False
        self.failed = {}
        self.threads = set()

    def key(self, command, env, scope):
        paths = [Path(p) for p in command[:2]]
        # Node's entry can remain unchanged while its bundle is upgraded.
        if len(paths) > 1:
            paths += [paths[1].parent.parent / 'package.json', paths[1].parent.parent / 'dist/codebuddy-lite-wb.mjs']
        auth = Path(env.get('LOCALAPPDATA', '')) / 'CodeBuddyExtension/Data/Public/auth'
        paths += [auth / 'Tencent-Cloud.coding-copilot.info', auth / 'workbuddy-desktop.info']
        stats = []
        for path in paths:
            try:
                stat = path.stat()
                stats.append((str(path), stat.st_mtime_ns, stat.st_size))
            except OSError:
                stats.append((str(path), None))
        return hashlib.sha256(json.dumps([command, env, scope, stats], sort_keys=True).encode()).hexdigest()

    def prepare(self, command, env, scope):
        if not scope or not self.allowed():
            return False
        key = self.key(command, env, scope)
        with self.lock:
            if self.closed or self.paused or self.failed.get(key, 0) > time.monotonic():
                return False
            if self.slot and self.slot['key'] == key:
                return True
            self.clear()
            key_root = self.root / key[:24]
            directory = key_root / uuid.uuid4().hex
            if self.root.is_symlink() or key_root.is_symlink() or directory.is_symlink():
                return False
            directory.mkdir(parents=True, exist_ok=True)
            slot = {'key': key, 'ready': threading.Event(), 'process': None, 'cancelled': False, 'timer': None}
            self.slot = slot
            def boot():
                child = None
                try:
                    child = self.factory(command, env, directory)
                    with self.lock:
                        if slot['cancelled'] or self.closed:
                            child.close()
                            return
                        slot['process'] = child
                    good = child.initialize(self.timeout)
                    with self.lock:
                        if not good or slot['cancelled'] or not self.allowed():
                            child.close()
                            slot['process'] = None
                            if not slot['cancelled'] and not self.closed:
                                self.failed = {key: time.monotonic() + 300}
                        else:
                            timer = threading.Timer(self.ttl, lambda: self._expire(slot))
                            timer.daemon = True
                            slot['timer'] = timer
                            timer.start()
                except Exception:
                    if child:
                        child.close()
                    with self.lock:
                        slot['process'] = None
                        self.failed = {key: time.monotonic() + 300}
                finally:
                    slot['ready'].set()
                    with self.lock:
                        self.threads.discard(threading.current_thread())
            thread = threading.Thread(target=boot, daemon=True, name='superip-text-prewarm')
            slot['thread'] = thread
            self.threads.add(thread)
            thread.start()
            return True

    def _expire(self, slot):
        with self.lock:
            if self.slot is slot:
                self.clear()

    def take(self, command, env, scope, stop=None):
        key = self.key(command, env, scope)
        with self.lock:
            slot = self.slot
            if not slot or slot['key'] != key or self.closed or self.paused or not self.allowed():
                self.clear()
                return None
        while not slot['ready'].wait(.05):
            if stop is not None and stop.is_set():
                self._expire(slot)
                raise RuntimeError('文字生成已取消')
        with self.lock:
            if self.slot is not slot:
                return None
            self.slot = None
            if slot['timer']:
                slot['timer'].cancel()
            child = slot['process']
            if child and (child.closed.is_set() or child.process.poll() is not None):
                child.close()
                return None
            return child

    def clear(self):
        with self.lock:
            slot, self.slot = self.slot, None
            if slot:
                slot['cancelled'] = True
                if slot['timer']:
                    slot['timer'].cancel()
                if slot['process']:
                    slot['process'].close()

    def close(self):
        with self.lock:
            self.closed = True
        self.pause()

    def pause(self):
        """Drain standby spawns before the installer is allowed to replace CLI."""
        with self.lock:
            self.paused = True
            threads = list(self.threads)
            self.clear()
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(timeout=10)
                if thread.is_alive():
                    raise RuntimeError('文字工具准备尚未安全停止，请稍后重试')

    def resume(self):
        with self.lock:
            self.paused = False
