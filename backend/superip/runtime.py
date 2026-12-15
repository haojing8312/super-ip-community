"""One local service per application data directory; explicit service shutdown."""
from __future__ import annotations

import asyncio
import json
import hashlib
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time

import httpx

from .config import Settings
from . import __version__

SERVICE_MUTEX = 'SuperIPWorkbenchService'


def service_instance_mutex(data_dir=None):
    root = data_dir or Settings.from_env().data_dir
    canonical = os.path.normcase(os.path.abspath(str(root)))
    digest = hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:24]
    return f'{SERVICE_MUTEX}-{digest}'


def service_data_dir_identity(data_dir):
    """Compare local service roots without publishing a user filesystem path."""
    canonical = os.path.normcase(os.path.abspath(str(data_dir)))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def installation_mutex(name='SuperIPWorkbenchRunning'):
    """Hold the returned handle until process/window exit; Inno checks these names."""
    if os.name != 'nt':
        return None
    import ctypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    from .oem import mutex_name
    handle = kernel.CreateMutexW(None, False, 'Local\\' + mutex_name(name))
    if not handle:
        raise RuntimeError('无法锁定工作台安装目录')
    return handle


def release_installation_mutex(handle):
    if handle:
        import ctypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle(handle)


def service_mutex_active(data_dir=None):
    """Check this data directory's service, ignoring other running profiles."""
    if os.name != 'nt':
        return False
    import ctypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenMutexW.restype = ctypes.c_void_p
    kernel.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenMutexW(0x00100000, False, 'Local\\' + service_instance_mutex(data_dir))
    if handle:
        kernel.CloseHandle(handle)
        return True
    # Only ERROR_FILE_NOT_FOUND proves that the mutex is absent.
    return ctypes.get_last_error() != 2


def named_installation_mutex_active(name):
    """Fail closed if any instance still holds installer files or connections."""
    if os.name != 'nt':
        return False
    import ctypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenMutexW.restype = ctypes.c_void_p
    kernel.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    from .oem import mutex_name
    handle = kernel.OpenMutexW(0x00100000, False, 'Local\\' + mutex_name(name))
    if handle:
        kernel.CloseHandle(handle)
        return True
    return ctypes.get_last_error() != 2


def wait_for_service_exit(timeout=60):
    deadline = time.monotonic() + timeout
    while service_mutex_active():
        if time.monotonic() >= deadline:
            return False
        time.sleep(.1)
    return True


def local_url():
    # Load the shared .env before the first health probe, including custom ports.
    Settings.from_env()
    from .tenant_binding import default_local_port
    port = int(os.environ.get('SUPERIP_LOCAL_PORT') or default_local_port())
    if not 1 <= port <= 65535:
        raise RuntimeError('本地服务端口无效')
    return f'http://127.0.0.1:{port}'


def health():
    try:
        response = httpx.get(local_url() + '/api/health', timeout=1, trust_env=False)
    except httpx.HTTPError:
        return None
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError('本地端口被其他程序占用，请关闭冲突程序或调整工作台端口。') from None
    if response.status_code != 200 or not isinstance(data, dict) or data.get('service') != 'super-ip-community':
        raise RuntimeError('本地端口被其他程序占用，请关闭冲突程序或调整工作台端口。')
    return data


def _metadata_path():
    return Settings.from_env().data_dir / 'service.json'


async def coordinate_service_shutdown(app, server, *, for_update=False, for_workdir=False):
    gate = app.state.update_gate
    async with gate.condition:
        await asyncio.wait_for(
            gate.condition.wait_for(lambda: not gate.preparing and gate.writers == 0), 45
        )
        if for_update:
            from .update_helper import windows_open
            from .update_trust import UpdateError
            if windows_open(app.state.settings.data_dir):
                raise UpdateError('windows_open', '工作台窗口仍然打开，请先保存并退出工作台后重试。')
            if named_installation_mutex_active('SuperIPWorkbenchTools'):
                raise UpdateError('tools_open', 'WorkBuddy 仍连接着工作台，请断开工作台连接后重试。')
            if app.state.updater.blockers():
                raise UpdateError('active_jobs', '还有任务正在运行，请等待任务完成后重试升级。')
        if for_workdir:
            from .workdir_tasks import restart_status, blocked_message
            from .update_trust import UpdateError
            tasks = restart_status(app)['tasks']
            if tasks:
                raise UpdateError('workdir_tasks_running', blocked_message(tasks))
        # The update helper accepts a backend already stopped by a normal X.
        # New installs and writes cannot enter while this decision is made.
        gate.shutting_down = True
        server.should_exit = True
        return 'stopping'


def run_service():
    wait_for_setup_exit()
    # Lifetime is the service process; Windows releases the handle on exit.
    from .workdir import service_startup_guard
    with service_startup_guard():
        settings = Settings.from_env()
        from .support_diagnostics import SupportDiagnostics
        from .diagnostics.events import install_logging
        from .diagnostics.service_streams import install as install_streams
        service_log = SupportDiagnostics(settings.data_dir)
        install_logging(service_log)
        install_streams(service_log)
        service_log.record('service_bootstrap')
        import atexit
        atexit.register(service_log.close)
        installation_mutex()
        installation_mutex(SERVICE_MUTEX)
        installation_mutex(service_instance_mutex(settings.data_dir))
        import uvicorn
        from fastapi import Request
        from fastapi.responses import JSONResponse
        from .app import create_app

        settings.data_dir.mkdir(parents=True, exist_ok=True)
        lock = (settings.data_dir / 'service.lock').open('a+b')
        try:
            lock.seek(0)
            if os.name == 'nt':
                import msvcrt
                if lock.read(1) == b'':
                    lock.write(b'0'); lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise RuntimeError('工作台后台已经运行。') from None
    metadata = _metadata_path()
    shutdown_secret = secrets.token_urlsafe(32)
    port = int(local_url().rsplit(':', 1)[1])
    # Bind before touching the runtime metadata so an unrelated process cannot be mistaken for this service.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == 'nt':
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(('127.0.0.1', port))
        sock.listen(128)
        app = create_app(settings, allow_workdir_changes=True)
        server = uvicorn.Server(uvicorn.Config(app, log_level='warning', access_log=False, timeout_graceful_shutdown=10))

        async def shutdown(request: Request):
            if not secrets.compare_digest(request.headers.get('x-superip-stop', ''), shutdown_secret):
                return JSONResponse(status_code=403, content={'error': {'code': 'invalid_service_key', 'message': '无法验证本地后台实例'}})
            try:
                status = await coordinate_service_shutdown(
                    app, server, for_update=request.headers.get('x-superip-update') == 'prepare',
                    for_workdir=request.headers.get('x-superip-workdir') == 'restart'
                )
            except TimeoutError:
                return JSONResponse(status_code=409, content={'error': {'code': 'update_busy', 'message': '升级准备尚未完成，请稍后重试'}})
            except Exception as exc:
                from .update_trust import UpdateError
                if not isinstance(exc, UpdateError):
                    raise
                return JSONResponse(status_code=409, content={'error': {'code': exc.code, 'message': exc.message}})
            return JSONResponse({'status': status})

        # Register before the static-file mount.
        from starlette.routing import Route
        app.router.routes.insert(0, Route('/api/service/shutdown', shutdown, methods=['POST']))
        metadata.write_text(json.dumps({'pid': os.getpid(), 'url': local_url(), 'stop_secret': shutdown_secret}), encoding='utf-8')
        if os.name != 'nt':
            metadata.chmod(0o600)
        server.run(sockets=[sock])
    finally:
        sock.close()
        try:
            current = json.loads(metadata.read_text(encoding='utf-8'))
            if current.get('stop_secret') == shutdown_secret:
                metadata.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        lock.close()


def stop_service(*, for_workdir=False):
    running = health()
    process = None
    try:
        try:
            try:
                meta = json.loads(_metadata_path().read_text(encoding='utf-8'))
            except FileNotFoundError:
                if running is None:
                    return {'status': 'stopped' if wait_for_service_exit() else 'stopping'}
                raise
            if (not isinstance(meta, dict) or meta.get('url') != local_url()
                    or type(meta.get('pid')) is not int or not 0 < meta['pid'] <= 0xffffffff
                    or not isinstance(meta.get('stop_secret'), str) or not meta['stop_secret']):
                raise ValueError('invalid service metadata')
            if os.name == 'nt':
                import ctypes
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.OpenProcess.restype = ctypes.c_void_p
                kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
                kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                kernel.CloseHandle.argtypes = [ctypes.c_void_p]
                process = kernel.OpenProcess(0x00100000, False, meta['pid'])
                if not process:
                    if not service_mutex_active():
                        return {'status': 'stopped'}
                    raise RuntimeError('无法确认后台进程状态，请稍后重试。')
                if running is None and kernel.WaitForSingleObject(process, 0) == 0:
                    return {'status': 'stopped' if wait_for_service_exit() else 'stopping'}
            # A blocked health handler need not block the async shutdown route.
            headers = {'x-superip-stop': meta['stop_secret']}
            if for_workdir:
                headers['x-superip-workdir'] = 'restart'
            response = httpx.post(local_url() + '/api/service/shutdown', headers=headers, timeout=65, trust_env=False)
        except (OSError, ValueError, KeyError, httpx.HTTPError):
            raise RuntimeError('无法验证或连接此后台实例，请从启动它的工作台退出。') from None
        if for_workdir and response.status_code == 409:
            error = response.json().get('error', {})
            if error.get('code') == 'workdir_tasks_running':
                raise RuntimeError(error['message'])
        if response.status_code != 200:
            raise RuntimeError('后台实例验证失败，未停止任何进程。')
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if health() is None:
                if process:
                    remaining = max(0, int((deadline - time.monotonic()) * 1000))
                    if kernel.WaitForSingleObject(process, remaining) != 0:
                        return {'status': 'stopping'}
                elif not wait_for_service_exit(max(0, deadline - time.monotonic())):
                    return {'status': 'stopping'}
                return {'status': 'stopped'}
            time.sleep(.1)
        return {'status': 'stopping'}
    finally:
        if process:
            kernel.CloseHandle(process)


def stop_service_for_exit(stop, *, timeout=8):
    """Bound desktop exit independently of an unresponsive HTTP shutdown."""
    done, outcome = threading.Event(), {}

    def run():
        try:
            outcome['result'] = stop()
        except Exception as exc:
            outcome['error'] = exc
        finally:
            done.set()

    threading.Thread(target=run, name='superip-desktop-stop', daemon=True).start()
    if not done.wait(timeout):
        return {'status': 'stopping'}
    if 'error' in outcome:
        raise outcome['error']
    return outcome['result']


def force_stop_service_for_exit():
    """An explicit desktop exit may stop only this verified service lifetime."""
    if os.name != 'nt' or not getattr(sys, 'frozen', False):
        raise RuntimeError('无法确认后台进程，未结束其他程序。')
    from .update_processes import NativeProcessProbe
    import psutil

    settings = Settings.from_env()
    metadata = _metadata_path()
    raw = metadata.read_bytes()
    meta = json.loads(raw)
    url = local_url()
    if (not isinstance(meta, dict) or meta.get('url') != url
            or type(meta.get('pid')) is not int or not 0 < meta['pid'] <= 0xffffffff):
        raise RuntimeError('无法确认后台进程，未结束其他程序。')
    probe = NativeProcessProbe(settings.data_dir, int(url.rsplit(':', 1)[1]), pids=[meta['pid']])
    processes = probe.collect(Path(sys.executable).resolve().parent, command='serve')
    try:
        if len(processes) != 1 or processes[0].identity.pid != meta['pid']:
            raise RuntimeError('无法确认后台进程，未结束其他程序。')
        process = processes[0]
        if process.exited():
            return {'status': 'stopped'}
        # Capture descendants while the verified native handle still identifies
        # the parent. psutil keeps each child's creation time and checks PID reuse
        # before kill; never kill by executable name or a later PID-only snapshot.
        parent = psutil.Process(process.identity.pid)
        children = parent.children(recursive=True)
        if metadata.read_bytes() != raw or process.exited():
            raise RuntimeError('后台进程已变化，请重新退出。')
        process.terminate_verified()
        if not process.wait(5):
            raise RuntimeError('后台进程尚未结束。')
        for child in reversed(children):
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(children, timeout=5)
        if alive:
            raise RuntimeError('部分后台任务尚未结束。')
        return {'status': 'stopped', 'forced': True}
    finally:
        for process in processes:
            process.close()


def _existing_service_url():
    running = health()
    if running is None:
        return None
    if running.get('version') != __version__:
        version = running.get('version') or '未知版本'
        raise RuntimeError(f'当前后台为 {version}，此客户端为 {__version__}。请先保存正在编辑的内容，退出旧版本工作台后台，再重新打开。系统没有自动停止旧任务。')
    from .workdir import isolated_data_dir_override
    expected_mode = 'environment' if isolated_data_dir_override() else 'managed'
    expected_root = service_data_dir_identity(Settings.from_env().data_dir)
    if (running.get('data_dir_identity') != expected_root
            or running.get('workdir_mode') != expected_mode):
        raise RuntimeError('本地端口已有同版本的其他工作目录或隔离后台。请先安全退出那个后台，再从桌面重新打开工作台；当前任务不会被自动停止。')
    return local_url()


def update_install_pending(data_dir=None):
    updates = (data_dir or Settings.from_env().data_dir) / 'updates'
    try:
        from .update_state import read_result
        result = read_result(updates)
        request = json.loads((updates / 'install.json').read_text(encoding='utf-8'))
        from .oem import matches_update_source
        return (result.get('status') == 'pending' and matches_update_source(request, __version__)
                and time.time() - (updates / 'install.json').stat().st_mtime < 1200)
    except (OSError, ValueError, TypeError):
        return False


def wait_for_setup_exit(timeout=30):
    # The installer's post-install launch can precede its own final process exit.
    # Wait for file replacement to finish before starting the new executable.
    deadline = time.monotonic() + timeout
    while named_installation_mutex_active('SuperIPWorkbenchSetup'):
        if time.monotonic() >= deadline:
            raise RuntimeError('软件安装仍在进行，请等待安装完成后重新打开工作台。')
        time.sleep(.1)


def ensure_service():
    wait_for_setup_exit()
    settings = Settings.from_env()
    if update_install_pending(settings.data_dir):
        raise RuntimeError('正在升级工作台，请等待安装完成后再打开。')
    existing = _existing_service_url()
    if existing:
        return existing
    settings = Settings.from_env()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    if getattr(sys, 'frozen', False):
        binary = Path(sys.executable).parent / 'superip-cli.exe'
        command = [str(binary), 'serve']
        env['SUPERIP_WEB_DIR'] = str(Path(sys._MEIPASS) / 'web')
    else:
        command = [sys.executable, '-m', 'superip', 'serve']
    # CREATE_NO_WINDOW works for both python.exe and the packaged console CLI.
    # DETACHED_PROCESS would make Windows ignore CREATE_NO_WINDOW.
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    from .support_diagnostics import SupportDiagnostics
    startup_log = SupportDiagnostics(settings.data_dir, role='desktop')
    startup_log.record('service_launch_started')
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=flags, env=env, close_fds=True,
                                   start_new_session=os.name != 'nt')
    except OSError as exc:
        startup_log.record('service_launch_failed', error_type=type(exc).__name__, severity='error')
        startup_log.close()
        raise
    # Include cold initialisation of the original workbench and local database.
    for _ in range(600):
        existing = _existing_service_url()
        if existing:
            startup_log.record('service_launch_succeeded', pid=process.pid)
            startup_log.close()
            return existing
        if process.poll() is not None:
            # Another concurrent launcher may have won the exclusive lock.
            time.sleep(.3)
            existing = _existing_service_url()
            if existing:
                startup_log.record('service_launch_reused', pid=process.pid)
                startup_log.close()
                return existing
            startup_log.record('service_launch_failed', exit_code=process.returncode, severity='error')
            startup_log.close()
            raise RuntimeError('工作台后台未能启动，请重新打开；仍失败可用诊断工具导出故障资料。')
        time.sleep(.1)
    startup_log.record('service_launch_timeout', severity='error')
    startup_log.close()
    raise RuntimeError('工作台启动超时，请稍后重新打开。')
