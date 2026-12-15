"""Bounded address evidence: no credentials, query strings or signed CDN paths."""
import hashlib
import re
from urllib.parse import urlsplit

MAX_EVENTS = 60


def address(url):
    result = {'url_sha256': hashlib.sha256(str(url).encode('utf-8', 'replace')).hexdigest()}
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower().rstrip('.')
        if re.fullmatch(r'[a-z0-9.:-]{1,253}', host):
            result['host'] = host
        result['scheme'] = parsed.scheme if parsed.scheme in {'http', 'https'} else 'other'
        result['path_sha256'] = hashlib.sha256(parsed.path.encode('utf-8', 'replace')).hexdigest()
        if parsed.port is not None:
            result['port'] = parsed.port
    except (ValueError, TypeError):
        pass
    return result


def project(row):
    """Revalidate at persistence/export boundaries, including older task records."""
    if not isinstance(row, dict):
        return {}
    out = {}
    labels = {'stage', 'check', 'scheme', 'route', 'error_kind', 'reason', 'error_type', 'provider', 'result'}
    for key in labels:
        value = row.get(key)
        if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_]{1,80}', value):
            out[key] = value
    for key in ('host', 'from_host'):
        value = row.get(key)
        if isinstance(value, str) and re.fullmatch(r'[a-z0-9.:-]{1,253}', value):
            out[key] = value
    for key in ('url_sha256', 'path_sha256', 'from_url_sha256'):
        value = row.get(key)
        if isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value):
            out[key] = value
    for key in ('attempt', 'http_status', 'port', 'os_code', 'winerror', 'elapsed_ms', 'redirect_count'):
        value = row.get(key)
        if type(value) is int and -(2**31) <= value < 2**32:
            out[key] = value
    if type(row.get('retry')) is bool:
        out['retry'] = row['retry']
    return out


def append(trace, row):
    if trace is not None:
        trace.append(project(row))
        del trace[:-MAX_EVENTS]


def exception_details(exc):
    result = {'error_type': type(exc).__name__}
    for key, attr in (('os_code', 'errno'), ('winerror', 'winerror')):
        value = getattr(exc, attr, None)
        if type(value) is int:
            result[key] = value
    return result
