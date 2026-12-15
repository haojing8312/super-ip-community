"""Reuse file verification only while projecting a read-only product catalog.

Execution and media-serving callers do not enter this scope, so they always
hash the actual bytes. Cached display digests are bounded and checked against
the current file identity; request memoization never crosses account requests.
"""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps
import hashlib
import json
from pathlib import Path
import threading
from .read_timing import measured
from concurrent.futures import Future


class SharedRead:
    """Join only in-flight reads of the same owner/session; keep no stale result."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}

    def run(self, key, action):
        with self.lock:
            future = self.pending.get(key)
            leader = future is None
            if leader:
                future = self.pending[key] = Future()
        if leader:
            try:
                future.set_result(action())
            except BaseException as exc:
                future.set_exception(exc)
            finally:
                with self.lock:
                    if self.pending.get(key) is future:
                        self.pending.pop(key)
        from .read_timing import measure
        with measure('catalog_projection_wait'):
            return deepcopy(future.result())


_request = ContextVar('read_verification', default=None)
_digests = OrderedDict()
_lock = threading.Lock()
MAX_DIGESTS = 1024


def reading():
    return _request.get() is not None


@contextmanager
def read_verification():
    if reading():
        yield
        return
    token = _request.set({})
    try:
        yield
    finally:
        _request.reset(token)


def read_projection(fn):
    @wraps(fn)
    def project(*args, **kwargs):
        with read_verification():
            return fn(*args, **kwargs)
    return project


def once_per_read(fn):
    @wraps(fn)
    def verified(*args, **kwargs):
        memo = _request.get()
        if memo is None:
            return fn(*args, **kwargs)
        key = (fn.__module__, fn.__qualname__, json.dumps([args, kwargs], default=str, sort_keys=True))
        if key not in memo:
            memo[key] = deepcopy(fn(*args, **kwargs))
        return deepcopy(memo[key])
    return verified


def resource_per_read(fn):
    """Share non-copyable helpers only inside one read, never across requests."""
    @wraps(fn)
    def resource(*args, **kwargs):
        memo = _request.get()
        if memo is None:
            return fn(*args, **kwargs)
        key = (fn.__module__, fn.__qualname__, json.dumps([args, kwargs], default=str, sort_keys=True))
        if key not in memo:
            memo[key] = fn(*args, **kwargs)
        return memo[key]
    return resource


def _identity(path):
    value = path.stat()
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


@measured('catalog_hashes')
def file_digest(path):
    path = Path(path)
    if not reading():
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()
    before = _identity(path)
    key = (str(path.absolute()), before)
    with _lock:
        cached = _digests.get(key)
        if cached is not None:
            _digests.move_to_end(key)
            return cached
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if before != _identity(path):
        raise OSError('Catalog file changed during verification')
    with _lock:
        _digests[key] = digest
        _digests.move_to_end(key)
        while len(_digests) > MAX_DIGESTS:
            _digests.popitem(last=False)
    return digest
