"""Authenticated lifecycle for the complete native客服 module, isolated by member."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time
import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal

from .local_agent import stop_process_before_release
from .oem import app_name, icon_path, profile
from .runtime_paths import component_root
from . import __version__

ENTRIES = ("monitor", "overview", "agents", "scheduled", "outreach", "knowledge", "profiles", "history", "reports", "replay", "workflow", "automation")
HEARTBEAT_TIMEOUT = 30


class NativeLaunch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry: Literal["monitor", "overview", "agents", "scheduled", "outreach", "knowledge", "profiles", "history", "reports", "replay", "workflow", "automation"] = "monitor"


class NativeNavigationAck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=64)


class NativeKnowledgeMutation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["import", "withdraw"]
    title: str | None = Field(default=None, max_length=200)
    content: str | None = Field(default=None, max_length=1_000_000)
    id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def complete(self):
        if self.action == "import" and (not self.title or not self.title.strip() or not self.content or not self.content.strip()):
            raise ValueError("document requires title and content")
        if self.action == "withdraw" and not self.id:
            raise ValueError("document id required")
        return self


class CustomerNativeManager:
    def __init__(self, app, authenticated, error):
        self.app, self.authenticated, self.error = app, authenticated, error
        self._root = None
        self._executable = None
        self.instances = {}
        self.leases = {}
        self.closed = False
        self.launch_lock = asyncio.Lock()

    @property
    def root(self):
        return self._root or component_root("customer-service", self.app.state.settings.data_dir) / "native"

    @root.setter
    def root(self, value):
        self._root = Path(value)

    @property
    def executable(self):
        if self._executable is not None:
            return self._executable
        root = component_root("customer-service", self.app.state.settings.data_dir)
        packaged = root / "electron/electron.exe"
        return (packaged if getattr(sys, "frozen", False) or packaged.is_file()
                else Path(__file__).resolve().parents[2] / ".local/customer-native-electron/electron.exe")

    @executable.setter
    def executable(self, value):
        self._executable = Path(value)

    def schema(self):
        with self.app.state.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS cs_native_runs (id TEXT PRIMARY KEY,owner TEXT NOT NULL,status TEXT NOT NULL)")
            db.execute("UPDATE cs_native_runs SET status='interrupted' WHERE status='running'")

    def public_status(self, owner):
        instance = self.instances.get(owner)
        opened = bool(instance and instance["process"].returncode is None)
        current = bool(instance and instance["stamp"] == self.app.state.local_agent_session_stamp())
        healthy = bool(opened and current and not instance["closed"] and instance.get("ready_received")
            and time.monotonic() - instance.get("heartbeat_at", 0) < HEARTBEAT_TIMEOUT)
        phase = ("stopping" if instance["closed"] or not current else "listening" if healthy and instance.get("activity", {}).get("rpaActive")
            else "open" if healthy else "starting") if opened else "failed" if instance and instance.get("error") else "closed"
        navigation = instance.get("navigation") if current else None
        if navigation and navigation.get("id") == instance.get("navigation_ack"):
            navigation = None
        return {"available": self.executable.is_file() and (self.root / "desktop/bootstrap.cjs").is_file(),
            "opened": opened, "monitoring": phase == "listening", "phase": phase,
            "message": instance.get("error", "") if instance and current else "",
            "channel": instance.get("activity", {}).get("channel") if healthy else None,
            "target_selected": bool(healthy and instance.get("activity", {}).get("targetSelected")),
            "entries": list(ENTRIES), "navigation": navigation,
            "wecom_desktop_available": self.executable.is_file(), "wecom_official_configured": False}

    async def launch(self, owner, stamp, auth, main_origin, entry):
        async with self.launch_lock:
            return await self._launch(owner, stamp, auth, main_origin, entry)

    async def _launch(self, owner, stamp, auth, main_origin, entry):
        if self.closed or not self.public_status(owner)["available"]:
            raise self.error(503, "native_module_missing", "请先准备客服组件，再打开接待窗口。")
        if stamp != self.app.state.local_agent_session_stamp():
            raise self.error(409, "session_changed", "登录状态已变化，请重新打开客服。")
        instance = self.instances.get(owner)
        if instance and instance["process"].returncode is None:
            if instance["stamp"] == stamp and not instance["closed"] and not instance.get("error"):
                await self.send(instance, {"action": "focus", "entry": entry})
                return self.public_status(owner)
            await self._stop_instance(instance)
        elif instance:
            await self._stop_instance(instance)
        if self.closed or stamp != self.app.state.local_agent_session_stamp():
            raise self.error(409, "session_changed", "登录状态已变化，请重新打开客服。")
        lease = secrets.token_hex(32)
        data_dir = self.app.state.settings.data_dir / "customer-native" / owner
        data_dir.mkdir(parents=True, exist_ok=True)
        env = {**os.environ}; env.pop("ELECTRON_RUN_AS_NODE", None)
        config = self.app.state.local_agent_config(str(auth["user"]["id"]))
        busy_key = "customer-native:" + owner + ":" + lease[:16]
        branding = profile()
        brand_icon = icon_path("") if branding else None
        seed = {"protocol": 1, "hostVersion": __version__, "brandName": app_name(),
            "brandIconPath": str(brand_icon) if brand_icon and brand_icon.is_file() else "",
            "accentColor": branding["accent_color"] if branding else "#dec28d", "owner": owner, "dataDir": str(data_dir), "mainOrigin": main_origin,
            "lease": lease, "member": auth["user"], "entry": entry, "runtime": config.model_dump(), "managementOrigin": self.app.state.settings.control_base_url}
        handoff = data_dir / ("launch-"+lease[:16]+".json")
        handoff.write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
        try:
            self.app.state.codebuddy_installer.reserve_agent(self.app.state.local_agent_busy, busy_key, config.provider)
        except (ValueError, RuntimeError) as exc:
            handoff.unlink(missing_ok=True)
            raise self.error(409, "agent_busy", str(exc)) from None
        env["SUPERIP_NATIVE_HANDOFF"] = str(handoff)
        debug_port = os.environ.get("SUPERIP_NATIVE_DEBUG_PORT", "")
        extra = ["--remote-debugging-port="+debug_port] if debug_port.isdigit() and 1 <= int(debug_port) <= 65535 else []
        try:
            process = await asyncio.create_subprocess_exec(str(self.executable), *extra, str(self.root),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                env=env, limit=2*1024*1024, **({"creationflags": 0x08000000} if os.name == "nt" else {}))
        except BaseException:
            handoff.unlink(missing_ok=True)
            self.app.state.codebuddy_installer.release_agent(self.app.state.local_agent_busy, busy_key)
            raise
        instance = {"process": process, "owner": owner, "stamp": stamp, "lease": lease,
            "ready": asyncio.Event(), "run_id": uuid.uuid4().hex, "activity": {}, "closed": False,
            "data_dir": data_dir, "sequence": 0, "busy_key": busy_key, "handoff": handoff,
            "heartbeat_at": time.monotonic()}
        from .diagnostics.native_events import NativeEvents
        from .diagnostics.context import owner_key
        instance['native_events'] = NativeEvents(self.app.state.support_diagnostics, 'customer',
            visibility='member', owner_key=owner_key(auth['user']['id']))
        self.instances[owner] = instance
        self.leases[lease] = instance
        with self.app.state.store.transaction() as db:
            db.execute("INSERT INTO cs_native_runs VALUES(?,?,'running')", (instance["run_id"], owner))
        instance["reader"] = asyncio.create_task(self.read(instance))
        try:
            await asyncio.wait_for(instance["ready"].wait(), 45)
            if instance.get("error") or instance["closed"] or not instance.get("ready_received") or process.returncode is not None:
                raise self.error(503, "native_start_failed", "客服窗口未能打开，请检查组件后重试。")
        except asyncio.CancelledError:
            await self._stop_instance(instance)
            raise
        except TimeoutError:
            instance["error"] = "客服窗口启动未完成，请重试。"
            await self._stop_instance(instance)
            raise self.error(503, "native_start_timeout", "客服窗口启动未完成，请重试。") from None
        except Exception:
            await self._stop_instance(instance)
            raise
        return self.public_status(owner)

    async def send(self, instance, data):
        process = instance["process"]
        if process.returncode is not None:
            return
        instance["sequence"] += 1
        value = {**data, "sequence": instance["sequence"], "lease": instance["lease"]}
        target = instance["data_dir"] / "module-control.json"
        temporary = instance["data_dir"] / "module-control.tmp"
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        temporary.replace(target)

    async def read(self, instance):
        try:
            while instance["process"].returncode is None and not instance["closed"]:
                if instance["stamp"] != self.app.state.local_agent_session_stamp():
                    break
                if instance.get("ready_received") and time.monotonic() - instance["heartbeat_at"] >= HEARTBEAT_TIMEOUT:
                    instance["error"] = "客服窗口长时间未响应，请重新打开。"
                    break
                try:
                    value = json.loads((instance["data_dir"] / "module-status.json").read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    await asyncio.sleep(.1)
                    continue
                if not isinstance(value, dict):
                    await asyncio.sleep(.1)
                    continue
                if value.get("owner") != instance["owner"] or value.get("lease") != instance["lease"]:
                    await asyncio.sleep(.1)
                    continue
                instance["diagnostics"] = value.get("diagnostics", [])[-20:]
                for native in value.get('native_diagnostics', [])[-20:]:
                    if isinstance(native, dict) and isinstance(native.get('id'), str):
                        events = instance.get('native_events')
                        if events:
                            events.record(native.get('kind'), native.get('reason'), native.get('exit_code'), native['id'])
                heartbeat = value.get("heartbeat")
                if isinstance(heartbeat, int) and heartbeat != instance.get("heartbeat"):
                    instance["heartbeat"] = heartbeat
                    instance["heartbeat_at"] = time.monotonic()
                if value.get("ready"):
                    instance["ready_received"] = True
                    instance["ready"].set()
                instance["activity"] = value.get("activity", {})
                if isinstance(value.get("navigation"), dict) and value["navigation"].get("entry") in {"updates", "settings", "knowledge"}:
                    instance["navigation"] = value["navigation"]
                if value.get("error"):
                    instance["error"] = "客服窗口运行中断，请重新打开。"
                    break
                if value.get("stopping"):
                    break
                await asyncio.sleep(.1)
        except Exception:
            instance["error"] = "暂时无法确认客服状态，请重新打开。"
        finally:
            # A redirect may be the child's last write immediately before exit.
            # Preserve it for the parent UI even after the process has stopped.
            value = {}
            try:
                value = json.loads((instance["data_dir"] / "module-status.json").read_text(encoding="utf-8"))
                navigation = value.get("navigation") if isinstance(value, dict) else None
                if value.get("lease") == instance["lease"] and value.get("owner") == instance["owner"] and isinstance(navigation, dict) and navigation.get("entry") in {"updates", "settings", "knowledge"}:
                    instance["navigation"] = navigation
            except (ValueError, OSError, AttributeError):
                pass
            if instance["process"].returncode is not None and not instance["closed"]:
                if not (isinstance(value, dict) and value.get("lease") == instance["lease"] and value.get("stopping")):
                    instance["error"] = "客服窗口意外退出，请重新打开。"
            await self._stop_instance(instance)
            instance["ready"].set()

    async def stop(self, owner):
        instance = self.instances.get(owner)
        if instance:
            await self._stop_instance(instance)

    async def _stop_instance(self, instance):
        # Every caller joins this particular process's shutdown. Old readers must
        # never resolve the owner again and accidentally stop its replacement.
        if "stop_task" not in instance:
            instance["closed"] = True
            self.leases.pop(instance["lease"], None)
            instance["stop_task"] = asyncio.create_task(self._stop_process(instance))
        await asyncio.shield(instance["stop_task"])

    async def _stop_process(self, instance):
        process = instance["process"]
        try:
            if process.returncode is None:
                try:
                    await self.send(instance, {"action": "stop"})
                    await asyncio.wait_for(process.wait(), 10)
                except (TimeoutError, OSError):
                    await stop_process_before_release(process)
        finally:
            # Never let an installer replace a runtime whose process still lives.
            if process.returncode is not None:
                try:
                    instance["handoff"].unlink(missing_ok=True)
                except OSError:
                    pass
                with self.app.state.store.transaction() as db:
                    db.execute("UPDATE cs_native_runs SET status=? WHERE id=?",
                        ("interrupted" if instance.get("error") else "stopped", instance["run_id"]))
                self.app.state.codebuddy_installer.release_agent(self.app.state.local_agent_busy, instance["busy_key"])
                instance["ready"].set()

    async def close(self):
        self.closed = True
        instances = list(self.instances.values())
        await asyncio.gather(*(self._stop_instance(instance) for instance in instances), return_exceptions=True)
        await asyncio.gather(*(instance["reader"] for instance in instances if instance.get("reader")), return_exceptions=True)


def create_customer_native_router(app, authenticated, error, session_lock):
    manager = CustomerNativeManager(app, authenticated, error)
    app.state.customer_native = manager
    router = APIRouter(prefix="/api/customer-native")

    def owner(request, auth):
        if request.state.auth_session_stamp != app.state.local_agent_session_stamp():
            raise error(409, "session_changed", "登录状态已变化，请重新打开客服。")
        session = app.state.store.get_session() or {}
        return hashlib.sha256(json.dumps([app.state.settings.control_base_url,
            session.get("tenant_id", app.state.settings.tenant_id), str(auth["user"]["id"])], ensure_ascii=False).encode()).hexdigest()

    def lease(request, auth):
        instance = manager.leases.get(request.headers.get("x-superip-native", ""))
        current = owner(request, auth)
        if not instance or instance["closed"] or instance["owner"] != current or instance["stamp"] != app.state.local_agent_session_stamp():
            raise error(403, "native_session_ended", "客服所属登录已结束，请从工作台重新打开。")
        return current

    @router.get("/status")
    def status(request: Request, auth=Depends(authenticated)):
        with session_lock:
            state = manager.public_status(owner(request, auth))
            component = app.state.runtime_components.status("customer-service", owner=str(auth["user"]["id"]))
            if state["available"]:
                component = {**component, "status": "ready"}
            return {**state, "component": {**component, **app.state.speech_setup_directory()}}

    @router.post("/launch")
    async def launch(body: NativeLaunch, request: Request, auth=Depends(authenticated)):
        with session_lock:
            current, stamp = owner(request, auth), request.state.auth_session_stamp
        return await manager.launch(current, stamp, auth, str(request.base_url).rstrip("/"), body.entry)

    @router.post("/stop")
    async def stop(request: Request, auth=Depends(authenticated)):
        with session_lock:
            current = owner(request, auth)
        await manager.stop(current)
        return manager.public_status(current)

    @router.post("/navigation/ack")
    def acknowledge_navigation(body: NativeNavigationAck, request: Request, auth=Depends(authenticated)):
        with session_lock:
            instance = manager.instances.get(owner(request, auth))
            if instance and instance["stamp"] == request.state.auth_session_stamp and (instance.get("navigation") or {}).get("id") == body.id:
                instance["navigation_ack"] = body.id
            return {"saved": True}

    @router.get("/lease")
    def check_lease(request: Request, auth=Depends(authenticated)):
        with session_lock:
            lease(request, auth)
            return {"active": True}

    @router.get("/knowledge")
    def knowledge(request: Request, auth=Depends(authenticated)):
        with session_lock:
            current = lease(request, auth)
            return {"items": app.state.customer_knowledge["native_documents"](current)}

    @router.get("/runtime")
    def runtime(request: Request, auth=Depends(authenticated)):
        with session_lock:
            lease(request, auth)
            return app.state.local_agent_config(str(auth["user"]["id"])).model_dump()

    @router.put("/runtime")
    async def save_runtime(request: Request, auth=Depends(authenticated)):
        from .local_agent import AgentConfig, cli_command
        from pydantic import ValidationError
        try:
            value = AgentConfig.model_validate(await request.json())
            cli_command(value.provider, value.executable)
        except (ValueError, ValidationError):
            raise error(400, "agent_not_found", "本机 AI 配置不正确，请检查程序路径。") from None
        with session_lock, app.state.store.transaction() as db:
            lease(request, auth)
            uid = str(auth["user"]["id"])
            app.state.local_agent_config(uid)
            db.execute("INSERT INTO local_agent_settings VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value", (uid, value.model_dump_json()))
            return value.model_dump()

    @router.post("/knowledge")
    def write_knowledge(body: NativeKnowledgeMutation, request: Request, auth=Depends(authenticated)):
        from .customer_service import DocumentInput
        with session_lock:
            current = lease(request, auth)
            if body.action == "import":
                value = DocumentInput(title=body.title, content=body.content)
                return app.state.customer_knowledge["save"](current, value)
            if body.action == "withdraw":
                app.state.customer_knowledge["withdraw"](current, body.id)
                return {"saved": True}
            raise error(400, "invalid_request", "知识操作不合法。")

    return router
