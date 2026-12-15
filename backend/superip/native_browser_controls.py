"""Native account controls; only the desktop thread may touch WinForms objects."""
from pathlib import Path
import os
import socket
import time
from urllib.parse import urlsplit


def allowed_navigation(platform, url):
    try:
        parsed = urlsplit(str(url)); host = parsed.hostname or ''
        if platform == 'webpage':
            from .article_content import public_url
            return bool(public_url(str(url)))
        domains = {'douyin': ('douyin.com', 'iesdouyin.com'),
                   'xhs': ('xiaohongshu.com', 'xhslink.com', 'xhslink.cn'),
                   'wxSph': ('weixin.qq.com', 'weixin.com'),
                   'bilibili': ('bilibili.com',), 'kuaishou': ('kuaishou.com',)}[platform]
        return (parsed.scheme == 'https' and not parsed.username and not parsed.password and
                parsed.port in (None, 443) and any(host == d or host.endswith('.' + d) for d in domains))
    except (ValueError, KeyError):
        return False


def _stop_cookie_timer(timer):
    timer.Stop()
    dispose=getattr(timer,'Dispose',None)
    if dispose:dispose()


class NativeAccountControls:
    def __init__(self, host):
        self.host = host
        self.views = {}
        self.pending = {}
        self.initializing = {}
        self.closing = {}
        self.restoring = {}
        self.session_cookies = {}
        self.session_versions = {}
        self.session_owner = getattr(host, 'owner', None)
        self.completed = set()
        self.generation = 0
        self.visible_profile = None

    def reset(self):
        self.generation += 1
        for closing in self.closing.values(): _stop_cookie_timer(closing['timer'])
        for opening in self.restoring.values(): _stop_cookie_timer(opening['timer'])
        self.restoring.clear()
        self.closing.clear(); self.session_cookies.clear()
        self.session_versions.clear()
        self.session_owner = getattr(self.host, 'owner', None)
        for identifier in list(self.pending): self.cancel(identifier)
        for entry in self.views.values():
            entry['control'].Dispose()
        self.views.clear(); self.pending.clear(); self.completed.clear()
        self.visible_profile = None

    def cancel(self, identifier):
        self.pending.pop(identifier, None)
        control = self.initializing.pop(identifier, None)
        if control is not None:
            self.cancel_preservation(identifier,control)
            control.Dispose()

    def close_page(self, identifier, on_closed, on_error):
        """Keep session-only cookies in this owner's memory before disposing a page."""
        if identifier in self.closing: return
        entry = self.views.get(identifier)
        if entry is None:
            self.cancel(identifier); on_closed(); return
        def saved():
            entry['control'].Dispose()
            self.views.pop(identifier, None)
            on_closed()
        self.preserve_session(identifier, entry['control'], lambda: self.views.get(identifier) is entry,
                              saved, on_error)

    def restore_session(self, identifier, control, valid, on_ready, on_error):
        """Fill missing session cookies once, before revealing or navigating a new control."""
        self._scope_session()
        self.session_versions[identifier] = self.session_versions.get(identifier, 0) + 1
        snapshot=self.session_cookies.get(identifier)
        if not snapshot:
            self.session_cookies.pop(identifier,None)
            on_ready()
            return
        def restored(cookies):
            present={(str(c.Name),str(c.Domain).lstrip('.').lower(),str(c.Path)) for c in cookies}
            manager=control.CoreWebView2.CookieManager
            for saved in snapshot:
                if (saved['name'],saved['domain'].lstrip('.').lower(),saved['path']) in present:continue
                cookie = manager.CreateCookie(saved['name'], saved['value'], saved['domain'], saved['path'])
                cookie.IsSecure=saved['secure']; cookie.IsHttpOnly=saved['http_only']; cookie.SameSite=saved['same_site']
                manager.AddOrUpdateCookie(cookie)
            self.session_cookies.pop(identifier,None)
            on_ready()
        self._read_cookies(self.restoring, identifier, control, valid, restored, on_error)

    def _scope_session(self):
        owner = getattr(self.host, 'owner', None)
        if owner != self.session_owner:
            self.session_cookies.clear()
            self.session_versions.clear()
            self.session_owner = owner

    def cancel_preservation(self, identifier, control):
        for operations in (self.closing,self.restoring):
            operation=operations.get(identifier)
            if operation and operation['control'] is control:
                _stop_cookie_timer(operation['timer'])
                operations.pop(identifier)

    def preserve_session(self, identifier, control, valid, on_saved, on_error):
        """Snapshot an exclusively owned last control, entirely on the native UI thread."""
        def saved(cookies):
            self._scope_session()
            self.session_cookies[identifier] = [
                dict(name=c.Name, value=c.Value, domain=c.Domain, path=c.Path,
                     secure=c.IsSecure, http_only=c.IsHttpOnly, same_site=c.SameSite)
                for c in cookies if c.IsSession]
            on_saved()
        self._read_cookies(self.closing,identifier,control,valid,saved,on_error)

    def _read_cookies(self, operations, identifier, control, valid, on_read, on_error):
        if identifier in operations:
            on_error()
            return
        try:
            from System.Windows.Forms import Timer
            task = control.CoreWebView2.CookieManager.GetCookiesAsync(None)
            timer = Timer(); timer.Interval = 50
            closing = {'timer': timer, 'started': time.monotonic(), 'generation': self.generation,
                       'version': self.session_versions.get(identifier, 0),
                       'control': control, 'owner': getattr(self.host, 'owner', None)}
            operations[identifier] = closing
            def tick(*_):
                if operations.get(identifier) is not closing:return
                if (closing['generation'] != self.generation or closing['owner'] != getattr(self.host, 'owner', None)
                        or closing['version'] != self.session_versions.get(identifier,0) or not valid()):
                    _stop_cookie_timer(timer); operations.pop(identifier, None); return
                if not task.IsCompleted and time.monotonic()-closing['started'] < 10: return
                _stop_cookie_timer(timer); operations.pop(identifier, None)
                try:
                    if not task.IsCompleted or task.IsFaulted or task.IsCanceled:
                        raise RuntimeError('Cookie preservation was not completed')
                    on_read(task.Result)
                except Exception:
                    on_error()
            timer.Tick += tick
            closing['tick'] = tick
            timer.Start()
        except Exception:
            operations.pop(identifier, None)
            on_error()

    def report(self, identifier, port=None, error=None, ui_owned=False, notify_return=False, preserve_page=False):
        if error and not preserve_page and getattr(self.host, 'manual_workspace', None):
            self.host.manual_workspace.failed(identifier, missing=identifier not in self.views)
        self.host.updates.put({'_profile_event': True, 'host_id': self.host.host_id,
                               'profile_id': identifier, 'port': port, 'error': error,
                               'ui_owned': ui_owned, '_notify_return': notify_return})
        if error and self.host.job and not self.host.terminal and (self.host.job.get('_profile') or {}).get('profile_id')==identifier:
            self.host._failure('browser_initialization', error)

    def show(self, entry):
        if self.visible_profile and self.visible_profile!=entry['profile_id']:
            self.hide()
        self.visible_profile=entry['profile_id']
        self.host.account_view = True
        for ctrl in self.host.controls.values(): ctrl.Visible = False
        for value in self.views.values(): value['control'].Visible = value is entry
        entry['control'].BringToFront()
        self.host.pane.Visible = True; self.host.pane.BringToFront()
        self.host.label.Text = '平台账号操作中；完成后可返回工作台。'
        if entry['port'] is not None:
            self.report(entry['profile_id'],entry['port'],ui_owned=True)

    def hide(self):
        identifier=self.visible_profile
        self.visible_profile=None
        if identifier in self.views and self.views[identifier]['port'] is not None:
            self.report(identifier,self.views[identifier]['port'],notify_return=True)

    def receive(self, commands):
        if len(self.completed)>1000:self.completed.clear()
        for command in commands:
            if command['owner'] != self.host.owner:
                continue
            request = command['request_token']
            if request in self.completed:
                continue
            identifier = command['profile_id']
            analytics = getattr(self.host, 'account_analytics', None)
            if identifier in self.closing or (analytics and analytics.owns_control(identifier)):
                # A manual command can arrive in the same poll as a cancelled
                # analysis. Keep it pending until that control is handed back.
                continue
            if identifier in self.views:
                entry = self.views[identifier]
                if entry.get('native_read') and not command.get('native_read') and not command.get('surface_id'):
                    # A transport client needs its own verified endpoint. Retire
                    # the read-only control before servicing that later request.
                    self.close_page(identifier,lambda:None,
                        lambda pid=identifier:self.report(pid,error='请关闭该账号的读取页后重试。'))
                    continue
                if entry['port'] is None and not command.get('surface_id'):
                    self.report(identifier, error='这个账号的官方页面尚未结束，请先处理原页面', preserve_page=True)
                    continue
                if command['visible']: self.show(entry)
                if entry['port'] is not None:
                    self.report(identifier, entry['port'],ui_owned=self.visible_profile==identifier)
                self.completed.add(request)
                continue
            if identifier in self.pending:
                continue
            self.pending[identifier] = command
            self.create(command)

    def create(self, command):
        identifier = command['profile_id']; generation = self.generation
        try:
            from Microsoft.Web.WebView2.WinForms import WebView2, CoreWebView2CreationProperties
            from System.Windows.Forms import DockStyle
            folder = (self.host.root / command['directory']).resolve()
            if not folder.is_relative_to(self.host.root.resolve()) or not identifier.isalnum():
                raise ValueError('Invalid profile directory')
            folder.mkdir(parents=True, exist_ok=True)
            # Human-operated surfaces only need the native control. A CDP
            # listener is a requirement of background readers, not of a webpage.
            # Some runtimes initialize successfully without starting that listener.
            port = None
            if not command.get('surface_id') and not command.get('native_read') and command['platform'] != 'webpage':
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
            ctrl = WebView2(); props = CoreWebView2CreationProperties()
            props.UserDataFolder = str(folder); props.IsInPrivateModeEnabled = False
            if command['platform'] == 'webpage':
                props.IsInPrivateModeEnabled = True
                props.AdditionalBrowserArguments = self.host.article_browser_arguments()
            if port is not None:
                props.AdditionalBrowserArguments = '--remote-debugging-address=127.0.0.1 --remote-debugging-port=' + str(port)
            ctrl.CreationProperties = props; ctrl.Dock = DockStyle.Fill; ctrl.Visible = False
            self.initializing[identifier] = ctrl
            self.host.content.Controls.Add(ctrl)
            def valid():
                return (self.generation==generation and self.host.owner==command['owner'] and
                        self.pending.get(identifier) is command)
            def clear_pending():
                if self.pending.get(identifier) is command: self.pending.pop(identifier, None)
                if self.initializing.get(identifier) is ctrl: self.initializing.pop(identifier, None)
            def initialization_failure(exc):
                clear_pending()
                self.host._startup_failure('account_browser_initialization', exc)
                if self.views.get(identifier, {}).get('control') is ctrl: self.views.pop(identifier, None)
                ctrl.Dispose()
                self.report(identifier, error='平台账号页面启动失败，请重试或导出故障资料')
            def initialized(sender, event):
                try:
                    if not valid():clear_pending();ctrl.Dispose();return
                    if not event.IsSuccess: raise RuntimeError(str(event.InitializationException))
                    if port is not None:
                        import psutil
                        children = {child.pid for child in psutil.Process(os.getpid()).children(recursive=True)}
                        listeners = [c for c in psutil.net_connections(kind='tcp') if c.status == 'LISTEN' and c.laddr.port == port]
                        if not listeners or any(c.laddr.ip not in {'127.0.0.1', '::1'} or c.pid not in children for c in listeners):
                            raise RuntimeError('Native debugging socket ownership could not be verified')
                    core = ctrl.CoreWebView2
                    core.Settings.AreHostObjectsAllowed = False
                    core.Settings.IsWebMessageEnabled = False
                    core.Settings.AreDevToolsEnabled = False
                    core.IsMuted = True
                    def navigate(s, e):
                        if not allowed_navigation(command['platform'], str(e.Uri)): e.Cancel = True
                    def popup(s, e):
                        e.Handled = True
                        if command['platform'] != 'webpage' and allowed_navigation(command['platform'], str(e.Uri)): core.Navigate(str(e.Uri))
                    def download(s, e): e.Cancel = True
                    def failed(s, e):
                        if self.views.get(identifier, {}).get('control') is not ctrl:return
                        self.views.pop(identifier, None)
                        ctrl.Dispose()
                        self.report(identifier, error='平台页面意外退出，请重新打开')
                    core.NavigationStarting += navigate; core.NewWindowRequested += popup
                    if command['platform'] == 'webpage':
                        def deny(s, e):
                            e.Cancel = True
                        def deny_permission(s, e):
                            from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState
                            e.State = CoreWebView2PermissionState.Deny
                        core.LaunchingExternalUriScheme += deny
                        core.PermissionRequested += deny_permission
                        self.host.delegates.extend([deny, deny_permission])
                    core.DownloadStarting += download; core.ProcessFailed += failed
                    self.host.delegates.extend([navigate, popup, download, failed])
                    def restored():
                        entry = {'control': ctrl, 'port': port, 'profile_id': identifier}
                        if command.get('native_read'):entry['native_read']=True
                        self.views[identifier] = entry
                        if command['visible']: self.show(entry)
                        if port is not None:
                            self.report(identifier, port,ui_owned=self.visible_profile==identifier)
                        self.completed.add(command['request_token'])
                        clear_pending()
                        self.host._profile_ready(identifier)
                    self.restore_session(identifier,ctrl,valid,restored,
                        lambda:initialization_failure(RuntimeError('Account session restore failed')))
                except Exception as exc:
                    initialization_failure(exc)
            ctrl.CoreWebView2InitializationCompleted += initialized
            self.host.delegates.append(initialized)
            ctrl.EnsureCoreWebView2Async(None)
        except Exception as exc:
            self.cancel(identifier)
            self.host._startup_failure('account_browser_creation', exc)
            self.report(identifier, error='平台账号页面启动失败，请重试或导出故障资料')
