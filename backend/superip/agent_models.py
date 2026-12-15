"""Discover CLI model metadata without sending a prompt or creating a session."""

import asyncio
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import signal
from typing import Sequence
import uuid

import psutil


DISCOVERY_TIMEOUT_SECONDS = 12
MAX_DISCOVERY_OUTPUT_BYTES = 256 * 1024
MAX_DISCOVERY_MODELS = 512


class ModelDiscoveryError(ValueError):
    """A user-readable metadata discovery failure, with no raw CLI output."""


class _WindowsProbeJob:
    """Own every probe descendant, including children of an exited parent."""

    def __init__(self, pid):
        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits), ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
            "SetInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
            "OpenProcess": ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
            "TerminateJobObject": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
            "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(kernel, name)
            function.argtypes = arguments
            function.restype = result
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        process_handle = None
        try:
            limits = ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not self.handle or not kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ModelDiscoveryError("无法建立 WorkBuddy 模型查询的进程隔离，请重新检测或填写自定义模型 ID")
            # Assignment needs PROCESS_SET_QUOTA | PROCESS_TERMINATE. No request
            # is sent until this succeeds, so discovery never runs unowned.
            process_handle = kernel.OpenProcess(0x0100 | 0x0001, False, pid)
            if not process_handle or not kernel.AssignProcessToJobObject(self.handle, process_handle):
                raise ModelDiscoveryError("无法建立 WorkBuddy 模型查询的进程隔离，请重新检测或填写自定义模型 ID")
        except BaseException:
            if self.handle:
                kernel.CloseHandle(self.handle)
                self.handle = None
            raise
        finally:
            if process_handle:
                kernel.CloseHandle(process_handle)

    def terminate(self):
        if self.handle:
            terminated = self.kernel.TerminateJobObject(self.handle, 1)
            closed = self.kernel.CloseHandle(self.handle)
            self.handle = None
            if not terminated and not closed:
                raise ModelDiscoveryError("WorkBuddy 模型查询进程清理失败，请重新检测")


def _model_id(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > 128 or any(char.isspace() or ord(char) < 32 for char in value):
        return None
    return value


def _model_result(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
        raise ModelDiscoveryError("当前 WorkBuddy 未返回模型列表，请更新 CLI 或填写自定义模型 ID")
    raw_models = payload["models"]
    if len(raw_models) > MAX_DISCOVERY_MODELS:
        raise ModelDiscoveryError("WorkBuddy 模型列表过大，请检查本机模型配置")
    models = []
    seen = set()
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        identifier = _model_id(item.get("id") or item.get("modelId"))
        if not identifier or identifier in seen:
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            name = identifier
        name = " ".join(name.split())[:256]
        seen.add(identifier)
        models.append({"id": identifier, "name": name})
    if raw_models and not models:
        raise ModelDiscoveryError("WorkBuddy 返回的模型列表格式无法识别，可填写自定义模型 ID")
    default_model = _model_id(payload.get("currentModelId"))
    return {
        "provider": "codebuddy",
        "models": models,
        "default_model": default_model,
        "account_available": isinstance(payload.get("account"), dict) and bool(payload["account"]),
        "message": (
            f"已读取 WorkBuddy 当前配置中的 {len(models)} 个模型；是否可调用仍需测试模型调用"
            if models else "WorkBuddy 当前未返回可选模型，可沿用本机配置或填写自定义模型 ID"
        ),
    }


async def _terminate_process_tree(process, job=None):
    """Stop the probe and its descendants; keep the caller's CLI gate closed."""
    if os.name != "nt":
        # The probe owns a process group, including descendants whose parent exited.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif job is not None:
        # A Job Object survives its initial process and terminates all members,
        # preventing orphaned descendants from keeping stdout open indefinitely.
        job.terminate()
    else:
        try:
            children = psutil.Process(process.pid).children(recursive=True)
        except psutil.NoSuchProcess:
            children = []
        for child in reversed(children):
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
    async def drain_stdout():
        # Oversized output can pause StreamReader's pipe transport. Draining
        # after killing producers lets wait() observe EOF without retaining it.
        while await process.stdout.read(8192):
            pass

    await asyncio.gather(process.wait(), drain_stdout())


async def _cleanup(process, job=None):
    cleanup = asyncio.create_task(_terminate_process_tree(process, job))
    cancelled = False
    while True:
        try:
            await asyncio.shield(cleanup)
            break
        except asyncio.CancelledError:
            cancelled = True
            if cleanup.done():
                await cleanup
                break
    if cancelled:
        raise asyncio.CancelledError


async def _read_initialize(process, request_id, output_limit):
    total = 0
    while True:
        try:
            line = await process.stdout.readline()
        except ValueError:
            raise ModelDiscoveryError("WorkBuddy 模型查询输出过大，请检查本机 CLI") from None
        if not line:
            raise ModelDiscoveryError("当前 WorkBuddy 不支持模型列表查询或启动失败，请检查登录、程序路径与 CLI 版本")
        total += len(line)
        if total > output_limit:
            raise ModelDiscoveryError("WorkBuddy 模型查询输出过大，请检查本机 CLI")
        try:
            event = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(event, dict) or event.get("type") != "control_response":
            continue
        response = event.get("response")
        if not isinstance(response, dict) or response.get("request_id") != request_id:
            continue
        if response.get("subtype") != "success":
            # CLI errors may include credentials or endpoints; never forward them.
            raise ModelDiscoveryError("WorkBuddy 模型查询失败，请检查该工具的登录、网络和 CLI 版本")
        return _model_result(response.get("response"))


async def discover_agent_models(
    command: Sequence[str], *, provider="codebuddy", cwd: str | Path | None = None,
    timeout=DISCOVERY_TIMEOUT_SECONDS, output_limit=MAX_DISCOVERY_OUTPUT_BYTES,
):
    """Query the CLI's SDK initialize control protocol, with no user messages.

    `command` comes from the same executable resolver used for real agent turns.
    The draft model is deliberately not passed, so currentModelId reflects the
    CLI's own user/project defaults. Overrides below only affect this process.
    """
    if provider != "codebuddy":
        raise ModelDiscoveryError("当前仅支持读取 WorkBuddy 模型列表；其他渠道可沿用本机配置或填写模型 ID")
    if not command:
        raise ModelDiscoveryError("未找到 WorkBuddy，请检查程序路径")
    flags = [
        "-p", "--verbose", "--input-format", "stream-json",
        "--output-format", "stream-json", "--tools", "",
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--no-session-persistence", "--settings", '{"disableAllHooks":true}',
    ]
    request_id = "superip-models-" + uuid.uuid4().hex
    request = {
        "type": "control_request", "request_id": request_id,
        "request": {"subtype": "initialize", "hasPrompt": False, "hooks": {}, "sdkMcpServers": []},
    }
    process = None
    job = None
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        *command, *flags, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, cwd=cwd, limit=output_limit,
        env={**os.environ, 'DISABLE_AUTOUPDATER': '1'},
        **({"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}),
    ))
    try:
        async with asyncio.timeout(timeout):
            process = await asyncio.shield(spawn)
            if os.name == "nt":
                job = _WindowsProbeJob(process.pid)
            process.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
            await process.stdin.drain()
            return await _read_initialize(process, request_id, output_limit)
    except TimeoutError:
        raise ModelDiscoveryError("读取 WorkBuddy 模型列表超时，可重试或填写自定义模型 ID") from None
    except (OSError, BrokenPipeError):
        raise ModelDiscoveryError("WorkBuddy 模型查询启动失败，请检查程序路径和 CLI 版本") from None
    finally:
        # Shielding spawn prevents a cancelled API request from losing ownership
        # of a just-started child. Always recover its handle before cleanup.
        if process is None:
            while not spawn.done():
                try:
                    process = await asyncio.shield(spawn)
                except asyncio.CancelledError:
                    continue
                except OSError:
                    break
            if process is None and spawn.done() and not spawn.cancelled() and spawn.exception() is None:
                process = spawn.result()
        if process is not None:
            await _cleanup(process, job)
