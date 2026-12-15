"""Service prints become bounded technical projections, never an endless raw file."""
import sys
import threading

from .projection import process_log


class TechnicalStream:
    encoding = 'utf-8'
    errors = 'replace'

    def __init__(self, log, original):
        self.log, self.original = log, original
        self.pending = ''
        self.lock = threading.RLock()
        self.buffer = self

    def write(self, value):
        text = value.decode('utf-8', errors='replace') if isinstance(value, bytes) else str(value)
        try:
            with self.lock:
                self.pending = (self.pending + text)[-16384:]
                while '\n' in self.pending:
                    line, self.pending = self.pending.split('\n', 1)
                    info = process_log(line.encode('utf-8', errors='replace'))
                    if info['exception_types'] or info['signatures'] or info['frames']:
                        self.log.record('service_output', category=(info['signatures'] or ['exception'])[0],
                                        error_type=(info['exception_types'] or [None])[0], severity='error')
                    for frame in info['frames']:
                        self.log.record('exception_frame', component=frame['package']+'.'+frame['module'],
                                        function=frame['function'], line=frame['line'], severity='error')
        except Exception:
            pass
        return len(value)

    def flush(self):
        if self.log._sink is not None:
            self.log._sink.flush(.2)

    def isatty(self):
        return False

    def fileno(self):
        return self.original.fileno()


def install(log):
    if not isinstance(sys.stdout, TechnicalStream):
        sys.stdout = TechnicalStream(log, sys.stdout)
    if not isinstance(sys.stderr, TechnicalStream):
        sys.stderr = TechnicalStream(log, sys.stderr)
