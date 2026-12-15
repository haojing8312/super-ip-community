"""Independent task execution; no account-wide or worker-count concurrency cap."""
from concurrent.futures import Executor, Future
from contextvars import copy_context
import json
import threading
from weakref import WeakSet


def task_key(owner, scope, identifier):
    """An exact task owns its reservation; another task cannot release it."""
    return 'task:' + json.dumps([str(owner), str(scope), str(identifier)], separators=(',', ':'))


class TaskExecutor(Executor):
    """Start each admitted task in its own thread and join owned work on exit.

    Business managers retain idempotency, input ownership and cancellation.
    This executor does not impose a fixed queue size or worker-count limit.
    """
    def __init__(self, *, thread_name_prefix='task'):
        self.prefix = thread_name_prefix
        self.condition = threading.Condition(threading.RLock())
        self.workers = {}
        self._threads = WeakSet()
        self.closing = False
        self.sequence = 0

    def submit(self, fn, /, *args, **kwargs):
        with self.condition:
            if self.closing:
                raise RuntimeError('cannot schedule new futures after shutdown')
            future = Future()
            context = copy_context()
            self.sequence += 1
            def run():
                try:
                    if future.set_running_or_notify_cancel():
                        try:
                            result = context.run(fn, *args, **kwargs)
                        except BaseException as exc:
                            future.set_exception(exc)
                        else:
                            future.set_result(result)
                finally:
                    with self.condition:
                        self.workers.pop(threading.current_thread(), None)
                        self.condition.notify_all()
            worker = threading.Thread(target=run, name=f'{self.prefix}-{self.sequence}')
            self.workers[worker] = future
            self._threads.add(worker)
            try:
                worker.start()
            except BaseException:
                self.workers.pop(worker, None)
                self._threads.discard(worker)
                future.cancel()
                raise
            return future

    def shutdown(self, wait=True, *, cancel_futures=False):
        with self.condition:
            self.closing = True
            if cancel_futures:
                for future in list(self.workers.values()):
                    future.cancel()
            threads = tuple(self._threads)
        if wait:
            current = threading.current_thread()
            for worker in threads:
                if worker is not current:
                    worker.join()
