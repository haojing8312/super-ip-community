"""Opt-in, one-child Windows crash debugger. No registry changes or uploads.

Only the next manually requested speech verification runs under the debugger.
The isolated writer receives a PID *and* creation time, validates executable and
parent, caps writes in MiniDump callbacks and is killed after ten seconds.
"""
from __future__ import annotations

import ctypes as C
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from ctypes import wintypes as W

from .quota import BUDGETS, QuotaStore
from .safe_io import safe_path


class ExceptionRecord(C.Structure):
    _fields_ = [('code', W.DWORD), ('flags', W.DWORD), ('record', C.c_void_p),
                ('address', C.c_void_p), ('count', W.DWORD), ('info', C.c_size_t * 15)]


class ExceptionInfo(C.Structure):
    _fields_ = [('record', ExceptionRecord), ('first_chance', W.DWORD)]


class DebugUnion(C.Union):
    _fields_ = [('exception', ExceptionInfo), ('file', W.HANDLE), ('raw', C.c_byte * 160)]


class DebugEvent(C.Structure):
    _fields_ = [('code', W.DWORD), ('pid', W.DWORD), ('thread', W.DWORD), ('data', DebugUnion)]


def kernel():
    lib = C.WinDLL('kernel32', use_last_error=True)
    lib.WaitForDebugEvent.argtypes = [C.POINTER(DebugEvent), W.DWORD]
    lib.WaitForDebugEvent.restype = W.BOOL
    lib.ContinueDebugEvent.argtypes = [W.DWORD, W.DWORD, W.DWORD]
    lib.ContinueDebugEvent.restype = W.BOOL
    lib.CloseHandle.argtypes = [W.HANDLE]
    lib.CloseHandle.restype = W.BOOL
    return lib


def enabled(root):
    if os.name != 'nt' or C.sizeof(C.c_void_p) != 8:
        return False
    try:
        from .sessions import claim_dump
        return claim_dump(root)
    except Exception:
        return False


class CrashDebugger:
    def __init__(self, root, process, execution_id, log):
        import psutil
        self.root, self.process, self.execution_id, self.log = Path(root), process, execution_id, log
        self.created = psutil.Process(process.pid).create_time()
        self.lib = kernel()
        self.initial_break = set()
        self.captured = False
        self.pids = {process.pid}

    def pump(self):
        for _ in range(1024):
            event = DebugEvent()
            if not self.lib.WaitForDebugEvent(C.byref(event), 0):
                return
            disposition = 0x00010002  # DBG_CONTINUE for non-exception events.
            try:
                if event.code == 3:
                    self.pids.add(event.pid)
                if event.code in {3, 6} and event.data.file:  # executable / DLL file handle.
                    self.lib.CloseHandle(event.data.file)
                if event.code == 1:
                    info = event.data.exception
                    disposition = 0x80010001  # Pass real exceptions to the process.
                    if event.pid not in self.initial_break and info.record.code == 0x80000003 and info.first_chance:
                        self.initial_break.add(event.pid)
                        disposition = 0x00010002
                    elif not info.first_chance and not self.captured:
                        self.captured = True
                        self.log.record('native_second_chance', component='speech', severity='error',
                            execution_id=self.execution_id, exit_code=int(info.record.code), pid=event.pid)
                        self._capture(event.pid)
            finally:
                self.lib.ContinueDebugEvent(event.pid, event.thread, disposition)
                if event.code == 5:
                    self.pids.discard(event.pid)

    def _capture(self, pid):
        import psutil
        cli = ([str(Path(sys.executable).with_name('superip-cli.exe'))] if getattr(sys, 'frozen', False)
               else [sys.executable, '-B', '-m', 'superip'])
        try:
            result = subprocess.run([*cli, 'diagnostics', '_write-dump', str(self.root), self.execution_id,
                str(pid), str(psutil.Process(pid).create_time()), str(os.getpid()),
                str(self.process.pid), str(self.created)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, creationflags=0x08000000, check=False)
            self.log.record('native_dump_capture', component='speech', execution_id=self.execution_id,
                            status='completed' if result.returncode == 0 else 'failed', exit_code=result.returncode)
        except (OSError, subprocess.TimeoutExpired):
            self.log.record('native_dump_capture', component='speech', execution_id=self.execution_id, status='failed')
        finally:
            temporary = self.root / 'diagnostics/dumps' / f'.capture-{self.execution_id}.tmp'
            if safe_path(self.root, temporary):
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def detach(self):
        self.pump()
        self.lib.DebugActiveProcessStop.argtypes = [W.DWORD]
        self.lib.DebugActiveProcessStop.restype = W.BOOL
        for pid in sorted(self.pids, key=lambda value: value == self.process.pid):
            self.lib.DebugActiveProcessStop(pid)
        self.pids.clear()


def write_dump(root, execution_id, pid, created, parent, root_pid=None, root_created=None):
    """Internal writer; arbitrary executables and PID reuse are refused."""
    if os.name != 'nt' or not __import__('re').fullmatch('[a-f0-9]{32}', execution_id):
        return 2
    import psutil
    root = Path(root).absolute()
    process = psutil.Process(pid)
    expected = root / 'runtimes/ai-edit-alignment/venv/Scripts/python.exe'
    if root_pid is None or root_created is None or not safe_path(root, expected):
        return 2
    supervised = psutil.Process(root_pid)
    # The fixed venv launcher can start its base interpreter on Windows.
    config = expected.parent.parent / 'pyvenv.cfg'
    base = None
    if safe_path(root, config):
        for line in config.read_text(encoding='utf-8').splitlines():
            if line.partition('=')[0].strip() == 'home':
                base = Path(line.partition('=')[2].strip()) / 'python.exe'
                break
    executables = {expected.resolve()}
    if base is not None:
        executables.add(base.resolve())
    # Closed technical exit categories; no executable path is printed or logged.
    checks = ((10, process.create_time() == created), (11, supervised.create_time() == root_created),
              (12, supervised.ppid() == parent), (13, _process_executable(root_pid) == expected.resolve()),
              (14, _process_executable(pid) in executables),
              (15, pid == root_pid or _owned_descendant(process, root_pid, root_created)))
    for code, valid in checks:
        if not valid:
            return code
    quota = QuotaStore(root)
    directory = quota.root / 'dumps'
    if not safe_path(root, directory):
        return 2
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f'{int(time.time()*1000):013d}-speech-{execution_id}.dmp'
    temporary = directory / f'.capture-{execution_id}.tmp'
    try:
        size = _minidump(pid, temporary)
        with quota.locked():
            quota._room('dumps', target, size)
            os.replace(temporary, target)
        return 0
    finally:
        temporary.unlink(missing_ok=True)


def _owned_descendant(process, root_pid, root_created):
    """Stop at the supervised root; ordinary users cannot query its ancestors."""
    import psutil
    for _ in range(16):
        parent = process.ppid()
        if parent <= 0 or parent == process.pid:
            return False
        process = psutil.Process(parent)
        if parent == root_pid:
            return process.create_time() == root_created
    return False


def _process_executable(pid):
    """Use the documented Win32 path API, independent of psutil DOS mappings."""
    lib = kernel()
    lib.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    lib.OpenProcess.restype = W.HANDLE
    lib.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]
    lib.QueryFullProcessImageNameW.restype = W.BOOL
    handle = lib.OpenProcess(0x1000, False, pid)
    if not handle:
        raise OSError(C.get_last_error(), 'query_target_process')
    try:
        buffer = C.create_unicode_buffer(32768)
        length = W.DWORD(len(buffer))
        if not lib.QueryFullProcessImageNameW(handle, 0, buffer, C.byref(length)):
            raise OSError(C.get_last_error(), 'query_target_executable')
        path = Path(buffer.value)
        if not path.is_absolute():
            return None
        return path.resolve()
    finally:
        lib.CloseHandle(handle)


def _minidump(pid, destination):
    # IoWriteAll callback prevents even temporary writes beyond the file limit.
    class IO(C.Structure):
        _pack_ = 4  # minidumpapiset.h uses pack(4), including on Windows x64.
        _fields_ = [('handle', W.HANDLE), ('offset', C.c_ulonglong), ('buffer', C.c_void_p), ('size', W.ULONG)]
    class InputUnion(C.Union):
        _pack_ = 4
        _fields_ = [('io', IO), ('raw', C.c_byte * 160)]
    class Input(C.Structure):
        _pack_ = 4
        _fields_ = [('pid', W.ULONG), ('process', W.HANDLE), ('kind', W.ULONG), ('data', InputUnion)]
    class Output(C.Union):
        _pack_ = 4
        _fields_ = [('status', C.c_long), ('raw', C.c_byte * 160)]
    callback_type = C.WINFUNCTYPE(W.BOOL, C.c_void_p, C.POINTER(Input), C.POINTER(Output))
    maximum = BUDGETS['dumps'].file_bytes
    deadline = time.monotonic() + 8
    failed = False
    with Path(destination).open('xb', buffering=0) as stream:
        def callback(_context, incoming, outgoing):
            nonlocal failed
            try:
                kind = incoming.contents.kind
                if kind == 11:  # IoStartCallback: S_FALSE selects custom I/O.
                    outgoing.contents.status = 1
                elif kind == 12:  # IoWriteAllCallback
                    io = incoming.contents.data.io
                    if io.offset + io.size > maximum or time.monotonic() > deadline:
                        failed = True
                        outgoing.contents.status = -2147024784  # HRESULT_FROM_WIN32(ERROR_DISK_FULL)
                        return False
                    stream.seek(io.offset)
                    stream.write(C.string_at(io.buffer, io.size))
                    outgoing.contents.status = 0
                elif kind == 13:
                    outgoing.contents.status = 0
                return True
            except Exception:
                failed = True
                return False
        callback_fn = callback_type(callback)
        class CallbackInfo(C.Structure):
            _pack_ = 4
            _fields_ = [('callback', callback_type), ('context', C.c_void_p)]
        info = CallbackInfo(callback_fn, None)
        lib = kernel()
        lib.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        lib.OpenProcess.restype = W.HANDLE
        handle = lib.OpenProcess(0x0400 | 0x0010, False, pid)  # QUERY_INFORMATION | VM_READ.
        if not handle:
            raise OSError('open_process')
        try:
            dbg = C.WinDLL('dbghelp', use_last_error=True)
            dbg.MiniDumpWriteDump.argtypes = [W.HANDLE, W.DWORD, W.HANDLE, W.DWORD, C.c_void_p, C.c_void_p, C.POINTER(CallbackInfo)]
            dbg.MiniDumpWriteDump.restype = W.BOOL
            # MiniDumpNormal, no full-memory flag; still sensitive, never scrubbed.
            import msvcrt
            if not dbg.MiniDumpWriteDump(handle, pid, msvcrt.get_osfhandle(stream.fileno()), 0, None, None, C.byref(info)) or failed:
                raise OSError(C.get_last_error(), 'dump_failed')
        finally:
            lib.CloseHandle(handle)
    size = Path(destination).stat().st_size
    with Path(destination).open('rb') as check:
        signature = check.read(4)
    if not 32 < size <= maximum or signature != b'MDMP':
        raise OSError('dump_invalid')
    return size


def inventory(root):
    import re
    root = Path(root).absolute()
    directory = root / 'diagnostics/dumps'
    if not safe_path(root, directory) or not directory.is_dir():
        return []
    result = []
    for index, file in enumerate(directory.iterdir()):
        if index >= 128:
            break
        match = re.fullmatch(r'(\d{13})-speech-([a-f0-9]{32})\.dmp', file.name)
        if match and int(match[1])/1000 >= time.time() - 86400 and safe_path(root, file):
            try:
                size = file.stat().st_size
            except OSError:
                continue
            if 32 < size <= BUDGETS['dumps'].file_bytes:
                result.append({'execution_id': match[2], 'bytes': size, 'created_ms': int(match[1])})
    return sorted(result, key=lambda row: row['created_ms'], reverse=True)[:2]


def export_dump(root, execution_id, output, *, acknowledged=False):
    """Separate conscious save; never part of DiagnosticBundle."""
    if not acknowledged or not Path(output).is_absolute() or Path(output).suffix.lower() != '.dmp':
        raise ValueError('sensitive_consent_required')
    if Path(output).exists():
        raise FileExistsError('destination_exists')
    selected = next((row for row in inventory(root) if row['execution_id'] == execution_id), None)
    if not selected:
        raise ValueError('dump_missing')
    source = Path(root) / 'diagnostics/dumps' / f"{selected['created_ms']:013d}-speech-{execution_id}.dmp"
    quota = QuotaStore(root)
    with quota.locked():
        if not safe_path(root, source):
            raise ValueError('unsafe_dump')
        incoming = source.open('rb')
    # An open handle protects the source on Windows; copy outside the shared
    # writer lock so a slow user-selected drive cannot stall event retention.
    with incoming:
        with Path(output).open('xb') as outgoing:
            try:
                remaining = selected['bytes']
                while remaining:
                    chunk = incoming.read(min(65536, remaining))
                    if not chunk:
                        raise OSError('source_changed')
                    outgoing.write(chunk)
                    remaining -= len(chunk)
                if incoming.read(1):
                    raise OSError('source_changed')
            except BaseException:
                outgoing.close()
                Path(output).unlink(missing_ok=True)
                raise
    return {'status': 'saved', 'sensitive': True, 'bytes': selected['bytes']}
