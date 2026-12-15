"""Owner-scoped, source-bound preview projection shared by task and content cards."""
import json


def read(db, table, user, identifier):
    if not identifier or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        return None
    row = db.execute(f'SELECT value FROM {table} WHERE user_id=? AND id=?', (user, identifier)).fetchone()
    return json.loads(row[0]) if row else None


def preview(error, db, user, run):
    from .production import _stale, _workspace
    empty = {'kind': 'none', 'url': None, 'fallback_url': None, 'fallback_kind': None, 'label': '封面待生成', 'channel': None}
    frozen = run.get('preset_snapshot') or {}
    person = frozen.get('asset_refs', {}).get('avatar') if frozen.get('options', {}).get('avatar', {}).get('mode') != 'narration' else None
    avatar = None
    if person:
        for table, prefix in [('media_assets', '/api/media/assets/'), ('production_assets', '/api/production/assets/')]:
            value = read(db, table, user, person.get('id'))
            if value and value.get('kind') in {'avatar', 'avatar_image', 'image'} and value.get('version', 1) == person.get('version', 1):
                avatar = {'kind': 'avatar_video' if value['kind'] == 'avatar' else 'avatar_image',
                          'url': prefix + person['id'] + '/file', 'label': '数字人预览'}
                break
    fallback = {**empty, **(avatar or {})}
    creation = run.get('_creation')
    if not creation:
        return fallback
    workspace = _workspace(db, user, run['project_id'])
    edit_id = workspace.get('selected', {}).get('edit')
    owned_outputs = {s.get('job_id') for s in run.get('steps', []) if s.get('job_id')}
    if not edit_id:
        return fallback
    source = read(db, 'production_jobs', user, edit_id)
    if not source or source.get('project_id') != run['project_id'] or source.get('creation_id') != creation.get('id') or source.get('revision') != creation.get('revision'):
        return fallback
    ancestor, seen = source, set()
    while ancestor and ancestor['id'] not in seen and ancestor['id'] not in owned_outputs:
        seen.add(ancestor['id'])
        ancestor = read(db, 'production_jobs', user, ancestor.get('source_job_id'))
        if ancestor and (ancestor.get('project_id') != run['project_id'] or ancestor.get('creation_id') != creation['id'] or ancestor.get('revision') != creation['revision']):
            ancestor = None
    if not ancestor or ancestor['id'] not in owned_outputs:
        return fallback
    candidates = []
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_title_cover'").fetchone():
        key = f"{creation['id']}:{creation['revision']}"
        row = db.execute('SELECT value FROM production_title_cover WHERE user_id=? AND project_id=? AND source_key=?', (user, run['project_id'], key)).fetchone()
        state = json.loads(row[0]) if row else {}
        for slot, identifier in state.get('selected', {}).items():
            channel = slot.split(':')[0]
            if channel in state.get('channels', []) and isinstance(identifier, str) and identifier:
                candidates.append((channel, identifier, slot))
    candidates.sort(key=lambda pair: (pair[0] != 'douyin', pair[0], pair[1]))
    general = workspace.get('selected', {}).get('cover')
    if general:
        candidates.append((None, general, None))
    for channel, identifier, slot in candidates:
        job = read(db, 'production_jobs', user, identifier)
        if (not job or job.get('status') != 'succeeded' or not job.get('_output_path') or job.get('kind') != 'cover'
                or job.get('project_id') != run['project_id'] or job.get('creation_id') != creation['id']
                or job.get('revision') != creation['revision'] or job.get('source_job_id') != edit_id):
            continue
        if channel and slot not in job.get('_runner_inputs', {}).get('channel_slots', []):
            continue
        try:
            if _stale(db, user, job, error):
                continue
        except Exception:
            continue
        return {'kind': 'channel' if channel else 'cover', 'channel': channel,
                'url': f'/api/production/jobs/{identifier}/file', 'label': '渠道封面' if channel else '成片封面',
                'fallback_url': (avatar or {}).get('url'), 'fallback_kind': (avatar or {}).get('kind')}
    return fallback
