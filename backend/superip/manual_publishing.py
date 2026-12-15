"""Owned local publication plans and human receipts. Never calls a platform API."""
from copy import deepcopy
from collections import Counter
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit
import hashlib
import json
import re
import shutil
import threading

from .publishing import PublishingError, now, file_hash, _cover_bytes
from .browser_publish_platforms import BrowserPublishError
from .manual_publishing_models import ManualAccountInput
from .manual_publishing_models import NAMES, ENTRIES, ManualPlanInput, ManualAction
from .manual_platform_copy import EDITABLE_STATES, TAG_LIMITS, copy_guidance, inline_topics, prepare_copy, resolve_titles
from .publishing_rules import canonical


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def request_payload(body):
    # Preserve idempotency of clients whose saved requests predate tags.
    payload = body.model_dump()
    if payload.get('tags') is None: payload.pop('tags', None)
    for key in ('organize_copy', 'copy_source', 'organized_copy', 'empty_title_fields'):
        if not payload.get(key):
            payload.pop(key, None)
    for target in payload.get('targets', []):
        if target.get('tags') is None: target.pop('tags', None)
        if not target.get('covers'): target.pop('covers', None)
    if payload.get('organize_copy'):
        # Omission and an explicit empty short title differ only in the new mode.
        for target, requested in zip(payload['targets'], body.targets):
            if 'short_title' not in requested.model_fields_set:
                target.pop('short_title', None)
    return payload


def saved_tags(target):
    if 'tags' in target and target['tags'] is not None: return target['tags']
    return list(dict.fromkeys(tag.rstrip('，,。；;') for tag in re.findall(r'[#＃]([^\s#＃]+)', target.get('body', '')) if tag.rstrip('，,。；;')))


def fail(code, message, status=409):
    return PublishingError(code, message, status)


class ManualPublishing:
    def __init__(self, publishing, browser, *, preparation=None):
        self.legacy, self.browser = publishing, browser
        self.store = publishing.store
        self.preparation = preparation
        self.root = (publishing.root / 'manual').resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with self.store.transaction() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS manual_publish_plans (
                    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, value TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS manual_plans_owner ON manual_publish_plans(owner_id);
                CREATE TABLE IF NOT EXISTS manual_publish_events (
                    id INTEGER PRIMARY KEY, owner_id TEXT NOT NULL, plan_id TEXT NOT NULL,
                    target_id TEXT, kind TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS manual_publish_requests (
                    owner_id TEXT NOT NULL, request_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
                    result TEXT NOT NULL, PRIMARY KEY(owner_id,request_id));
                CREATE TABLE IF NOT EXISTS manual_browser_accounts (
                    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, platform TEXT NOT NULL,
                    profile_id TEXT NOT NULL UNIQUE, label TEXT NOT NULL);
            ''')
        publishing.manual_service = self

    def legacy_records(self, owner, batch_id):
        records = {}
        for row in self.store.all("SELECT value FROM manual_publish_plans WHERE owner_id=? AND json_extract(value,'$.legacy_batch_id')=?", (str(owner),batch_id)):
            plan = json.loads(row['value'])
            target = plan['targets'][0]
            records[plan['legacy_target_id']] = {'plan_id':plan['id'], 'state':target['state'], 'confirmed_at':target.get('confirmed_at')}
        return records

    def auth(self, owner):
        self.legacy._auth(str(owner))

    def _old_request(self, db, owner, request, payload):
        digest = hashlib.sha256(encoded(payload).encode()).hexdigest()
        row = db.execute('SELECT payload_hash,result FROM manual_publish_requests WHERE owner_id=? AND request_id=?',
                         (str(owner), request)).fetchone()
        if row and row['payload_hash'] != digest:
            raise fail('idempotency_conflict', '该操作编号已用于其他内容，请刷新后继续')
        return (json.loads(row['result']) if row else None), digest

    def _request(self, db, owner, request, digest, result):
        db.execute('INSERT INTO manual_publish_requests VALUES(?,?,?,?)', (str(owner), request, digest, encoded(result)))

    def _read(self, db, owner, plan):
        row = db.execute('SELECT value FROM manual_publish_plans WHERE id=? AND owner_id=?', (plan, str(owner))).fetchone()
        if not row: raise fail('plan_not_found', '发布清单不存在或不属于当前账号', 404)
        return json.loads(row['value'])

    def _save(self, db, owner, plan):
        plan['status'] = 'completed' if all(t['state'] in {'confirmed_by_user', 'skipped_by_user'} for t in plan['targets']) else 'needs_user_action'
        plan['updated_at'] = now()
        db.execute('INSERT INTO manual_publish_plans VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value',
                   (plan['id'], str(owner), encoded(plan)))

    def _event(self, db, owner, plan, target, kind, payload):
        db.execute('INSERT INTO manual_publish_events(owner_id,plan_id,target_id,kind,payload,created_at) VALUES(?,?,?,?,?,?)',
                   (str(owner), plan, target, kind, encoded(payload), now()))

    def _public(self, value, owner, *, include_copy_guidance=True):
        result = deepcopy(value)
        for key in ('video_path', 'cover_path', 'video_sha256', 'cover_sha256'):
            result.pop(key, None)
        result['mode'] = 'manual_official_v1'
        states = [t['state'] for t in result['targets']]
        result['state'] = ('complete' if all(s == 'confirmed_by_user' for s in states) else
                           'resolved' if all(s in {'confirmed_by_user', 'skipped_by_user'} for s in states) else 'ready')
        result['counts'] = {s: states.count(s) for s in set(states)}
        for target in result['targets']:
            target.pop('cover_path', None); target.pop('cover_sha256', None)
            for cover in target.get('covers', []):
                cover['file_name'] = Path(cover['path']).name
                cover.pop('path', None); cover.pop('sha256', None)
            target['official_url'] = ENTRIES[target['platform']]
            target['surface'] = self.browser.sessions.surfaces.for_target(owner, result['id'], target['id'])
            target['platform_verification'] = 'unverified'
            target.pop('explicit_empty_copy', None)
            target['tags'] = saved_tags(target)
            prepared = target.pop('organized_copy', False)
            if include_copy_guidance:
                target['copy_guidance'] = copy_guidance(target['platform'], target, prepared=prepared)
        return result

    def get(self, owner, identifier):
        self.auth(owner)
        with self.store.transaction() as db:
            value = self._read(db, owner, identifier)
            value['events'] = [dict(r) for r in db.execute(
                'SELECT target_id,kind,payload,created_at FROM manual_publish_events WHERE owner_id=? AND plan_id=? ORDER BY id DESC LIMIT 100',
                (str(owner), identifier))]
            for event in value['events']: event['payload'] = json.loads(event['payload'])
        return self._public(value, owner)

    def listing(self, owner, limit=50, offset=0):
        self.auth(owner)
        if not 1 <= limit <= 100 or offset < 0: raise fail('invalid_page', '清单分页参数无效', 400)
        values = [json.loads(r['value']) for r in self.store.all(
            'SELECT value FROM manual_publish_plans WHERE owner_id=? ORDER BY rowid DESC LIMIT ? OFFSET ?', (str(owner),limit,offset))]
        total = self.store.one('SELECT count(*) AS n FROM manual_publish_plans WHERE owner_id=?',(str(owner),))['n']
        return {'items': [self._public(v, owner, include_copy_guidance=False) for v in values], 'total':total}

    def accounts(self, owner):
        self.auth(owner)
        rows = self.store.all('SELECT * FROM manual_browser_accounts WHERE owner_id=? ORDER BY rowid', (str(owner),))
        items = [dict(id=r['id'], platform=r['platform'], profile_id=r['profile_id'], nickname=r['label'],
                      identity_source='user_named') for r in rows]
        for item in self.legacy.browser_accounts.accounts(str(owner)):
            if item['platform'] in NAMES:
                items.append({k: item.get(k) for k in ('id', 'platform', 'nickname', 'avatar', 'group')}
                             | {'identity_source': 'historical_binding'})
        for item in items: item['official_url'] = ENTRIES[item['platform']]
        return {'items': items, 'platforms': [{'id': k, 'name': v} for k, v in NAMES.items()],
                'browser_available': self.browser.available()}

    def create_account(self, owner, body):
        self.auth(owner)
        payload = {'kind': 'account', **request_payload(body)}
        with self.lock, self.legacy.session_lock, self.store.transaction() as db:
            self.auth(owner)
            old, digest = self._old_request(db, owner, body.request_id, payload)
            if old: return old
            if not body.label.strip(): raise fail('invalid_account_name', '请填写用于识别这个账号的名称')
            # Profiles use their existing ownership schema, without inventing a platform UID.
            profile = self.browser.sessions.profiles._new(db, owner, body.platform)
            item = dict(id='manual-account:' + str(uuid4()), platform=body.platform, profile_id=profile['id'],
                        nickname=body.label.strip(), identity_source='user_named')
            db.execute('INSERT INTO manual_browser_accounts VALUES(?,?,?,?,?)',
                       (item['id'], str(owner), body.platform, profile['id'], item['nickname']))
            self._request(db, owner, body.request_id, digest, item)
        return item

    def account(self, owner, identifier, platform):
        if identifier.startswith('manual-account:'):
            row = self.store.one('SELECT * FROM manual_browser_accounts WHERE id=? AND owner_id=?', (identifier, str(owner)))
            if not row or row['platform'] != platform: raise fail('account_mismatch', '请选择当前账号所属的平台资料')
            profile = self.browser.sessions.profiles.get(owner, row['profile_id'])
            return profile, row['label'], 'user_named'
        row = self.legacy.browser_accounts._row(str(owner), identifier)
        if row['platform'] != platform: raise fail('account_mismatch', '目标平台和账号不一致')
        return (self.browser.sessions.profiles.for_account(owner, identifier),
                json.loads(row['value']).get('nickname') or identifier, 'historical_binding')

    def open_account(self, owner, identifier):
        item = next((a for a in self.accounts(owner)['items'] if a['id'] == identifier), None)
        if not item: raise fail('account_not_found', '平台资料不存在', 404)
        profile, name, _ = self.account(owner, identifier, item['platform'])
        return self.browser.sessions.surfaces.open(owner, profile, 'account:'+identifier, identifier, 1,
                    ENTRIES[item['platform']], NAMES[item['platform']]+' · '+name, account_id=identifier)

    def _workflow(self, db, owner, body):
        if not body.workflow_run_id: return None
        from .production import _read, _workspace, _stale
        error = lambda status, code, message: fail(code, message, status)
        run = _read(db, 'production_runs', body.workflow_run_id, str(owner), error)
        workspace = _workspace(db, str(owner), run['project_id'])
        job = _read(db, 'production_jobs', workspace['selected'].get('edit') or '', str(owner), error)
        if (job['status'] != 'succeeded' or _stale(db, str(owner), job, error)
                or job.get('output', {}).get('media_job_id') != body.media_job_id):
            raise fail('publication_source_changed', '原任务成片已变化，请重新选择')
        from .workflow_execution_publish import workflow_source_fingerprint
        return workflow_source_fingerprint(db, str(owner), run)

    def _cover(self, folder, data, prefix):
        if not data: return None, None
        raw, mime = _cover_bytes(data)
        # _cover_bytes validates actual bytes, not just the data URL header.
        path = folder / (prefix + ('.png' if mime == 'image/png' else '.jpg'))
        path.write_bytes(raw)
        return str(path), file_hash(path)

    def create(self, owner, body):
        if not isinstance(body, ManualPlanInput): body = ManualPlanInput.model_validate(body)
        self.auth(owner)
        payload = {'kind': 'plan', **request_payload(body)}
        with self.lock:
            with self.store.transaction() as db:
                old, digest = self._old_request(db, owner, body.request_id, payload)
                if old: return self.get(owner, old['id'])
                fingerprint = self._workflow(db, owner, body)
            if len({t.account_id for t in body.targets}) != len(body.targets):
                raise fail('duplicate_target', '同一账号在本次清单中只能出现一次')
            if sum(len(t.cover_data_url or '') + sum(len(c.data_url) for c in t.covers) for t in body.targets) + len(body.cover_data_url or '') > 70_000_000:
                raise fail('cover_batch_limit', '本次封面合计过大，请减少或压缩图片')
            accounts = [self.account(owner, t.account_id, t.platform) for t in body.targets]
            identifier = 'manual-' + str(uuid4())
            folder = self.root / identifier
            folder.mkdir()
            saved = False
            try:
                # Reuse local ownership, full decode and frozen-copy validation only.
                video, sha, metadata, size, _ = self.legacy._verify_media(str(owner), body.media_job_id, folder, 1)
                sources = folder / '原始封面'
                sources.mkdir()
                cover, cover_sha = self._cover(sources, body.cover_data_url, '通用原图')
                value = dict(id=identifier, revision=1, snapshot_id=str(uuid4()), media_job_id=body.media_job_id,
                             title=body.title, body=body.body, tags=body.tags, created_at=now(), updated_at=now(),
                             video_path=str(video), video_sha256=sha, video_size=size, video_metadata=metadata,
                             cover_path=cover, cover_sha256=cover_sha, workflow_run_id=body.workflow_run_id,
                             workflow_source_fingerprint=fingerprint,
                             preview_url=f'/api/manual-publishing/plans/{identifier}/video', targets=[])
                platform_counts = Counter(t.platform for t in body.targets)
                platform_indices = Counter()
                for requested, (profile, name, origin) in zip(body.targets, accounts):
                    tid = str(uuid4())
                    platform_indices[requested.platform] += 1
                    account_index = platform_indices[requested.platform]
                    prefix = f'{NAMES[requested.platform]}_账号{account_index:02d}_原图'
                    path, cover_hash = self._cover(sources, requested.cover_data_url, prefix) if requested.cover_data_url else (cover, cover_sha)
                    from .manual_cover_assets import freeze_covers, account_directory
                    from .cover_platforms import RULES_VERSION
                    account_folder = account_directory(account_index, name) if platform_counts[requested.platform] > 1 else None
                    covers = freeze_covers(folder, tid, requested.platform, metadata, requested.covers, path, account_folder=account_folder)
                    for image in covers:
                        from urllib.parse import quote
                        image['file_url'] = f'/api/manual-publishing/plans/{identifier}/targets/{tid}/covers/' + quote(image['key'], safe=':')
                    if covers:
                        path, cover_hash = covers[0]['path'], covers[0]['sha256']
                    value['targets'].append(dict(id=tid, platform=requested.platform, platform_name=NAMES[requested.platform],
                        account_id=requested.account_id, profile_id=profile['id'], account_name=name,
                        identity_source=origin, state='pending', title=requested.title if requested.title is not None else body.title,
                        body=requested.body if requested.body is not None else body.body, short_title=requested.short_title,
                        tags=requested.tags if requested.tags is not None else body.tags,
                        revision=1, snapshot_id=str(uuid4()), work_link='', cover_path=path, cover_sha256=cover_hash,
                        covers=covers, cover_rules_version=RULES_VERSION,
                        cover_url=f'/api/manual-publishing/plans/{identifier}/targets/{tid}/cover' if path else None))
                self.auth(owner)
                with self.legacy.session_lock, self.store.transaction() as db:
                    self.auth(owner)
                    if self._workflow(db, owner, body) != fingerprint:
                        raise fail('publication_source_changed', '准备期间原任务素材已变化，请重新准备')
                    candidates = (resolve_titles(db, str(owner), body.copy_source, body.media_job_id, sha,
                                                body.title, body.body, self.preparation)
                                  if body.organize_copy else {})
                    for requested, target in zip(body.targets, value['targets']):
                        explicit = {key for key in ('title', 'body', 'tags') if getattr(requested, key) is not None}
                        if 'short_title' in requested.model_fields_set:
                            explicit.add('short_title')
                        if empty := sorted(key for key in explicit if not target[key]):
                            target['explicit_empty_copy'] = empty
                        if body.organize_copy and canonical(target['platform']) in TAG_LIMITS:
                            source_copy = {key: target[key] for key in ('title', 'body', 'short_title', 'tags')}
                            target.update(prepare_copy(target['platform'], source_copy, explicit=explicit,
                                          candidates={} if explicit & {'title', 'body'} else candidates), organized_copy=True)
                    self._save(db, owner, value)
                    self._event(db, owner, identifier, None, 'created', {'mode': 'manual_official_v1'})
                    self._request(db, owner, body.request_id, digest, {'id': identifier})
                saved = True
            finally:
                if not saved and folder.resolve().parent == self.root: shutil.rmtree(folder)
        return self.get(owner, identifier)

    def _target(self, value, identifier):
        target = next((t for t in value['targets'] if t['id'] == identifier), None)
        if target is None: raise fail('target_not_found', '目标账号不存在', 404)
        return target

    def _version(self, target, body):
        if target['revision'] != body.expected_revision or target['snapshot_id'] != body.snapshot_id:
            raise fail('version_conflict', '本条清单已变化，请刷新后重新确认')

    def _explicit_empty(self, db, owner, plan, target):
        if 'explicit_empty_copy' in target:
            return set(target['explicit_empty_copy'])
        empty = {'title'} if plan['title'] and not target['title'] else set()
        # Older desktop edits always submitted a short-title field.
        if not target.get('short_title') and db.execute(
                "SELECT 1 FROM manual_publish_events WHERE owner_id=? AND plan_id=? AND target_id=? AND kind='edit' LIMIT 1",
                (str(owner), plan['id'], target['id'])).fetchone():
            empty.add('short_title')
        return empty

    def preview_copy(self, owner, plan_id, target_id, body):
        self.auth(owner)
        with self.store.transaction() as db:
            plan = self._read(db, owner, plan_id)
            target = self._target(plan, target_id)
            self._version(target, body)
            if target['state'] not in EDITABLE_STATES:
                raise fail('copy_locked', '这条发布记录已登记或跳过，文案已保留')
            copy = {key: target.get(key, '') for key in ('title', 'body', 'short_title')}
            copy['tags'] = inline_topics(copy['body']) if body.organize and target.get('tags') is None else saved_tags(target)
            empty = self._explicit_empty(db, owner, plan, target)
            for key in copy:
                supplied = getattr(body, key)
                if supplied is not None:
                    if copy[key] != supplied:
                        empty.discard(key)
                        if not supplied:
                            empty.add(key)
                    copy[key] = supplied
            empty.update(key for key in body.empty_title_fields if not copy[key])
            if body.organize:
                copy = prepare_copy(target['platform'], copy, explicit=empty)
            return {**copy, 'copy_guidance': copy_guidance(target['platform'], copy)}

    def mutate(self, owner, plan_id, target_id, action, body):
        self.auth(owner)
        payload = {'kind': action, 'plan': plan_id, 'target': target_id, **request_payload(body)}
        with self.lock, self.legacy.session_lock, self.store.transaction() as db:
            self.auth(owner)
            old, digest = self._old_request(db, owner, body.request_id, payload)
            if old: return self._public(self._read(db, owner, plan_id), owner)
            value = self._read(db, owner, plan_id)
            target = self._target(value, target_id); self._version(target, body)
            if body.work_link:
                try:
                    link = urlsplit(body.work_link)
                    valid = link.scheme == 'https' and bool(link.hostname) and not link.username and not link.password
                except ValueError: valid = False
                if not valid: raise fail('invalid_work_link', '请填写HTTPS作品链接，或清空后先登记')
            if action == 'confirm':
                if not body.account_and_content_confirmed:
                    raise fail('confirmation_required', '请先核对官网账号与本次内容，再确认登记')
                target.update(state='confirmed_by_user' if body.completion_kind == 'submitted' else 'scheduled_by_user',
                              confirmed_at=now(), confirmed_by=str(owner), work_link=body.work_link)
            elif action in {'defer', 'skip', 'reopen'}:
                if action != 'reopen' and target['state'] == 'confirmed_by_user':
                    raise fail('already_confirmed', '已确认的记录请先撤销误登记')
                target['state'] = {'defer': 'deferred', 'skip': 'skipped_by_user', 'reopen': 'pending'}[action]
                if action == 'reopen':
                    target.pop('confirmed_at', None); target.pop('confirmed_by', None)
            elif action == 'link': target['work_link'] = body.work_link
            elif action == 'edit':
                if target['state'] == 'confirmed_by_user': raise fail('already_confirmed', '已登记的文案不能覆盖，请先撤销误登记')
                if target['state'] == 'scheduled_by_user' or (body.organized_copy and target['state'] not in EDITABLE_STATES):
                    raise fail('copy_locked', '这条发布记录已登记或跳过，文案已保留')
                empty = self._explicit_empty(db, owner, value, target)
                for key in ('title', 'body', 'short_title', 'tags'):
                    if (value_for_field := getattr(body, key)) is not None:
                        empty.discard(key)
                        if not value_for_field and (not body.organized_copy or key in body.empty_title_fields):
                            empty.add(key)
                        target[key] = value_for_field
                empty.update(key for key in body.empty_title_fields if not target.get(key))
                target['explicit_empty_copy'] = sorted(empty)
                if body.organized_copy:
                    target['organized_copy'] = True
                target['snapshot_id'] = str(uuid4())
            else: raise fail('invalid_action', '请选择支持的清单操作', 400)
            target['revision'] += 1; value['revision'] += 1
            self._save(db, owner, value)
            self._event(db, owner, plan_id, target_id, action, {'state': target['state'], 'revision': target['revision'],
                         'work_link': target['work_link'], 'source': 'user_confirmation' if action == 'confirm' else 'user_action'})
            self._request(db, owner, body.request_id, digest, {'id': plan_id})
        self._sync_workflow(owner, value)
        return self.get(owner, plan_id)

    def _sync_workflow(self, owner, plan):
        run_id = plan.get('workflow_run_id')
        if not run_id: return
        from .workflow_execution_publish import workflow_source_fingerprint
        with self.store.transaction() as db:
            row = db.execute('SELECT value FROM production_runs WHERE id=? AND user_id=?', (run_id, str(owner))).fetchone()
            if not row: return
            run = json.loads(row[0])
            if run['status'] in {'cancelled', 'stale', 'running'}: return
            if run['status'] == 'completed' and not run.get('_manual_completion_plan'): return
            if workflow_source_fingerprint(db, str(owner), run) != plan.get('workflow_source_fingerprint'): return
            explicit = (run.get('_commands', {}).get('publishing') or {}).get('id')
            if explicit and not explicit.startswith('manual-') and explicit != plan.get('legacy_batch_id'): return
            required = {(a['platform'], a['account_id']) for a in run.get('configuration', {}).get('publishing', {}).get('accounts', [])}
            handled = set()
            for item in db.execute("SELECT value FROM manual_publish_plans WHERE owner_id=? AND json_extract(value,'$.workflow_run_id')=?", (str(owner),run_id)):
                candidate = json.loads(item[0])
                if candidate.get('media_job_id') == plan['media_job_id'] and candidate.get('workflow_source_fingerprint') == plan.get('workflow_source_fingerprint'):
                    handled.update((t['platform'], t.get('legacy_account_id') or t['account_id']) for t in candidate['targets']
                                   if t['state'] in {'confirmed_by_user','skipped_by_user'})
            if explicit and not explicit.startswith('manual-'):
                from .workflow_execution_publish import publication_tree
                batches, legacy_targets = publication_tree(db, str(owner), explicit)
                if batches and batches[0].get('media_job_id') == plan['media_job_id']:
                    handled.update((t['platform'],t['account_id']) for t in legacy_targets if t['status']=='published')
            complete = required <= handled if required else all(t['state'] in {'confirmed_by_user', 'skipped_by_user'} for t in plan['targets'])
            run['_publishing_batch_id'] = plan['id']
            run['_publication_summary'] = {'batch_id': plan['id'], 'status': 'completed' if complete else 'needs_attention', 'source': 'user_confirmation'}
            if complete:
                run.update(status='completed', stage='completed', finished_at=now(), error=None, paused_reason=None)
            elif run['status'] == 'completed' and run.get('_manual_completion_plan'):
                run.update(status='paused', stage='publish', paused_reason='manual_publication_pending', finished_at=None)
            run['_manual_completion_plan'] = plan['id']
            run['version'] += 1; run['updated_at'] = now()
            db.execute('UPDATE production_runs SET status=?,value=? WHERE id=? AND user_id=?',
                       (run['status'], encoded(run), run_id, str(owner)))

    def open(self, owner, plan_id, target_id, body):
        self.auth(owner)
        with self.lock, self.store.transaction() as db:
            value = self._read(db, owner, plan_id); target = self._target(value, target_id); self._version(target, body)
        profile = self.browser.sessions.profiles.get(owner, target['profile_id'])
        surface = self.browser.sessions.surfaces.open(owner, profile, plan_id, target_id, target['revision'],
                    ENTRIES[target['platform']], target['platform_name'] + ' · ' + target['account_name'], account_id=target['account_id'])
        with self.legacy.session_lock, self.store.transaction() as db:
            self.auth(owner)
            self._event(db, owner, plan_id, target_id, 'open_requested', {'surface_id':surface['id'],
                        'revision':body.expected_revision,'snapshot_id':body.snapshot_id,'source':'user_action'})
        return surface

    def asset(self, owner, plan_id, target_id=None, usage=None):
        self.auth(owner)
        with self.store.transaction() as db:
            value = self._read(db, owner, plan_id)
        item = self._target(value, target_id) if target_id else value
        raw, sha = (item.get('cover_path'), item.get('cover_sha256')) if target_id else (value['video_path'], value['video_sha256'])
        if usage is not None:
            cover = next((c for c in item.get('covers', []) if c['key'] == usage), None) if target_id else None
            if not cover: raise fail('file_unavailable', '本次没有此用途的封面，请查看本次封面列表', 404)
            raw, sha = cover['path'], cover['sha256']
        if not raw: raise fail('file_unavailable', '本次没有已保存的封面，请在官网选择封面', 404)
        path = Path(raw).resolve()
        if not path.is_relative_to((self.root / plan_id).resolve()) or not path.is_file() or file_hash(path) != sha:
            raise fail('file_unavailable', '本次文件已移动或变化，文案与历史记录仍保留', 404)
        return path

    def adopt(self, owner, batch_id, target_id):
        self.auth(owner)
        with self.lock:
            batch, targets, _ = self.legacy._read_batch(str(owner), batch_id)
            old = next((t for t in targets if t['id'] == target_id), None)
            if not old: raise fail('target_not_found', '原发布目标不存在', 404)
            if old['platform'] not in NAMES: raise fail('platform_unavailable', '该历史平台请在原网站自行核对')
            if batch['status'] in {'queued', 'uploading', 'creating_flow', 'scheduled'} or target_id in self.legacy.handoffs.active:
                raise fail('legacy_active', '原发布仍在进行或已设置定时，请先处理原任务，避免重复发布')
            key = 'legacy:' + batch_id + ':' + target_id
            with self.store.transaction() as db:
                previous, digest = self._old_request(db, owner, key, {'legacy': key})
                if previous: return self.get(owner, previous['id'])
            account_id = old['account_id']
            try:
                profile, name, origin = self.account(owner, account_id, old['platform'])
            except BrowserPublishError as exc:
                if exc.code != 'account_not_found': raise
                # Deleted/remote historic accounts are references, not verified new identities.
                account = self.create_account(owner, ManualAccountInput(request_id='adopt-account:'+hashlib.sha256(key.encode()).hexdigest(),
                    platform=old['platform'], label=(old.get('account_name') or NAMES[old['platform']]+'历史账号')[:120]))
                account_id = account['id']
                profile, name, origin = self.account(owner, account_id, old['platform'])
            # Copy the frozen files if available. A missing file must not prevent recording an already published work.
            identifier = 'manual-' + str(uuid4()); folder = self.root / identifier; folder.mkdir()
            value = dict(id=identifier, revision=1, snapshot_id=str(uuid4()), title=old['title'], body=old['body'],
                         media_job_id=batch['media_job_id'], created_at=now(), updated_at=now(),
                         legacy_batch_id=batch_id, legacy_target_id=target_id,
                         video_path=str(folder/'video.mp4'), video_sha256=batch.get('video_sha256'),
                         preview_url=f'/api/manual-publishing/plans/{identifier}/video', targets=[])
            if not batch.get('media_released'):
                try: shutil.copyfile(self.legacy.video(str(owner), batch_id), folder/'video.mp4')
                except (OSError, PublishingError): pass
            tid = str(uuid4())
            target = dict(id=tid, platform=old['platform'], platform_name=NAMES[old['platform']], account_id=account_id,
                          profile_id=profile['id'], account_name=name, identity_source=origin, revision=1,
                          snapshot_id=str(uuid4()), title=old['title'], body=old['body'], tags=old.get('tags'), short_title=old.get('option', {}).get('short_title', ''),
                          state='pending', cover_url=None, work_link=old.get('work_url') or '',
                          legacy_evidence={k: old[k] for k in ('status', 'work_id', 'moderation', 'error') if k in old})
            if not batch.get('media_released'):
                try:
                    original, mime = self.legacy.target_cover(str(owner), batch_id, target_id)
                    destination = folder / ('cover.png' if mime == 'image/png' else 'cover.jpg')
                    shutil.copyfile(original, destination)
                    target.update(cover_path=str(destination), cover_sha256=file_hash(destination),
                                  cover_url=f'/api/manual-publishing/plans/{identifier}/targets/{tid}/cover')
                except (OSError, PublishingError): pass
            value['targets'] = [target]
            target['legacy_account_id'] = old['account_id']
            origin_run = (batch.get('_workflow_origin') or batch.get('_workflow_control') or {}).get('run_id')
            with self.store.transaction() as db:
                if not origin_run and db.execute("SELECT 1 FROM sqlite_master WHERE name='workflow_publications'").fetchone():
                    refs = db.execute('SELECT run_id FROM workflow_publications WHERE user_id=? AND batch_id=?', (str(owner),batch_id)).fetchall()
                    if len(refs)==1: origin_run=refs[0][0]
                if origin_run and db.execute("SELECT 1 FROM sqlite_master WHERE name='production_runs'").fetchone():
                    from types import SimpleNamespace
                    try:
                        fingerprint = self._workflow(db, owner, SimpleNamespace(workflow_run_id=origin_run,media_job_id=batch['media_job_id']))
                        value.update(workflow_run_id=origin_run,workflow_source_fingerprint=fingerprint)
                    except PublishingError:
                        pass  # Historical receipt remains usable without completing a changed workflow.
            with self.legacy.session_lock, self.store.transaction() as db:
                self.auth(owner)
                self._save(db, owner, value); self._event(db, owner, identifier, tid, 'adopted', {'legacy_batch_id': batch_id})
                self._request(db, owner, key, digest, {'id': identifier})
            return self.get(owner, identifier)
