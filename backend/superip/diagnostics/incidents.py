"""Read retained error context with the same member ownership filter as events."""
import os
from pathlib import Path
import time

from .context import owner_key
from .event_schema import clean
from .quota import BUDGETS, MANAGED
from .safe_io import read_json, safe_path


def read_incidents(root, *, owner=None, task_ids=None):
    root = Path(root).absolute()
    directory = root / 'diagnostics/incidents'
    if not safe_path(root, directory):
        return [], True
    if not directory.exists():
        return [], False
    paths = []
    limited = False
    try:
        with os.scandir(directory) as entries:
            for i, item in enumerate(entries):
                if i >= 1024:
                    limited = True; break
                match = MANAGED.fullmatch(item.name)
                if match and item.name.endswith('.json') and int(match['born']) / 1000 >= time.time() - BUDGETS['incidents'].age_seconds:
                    paths.append(Path(item.path))
    except OSError:
        return [], True
    expected = owner_key(owner) if owner is not None else None
    result = []
    for path in sorted(paths, reverse=True):
        value, info = read_json(root, path, 512*1024)
        if not value:
            limited |= info['status'] != 'missing'
            continue
        entry = value.get('event')
        if not isinstance(entry, dict):
            limited = True; continue
        def allowed(row):
            if row.get('visibility') == 'member' or row.get('task_id') or row.get('owner_key'):
                return expected is not None and row.get('owner_key') == expected and (not task_ids or row.get('task_id') in task_ids or row.get('parent_task_id') in task_ids)
            return True
        if not allowed(entry):
            continue
        if len(result) >= 32:
            limited = True
            break
        def project(row):
            out = clean(row)
            out.pop('owner_key', None)
            return out
        preceding = value.get('preceding') if isinstance(value.get('preceding'), list) else []
        result.append({'event': project(entry), 'preceding': [project(row) for row in preceding[-16:] if isinstance(row, dict) and allowed(row)],
                       'repeat_count': value.get('repeat_count') if type(value.get('repeat_count')) is int else 1,
                       'root_cause': 'unknown'})
    return result, limited
