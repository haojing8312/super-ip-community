"""Stream retained technical events under the same schema and owner boundary as the overview."""

import hashlib
import json
import os
from pathlib import Path
import stat

from .context import owner_key
from .events import visible_event, write_health
from .event_schema import clean
from .quota import MANAGED
from .safe_io import safe_path


MAX_RECORD = 4 * 1024**2
MAX_GAP_DETAILS = 256
READ_BLOCK = 1024**2


def _paths(root, category, gap):
    folder = root / 'diagnostics' / category
    paths = []
    if not safe_path(root, folder):
        gap(category, 'unsafe_store')
        return paths
    if folder.is_dir():
        try:
            paths.extend(p for p in folder.iterdir() if MANAGED.fullmatch(p.name) and p.suffix == '.jsonl')
        except OSError:
            gap(category, 'unreadable_store')
    elif folder.exists():
        gap(category, 'unreadable_store')
    for name in (category + '.previous.jsonl', category + '.jsonl'):
        path = root / 'diagnostics' / name
        if path.exists() or path.is_symlink():
            paths.append(path)
    return sorted(paths)


def _discard_record_tail(stream, remaining):
    """Consume one oversized line in bounded chunks, staying inside the snapshot."""
    consumed = 0
    while consumed < remaining:
        block = stream.readline(min(remaining - consumed, READ_BLOCK))
        if not block:
            raise OSError('short event snapshot')
        consumed += len(block)
        if block.endswith(b'\n'):
            break
    return consumed


def _source_records(root, path, expected, task_ids, source, gap):
    name = source['path']
    if not safe_path(root, path):
        gap(name, 'unsafe_path')
        return
    metadata = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(metadata.st_mode):
        gap(name, 'not_regular')
        return
    with path.open('rb') as stream:
        before = os.fstat(stream.fileno())
        if not os.path.samestat(before, metadata) or not safe_path(root, path):
            gap(name, 'changed_during_export')
            return
        source['snapshot_bytes'] = before.st_size
        line = 0
        while source['read_bytes'] < before.st_size:
            remaining = before.st_size - source['read_bytes']
            raw = stream.readline(min(remaining, MAX_RECORD + 1))
            if not raw:
                raise OSError('short event snapshot')
            line += 1
            source['read_bytes'] += len(raw)
            if len(raw) > MAX_RECORD:
                gap(name, 'invalid_record_size', line=line)
                if not raw.endswith(b'\n'):
                    source['read_bytes'] += _discard_record_tail(stream, remaining - len(raw))
                continue
            if not raw.strip():
                continue
            try:
                value = json.loads(raw)
            except (ValueError, RecursionError):
                gap(name, 'unreadable_record', line=line)
                continue
            if not isinstance(value, dict):
                gap(name, 'invalid_record', line=line)
                continue
            if not visible_event(value, expected, task_ids) or (
                task_ids is not None and value.get('owner_key') != expected
            ):
                source['excluded_records'] += 1
                continue
            try:
                # A hash identifying the owner gives access to the record, not
                # permission to export arbitrary legacy fields or raw content.
                projected = clean(value)
                encoded = json.dumps(projected, ensure_ascii=True, separators=(',', ':')).encode() + b'\n'
            except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                gap(name, 'invalid_record_fields', line=line)
                continue
            yield encoded
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or (
            not safe_path(root, path) or not os.path.samestat(before, path.stat(follow_symlinks=False))
        ):
            gap(name, 'changed_during_export')


def _read_source(root, path, expected, task_ids, source, gap):
    try:
        yield from _source_records(root, path, expected, task_ids, source, gap)
    except OSError as error:
        gap(source['path'], 'unreadable', error_type=type(error).__name__)


def write_history(archive, root, owner, *, task_ids=None):
    """Collect persisted, safely projected records from the authorized store."""
    from .events import _SINKS, _SINKS_LOCK

    if not owner:
        raise ValueError('An authenticated member is required')
    root = Path(root).absolute()
    expected = owner_key(owner)
    scope = 'authenticated-owner-retained-store' if task_ids is None else 'authenticated-task-retained-store'
    result = {
        'schema': 1,
        'scope': scope,
        'parts': [],
        'gaps': [],
        'gap_count': 0,
        'deduplicated': False,
        'meaning': 'Retained structured event records at each file snapshot, projected onto the diagnostic schema.',
    }

    def gap(source, reason, **details):
        result['gap_count'] += 1
        if len(result['gaps']) < MAX_GAP_DETAILS:
            result['gaps'].append({'source': source, 'reason': reason, **details})

    with _SINKS_LOCK:
        sinks = [sink for sink in _SINKS if sink.root == root]
    for sink in sinks:
        if not sink.flush(1):
            gap('writer', 'pending_writes')
    for category in ('events', 'debug'):
        part = {'path': 'technical-history/' + category + '.jsonl', 'records': 0, 'bytes': 0, 'sources': []}
        digest = hashlib.sha256()
        with archive.open(part['path'], 'w', force_zip64=True) as target:
            for path in _paths(root, category, gap):
                source = {'path': path.relative_to(root).as_posix(), 'read_bytes': 0, 'exported_records': 0,
                          'exported_bytes': 0, 'excluded_records': 0}
                part['sources'].append(source)
                for encoded in _read_source(root, path, expected, task_ids, source, gap):
                    target.write(encoded)
                    digest.update(encoded)
                    source['exported_records'] += 1
                    source['exported_bytes'] += len(encoded)
                part['records'] += source['exported_records']
                part['bytes'] += source['exported_bytes']
        part['sha256'] = digest.hexdigest()
        result['parts'].append(part)
    result['write_health'] = write_health(root)
    if result['write_health'].get('dropped_count'):
        gap('writer', 'historical_records_dropped')
    result['status'] = 'incomplete' if result['gap_count'] else 'complete'
    return result
