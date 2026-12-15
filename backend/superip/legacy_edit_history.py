"""Read-only access to retired packaging records; no executors or startup work."""
from pathlib import Path
import hashlib
import json

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .local_files import file_route
from .editing_retirement import MESSAGE


class LegacyRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1)
    provider: str | None = None


def create_legacy_edit_history_router(app, authenticated, error):
    router = APIRouter(prefix='/api/ai-edit')

    def exists(table):
        return app.state.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)) is not None

    def read(owner, identifier):
        row = app.state.store.one('SELECT value FROM ai_edit_talkcraft_runs WHERE id=? AND user_id=?',
                        (identifier, owner)) if exists('ai_edit_talkcraft_runs') else None
        if row is None:
            raise error(404, 'not_found', '历史剪辑任务不存在')
        return json.loads(row['value'])

    def public(value):
        result = {k: v for k, v in value.items() if not k.startswith('_') and k not in {'session_stamp', 'token'}}
        if result.get('status') in {'queued', 'running'}:
            result.update(original_status=result['status'], status='interrupted', current_stage='retired')
        return {**result, 'editing_retired': True, 'retirement_message': MESSAGE}

    @router.get('/projects/{project_id}/talkcraft-runs')
    def listing(project_id: str, limit: int = Query(default=20, ge=1, le=100), auth=Depends(authenticated)):
        owner = str(auth['user']['id'])
        if not exists('ai_edit_projects') or not app.state.store.one('SELECT id FROM ai_edit_projects WHERE id=? AND user_id=?', (project_id, owner)):
            raise error(404, 'not_found', '剪辑项目不存在')
        rows = app.state.store.all('SELECT value FROM ai_edit_talkcraft_runs WHERE user_id=? AND project_id=? ORDER BY rowid DESC LIMIT ?',
                         (owner, project_id, limit)) if exists('ai_edit_talkcraft_runs') else []
        return {'items': [public(json.loads(row['value'])) for row in rows]}

    @router.get('/talkcraft-runs/{run_id}')
    def detail(run_id: str, auth=Depends(authenticated)):
        return {'run': public(read(str(auth['user']['id']), run_id))}

    @router.get('/talkcraft-runs/{run_id}/events')
    def events(run_id: str, after: int = Query(default=0, ge=0),
               limit: int = Query(default=100, ge=1, le=200), auth=Depends(authenticated)):
        value = read(str(auth['user']['id']), run_id)
        rows = app.state.store.all('SELECT value FROM ai_edit_talkcraft_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?',
                         (run_id, after, limit + 1)) if exists('ai_edit_talkcraft_events') else []
        items = [json.loads(row['value']) for row in rows[:limit]]
        return {'items': items, 'next_seq': items[-1]['seq'] if items else after,
                'has_more': len(rows) > limit, 'status': public(value)['status']}

    @router.get('/talkcraft-runs/{run_id}/artifacts')
    def artifacts(run_id: str, auth=Depends(authenticated)):
        value = read(str(auth['user']['id']), run_id)
        return {'items': [{k: v for k, v in item.items() if k != 'relative_path'} for item in value.get('artifacts', [])]}

    @file_route(router, app, '/talkcraft-runs/{run_id}/artifacts/{artifact_id}/file')
    def artifact_file(run_id: str, artifact_id: str, auth=Depends(authenticated)):
        value = read(str(auth['user']['id']), run_id)
        item = next((x for x in value.get('artifacts', []) if x['id'] == artifact_id), None)
        root = (Path(app.state.settings.data_dir) / 'media/ai-edit-talkcraft').resolve()
        task = root / run_id
        if item is None or task.parent != root:
            raise error(404, 'not_found', '历史文件不存在')
        path = task / item['relative_path']
        if not path.resolve().is_relative_to(task.resolve()) or not task.resolve().is_relative_to(root):
            raise error(404, 'not_found', '历史文件不可读取')
        if any(p.is_symlink() or getattr(p, 'is_junction', lambda: False)() for p in [path, *path.parents] if p != root and p.is_relative_to(root)):
            raise error(404, 'not_found', '历史文件不可读取')
        if not path.is_file():
            raise error(404, 'not_found', '历史文件不存在')
        with path.open('rb') as handle:
            if hashlib.file_digest(handle, 'sha256').hexdigest() != item['sha256']:
                raise error(409, 'artifact_changed', '历史文件已变化')
        return FileResponse(path, media_type='video/mp4' if item['kind'] in {'preview', 'final'} else 'text/markdown',
                            filename=path.name, content_disposition_type='inline', headers={'Cache-Control': 'private, no-store'})

    @router.post('/projects/{project_id}/talkcraft-runs')
    def retired_create(project_id: str, body: LegacyRequest, auth=Depends(authenticated)):
        owner = str(auth['user']['id'])
        row = app.state.store.one('SELECT value FROM ai_edit_talkcraft_runs WHERE user_id=? AND project_id=? AND request_id=?',
                        (owner, project_id, body.request_id)) if exists('ai_edit_talkcraft_runs') else None
        if row:
            value = json.loads(row['value'])
            if value.get('source_version') != body.expected_version or body.provider not in (None, 'auto', value.get('provider')):
                raise error(409, 'idempotency_conflict', '原请求对应的制作输入不同')
            return {'run': public(value)}
        raise error(410, 'editing_engine_retired', MESSAGE)

    @router.post('/talkcraft-runs/{run_id}/retry')
    @router.post('/talkcraft-runs/{run_id}/cancel')
    def retired_action(run_id: str, auth=Depends(authenticated)):
        read(str(auth['user']['id']), run_id)
        raise error(410, 'editing_engine_retired', MESSAGE)

    return router
