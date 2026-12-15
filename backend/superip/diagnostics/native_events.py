"""Native process failures only; no page URLs, titles, messages or frame text."""
from collections import OrderedDict
import re
import time

WEBVIEW_KINDS = {'BrowserProcessExited', 'RenderProcessExited', 'RenderProcessUnresponsive',
    'FrameRenderProcessExited', 'UtilityProcessExited', 'SandboxHelperProcessExited',
    'GpuProcessExited', 'PpapiPluginProcessExited', 'PpapiBrokerProcessExited', 'UnknownProcessExited'}
ELECTRON_KINDS = {'render-process-gone', 'child-process-gone', 'unresponsive', 'responsive'}
REASONS = {'clean-exit', 'abnormal-exit', 'killed', 'crashed', 'oom', 'launch-failed',
           'integrity-failure', 'memory-eviction', 'RenderProcessUnresponsive'}


class NativeEvents:
    def __init__(self, log, component, **context):
        self.log, self.component, self.context = log, component, context
        self.seen = OrderedDict()

    def record(self, kind, code=None, exit_code=None, event_id=None):
        if not isinstance(kind, str) or kind not in WEBVIEW_KINDS | ELECTRON_KINDS:
            return
        code = code if isinstance(code, str) and code in REASONS else 'unknown'
        exit_code = exit_code if type(exit_code) is int else None
        if event_id is not None and (not isinstance(event_id, str) or not re.fullmatch('[a-f0-9]{32}', event_id)):
            return
        key = event_id or (kind, code, exit_code)
        now = time.monotonic()
        if key in self.seen and (event_id or now - self.seen[key] < 2):
            return
        self.seen[key] = now
        self.seen.move_to_end(key)
        while len(self.seen) > 256:
            self.seen.popitem(last=False)
        responsive = kind == 'responsive'
        hung = kind in {'unresponsive', 'RenderProcessUnresponsive'}
        self.log.record('native_process_event', component=self.component, operation=kind,
            code=code if code in REASONS else 'unknown',
            exit_code=exit_code if type(exit_code) is int else None,
            severity='info' if responsive else 'warning' if hung or code in {'clean-exit', 'killed'} else 'error',
            **self.context)


def bind_core(core, recorder):
    """Called on the owning WinForms STA thread, retained on the control."""
    def failed(_sender, args):
        try:
            recorder.record(str(args.ProcessFailedKind), exit_code=int(args.ExitCode))
        except Exception:
            recorder.log.record('native_event_read_failed', component='desktop')
    core.ProcessFailed += failed
    return failed


def install_webview(window, log):
    recorder = NativeEvents(log, 'desktop')

    def before_show():
        try:
            from webview.platforms.winforms import BrowserView
            control = BrowserView.instances[window.uid].webview
            def attach():
                if getattr(window, '_diagnostic_core', None) is None:
                    core = control.CoreWebView2
                    if core is not None:
                        window._diagnostic_core = (core, bind_core(core, recorder))
                        log.record('native_event_bridge_ready', component='desktop')
            def initialized(_sender, args):
                if args.IsSuccess:
                    attach()
                else:
                    log.record('native_initialization_failed', component='desktop', severity='error')
            control.CoreWebView2InitializationCompleted += initialized
            window._diagnostic_init = initialized
            attach()
        except Exception:
            log.record('native_event_bridge_unavailable', component='desktop')
    try:
        window.events.before_show += before_show
    except Exception:
        log.record('native_event_bridge_unavailable', component='desktop')
    return recorder
