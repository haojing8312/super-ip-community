"""Cross-process budgets for diagnostic-owned namespaces only.

All writes close their file before releasing the coordinator lock. Pruning never
touches a file with a managed writer's live handle, task trees or legacy logs.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import threading
import time
import uuid

from .safe_io import safe_path


@dataclass(frozen=True)
class Budget:
    bytes: int
    age_seconds: int
    file_bytes: int
    files: int = 256
    groups: int = 0


BUDGETS = {
    'events': Budget(64 * 1024**2, 14 * 86400, 4 * 1024**2),
    'incidents': Budget(128 * 1024**2, 30 * 86400, 4 * 1024**2, 96, 32),
    'debug': Budget(32 * 1024**2, 86400, 4 * 1024**2),
    'evidence': Budget(32 * 1024**2, 14 * 86400, 1024**2, 256),
    'state': Budget(32 * 1024**2, 86400, 1024**2),
    'dumps': Budget(128 * 1024**2, 86400, 64 * 1024**2, 2),
}
MANAGED = re.compile(r'(?P<born>\d{13})-(?:service|desktop|updater|customer|frontend|cli|speech)-[0-9a-f-]{1,96}\.(?:jsonl|json|log|dmp)\Z')
SPEECH = re.compile(r'[0-9a-f]{32}\.(?:json|log)\Z')
POINTER = re.compile(r'diagnostic-(?:venv|dependencies|install|verify)\.json\Z')
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


class QuotaUnavailable(Exception):
    pass


def _thread_lock(path):
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(path), threading.RLock())


class QuotaStore:
    def __init__(self, data_root, *, budgets=None, speech_root=None, clock=time.time):
        self.data_root = Path(data_root).absolute()
        self.root = self.data_root / 'diagnostics'
        self.budgets = budgets or BUDGETS
        self.speech_root = Path(speech_root) if speech_root else self.data_root / 'runtimes/ai-edit-alignment/diagnostic-runs'
        self.clock = clock

    @contextmanager
    def locked(self, timeout=.025):
        lock = _thread_lock(self.root)
        if not lock.acquire(timeout=timeout):
            raise QuotaUnavailable('busy')
        handle = None
        acquired = False
        try:
            if not safe_path(self.data_root, self.root):
                raise QuotaUnavailable('unsafe')
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / 'quota.lock'
            if not safe_path(self.data_root, path):
                raise QuotaUnavailable('unsafe')
            handle = path.open('a+b')
            if handle.tell() == 0:
                handle.write(b'0'); handle.flush()
            deadline = time.monotonic() + timeout
            while True:
                try:
                    handle.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise QuotaUnavailable('busy') from None
                    time.sleep(.002)
            yield
        except OSError:
            raise QuotaUnavailable('io') from None
        finally:
            if acquired:
                handle.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            if handle is not None:
                handle.close()
            lock.release()

    def _files(self, category):
        locations = [(self.root / category, MANAGED)]
        if category == 'incidents':
            locations.append((self.speech_root, SPEECH))
            locations.append((self.speech_root.parent, POINTER))
        result = []
        for directory, pattern in locations:
            if not safe_path(self.data_root, directory):
                raise QuotaUnavailable('unsafe')
            if not directory.exists():
                continue
            with os.scandir(directory) as entries:
                for count, item in enumerate(entries):
                    if count >= 2048:
                        raise QuotaUnavailable('directory_limit')
                    match = pattern.fullmatch(item.name)
                    if not match:
                        continue
                    path = Path(item.path)
                    if item.is_symlink() or not item.is_file(follow_symlinks=False):
                        raise QuotaUnavailable('unsafe')
                    details = item.stat(follow_symlinks=False)
                    if getattr(details, 'st_file_attributes', 0) & 0x400:
                        raise QuotaUnavailable('unsafe')
                    born = int(match['born']) / 1000 if pattern is MANAGED else details.st_mtime
                    result.append((path, details.st_size, born))
        return result

    def _room(self, category, target, size):
        budget = self.budgets[category]
        if size > budget.file_bytes or size > budget.bytes:
            raise QuotaUnavailable('item_limit')
        files = self._files(category)
        now = self.clock()
        retained = []
        for path, count, born in files:
            if path != target and born < now - budget.age_seconds:
                try:
                    path.unlink()
                    continue
                except OSError:
                    pass
            retained.append((path, count, born))
        total = sum(n for p, n, _ in retained if p != target) + size
        count = sum(p != target for p, _, _ in retained) + 1
        def group(path):
            return None if POINTER.fullmatch(path.name) else (str(path.parent), path.stem)
        groups = {group(p) for p, _, _ in retained} | {group(target)}
        groups.discard(None)
        for path, length, _ in sorted(retained, key=lambda entry: entry[2]):
            if total <= budget.bytes and count <= budget.files and (not budget.groups or len(groups) <= budget.groups):
                break
            if path == target or (group(target) is not None and group(path) == group(target)):
                continue
            try:
                path.unlink()
                total -= length; count -= 1
                if not any(other != path and group(other) == group(path) and other.exists() for other, _, _ in retained):
                    groups.discard(group(path))
            except OSError:
                continue
        if total > budget.bytes or count > budget.files or (budget.groups and len(groups) > budget.groups):
            raise QuotaUnavailable('budget')

    def append_events(self, path, data, *, role, instance, category='events'):
        """Return the actual shard, or fail without growing the managed budget."""
        with self.locked():
            if category not in {'events', 'debug'}:
                raise QuotaUnavailable('unsafe')
            budget = self.budgets[category]
            folder = self.root / category
            if not safe_path(self.data_root, folder):
                raise QuotaUnavailable('unsafe')
            folder.mkdir(exist_ok=True)
            size = path.stat().st_size if path and path.exists() and safe_path(self.data_root, path) else 0
            expired = bool(path and MANAGED.fullmatch(path.name) and
                           int(MANAGED.fullmatch(path.name)['born']) / 1000 < self.clock() - budget.age_seconds)
            if path is None or not path.exists() or size + len(data) > budget.file_bytes or expired:
                path = folder / f'{int(self.clock()*1000):013d}-{role}-{os.getpid():x}-{instance}-{uuid.uuid4().hex[:8]}.jsonl'
                size = 0
            if len(data) > budget.file_bytes:
                raise QuotaUnavailable('item_limit')
            self._room(category, path, size + len(data))
            if not safe_path(self.data_root, path):
                raise QuotaUnavailable('unsafe')
            with path.open('ab') as output:
                output.write(data)
            return path

    def replace_artifact(self, path, data, *, category='incidents'):
        path = Path(path).absolute()
        allowed = ((path.parent == self.speech_root and SPEECH.fullmatch(path.name)) or
                   (category == 'incidents' and path.parent == self.speech_root.parent and POINTER.fullmatch(path.name)) or
                   (path.parent == self.root / category and MANAGED.fullmatch(path.name)))
        if not allowed or not safe_path(self.data_root, path):
            raise QuotaUnavailable('unsafe')
        with self.locked():
            path.parent.mkdir(parents=True, exist_ok=True)
            self._room(category, path, len(data))
            temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
            try:
                with temporary.open('xb') as output:
                    output.write(data)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)

    def append_artifact(self, path, data, *, limit=512*1024):
        path = Path(path).absolute()
        allowed = ((path.parent == self.speech_root and SPEECH.fullmatch(path.name)) or
                   (path.parent == self.root / 'incidents' and MANAGED.fullmatch(path.name)))
        if not allowed:
            raise QuotaUnavailable('unsafe')
        with self.locked():
            if not safe_path(self.data_root, path):
                raise QuotaUnavailable('unsafe')
            path.parent.mkdir(parents=True, exist_ok=True)
            size = path.stat().st_size if path.exists() else 0
            truncated = size + len(data) > limit
            if truncated:
                tail = b''
                if size and len(data) < limit:
                    with path.open('rb') as stream:
                        stream.seek(max(0, size - limit//2))
                        tail = stream.read(limit//2)
                data = (tail + data)[-limit:]
                size = 0
            self._room('incidents', path, size + len(data))
            with path.open('wb' if truncated else 'ab') as stream:
                stream.write(data)
            return truncated

    def maintain(self):
        """TTL cleanup requires no event writes and is restricted to registered names."""
        with self.locked():
            for category, budget in self.budgets.items():
                for path, _, born in self._files(category):
                    if born < self.clock() - budget.age_seconds:
                        try:
                            path.unlink()
                        except OSError:
                            pass
            # A killed optional dump writer cannot execute its finally block.
            # Only this fixed sensitive temporary namespace is eligible.
            directory = self.root / 'dumps'
            if safe_path(self.data_root, directory) and directory.is_dir():
                with os.scandir(directory) as entries:
                    for index, entry in enumerate(entries):
                        if index >= 2048:
                            break
                        if not re.fullmatch(r'\.capture-[a-f0-9]{32}\.tmp', entry.name):
                            continue
                        path = Path(entry.path)
                        try:
                            if safe_path(self.data_root, path) and entry.is_file(follow_symlinks=False) and entry.stat().st_mtime < self.clock() - 86400:
                                path.unlink()
                        except OSError:
                            pass

    def usage(self, *, read_only=False):
        result = {}
        from contextlib import nullcontext
        with (nullcontext() if read_only else self.locked()):
            for category, budget in self.budgets.items():
                files = self._files(category)
                result[category] = {'bytes': sum(v[1] for v in files), 'files': len(files),
                                    'limit_bytes': budget.bytes, 'retention_seconds': budget.age_seconds}
        return result

    def speech_expired(self, path):
        path = Path(path)
        if not ((path.parent == self.speech_root and SPEECH.fullmatch(path.name)) or
                (path.parent == self.speech_root.parent and POINTER.fullmatch(path.name))):
            return False
        try:
            return safe_path(self.data_root, path) and path.stat().st_mtime < self.clock() - self.budgets['incidents'].age_seconds
        except OSError:
            return False
