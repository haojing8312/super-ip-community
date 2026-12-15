"""Transaction-local protection against overlapping native edit submissions."""
import json

ACTIVE = {'queued', 'running', 'submitting', 'reconciliation_required'}


def require_new_batch(db, table, user, batch, error):
    """Caller holds BEGIN IMMEDIATE; never render, recover or mutate old jobs."""
    job_table = {'production_edit_batches': 'production_jobs',
                 'ai_edit_effect_batches': 'ai_edit_effect_jobs'}[table]
    effects = set(batch['effect_ids'])
    def conflict(message, job=None, parent=None):
        exc = error(409, 'edit_already_active', message)
        exc.active_edit_job_id = (job or {}).get('id')
        exc.active_edit_batch_id = (job or {}).get('parent_task_id') or parent
        raise exc
    jobs = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (job_table,)).fetchone():
        for row in db.execute(f'SELECT value FROM {job_table} WHERE user_id=? AND project_id=?',
                              (user, batch['project_id'])):
            job = json.loads(row['value'])
            if job.get('source_job_id') != batch['source_job_id']:
                continue
            if table == 'ai_edit_effect_batches' and job.get('source_guard') != batch.get('_source_guard'):
                continue
            jobs[job.get('request_id')] = job
            effect = job.get('effect_id') or job.get('inputs', {}).get('options', {}).get('effect_id')
            if job.get('kind') == 'edit' and effect in effects and job.get('status') in ACTIVE:
                conflict('所选效果已有剪辑正在处理，请在“我的版本”查看进度，完成或停止后再开始。', job)
    for row in db.execute(f'SELECT value FROM {table} WHERE user_id=? AND project_id=?',
                          (user, batch['project_id'])):
        previous = json.loads(row['value'])
        if previous.get('source_job_id') != batch['source_job_id']:
            continue
        if table == 'ai_edit_effect_batches' and previous.get('_source_guard') != batch.get('_source_guard'):
            continue
        if previous.get('_submission_status') == 'cancelled':
            continue
        for child in previous.get('children', []):
            if child.get('effect_id') not in effects or child.get('error'):
                continue
            # A committed child is authoritative even if its parent lost the ack.
            # Missing/unconfirmed children reserve the effect across restarts.
            if child.get('request_id') not in jobs:
                conflict('所选效果已有提交待确认，请在“我的版本”查看或继续原任务，避免重复剪辑。', parent=previous['id'])
