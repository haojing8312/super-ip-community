"""Verified process lifetimes for idle MCP release and explicit desktop exit.

Only PID + creation FILETIME resources are registered; no files, services, host
applications, or process trees are registered. The installer must separately
recheck its mutex immediately before replacement because a host may reconnect.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass, field
import json
import hashlib
import os
from pathlib import Path
import subprocess
import socket
import time


def connection_release_message(reason):
    return f"{reason}\n请等待任务结束，保存并完全退出WorkBuddy等软件，再点“重试升级”。"


class ProcessReleaseError(RuntimeError):
    def __init__(self, code, message):
        if code in {"connection_busy", "connection_process_unknown", "connection_process_scope_unknown",
                    "connection_process_missing", "connection_process_activity_unknown",
                    "connection_shutdown_failed", "connection_shutdown_timeout"}:
            message = connection_release_message(message)
        self.code, self.message = code, message
        super().__init__(message)


def _unsafe():
    return ProcessReleaseError("connection_process_unknown", "无法确认占用工作台的外部软件，暂时无法自动断开连接。")


def _canonical(path):
    return os.path.normcase(str(Path(path).resolve()))


def registered_target(target):
    from .update_helper import registered_target as verify
    verify(target)


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    started: int
    image: str
    parent_pid: int = 0
    session: int = 0
    owner: str = field(default="", repr=False)
    scope: str = field(default="", repr=False)


def _key(identity):
    return identity.pid, identity.started


def _scope_unknown():
    return ProcessReleaseError("connection_process_scope_unknown", "无法确认外部软件连接的是哪个工作台，暂时无法自动断开连接。")


def verified_scope(selected, cwd, started, install_dir, data_dir, expected_port):
    """Resolve only a stable, evidenced startup scope; never expose raw env."""
    try:
        from .workdir import isolated_data_dir_override, _read_pointer, _pointer_path
        local = selected.get("LOCALAPPDATA")
        if not isinstance(local, str) or not Path(local).is_absolute():
            raise ValueError()
        default = (Path(local) / "SuperIPWorkbench").resolve()
        from .oem import profile
        from .tenant_binding import profile_root, default_local_port
        installed_oem = profile(install_dir)
        if installed_oem:
            default = profile_root(default, installed_oem["control_origin"], installed_oem["tenant_id"])
        raw = selected.get("SUPERIP_DATA_DIR")
        if raw and (not isinstance(raw, str) or not Path(raw).is_absolute()):
            raise ValueError()
        override = isolated_data_dir_override(default, environment=selected)
        if override:
            actual = override
        else:
            pointer_path = _pointer_path(default)
            if pointer_path.exists() and pointer_path.stat().st_mtime_ns // 100 + 116444736000000000 > started:
                raise ValueError()
            pointer = _read_pointer(default)
            if pointer.get("pending_directory"):
                raise ValueError()
            actual = Path(pointer["active_data_dir"])
            if raw and _canonical(raw) == _canonical(default) and _canonical(actual) != _canonical(default):
                # Older live adapters respect an explicit default override;
                # newer workdir code ignores it. Disk metadata cannot prove
                # which semantics an already-running PID loaded.
                raise ValueError()
        raw_port = selected.get("SUPERIP_LOCAL_PORT")
        port = int(raw_port or (33721 + int(hashlib.sha256(installed_oem["installation_id"].encode()).hexdigest()[:8], 16) % 26000 if installed_oem else 33720))
        if not 1 <= port <= 65535:
            raise ValueError()
        if _canonical(actual) != _canonical(data_dir) or port != expected_port:
            return None
        # dotenv may load at startup from the installation or working directory.
        # Missing environment evidence is never reconstructed from a file that
        # could now differ from the adapter's startup configuration.
        candidates = [Path(install_dir) / ".env"]
        cwd = Path(cwd)
        if not cwd.is_absolute():
            raise ValueError()
        for directory in (cwd, *cwd.parents):
            candidate = directory / ".env"
            if candidate.is_file():
                candidates.append(candidate)
                break
        for path in set(candidates):
            if not path.exists():
                continue
            if path.stat().st_mtime_ns // 100 + 116444736000000000 > started:
                raise ValueError()
            from dotenv import dotenv_values
            values = dotenv_values(path, interpolate=False)
            affects_unknown = any(key in values and key not in selected for key in ("SUPERIP_DATA_DIR", "SUPERIP_LOCAL_PORT"))
            del values
            if affects_unknown:
                raise ValueError()
        return hashlib.sha256((_canonical(actual) + "\0" + str(port)).encode("utf-8")).hexdigest()
    except ProcessReleaseError:
        raise
    except Exception:
        raise _scope_unknown() from None


def tcp_busy(connections, expected_port, *, pid=None):
    """Exclude only reciprocal same-PID Windows asyncio wake-up socket pairs."""
    pending = []
    for connection in connections:
        if connection.status == "LISTEN":
            continue
        if getattr(connection, "pid", pid) not in (None, pid):
            return True
        if connection.status != "ESTABLISHED":
            return True
        try:
            local, remote = tuple(connection.laddr)[:2], tuple(connection.raddr)[:2]
            family, kind = connection.family, connection.type
            loopback = "127.0.0.1" if family == socket.AF_INET else "::1" if family == socket.AF_INET6 else None
            if (kind != socket.SOCK_STREAM or not loopback or len(local) != 2 or len(remote) != 2
                    or local[0] != loopback or remote[0] != loopback or local == remote
                    or expected_port in (local[1], remote[1])):
                return True
            pending.append((family, kind, local, remote))
        except (AttributeError, TypeError, ValueError):
            return True
    while pending:
        family, kind, local, remote = pending.pop()
        reverse = (family, kind, remote, local)
        if reverse not in pending:
            return True
        pending.remove(reverse)
    return False


class NativeProcess:
    def __init__(self, identity, handle, kernel):
        self.identity, self.handle, self.kernel = identity, handle, kernel

    def exited(self):
        status = self.kernel.WaitForSingleObject(self.handle, 0)
        if status == 0:
            return True
        if status == 258:
            return False
        raise _unsafe()

    def wait(self, seconds):
        status = self.kernel.WaitForSingleObject(self.handle, max(0, int(seconds * 1000)))
        if status not in (0, 258):
            raise _unsafe()
        return status == 0

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    def terminate_verified(self):
        """Only a revalidated plan may request this limited adapter fallback."""
        if self.exited():
            return False
        handle = self.kernel.OpenProcess(0x1000 | 0x100000 | 0x1, False, self.identity.pid)
        if not handle:
            if self.exited():
                return False
            raise _unsafe()
        try:
            created, exited, kernel, user = (w.FILETIME() for _ in range(4))
            if not self.kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
                raise _unsafe()
            started = created.dwLowDateTime | created.dwHighDateTime << 32
            size, image = w.DWORD(32768), ctypes.create_unicode_buffer(32768)
            if (started != self.identity.started
                    or not self.kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size))
                    or _canonical(image.value) != _canonical(self.identity.image)):
                raise _unsafe()
            if self.exited():
                return False
            if not self.kernel.TerminateProcess(handle, 0):
                raise ProcessReleaseError("connection_shutdown_failed", "外部软件与工作台的后台连接未能自动关闭。")
            return True
        finally:
            self.kernel.CloseHandle(handle)


class NativeProcessProbe:
    """CIM command line plus native image, token owner, session and lifetime.

    MCP release scans the fixed superip-cli.exe image name. Explicit desktop
    exit narrows a serve lookup to its metadata PID; both verify the executable,
    native lifetime, owner, session, command and data scope before termination.
    """
    def __init__(self, data_dir, expected_port, *, pids=None):
        if os.name != "nt":
            raise _unsafe()
        self.pids = pids
        if type(expected_port) is not int or not 1 <= expected_port <= 65535:
            raise _unsafe()
        self.data_dir, self.port = Path(data_dir).resolve(), expected_port
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        k, a, s = self.kernel, self.advapi, self.shell
        k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
        k.CloseHandle.argtypes, k.CloseHandle.restype = [w.HANDLE], w.BOOL
        k.GetCurrentProcess.restype = w.HANDLE
        k.GetProcessTimes.argtypes = [w.HANDLE, *([ctypes.POINTER(w.FILETIME)] * 4)]
        k.GetProcessTimes.restype = w.BOOL
        k.QueryFullProcessImageNameW.argtypes, k.QueryFullProcessImageNameW.restype = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)], w.BOOL
        k.ProcessIdToSessionId.argtypes, k.ProcessIdToSessionId.restype = [w.DWORD, ctypes.POINTER(w.DWORD)], w.BOOL
        k.WaitForSingleObject.argtypes, k.WaitForSingleObject.restype = [w.HANDLE, w.DWORD], w.DWORD
        k.TerminateProcess.argtypes, k.TerminateProcess.restype = [w.HANDLE, w.UINT], w.BOOL
        k.LocalFree.argtypes, k.LocalFree.restype = [ctypes.c_void_p], ctypes.c_void_p
        a.OpenProcessToken.argtypes, a.OpenProcessToken.restype = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)], w.BOOL
        a.GetTokenInformation.argtypes, a.GetTokenInformation.restype = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)], w.BOOL
        a.ConvertSidToStringSidW.argtypes, a.ConvertSidToStringSidW.restype = [ctypes.c_void_p, ctypes.POINTER(w.LPWSTR)], w.BOOL
        s.CommandLineToArgvW.argtypes, s.CommandLineToArgvW.restype = [w.LPCWSTR, ctypes.POINTER(ctypes.c_int)], ctypes.POINTER(w.LPWSTR)
        self.owner = self._owner(k.GetCurrentProcess())
        self.session = self._session(os.getpid())

    def _scope(self, pid, started, install_dir):
        """Select only scope keys; unsupported/private environment reads abort."""
        try:
            import psutil
            process = psutil.Process(pid)
            environment = process.environ()
            selected = {}
            for name, value in environment.items():
                upper = name.upper()
                if upper in ("SUPERIP_DATA_DIR", "SUPERIP_LOCAL_PORT", "LOCALAPPDATA"):
                    if upper in selected and selected[upper] != value:
                        raise ValueError()
                    selected[upper] = value
            del environment
            cwd = Path(process.cwd())
            return verified_scope(selected, cwd, started, install_dir, self.data_dir, self.port)
        except ProcessReleaseError:
            raise
        except Exception:
            raise _scope_unknown() from None

    def _owner(self, handle):
        token = w.HANDLE()
        if not self.advapi.OpenProcessToken(handle, 8, ctypes.byref(token)):
            raise _unsafe()
        try:
            size = w.DWORD()
            self.advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
            if not 0 < size.value < 65536:
                raise _unsafe()
            data = ctypes.create_string_buffer(size.value)
            if not self.advapi.GetTokenInformation(token, 1, data, size.value, ctypes.byref(size)):
                raise _unsafe()
            sid = ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0]
            text = w.LPWSTR()
            if not self.advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
                raise _unsafe()
            try:
                return text.value
            finally:
                self.kernel.LocalFree(text)
        finally:
            self.kernel.CloseHandle(token)

    def _session(self, pid):
        value = w.DWORD()
        if not self.kernel.ProcessIdToSessionId(pid, ctypes.byref(value)):
            raise _unsafe()
        return value.value

    def argv(self, command):
        if not isinstance(command, str) or not command or len(command) > 32768:
            raise _unsafe()
        count = ctypes.c_int()
        values = self.shell.CommandLineToArgvW(command, ctypes.byref(count))
        if not values:
            raise _unsafe()
        try:
            return [values[index] for index in range(count.value)]
        finally:
            self.kernel.LocalFree(values)

    def _snapshot(self):
        query = "Name='superip-cli.exe'"
        if self.pids is not None:
            if not self.pids or any(type(pid) is not int or pid <= 0 for pid in self.pids):
                raise _unsafe()
            query = " OR ".join(f"ProcessId={pid}" for pid in self.pids)
        script = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new(); "
                  f"@(Get-CimInstance Win32_Process -Filter \"{query}\" | "
                  "Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine,SessionId,"
                  "@{Name='Started';Expression={$_.CreationDate.ToUniversalTime().ToFileTimeUtc()}}) | ConvertTo-Json -Depth 4 -Compress")
        binary = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            result = subprocess.run([str(binary), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode or len(result.stdout) > 1024 * 1024:
                raise ValueError()
            rows = json.loads(result.stdout.decode("utf-8-sig"))
            if isinstance(rows, dict):
                rows = [rows]
            if not isinstance(rows, list) or len(rows) > 128 or any(not isinstance(row, dict) for row in rows):
                raise ValueError()
            return rows
        except (OSError, subprocess.SubprocessError, ValueError, UnicodeError):
            raise _unsafe() from None

    def collect(self, install_dir, *, command="mcp"):
        if command not in {"mcp", "serve"} or (command == "serve" and not self.pids):
            raise _unsafe()
        expected = _canonical(Path(install_dir) / "superip-cli.exe")
        processes = []
        try:
            for row in self._snapshot():
                pid = row.get("ProcessId")
                if type(pid) is not int or pid <= 0:
                    raise _unsafe()
                # The frozen preparation CLI has this same executable name.
                # It is the checker, never an adapter candidate to shut down.
                if pid == os.getpid():
                    continue
                handle = self.kernel.OpenProcess(0x1000 | 0x100000, False, pid)
                if not handle:
                    if ctypes.get_last_error() == 87:  # Process exited during enumeration.
                        continue
                    raise _unsafe()
                keep = False
                try:
                    size = w.DWORD(32768)
                    image = ctypes.create_unicode_buffer(size.value)
                    if not self.kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
                        raise _unsafe()
                    if _canonical(image.value) != expected:
                        continue
                    argv = self.argv(row.get("CommandLine"))
                    if (len(argv) != 2 or not Path(argv[0]).is_absolute()
                            or _canonical(argv[0]) != expected or argv[1] != command):
                        # Known service/CLI invocations are never shutdown candidates.
                        if len(argv) >= 2 and argv[1] != command:
                            continue
                        raise _unsafe()
                    owner, session = self._owner(handle), self._session(pid)
                    if owner != self.owner or session != self.session:
                        raise _unsafe()
                    created, exited, kernel, user = (w.FILETIME() for _ in range(4))
                    if not self.kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
                        raise _unsafe()
                    started = created.dwLowDateTime | created.dwHighDateTime << 32
                    reported_start = row.get("Started")
                    if (not started or type(reported_start) is not int or started // 10 != reported_start // 10
                            or row.get("SessionId") != session):
                        raise _unsafe()
                    scope = self._scope(pid, started, install_dir)
                    if scope is None:  # A proven different profile is never selected.
                        continue
                    if self.kernel.WaitForSingleObject(handle, 0) == 0:
                        continue
                    identity = ProcessIdentity(pid, started, image.value, row.get("ParentProcessId", 0), session, owner, scope)
                    processes.append(NativeProcess(identity, handle, self.kernel))
                    keep = True
                finally:
                    if not keep:
                        self.kernel.CloseHandle(handle)
            if not processes:
                raise ProcessReleaseError("connection_process_missing", "外部软件仍在占用工作台，暂时无法自动断开连接。")
            return processes
        except Exception:
            for process in processes:
                process.close()
            raise

    def revalidate(self, processes, install_dir):
        if all(process.exited() for process in processes):
            return
        fresh = self.collect(install_dir)
        try:
            expected = {process.identity for process in processes if not process.exited()}
            if {process.identity for process in fresh if not process.exited()} != expected:
                raise _unsafe()
        finally:
            for process in fresh:
                process.close()

    def busy(self, processes):
        """Activity evidence only; never retain or report network endpoints."""
        try:
            import psutil
            for process in processes:
                if process.exited():
                    continue
                connections = psutil.Process(process.identity.pid).net_connections(kind="tcp")
                busy = tcp_busy(connections, self.port, pid=process.identity.pid)
                del connections
                if busy:
                    return True
            return False
        except Exception:
            raise ProcessReleaseError("connection_process_activity_unknown", "无法检查外部软件的连接活动，暂时无法自动断开连接。") from None


class UniqueProcess(ctypes.Structure):
    _fields_ = [("pid", w.DWORD), ("started", w.FILETIME)]


class ProcessInfo(ctypes.Structure):
    _fields_ = [("process", UniqueProcess), ("app", w.WCHAR * 256), ("service", w.WCHAR * 64),
                ("type", ctypes.c_int), ("status", w.ULONG), ("session", w.DWORD), ("restartable", w.BOOL)]


class RestartManager:
    def __init__(self, identities):
        if os.name != "nt":
            raise _unsafe()
        self.dll, self.session, self.opened = ctypes.WinDLL("rstrtmgr"), w.DWORD(), False
        d = self.dll
        d.RmStartSession.argtypes = [ctypes.POINTER(w.DWORD), w.DWORD, w.LPWSTR]
        d.RmRegisterResources.argtypes = [w.DWORD, w.UINT, ctypes.c_void_p, w.UINT, ctypes.POINTER(UniqueProcess), w.UINT, ctypes.c_void_p]
        d.RmGetList.argtypes = [w.DWORD, ctypes.POINTER(w.UINT), ctypes.POINTER(w.UINT), ctypes.POINTER(ProcessInfo), ctypes.POINTER(w.DWORD)]
        d.RmShutdown.argtypes = [w.DWORD, w.ULONG, ctypes.c_void_p]
        d.RmEndSession.argtypes = [w.DWORD]
        for name in ("RmStartSession", "RmRegisterResources", "RmGetList", "RmShutdown", "RmEndSession"):
            getattr(d, name).restype = w.DWORD
        try:
            if d.RmStartSession(ctypes.byref(self.session), 0, ctypes.create_unicode_buffer(33)):
                raise _unsafe()
            self.opened = True
            resources = (UniqueProcess * len(identities))(*(
                UniqueProcess(i.pid, w.FILETIME(i.started & 0xFFFFFFFF, i.started >> 32)) for i in identities))
            # No file or service resources: RM can affect only approved lifetimes.
            if d.RmRegisterResources(self.session, 0, None, len(resources), resources, 0, None):
                raise _unsafe()
        except Exception:
            self.close()
            raise

    def affected(self):
        needed, count, reboot = w.UINT(), w.UINT(), w.DWORD()
        result = self.dll.RmGetList(self.session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reboot))
        for _ in range(4):
            if result == 0 and needed.value == 0:
                return []
            if result != 234 or not 0 < needed.value <= 256 or reboot.value:
                raise _unsafe()
            rows = (ProcessInfo * needed.value)()
            count.value = needed.value
            result = self.dll.RmGetList(self.session, ctypes.byref(needed), ctypes.byref(count), rows, ctypes.byref(reboot))
            if result == 0 and not reboot.value:
                return [{"pid": row.process.pid,
                         "started": row.process.started.dwLowDateTime | row.process.started.dwHighDateTime << 32,
                         "service": bool(row.service), "type": row.type} for row in rows[:count.value]]
        raise _unsafe()

    def shutdown(self):
        # RmForceShutdown is 0x1; it is deliberately never requested.
        result = self.dll.RmShutdown(self.session, 0, None)
        if result:
            error = ProcessReleaseError("connection_shutdown_failed", "外部软件与工作台的后台连接未能自动关闭。")
            error.system_code = int(result)
            raise error

    def close(self):
        if self.opened:
            self.dll.RmEndSession(self.session)
            self.opened = False


class ShutdownPlan:
    def __init__(self, install_dir, data_dir, expected_port, *, probe=None, manager_factory=None):
        self.target = Path(install_dir).resolve()
        self.probe = probe or NativeProcessProbe(data_dir, expected_port)
        self.manager_factory = manager_factory or RestartManager
        self.processes, self.manager = [], None

    def __enter__(self):
        try:
            registered_target(self.target)
            self.processes = self.probe.collect(self.target)
            if not self.processes:
                raise _unsafe()
            self.manager = self.manager_factory([process.identity for process in self.processes])
            self.validate()
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise

    def validate(self):
        approved = {_key(process.identity) for process in self.processes}
        alive = {_key(process.identity) for process in self.processes if not process.exited()}
        actual = set()
        for row in self.manager.affected():
            key = row["pid"], row["started"]
            if key not in approved or row.get("service") or row.get("type") not in (0, 1, 2, 5):
                raise _unsafe()
            actual.add(key)
        if not alive <= actual:
            raise _unsafe()

    def shutdown(self, *, task_check, timeout=30):
        if not callable(task_check) or task_check() is False:
            raise ProcessReleaseError("connection_task_check_required", "升级前的任务状态尚未确认，未关闭任何外部连接。")
        self._quiet_guard(task_check)
        failed = False
        if any(not process.exited() for process in self.processes):
            try:
                self.manager.shutdown()
            except ProcessReleaseError as exc:
                if exc.code != "connection_shutdown_failed":
                    raise
                failed = True
        forced_pids = []
        if failed:
            forced_pids = self._adapter_fallback(task_check)
        deadline = time.monotonic() + timeout
        for process in self.processes:
            if not process.wait(max(0, deadline - time.monotonic())):
                if not forced_pids:
                    forced_pids = self._adapter_fallback(task_check)
                    deadline = time.monotonic() + timeout
                if any(not pending.wait(max(0, deadline - time.monotonic())) for pending in self.processes):
                    raise ProcessReleaseError("connection_shutdown_timeout", "等待外部软件断开连接超时，工作台仍被占用。")
                break
        return {"adapter_pids": [p.identity.pid for p in self.processes], "adapters_closed": len(self.processes),
                "processes_released": True, "forced": bool(forced_pids), "forced_pids": forced_pids,
                "reconnection_confirmed": False}

    def _adapter_fallback(self, task_check):
        # Explicit upgrade authorization permits ending only these stateless
        # adapters. Re-check jobs, scope and the RM list before taking terminate
        # rights. No executable-name batch kill or recursive tree kill exists.
        self._quiet_guard(task_check)
        forced = []
        for process in self.processes:
            if not process.exited():
                if task_check() is False:
                    raise ProcessReleaseError("connection_task_check_required", "升级前的任务状态尚未确认，未结束外部连接。")
                self.probe.revalidate(self.processes, self.target)
                self.validate()
                if self.probe.busy(self.processes):
                    raise ProcessReleaseError("connection_busy", "外部软件与工作台的网络连接尚未释放，暂时无法自动断开。")
                if process.terminate_verified():
                    forced.append(process.identity.pid)
        return forced

    def _quiet_guard(self, task_check):
        if not callable(task_check) or task_check() is False:
            raise ProcessReleaseError("connection_task_check_required", "升级前的任务状态尚未确认，未结束外部连接。")
        if self.probe.busy(self.processes):
            raise ProcessReleaseError("connection_busy", "外部软件与工作台的网络连接尚未释放，暂时无法自动断开。")
        time.sleep(1)
        if task_check() is False:
            raise ProcessReleaseError("connection_task_check_required", "升级前的任务状态尚未确认，未结束外部连接。")
        self.probe.revalidate(self.processes, self.target)
        self.validate()
        if self.probe.busy(self.processes):
            raise ProcessReleaseError("connection_busy", "外部软件与工作台的网络连接尚未释放，暂时无法自动断开。")

    def __exit__(self, exc_type, exc, traceback):
        if self.manager:
            self.manager.close()
            self.manager = None
        for process in self.processes:
            process.close()
        self.processes = []
        return False


def prepare_mcp_shutdown(install_dir, data_dir, expected_port, *, probe=None, manager_factory=None):
    return ShutdownPlan(install_dir, data_dir, expected_port, probe=probe, manager_factory=manager_factory)
