"""Bounded asynchronous per-process event shards and a safe Python logging bridge."""
from __future__ import annotations

from collections import OrderedDict, deque
import hashlib
import json
import logging
import os
from pathlib import Path
import queue
import threading
import time
import uuid
import weakref

from .. import __version__
from .context import current, recorder, request_id
from .event_schema import clean, utc_now
from .quota import BUDGETS, Budget, QuotaStore, QuotaUnavailable
from .safe_io import read_tail, safe_path

_QUEUE = queue.Queue(maxsize=1024)
_SINKS = weakref.WeakSet()
_SINKS_LOCK = threading.Lock()
_START_LOCK = threading.Lock()
_WORKER = None
_DEFAULT = None
_PROCESS_INSTANCE = uuid.uuid4().hex
_PATH_CONTEXTS = OrderedDict()
_PATH_LOCK = threading.Lock()


def register_task(root, task_id, fields):
    with _PATH_LOCK:
        key = (str(Path(root).absolute()), task_id)
        _PATH_CONTEXTS[key] = fields
        _PATH_CONTEXTS.move_to_end(key)
        while len(_PATH_CONTEXTS) > 4096:
            _PATH_CONTEXTS.popitem(last=False)


def path_context(path):
    path = Path(path).absolute()
    with _PATH_LOCK:
        for (root, task_id), fields in reversed(_PATH_CONTEXTS.items()):
            try:
                parts = path.relative_to(root).parts
            except ValueError:
                continue
            if task_id in parts:
                return dict(fields)
    return {}


def _worker():
    last_sweep = time.monotonic()
    last_refresh = 0
    last_resources = 0
    while True:
        if time.monotonic() - last_refresh >= 1:
            from .sessions import refresh
            with _SINKS_LOCK:
                roots = {sink.root for sink in _SINKS if not sink.closed}
            for root in roots:
                try:
                    refresh(root)
                except Exception:
                    pass
            last_refresh = time.monotonic()
        if time.monotonic() - last_resources >= 5:
            from .sessions import active
            with _SINKS_LOCK:
                representatives = {(sink.root, sink.role): sink for sink in _SINKS if not sink.closed}
            for (root, role), sink in representatives.items():
                if active(root, {'component': role}):
                    try:
                        import psutil
                        process = psutil.Process()
                        sink.record('capture_process_sample', severity='debug', component=role,
                            operation='host_process_resources', rss_bytes=process.memory_info().rss,
                            thread_count=process.num_threads())
                    except Exception:
                        pass
            last_resources = time.monotonic()
        try:
            first = _QUEUE.get(timeout=1)
        except queue.Empty:
            first = None
        if first is not None:
            batch = [first]
            for _ in range(63):
                try:
                    batch.append(_QUEUE.get_nowait())
                except queue.Empty:
                    break
            grouped = {}
            for sink, raw in batch:
                grouped.setdefault(sink, []).append(raw)
            for sink, records in grouped.items():
                try:
                    pending = bytearray()
                    limit = min(65536, sink.quota.budgets['events'].file_bytes)
                    for raw in records:
                        if pending and len(pending) + len(raw) > limit:
                            sink._write(bytes(pending)); pending.clear()
                        pending.extend(raw)
                    if pending:
                        sink._write(bytes(pending))
                except Exception:
                    with sink.condition:
                        sink.dropped += len(records)
                finally:
                    with sink.condition:
                        sink.pending -= len(records)
                        sink.condition.notify_all()
                    for _ in records:
                        _QUEUE.task_done()
        if time.monotonic() - last_sweep >= 60:
            with _SINKS_LOCK:
                sinks = list(_SINKS)
            for sink in sinks:
                if sink.closed:
                    continue
                try:
                    sink.quota.maintain()
                except Exception:
                    pass
            last_sweep = time.monotonic()


def _start():
    global _WORKER
    with _START_LOCK:
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(target=_worker, name='superip-diagnostics', daemon=True)
            _WORKER.start()


class EventSink:
    def __init__(self, root, role='service', max_bytes=None):
        self.root = Path(root).absolute()
        self.role = role if role in {'service', 'desktop', 'updater', 'customer', 'frontend', 'cli', 'speech'} else 'service'
        budgets = dict(BUDGETS)
        if max_bytes is not None:
            budgets['events'] = Budget(2 * max_bytes, 14 * 86400, max_bytes, 2)
        self.quota = QuotaStore(self.root, budgets=budgets)
        self.instance = _PROCESS_INSTANCE
        self.shard = None
        self.debug_shard = None
        self.condition = threading.Condition()
        self.pending = self.dropped = 0
        self.sequence = 0
        self.dedup = OrderedDict()
        self.recent = deque(maxlen=64)
        self.incidents = OrderedDict()
        self.client_ids = OrderedDict()
        self.closed = False
        with _SINKS_LOCK:
            _SINKS.add(self)
        _start()

    def record(self, event, **fields):
        if self.closed:
            return
        from .sessions import active
        capture_id = active(self.root, {'process_role': self.role, **fields})
        # Detailed recording still uses exactly the same content-free allowlist.
        if fields.get('severity') == 'debug' and not capture_id:
            return
        # Routine polling is represented by transitions and slow/error events.
        if event in {'api_request', 'account_response'} and fields.get('method') == 'GET' and type(fields.get('status')) is int and fields['status'] < 400 and fields.get('duration_ms', 0) < 2000:
            if not capture_id:
                return
            fields = {**fields, 'severity': 'debug', 'capture_id': capture_id}
        elif fields.get('severity') == 'debug':
            fields = {**fields, 'capture_id': capture_id}
        context = current.get()
        entry = clean({'event': event, 'version': __version__, 'at': utc_now(), 'observed_at': utc_now(), 'schema_version': 2,
            'id': uuid.uuid4().hex, 'request_id': request_id.get(),
            'severity': 'info',
            'process_role': self.role, 'pid': os.getpid(), 'instance_id': self.instance,
            **context, **fields, 'trace_id': fields.get('trace_id') or fields.get('request_id') or context.get('trace_id') or request_id.get()})
        if entry.get('status') in {'failed', 'interrupted', 'error'} or (type(entry.get('status')) is int and entry['status'] >= 500):
            entry['severity'] = 'error'
        if entry.get('visibility') == 'member' and not entry.get('owner_key'):
            return
        if entry.get('task_id') or entry.get('owner_key'):
            if not entry.get('owner_key'):
                return
            entry['visibility'] = 'member'
        with self.condition:
            if fields.get('id') and entry.get('id'):
                if entry['id'] in self.client_ids:
                    return
                self.client_ids[entry['id']] = None
                while len(self.client_ids) > 1024:
                    self.client_ids.popitem(last=False)
            if event == 'python_log':
                key = tuple(entry.get(k) for k in ('component', 'line', 'function', 'error_type', 'request_id', 'task_id', 'execution_id'))
                previous = self.dedup.get(key)
                if previous and time.monotonic() - previous['clock'] < 1:
                    previous['count'] += 1
                    previous['last_at'] = entry['at']
                    return
                if previous:
                    self._repeat(previous)
                self.dedup[key] = {'clock': time.monotonic(), 'entry': entry, 'count': 0, 'last_at': entry['at']}
                while len(self.dedup) > 128:
                    _, old = self.dedup.popitem(last=False)
                    self._repeat(old)
            self.sequence += 1
            entry['sequence'] = self.sequence
            if entry.get('severity') != 'debug':
                self.recent.append(dict(entry))
            if self.dropped:
                entry['dropped_count'] = self.dropped
            raw = (json.dumps(entry, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
            if len(raw) > 16384:
                self.dropped += 1
                return
            self.pending += 1
            try:
                _QUEUE.put_nowait((self, raw))
            except queue.Full:
                self.pending -= 1
                self.dropped += 1

    def _write(self, raw):
        if b'"severity":"debug"' in raw:
            from .sessions import active
            detailed, normal = [], []
            for line in raw.splitlines(keepends=True):
                entry = json.loads(line)
                if entry.get('severity') == 'debug':
                    if entry.get('capture_id') == active(self.root, entry):
                        detailed.append(line)
                else:
                    normal.append(line)
            if detailed:
                self.debug_shard = self.quota.append_events(self.debug_shard, b''.join(detailed),
                    role=self.role, instance=self.instance, category='debug')
            raw = b''.join(normal)
            if not raw:
                return
        if self.shard is None:
            try:
                self.quota.maintain()
            except Exception:
                pass
        try:
            self.shard = self.quota.append_events(self.shard, raw, role=self.role, instance=self.instance)
        except QuotaUnavailable:
            with self.condition:
                self.dropped += raw.count(b'\n')
        if b'"severity":"error"' in raw or b'"severity":"critical"' in raw:
            for line in raw.splitlines():
                try:
                    entry = json.loads(line)
                    if entry.get('severity') in {'error', 'critical'}:
                        self._incident(entry)
                except Exception:
                    continue

    def _incident(self, entry):
        key = hashlib.sha256(json.dumps([entry.get(k) for k in ('event', 'component', 'operation', 'owner_key',
            'task_id', 'execution_id', 'attempt', 'code', 'error_type', 'status')], sort_keys=True).encode()).hexdigest()[:32]
        now = time.time()
        previous = self.incidents.get(key)
        if previous is None or now - previous['born'] > BUDGETS['incidents'].age_seconds:
            previous = {'born': now, 'count': 0,
                        'path': self.quota.root / 'incidents' / f'{int(now*1000):013d}-{self.role}-{key}.json'}
            self.incidents[key] = previous
        previous['count'] += 1
        self.incidents.move_to_end(key)
        while len(self.incidents) > 128:
            self.incidents.popitem(last=False)
        with self.condition:
            preceding = [dict(row) for row in self.recent if row.get('sequence', 0) <= entry.get('sequence', 0)
                and row.get('owner_key') == entry.get('owner_key')
                and (not entry.get('task_id') or row.get('task_id') == entry.get('task_id'))][-16:]
        raw = json.dumps({'schema': 1, 'event': entry, 'preceding': preceding, 'repeat_count': previous['count'],
                          'root_cause': 'unknown'}, separators=(',', ':')).encode()
        try:
            self.quota.replace_artifact(previous['path'], raw)
        except QuotaUnavailable:
            pass

    def _repeat(self, value):
        if not value['count']:
            return
        fields = {k: v for k, v in value['entry'].items() if k not in {'at', 'id', 'sequence', 'event'}}
        self.record('repeated_event', **{**fields, 'category': 'python_log', 'repeat_count': value['count'],
                    'first_at': value['entry']['at'], 'last_at': value['last_at']})
        value['count'] = 0

    def flush(self, timeout=1):
        deadline = time.monotonic() + timeout
        with self.condition:
            for value in self.dedup.values():
                self._repeat(value)
            while self.pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.condition.wait(remaining)
        return True

    def close(self):
        self.flush()
        self.closed = True


def visible_event(value, expected_owner, task_ids=None):
    """The same member/task boundary applies to previews and full local exports."""
    if not isinstance(value,dict):return False
    if value.get('task_id') or value.get('owner_key') or value.get('visibility')=='member':
        if expected_owner is None or value.get('owner_key')!=expected_owner:return False
        if task_ids is not None and not any(
            isinstance(identifier, str) and identifier in task_ids
            for identifier in (value.get('task_id'), value.get('parent_task_id'))
        ):
            return False
    return True


def read_events(root, *, max_bytes=4*1024**2, owner=None, task_ids=None, category='events'):
    from .context import owner_key
    from datetime import datetime, timezone
    root = Path(root).absolute()
    if category not in {'events', 'debug'}:
        raise ValueError('invalid_category')
    with _SINKS_LOCK:
        sinks = list(_SINKS)
    volatile = []
    flush_limited = False
    deadline = time.monotonic() + 1
    for sink in sinks:
        if sink.root == root:
            complete = sink.flush(max(0, deadline-time.monotonic()))
            with sink.condition:
                if not complete or sink.dropped:
                    flush_limited = True
                    if category == 'events':
                        volatile.extend(dict(row) for row in sink.recent)
    directory = root / 'diagnostics'
    paths = [directory / 'events.previous.jsonl', directory / 'events.jsonl'] if category == 'events' else []
    read_failed = False
    if safe_path(root, directory / category):
        try:
            from .quota import MANAGED
            entries = []
            if (directory / category).is_dir():
                with os.scandir(directory / category) as items:
                    for i, item in enumerate(items):
                        if i >= 1024:
                            read_failed = True; break
                        if MANAGED.fullmatch(item.name):
                            born = int(MANAGED.fullmatch(item.name)['born']) / 1000
                            if born >= time.time() - BUDGETS[category].age_seconds:
                                entries.append(Path(item.path))
            paths = sorted(entries, key=lambda p: p.name, reverse=True)[:256] + paths
        except OSError:
            read_failed = True
    else:
        read_failed = True
    events = []
    # Filter the bounded retained store before spending the selected-task
    # budget; unrelated accounts must not displace its failure history.
    remaining = max(max_bytes, BUDGETS[category].bytes) if category == 'events' or task_ids else max_bytes
    source_limited = False
    seen = set()
    expected_owner = owner_key(owner) if owner is not None else None
    def include(value):
        if not visible_event(value,expected_owner,task_ids):return
        value = clean(value)
        event_id = value.get('id')
        if event_id and event_id in seen:
            return
        if event_id:
            seen.add(event_id)
        value.pop('owner_key', None)
        events.append(value)
    for path in paths:
        if remaining <= 0:
            break
        raw, info = read_tail(root, path, min(remaining, BUDGETS[category].file_bytes))
        if raw is None:
            read_failed |= info['status'] not in {'missing'}
            continue
        remaining -= len(raw)
        source_limited |= info['status'] == 'truncated'
        for line in raw.splitlines():
            try:
                include(json.loads(line))
            except (ValueError, UnicodeError, TypeError):
                continue
    # Preserve recent safe evidence when persistence is delayed or unavailable.
    # This is only this process's existing bounded ring, with the same ownership
    # filter/dedup and ordinary-event TTL. Debug details never enter this ring.
    volatile.sort(key=lambda row: (row.get('observed_at', ''), row.get('sequence', 0)))
    cutoff = time.time() - BUDGETS['events'].age_seconds
    for value in volatile[-256:]:
        try:
            observed = datetime.fromisoformat(value.get('observed_at', '').replace('Z', '+00:00'))
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=timezone.utc)
            if observed.timestamp() >= cutoff:
                include(value)
        except (ValueError, TypeError):
            continue
    events.sort(key=lambda v: (v.get('at', ''), v.get('sequence', 0)))
    limited = len(events) > 8000
    if limited:
        from .timeline import select
        events, critical_omitted = select(events, 7999, task_ids)
        if critical_omitted:
            events.append({'event': 'diagnostic_history_gap', 'severity': 'error',
                           'category': 'critical_events', 'dropped_count': critical_omitted})
    if source_limited or remaining <= 0:
        from .timeline import select
        events, _ = select(events, 7999, task_ids)
        events.append({'event': 'diagnostic_source_gap', 'severity': 'error', 'category': 'source_limit'})
    return events[-8000:], read_failed, source_limited or flush_limited or remaining <= 0 or limited


def write_health(root):
    with _SINKS_LOCK:
        sinks = [s for s in _SINKS if s.root == Path(root).absolute()]
    return {'dropped_count': sum(s.dropped for s in sinks), 'pending_count': sum(s.pending for s in sinks),
            'queue_capacity': _QUEUE.maxsize}


class SafeLoggingHandler(logging.Handler):
    def emit(self, record):
        if not record.name.startswith('superip') or record.levelno < logging.WARNING:
            return
        log = recorder.get() or (_DEFAULT() if _DEFAULT else None)
        if log is None:
            return
        try:
            failure = None
            if record.exc_info and record.exc_info[1] is not None:
                from .error_details import error_excerpt
                exc = record.exc_info[1]
                failure = {'error_type': type(exc).__name__,
                           'error': error_excerpt(type(exc).__name__ + ': ' + str(exc))}
            log.record('python_log', component=record.name, line=record.lineno,
                       function=record.funcName, severity='error' if record.levelno >= logging.ERROR else 'warning',
                       failure=failure,
                       error_type=record.exc_info[0].__name__ if record.exc_info else None)
        except Exception:
            pass


def install_logging(log):
    global _DEFAULT
    _DEFAULT = weakref.ref(log)
    target = logging.getLogger('superip')
    if not any(isinstance(h, SafeLoggingHandler) for h in target.handlers):
        target.addHandler(SafeLoggingHandler())


def emit(event, **fields):
    log = recorder.get() or (_DEFAULT() if _DEFAULT else None)
    if log is not None:
        try:
            log.record(event, **fields)
        except Exception:
            pass


def active_recorder():
    return recorder.get() or (_DEFAULT() if _DEFAULT else None)
