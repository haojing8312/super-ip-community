"""Start render workers suspended, own descendants before any worker code executes."""
import ctypes
import os
import subprocess
import time

from .local_process import _WindowsProcessJob, _reap
from .process_primitives import child_options


def _resume(process):
    # Popen closes the primary thread handle. Resume the still-suspended owned
    # process through its retained handle, never by a potentially reused PID.
    from ctypes import wintypes
    resume = ctypes.WinDLL("ntdll").NtResumeProcess
    resume.argtypes = (wintypes.HANDLE,)
    resume.restype = ctypes.c_long
    status = resume(wintypes.HANDLE(int(process._handle)))
    if status != 0:
        raise OSError(f"Cannot resume render worker (NTSTATUS {status & 0xffffffff:08x})")


def spawn_owned(args, **kwargs):
    options = child_options()
    if os.name == "nt":
        options["creationflags"] |= 0x00000004  # CREATE_SUSPENDED
    process = subprocess.Popen(args, **kwargs, **options)
    job = None
    try:
        if os.name == "nt":
            job = _WindowsProcessJob(process)
            _resume(process)
        return process, job
    except BaseException:
        if job is not None:
            job.close()
        process.kill()
        process.wait(timeout=10)
        raise


def reap_owned(process, job):
    # Terminate and observe the *owned job*, not a PID/name sweep. This works
    # even if the Node parent exited before its Chromium children.
    handles = []
    try:
        if job is not None and job.handle:
            from ctypes import wintypes
            class Accounting(ctypes.Structure):
                _fields_ = [(name, ctypes.c_longlong) for name in ("user", "kernel", "period_user", "period_kernel")] + [
                    (name, wintypes.DWORD) for name in ("faults", "total", "active", "terminated")]
            kernel = job.kernel
            kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
            kernel.TerminateJobObject.restype = wintypes.BOOL
            kernel.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p)
            kernel.QueryInformationJobObject.restype = wintypes.BOOL
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            # ActiveProcesses can reach zero before process handles are signalled.
            # Retain handles to the owned members and wait for actual termination.
            capacity = 64
            while True:
                class Members(ctypes.Structure):
                    _fields_ = [("assigned", wintypes.DWORD), ("listed", wintypes.DWORD),
                                ("pids", ctypes.c_size_t * capacity)]
                members = Members()
                if kernel.QueryInformationJobObject(job.handle, 3, ctypes.byref(members), ctypes.sizeof(members), None):
                    break
                error = ctypes.get_last_error()
                if error != 234 or capacity >= 65536:
                    raise ctypes.WinError(error)
                capacity = max(capacity * 2, members.assigned)
            for pid in members.pids[:members.listed]:
                handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
                if handle:
                    handles.append(handle)
            if not kernel.TerminateJobObject(job.handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            deadline = time.monotonic() + 10
            while True:
                accounting = Accounting()
                if not kernel.QueryInformationJobObject(job.handle, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None):
                    raise ctypes.WinError(ctypes.get_last_error())
                if accounting.active == 0:
                    break
                if time.monotonic() >= deadline:
                    raise OSError("Render process cleanup timed out")
                time.sleep(.025)
            for handle in handles:
                if kernel.WaitForSingleObject(handle, max(0, int((deadline-time.monotonic())*1000))) != 0:
                    raise OSError("Render child did not finish termination")
    finally:
        for handle in handles:
            job.kernel.CloseHandle(handle)
        _reap(process, job)
