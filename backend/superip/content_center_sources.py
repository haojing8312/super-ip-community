"""Read owned, already completed production and AI editing metadata snapshots."""
import hashlib
import json
from pathlib import Path

from .ip_profile import encoded


def collect_metadata(store, user, data_dir):
    candidates, issues = [], []
    data_dir = Path(data_dir).resolve()
    with store.transaction() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        jobs = {row['id']: row for row in db.execute('SELECT id,status,value FROM production_jobs WHERE user_id=?', (user,))}
        for row in db.execute('SELECT project_id,value FROM production_workspaces WHERE user_id=?', (user,)):
            workspace = json.loads(row['value'])
            selected = workspace.get('selected') or {}
            edit_row = jobs.get(selected.get('edit'))
            if not edit_row:
                continue
            edit = json.loads(edit_row['value'])
            if edit_row['status'] != 'succeeded' or edit.get('status') != 'succeeded' or edit.get('kind') != 'edit' or edit.get('project_id') != row['project_id']:
                continue
            media_id = (edit.get('output') or {}).get('media_job_id')
            metadata = workspace.get('metadata') or {}
            expected = {'creation_id': edit.get('creation_id'), 'revision': edit.get('revision')}
            if workspace.get('metadata_source') != expected or not metadata.get('title'):
                if any(metadata.get(key) for key in ('title', 'description', 'tags')):
                    issues.append({'source': 'production', 'source_id': row['project_id'], 'media_job_id': media_id,
                                   'code': 'metadata_stale', 'message': '制作发布文案与选中成片稿件版本不一致，未覆盖内容档案'})
                continue
            refs = [('production_workspaces', {'project_id': row['project_id']}, row['value']),
                    ('production_jobs', {'id': edit['id']}, edit_row['value'])]
            cover_row = jobs.get(selected.get('cover'))
            cover = json.loads(cover_row['value']) if cover_row else None
            valid_cover = bool(cover_row and cover_row['status'] == 'succeeded' and cover.get('status') == 'succeeded'
                and cover.get('kind') == 'cover' and cover.get('project_id') == row['project_id']
                and cover.get('source_job_id') == edit['id'] and cover.get('creation_id') == edit.get('creation_id')
                and cover.get('revision') == edit.get('revision'))
            if cover_row:
                refs.append(('production_jobs', {'id': cover['id']}, cover_row['value']))
            if cover_row and not valid_cover:
                issues.append({'source': 'production', 'source_id': row['project_id'], 'media_job_id': media_id,
                               'code': 'cover_stale', 'message': '制作封面未成功完成或与选中成片版本不一致，未收录该封面'})
            candidates.append({'kind': 'production', 'source_id': row['project_id'], 'media_job_id': media_id,
                'metadata': {'title': metadata['title'], 'body': metadata.get('description', ''), 'tags': metadata.get('tags') or []},
                'updated_at': workspace.get('updated_at') or edit.get('updated_at', ''),
                'cover_path': cover.get('_output_path') if valid_cover else None,
                'cover_root': data_dir / 'production' / cover['id'] if valid_cover else None,
                'cover_sha256': (cover.get('output') or {}).get('sha256') if valid_cover else None,
                'source_key': 'production:' + row['project_id'] + ':' + hashlib.sha256(encoded([workspace, edit, cover if valid_cover else None]).encode()).hexdigest(),
                'refs': refs})
        if 'ai_edit_publish_packs_v2' in tables:
            for row in db.execute('SELECT id,project_id,source_version,media_job_id,value FROM ai_edit_publish_packs_v2 WHERE user_id=?', (user,)):
                pack = json.loads(row['value'])
                project_row = db.execute('SELECT value FROM ai_edit_projects WHERE id=? AND user_id=?', (row['project_id'], user)).fetchone() if 'ai_edit_projects' in tables else None
                project = json.loads(project_row['value']) if project_row else None
                if not project or not any(v.get('number') == row['source_version'] and v.get('media_job_id') == row['media_job_id'] for v in project.get('versions', [])):
                    issues.append({'source': 'ai_edit', 'source_id': row['id'], 'media_job_id': row['media_job_id'],
                                   'code': 'pack_source_unavailable', 'message': '剪辑发布素材的对应项目版本不可用，未覆盖内容档案'})
                    continue
                candidates.append({'kind': 'ai_edit', 'source_id': row['id'], 'media_job_id': row['media_job_id'],
                    'metadata': {'title': pack.get('title') or '剪辑发布素材', 'body': pack.get('description', ''), 'tags': pack.get('tags') or []},
                    'platform': pack.get('platform'), 'updated_at': pack.get('updated_at', ''),
                    'cover_path': pack.get('cover_path'), 'cover_root': data_dir / 'ai-edit-covers' / row['id'],
                    'cover_sha256': pack.get('cover_sha256'),
                    'source_key': 'ai-edit-pack:' + row['id'] + ':' + str(pack.get('version', 0)),
                    'refs': [('ai_edit_publish_packs_v2', {'id': row['id']}, row['value']), ('ai_edit_projects', {'id': row['project_id']}, project_row['value'])]})
    return sorted(candidates, key=lambda candidate: candidate['updated_at']), issues


def source_matches(db, user, refs):
    for table, keys, value in refs:
        # Table/key identifiers are hardcoded above, never user-controlled.
        clause = ' AND '.join(key + '=?' for key in keys)
        row = db.execute(f'SELECT value FROM {table} WHERE user_id=? AND {clause}', (user, *keys.values())).fetchone()
        if not row or row['value'] != value:
            return False
    return True
