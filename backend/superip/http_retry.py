"""Bounded delay policy for replay-safe reads, never an automatic POST retry."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import random

TRANSIENT_HTTP = frozenset({408, 425, 429, 500, 502, 503, 504})


def read_retry_delay(attempt, retry_after=None, *, maximum=5.0):
    """None means the server asks us to wait beyond this interactive budget."""
    if retry_after:
        try:
            delay = float(retry_after)
        except (ValueError, TypeError):
            try:
                date = parsedate_to_datetime(str(retry_after))
                delay = (date - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                delay = 0.0
        if delay > maximum:
            return None
        if delay > 0:
            return delay
    return min(maximum, .5 * 2 ** attempt + random.uniform(0, .2))
