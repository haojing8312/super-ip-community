"""A Windows named mutex works across native, service and offline processes."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path

from .quota import QuotaUnavailable


@contextmanager
def collection_lock(root):
    if os.name != 'nt':
        from .quota import QuotaStore
        # Portable test/CLI path. Separate from quota.lock so event flushing can proceed.
        from .safe_io import safe_path
        import fcntl
        directory = Path(root) / 'diagnostics'
        if not safe_path(Path(root), directory):
            raise QuotaUnavailable('unsafe')
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / 'export.lock').open('a+b') as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise QuotaUnavailable('busy') from None
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    digest = hashlib.sha256(os.path.normcase(str(Path(root).resolve())).encode()).hexdigest()
    handle = kernel.CreateMutexW(None, False, 'Local\\SuperIPDiagnosticsExport-' + digest)
    if not handle:
        raise QuotaUnavailable('mutex')
    acquired = False
    try:
        result = kernel.WaitForSingleObject(handle, 25)
        if result not in (0, 0x80):
            raise QuotaUnavailable('busy')
        acquired = True
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)
