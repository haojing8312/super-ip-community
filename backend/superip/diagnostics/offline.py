"""Read-only root resolution and a Win32 save window, independent of WebView/HTTP."""
from __future__ import annotations

import ctypes
from pathlib import Path
import os

from .bundle import DiagnosticBundle, BundleError
from .safe_io import read_json


def data_root():
    from ..config import load_configuration_environment
    from ..tenant_binding import environment_identity, profile_root
    load_configuration_environment()
    binding = environment_identity()
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/share"))) / "SuperIPWorkbench"
    default = profile_root(base, binding["control_origin"], binding["tenant_id"], read_only=True)
    override = os.environ.get("SUPERIP_DATA_DIR")
    if override:
        return profile_root(Path(override).expanduser().absolute(), binding["control_origin"], binding["tenant_id"], read_only=True)
    name = default.name if default.name.startswith(("SuperIPWorkbench-", "superip-tenant-")) else "SuperIPWorkbench"
    pointer, info = read_json(default.parent, default.parent / f"{name}.location.json", 16384)
    if pointer is None and info['status'] != 'missing':
        raise BundleError("工作目录记录无法读取，请从工作台设置核对保存位置。")
    if pointer:
        active = pointer.get("active_data_dir")
        from ..workdir import _pending_target
        try:
            _pending_target(pointer)
        except (ValueError, TypeError) as exc:
            raise BundleError("工作目录记录无法读取，请从工作台设置核对保存位置。") from exc
        if not isinstance(active, str) or not Path(active).is_absolute():
            raise BundleError("工作目录记录无法读取，请从工作台设置核对保存位置。")
        return Path(active)
    # Do not activate pending migrations, create a profile, open a DB or claim a tenant.
    return default


def save_dialog(filename):
    if os.name != "nt":
        raise BundleError("请使用 diagnostics export --output 指定保存位置。")
    from ctypes import wintypes
    class OpenFilename(ctypes.Structure):
        _fields_ = [("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND), ("hInstance", wintypes.HINSTANCE),
                    ("lpstrFilter", wintypes.LPCWSTR), ("lpstrCustomFilter", wintypes.LPWSTR), ("nMaxCustFilter", wintypes.DWORD),
                    ("nFilterIndex", wintypes.DWORD), ("lpstrFile", wintypes.LPWSTR), ("nMaxFile", wintypes.DWORD),
                    ("lpstrFileTitle", wintypes.LPWSTR), ("nMaxFileTitle", wintypes.DWORD), ("lpstrInitialDir", wintypes.LPCWSTR),
                    ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD), ("nFileOffset", wintypes.WORD),
                    ("nFileExtension", wintypes.WORD), ("lpstrDefExt", wintypes.LPCWSTR), ("lCustData", ctypes.c_ssize_t),
                    ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wintypes.LPCWSTR), ("pvReserved", ctypes.c_void_p),
                    ("dwReserved", wintypes.DWORD), ("FlagsEx", wintypes.DWORD)]
    buffer = ctypes.create_unicode_buffer(filename, 32768)
    dialog = OpenFilename()
    dialog.lStructSize = ctypes.sizeof(dialog)
    dialog.lpstrFilter = "故障资料 (*.zip)\0*.zip\0\0"
    dialog.lpstrFile = ctypes.cast(buffer, wintypes.LPWSTR)
    dialog.nMaxFile = len(buffer)
    dialog.lpstrTitle = "超级 IP 工作台 · 导出故障资料"
    dialog.lpstrInitialDir = str(Path.home())
    dialog.lpstrDefExt = "zip"
    # Keep environment discovery independent of any folder browsed in this
    # dialog, and avoid persisting sensitive export locations in Recent Items.
    dialog.Flags = 0x00000002 | 0x00000008 | 0x00000800 | 0x00080000 | 0x02000000
    library = ctypes.WinDLL("comdlg32", use_last_error=True)
    library.GetSaveFileNameW.argtypes = [ctypes.POINTER(OpenFilename)]
    if library.GetSaveFileNameW(ctypes.byref(dialog)):
        return Path(buffer.value)
    if library.CommDlgExtendedError():
        raise BundleError("保存窗口未能打开，请使用命令行指定保存位置。")
    return None


def run_tool():
    destination = save_dialog(DiagnosticBundle.filename())
    if destination is None:
        return {"status": "cancelled"}
    try:
        result = DiagnosticBundle(data_root()).save(destination)
    except (BundleError, OSError, ValueError) as exc:
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(None, "故障资料未能保存，请检查工作目录、保存位置和磁盘空间。", "超级 IP 工作台", 0x10)
        raise BundleError("故障资料未能保存，请检查工作目录、保存位置和磁盘空间。") from exc
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(None, "故障资料已保存，可将文件发送给支持人员。\n" + str(destination), "超级 IP 工作台", 0x40)
    return result
