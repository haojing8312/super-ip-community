"""Content-free lifecycle events for existing execution paths."""
import time
import uuid

from .context import current
from .events import emit, path_context


class ProcessEvents:
    def __init__(self, directory, component='media', log=None, **fields):
        self.log = log
        self.fields = {**current.get(), **path_context(directory), 'component': component,
                       'execution_id': uuid.uuid4().hex, 'span_id': uuid.uuid4().hex[:16], **fields}
        self.started = time.monotonic()

    def record(self, event, **fields):
        try:
            if self.log is not None:
                self.log.record(event, **{**self.fields, **fields})
            else:
                emit(event, **{**self.fields, **fields})
        except Exception:
            pass

    def start(self, pid=None):
        self.record('process_started', pid=pid)

    def finish(self, *, status, exit_code=None, code=None, error_type=None, details=None):
        self.record('process_finished', status=status, exit_code=exit_code, code=code, error_type=error_type,
                    failure=details,
                    duration_ms=round((time.monotonic() - self.started) * 1000),
                    severity='error' if status == 'failed' else 'info')
