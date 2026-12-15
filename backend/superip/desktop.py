"""Thin native window around the same local service used by CLI and MCP."""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
import tempfile
from contextlib import contextmanager, nullcontext
from pathlib import Path

import httpx

from . import __version__
from .runtime import ensure_service, stop_service, local_url, installation_mutex, release_installation_mutex
from .runtime import stop_service_for_exit, force_stop_service_for_exit
from .config import Settings

from .oem import app_name

APP_USER_MODEL_ID = 'TaoOfAGI.SuperIPCommunity'


def _select_windows_file(path: Path):
    """Open the containing folder and select one Unicode file without command parsing."""
    ole = ctypes.WinDLL('ole32')
    shell = ctypes.WinDLL('shell32')
    ole.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    ole.CoInitializeEx.restype = ctypes.c_long
    ole.CoUninitialize.argtypes = []
    ole.CoUninitialize.restype = None
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole.CoTaskMemFree.restype = None
    shell.SHParseDisplayName.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_ulong, ctypes.c_void_p]
    shell.SHParseDisplayName.restype = ctypes.c_long
    shell.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, ctypes.c_uint,
        ctypes.c_void_p, ctypes.c_ulong]
    shell.SHOpenFolderAndSelectItems.restype = ctypes.c_long
    initialized = ole.CoInitializeEx(None, 2)
    # RPC_E_CHANGED_MODE means this bridge thread already has a COM apartment.
    if initialized < 0 and initialized != -2147417850:
        raise RuntimeError('无法打开文件夹，请稍后重试。')
    item = ctypes.c_void_p()
    try:
        if shell.SHParseDisplayName(str(path), None, ctypes.byref(item), 0, None) < 0 or not item.value:
            raise RuntimeError('无法定位当前文件，请刷新后重试。')
        if shell.SHOpenFolderAndSelectItems(item, 0, None, 0) < 0:
            raise RuntimeError('无法打开目录并选中当前文件，请重试。')
    finally:
        if item.value:
            ole.CoTaskMemFree(item)
        if initialized >= 0:
            ole.CoUninitialize()


@contextmanager
def lifecycle_lock(data_dir: Path):
    """Serialize window registration and final-window service shutdown."""
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / 'desktop-lifecycle.lock').open('a+b') as handle:
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            deadline = time.monotonic() + 150
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError('无法协调工作台窗口退出，请稍后重试。') from None
                    time.sleep(.05)
                    handle.seek(0)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def other_windows_open(data_dir: Path, current_pid: int) -> bool:
    """Ignore windows already committed to closing and stale lock files."""
    if os.name != 'nt':
        return False
    import msvcrt

    for path in (data_dir / 'windows').glob('*.lock'):
        if path.stem == str(current_pid):
            continue
        try:
            with path.open('r+b') as handle:
                handle.seek(1)
                if handle.read(1) == b'C':
                    continue
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            return True
    return False


def other_window_locks_held(data_dir: Path, current_pid: int) -> bool:
    """Include windows that are closing but still hold their profile lock."""
    if os.name != 'nt':
        return False
    from .workdir import _byte_lock_held

    return any(path.stem != str(current_pid) and _byte_lock_held(path)
               for path in (data_dir / 'windows').glob('*.lock'))


def mark_window_closing(handle, closing: bool):
    if handle and not handle.closed:
        handle.seek(1)
        handle.write(b'C' if closing else b'A')
        handle.flush()
        handle.seek(0)


def _set_windows_app_id():
    """Identify the product to Explorer before creating any native windows."""
    setter = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
    setter.argtypes = [ctypes.c_wchar_p]
    setter.restype = ctypes.c_long
    from .oem import app_user_model_id
    result = setter(app_user_model_id())
    if result < 0:
        raise OSError(f'Cannot set taskbar application identity: {result}')


class DesktopBridge:
    def set_brand_name(self, name):
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ValueError('工作台名称无效')
        if self._window is not None:
            self._window.set_title(name.strip())

    def __init__(self, has_other_windows=None, lock_lifecycle=None, mark_closing=None,
                 has_other_window_locks=None):
        self._window = None
        self._has_other_windows = has_other_windows or (lambda: False)
        self._has_other_window_locks = has_other_window_locks or self._has_other_windows
        self._lock_lifecycle = lock_lifecycle or nullcontext
        self._mark_closing = mark_closing or (lambda closing: None)
        self._closing = False
        self._allow_close = False
        self._service_stopped = False
        self._service_detached = False
        self._installing_update = False
        self._restart_requested = False
        self._save_issues = []
        self._browser_host = None
        self._studio_windows = {}
        self._studio_lock = threading.Lock()

    def show_platform_browser(self):
        if self._browser_host is None:
            raise RuntimeError('平台页面尚未准备好，请稍后重试。')
        return self._browser_host.show()

    def set_save_issues(self, issues):
        if not isinstance(issues, list) or len(issues) > 20 or any(not isinstance(item, str) or len(item) > 600 for item in issues):
            raise ValueError('保存状态无效')
        self._save_issues = list(issues)
        return {'status': 'recorded'}

    def _close_error(self, exc):
        message = f'无法退出{app_name()}后台。\n\n{exc}\n\n窗口仍保持打开，请稍后重试。'
        if os.name == 'nt':
            ctypes.windll.user32.MessageBoxW(None, message, app_name(), 0x10)
        elif sys.stderr:
            print(message, file=sys.stderr)

    def _background_exit_notice(self):
        message = ('工作台窗口将关闭，但后台进程未能结束。\n\n'
                   '请在任务管理器中核对并结束本次工作台进程，再重新打开。')
        if os.name == 'nt':
            ctypes.windll.user32.MessageBoxW(None, message, app_name(), 0x30)
        elif sys.stderr:
            print(message, file=sys.stderr)

    def _perform_close(self):
        with self._lock_lifecycle():
            if not self._has_other_windows():
                try:
                    result = stop_service_for_exit(stop_service)
                except Exception:
                    result = {'status': 'stopping'}
                if result.get('status') != 'stopped':
                    try:
                        result = force_stop_service_for_exit()
                    except Exception:
                        # Unverified processes stay untouched, but a broken
                        # service must never veto closing the desktop window.
                        result = {'status': 'window_closed', 'background_stopped': False}
                        self._service_detached = True
                self._service_stopped = result.get('status') == 'stopped'
            else:
                result = {'status': 'window_closed'}
        self._allow_close = True
        if self._service_detached:
            self._background_exit_notice()
        with self._studio_lock:
            studios = list(self._studio_windows.values())
        for studio in studios:
            studio.destroy()
        self._window.destroy()
        return result

    def _stop_then_close(self):
        try:
            self._perform_close()
        except Exception as exc:
            self._closing = False
            try:
                self._mark_closing(False)
            except (OSError, ValueError):
                pass
            self._close_error(exc)

    def on_closing(self):
        """Treat the native X like the explicit exit action."""
        if self._allow_close:
            return True
        if self._closing:
            return False
        try:
            # Closing runs synchronously on WinForms' UI thread. Never evaluate
            # JavaScript here: WebView2 needs that same thread for its reply.
            save_issues = self._save_issues
            save_notice = ('\n\n以下内容未能确认保存：\n' + '\n'.join(save_issues)) if save_issues else ''
            approved = self._window.create_confirmation_dialog(
                '退出' + app_name(),
                '如果这是最后一个工作台窗口，后台服务将停止，未完成的扫描、制作和 WorkBuddy 任务将中断。'
                + ('\n未结束的官方页面也会关闭，上传或未保存内容可能丢失。' if getattr(getattr(self._browser_host, 'manual_workspace', None), 'surfaces', {}) else '')
                + save_notice + '\n\n确定关闭此窗口吗？',
            )
            if not approved:
                return False
            self._mark_closing(True)
            self._closing = True
            threading.Thread(target=self._stop_then_close, name='superip-desktop-exit', daemon=True).start()
            return False
        except Exception as exc:
            self._closing = False
            try:
                self._mark_closing(False)
            except (OSError, ValueError):
                pass
            self._close_error(exc)
            return False

    def open_edit_studio(self, url):
        import re
        import webview
        from urllib.parse import urlsplit, parse_qs
        target = urlsplit(url)
        query = parse_qs(target.query)
        if (target.scheme != "http" or target.hostname != "127.0.0.1" or not target.port or
                target.username or target.password or target.path != "/open" or target.fragment or
                set(query) != {"key", "to"} or not re.fullmatch(r"[a-f0-9]{64}", query["key"][0]) or
                not re.fullmatch(r"/projects/[a-zA-Z0-9_-]+", query["to"][0])):
            raise ValueError("剪辑工程地址无效。")
        with self._studio_lock:
            existing = self._studio_windows.get(url)
            if existing:
                existing.restore()
                existing.show()
                return True
            window = webview.create_window("可视化剪辑", url, width=1280, height=800, min_size=(900, 600))
            self._studio_windows[url] = window
        def forget():
            with self._studio_lock:
                self._studio_windows.pop(url, None)
        window.events.closed += forget
        def localize():
            try:
                window.evaluate_js(
                    "if (location.hostname === '127.0.0.1' && !localStorage.getItem('openfilm.language')) {"
                    "localStorage.setItem('openfilm.language','zh-CN'); location.reload(); }")
            except Exception:
                # The user may already have closed the editor during its first navigation.
                return
        window.events.loaded += localize
        return True

    def open_community_api_keys(self):
        """Only the fixed public application URL. No key or credentials in the link."""
        url = "https://workbuddy.taoofagi.com/api-keys/"
        try:
            if os.name=="nt":
                os.startfile(url)
                return True
            import webbrowser
            return webbrowser.open_new_tab(url)
        except OSError:
            return False

    def open_motiongit(self, page):
        """Only open official destinations in the system browser, never navigate the workbench."""
        destinations = {
            "all": "https://motiongit.com/templates?lang=zh",
            "portrait": "https://motiongit.com/templates?shape=portrait&lang=zh",
            "landscape": "https://motiongit.com/templates?shape=landscape&lang=zh",
            "guide": "https://motiongit.com/ai?lang=zh",
            "clients": "https://motiongit.com/clients?lang=zh",
        }
        if not isinstance(page, str) or page not in destinations:
            return False
        try:
            if os.name == "nt":
                os.startfile(destinations[page])
                return True
            import webbrowser
            return webbrowser.open_new_tab(destinations[page])
        except OSError:
            return False

    def choose_directory(self):
        import webview
        selected = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        return str(selected[0]) if selected else None

    def export_diagnostics(self, browser_events=None):
        """Works even when the local HTTP service or cloud account service is down."""
        import json
        import webview
        from .support_diagnostics import SupportDiagnostics
        report = SupportDiagnostics(Settings.from_env().data_dir).report()
        report['browser_events'] = [SupportDiagnostics.clean(value) for value in browser_events[-100:]
                                    if isinstance(value, dict)] if isinstance(browser_events, list) else []
        name = '工作台-诊断日志-' + report['report_id'][:12] + '.json'
        selected = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name)
        if not selected:
            return {'status': 'cancelled'}
        destination = Path(selected if isinstance(selected, str) else selected[0])
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.superip-diagnostics-',
                                             mode='w', encoding='utf-8', delete=False) as output:
                temporary = Path(output.name)
                json.dump(report, output, ensure_ascii=False, indent=2)
            os.replace(temporary, destination)
        except OSError:
            raise RuntimeError('日志未能保存，请检查保存位置和磁盘空间后重试。') from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return {'status': 'saved'}

    def export_support_bundle(self, browser_events=None, execution_id=None, scope=None, identifier=None):
        """One packet; old scope arguments are compatibility hints, not filters."""
        import webview
        from .diagnostics.bundle import DiagnosticBundle
        from .diagnostics.offline import data_root
        selected = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=DiagnosticBundle.filename())
        if not selected:
            return {'status': 'cancelled'}
        destination = Path(selected if isinstance(selected, str) else selected[0])
        from .diagnostics.export_request import request_packet
        root = data_root()
        if scope=='full-task-files':
            from .diagnostics.export_request import save_task_packet
            result=save_task_packet(root,local_url(),destination,browser_events,identifier)
        else:
            raw = request_packet(root, local_url(), browser_events, identifier)
            result = DiagnosticBundle(root).save(destination, archive=raw)
        self._last_diagnostic_export = destination
        return result

    def reveal_support_bundle(self):
        destination = getattr(self, '_last_diagnostic_export', None)
        if destination is None or not destination.is_file():
            raise RuntimeError('故障资料文件不可用，请重新导出。')
        _select_windows_file(destination)
        return {'status': 'opened'}

    def export_sensitive_dump(self, execution_id):
        import webview
        from .diagnostics.native_dump import export_dump
        from .diagnostics.offline import data_root
        if os.name != 'nt' or ctypes.windll.user32.MessageBoxW(None,
            '内存转储可能包含账号凭据、稿件或其他内容，无法保证脱敏。请仅保存后交给可信支持人员。是否继续？',
            '保存敏感转储', 0x34) != 6:
            return {'status': 'cancelled'}
        selected = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename='工作台-敏感转储.dmp')
        if not selected:
            return {'status': 'cancelled'}
        output = Path(selected if isinstance(selected, str) else selected[0])
        return export_dump(data_root(), execution_id, output, acknowledged=True)

    def choose_media_file(self, kind="avatar"):
        import webview
        filters = ("音频 (*.wav;*.mp3;*.flac;*.m4a)", "所有文件 (*.*)") if kind == "voice" else ("视频 (*.mp4;*.mov;*.mkv;*.webm)", "所有文件 (*.*)")
        selected = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False, file_types=filters)
        return str(selected[0]) if selected else None

    def _owned_file(self, file_url):
        # The same authenticated service resolves ownership; JS never supplies
        # a local path or shell command.
        if not isinstance(file_url, str) or not file_url.startswith('/api/') or len(file_url) > 2048:
            raise RuntimeError('请选择工作台中已保存的文件。')
        if self._closing:
            raise RuntimeError('工作台正在退出，请稍后重试。')
        with httpx.Client(timeout=20, trust_env=False) as client:
            response = client.get(local_url() + '/api/local-files/location', params={'file_url': file_url})
            result = response.json()
        if response.status_code != 200:
            raise RuntimeError(result.get('error', {}).get('message', '无法定位制作文件。'))
        path = Path(result['path']).resolve()
        if not Path(result['path']).is_absolute() or not path.is_file():
            raise RuntimeError('文件已移动或删除，请刷新后重试。')
        return path, result['name']

    def save_output_file(self, file_url):
        """Export an owned file through a native Save As dialog, without re-fetching media."""
        import webview
        path, name = self._owned_file(file_url)
        selected = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name)
        if not selected:
            return {'status': 'cancelled'}
        destination = Path(selected if isinstance(selected, str) else selected[0]).resolve()
        # Revalidate after the dialog: logout or cleanup may have happened meanwhile.
        path, _ = self._owned_file(file_url)
        if path == destination or destination.exists() and os.path.samefile(path, destination):
            return {'status': 'saved', 'path': str(path)}
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.superip-save-', delete=False) as output:
                temporary = Path(output.name)
                with path.open('rb') as source:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, destination)
        except OSError:
            raise RuntimeError('保存文件失败，请检查目标目录权限和磁盘空间后重试。') from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return {'status': 'saved', 'path': str(destination)}

    def open_output_location(self, file_url, action="reveal"):
        if action not in {"reveal", "directory"}:
            raise RuntimeError('请选择文件夹操作。')
        path, _ = self._owned_file(file_url)
        if os.name == 'nt':
            # Both directory entries must identify the exact preview, even
            # when intermediate renders and other versions share the folder.
            _select_windows_file(path)
        else:
            subprocess.Popen(['open', '-R', str(path)] if sys.platform == 'darwin'
                             else ['open' if sys.platform == 'darwin' else 'xdg-open', str(path.parent)])
        return {'status': 'opened'}

    def stop_service(self):
        self._mark_closing(True)
        self._closing = True
        try:
            return self._perform_close()
        except Exception:
            self._closing = False
            self._mark_closing(False)
            raise

    def restart_workbench(self):
        """Close the only window and service; main relaunches after lock release."""
        if self._closing:
            raise RuntimeError('工作台正在退出，请稍后重试。')
        if getattr(getattr(self._browser_host, 'manual_workspace', None), 'surfaces', {}):
            raise RuntimeError('请先结束官方页面，再重启工作台，以免中断上传或丢失未保存内容。')
        self._closing = True
        try:
            with self._lock_lifecycle():
                from .workdir import get_workdir_status, _update_in_progress

                status = get_workdir_status()
                if not status['requires_restart']:
                    raise RuntimeError('没有待生效的工作目录，请重新选择并保存。')
                if self._has_other_window_locks():
                    raise RuntimeError('其他工作台窗口仍在使用资料。请先关闭所有其他窗口，再点击重启。')
                if _update_in_progress(Path(status['data_dir'])):
                    raise RuntimeError('软件更新正在进行或已预约。请完成更新后再重启迁移工作目录。')
                result = stop_service(for_workdir=True)
                if result.get('status') != 'stopped':
                    raise RuntimeError('后台进程尚未退出，请稍后重试。')
                self._service_stopped = True
                self._restart_requested = True
                self._mark_closing(True)
                self._allow_close = True
            self._window.destroy()
            return {'status': 'restarting'}
        except Exception as exc:
            if self._service_stopped:
                # The backend cannot be restarted while this window still owns
                # the old data root. Keep the restart queued for the eventual
                # native close instead of leaving a dead window indefinitely.
                self._allow_close = True
                self._closing = False
                message = (f'后台已退出，但窗口未能自动关闭：{exc}。'
                           '请关闭当前窗口；窗口关闭后工作台会自动重新打开并迁移资料。')
                if os.name == 'nt':
                    ctypes.windll.user32.MessageBoxW(None, message, app_name(), 0x10)
                raise RuntimeError(message) from exc
            self._restart_requested = False
            self._allow_close = False
            self._closing = False
            try:
                self._mark_closing(False)
            except (OSError, ValueError):
                pass
            raise

    def install_update(self, version, directory=None):
        # The shared service performs authentication, validation and job checks.
        if self._closing:
            raise RuntimeError('工作台正在退出，请稍后重试。')
        # Official pages close with the native window once installation is
        # accepted. They require neither a separate end action nor a prompt.
        self._closing = True
        try:
            with self._lock_lifecycle():
                if self._has_other_window_locks():
                    raise RuntimeError('还有其他工作台窗口正在使用资料。请保存并关闭其他窗口后重试升级。')
                from .update_state import INSTALL_REQUEST_TIMEOUT
                with httpx.Client(timeout=INSTALL_REQUEST_TIMEOUT, trust_env=False) as client:
                    body = {'confirm': True, 'version': version, 'pause_connections': True}
                    if directory is not None:
                        body['directory'] = directory
                    response = client.post(local_url() + '/api/update/install', json=body)
                    result = response.json()
                if response.status_code != 202:
                    raise RuntimeError(result.get('error', {}).get('message', '暂时无法安装更新'))
                if result.get('state') != 'installing':
                    self._closing = False
                    return result
        except Exception:
            self._closing = False
            raise
        try:
            self._mark_closing(True)
            self._installing_update = True
            self._allow_close = True
            self._window.destroy()
            return result
        except Exception:
            # The helper may already be running. Keep the window available for
            # its result and let a later close use the shared shutdown decision.
            self._allow_close = False
            self._installing_update = False
            self._closing = False
            try:
                self._mark_closing(False)
            except (OSError, ValueError):
                pass
            raise


def finalize_window(data_dir: Path, window_lock, bridge, service_ready: bool):
    """Release this window, then stop the service if concurrent closes left none."""
    with lifecycle_lock(data_dir):
        if window_lock:
            window_lock.close()
        if not service_ready or (bridge and (bridge._installing_update or bridge._service_stopped or bridge._service_detached)):
            return
        if not other_windows_open(data_dir, os.getpid()):
            result = stop_service()
            if result.get('status') != 'stopped':
                raise RuntimeError('后台进程尚未退出')


def relaunch_desktop():
    """Run only after the old WebView, service, and window locks are gone."""
    from .workdir import isolated_data_dir_override

    frozen = getattr(sys, 'frozen', False)
    command = [sys.executable] if frozen else [sys.executable, '-m', 'superip', 'desktop']
    environment = os.environ.copy()
    if isolated_data_dir_override() is None:
        environment.pop('SUPERIP_DATA_DIR', None)
    environment.pop('SUPERIP_WEB_DIR', None)
    environment.pop('SUPERIP_STATIC_DIR', None)
    environment['SUPERIP_RESTART_AFTER_PID'] = str(os.getpid())
    if frozen:
        # PyInstaller 6.9+ treats same-executable children as workers unless
        # explicitly reset; this child must outlive the old desktop process.
        environment['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    subprocess.Popen(command, cwd=Path(sys.executable).resolve().parent if frozen else None,
                     env=environment, stdin=subprocess.DEVNULL, close_fds=True,
                     creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
                     start_new_session=os.name != 'nt')


def wait_for_restart_parent():
    """Let the old process release its WebView profile before migration."""
    # The bootloader has already consumed this flag; do not pass it on to the
    # service process or any later child.
    os.environ.pop('PYINSTALLER_RESET_ENVIRONMENT', None)
    raw_pid = os.environ.pop('SUPERIP_RESTART_AFTER_PID', None)
    if raw_pid is None:
        return
    try:
        pid = int(raw_pid)
        if not 0 < pid <= 0xffffffff or pid == os.getpid():
            raise ValueError()
    except ValueError:
        raise RuntimeError('自动重启的原窗口标识无效，请从桌面快捷方式重新打开工作台。') from None
    if os.name == 'nt':
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel.WaitForSingleObject.restype = ctypes.c_uint32
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:  # Parent exited before we opened it.
                return
            raise RuntimeError('无法确认原工作台窗口已退出，请从桌面快捷方式重新打开。')
        try:
            if kernel.WaitForSingleObject(handle, 45000) != 0:
                raise RuntimeError('等待原工作台退出超时，请从桌面快捷方式重新打开。')
        finally:
            kernel.CloseHandle(handle)
        return
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(.1)
    raise RuntimeError('等待原工作台退出超时，请重新打开。')


def main():
    if os.name == 'nt':
        os.environ['SUPERIP_EMBEDDED_BROWSER'] = '1'
        from .desktop_dpi import configure_windows_dpi
        configure_windows_dpi()
    window_lock = None
    mutex = None
    recovery_mutex = None
    data_dir = None
    bridge = None
    service_ready = False
    cleanup_ok = True
    startup_error = None
    startup_notice = None
    if os.name == 'nt' and getattr(sys, 'frozen', False):
        from .startup_notice import StartupNotice
        startup_notice = StartupNotice(app_name()).start()
    try:
        wait_for_restart_parent()
        from .runtime import wait_for_setup_exit
        wait_for_setup_exit()
        # Recovery runs before a data root can be opened. Protect the installed
        # binaries without pretending that this window owns a running service.
        recovery_mutex = installation_mutex('SuperIPWorkbenchRecovery')
        from .lifecycle_window import ensure_startup_location
        if startup_notice:
            startup_notice.update('正在检查作品保存位置，已有资料将保留。')
        if not ensure_startup_location():
            return
        mutex = installation_mutex()
        release_installation_mutex(recovery_mutex)
        recovery_mutex = None
        from .workdir import activate_pending_workdir
        directory_status = activate_pending_workdir(recover_on_failure=True)
        if directory_status.get('migration_failed'):
            message = directory_status['migration_notice']
            if os.name == 'nt':
                ctypes.windll.user32.MessageBoxW(None, message, app_name(), 0x30)
            elif sys.stderr:
                print(message, file=sys.stderr)
        data_dir = Settings.from_env().data_dir
        from .support_diagnostics import SupportDiagnostics
        from .diagnostics.events import install_logging
        desktop_diagnostics = SupportDiagnostics(data_dir, role='desktop')
        install_logging(desktop_diagnostics)
        desktop_diagnostics.record('desktop_started')
        failure = directory_status.get('migration_failure')
        if failure:
            desktop_diagnostics.record('workdir_migration_failed', request_id=failure['id'],
                                       code=failure['code'], stage=failure['stage'], severity='error')
        import atexit
        def close_diagnostics():
            desktop_diagnostics.record('desktop_stopped')
            desktop_diagnostics.close()
        atexit.register(close_diagnostics)
        if os.name == 'nt':
            try:
                _set_windows_app_id()
            except (AttributeError, OSError) as exc:
                if sys.stderr:
                    print(f'无法设置任务栏应用身份：{exc}', file=sys.stderr)
        import webview
        # pywebview otherwise silently cancels browser/player downloads.
        webview.settings['ALLOW_DOWNLOADS'] = True
        asset_root = (
            Path(sys._MEIPASS) / 'web'
            if getattr(sys, 'frozen', False)
            else Path(__file__).resolve().parents[2] / 'frontend' / 'public'
        )
        from .oem import icon_path
        brand_icon = icon_path(asset_root / 'brand' / 'superip.ico')
        with lifecycle_lock(data_dir):
            if startup_notice:
                startup_notice.update('正在准备本机服务，完成后将自动进入工作台。')
            url = f'{ensure_service()}/?app_version={__version__}'
            if Settings.from_env().data_dir != data_dir:
                raise RuntimeError('工作目录在启动期间发生变化，请重新打开工作台。')
            service_ready = True
            if os.name == 'nt':
                import msvcrt
                directory = data_dir / 'windows'
                directory.mkdir(parents=True, exist_ok=True)
                window_lock = (directory / f'{os.getpid()}.lock').open('w+b')
                window_lock.write(b'0A'); window_lock.flush(); window_lock.seek(0)
                msvcrt.locking(window_lock.fileno(), msvcrt.LK_NBLCK, 1)
            bridge = DesktopBridge(
                lambda: other_windows_open(data_dir, os.getpid()),
                lambda: lifecycle_lock(data_dir),
                lambda closing: mark_window_closing(window_lock, closing),
                lambda: other_window_locks_held(data_dir, os.getpid()),
            )
            bridge._window = webview.create_window(app_name(), url, js_api=bridge,
                                                  width=1280, height=840, min_size=(900, 620),
                                                  background_color='#F7F6F3')
            if startup_notice:
                bridge._window.events.loaded += startup_notice.close
            bridge._window.events.closing += bridge.on_closing
            if os.name == 'nt':
                from .browser_host_webview2 import NativeBrowserHost
                bridge._browser_host = NativeBrowserHost(bridge._window, data_dir, url.split('/?')[0])
                bridge._window.events.loaded += bridge._browser_host.attach
            if os.name == 'nt':
                from .diagnostics.native_events import install_webview
                install_webview(bridge._window, desktop_diagnostics)
        # Do not silently fall back to the deprecated IE renderer.
        profile = data_dir / 'webview-profile'
        webview.start(gui='edgechromium' if os.name == 'nt' else None,
                      private_mode=False, storage_path=str(profile),
                      icon=str(brand_icon) if brand_icon.is_file() else None)
    except Exception as exc:
        startup_error = exc
        if not (bridge and bridge._restart_requested):
            message = f'无法打开{app_name()}。\n\n{exc}'
            if not isinstance(exc, RuntimeError):
                message += '\n\n请确认已安装 Microsoft Edge WebView2 Runtime。'
            if os.name == 'nt':
                ctypes.windll.user32.MessageBoxW(None, message, app_name(), 0x10)
            elif sys.stderr:
                print(message, file=sys.stderr)
    finally:
        if startup_notice:
            startup_notice.close()
        if data_dir is not None:
            try:
                finalize_window(data_dir, window_lock, bridge, service_ready)
            except Exception as exc:
                cleanup_ok = False
                message = f'工作台窗口已关闭，但后台未能安全退出。\n\n{exc}\n\n请稍后重试或使用“退出工作台”。'
                if os.name == 'nt':
                    ctypes.windll.user32.MessageBoxW(None, message, app_name(), 0x10)
                elif sys.stderr:
                    print(message, file=sys.stderr)
        elif window_lock:
            window_lock.close()
        release_installation_mutex(mutex)
        release_installation_mutex(recovery_mutex)
    restarted = False
    if bridge and bridge._restart_requested and cleanup_ok:
        try:
            relaunch_desktop()
            restarted = True
        except Exception as exc:
            message = f'工作台已退出，但自动重新打开失败。\n\n{exc}\n\n请从桌面快捷方式手动打开{app_name()}。'
            if os.name == 'nt':
                ctypes.windll.user32.MessageBoxW(None, message, app_name(), 0x10)
            elif sys.stderr:
                print(message, file=sys.stderr)
            return 1
    return 0 if restarted or (startup_error is None and cleanup_ok) else 1
