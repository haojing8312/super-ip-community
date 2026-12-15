"""Account-owned defaults and durable, asynchronous entry into the existing workflow."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import threading
import time
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import Field, model_validator

from .creator import RequestId
from .ip_profile import StrictInput, encoded
from .workflow_execution_config import WorkflowAutomationCreate, WorkflowDirection, WorkflowPreset, WorkflowAutomationResume, WorkflowAuthorization, WorkflowSource
from .ai_policies import capture as capture_policy, scope as policy_scope


class ConnectorDefaults(StrictInput):
    expected_version: int = Field(ge=0)
    preset: WorkflowPreset
    effect_id: str = Field(min_length=1, max_length=128)
    editing_instruction: str = Field(default='', max_length=6000)
    direction: WorkflowDirection = Field(default_factory=lambda: WorkflowDirection(length_mode='source', rewrite_mode='preserve'))
    enabled: bool = False
    max_points: str = Field(default='', max_length=40)

    @model_validator(mode='after')
    def bounds(self):
        self.max_points = self.max_points.strip()
        if self.max_points:
            try:
                amount = Decimal(self.max_points)
            except InvalidOperation:
                raise ValueError('请填写有效的单条提交积分上限，或留空不设上限') from None
            if not amount.is_finite() or amount <= 0:
                raise ValueError('请填写大于零的单条提交积分上限，或留空不设上限')
        if self.direction.length_mode == 'legacy':
            raise ValueError('请选择沿用原文长度或自定义长度')
        return self


class ConnectorStart(StrictInput):
    request_id: RequestId
    url: str | None = Field(default=None, min_length=1, max_length=10000)
    text: str | None = Field(default=None, min_length=1, max_length=30000)
    creation_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=1)
    instruction: str = Field(default='', max_length=5000)

    @model_validator(mode='after')
    def one_source(self):
        sources = [s for s in (self.url, self.text, self.creation_id) if s is not None]
        if len(sources) != 1 or not sources[0].strip():
            raise ValueError('请选择一条参考链接、一段文案或一篇已确认稿')
        if (self.creation_id is None) != (self.expected_version is None):
            raise ValueError('引用已确认稿时需要对应的稿件版本')
        if not self.url and self.instruction.strip():
            raise ValueError('改写要求仅用于参考链接，文案直接使用原稿')
        return self

    def workflow_source(self):
        if self.text is not None:
            return WorkflowSource(kind='text', title=self.text.strip().splitlines()[0][:40], body=self.text)
        if self.creation_id is not None:
            return WorkflowSource(kind='creation', creation_id=self.creation_id, expected_version=self.expected_version)
        from .video_providers.douyin import extract_share_url
        return WorkflowSource(kind='url', url=extract_share_url(self.url))


class ConnectorAction(StrictInput):
    expected_version: int = Field(ge=1)


class ConnectorWorkflow:
    def __init__(self, app, error):
        self.app, self.error = app, error
        self.lock = threading.RLock()
        self.locks = {}
        self.task = None
        self.stopping = False
        if hasattr(app.state, 'store'):
            self.initialize()

    def initialize(self):
        with self.store.transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS connector_defaults(owner TEXT PRIMARY KEY,value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS connector_workflows(id TEXT PRIMARY KEY,owner TEXT NOT NULL,request_id TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(owner,request_id))')

    @property
    def store(self):
        return self.app.state.store

    @property
    def service(self):
        return self.app.state.workflow_automation

    def defaults(self, owner):
        row = self.store.one('SELECT value FROM connector_defaults WHERE owner=?', (owner,))
        return json.loads(row["value"]) if row else {'version': 0, 'enabled': False}

    def _guard(self, *key):
        with self.lock:
            return self.locks.setdefault(key, threading.RLock())

    def save_defaults(self, owner, body):
        self.app.state.production_actions.authorize(owner)
        if body.enabled:
            preset = self.service.manager.presets.snapshot(owner, body.preset.id, body.preset.version)
            from .connector_templates import snapshot
            template = snapshot(self.app, owner, body.effect_id, preset, self.error)
        with self._guard('defaults', owner), self.store.transaction() as db:
            previous = self.defaults(owner)
            if body.expected_version != previous['version']:
                raise self.error(409, 'version_conflict', '默认方案已变化，请刷新后再保存')
            value = body.model_dump(exclude={'expected_version'}) | {'version': previous['version'] + 1}
            if body.enabled:
                value['_template_snapshot'] = template
            db.execute('INSERT INTO connector_defaults VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET value=excluded.value', (owner, encoded(value)))
        return value

    def _save(self, owner, value):
        with self.store.transaction() as db:
            db.execute('UPDATE connector_workflows SET value=? WHERE owner=? AND id=?', (encoded(value), owner, value['id']))

    def _read(self, owner, identifier):
        row = self.store.one('SELECT value FROM connector_workflows WHERE owner=? AND id=?', (owner, identifier))
        if not row:
            for item in self.store.all('SELECT value FROM connector_workflows WHERE owner=?', (owner,)):
                value = json.loads(item["value"])
                if value.get('business_number') == identifier:
                    return self._linked(owner, value)
            raise self.error(404, 'not_found', '任务不存在或不属于当前账号')
        return self._linked(owner, json.loads(row["value"]))

    def _linked(self, owner, value):
        # The run and wrapper are written by two services. Recover a lost final
        # wrapper write from the immutable reserved ID, without reauthorizing or
        # submitting again. Reads remain pure projections.
        if not value.get('run_id'):
            row = self.store.one('SELECT id FROM production_runs WHERE user_id=? AND id=? AND request_id=?',
                                 (owner, value['id'], value['request_id']))
            if row:
                value.update(run_id=row['id'], status='started')
        return value

    def public(self, owner, value, *, detail=True):
        result = {key: deepcopy(value.get(key)) for key in ('id', 'business_number', 'version', 'status', 'stage', 'message', 'error', 'created_at')}
        if value.get('run_id'):
            run = self.service.manager.get(owner, value['run_id'])
            result.update(status=run['status'], version=run['version'], run_id=run['id'],
                          stage=run.get('stage'), error=run.get('error'))
            if detail:
                result['execution'] = self.service.manager.execution(owner, run['id'])
            result['message'] = {'completed': '视频、标题和封面已完成。', 'failed': '当前步骤未完成，已有结果保留。',
                                 'paused': '后续制作已暂停。', 'cancelled': '制作已取消，已有结果保留。',
                                 'interrupted': '制作已中断，请查看原任务。'}.get(run['status'], '正在制作，可查看当前步骤。')
        return result

    def get(self, owner, identifier):
        return self.public(owner, self._read(owner, identifier))

    def listing(self, owner, limit):
        rows = self.store.all('SELECT value FROM connector_workflows WHERE owner=? ORDER BY rowid DESC LIMIT ?', (owner, limit))
        return {'items': [self.public(owner, self._linked(owner, json.loads(row["value"])), detail=False) for row in rows]}

    def create(self, owner, body):
        if self.stopping:
            raise self.error(409,'connector_closing','工作台正在关闭，请重新打开后再开始制作')
        self.app.state.production_actions.authorize(owner)
        from .video_providers.douyin import ProviderFailure
        try:
            source = body.workflow_source()
        except ProviderFailure as exc:
            raise self.error(400, exc.code, exc.message) from None
        payload = body.model_dump(exclude={'request_id'}, exclude_none=True)
        if source.kind == 'url':
            payload['url'] = source.url
        with self._guard('defaults', owner), self._guard('request', owner, body.request_id):
            row = self.store.one('SELECT value FROM connector_workflows WHERE owner=? AND request_id=?', (owner, body.request_id))
            if row:
                previous = self._linked(owner, json.loads(row["value"]))
                if previous['input'] != payload:
                    raise self.error(409, 'idempotency_conflict', '此请求编号已用于其他制作内容')
                return self.public(owner, previous)
            defaults = self.defaults(owner)
            if not defaults.get('enabled'):
                raise self.error(409, 'connector_defaults_required', '请先在工作台的AI工具连接设置中保存默认方案并开启自动制作')
            preset = self.service.manager.presets.snapshot(owner, defaults['preset']['id'], defaults['preset']['version'])
            from .connector_templates import snapshot
            template = snapshot(self.app, owner, defaults['effect_id'], preset, self.error)
            if defaults.get('_template_snapshot') and template != defaults['_template_snapshot']:
                raise self.error(409, 'template_changed', '模板版本已变化，请在默认方案中核对后重新保存')
            from .workflow_drafts import reserve
            draft = reserve(self.service, owner, 'connector:' + body.request_id)
            direction = WorkflowDirection(length_mode='source')
            if source.kind == 'url':
                direction_input = deepcopy(defaults['direction'])
                direction_input['instructions'] = '\n'.join(filter(None, [direction_input.get('instructions'), body.instruction]))
                if len(direction_input['instructions']) > 5000:
                    raise self.error(400, 'instruction_too_long', '本次补充要求与默认要求合计过长，请缩短后重试')
                direction = WorkflowDirection.model_validate(direction_input)
            config = WorkflowAutomationCreate(schema_version=2, request_id=body.request_id, draft_id=draft['id'],
                source=source, direction=direction, preset=defaults['preset'], execution='cloud',
                editing={'effect_ids': [defaults['effect_id']], 'primary_effect_id': defaults['effect_id'], 'instruction': defaults['editing_instruction']},
                publishing={'mode': 'generate_only'}, fee_policy='automatic', submission_limit_points=defaults.get('max_points') or None)
            value = {'id': draft['id'], 'business_number': draft.get('business_number'), 'version': 1, 'status': 'preparing',
                     '_ai_policy_snapshot': capture_policy(), '_template_snapshot': template,
                     'created_at': datetime.now(timezone.utc).isoformat(), 'input': payload, 'request_id': body.request_id,
                     'defaults_version': defaults['version'], 'config': config.model_dump(), 'session': self.app.state.production_actions.session_stamp(),
                     'expires_at': (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(),
                     'stage': '正在读取参考内容' if source.kind == 'url' else '正在准备用稿',
                     'message': '正在读取参考内容并准备制作。' if source.kind == 'url' else '正在按默认方案准备制作。', 'error': None}
            with self.store.transaction() as db:
                db.execute('INSERT INTO connector_workflows VALUES(?,?,?,?)', (value['id'], owner, body.request_id, encoded(value)))
            return self.public(owner, value)

    def _authorize_preparation(self, owner, value):
        if self.stopping:
            raise self.error(409, 'connector_closing', '工作台正在关闭，制作准备已暂停，重新打开后可继续')
        self.app.state.production_actions.authorize(owner)
        if value['session'] != self.app.state.production_actions.session_stamp():
            raise self.error(409, 'session_changed', '登录状态已变化，请在原账号中重新确认制作')
        defaults = self.defaults(owner)
        if not defaults.get('enabled') or defaults['version'] != value['defaults_version']:
            raise self.error(409, 'defaults_changed', '默认方案或授权已变化，请重新确认本次制作')
        if datetime.fromisoformat(value['expires_at']) <= datetime.now(timezone.utc):
            raise self.error(409, 'authorization_expired', '本次制作授权已到期，请重新确认')

    def speech_guard(self, owner, identifier, source_sha):
        """Called inside the speech transaction: no network or task lock here."""
        from .media_runner import MediaFailure
        value = self._read(owner, identifier)
        if self.stopping or value['status'] == 'paused':
            return False
        try:
            if value['status'] != 'preparing' or value.get('source_fee', {}).get('source_sha256') != source_sha:
                raise self.error(409, 'connector_scope_changed', '原制作已停止或素材已变化，后续语音提交已停止')
            if value['session'] != self.app.state.production_actions.session_stamp():
                raise self.error(409, 'session_changed', '登录状态已变化，请回到原账号的任务中处理')
            defaults = self.defaults(owner)
            if not defaults.get('enabled') or defaults['version'] != value['defaults_version']:
                raise self.error(409, 'defaults_changed', '默认制作授权已变化，后续语音提交已停止')
            if datetime.fromisoformat(value['expires_at']) <= datetime.now(timezone.utc):
                raise self.error(409, 'authorization_expired', '本次制作授权已到期，请回到原任务处理')
        except Exception as exc:
            raise MediaFailure(getattr(exc, 'code', 'connector_scope_changed'), getattr(exc, 'message', '原制作授权已变化')) from None
        return True

    def advance(self, owner, identifier):
        with self._guard('task', owner, identifier):
            value = self._read(owner, identifier)
            if value.get('run_id'):
                self._save(owner, value)
                return
            if value['status'] != 'preparing':
                return
            with policy_scope(value.get('_ai_policy_snapshot')):
                self._advance(owner, value)

    def _advance(self, owner, value):
        try:
            self._authorize_preparation(owner, value)
            config = WorkflowAutomationCreate.model_validate(value['config'])
            if not value.get('estimate_id'):
                estimate = self.service.estimates.estimate(owner, config)
                value = self._read(owner, value['id'])
                value['estimate_id'] = estimate['estimate_id']
                self._save(owner, value)
            else:
                estimate = self.service.estimates.get(owner, value['estimate_id'])
                value = self._read(owner, value['id'])
            if estimate['status'] == 'blocked':
                issue = (estimate.get('issues') or [{'code': 'preparation_failed', 'message': '制作准备未完成，请查看原因后重试'}])[0]
                raise self.error(409, issue['code'], issue['message'])
            if not estimate.get('ready'):
                if estimate['status'] != 'preparing':
                    raise self.error(409, 'preparation_stopped', '本次制作准备已停止，原记录已保留')
                value['message'] = estimate.get('preparation_message') or '正在准备参考内容。'
                value['stage'] = value['message']
                self._save(owner, value)
                return
            config.estimate_id = value['estimate_id']
            config.authorization = WorkflowAuthorization.model_validate(estimate['authorization'])
            from .connector_speech import settle
            settle(self, owner, value)
            with self._guard('defaults', owner):
                self._authorize_preparation(owner, value)
                run = self.service.create(owner, config)
                value.update(run_id=run['id'], status='started', message='制作已开始，可在工作台查看进度。')
        except Exception as exc:
            value.update(status='paused' if getattr(exc, 'code', None) == 'connector_closing' else 'blocked', version=value['version'] + 1,
                         error={'code': getattr(exc, 'code', 'preparation_failed'),
                                'message': getattr(exc, 'message', '制作准备未完成，请到工作台查看并重试。')})
            value['message'] = value['error']['message']
        self._save(owner, value)

    def action(self, owner, identifier, action, version):
        identifier = self._read(owner, identifier)['id']
        with self._guard('task', owner, identifier):
            self.app.state.production_actions.authorize(owner)
            value = self._read(owner, identifier)
            if value.get('run_id'):
                run = self.service.manager.get(owner, value['run_id'])
                if action == 'resume':
                    plan = self.service.resume_plan(owner, run['id'])
                    needs = plan.get('needs_confirmation') or {}
                    if needs.get('fee') or needs.get('authorization') or needs.get('existing_result'):
                        raise self.error(409, 'confirmation_required', '本次继续需要核对原请求或确认费用，请在工作台处理')
                    # An unknown submission is recovered by its existing request.
                    # Free native edit recovery reuses its frozen project/stages.
                    original = self.service.manager._read(owner, run['id'])
                    free_edit = self.service.can_resume_edit(owner, original)
                    if run['status'] not in {'paused', 'interrupted'} and not (needs.get('recover_original') or free_edit):
                        raise self.error(409, 'confirmation_required', '此步骤需要重新确认，请在工作台查看原任务')
                    with policy_scope(original.get('_ai_policy_snapshot')):
                        self.service.resume(owner, run['id'], WorkflowAutomationResume(expected_version=version, recover_original=bool(needs.get('recover_original'))))
                else:
                    getattr(self.service.manager, action)(owner, run['id'], version)
            else:
                if value['version'] != version:
                    raise self.error(409, 'version_conflict', '任务状态已变化，请刷新后重试')
                if action == 'resume':
                    if value['status'] not in {'paused','blocked'}:
                        raise self.error(409, 'confirmation_required', '请在工作台核对失败原因或重新确认制作')
                    self._authorize_preparation(owner, value)
                    with policy_scope(value.get('_ai_policy_snapshot')):
                        if value.get('source_fee') and value.get('estimate_id'):
                            fee = value['source_fee']
                            with self.service.estimates.lock:
                                estimate = self.service.estimates._read(owner,value['estimate_id'])
                                transcription_id = (estimate.get('preparation') or {}).get('transcription_id')
                                if not transcription_id:
                                    row = self.store.one('SELECT id FROM video_transcription_jobs WHERE user_id=? AND source_id=? AND request_id=?', (owner,fee['source_id'],fee['request_id']))
                                    transcription_id = row['id'] if row else None
                                    if row:estimate.setdefault('preparation',{})['transcription_id']=transcription_id
                                if value.get('error'):
                                    value.setdefault('recovery_history',[]).append({'error':value['error'],'at':datetime.now(timezone.utc).isoformat()})
                                value.update(status='preparing',error=None)
                                self._save(owner,value)
                                try:
                                    if transcription_id:
                                        self.app.state.video_downloads.recover_prepared_transcription(owner,fee['source_id'],transcription_id,fee['request_id'],fee['source_sha256'])
                                except Exception as exc:
                                    value.update(status='blocked',version=value['version']+1,
                                        error={'code':getattr(exc,'code','source_recovery_failed'),'message':getattr(exc,'message','原提取任务暂时无法继续，请稍后重试')})
                                    value['message']=value['error']['message']
                                    self._save(owner,value)
                                    raise
                                estimate.update(status='preparing',ready=False,retry_source=False,issues=[])
                                self.service.estimates._save(owner,estimate)
                        elif value.get('estimate_id') and value['status']=='blocked':
                            self.service.estimates.estimate(owner,WorkflowAutomationCreate.model_validate(value['config']))
                    value.update(status='preparing',error=None)
                else:
                    if value['status'] == 'cancelled':
                        return self.public(owner, value)
                    value['status'] = 'paused' if action == 'pause' else 'cancelled'
                value['version'] += 1
                value['message'] = {'pause': '后续制作已暂停。', 'cancel': '后续制作已取消，已有结果保留。', 'resume': '正在继续准备制作。'}[action]
                self._save(owner, value)
            return self.public(owner, value)

    async def _loop(self):
        running = {}
        polled = {}
        while not self.stopping:
            rows = self.store.all("SELECT owner,id FROM connector_workflows WHERE json_extract(value,'$.status')='preparing'")
            keys = {(row['owner'],row['id']) for row in rows}
            polled = {key:stamp for key,stamp in polled.items() if key in keys}
            rows.sort(key=lambda row:polled.get((row['owner'],row['id']),0))
            for row in rows:
                if self.stopping or len(running) >= 2:
                    break
                key = (row['owner'], row['id'])
                if key not in running:
                    running[key] = asyncio.create_task(asyncio.to_thread(self.advance, *key))
                    polled[key] = time.monotonic()
            if running:
                done, _ = await asyncio.wait(running.values(), timeout=1, return_when=asyncio.FIRST_COMPLETED)
                for key, task in list(running.items()):
                    if task in done:
                        task.result()
                        del running[key]
                await asyncio.sleep(.25)
            else:
                await asyncio.sleep(1)
        if running:
            await asyncio.gather(*running.values())

    async def start(self):
        self.initialize()
        self.app.state.cloud_speech.connector_guard = self.speech_guard
        self.stopping = False
        self.task = asyncio.create_task(self._loop())

    async def shutdown(self):
        self.stopping = True
        if self.task:
            await self.task
        with self.lock:
            for row in self.store.all("SELECT owner,value FROM connector_workflows WHERE json_extract(value,'$.status')='preparing'"):
                value = json.loads(row['value'])
                value.update(status='paused', version=value['version'] + 1, message='制作准备已暂停，重新打开工作台后可继续。')
                self._save(row['owner'], value)


def create_connector_workflow_router(app, authenticated, error):
    router = APIRouter(prefix='/api/connector')
    service = ConnectorWorkflow(app, error)
    app.state.connector_workflow = service

    def user(request: Request, auth):
        if request.headers.get('x-superip-agent'):
            raise error(403, 'agent_scope_denied', '当前制作步骤不能启动或修改其他制作任务')
        return str(auth['user']['id'])

    @router.get('/defaults')
    def defaults(request: Request, auth=Depends(authenticated)):
        owner = user(request, auth)
        value = {key:item for key,item in service.defaults(owner).items() if not key.startswith('_')}
        if value.get('preset'):
            try:
                preset = service.service.manager.presets.get(owner, value['preset']['id'])
                value['summary'] = {'name': preset['name'], 'available': preset['available'],
                    'voice': preset['asset_refs'].get('voice', {}).get('name'),
                    'avatar': preset['asset_refs'].get('avatar', {}).get('name'), 'mode': preset['options']['avatar'].get('mode','presenter'), 'issues': preset.get('issues', [])}
            except Exception:
                value['summary'] = {'available': False, 'message': '原方案已不可用，请重新选择。'}
        return value

    @router.put('/defaults')
    def save_defaults(body: ConnectorDefaults, request: Request, auth=Depends(authenticated)):
        return service.save_defaults(user(request, auth), body)

    @router.post('/workflows')
    def create(body: ConnectorStart, request: Request, auth=Depends(authenticated)):
        return service.create(user(request, auth), body)

    @router.get('/workflows')
    def listing(request: Request, limit: int = 20, auth=Depends(authenticated)):
        return service.listing(user(request, auth), max(1, min(100, limit)))

    @router.get('/workflows/{identifier}')
    def get(identifier: str, request: Request, auth=Depends(authenticated)):
        return service.get(user(request, auth), identifier)

    @router.post('/workflows/{identifier}/{action}')
    def action(identifier: str, action: str, body: ConnectorAction, request: Request, auth=Depends(authenticated)):
        owner = user(request, auth)
        if action not in {'pause', 'resume', 'cancel'}:
            raise error(400, 'invalid_action', '不支持此任务操作')
        return service.action(owner, identifier, action, body.expected_version)

    return router
