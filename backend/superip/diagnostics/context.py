"""Explicit request and task correlation, never authentication/session tokens."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib

request_id = ContextVar('support_request_id', default=None)
current = ContextVar('support_context', default={})
recorder = ContextVar('support_recorder', default=None)


def owner_key(owner):
    return hashlib.sha256(str(owner).encode('utf-8')).hexdigest()


def task_trace(owner, table, identifier):
    return hashlib.sha256(f'{owner_key(owner)}:{table}:{identifier}'.encode()).hexdigest()[:32]


@contextmanager
def bind(log, **fields):
    token = current.set({**current.get(), **fields})
    target = recorder.set(log)
    try:
        yield
    finally:
        recorder.reset(target)
        current.reset(token)
