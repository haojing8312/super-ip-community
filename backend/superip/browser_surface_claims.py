"""Account-bound human page claims, independent of publishing worker threads."""
from copy import deepcopy
from uuid import uuid4
from .browser_publish_platforms import BrowserPublishError


class NativeSurfaces:
    def __init__(self, sessions):
        self.sessions = sessions
        self.items = {}
        self.commands = {}

    def reset(self):
        # Called with the native session condition held on owner/host changes.
        self.items.clear()
        self.commands.clear()

    def occupied(self, profile_id):
        return any(v['profile_id'] == profile_id and v['state'] not in {'closed', 'failed'} for v in self.items.values())

    def active_count(self):
        with self.sessions.condition:
            return sum(v['state'] not in {'closed', 'failed'} for v in self.items.values())

    def listing(self, owner):
        with self.sessions.condition:
            return {'items': [self.get(owner, v['id']) for v in self.items.values()
                              if v['owner'] == str(owner) and v['state'] != 'closed']}

    def _guard(self, owner):
        s = self.sessions
        if s.closed or not s.service.available() or not s.host_id or s.owner != str(owner):
            raise BrowserPublishError('browser_desktop_required', '请在桌面工作台打开官方页面')

    def public(self, value):
        return {k: deepcopy(v) for k, v in value.items() if k not in {'owner', 'directory', 'url'}}

    def get(self, owner, identifier):
        with self.sessions.condition:
            value = self.items.get(identifier)
            if not value or value['owner'] != str(owner):
                raise BrowserPublishError('surface_not_found', '原页面已结束，请从原清单重新打开')
            result = self.public(value)
            if not self.sessions.service.available() and value['state'] not in {'closed', 'failed'}: result['state'] = 'host_unavailable'
            return result

    def for_target(self, owner, plan, target):
        with self.sessions.condition:
            # Retain a failed acknowledgement on its target so the plan can
            # explain an asynchronous startup failure. Failed pages still hold
            # no account claim, and open() closes them before a fresh attempt.
            return next((self.get(owner, v['id']) for v in reversed(list(self.items.values())) if v['owner'] == str(owner)
                         and v['plan_id'] == plan and v['target_id'] == target and v['state'] != 'closed'), None)

    def open(self, owner, profile, plan, target, revision, url, label, account_id=None):
        s = self.sessions
        # Resolve directory outside condition: Store -> condition is the global lock order.
        directory = s.profiles.relative_directory(owner, profile['id'])
        with s.condition:
            self._guard(owner)
            for old in self.items.values():
                if old['profile_id'] == profile['id'] and old['state'] == 'failed':
                    old['state'] = 'closed'
                if old['state'] == 'closed' or old['profile_id'] != profile['id']:
                    continue
                if old['owner'] == str(owner) and old['plan_id'] == plan and old['target_id'] == target:
                    if old['state'] == 'closing':
                        raise BrowserPublishError('surface_closing', '网页正在关闭，请稍后再打开')
                    self._command(old, 'focus')
                    return self.public(old)
                error = BrowserPublishError('manual_page_in_use', '这个账号有另一条未结束页面，请先回到原页面处理')
                if old['owner'] == str(owner):
                    error.details = {'surface_id':old['id'], 'plan_id':old['plan_id'], 'target_id':old['target_id'], 'label':old['label']}
                raise error
            if profile['id'] in s.leases or s.ready.get(profile['id'], {}).get('ui_owned'):
                raise BrowserPublishError('browser_account_busy', '这个账号正在处理其他操作，请完成原操作后继续')
            identifier = str(uuid4())
            value = dict(id=identifier, surface_id=identifier, owner=str(owner), host_id=s.host_id,
                         generation=str(uuid4()), profile_id=profile['id'], platform=profile['platform'],
                         account_id=account_id,
                         directory=directory, plan_id=plan, target_id=target, snapshot_revision=revision,
                         url=url, label=label, state='opening', sequence=0)
            self.items[identifier] = value
            self._command(value, 'open')
            return self.public(value)

    def _command(self, value, action):
        value['command_id'] = str(uuid4())
        self.commands[value['id']] = {**deepcopy(value), 'action': action}

    def action(self, owner, identifier, action, confirm=False):
        with self.sessions.condition:
            self._guard(owner)
            self.get(owner, identifier)
            value = self.items[identifier]
            if value['state'] == 'closed':
                raise BrowserPublishError('surface_closed', '页面已经结束，请从清单重新打开')
            if value['state'] == 'failed':
                if action == 'end':
                    value['state'] = 'closed'
                    return self.public(value)
                raise BrowserPublishError('surface_failed', '网页未能打开，请从账号或发布清单重新打开')
            if action == 'end' and not confirm:
                raise BrowserPublishError('confirmation_required', '结束页面前，请确认已处理官网中的未保存内容')
            if value['state'] == 'closing':
                if action == 'end': return self.public(value)
                raise BrowserPublishError('surface_closing', '网页正在关闭，请稍后再打开')
            if action == 'end': value['state'] = 'closing'
            self._command(value, action)
            return self.public(value)

    def poll(self, owner, host_id):
        with self.sessions.condition:
            if self.sessions.owner != str(owner) or self.sessions.host_id != host_id:
                return []
            return [deepcopy(c) for c in self.commands.values() if c['owner'] == str(owner)]

    def report(self, owner, event):
        with self.sessions.condition:
            self._guard(owner)
            value = self.items.get(event.surface_id)
            if (not value or value['owner'] != str(owner) or value['host_id'] != event.host_id
                    or self.sessions.host_id != event.host_id or value['generation'] != event.generation
                    or value['command_id'] != event.command_id or event.sequence <= value['sequence']):
                raise BrowserPublishError('surface_event_stale', '页面连接已变化，请从原任务继续')
            if value['state'] == 'closed':
                raise BrowserPublishError('surface_closed', '原页面已结束')
            if value['state'] == 'closing' and event.phase not in {'closed', 'unavailable', 'error', 'load_error'}:
                raise BrowserPublishError('surface_event_stale', '网页正在关闭，请等待关闭完成')
            value['sequence'] = event.sequence
            if event.phase == 'shown':
                for other in self.items.values():
                    if other['id'] != value['id'] and other['state'] == 'visible': other['state'] = 'retained'
                value['state'] = 'visible'
            elif event.phase == 'hidden': value['state'] = 'retained'
            elif event.phase == 'closed':
                value['state'] = 'closed'
                self.sessions.ready.pop(value['profile_id'], None)
            elif event.phase == 'unavailable':
                value['state'] = 'closed' if value['state'] == 'closing' else 'failed'
                self.sessions.ready.pop(value['profile_id'], None)
            elif event.phase in {'error', 'load_error'}: value['state'] = 'load_error'
            value['last_event'] = event.phase
            self.commands.pop(value['id'], None)
            return self.public(value)
