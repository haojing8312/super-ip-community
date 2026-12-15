"""Content-free submission identity and same-source edit lineage."""
import hashlib
import json
import re


def request_hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest() if isinstance(value, str) and value else None


def snapshot(value):
    result = {}
    for key in ('id', 'business_number', 'parent_task_id', 'parent_business_number', 'project_id',
                'source_job_id', 'effect_id', 'status', 'created_at', 'updated_at'):
        item = value.get(key)
        if isinstance(item, str) and re.fullmatch(r'[A-Za-z0-9_.:+-]{1,160}', item):
            result[key] = item
    if type(value.get('effect_version')) is int:
        result['effect_version'] = value['effect_version']
    options = value.get('inputs', {}).get('options', {})
    effects = value.get('effect_ids') or [value.get('effect_id') or options.get('effect_id')]
    result['effect_ids'] = [e for e in effects if isinstance(e, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', e)][:8]
    result['business_request_hash'] = request_hash(value.get('request_id'))
    result['origin'] = 'workflow' if value.get('_workflow_control') else 'batch_child' if value.get('parent_task_id') else 'direct'
    intent = {key: value.get(key) for key in ('project_id', 'source_job_id')}
    intent.update(effect_ids=sorted(result['effect_ids']), instruction=value.get('instruction', options.get('instruction', '')),
                  materials=value.get('materials', options.get('materials')))
    result['input_hash'] = hashlib.sha256(json.dumps(intent, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return result


def lineage(db, table, user, job):
    """Bounded, owner-filtered DB reads only; never invoke a task manager."""
    batch_table = {'production_jobs': 'production_edit_batches', 'ai_edit_effect_jobs': 'ai_edit_effect_batches'}[table]
    selected = snapshot(job)
    rows = db.execute(f"SELECT value FROM {table} WHERE user_id=? AND project_id=? "
                      "AND json_extract(value,'$.source_job_id')=? ORDER BY rowid DESC LIMIT 201",
                      (user, job['project_id'], job.get('source_job_id'))).fetchall()
    matching = []
    for row in rows[:200]:
        value = json.loads(row['value'])
        public = snapshot(value)
        if value.get('kind') == 'edit' and set(public['effect_ids']) & set(selected['effect_ids']):
            matching.append(public)
    result = {'schema': 1, 'selected': selected, 'related_jobs': matching[:20], 'batches': [],
              'status': 'truncated' if len(rows) > 200 or len(matching) > 20 else 'collected',
              'request_hash_meaning': 'SHA256 of business request_id, not the HTTP diagnostic request_id'}
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (batch_table,)).fetchone()
    parents = {item.get('parent_task_id') for item in [selected, *matching[:20]]} - {None}
    for parent in sorted(parents):
        row = db.execute(f'SELECT value FROM {batch_table} WHERE id=? AND user_id=?', (parent, user)).fetchone() if exists else None
        value = json.loads(row['value']) if row else None
        if value and value.get('project_id') == job['project_id'] and value.get('source_job_id') == job.get('source_job_id'):
            result['batches'].append(snapshot(value))
        else:
            result['status'] = 'missing_parent'
    return result


def collection_sources(report):
    submission = report.get('submission')
    if submission and submission.get('status') not in {'collected', 'not_collected'}:
        return [{'source': 'submission_lineage', 'status': submission.get('status'),
                 'required': True, 'task_id': report.get('task', {}).get('id')}]
    return []
