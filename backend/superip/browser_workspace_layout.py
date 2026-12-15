"""UI-thread-only layout of the trusted workbench and an untrusted native page."""
from __future__ import annotations


def workspace_bounds(width, height, mode, scale=1.0):
    toolbar = round(76 * scale)
    side = min(round(348 * scale), max(round(300 * scale), width // 3))
    if mode == 'split' and width >= round(1280 * scale):
        return (0, 0, width - side, height), (width - side, toolbar, side, max(0, height - toolbar))
    if mode == 'wide':
        return (0, 0, width, height), None
    return (0, 0, width, toolbar), (0, toolbar, width, max(0, height - toolbar))


class BrowserWorkspaceLayout:
    def __init__(self, host):
        self.host = host
        self.active = False
        self.mode = 'split'
        self.saved = None

    def enter(self, mode=None):
        form = self.host.form
        main = getattr(form, 'webview', None)
        if main is None:
            raise RuntimeError('当前窗口不支持发布素材面板，请返回工作台使用素材入口')
        if not self.active:
            self.saved = (main.Dock, main.Bounds, main.Visible)
            self.active = True
        self.mode = mode or ('split' if form.ClientSize.Width >= round(1440 * self.scale()) else 'wide')
        self.apply()

    def scale(self):
        from .desktop_dpi import window_scale
        return window_scale(self.host.form)

    def apply(self):
        if not self.active:
            return
        from System.Drawing import Rectangle
        from System.Windows.Forms import DockStyle
        form, pane = self.host.form, self.host.pane
        main = form.webview
        scale = self.scale()
        left, right = workspace_bounds(form.ClientSize.Width, form.ClientSize.Height, self.mode, scale)
        form.SuspendLayout()
        try:
            pane.Bounds = Rectangle(*left)
            pane.Visible = True
            pane.BringToFront()
            main.Dock = getattr(DockStyle, 'None')
            main.Visible = right is not None
            if right:
                main.Bounds = Rectangle(*right)
                main.BringToFront()
            self.host.content.Visible = self.mode != 'materials'
            self.host.label.Width = max(round(200 * scale), pane.Width - round(24 * scale))
        finally:
            form.ResumeLayout()

    def leave(self):
        if not self.active:
            return
        from System.Drawing import Point
        from System.Windows.Forms import DockStyle
        form = self.host.form
        main = form.webview
        dock, bounds, visible = self.saved
        self.active = False
        self.saved = None
        form.SuspendLayout()
        try:
            self.host.pane.Visible = False
            self.host.pane.Location = Point(0, 0)
            self.host.pane.Size = form.ClientSize
            self.host.content.Visible = True
            main.Dock = getattr(DockStyle, 'None')
            main.Bounds = bounds
            main.Dock = dock
            main.Visible = visible
        finally:
            form.ResumeLayout(True)
        main.BringToFront()
        main.Focus()
