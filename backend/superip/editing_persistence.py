"""Opt-in SQLite writes for local editing; never retry media or paid work."""
from copy import deepcopy
import sqlite3
import time

from .media_runner import MediaFailure


def is_busy(error):
    code = getattr(error, 'sqlite_errorcode', None)
    return (isinstance(error, sqlite3.OperationalError) and type(code) is int
            and code & 0xff == sqlite3.SQLITE_BUSY)


def _busy():
    error = sqlite3.OperationalError('Local editing state is busy')
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    error.sqlite_errorname = 'SQLITE_BUSY'
    return error


def write_state(store, operation, *, timeout=5.0, stop=None):
    """Retry a *database-only* transaction, re-reading state on every attempt.

    Reserve the writer before reading, including for WAL snapshot conflicts.
    Release the Store lock between attempts so cancellation/readers can proceed.
    Never wrap rendering, network calls or filesystem mutations in operation.
    """
    deadline = time.monotonic() + timeout
    delay = .025
    while True:
        if stop is not None and stop.is_set():
            raise MediaFailure('cancelled', '剪辑已停止，已有工程与成片保留')
        remaining = max(0, deadline - time.monotonic())
        try:
            if not store.lock.acquire(timeout=min(.1, remaining)):
                raise _busy()
            try:
                if store.db.in_transaction:
                    raise RuntimeError('Editing state writes cannot nest inside another transaction')
                previous = store.db.execute('PRAGMA busy_timeout').fetchone()[0]
                store.db.execute(f'PRAGMA busy_timeout={int(min(.1, remaining) * 1000)}')
                try:
                    with store.transaction() as db:
                        db.execute('BEGIN IMMEDIATE')
                        if stop is not None and stop.is_set():
                            raise MediaFailure('cancelled', '剪辑已停止，已有工程与成片保留')
                        result = operation(db)
                        if stop is not None and stop.is_set():
                            raise MediaFailure('cancelled', '剪辑已停止，已有工程与成片保留')
                    return result
                finally:
                    store.db.execute(f'PRAGMA busy_timeout={int(previous)}')
            finally:
                store.lock.release()
        except sqlite3.OperationalError as exc:
            if not is_busy(exc) or time.monotonic() >= deadline:
                raise
            pause = min(delay, max(0, deadline - time.monotonic()))
            if stop is not None:
                stop.wait(pause)
            else:
                time.sleep(pause)
            delay = min(.25, delay * 2)


class EditProgress:
    """One worker's latest progress; completion always uses a strict write."""
    def __init__(self, store, operation, *, stop=None, diagnostic=None):
        self.store, self.operation, self.stop = store, operation, stop
        self.diagnostic = diagnostic
        self.pending = {}
        self.retry_at = 0.0
        self.deferred_at = None

    def _record(self, event, **fields):
        if self.diagnostic:
            try:
                self.diagnostic(event, **fields)
            except Exception:
                pass  # Diagnostic I/O cannot interrupt editing.

    def update(self, **changes):
        if changes.keys() - {'agent_edit', 'stage', 'progress'}:
            raise ValueError('Only editing progress may be deferred')
        if 'progress' in changes and not 0 <= changes['progress'] < 100:
            raise ValueError('Completion must be committed explicitly')
        self.pending.update(deepcopy(changes))
        return self.flush()

    def flush(self, *, force=False):
        if self.stop is not None and self.stop.is_set():
            raise MediaFailure('cancelled', '剪辑已停止，已有工程与成片保留')
        if not self.pending:
            return True
        if not force and time.monotonic() < self.retry_at:
            return False
        try:
            write_state(self.store, lambda db: self.operation(db, self.pending), timeout=0, stop=self.stop)
        except sqlite3.OperationalError as exc:
            if not is_busy(exc):
                raise
            if self.deferred_at is None:
                self.deferred_at = time.monotonic()
                self._record('edit_progress_deferred', code=f'SQLITE_{exc.sqlite_errorcode}', severity='warning')
            self.retry_at = time.monotonic() + .5
            return False
        self.committed()
        return True

    def committed(self):
        """Called only after a progress or authoritative final commit succeeds."""
        self.pending.clear()
        self.retry_at = 0.0
        if self.deferred_at is not None:
            self._record('edit_progress_recovered', duration_ms=int((time.monotonic() - self.deferred_at) * 1000))
            self.deferred_at = None
