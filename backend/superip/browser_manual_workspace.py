"""Human-operated official pages; no injected forms or platform response parsing."""
import json
from .browser_workspace_layout import BrowserWorkspaceLayout


class ManualWorkspaceHost:
    def __init__(self, host):
        self.host = host
        self.layout = BrowserWorkspaceLayout(host)
        self.pending = {}
        self.current = None
        self.applied = set()
        self.sequences = {}
        self.surfaces = {}

    def reset(self):
        if self.current: self._dispatch(self.current, False)
        self.layout.leave()
        for button in getattr(self.host, 'action_buttons', [])[1:]: button.Visible = False
        self.pending.clear(); self.current = None; self.applied.clear(); self.sequences.clear()
        self.surfaces.clear()

    def _dispatch(self, command, visible=True):
        main = getattr(self.host.form, 'webview', None)
        if main is None or main.CoreWebView2 is None: return
        detail = {k: command[k] for k in ('surface_id', 'plan_id', 'target_id', 'generation')}
        detail.update(visible=visible, mode=self.layout.mode)
        # This is the trusted local main view, never the website view.
        main.CoreWebView2.ExecuteScriptAsync('window.dispatchEvent(new CustomEvent("superip-manual-surface",{detail:'
                                             + json.dumps(detail) + '}))')

    def report(self, command, phase):
        sid = command['surface_id']
        sequence = self.sequences.get(sid, 0) + 1; self.sequences[sid] = sequence
        self.host.updates.put(dict(_manual_surface_event=True, host_id=self.host.host_id,
            surface_id=sid, command_id=command['command_id'], generation=command['generation'],
            sequence=sequence, phase=phase))

    def receive(self, commands):
        for command in commands:
            if command['owner'] != self.host.owner or command['command_id'] in self.applied: continue
            self.pending[command['profile_id']] = command
            self.surfaces[command['profile_id']] = command
            entry = self.host.account_controls.views.get(command['profile_id'])
            if entry: self.apply(command, entry)
            elif command['action'] == 'end':
                self.host.account_controls.cancel(command['profile_id'])
                self.applied.add(command['command_id']); self.pending.pop(command['profile_id'], None)
                self.surfaces.pop(command['profile_id'], None)
                if self.current and self.current['surface_id'] == command['surface_id']: self.hide(command, 'closed')
                else: self.report(command, 'closed')
            else:
                self.host.account_controls.receive([{**command, 'visible': False, 'request_token': command['command_id']}])

    def ready(self, identifier):
        command = self.pending.get(identifier)
        entry = self.host.account_controls.views.get(identifier)
        if command and entry: self.apply(command, entry)

    def apply(self, command, entry):
        if command['command_id'] in self.applied: return
        self.applied.add(command['command_id']); self.pending.pop(command['profile_id'], None)
        if len(self.applied) > 2000: self.applied = {command['command_id']}
        try:
            action = command['action']
            if action == 'end':
                if entry.get('manual_surface_id') and entry['manual_surface_id'] != command['surface_id']:
                    self.report(command, 'error')
                    return
                self._end(command)
                return
            if action == 'hide':
                if self.current and self.current['surface_id'] == command['surface_id']: self.hide(command)
                else: self.report(command, 'hidden')
                return
            if entry.get('manual_surface_id') and entry['manual_surface_id'] != command['surface_id']:
                # A backend restart can lose claims while the native form survives.
                # Never navigate over that surviving draft based on a new claim.
                self.host.label.Text = '此账号仍有原页面，请先在原页面完成操作，再点击“结束页面”。'
                self.report(command, 'error')
                return
            if entry.get('manual_surface_id') != command['surface_id']:
                entry['manual_surface_id'] = command['surface_id']
                entry['control'].CoreWebView2.Navigate(command['url'])
            self.current = command
            for button in self.host.action_buttons[1:]: button.Visible = True
            self.host.action_buttons[-1].Text = '完成登录' if command['plan_id'].startswith('account:') else '关闭网页'
            self.host.account_controls.show(entry)
            self.layout.enter(action if action in {'split', 'wide', 'materials'} else None)
            self.host.label.Text = command['label'] + ' · 官网由你操作；请核对当前账号'
            self._dispatch(command)
            self.report(command, 'shown' if self.layout.mode != 'materials' else 'hidden')
        except Exception as exc:
            self.host._startup_failure('manual_workspace', exc)
            self.report(command, 'error')
            if self.current: self._dispatch(command)

    def hide(self, command=None, phase='hidden'):
        command = command or self.current
        if not command: return
        self.layout.leave(); self.host.account_controls.hide(); self.host.pane.Visible = False
        for button in self.host.action_buttons[1:]: button.Visible = False
        self._dispatch(command, False); self.report(command, phase); self.current = None

    def mode(self, mode):
        if self.current:
            self.layout.mode = mode; self.layout.apply(); self._dispatch(self.current)
            self.report(self.current, 'hidden' if mode == 'materials' else 'shown')

    def failed(self, profile_id, missing=False):
        command = self.surfaces.get(profile_id)
        if command:
            self.pending.pop(profile_id, None)
            self.applied.add(command['command_id'])
            phase = 'unavailable' if missing else 'error'
            if self.current and self.current['surface_id'] == command['surface_id']:
                self.hide(command, phase)
            else: self.report(command, phase)
            if missing: self.surfaces.pop(profile_id, None)

    def _end(self, command):
        identifier = command['profile_id']
        def latest():
            current = self.surfaces.get(identifier, command)
            return current if current['surface_id'] == command['surface_id'] else None
        def closed():
            value = latest()
            if value is None: return
            if self.current and self.current['surface_id'] == value['surface_id']: self.hide(value, 'closed')
            else: self.report(value, 'closed')
            self.surfaces.pop(identifier, None)
        def failed():
            value = latest()
            if value is not None:
                self.host.label.Text = '网页尚未关闭，请重试；账号登录资料和原页面已保留。'
                self.report(value, 'error')
        self.host.account_controls.close_page(identifier, closed, failed)

    def end_current(self):
        """Explicit local escape also works after the backend has restarted."""
        if not self.current: return
        from System.Windows.Forms import MessageBox, MessageBoxButtons, DialogResult
        command = self.current
        if MessageBox.Show(self.host.form, '关闭 '+command['label']+' 的当前网页？未保存内容和上传可能丢失，账号登录资料会保留。',
                           '关闭官方网页', MessageBoxButtons.YesNo) != DialogResult.Yes: return
        self._end(command)
