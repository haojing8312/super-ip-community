"""Configure detected local hosts without changing their trust or approval policy."""
import json
import os
from pathlib import Path
import secrets
import threading
import tomllib
from typing import Literal
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from .oem import connector_name
from .workbuddy_setup import write_json


class AgentConnections:
    def __init__(self, data_dir, workbuddy, codex_profile=None):
        self.workbuddy = workbuddy
        self.data = Path(data_dir) / "agent-connections"
        self.codex = Path(codex_profile) if codex_profile is not None else Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.lock = threading.RLock()

    def preferences(self):
        return self.workbuddy.read(self.data / "preferences.json", {"auto_configure": False})

    def set_preferences(self, enabled):
        with self.lock:
            self.data.mkdir(parents=True, exist_ok=True)
            write_json(self.data / "preferences.json", {"auto_configure": enabled})
        return {"auto_configure": enabled}

    def codex_status(self):
        if not self.codex.is_dir():
            return {"client": "codex", "name": "Codex", "status": "not_detected", "message": "安装并打开一次 Codex 后，可在这里配置。"}
        path = self.codex / "config.toml"
        try:
            config = tomllib.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
            entry = config.get("mcp_servers", {}).get(connector_name())
            expected = {"command": self.workbuddy.command, "args": self.workbuddy.args}
            if entry is None:
                status, message = "missing", "尚未配置工作台连接。"
            elif all(entry.get(key) == value for key, value in expected.items()) and entry.get("enabled") is not False:
                status, message = "configured", "配置已就绪。请在 Codex 新建对话；如有授权提示，按提示完成。"
            else:
                status, message = "conflict", "已有同名配置或连接已停用，原设置已保留。请在 Codex 中核对。"
        except (OSError, ValueError, AttributeError, TypeError):
            status, message = "conflict", "暂时无法读取 Codex 配置，原设置已保留。"
        return {"client": "codex", "name": "Codex", "status": status, "message": message}

    def status(self, user):
        try:
            wb = self.workbuddy.status(user)
            state = "not_detected" if not wb["detected"] else wb["connector"]["status"]
            if state == "configured" and wb["verification"]["status"] == "verified":
                state = "verified"
            messages = {"not_detected": "安装并打开一次 WorkBuddy 后，可在这里配置。", "missing": "尚未配置工作台连接。", "conflict": "已有配置需要核对，原设置已保留。", "configured": "配置已就绪。请在 WorkBuddy 中启用或信任工作台连接。", "verified": "已完成调用验证，可继续使用 WorkBuddy。"}
            wb_public = {"client": "workbuddy", "name": "WorkBuddy", "status": state, "message": messages[state], "skills_need_attention": any(item["status"] != "current" for item in wb["skills"])}
        except (OSError, ValueError):
            wb_public = {"client": "workbuddy", "name": "WorkBuddy", "status": "conflict", "message": "暂时无法读取 WorkBuddy 配置，原设置已保留。"}
        return {**self.preferences(), "clients": [wb_public, self.codex_status()]}

    def configure_codex(self):
        with self.lock:
            state = self.codex_status()
            if state["status"] == "configured":
                return
            if state["status"] != "missing":
                raise ValueError(state["message"])
            path = self.codex / "config.toml"
            if self.codex.is_symlink() or (hasattr(self.codex, "is_junction") and self.codex.is_junction()) or path.is_symlink():
                raise ValueError("配置位置是链接，请在 Codex 中手动添加工作台连接。")
            before = path.read_bytes() if path.exists() else None
            text = (before or b"").decode("utf-8-sig")
            name = json.dumps(connector_name(), ensure_ascii=False)
            block = f'\n\n[mcp_servers.{name}]\ncommand = {json.dumps(self.workbuddy.command, ensure_ascii=False)}\nargs = {json.dumps(self.workbuddy.args, ensure_ascii=False)}\n'
            after = text + block
            tomllib.loads(after)
            backup = self.data / "backups" / secrets.token_hex(12)
            backup.mkdir(parents=True, exist_ok=False)
            if before is not None:
                (backup / "config.toml").write_bytes(before)
            if (path.read_bytes() if path.exists() else None) != before:
                raise ValueError("Codex 配置刚刚发生变化，请重试。")
            temporary = path.with_name(f".superip-{secrets.token_hex(8)}.tmp")
            try:
                temporary.write_bytes((before or b"") + block.encode("utf-8"))
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)

    def configure(self, user, client):
        with self.lock:
            if client == "workbuddy":
                self.workbuddy.install(user)
            else:
                self.configure_codex()
            return self.status(user)

    def auto_configure(self, user):
        with self.lock:
            if not self.preferences().get("auto_configure", False):
                return self.status(user)
            for client in self.status(user)["clients"]:
                if client["status"] != "missing":
                    continue
                try:
                    self.configure(user, client["client"])
                except (ValueError, OSError):
                    pass  # Startup remains usable; unresolved state stays visible.
            return self.status(user)


class ConfigureInput(BaseModel):
    client: Literal["workbuddy", "codex"]


class PreferenceInput(BaseModel):
    auto_configure: bool


def create_agent_connections_router(app, authenticated, error):
    router = APIRouter(prefix="/api/agent-connections")
    manager = AgentConnections(app.state.settings.data_dir, app.state.workbuddy_setup)
    app.state.agent_connections = manager

    @router.get("")
    def status(auth=Depends(authenticated)):
        return manager.status(str(auth["user"]["id"]))

    @router.post("/configure")
    def configure(body: ConfigureInput, auth=Depends(authenticated)):
        try:
            return manager.configure(str(auth["user"]["id"]), body.client)
        except (ValueError, OSError):
            raise error(409, "connection_configuration_required", "连接尚未配置完成，原设置已保留。请查看连接详情后重试。") from None

    @router.post("/auto")
    def auto(auth=Depends(authenticated)):
        return manager.auto_configure(str(auth["user"]["id"]))

    @router.put("/preferences")
    def preferences(body: PreferenceInput, auth=Depends(authenticated)):
        return manager.set_preferences(body.auto_configure)

    return router
