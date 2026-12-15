"""Owned, bounded stdio calls into the independently packaged客服 runtime."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys

from .local_agent import stop_process_before_release
from .runtime_paths import component_root, shared_node


class CustomerRuntimeError(Exception):
    def __init__(self, code="customer_runtime_failed"):
        self.code = code
        messages = {
            "AUTH_REQUIRED": "本机 AI 尚未登录或登录已失效，请完成登录后重试。",
            "RUNTIME_UNAVAILABLE": "未找到所选本机 AI，请在设置中检查程序路径。",
            "customer_runtime_missing": "请先在组件与依赖中准备客服组件，再重试。",
            "TIMEOUT": "本机 AI 回复超时，原咨询和已保存回复均保留，请稍后重试。",
        }
        super().__init__(messages.get(code, "客服 AI 暂时无法完成回复，请检查本机 AI 登录和模型设置后重试。"))


class CustomerRuntime:
    def __init__(self, data_dir, *, node=None, worker=None):
        self.data_dir = Path(data_dir)
        self._node = node
        self._worker = Path(worker) if worker else None
        self.tasks = set()
        self.processes = set()
        self.cleanups = {}
        self.closed = False
        from .support_diagnostics import SupportDiagnostics
        self.diagnostics = SupportDiagnostics(self.data_dir, role='customer')

    @property
    def node(self):
        return self._node or str(shared_node(component_root("customer-service", self.data_dir)))

    @node.setter
    def node(self, value):
        self._node = value

    @property
    def worker(self):
        return self._worker or component_root("customer-service", self.data_dir) / "worker.cjs"

    @worker.setter
    def worker(self, value):
        self._worker = Path(value)

    async def call(self, owner, operation, **payload):
        from .diagnostics.process_events import ProcessEvents
        from .diagnostics.context import owner_key
        diagnostic = ProcessEvents(self.data_dir, 'customer', log=self.diagnostics,
            operation=operation, visibility='member', owner_key=owner_key(owner))
        outcome = 'failed'
        task = asyncio.current_task()
        if self.closed or not self.node or not self.worker.is_file():
            diagnostic.finish(status='failed', code='customer_runtime_missing')
            raise CustomerRuntimeError("customer_runtime_missing")
        root = self.data_dir / "customer-service" / owner
        root.mkdir(parents=True, exist_ok=True)
        request = {**payload, "protocol": 1, "owner": owner, "root": str(root), "operation": operation}
        self.tasks.add(task)
        process = None
        try:
            process = await asyncio.create_subprocess_exec(self.node, str(self.worker),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, cwd=str(root), limit=4 * 1024 * 1024,
                **({"creationflags": 0x08000000} if os.name == "nt" else {}))
            self.processes.add(process)
            diagnostic.start(process.pid)
            process.stdin.write(json.dumps(request, ensure_ascii=False).encode("utf-8"))
            await process.stdin.drain()
            process.stdin.close()
            total = 0
            async with asyncio.timeout(135):
                while line := await process.stdout.readline():
                    total += len(line)
                    if total > 4 * 1024 * 1024:
                        raise CustomerRuntimeError("customer_output_limit")
                    try:
                        event = json.loads(line)
                    except ValueError:
                        raise CustomerRuntimeError("customer_protocol_invalid") from None
                    if event.get("type") == "error":
                        yield {"type": "error", "code": event.get("code", "WORKER_FAILED")}
                        return
                    if event.get("owner") != owner:
                        raise CustomerRuntimeError("customer_owner_changed")
                    if event.get("type") == "result" and event.get("protocol") != 1:
                        raise CustomerRuntimeError("customer_protocol_invalid")
                    yield event
                if await process.wait() != 0:
                    raise CustomerRuntimeError()
                outcome = 'succeeded'
        except (asyncio.CancelledError, GeneratorExit):
            outcome = 'cancelled'
            raise
        except (OSError, TimeoutError, ValueError) as error:
            raise CustomerRuntimeError() from error
        finally:
            diagnostic.finish(status=outcome, exit_code=process.returncode if process is not None else None)
            try:
                if process is not None:
                    await self._stop(process)
            finally:
                self.tasks.discard(task)

    async def result(self, owner, operation, **payload):
        result = None
        iterator = self.call(owner, operation, **payload)
        try:
            async for event in iterator:
                if event["type"] == "error":
                    raise CustomerRuntimeError(event["code"])
                if event["type"] == "result":
                    result = event["result"]
        finally:
            await iterator.aclose()
        if result is None:
            raise CustomerRuntimeError("customer_incomplete_response")
        return result

    async def close(self):
        self.closed = True
        await asyncio.gather(*(self._stop(process) for process in list(self.processes)))
        self.diagnostics.close()

    async def _stop(self, process):
        if process.returncode is not None:
            self.processes.discard(process)
            self.cleanups.pop(process, None)
            return
        cleanup = self.cleanups.get(process)
        if cleanup is None:
            cleanup = asyncio.create_task(stop_process_before_release(process))
            self.cleanups[process] = cleanup
        while True:
            try:
                await asyncio.shield(cleanup)
                break
            except asyncio.CancelledError:
                if cleanup.done():
                    await cleanup
                    break
        self.processes.discard(process)
        self.cleanups.pop(process, None)
