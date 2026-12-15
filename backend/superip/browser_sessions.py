"""In-process lease broker for account-owned native WebView2 controls."""
from __future__ import annotations

from contextlib import contextmanager
import secrets
import threading
import time

from .browser_profiles import BrowserProfiles
from .browser_publish_platforms import BrowserPublishError


class NativeSessions:
    def __init__(self, service):
        self.service = service
        self.profiles = BrowserProfiles(service.store, service.root)
        self.condition = threading.Condition(threading.RLock())
        self.leases = {}
        self.requests = {}
        self.ready = {}
        self.host_id = None
        self.owner = None
        self.closed = False
        from .browser_surface_claims import NativeSurfaces
        self.surfaces = NativeSurfaces(self)

    def reserve(self, owner, profile_id, operation, *, token=None, validated=False):
        if not validated: self.profiles.get(owner, profile_id)
        with self.condition:
            if self.closed or not self.service.available():
                raise BrowserPublishError('browser_desktop_required', '请在工作台桌面窗口中使用平台账号')
            previous = self.leases.get(profile_id)
            if self.surfaces.occupied(profile_id):
                raise BrowserPublishError('browser_account_in_use', '这个账号的官方页面尚未结束，请先处理原页面')
            if previous:
                if token and previous['token'] == token and previous['owner'] == str(owner):
                    return token
                raise BrowserPublishError('browser_account_busy', '这个账号正在处理其他操作，请等待完成后重试')
            if self.ready.get(profile_id, {}).get('ui_owned') and operation != 'login':
                raise BrowserPublishError('browser_account_in_use', '这个账号页面正在使用，请先返回工作台再继续')
            token = token or secrets.token_urlsafe(24)
            self.leases[profile_id] = {'owner': str(owner), 'token': token, 'operation': operation}
            return token

    def release(self, profile_id, token):
        with self.condition:
            if self.leases.get(profile_id, {}).get('token') == token:
                del self.leases[profile_id]
                self.requests.pop(profile_id, None)
                self.condition.notify_all()

    def reveal(self, owner, profile_id):
        # Resolve Store-owned data before acquiring the native condition.
        profile = self.profiles.get(owner, profile_id)
        directory = self.profiles.relative_directory(owner, profile_id)
        with self.condition:
            lease = self.leases.get(profile_id)
            if not lease or lease['owner'] != str(owner):
                raise BrowserPublishError('session_changed', '账号页面操作已经结束，请重新核对')
            self.assert_lease(owner, profile_id, lease['token'])
            self.requests[profile_id] = {'owner': str(owner), 'profile_id': profile_id,
                'platform': profile['platform'], 'directory': directory,
                'visible': True, 'request_token': secrets.token_urlsafe(16)}
            # Set immediately: the host acknowledgement arrives asynchronously.
            self.ready.setdefault(profile_id, {})['ui_owned'] = True
            self.condition.notify_all()

    def visible(self, profile_id):
        with self.condition:
            return bool(self.ready.get(profile_id, {}).get('ui_owned'))

    def assert_lease(self, owner, profile_id, token):
        with self.condition:
            lease = self.leases.get(profile_id)
            if (self.closed or not self.service.available() or self.owner != str(owner) or
                    not lease or lease['owner'] != str(owner) or lease['token'] != token):
                raise BrowserPublishError('session_changed', '工作台或账号连接已变化，请核对原任务后继续')

    def poll(self, owner, host_id):
        with self.condition:
            if self.host_id != host_id or self.owner != str(owner):
                self.surfaces.reset()
                self.ready.clear()
                if self.owner is not None:
                    self.leases.clear()
                    self.requests.clear()
                self.host_id, self.owner = host_id, str(owner)
                self.condition.notify_all()
            return [dict(request) for request in self.requests.values() if request['owner'] == str(owner)]

    def report(self, owner, host_id, profile_id, port=None, error=None, ui_owned=False):
        self.profiles.get(owner, profile_id)
        with self.condition:
            if self.host_id != host_id or self.owner != str(owner):
                raise BrowserPublishError('session_changed', '平台窗口连接已变化')
            if error:
                self.ready[profile_id] = {'error': '平台账号页面启动失败，请重试或导出故障资料'}
            elif type(port) is int and 1024 <= port <= 65535:
                # The trusted native host additionally checks the actual socket
                # address before reporting readiness. No endpoint is public API.
                self.ready[profile_id] = {'endpoint': 'http://127.0.0.1:' + str(port), 'ui_owned': bool(ui_owned)}
            else:
                raise BrowserPublishError('invalid_profile', '平台窗口连接信息无效')
            self.requests.pop(profile_id, None)
            self.condition.notify_all()

    def provision(self, owner, profile, token, *, visible=False, stop=None):
        self.assert_lease(owner, profile['id'], token)
        relative = self.profiles.relative_directory(owner, profile['id'])
        with self.condition:
            if profile['id'] not in self.ready or visible:
                self.requests[profile['id']] = {'owner': str(owner), 'profile_id': profile['id'],
                    'platform': profile['platform'], 'directory': relative, 'visible': visible,
                    'request_token': secrets.token_urlsafe(16)}
            deadline = time.monotonic() + 45
            while profile['id'] not in self.ready or profile['id'] in self.requests:
                self.assert_lease(owner, profile['id'], token)
                if stop and stop.is_set():
                    raise BrowserPublishError('cancelled', '已停止本次平台操作')
                if time.monotonic() >= deadline:
                    raise BrowserPublishError('browser_start_timeout', '内置平台页面未能及时准备，请重试')
                self.condition.wait(.25)
            ready = self.ready[profile['id']]
            if ready.get('error'):
                self.ready.pop(profile['id'], None)
                raise BrowserPublishError('browser_start_failed', ready['error'])
            return ready['endpoint']

    @contextmanager
    def page(self, owner, profile, *, operation, visible=False, stop=None):
        token = self.reserve(owner, profile['id'], operation)
        try:
            endpoint = self.provision(owner, profile, token, visible=visible, stop=stop)
            from playwright.sync_api import sync_playwright
            with sync_playwright() as playwright:
                browser = playwright.chromium.connect_over_cdp(endpoint, timeout=15000)
                try:
                    self.assert_lease(owner, profile['id'], token)
                    if len(browser.contexts) != 1 or len(browser.contexts[0].pages) != 1:
                        raise BrowserPublishError('browser_profile_ambiguous', '平台账号页面不明确，请重新打开工作台')
                    context = browser.contexts[0]
                    page = context.pages[0]
                    page.set_default_timeout(20000)
                    yield context, page, lambda: self.assert_lease(owner, profile['id'], token)
                finally:
                    # CDP disconnect only; verified not to destroy native views.
                    browser.close()
        finally:
            self.release(profile['id'], token)

    def close(self):
        with self.condition:
            self.closed = True
            self.invalidate()

    def invalidate(self):
        with self.condition:
            self.surfaces.reset()
            self.leases.clear()
            self.requests.clear()
            self.ready.clear()
            self.host_id = None
            self.owner = None
            self.condition.notify_all()
