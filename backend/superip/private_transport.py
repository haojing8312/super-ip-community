"""Keep short storage credentials out of third-party HTTP debug logs."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging

_private = ContextVar("private_storage_http", default=False)


class _PrivateTransportFilter(logging.Filter):
    def filter(self, record):
        if _private.get():
            record.msg = "Private storage HTTP transfer"
            record.args = ()
            record.exc_info = None
            record.stack_info = None
        return True


for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2"):
    logging.getLogger(_name).addFilter(_PrivateTransportFilter())


@contextmanager
def private_transfer():
    token = _private.set(True)
    try:
        yield
    finally:
        _private.reset(token)
