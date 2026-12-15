"""Shared desktop/CLI/MCP entry points for first-use preparation."""
import asyncio
import os
import subprocess
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StrictBool

from .local_agent import cli_command
from .setup_runtime import SetupRuntime
from .setup_service import PreparationIssue, SetupService
from .source_platform_setup import SourcePlatformSetup


class SetupPlanInput(BaseModel):
    scope: Literal["recommended", "complete"] = "recommended"


class SetupStartInput(SetupPlanInput):
    request_id: str = Field(min_length=1, max_length=128)
    plan_id: str = Field(min_length=64, max_length=64)
    install: StrictBool = False
    model_test: StrictBool = False


def create_setup_router(app, authenticated, error, directory, confirm_directory):
    router = APIRouter(prefix="/api/setup")
    adapter = SetupRuntime(app, authenticated, directory, confirm_directory)
    service = SetupService(app.state.settings.data_dir / "setup", adapter)
    app.state.environment_setup = service
    def current_owner():
        session = app.state.store.get_session()
        return str(session.get("user", {}).get("id", "")) if session else None
    def platform_activity(uid, running):
        with app.state.store.transaction() as db:
            db.execute("INSERT INTO source_platform_setup_jobs VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET status=excluded.status",
                       (uid, "running" if running else "finished"))
    platform = SourcePlatformSetup(app.state.settings.data_dir, current_owner,
        lambda: not directory().get("welcome_needed") and not directory().get("requires_restart"), platform_activity)
    app.state.source_platform_setup = platform
    platform.native_service = lambda: getattr(app.state, 'browser_service', None)
    login_lock = asyncio.Lock()

    def owner(auth):
        return str(auth["user"]["id"])

    @router.get("/status")
    def status(auth=Depends(authenticated)):
        return {**service.status(owner(auth)), "source_platform": platform.status(owner(auth))}

    @router.post("/source-platform/{action}")
    def source_platform(action: Literal["login", "check", "cancel"], request: Request, auth=Depends(authenticated)):
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请在准备向导中亲自操作平台登录。")
        try:
            with adapter.mutation_lock():
                adapter.guard(owner(auth))
                return platform.cancel(owner(auth)) if action == "cancel" else platform.start(owner(auth), interactive=action == "login")
        except ValueError as exc:
            raise error(409, "source_platform_not_ready", str(exc)) from None

    @router.post("/dismiss")
    def dismiss(auth=Depends(authenticated)):
        return service.dismiss(owner(auth))

    @router.post("/resume-after-restart")
    def resume_after_restart(auth=Depends(authenticated)):
        return service.resume_after_restart(owner(auth))

    @router.post("/plan")
    async def plan(body: SetupPlanInput, auth=Depends(authenticated)):
        return await service.plan(owner(auth), body.scope)

    @router.post("/runs", status_code=202)
    async def start(body: SetupStartInput, auth=Depends(authenticated)):
        try:
            return await service.start(owner(auth), body.request_id, body.scope, install=body.install,
                                       model_test=body.model_test, plan_id=body.plan_id)
        except PreparationIssue as exc:
            raise error(409, exc.code, exc.message) from None

    @router.post("/runs/{run_id}/cancel")
    async def cancel(run_id: str, auth=Depends(authenticated)):
        try:
            return await service.cancel(owner(auth), run_id)
        except PreparationIssue as exc:
            raise error(404, exc.code, exc.message) from None

    @router.get("/diagnostics")
    def diagnostics(auth=Depends(authenticated)):
        return service.diagnostics(owner(auth))

    @router.post("/agent-login")
    async def login(auth=Depends(authenticated)):
        uid = owner(auth)
        adapter.guard(uid)
        config = app.state.local_agent_config(uid)
        try:
            command = cli_command(config.provider, config.executable)
        except ValueError:
            raise error(409, "agent_missing", "请先自动准备 AI 助手，再登录。") from None
        if os.name != "nt":
            raise error(409, "login_window_unavailable", "请在 AI 工具设置中完成登录。")
        if app.state.codebuddy_installer.running or app.state.local_agent_busy:
            raise error(409, "agent_busy", "AI 助手正在准备或使用，请完成后再登录。")
        async with login_lock:
            if adapter.login_process and adapter.login_process.poll() is None:
                return {"message": "浏览器登录页面已打开，完成授权后工作台将自动继续。"}
            # A hidden TUI would strand the user at its login-method prompt.
            # Use the official browser UI; --open also handles gateway authentication.
            command += (["--serve", "--open", "--host", "127.0.0.1"]
                        if config.provider == "codebuddy" else ["login"])
            try:
                adapter.login_process = await asyncio.to_thread(subprocess.Popen, command,
                    cwd=adapter.scratch(uid), stdin=subprocess.DEVNULL,
                    env={**os.environ, 'DISABLE_AUTOUPDATER': '1'},
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW)
            except OSError:
                raise error(409, "login_start_failed", "无法启动登录页面，请检查 AI 工具安装后重试。") from None
        return {"message": "正在打开浏览器登录页面，完成授权后工作台将自动继续。"}

    return router
