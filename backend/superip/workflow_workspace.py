"""Durable batch admission and read-only task cards over existing workflow runs."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import threading
from uuid import uuid4
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field, model_validator
from .creator import RequestId, timestamp
from .ip_profile import StrictInput, encoded
from .workflow_execution import execution_summary, execution_view, manual_selection
from .workflow_execution_config import WorkflowAutomationCreate
from .workflow_schedule import WorkflowStartSchedule, WorkflowStartScheduler, utc
from .workflow_card_preview import preview
from .workflow_project_cards import project_cards
from .task_timing import instant


class WorkflowBatchCreate(StrictInput):
    request_id: RequestId
    parent_batch_id: str | None = Field(default=None, min_length=1, max_length=128)
    name: str = Field(default='', max_length=100)
    items: list[WorkflowAutomationCreate] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def independent(self):
        requests = [item.request_id for item in self.items]
        drafts = [item.draft_id for item in self.items if item.draft_id]
        if len(set(requests)) != len(requests) or len(set(drafts)) != len(drafts):
            raise ValueError('每条内容需要独立的任务编号，请重新核对本批内容')
        if any(item.schedule is None for item in self.items):
            raise ValueError('请为每条内容选择立即或定时开始')
        return self


class ScheduleChange(StrictInput):
    expected_version: int = Field(ge=1)
    schedule: WorkflowStartSchedule


class PendingCancel(StrictInput):
    expected_version: int = Field(ge=1)


class WorkflowSnapshots(StrictInput):
    ids: list[str] = Field(min_length=1, max_length=200)


def card_state(run, db=None, user=None):
    manual = manual_selection(db, user, run) if db is not None and run.get('control_mode') == 'manual' else None
    status = execution_summary(run, manual=manual)['status']
    if status == 'scheduled' and not run.get('_start_plan'):
        return 'running'  # A frozen historical publication is not a new start plan.
    if status in {'queued', 'scheduled', 'running', 'completed', 'cancelled'}:
        return status
    return 'attention'


def creation_order(value, cursor):
    created = instant(value)
    return (created.timestamp() if created else float('-inf'), abs(cursor), cursor)


class WorkflowWorkspace:
    def __init__(self, service):
        self.service, self.error = service, service.error
        self.scheduler = WorkflowStartScheduler(service)
        self._locks_guard = threading.Lock()
        self._batch_locks = {}

    @property
    def store(self):
        return self.service.store

    def initialize(self):
        with self.store.transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS workflow_batches(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))')
            db.execute('CREATE TABLE IF NOT EXISTS workflow_batch_items(batch_id TEXT NOT NULL,user_id TEXT NOT NULL,position INTEGER NOT NULL,request_id TEXT NOT NULL,run_id TEXT,value TEXT NOT NULL,PRIMARY KEY(batch_id,position))')
            db.execute('CREATE INDEX IF NOT EXISTS workflow_batch_items_run ON workflow_batch_items(user_id,run_id)')

    def _lock(self, user, identifier):
        with self._locks_guard:
            return self._batch_locks.setdefault((user, identifier), threading.RLock())

    def create_batch(self, user, body):
        body = body if isinstance(body, WorkflowBatchCreate) else WorkflowBatchCreate.model_validate(body)
        self.service.app.state.production_actions.authorize(user)
        payload = hashlib.sha256(encoded(body.model_dump(exclude={'request_id'}, exclude_none=True)).encode()).hexdigest()
        with self.store.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT id,payload FROM workflow_batches WHERE user_id=? AND request_id=?', (user, body.request_id)).fetchone()
            if old:
                if old['payload'] != payload:
                    raise self.error(409, 'idempotency_conflict', '此批提交已用于其他内容，请先核对原安排')
                identifier = old['id']
            else:
                identifier, stamp = str(uuid4()), timestamp()
                group_id, name = identifier, body.name.strip() or '批量制作'
                if body.parent_batch_id:
                    parent = db.execute('SELECT value FROM workflow_batches WHERE user_id=? AND id=?', (user, body.parent_batch_id)).fetchone()
                    if not parent:
                        raise self.error(404, 'not_found', '找不到原来的批次，请回到原账号核对')
                    parent = json.loads(parent[0])
                    group_id, name = parent.get('group_id', parent['id']), parent['name']
                value = {'id': identifier, 'group_id': group_id, 'name': name, 'created_at': stamp, 'status': 'preparing'}
                db.execute('INSERT INTO workflow_batches VALUES(?,?,?,?,?)', (identifier, user, body.request_id, payload, encoded(value)))
                for position, item in enumerate(body.items):
                    db.execute('INSERT INTO workflow_batch_items VALUES(?,?,?,?,?,?)',
                        (identifier, user, position, item.request_id, None, encoded({'state': 'pending', 'input': item.model_dump()})))
        self._materialize(user, identifier)
        return self.batch(user, identifier)

    def _materialize(self, user, identifier):
        with self._lock(user, identifier):
            rows = self.store.all('SELECT position,value FROM workflow_batch_items WHERE user_id=? AND batch_id=? ORDER BY position', (user, identifier))
            for row in rows:
                item = json.loads(row['value'])
                if item['state'] != 'pending':
                    continue
                body = WorkflowAutomationCreate.model_validate(item['input'])
                try:
                    created = self.service.create(user, body)
                    item.update(state='accepted', run_id=created['id'])
                except Exception as exc:
                    # A saved run may outlive a lost response. Reconcile the exact
                    # original input; never turn a read error into a fresh request.
                    saved = self.store.one('SELECT value FROM production_runs WHERE user_id=? AND request_id=?', (user, body.request_id))
                    run = json.loads(saved['value']) if saved else None
                    same = run and self.service.estimates.normalize({'request_id': body.request_id, **run['configuration']}) == self.service.estimates.normalize(body)
                    if same and getattr(exc, 'code', '') != 'idempotency_conflict':
                        item.update(state='accepted', run_id=run['id'])
                    else:
                        item.update(state='rejected', error={'code': getattr(exc, 'code', 'configuration_required'),
                            'message': getattr(exc, 'message', None) or '本条内容暂未安排，请检查设置后重试。'})
                with self.store.transaction() as db:
                    db.execute('UPDATE workflow_batch_items SET run_id=?,value=? WHERE user_id=? AND batch_id=? AND position=?',
                        (item.get('run_id'), encoded(item), user, identifier, row['position']))
            with self.store.transaction() as db:
                row = db.execute('SELECT value FROM workflow_batches WHERE user_id=? AND id=?', (user, identifier)).fetchone()
                if row:
                    value = json.loads(row['value'])
                    states = [json.loads(r[0])['state'] for r in db.execute('SELECT value FROM workflow_batch_items WHERE user_id=? AND batch_id=?', (user, identifier))]
                    value['status'] = 'arranged' if all(s == 'accepted' for s in states) else 'partial'
                    db.execute('UPDATE workflow_batches SET value=? WHERE user_id=? AND id=?', (encoded(value), user, identifier))

    def recover_pending(self):
        rows = self.store.all("SELECT user_id,id FROM workflow_batches WHERE json_extract(value,'$.status')='preparing' ORDER BY rowid")
        for row in rows:
            self._materialize(row['user_id'], row['id'])

    def batch(self, user, identifier):
        with self.store.transaction() as db:
            row = db.execute('SELECT value FROM workflow_batches WHERE user_id=? AND id=?', (user, identifier)).fetchone()
            if not row:
                raise self.error(404, 'not_found', '找不到这批制作安排')
            value = json.loads(row[0])
            items = []
            for row in db.execute('SELECT position,run_id,value FROM workflow_batch_items WHERE user_id=? AND batch_id=? ORDER BY position', (user, identifier)):
                saved = json.loads(row['value'])
                public = {'position': row['position'], 'state': saved['state'], 'request_id': saved['input']['request_id'], 'error': saved.get('error')}
                if row['run_id']:
                    run = self.service.manager._read(user, row['run_id'], db)
                    public.update(id=run['id'], business_number=run.get('business_number'), status=run['status'], project_id=run['project_id'])
                items.append(public)
            return {'batch': value, 'items': items}

    def projection(self, db, user, run):
        summary = execution_view(db, user, run)
        config = run.get('configuration', {})
        source = config.get('source') or {}
        name = config.get('task_title') or (run.get('creation') or {}).get('title') or source.get('title') or '参考视频制作'
        batch = db.execute('SELECT b.id,b.value FROM workflow_batches b JOIN workflow_batch_items i ON i.batch_id=b.id AND i.user_id=b.user_id WHERE i.user_id=? AND i.run_id=? ORDER BY b.rowid DESC LIMIT 1', (user, run['id'])).fetchone()
        batch_info = json.loads(batch['value']) if batch else {}
        snapshot = run.get('preset_snapshot') or {}
        startable = bool(run.get('_start_plan') and run.get('control_mode', 'automatic') == 'automatic' and not run.get('_schedule_started_at') and run['status'] in {'queued', 'scheduled', 'paused'})
        try:
            picture = preview(self.error, db, user, run)
        except Exception:
            # Preview availability never changes workflow progress or prevents
            # the other tasks from being read. File routes retain full checks.
            picture = {'kind': 'none', 'url': None, 'fallback_url': None, 'fallback_kind': None, 'label': '封面待生成', 'channel': None}
        current = summary['current_stage']
        stages = [p for p in summary['stages'] if p.get('status') not in {'not_applicable', 'not_requested'}]
        completed = len(stages) if summary.get('goal_completed') else sum(p.get('status') in {'succeeded', 'completed', 'published'} for p in stages)
        reason = None if run['status'] in {'queued', 'scheduled'} or summary.get('goal_completed') else (run.get('error') or {}).get('message') or (summary.get('blocking_reason') or {}).get('message')
        phase = next((p for p in stages if p['id'] == current), {})
        stage_label = phase.get('label', '等待开始')
        activity = f'{stage_label}正在排队，等待可用资源' if phase.get('status') == 'queued' else f'正在{stage_label}'
        if summary['status'] == 'scheduled' and not run.get('_start_plan'):
            activity = '历史发布计划等待中，原任务记录保留'
        from .production_presets import preset_video_aspect
        return {'id': run['id'], 'business_number': run.get('business_number'), 'project_id': run['project_id'],
                'version': run['version'], 'control_version': run.get('control_version', 1), 'title': name,
                'batch_id': batch_info.get('group_id', batch['id']) if batch else None, 'batch_name': batch_info.get('name', ''),
                'state': card_state(run, db, user), 'status': summary['status'], 'current_stage': current,
                'stage_label': stage_label, 'activity_text': activity,
                'stages': [{'id':p['id'],'label':p['label'],'status':p['status']} for p in stages], 'completed_stages': completed, 'reason': reason,
                'schedule': deepcopy(config.get('schedule')), 'started_at': run.get('_schedule_started_at'),
                'created_at': run.get('created_at'), 'updated_at': run.get('updated_at'), 'preview': picture,
                'presenter_mode': snapshot.get('options', {}).get('avatar', {}).get('mode', 'presenter'),
                'aspect': preset_video_aspect(snapshot.get('options', {})),
                'source_kind': source.get('kind', 'creation'), 'resume_target': summary['resume_target'],
                'schedule_actions': ['reschedule', 'start_now', 'cancel'] if startable else []}

    def listing(self, user, *, query='', state='all', batch_id='', before=None, limit=36):
        if state not in {'all', 'running', 'pending', 'attention', 'completed', 'cancelled'}:
            raise self.error(400, 'invalid_filter', '任务筛选条件无效')
        if before is not None and (type(before) is not int or before == 0):
            raise self.error(400, 'invalid_cursor', '请重新读取任务列表')
        limit = max(1, min(int(limit), 100))
        with self.store.transaction() as db:
            rows = db.execute('SELECT rowid,value FROM production_runs WHERE user_id=?', (user,)).fetchall()
            # Positive cursors keep the existing run rowids. Projects use negative rowids so
            # both sources share one chronological page without relying on insertion order.
            boundary = None
            if before is not None:
                table = 'production_runs' if before > 0 else 'video_copy_projects'
                anchor = db.execute(f"SELECT json_extract(value,'$.created_at') FROM {table} WHERE user_id=? AND rowid=?",
                                    (user, abs(before))).fetchone()
                if not anchor:
                    raise self.error(400, 'invalid_cursor', '请重新读取任务列表')
                boundary = creation_order(anchor[0], before)
            candidates, counts, batches = [], {k: 0 for k in ['all', 'running', 'pending', 'attention', 'completed', 'cancelled']}, {}
            batch_rows = db.execute('SELECT b.id,b.value,i.run_id FROM workflow_batches b JOIN workflow_batch_items i ON i.batch_id=b.id AND i.user_id=b.user_id WHERE b.user_id=?', (user,)).fetchall()
            batch_by_run = {}
            for row in batch_rows:
                if row['run_id']:
                    info = json.loads(row['value'])
                    batch_by_run[row['run_id']] = {'id': info.get('group_id', row['id']), 'name': info['name']}
            entries = [(row['rowid'], json.loads(row['value'])) for row in rows]
            if not batch_id:
                entries.extend(project_cards(db, user).items())
            needle = query.casefold().strip()
            for cursor, task in entries:
                batch = batch_by_run.get(task['id']) or {}
                if batch:
                    batches[batch['id']] = batch['name']
                config = task.get('configuration') or {}
                title = task['title'] if cursor < 0 else config.get('task_title') or (task.get('creation') or {}).get('title') or (config.get('source') or {}).get('title') or '参考视频制作'
                search = f"{task.get('business_number') or ''} {task['id']} {title} {batch.get('name','')}".casefold()
                if needle not in search or batch_id and batch_id != batch.get('id'):
                    continue
                kind = task['state'] if cursor < 0 else card_state(task, db, user)
                kind = 'pending' if kind in {'queued', 'scheduled'} else kind
                counts['all'] += 1
                counts[kind] += 1
                order = creation_order(task.get('created_at'), cursor)
                if (state == 'all' or state == kind) and (boundary is None or order < boundary):
                    candidates.append((order, cursor, task))
            candidates.sort(key=lambda entry: entry[0], reverse=True)
            page = candidates[:limit]
            return {'items': [task if cursor < 0 else self.projection(db, user, task) for _, cursor, task in page], 'counts': counts,
                    'batches': [{'id': i, 'name': n} for i, n in batches.items()],
                    'next_cursor': page[-1][1] if len(candidates)>limit else None, 'read_at': datetime.now(timezone.utc).isoformat()}

    def snapshots(self, user, ids):
        with self.store.transaction() as db:
            items = []
            project_ids = [identifier.removeprefix('project:') for identifier in ids if identifier.startswith('project:')]
            manual = {card['id']: card for card in project_cards(db, user, project_ids).values()}
            for identifier in dict.fromkeys(ids):
                if identifier.startswith('project:'):
                    if identifier in manual:
                        items.append(manual[identifier])
                    continue
                row = db.execute('SELECT value FROM production_runs WHERE user_id=? AND id=?', (user, identifier)).fetchone()
                if row:
                    items.append(self.projection(db, user, json.loads(row[0])))
            return {'items': items, 'read_at': datetime.now(timezone.utc).isoformat()}

    def change(self, user, identifier, version, schedule=None, cancel=False):
        self.service.app.state.production_actions.authorize(user)
        if schedule and schedule.mode == 'scheduled' and utc(schedule.scheduled_at) <= datetime.now(timezone.utc):
            raise self.error(409, 'schedule_time_passed', '请选择未来的开始时间')
        with self.service.manager.lock, self.store.transaction() as db:
            run = self.service.manager._read(user, identifier, db)
            if run['version'] != version:
                raise self.error(409, 'version_conflict', '任务状态已更新，请刷新后重试')
            if not run.get('_start_plan') or run.get('_schedule_started_at') or run['status'] not in {'queued', 'scheduled', 'paused'}:
                raise self.error(409, 'schedule_already_started', '这条任务已开始或结束，请查看原任务进度')
            if cancel:
                run.update(status='cancelled', paused_reason=None, error=None)
            else:
                run['configuration']['schedule'] = schedule.model_dump()
                run['_session_stamp'] = self.service.app.state.production_actions.session_stamp()
                auth = run['configuration']['authorization']
                auth['expires_at'] = ((utc(schedule.scheduled_at) + timedelta(hours=48)) if schedule.mode == 'scheduled'
                                      else datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
                run.update(status='scheduled' if schedule.mode == 'scheduled' else 'queued', paused_reason=None, error=None)
            self.service.manager._save(db, user, run)
            return {'item': self.projection(db, user, run)}


def workspace_router(service, authenticated, foreground):
    workspace = WorkflowWorkspace(service)
    if getattr(service.app.state, 'store', None) is not None:
        workspace.initialize()
    service.workspace = workspace
    router = APIRouter()

    def user(auth):
        return str(auth['user']['id'])

    @router.get('/workspace')
    def listing(request: Request, query: str = '', state: str = 'all', batch_id: str = '', before: int | None = None, limit: int = 36, auth=Depends(authenticated)):
        foreground(request)
        return workspace.listing(user(auth), query=query, state=state, batch_id=batch_id, before=before, limit=limit)

    @router.post('/workspace/status')
    def snapshots(body: WorkflowSnapshots, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return workspace.snapshots(user(auth), body.ids)

    @router.post('/batches')
    def create(body: WorkflowBatchCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return workspace.create_batch(user(auth), body)

    @router.get('/batches/{identifier}')
    def batch(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return workspace.batch(user(auth), identifier)

    @router.post('/workspace/{identifier}/schedule')
    def schedule(identifier: str, body: ScheduleChange, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return workspace.change(user(auth), identifier, body.expected_version, body.schedule)

    @router.post('/workspace/{identifier}/cancel')
    def cancel(identifier: str, body: PendingCancel, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return workspace.change(user(auth), identifier, body.expected_version, cancel=True)

    return router
