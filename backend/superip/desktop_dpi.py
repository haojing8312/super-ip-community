"""Windows DPI setup before UI creation and native-pixel layout measurements."""
from __future__ import annotations

import ctypes
import logging
import os


def configure_windows_dpi():
    """Let the host and newly created WebView2 children follow the same monitor.

    System-aware processes freeze the login-session DPI. After an RDP/display
    change a newly started browser process can use a different system DPI.
    This must run before pywebview (or any recovery window) creates an HWND.
    """
    if os.name != 'nt':
        return False
    try:
        user32 = ctypes.windll.user32
        setter = user32.SetProcessDpiAwarenessContext
        setter.argtypes = [ctypes.c_void_p]
        setter.restype = ctypes.c_bool
        if setter(ctypes.c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            return True
        current = user32.GetThreadDpiAwarenessContext
        current.restype = ctypes.c_void_p
        equal = user32.AreDpiAwarenessContextsEqual
        equal.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        equal.restype = ctypes.c_bool
        if equal(current(), ctypes.c_void_p(-4)):
            return True  # Already selected by the executable manifest.
    except (AttributeError, OSError):
        pass
    logging.getLogger(__name__).warning('Per-monitor DPI setup unavailable; keeping the existing Windows DPI mode')
    return False


def window_scale(form):
    """WinForms on .NET Framework can report DeviceDpi=96 at 125%/200%."""
    if os.name == 'nt':
        try:
            getter = ctypes.windll.user32.GetDpiForWindow
            getter.argtypes = [ctypes.c_void_p]
            getter.restype = ctypes.c_uint
            dpi = getter(int(form.Handle.ToInt64()))
            if dpi:
                return max(1.0, dpi / 96.0)
        except (AttributeError, OSError):
            pass
    return max(1.0, float(getattr(form, 'DeviceDpi', 96)) / 96.0)
