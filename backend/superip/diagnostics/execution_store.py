"""Shared, quota-managed execution evidence for every AI feature, not a log-name list."""
import json
from pathlib import Path
import time

from .context import current, owner_key
from .event_schema import clean
from .quota import QuotaStore, BUDGETS, MANAGED
from .safe_io import read_json, safe_path


def persist(trace):
    from .events import active_recorder, path_context
    log = trace.log or active_recorder()
    if log is None or not getattr(log, 'root', None):
        return
    root = Path(log.root)
    root = root.parent if root.name == 'diagnostics' else root
    root = root.absolute()
    if trace.directory is None or not trace.directory.is_relative_to(root):
        return
    fields = {**current.get(), **(path_context(trace.directory) if trace.directory else {})}
    if trace.owner is not None:
        fields['owner_key'] = owner_key(trace.owner)
    # No inferred identity: a task invocation without ownership remains local
    # to its task directory and cannot leak into machine-wide exports.
    if not fields.get('owner_key'):
        return
    if trace.store_path is None:
        trace.store_path = root/'diagnostics/evidence'/f'{int(time.time()*1000):013d}-service-{trace.identifier}.json'
    envelope = {'schema': 1, 'context': clean({**fields, 'visibility': 'member'}), 'agent': trace.snapshot()}
    QuotaStore(root).replace_artifact(trace.store_path, json.dumps(envelope, ensure_ascii=False).encode(), category='evidence')


def read_execution_evidence(root, *, owner=None, task_ids=None):
    from .agent_evidence import project_snapshot
    root = Path(root).absolute(); directory = root/'diagnostics/evidence'
    if owner is None:
        return [], {'status': 'not_applicable', 'scope': 'machine'}
    if not safe_path(root, directory):
        return [], {'status': 'unsafe_path'}
    if not directory.is_dir():
        return [], {'status': 'collected', 'records': 0}
    expected = owner_key(owner); rows=[]; failures=0
    try:
        paths = sorted(directory.iterdir(), reverse=True)
    except OSError:
        return [], {'status': 'unreadable'}
    for path in paths[:512]:
        match=MANAGED.fullmatch(path.name)
        if not match or int(match['born'])/1000 < time.time()-BUDGETS['evidence'].age_seconds:
            continue
        value, info=read_json(root,path,1024**2)
        if value is None:
            failures += int(info['status'] != 'missing');continue
        context=value.get('context') if isinstance(value.get('context'),dict) else {}
        if context.get('owner_key') != expected:
            continue
        if task_ids and context.get('task_id') not in task_ids and context.get('parent_task_id') not in task_ids:
            continue
        agent=project_snapshot(value.get('agent'))
        if agent is None:
            failures+=1;continue
        public=clean(context);public.pop('owner_key',None)
        rows.append({'context': public, 'agent': agent})
    # Failures and in-flight invocations win over unrelated successful calls.
    rows.sort(key=lambda row: (row['agent'].get('status')!='succeeded' or bool(row['agent']['counters'].get('tool_errors')),
                               row['agent'].get('started_at','')), reverse=True)
    selected=rows[:128]
    critical_omitted=sum(row['agent'].get('status')!='succeeded' or bool(row['agent']['counters'].get('tool_errors')) for row in rows[128:])
    pending=sum(bool(row['agent'].get('write_pending', row['agent'].get('write_failures',0))) for row in selected)
    return selected, {'status':'unreadable' if failures or pending else 'truncated' if len(rows)>128 or len(paths)>512 else 'collected',
                      'pending_writes':pending,
                      'records':len(rows),'included':len(selected),'read_failures':failures,'critical_omitted':critical_omitted}
