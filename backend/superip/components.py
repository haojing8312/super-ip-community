"""Authenticated inventory of local components, sharing existing preparation services."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
import time

from fastapi import APIRouter, Depends, Request

from .media import load_config
from .media_preflight import command_check, executable, run_preflight
from .workflow_readiness import workflow_readiness
from .runtime_paths import component_root, shared_node


def _item(identifier, title, description, status, message, action="none", **fields):
    return {"id": identifier, "title": title, "description": description,
            "status": status, "message": message, "action": action, **fields}


class ComponentCatalog:
    """Read-only probes are cached per account/configuration; jobs stay live."""
    def __init__(self, app, data_dir: Path):
        self.app, self.data_dir = app, Path(data_dir)
        self._lock = threading.RLock()
        self._probe_lock = threading.Lock()
        self._cache = {}

    def _agent_config(self, owner):
        try:
            row = self.app.state.store.one("SELECT value FROM local_agent_settings WHERE user_id=?", (owner,))
            return json.loads(row["value"]) if row else {}
        except (sqlite3.OperationalError, ValueError, TypeError):
            return {}

    def _video(self, config):
        paths = {name: executable(config.get(name) or name) for name in ("ffmpeg", "ffprobe")}
        checks = [command_check(name, name, [path, "-version"]) for name, path in paths.items()]
        basic_ready = all(check["status"] == "ok" for check in checks)
        def require_names(required):
            def interpret(output):
                names = {parts[1] for line in output.splitlines() if len(parts := line.split()) >= 2}
                missing = sorted(required - names)
                return not missing, "缺少：" + "、".join(missing) if missing else "所需能力齐全"
            return interpret
        features = []
        if basic_ready:
            features = [command_check("filters", "视频滤镜", [paths["ffmpeg"], "-hide_banner", "-filters"],
                                      require_names({"drawtext", "subtitles", "overlay", "scale", "atempo", "amix"})),
                        command_check("encoders", "视频编码", [paths["ffmpeg"], "-hide_banner", "-encoders"],
                                      require_names({"libx264", "aac"}))]
        ready = basic_ready and all(item["status"] == "ok" for item in features)
        return _item("video-tools", "视频读写工具", "读取视频、导出剪辑和烧录字幕，共用 FFmpeg 与 FFprobe。",
                         "ready" if ready else "not_ready", "视频工具、字幕滤镜及编码器检查通过" if ready else
                         "；".join(item["detail"] for item in features if item["status"] != "ok") if basic_ready else "需要配置可用的 FFmpeg 与 FFprobe",
                         "configure", path="；".join(path for path in paths.values() if path),
                         version=checks[0]["detail"] if basic_ready else None,
                         capabilities={"inspect": basic_ready, "render": ready})

    def _renderer(self, config=None):
        root = component_root("video-render", self.data_dir)
        runtime = root / "runtime"
        node = shared_node(runtime)
        cli = runtime / "node_modules/@remotion/cli/remotion-cli.js"
        browser = next((str(Path(value)) for value in (
            (config or {}).get("render_browser", ""),
            os.environ.get("SUPERIP_TALKCRAFT_BROWSER", ""),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe")
            if value and Path(value).is_file()), None)
        checked = command_check("node", "Node", [str(node), "--version"]) if node.is_file() else None
        ready = bool(checked and checked["status"] == "ok" and cli.is_file() and (browser or os.name != "nt"))
        return _item("video-render", "视频包装运行工具", "制作字幕、动效与画面包装；渲染时使用本机浏览器。",
                     "ready" if ready else "not_ready", "随包工具与浏览器检查通过" if ready else "视频包装工具或浏览器缺失，请检查制作环境或修复客户端安装",
                     "configure", path=str(runtime), version=checked["detail"] if checked else None)

    def _agent(self, config):
        provider = config.get("provider", "codex")
        if provider == "codebuddy":
            manager = getattr(self.app.state, "codebuddy_installer", None)
            state = manager.status(config.get("executable", ""), include_latest=False) if manager else {}
            return _item("local-agent", "AI 写作工具", "按已选择的 Codex 或 WorkBuddy 设置使用，登录和模型授权在工具设置中完成。",
                         "running" if state.get("operation", {}).get("state") == "running" else "ready" if state.get("installed") else "not_ready",
                         "WorkBuddy 程序可运行；登录与模型调用请在工具设置检查" if state.get("installed") else "WorkBuddy 尚未准备，请打开 AI 工具设置安装或配置",
                         "open_agent", path=state.get("executable"), version=state.get("version"))
        from .local_agent import cli_command
        try:
            command = cli_command(provider, config.get("executable", ""))
            checked = command_check("agent", provider, [*command, "--version"])
        except (ValueError, OSError):
            checked, command = None, []
        ready = checked and checked["status"] == "ok"
        return _item("local-agent", "AI 写作工具", "按已选择的 Codex 或 WorkBuddy 设置使用，登录和模型授权在工具设置中完成。",
                     "ready" if ready else "not_ready", "AI 工具程序可运行；登录与模型调用请在工具设置检查" if ready else "未找到可运行的 AI 工具，请打开工具设置",
                     "open_agent", path=command[0] if command else None, version=checked["detail"] if ready else None)

    def _workbuddy(self, owner):
        manager = getattr(self.app.state, "workbuddy_setup", None)
        try:
            state = manager.status(owner) if manager else {}
            ready = state.get("connector", {}).get("status") == "configured" and state.get("verification", {}).get("status") == "verified"
            return _item("workbuddy", "WorkBuddy 连接与配套技能", "检测当前账号的连接器配置和既有验证，不更改 WorkBuddy 配置。",
                         "ready" if ready else "not_ready", "连接配置及已有验证可用" if ready else "请打开 WorkBuddy 连接页面完成安装、授权与连接验证",
                         "open_workbuddy", path=state.get("profile_path"))
        except (ValueError, OSError):
            return _item("workbuddy", "WorkBuddy 连接与配套技能", "连接工作台与 WorkBuddy。", "error",
                         "连接配置暂时无法读取，请打开连接页面检查", "open_workbuddy")

    def _production(self, config):
        # Speech model installation is retired. Existing avatar-only workflows
        # keep their independent capability; never probe local TTS or ASR here.
        from .production_avatar import supported_capabilities
        state = supported_capabilities(config)
        return [_item("local-digitalhuman", "本机数字人", "使用已有音频制作人物口型，不生成本机配音。",
                      "ready" if state["configured"] else "optional",
                      "已有音频可继续用于人物口型制作。" if state["configured"] else "云端制作无需安装本机数字人环境。",
                      "configure")]

    def _workflow_dependencies(self, owner):
        cloud, publisher = {}, {}
        service = getattr(self.app.state, "cloud_media", None)
        if service:
            from .cloud_media import CloudMediaError
            try:
                cloud = service.capabilities(owner)
            except CloudMediaError as exc:
                cloud = {"enabled": False, "error_code": exc.code}
        integrations = getattr(self.app.state, "integrations", None)
        if integrations:
            values = integrations.list(owner).get("items", [])
            value = next((item for item in values if item.get("id") == "aitoearn"), {})
            publisher = {key: value.get(key) for key in ("configured", "status")}
            publishing = getattr(self.app.state, "publishing", None)
            if publisher.get("configured") and publishing:
                from .publishing import PublishingError
                from .integrations import IntegrationError
                try:
                    catalog = publishing.catalog(owner)
                    channels = []
                    for identifier, name in (("douyin", "抖音"), ("xhs", "小红书"), ("wxSph", "视频号")):
                        platform = next((item for item in catalog.get("platforms", []) if item.get("id") == identifier), {})
                        accounts = [item for item in catalog.get("accounts", []) if item.get("platform") == identifier]
                        channels.append({"id": identifier, "name": name, "bound": bool(accounts),
                                         "mode": "plugin" if platform.get("auth_type") == "plugin" else "api",
                                         "api_ready": platform.get("video_supported") is True and any(item.get("selectable") is True for item in accounts)})
                    publisher["channels"] = channels
                except (PublishingError, IntegrationError) as exc:
                    publisher.update(status="failed", error_code=exc.code)
        return cloud, publisher

    def snapshot(self, auth, *, refresh=False):
        # Multiple windows must not start duplicate heavyweight runtime probes.
        with self._probe_lock:
            return self._snapshot(auth, refresh=refresh)

    def _snapshot(self, auth, *, refresh=False):
        owner = str(auth["user"]["id"])
        config = load_config(self.app.state.store, owner)
        agent_config = self._agent_config(owner)
        key = (owner, hashlib.sha256(json.dumps([config, agent_config,
               str(component_root("video-render", self.data_dir))], sort_keys=True).encode()).hexdigest())
        with self._lock:
            cached = self._cache.get(key)
        if refresh or cached is None or time.monotonic() - cached[0] > 60:
            # These probes call fixed version/check commands, never generation
            # or installers. Independent runtimes are checked in parallel.
            with ThreadPoolExecutor(max_workers=6, thread_name_prefix="component-check") as pool:
                futures = [pool.submit(self._video, config), pool.submit(self._renderer, config),
                           pool.submit(self._agent, agent_config), pool.submit(self._workbuddy, owner),
                           pool.submit(self._production, config)]
                workflow_future = pool.submit(self._workflow_dependencies, owner)
                extra = []
                for future in futures:
                    value = future.result()
                    extra.extend(value if isinstance(value, list) else [value])
                cloud, publisher = workflow_future.result()
            with self._lock:
                self._cache = {old_key: value for old_key, value in self._cache.items() if old_key[0] != owner}
                self._cache[key] = (time.monotonic(), extra, cloud, publisher)
        else:
            extra = cached[1]
            cloud, publisher = cached[2:4]
        items = []
        for capability, identifier, title in (
            ("asr", "speech-asr", "云端语音转写"),
            ("alignment", "speech-alignment", "云端逐字对齐与气口分析"),
        ):
            state = self.app.state.speech_setup_status(auth, capability)
            items.append(_item(identifier, title, "使用云端服务，处理前确认费用，无需安装本机语音模型。",
                state["status"], state.get("message", "云语音服务暂不可用"), "none",
                backend="volcengine_cloud", capability=capability, job=None,
                download_bytes=0, local_installation_supported=False, history=state.get("history")))
        # Downloads change outside the cached read-only probes.
        manager = getattr(self.app.state, "runtime_components", None)
        if manager:
            extra = list(extra)
            for identifier, title, description in (
                ("customer-service", "客服组件", "打开客服窗口、读取客服知识与使用本机 AI 回复。"),
                ("video-render", "视频包装运行工具", "制作字幕、动效与画面包装，按需准备。"),
                ("native-edit", "原生剪辑运行工具", "完整的本机剪辑、视频读写与图像处理环境。"),
            ):
                state = manager.status(identifier, owner=owner)
                if state["status"] == "unavailable":
                    continue  # Source/legacy installations use existing probes.
                if identifier == "video-render" and state["status"] == "ready":
                    probe = next((item for item in extra if item["id"] == identifier), None)
                    if probe is None:
                        probe = self._renderer(config)
                    state = {**state, **probe}
                    state["available"] = state["status"] == "ready"
                    action = "none" if state["status"] == "ready" else "configure"
                else:
                    action = "prepare"
                extra = [item for item in extra if item["id"] != identifier]
                extra.append({**state, "title": title, "description": description, "action": action})
        return {**self.app.state.speech_setup_directory(), "data_dir": str(self.data_dir), "items": [*items, *extra],
                "workflow": workflow_readiness(self.app.state.store, owner, [*items, *extra],
                                               execution=config.get("execution", "local"), cloud=cloud, publisher=publisher),
                "download_policy": "自动测速选择可信国内镜像，固定版本与哈希校验，自有服务器兜底"}


def create_components_router(app, authenticated, error, data_dir: Path, session_lock=None):
    from contextlib import nullcontext
    from .runtime_components import RuntimeComponentError
    router = APIRouter(prefix="/api/components")
    catalog = ComponentCatalog(app, data_dir)

    @router.get("/status")
    def status(auth=Depends(authenticated)):
        return catalog.snapshot(auth)

    @router.post("/check")
    def check(auth=Depends(authenticated)):
        return catalog.snapshot(auth, refresh=True)

    @router.post("/{component_id}/prepare", status_code=202)
    def prepare(component_id: str, request: Request, auth=Depends(authenticated)):
        if component_id in {"customer-service", "video-render", "native-edit"}:
            if not getattr(app.state, "runtime_components", None):
                raise error(409, "component_manual_setup", "此组件请使用专用设置或管理员离线包准备")
            with (session_lock or nullcontext()), app.state.updater.lock:
                if request.state.auth_session_stamp != app.state.local_agent_session_stamp():
                    raise error(409, "session_changed", "登录状态已变化，请重试。")
                guard = app.state.speech_setup_directory()
                if not guard["workdir_ready"]:
                    raise error(409, "workdir_not_ready", guard["workdir_message"])
                if app.state.updater.installing or app.state.updater.scheduled:
                    raise error(409, "update_in_progress", "软件更新正在进行，请完成后再准备组件。")
                try:
                    return {**app.state.runtime_components.prepare(str(auth["user"]["id"]), component_id), **guard}
                except RuntimeComponentError as exc:
                    raise error(exc.status, exc.code, exc.message) from None
        if component_id in {"speech-asr", "speech-alignment"}:
            from .speech_history import RETIRED_MESSAGE
            raise error(410, "local_speech_retired", RETIRED_MESSAGE)
        raise error(409, "component_manual_setup", "此组件请使用专用设置准备")

    @router.post("/{component_id}/cancel")
    def cancel(component_id: str, request: Request, auth=Depends(authenticated)):
        with (session_lock or nullcontext()):
            if request.state.auth_session_stamp != app.state.local_agent_session_stamp():
                raise error(409, "session_changed", "登录状态已变化，请重试。")
            try:
                return app.state.runtime_components.cancel(str(auth["user"]["id"]), component_id)
            except RuntimeComponentError as exc:
                raise error(exc.status, exc.code, exc.message) from None

    return router
