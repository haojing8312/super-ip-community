"""One cancellable GPU execution lane shared by in-process media runners."""
from contextlib import contextmanager
import threading

from .media_runner import MediaFailure

_GPU = threading.Lock()


@contextmanager
def media_execution_slot(stop, on_wait=None):
    notified = False
    while not _GPU.acquire(timeout=.25):
        if stop.is_set():
            raise MediaFailure("cancelled", "等待执行资源时任务已取消")
        if on_wait is not None and not notified:
            on_wait()
            notified = True
    try:
        if stop.is_set():
            raise MediaFailure("cancelled", "任务已取消")
        yield
    finally:
        _GPU.release()
