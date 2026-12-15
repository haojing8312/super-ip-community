"""Request-local elapsed time buckets containing no SQL, paths or user values."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import threading
import time


current = ContextVar('read_timing', default=None)
_held = ContextVar('read_timing_held_locks', default=())


class Timings:
    def __init__(self):
        self.lock = threading.Lock()
        self.totals = {}

    def add(self, category, seconds):
        with self.lock:
            self.totals[category] = self.totals.get(category, 0) + seconds


@contextmanager
def measure(category):
    timing = current.get()
    if timing is None:
        yield
        return
    start = time.perf_counter()
    try:
        yield
    finally:
        timing.add(category, time.perf_counter() - start)


def measured(category):
    def decorate(fn):
        @wraps(fn)
        def call(*args, **kwargs):
            with measure(category):
                return fn(*args, **kwargs)
        return call
    return decorate


@contextmanager
def timed_lock(lock):
    timing = current.get()
    key = (threading.get_ident(), id(lock))
    held = _held.get()
    if timing is None or key in held:
        with lock:
            yield
        return
    token = _held.set((*held, key))
    try:
        start = time.perf_counter()
        with lock:
            acquired = time.perf_counter()
            timing.add('database_wait', acquired - start)
            try:
                yield
            finally:
                timing.add('database_hold', time.perf_counter() - acquired)
    finally:
        _held.reset(token)
