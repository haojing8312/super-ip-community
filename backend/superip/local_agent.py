"""Foreground local CLI conversations. Business writes go through existing MCP."""
from .ai_policies import render_policy
from .task_concurrency import task_key
import asyncio
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .agent_models import ModelDiscoveryError, discover_agent_models
from .agent_detection import AgentDetection
from .codebuddy_install import CodeBuddyInstaller, find_codebuddy, AGENT_BUSY_MESSAGE
from .workbuddy_setup import WorkBuddySetup

SKILLS = {
    "ip": ["superip-ip-positioning-interview"],
    "benchmarks": ["superip-benchmark-discovery", "superip-benchmark-analysis"],
    "creation": ["superip-content-creation"],
    "daily_topics": ["superip-benchmark-analysis", "superip-content-creation"],
}
MCP_READY_TIMEOUT_SECONDS = 180


class AgentConfig(BaseModel):
    provider: Literal["codex", "codebuddy"] = "codex"
    executable: str = Field(default="", max_length=1024)
    model: str = Field(default="", max_length=128)


class AgentTurn(BaseModel):
    scene: Literal["ip", "benchmarks", "creation", "daily_topics"]
    message: str = Field(min_length=1, max_length=12000)
    context_id: str = Field(default="", max_length=128)


class CodeBuddyInstallInput(BaseModel):
    action: Literal["install", "update"]


def cli_command(provider, configured="", *, node_executable=""):
    from .channel_protocol import AgentCommand
    found = (find_codebuddy(configured) if provider == "codebuddy" else
             configured or shutil.which(provider) or shutil.which(provider + ".cmd"))
    if not found or not Path(found).is_file():
        raise ValueError(f"未找到 {provider}，请在本地 Agent 设置中指定程序路径")
    executable = Path(found).resolve()
    if executable.suffix.lower() in (".cmd", ".ps1", ".bat"):
        relative = "@openai/codex/bin/codex.js" if provider == "codex" else "@tencent-ai/codebuddy-code/bin/codebuddy"
        script = executable.parent / "node_modules" / relative
        node = node_executable or shutil.which("node")
        if not script.is_file() or not node or not Path(node).is_file():
            raise ValueError("无法解析 npm 启动器，请指定原生可执行文件")
        return AgentCommand(provider, [node, str(script)])
    return AgentCommand(provider, [str(executable)])


def answer_from(event):
    if event.get("type") == "item.completed" and event.get("item", {}).get("type") == "agent_message":
        return event["item"].get("text", "")
    if event.get("type") == "result":
        return event.get("result", "")
    return ""


async def stop_process(process):
    if process.returncode is not None:
        return
    if os.name == "nt":
        killer = await asyncio.create_subprocess_exec("taskkill", "/PID", str(process.pid), "/T", "/F",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            creationflags=0x08000000)
        await killer.wait()
    else:
        process.kill()
    await process.wait()


async def stop_process_before_release(process):
    """Keep the install gate closed until cancellation cleanup has finished."""
    cleanup = asyncio.create_task(stop_process(process))
    while True:
        try:
            await asyncio.shield(cleanup)
            return
        except asyncio.CancelledError:
            if cleanup.done():
                await cleanup
                return


def register_local_agents(app, authenticated, ApiError):
    router = APIRouter(prefix="/api/local-agent")
    tokens = {}
    verified_tokens = {}
    busy = set()
    app.state.local_agent_tokens = tokens
    app.state.local_agent_verified_tokens = verified_tokens
    app.state.local_agent_busy = busy
    installer = CodeBuddyInstaller(command_for=lambda path: cli_command("codebuddy", str(path)), evidence_root=app.state.settings.data_dir, allow_install=False)
    app.state.codebuddy_installer = installer
    detector = AgentDetection(lambda provider, path: cli_command(provider, path), evidence_root=app.state.settings.data_dir)
    app.state.agent_detection = detector
    from .text_prewarm import TextPrewarm
    app.state.text_prewarm = TextPrewarm(app.state.settings.data_dir / 'text-runtime',
        allowed=lambda: not installer.running and not installer.quarantined)
    last_text_stamp = None

    def setup():
        with app.state.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS local_agent_settings (user_id TEXT PRIMARY KEY,value TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS local_agent_messages (id INTEGER PRIMARY KEY,user_id TEXT,scope TEXT,role TEXT,text TEXT)")

    def config(uid):
        setup()
        row = app.state.store.one("SELECT value FROM local_agent_settings WHERE user_id=?", (uid,))
        return AgentConfig(**json.loads(row["value"])) if row else AgentConfig()

    # Background video copy runs use the same account's explicit CLI settings
    # and the same global agent/install gate as foreground conversations.
    app.state.local_agent_config = config

    def session_stamp():
        nonlocal last_text_stamp
        session = app.state.store.get_session()
        if session and session.get("auth_protocol") == "member" and session.get("session_id"):
            session = {"session_id": session["session_id"], "user_id": session.get("user", {}).get("id"),
                       "tenant_id": session.get("tenant_id", 0)}
        stamp = hashlib.sha256(json.dumps(session, sort_keys=True).encode()).hexdigest()
        if last_text_stamp is not None and stamp != last_text_stamp:
            app.state.text_prewarm.clear()
        last_text_stamp = stamp
        return stamp

    app.state.local_agent_session_stamp = session_stamp

    async def detect(value):
        reservation = "detection:" + secrets.token_hex(12)
        try:
            installer.reserve_agent(busy, reservation, value.provider)
        except (RuntimeError, ValueError) as error:
            return detector.unknown(str(error))
        pending = asyncio.create_task(asyncio.to_thread(detector.detect, value.provider, value.executable))
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            # A disconnected settings page still owns its exact probe until
            # that child has finished cleanup. Other business tasks keep running.
            while not pending.done():
                try:
                    await asyncio.shield(pending)
                except asyncio.CancelledError:
                    continue
            pending.result()
            raise
        finally:
            installer.release_agent(busy, reservation)

    @router.post('/prepare-text')
    def prepare_text(auth=Depends(authenticated)):
        """Prepare a fresh, empty text session; never submit a model prompt."""
        uid = str(auth['user']['id'])
        value = config(uid)
        if value.provider != 'codebuddy':
            return {'preparing': False}
        from .production_metadata import PUBLICATION_PROMPT
        from .local_text_results import JSON_INSTRUCTION
        from .local_text_runner import text_invocation
        try:
            command, env = text_invocation(value, PUBLICATION_PROMPT + JSON_INSTRUCTION,
                                           runtime=app.state.text_prewarm)
            return {'preparing': app.state.text_prewarm.prepare(command, env, (uid, session_stamp()))}
        except (OSError, RuntimeError, ValueError):
            return {'preparing': False}

    def scope(body):
        return body.scene + ":" + body.context_id

    def save_message(uid, key, role, text):
        with app.state.store.transaction() as db:
            db.execute("INSERT INTO local_agent_messages(user_id,scope,role,text) VALUES(?,?,?,?)", (uid, key, role, text))

    @router.get("/settings")
    async def get_settings(auth=Depends(authenticated)):
        value = config(str(auth["user"]["id"]))
        detected = {}
        for provider in ("codex", "codebuddy"):
            detected[provider] = await detect(AgentConfig(provider=provider,
                executable=value.executable if value.provider == provider else ""))
        return {"config": value.model_dump(), "detected": detected}

    @router.post("/detect")
    async def detect_draft(body: AgentConfig, auth=Depends(authenticated)):
        return await detect(body)

    @router.put("/settings")
    def put_settings(body: AgentConfig, auth=Depends(authenticated)):
        uid = str(auth["user"]["id"])
        setup()
        try:
            cli_command(body.provider, body.executable)
        except ValueError as error:
            raise ApiError(400, "agent_not_found", str(error))
        with app.state.store.transaction() as db:
            db.execute("INSERT INTO local_agent_settings VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value", (uid, body.model_dump_json()))
        app.state.text_prewarm.clear()
        return {"saved": True}

    @router.post("/models")
    async def discover_models(body: AgentConfig, auth=Depends(authenticated)):
        if body.provider != "codebuddy":
            raise ApiError(400, "model_discovery_unsupported", "当前仅支持读取 WorkBuddy 的模型列表")
        uid = str(auth["user"]["id"])
        probe_key = f"{uid}:models:{secrets.token_hex(8)}"
        try:
            # Read-only probes may overlap when an executable draft changes.
            # Each still reserves the global gate against CLI installation.
            installer.reserve_agent(busy, probe_key, body.provider)
        except RuntimeError as error:
            raise ApiError(409, "codebuddy_install_busy", str(error)) from None
        except ValueError:
            raise ApiError(409, "agent_busy", "请先完成当前模型调用，再刷新模型列表") from None
        try:
            command = cli_command(body.provider, body.executable)
            workdir = app.state.settings.data_dir / "agent-workspaces" / hashlib.sha256(uid.encode()).hexdigest()[:20]
            workdir.mkdir(parents=True, exist_ok=True)
            catalog = await discover_agent_models(command, provider=body.provider, cwd=workdir)
            return {**catalog, "detection": {**detector.confirm(body.provider, body.executable, command=command),
                "message": "已读取程序返回的模型列表；实际调用仍需单独测试。"}}
        except ModelDiscoveryError as error:
            raise ApiError(503, "model_discovery_failed", str(error)) from None
        except ValueError as error:
            raise ApiError(400, "agent_not_found", str(error)) from None
        except OSError:
            raise ApiError(503, "model_discovery_failed", "暂时无法读取 WorkBuddy 模型列表，请检查程序路径后重试") from None
        finally:
            installer.release_agent(busy, probe_key)

    @router.get("/codebuddy/status")
    async def codebuddy_status(auth=Depends(authenticated)):
        value = config(str(auth["user"]["id"]))
        configured = value.executable if value.provider == "codebuddy" else ""
        status = await detect(AgentConfig(provider="codebuddy", executable=configured))
        return {**status, "latest_version": None, "update_available": None,
                "can_install": False, "can_update": False,
                "install_source": "missing" if status["state"] == "missing" else "other",
                "operation": installer.operation()}

    @router.post("/codebuddy/install")
    async def codebuddy_install(body: CodeBuddyInstallInput, auth=Depends(authenticated)):
        raise ApiError(410, "codebuddy_install_retired", "工作台已停止安装或更新 WorkBuddy，请使用官方指南准备程序后重新检测。")

    @router.get("/messages")
    def messages(scene: Literal["ip", "benchmarks", "creation", "daily_topics"], context_id: str = "", auth=Depends(authenticated)):
        setup()
        rows = app.state.store.all("SELECT role,text FROM local_agent_messages WHERE user_id=? AND scope=? ORDER BY id DESC LIMIT 30", (str(auth["user"]["id"]), scene + ":" + context_id))
        return {"items": list(reversed(rows))}

    @router.post("/edit-connection")
    def edit_connection(auth=Depends(authenticated)):
        from .edit_connection_check import check_edit_connection
        selected = config(str(auth["user"]["id"]))
        if selected.provider == "codex":
            from .channel_protocol import probe_codex
            return probe_codex(selected.executable)
        return check_edit_connection(selected.executable, app.state.settings.data_dir / "agent-checks")

    @router.post("/test")
    async def test_connection(body: AgentConfig, auth=Depends(authenticated)):
        uid = str(auth["user"]["id"])
        reservation = task_key(uid, "connection-test", body.provider)
        try:
            installer.reserve_agent(busy, reservation, body.provider)
        except RuntimeError as error:
            raise ApiError(409, "codebuddy_install_busy", str(error)) from None
        except ValueError as error:
            raise ApiError(409, "agent_busy", str(error)) from None
        process = None
        try:
            if body.provider == "codebuddy":
                from .local_text_runner import LocalTextError, run_text, run_threaded
                check_dir = app.state.settings.data_dir / "agent-checks" / hashlib.sha256(uid.encode()).hexdigest()[:20]
                tested_command = cli_command(body.provider, body.executable)
                reply = await run_threaded(run_text, body,
                    "你只做连接检查。关闭思考，不使用工具，直接输出 SUPERIP_AGENT_OK。", "回复连接检查标记。",
                    check_dir, timeout=20, first_text_timeout=15, task="connection",
                    command_override=tested_command, allow_legacy_result=True)
                if reply.strip() != "SUPERIP_AGENT_OK":
                    raise LocalTextError("unexpected_reply", "模型未返回预期回复，请检查模型选择后重试。")
                app.state.support_diagnostics.record("agent_test_succeeded", provider=body.provider, exit_code=0)
                return {"message": "AI 已成功回复；联网搜索和工作台工具请在具体任务中检查",
                        "detection": detector.confirm(body.provider, body.executable,
                            command=tested_command)}
            command = cli_command(body.provider, body.executable)
            if body.provider == "codex":
                command += ["exec", "--json", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only"]
            else:
                command += ["-p", "--verbose", "--output-format", "stream-json", "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
                command += ["--no-session-persistence", "--settings", '{"disableAllHooks":true}']
            if body.model:
                command += ["--model", body.model]
            command += ["Do not use tools. Reply exactly SUPERIP_AGENT_OK."]
            check_dir = app.state.settings.data_dir / "agent-checks" / hashlib.sha256(uid.encode()).hexdigest()[:20]
            check_dir.mkdir(parents=True, exist_ok=True)
            process = await asyncio.create_subprocess_exec(*command, cwd=check_dir, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **({"creationflags": 0x08000000} if os.name == "nt" else {}))
            stdout, stderr = await asyncio.wait_for(process.communicate(), 60)
            from .support_diagnostics import cli_failure_evidence
            evidence = cli_failure_evidence(stdout, stderr or b"", process.returncode)
            replies = []
            for line in stdout.splitlines():
                try:
                    event = json.loads(line)
                    if isinstance(event, dict):
                        replies.append(answer_from(event))
                except ValueError:
                    pass
            if process.returncode or not any("SUPERIP_AGENT_OK" in answer for answer in replies):
                app.state.support_diagnostics.record("agent_test_failed", provider=body.provider, **evidence)
                messages = {
                    "login_required": "模型服务提示登录或授权无效，请在对应工具中重新登录后测试。",
                    "quota_exceeded": "模型服务提示额度或余额不足，请在对应工具中检查。",
                    "rate_limited": "模型服务请求过于频繁，请稍后再测试。",
                    "model_unavailable": "当前模型不可用，请选择其他模型后测试。",
                    "cli_arguments": "当前工具不支持本次调用参数，请导出诊断日志并联系支持。",
                    "network_error": "模型服务连接失败，请检查网络；仍失败可导出诊断日志。",
                }
                raise ValueError(messages.get(evidence["category"], "模型未返回预期回复，请导出诊断日志并联系支持。"))
            app.state.support_diagnostics.record("agent_test_succeeded", provider=body.provider, exit_code=0)
            return {"message": "AI 已成功回复；联网搜索和工作台工具请在具体任务中检查"}
        except Exception as error:
            from .local_text_runner import LocalTextError
            if isinstance(error, LocalTextError):
                app.state.support_diagnostics.record("agent_test_failed", provider=body.provider,
                                                     category=error.category, error_type=type(error).__name__)
            else:
                app.state.support_diagnostics.record("agent_test_error", provider=body.provider, error_type=type(error).__name__)
            raise ApiError(502, "agent_test_failed", "模型测试超时，请稍后重试；仍失败可导出诊断日志。" if isinstance(error, TimeoutError) else
                           str(error) if isinstance(error, ValueError) else "模型测试未完成，请导出诊断日志并联系支持。")
        finally:
            try:
                if process:
                    await stop_process_before_release(process)
            finally:
                installer.release_agent(busy, reservation)

    # The first-use orchestrator calls these same validated business operations.
    app.state.setup_agent_save = put_settings
    app.state.setup_agent_test = test_connection

    @router.post("/turn")
    async def turn(body: AgentTurn, request: Request, auth=Depends(authenticated)):
        uid = str(auth["user"]["id"])
        value = config(uid)
        if value.provider == "codebuddy" and installer.running:
            raise ApiError(409, "codebuddy_install_busy", "WorkBuddy 正在安装或更新，请稍后对话")
        reservation = task_key(uid, "conversation", scope(body))
        if reservation in busy:
            raise ApiError(409, "agent_busy", AGENT_BUSY_MESSAGE)
        try:
            command = cli_command(value.provider, value.executable)
        except ValueError as error:
            raise ApiError(400, "agent_not_found", str(error))
        bundle = WorkBuddySetup(app.state.settings.data_dir)
        skill_text = []
        for name in SKILLS[body.scene]:
            file = bundle.bundle / "skills" / name / "SKILL.md"
            if not file.is_file():
                raise ApiError(503, "skill_missing", f"缺少技能：{name}")
            from .ai_policies import skill_bundle_text as managed_skill
            skill_text.append(managed_skill("integrations/workbuddy/skills/" + name + "/SKILL.md", file.read_text(encoding="utf-8")))
        history = messages(body.scene, body.context_id, auth)["items"][-20:]
        prompt = render_policy('local-agent.turn.1', None, {})
        prompt += "以下是本轮加载的业务技能：\n" + "\n\n".join(skill_text)
        prompt += "\n会话历史仅用于理解，数据版本必须重读：\n" + json.dumps(history, ensure_ascii=False)
        if body.scene == "ip":
            prompt += render_policy('local-agent.turn.2', None, {})
        else:
            prompt += "\n当前业务对象 ID：" + (body.context_id or "未指定，请读取列表后询问分析或修改范围，不擅自选择")
        prompt += "\n用户本轮要求：\n" + body.message
        if body.scene == 'benchmarks':
            prompt += render_policy('local-agent.turn.3', None, {})
        if body.scene == 'daily_topics':
            prompt += (render_policy('local-agent.turn.4', None, {}))
        stamp = session_stamp()
        token = secrets.token_urlsafe(32)
        workdir = app.state.settings.data_dir / "agent-workspaces" / hashlib.sha256(uid.encode()).hexdigest()[:20] / secrets.token_hex(12)
        workdir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env['DISABLE_AUTOUPDATER'] = '1'
        env["SUPERIP_AGENT_TOKEN"] = token
        env["SUPERIP_AGENT_SCENE"] = body.scene
        env["SUPERIP_LOCAL_PORT"] = str(request.url.port or 33720)
        if not getattr(sys, "frozen", False):
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
        mcp = {"command": bundle.command, "args": bundle.args, "env": {k: env[k] for k in ("SUPERIP_AGENT_TOKEN", "SUPERIP_AGENT_SCENE", "SUPERIP_LOCAL_PORT", "PYTHONPATH") if k in env}}
        if value.provider == "codex":
            command += ["exec", "--json", "--skip-git-repo-check", "--sandbox", "read-only", "--ephemeral", "-c", "web_search=\"live\""]
            for key, item in mcp.items():
                if key == "env":
                    for name, val in item.items():
                        command += ["-c", "mcp_servers.superip.env." + name + "=" + json.dumps(val)]
                else:
                    command += ["-c", "mcp_servers.superip." + key + "=" + json.dumps(item)]
            command += ["-"]
        else:
            command += ["-p", "--no-session-persistence", "--verbose", "--output-format", "stream-json", "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {"superip": mcp}}), "--allowedTools", "mcp__superip__*,Read,WebSearch,WebFetch,DeferExecuteTool,ToolSearch"]
            command += ["--settings", json.dumps({"permissions": {"allow": ["DeferExecuteTool", "ToolSearch", "mcp__superip__*", "Read", "WebSearch", "WebFetch"]}})]
        selected_model = getattr(prompt, "policy_model", "") or value.model
        if selected_model:
            command += ["--model", selected_model]
        try:
            installer.reserve_agent(busy, reservation, value.provider)
        except RuntimeError as error:
            raise ApiError(409, "codebuddy_install_busy", str(error)) from None
        except ValueError as error:
            raise ApiError(409, "agent_busy", str(error)) from None
        tokens[token] = stamp

        async def stream():
            process = None
            from .diagnostics.agent_evidence import AgentEvidence
            evidence = AgentEvidence(workdir, model=value.model, provider=value.provider, owner=uid,
                                     log=getattr(app.state, 'support_diagnostics', None))
            prompt_file = None
            def event(kind, text):
                return json.dumps({"type": kind, "text": text}, ensure_ascii=False) + "\n"
            try:
                save_message(uid, scope(body), "user", body.message)
                yield event("status", "正在启动 " + value.provider + "，加载业务 Skill 与工作台连接器…")
                invocation = list(command)
                if value.provider == "codebuddy":
                    # Headless CodeBuddy expects a positional prompt. Keep the
                    # conversation out of the process command line and below its
                    # Windows size limit by reading an owned, short-lived file.
                    prompt_file = workdir / ("turn-" + secrets.token_hex(12) + ".txt")
                    with prompt_file.open("x", encoding="utf-8") as handle:
                        handle.write(prompt)
                    invocation.append("请先调用 Read 读取本轮 UTF-8 指令文件 " + json.dumps(str(prompt_file), ensure_ascii=False)
                                      + "，再按其中的工作台技能处理用户请求。必须连接 superip MCP 读取当前业务数据，不要修改此指令文件。")
                process = await asyncio.create_subprocess_exec(*invocation, cwd=str(workdir), env=env, stdin=asyncio.subprocess.PIPE if value.provider == "codex" else asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=2**22, **({"creationflags": 0x08000000} if os.name == "nt" else {}))
                if value.provider == "codex":
                    process.stdin.write(prompt.encode("utf-8"))
                    await process.stdin.drain()
                    process.stdin.close()
                answers = []
                mcp_connected = value.provider != "codebuddy"
                ready_deadline = asyncio.get_running_loop().time() + MCP_READY_TIMEOUT_SECONDS
                async with asyncio.timeout(600):
                    while True:
                        if stamp != session_stamp():
                            raise ValueError("登录会话已变化，本轮执行停止")
                        mcp_connected = mcp_connected or verified_tokens.get(token) == stamp
                        if not mcp_connected and asyncio.get_running_loop().time() >= ready_deadline:
                            raise ValueError("工作台 MCP 尚未连接，请检查连接器后重试")
                        try:
                            line = await asyncio.wait_for(process.stdout.readline(), 1)
                        except asyncio.TimeoutError:
                            yield event("heartbeat", "")
                            continue
                        if not line:
                            break
                        try:
                            item = json.loads(line)
                            evidence.feed(item)
                        except ValueError:
                            continue
                        if item.get("type") == "system" and item.get("subtype") == "init":
                            servers = item.get("mcp_servers", [])
                            statuses = [str(s.get("status", "unknown")) for s in servers if s.get("name") == "superip"]
                            mcp_connected = mcp_connected or "connected" in statuses
                            # CodeBuddy may report an empty init before lazily
                            # attaching MCP. An authenticated tool call or later
                            # connected event verifies readiness; an empty init
                            # alone is neither success nor a terminal failure.
                            yield event("status", "工作台连接器已加载" if mcp_connected else "正在连接工作台 MCP…")
                        if item.get("is_error") or item.get("type") in ("error", "turn.failed"):
                            raise ValueError("Agent 执行失败，请检查本机登录、模型与工具配置")
                        answer = answer_from(item)
                        if answer:
                            if answer not in answers:
                                answers.append(answer)
                                yield event("answer", answer)
                        elif item.get("type") in ("item.started", "assistant"):
                            yield event("status", "Agent 正在分析或调用工具…")
                    code = await process.wait()
                if not (mcp_connected or verified_tokens.get(token) == stamp):
                    raise ValueError("工作台 MCP 未连接，本轮未完成，请检查连接器后重试")
                if code or not answers:
                    raise ValueError("Agent 未返回完整回答，请在设置中检查登录与模型")
                save_message(uid, scope(body), "assistant", "\n\n".join(answers))
                yield event("done", "本轮已结束；保存结果以业务页面为准")
            except asyncio.CancelledError:
                raise
            except Exception as error:
                message = "本轮执行超时，已停止" if isinstance(error, TimeoutError) else str(error)
                save_message(uid, scope(body), "system", message)
                yield event("error", message)
            finally:
                evidence.finish(exit_code=process.returncode if process else None)
                tokens.pop(token, None)
                verified_tokens.pop(token, None)
                try:
                    if process:
                        await stop_process_before_release(process)
                finally:
                    if prompt_file is not None:
                        try:
                            prompt_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                    installer.release_agent(busy, reservation)
        return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    app.include_router(router)
