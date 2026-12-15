"""Bounded CodeBuddy processes for durable learning jobs."""
from __future__ import annotations
from .task_concurrency import task_key

import asyncio
from .ai_policies import stored_scope
import json
import os
import signal
import threading
import uuid

from .creator import timestamp
from .ip_profile import encoded
from .local_agent import stop_process_before_release
from .production_metadata import _WindowsProcessJob


ACTIVE = ("queued", "running")
TERMINAL = ("completed", "incomplete", "failed", "cancelled", "interrupted")
MCP_CONTEXT_TIMEOUT_SECONDS = 180
LEARNING_RUN_TIMEOUT_SECONDS = 1800
# The real research-v2 run, including one schema correction, took 194 seconds.
# Leave five minutes for analysis and persistence within the existing total cap.
RESULT_SAVE_RESERVE_SECONDS = 300
MAX_AUTO_CONTINUATIONS = 2
MAX_ACCOUNT_SEARCHES = 6
MAX_RUN_EVENTS = 200
OBSERVED_TOOLS = {"mcp__superip__learning_context_get", "mcp__superip__learning_result_submit",
                  "mcp__superip__learning_sources_discover",
                  "mcp__superip__learning_sample_read", "ToolSearch", "DeferExecuteTool", "WebSearch", "WebFetch"}
OBSERVED_BY_DISPLAY = {name.removeprefix("mcp__superip__"): name for name in OBSERVED_TOOLS}
STAGE_CODES = {"queued", "starting", "reading_context", "generating"}
MCP_CODES = {"mcp_ready", "mcp_pending"}
TOOL_CODES = {"tool_started", "tool_ok", "tool_pending", "tool_error", "schema_validation"}
FATAL_TOOL_CODES = {"agent_scope_denied", "agent_session_changed", "login_required", "run_not_active",
                    "service_unavailable", "invalid_service", "invalid_configuration", "port_conflict"}
MCP_TOOLS = {name for name in OBSERVED_TOOLS if name.startswith("mcp__superip__")}
UNREADABLE_SOURCE_CODES = {"unsafe_url", "unsupported_source", "invalid_source", "invalid_homepage",
                           "evidence_unavailable", "account_mismatch", "invalid_sample", "invalid_page",
                           "parse_failed", "source_mismatch", "transcript_missing", "source_unavailable",
                           "sample_budget_exhausted"}
DIAGNOSTIC_ERROR_CODES = FATAL_TOOL_CODES | UNREADABLE_SOURCE_CODES | {
    "invalid_result_json", "result_count", "invalid_result", "invalid_reference", "invalid_evidence",
    "version_conflict", "spoken_evidence_required", "evidence_required", "sample_limit",
    "sample_read_pending", "sample_read_busy", "source_timeout", "platform_unavailable", "length_out_of_range"}
DIAGNOSTIC_ERROR_CODES |= {"account_works_unavailable", "browser_unavailable", "discovery_timeout",
                          "platform_verification_required", "homepage_required", "browser_profile_busy",
                          "browser_missing", "browser_launch_failed", "page_navigation_failed", "browser_disconnected", "mcp_disconnected"}
RESULT_REJECTION_CODES = {"invalid_result_json", "result_count", "invalid_result", "invalid_reference", "invalid_evidence"}


class LearningExecutionFailure(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def tool_error_codes(content, depth=0):
    """Extract only machine error codes; never retain or persist tool text."""
    if depth > 8:
        return set()
    if isinstance(content, list):
        return {code for item in content[:8] for code in tool_error_codes(item, depth + 1)}
    if isinstance(content, dict):
        found = set()
        error = content.get("error")
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            found.add(error["code"])
        for key in ("text", "content", "structuredContent", "output"):
            if key in content:
                found.update(tool_error_codes(content[key], depth + 1))
        return found
    if not isinstance(content, str):
        return set()
    if len(content) > 16384:
        return set()
    try:
        value = json.loads(content)
    except (ValueError, RecursionError):
        return set()
    return tool_error_codes(value, depth + 1) if isinstance(value, (dict, list)) else set()


def cli_session_id(value):
    """Accept only canonical UUID session IDs from the CLI's own stream."""
    if not isinstance(value, str):
        return None
    try:
        canonical = str(uuid.UUID(value))
        return canonical if canonical == value.lower() else None
    except ValueError:
        return None


async def classify_cli_stderr(stream, state):
    """Drain stderr concurrently and return a fixed diagnostic category only."""
    tail = ""
    while chunk := await stream.read(4096):
        excerpt = (tail + chunk.decode("utf-8", errors="replace")).lower()
        if any(value in excerpt for value in ("unknown option", "unrecognized option", "unsupported option",
                                               "invalid option", "unknown argument", "unrecognized arguments")):
            state["category"] = "unsupported_option"
        elif any(value in excerpt for value in ("session not found", "no session found", "unknown session",
                                                 "session does not exist", "could not find session", "cannot resume")):
            state["category"] = "missing_session"
        tail = excerpt[-256:]


def own_process_tree(process):
    """Attach the Windows CLI and MCP descendants to a kill-on-close job."""
    if os.name != "nt":
        return None
    transport = getattr(process, "_transport", None)
    underlying = transport.get_extra_info("subprocess") if transport else None
    if underlying is None or not getattr(underlying, "_handle", None):
        raise RuntimeError("WorkBuddy 进程树监护不可用，本次生成已停止")
    try:
        return _WindowsProcessJob(underlying)
    except OSError as exc:
        raise RuntimeError("WorkBuddy 进程树监护启动失败，本次生成已停止") from exc


def close_process_tree(process, owned_job):
    """Reap descendants even if the CLI parent has already exited."""
    if owned_job is not None:
        owned_job.close()
    elif os.name != "nt" and process is not None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def append_run_event(run, code, tool=None):
    """Persist bounded, allow-listed execution metadata with a stable cursor."""
    if code in MCP_CODES:
        ready_seen = run.get("mcp_ready_seen", False) or any(
            item.get("code") == "mcp_ready" for item in run.get("events", []))
        if ready_seen or (code == "mcp_pending" and any(
                item.get("code") == "mcp_pending" for item in run.get("events", []))):
            return
    if code in STAGE_CODES:
        kind = "stage"
    elif code in TERMINAL:
        kind = "lifecycle"
    elif code in MCP_CODES:
        kind = "mcp"
    elif code in TOOL_CODES:
        kind = "tool"
        if tool not in OBSERVED_TOOLS:
            return
    else:
        return
    seq = run.get("event_seq", 0) + 1
    event = {"seq": seq, "at": timestamp(), "kind": kind, "code": code}
    if kind == "tool":
        event["tool"] = tool.removeprefix("mcp__superip__")
    if code == "mcp_ready":
        run["mcp_ready_seen"] = True
    run["event_seq"] = seq
    run["events"] = (run.get("events", []) + [event])[-MAX_RUN_EVENTS:]


def observed_tool(item):
    """Resolve a deferred target from call metadata without retaining its args."""
    name = item.get("name")
    if name != "DeferExecuteTool":
        return name if name in OBSERVED_TOOLS else None
    arguments = item.get("input", item.get("arguments"))
    if isinstance(arguments, str) and len(arguments) <= 250000:
        try:
            arguments = json.loads(arguments)
        except (ValueError, RecursionError):
            arguments = None
    if isinstance(arguments, dict):
        target = arguments.get("toolName", arguments.get("tool_name"))
        if isinstance(target, str) and target in MCP_TOOLS:
            return target
    return name


def started_tools(event, calls):
    """Extract only allowed tool names from CLI call metadata, once per call."""
    rows = []
    if event.get("type") == "function_call":
        rows.append({"id": event.get("callId"), "name": event.get("name"), "arguments": event.get("arguments")})
    message = event.get("message", {})
    if isinstance(message, dict) and isinstance(message.get("content"), list):
        rows.extend(item for item in message["content"] if isinstance(item, dict) and item.get("type") == "tool_use")
    result, seen = [], set()
    for item in rows:
        name, call_id = observed_tool(item), item.get("id")
        key = call_id if call_id is not None else name
        if (name in OBSERVED_TOOLS and key not in seen
                and (call_id not in calls if call_id is not None else calls.get(None) != name)):
            result.append(name)
            seen.add(key)
    return result


def tool_events(event, calls, *, error_codes=None):
    """Read transport metadata only; never persist model text, args or thinking."""
    rows = []
    if event.get("type") == "function_call":
        rows.append({"type": "tool_use", "id": event.get("callId"), "name": event.get("name"),
                     "arguments": event.get("arguments")})
    elif event.get("type") == "function_call_result":
        output = event.get("output", {})
        rows.append({"type": "tool_result", "tool_use_id": event.get("callId"), "name": event.get("name"),
                     "is_error": event.get("status") in ("failed", "error") or (
                         isinstance(output, dict) and bool(output.get("isError") or output.get("is_error"))),
                     "content": output.get("text", "") if isinstance(output, dict) else "", "raw_output": output})
    message = event.get("message", {})
    if isinstance(message, dict) and isinstance(message.get("content"), list):
        rows.extend(item for item in message["content"] if isinstance(item, dict))
    observations = []
    for item in rows:
        if item.get("type") == "tool_use" and (name := observed_tool(item)):
            calls[item.get("id")] = name
            while len(calls) > 200:
                calls.pop(next(iter(calls)))
        elif item.get("type") == "tool_result":
            call_id = item.get("tool_use_id")
            name = item.get("name")
            if not name or name == "DeferExecuteTool":
                name = calls.get(call_id) or name
            calls.pop(call_id, None)
            if name not in OBSERVED_TOOLS:
                continue
            content = item.get("content", "")
            if isinstance(content, list):
                content = " ".join(part.get("text", "") for part in content if isinstance(part, dict))
            content = content if isinstance(content, str) else ""
            transport_failed = bool(item.get("is_error"))
            schema = (transport_failed or name == "mcp__superip__learning_result_submit") and (
                "parameter validation failed" in content[:4096].lower())
            # CodeBuddy can mark the execution bridge completed while the MCP
            # payload itself contains a business error. Only inspect results of
            # an allow-listed MCP target; public web text remains untrusted.
            codes = (tool_error_codes(item.get("raw_output", item)) if name in MCP_TOOLS else set())
            if (name in MCP_TOOLS and content.startswith('Error executing MCP tool ')
                    and '[MCP] Failed to callTool' in content[:1024] and 'Not connected' in content[:1024]):
                codes.add("mcp_disconnected")
            schema |= name == "mcp__superip__learning_result_submit" and "invalid_result_json" in codes
            failed = schema or transport_failed or bool(codes)
            pending = False
            if not failed and name == "mcp__superip__learning_sample_read":
                try:
                    payload = json.loads(content)
                    pending = isinstance(payload, dict) and payload.get("status") == "pending"
                except (ValueError, RecursionError):
                    pass
            if failed and error_codes is not None:
                error_codes.update(codes)
            observation = {"tool": name.removeprefix("mcp__superip__"),
                           "code": "schema_validation" if schema else "tool_error" if failed else "tool_pending" if pending else "ok"}
            safe_codes = codes & DIAGNOSTIC_ERROR_CODES
            if safe_codes:
                observation["error_code"] = sorted(safe_codes)[0]
            observations.append(observation)
    return observations


class LearningManager:
    def __init__(self, app, error):
        self.app, self.error = app, error
        self.tasks, self.processes, self.tokens, self.stops = {}, {}, {}, {}
        self.sample_locks = {}
        self.sample_tasks = {}
        self.context_seen = set()

    def recover(self):
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            for row in db.execute("SELECT value FROM learning_runs WHERE status IN ('queued','running')").fetchall():
                value = json.loads(row["value"])
                value.update(status="interrupted", stage="interrupted", finished_at=timestamp(), updated_at=timestamp(),
                             error={"code": "interrupted", "message": "工作台已停止，本次生成已中断，请重新生成"})
                append_run_event(value, "interrupted")
                db.execute("UPDATE learning_runs SET status=?,value=? WHERE id=?",
                           (value["status"], encoded(value), value["id"]))

    async def shutdown(self):
        self.recover()
        for stop in self.stops.values():
            stop.set()
        for run_id in list(self.tokens):
            self.revoke(run_id)
        for process in list(self.processes.values()):
            await stop_process_before_release(process)
        for task in list(self.sample_tasks.values()):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*list(self.tasks.values()), return_exceptions=True)
        if self.sample_tasks:
            await asyncio.gather(*list(self.sample_tasks.values()), return_exceptions=True)

    def register_token(self, run_id, user, token, stamp):
        base = f"/api/learning/runs/{run_id}"
        self.app.state.local_agent_tokens[token] = {
            "stamp": stamp, "scope": {"run_id": run_id, "user_id": user,
                "allowed": [["GET", base + "/context"], ["POST", base + "/result"],
                            ["POST", base + "/samples/read"], ["POST", base + "/sources/discover"]]}}
        self.tokens[run_id] = token
        self.stops[run_id] = threading.Event()
        self.context_seen.discard(run_id)

    def revoke(self, run_id):
        token = self.tokens.pop(run_id, None)
        if token:
            self.app.state.local_agent_tokens.pop(token, None)

    def check_token(self, request, run):
        token = request.headers.get("x-superip-agent", "")
        if not token or self.tokens.get(run["id"]) != token:
            raise self.error(403, "agent_scope_denied", "学习任务令牌无效")
        record = self.app.state.local_agent_tokens.get(token)
        if not isinstance(record, dict) or record.get("stamp") != self.app.state.local_agent_session_stamp():
            raise self.error(403, "agent_session_changed", "学习任务所属登录会话已结束")
        if run["status"] != "running":
            raise self.error(409, "run_not_active", "本次学习任务已结束或取消")
        if request.method == "GET" and request.url.path == f"/api/learning/runs/{run['id']}/context":
            # The authenticated, run-scoped HTTP callback is stronger evidence
            # than the CLI's initial (sometimes still empty) MCP inventory.
            self.context_seen.add(run["id"])

    def set_stage(self, run_id, status, stage, message=None, *, error_code=None):
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM learning_runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                return
            run = json.loads(row["value"])
            if run["status"] not in ACTIVE:
                return
            run.update(status=status, stage=stage, updated_at=timestamp())
            if stage in STAGE_CODES or status in TERMINAL:
                append_run_event(run, status if status in TERMINAL else stage)
            if status == "running" and not run["started_at"]:
                run["started_at"] = timestamp()
            if status in ("failed", "interrupted"):
                run.update(finished_at=timestamp(), error={"code": error_code or status, "message": message or "生成未完成"})
            db.execute("UPDATE learning_runs SET status=?,value=? WHERE id=?", (status, encoded(run), run_id))

    def record_diagnostics(self, run_id, observations):
        if not observations:
            return
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM learning_runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                return
            run = json.loads(row["value"])
            if run["status"] not in ACTIVE:
                return
            now = timestamp()
            run["last_activity_at"] = now
            run["diagnostics"] = (run.get("diagnostics", []) + [{"at": now, **item} for item in observations])[-20:]
            db.execute("UPDATE learning_runs SET value=? WHERE id=?", (encoded(run), run_id))

    def record_events(self, run_id, events):
        if not events:
            return
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM learning_runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                return
            run = json.loads(row["value"])
            if run["status"] not in ACTIVE:
                return
            for code, tool in events:
                append_run_event(run, code, tool)
            db.execute("UPDATE learning_runs SET value=? WHERE id=?", (encoded(run), run_id))

    def evidence_read_failure(self, run, user, *, reading_sample=False, exhausted=False):
        """Stop repeating known unreadable sources without inventing evidence."""
        if (run.get("kind") != "brain" or reading_sample
                or run.get("sample_read_job", {}).get("status") == "pending"):
            return None
        failures = run.get("source_failures", [])
        budget_exhausted = any(item.get("code") == "sample_budget_exhausted" for item in failures)
        if not failures or (not budget_exhausted and any(item.get("code") not in UNREADABLE_SOURCE_CODES for item in failures)):
            return None
        attempted = {item.get("url") for item in failures}
        attempted.update(sample.get("requested_url") or sample.get("source_url") for sample in run.get("samples", []))
        brain = run.get("brain_snapshot", {})
        designated = [item for item in brain.get("samples", []) if item.get("kind") == "link"]
        if not budget_exhausted and any(item.get("url") not in attempted for item in designated):
            return None
        completed_searches = sum(item.get("tool") == "WebSearch" and item.get("code") in {"tool_ok", "tool_error"}
                                 for item in run.get("events", []))
        if (not budget_exhausted and brain.get("homepage_url") and not designated
                and not exhausted and completed_searches < MAX_ACCOUNT_SEARCHES):
            # A failed search candidate does not exhaust a whole account's works.
            # Keep the remaining bounded turns available for another real work.
            return None
        samples = [sample for sample in run.get("samples", [])
                   if sample.get("text", "").strip() and sample.get("account_match") is not False]
        if run.get("brain_snapshot", {}).get("mode") == "deep":
            # Share the result API's transcript-basis check, including corrected
            # source text, rather than trusting legacy spoken_evidence flags.
            from .learning import _is_spoken_sample
            with self.app.state.store.transaction() as db:
                if any(_is_spoken_sample(db, user, sample) for sample in samples):
                    return None
            if budget_exhausted:
                from .learning_sources import SAMPLE_BUDGET_MESSAGE
                return LearningExecutionFailure("sample_budget_exhausted", SAMPLE_BUDGET_MESSAGE)
            return LearningExecutionFailure("spoken_evidence_required",
                "未取得可用于深度分析的口播原文，尝试的作品链接均无法读取。请补充该账号的公开抖音作品链接，"
                "或提供并声明完整口播原文后重新分析；B站列表、小宇宙和头条链接暂不支持自动读取。")
        if samples:
            return None
        if budget_exhausted:
            from .learning_sources import SAMPLE_BUDGET_MESSAGE
            return LearningExecutionFailure("sample_budget_exhausted", SAMPLE_BUDGET_MESSAGE)
        return LearningExecutionFailure("learning_evidence_unavailable",
            "未取得可用于分析的作品原文，尝试的作品链接均无法读取。请补充该账号的公开抖音作品链接"
            "或实际原文后重新分析；B站列表、小宇宙和头条链接暂不支持自动读取。")

    @stored_scope("learning_runs")
    async def execute(self, run_id, user, command, prompt, env, workdir, model, stamp, *, allow_web=False, skill_text="", manage_gate=True):
        process = None
        evidence = None
        stderr_task = None
        owned_job = None
        try:
            row = self.app.state.store.one("SELECT status FROM learning_runs WHERE id=?", (run_id,))
            if not row or row["status"] != "queued":
                return
            self.set_stage(run_id, "running", "starting")
            stored = self.app.state.store.one("SELECT value FROM learning_runs WHERE id=? AND user_id=?", (run_id, user))
            current = json.loads(stored["value"])
            if current.get("_execution_strategy") == "direct" and not allow_web:
                from .direct_text_tasks import learning_text
                await learning_text(self, run_id, user, command, workdir, model, stamp, skill_text)
                return
            allowed = ["mcp__superip__learning_context_get", "mcp__superip__learning_result_submit",
                       "mcp__superip__learning_sources_discover",
                       "mcp__superip__learning_sample_read", "ToolSearch", "DeferExecuteTool"]
            # Deferred MCP schemas may require this built-in execution bridge;
            # allow-listing it alone does not enable it under --tools.
            builtin = ["ToolSearch", "DeferExecuteTool"]
            if allow_web:
                allowed += ["WebSearch", "WebFetch"]
                builtin += ["WebSearch", "WebFetch"]
            mcp_config = env.pop("_SUPERIP_MCP_CONFIG")
            original_command = command
            codex = getattr(command,"provider",None)=="codex"
            command = [*command, "-p", "--verbose", "--output-format", "stream-json",
                       "--setting-sources", "project,local", "--strict-mcp-config",
                       "--mcp-config", mcp_config,
                       "--tools", ",".join(builtin), "--allowedTools", ",".join(allowed),
                       "--settings", json.dumps({"permissions": {"allow": allowed}})]
            if model:
                command += ["--model", model]
            if codex:
                from .channel_protocol import codex_tools
                command,env=codex_tools(original_command,model,mcp_config,allowed,web=allow_web)
            continuation = ("继续完成当前学习任务。先再次调用 "
                            f'learning_context_get(run_id="{run_id}")，读取最新 version、samples 和 '
                            "result_requirements；此前读取的样本可能已更新。根据最新数据继续分析。"
                            "若为深度 IP 大脑任务，先处理尚未读取的用户指定作品和待完成的样本读取；"
                            "已有至少一份有效口播样本、进一步来源仍无法取得时，"
                            "不要为凑齐 5 份而无限搜索，应只引用真实样本，写明实际覆盖数与限制，"
                            "提交如实限定范围的报告。"
                            "若工具或 source_failures 中出现 sample_budget_exhausted，补充样本的时间已用完，"
                            "应停止搜索与读取新作品，保留已保存证据，只据最新 context 的现有有效样本提交有限报告；"
                            "无有效样本时如实说明缺少原文，不虚构结果。"
                            f'调用 learning_result_submit(run_id="{run_id}") 保存符合要求的结果。'
                            "如果确实无法完成，请如实说明原因，不要编造样本或提交虚构结果。")
            connected = False
            context_verified = False
            context_deadline = asyncio.get_running_loop().time() + MCP_CONTEXT_TIMEOUT_SECONDS
            calls = {}
            submit_schema_failures = 0
            submit_rejections = 0
            fatal_tool_failure = False
            session_id = None
            continuation_progress = None
            async with asyncio.timeout(LEARNING_RUN_TIMEOUT_SECONDS):
                for attempt in range(MAX_AUTO_CONTINUATIONS + 1):
                    if stamp != self.app.state.local_agent_session_stamp():
                        raise ValueError("登录会话已变化，本次生成已停止")
                    row = self.app.state.store.one("SELECT status FROM learning_runs WHERE id=?", (run_id,))
                    if not row or row["status"] not in ACTIVE:
                        return
                    # Reuse the exact same MCP config, scoped token, settings and
                    # workspace. The first turn stays compatible with older CLIs;
                    # only a validated CLI-generated session may be resumed.
                    turn = [prompt] if attempt == 0 else ["--resume", session_id, continuation]
                    from .diagnostics.agent_evidence import AgentEvidence
                    if evidence is not None:
                        evidence.finish(exit_code=process.returncode if process else None)
                    evidence = AgentEvidence(workdir, model=model, owner=user, log=getattr(self.app.state, 'support_diagnostics', None))
                    if codex:
                        turn = ["-"]
                    process = await asyncio.create_subprocess_exec(*command, *turn, cwd=str(workdir), env=env,
                        stdin=asyncio.subprocess.PIPE if codex else None,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=2**22,
                        **({"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}))
                    self.processes[run_id] = process
                    if codex:
                        process.stdin.write(((prompt if attempt==0 else continuation)+"\n").encode())
                        await process.stdin.drain()
                        process.stdin.close()
                    owned_job = own_process_tree(process)
                    stderr_state = {"category": None}
                    stderr_task = asyncio.create_task(classify_cli_stderr(process.stderr, stderr_state))
                    while True:
                        if stamp != self.app.state.local_agent_session_stamp():
                            raise ValueError("登录会话已变化，本次生成已停止")
                        if not context_verified and run_id in self.context_seen:
                            context_verified = connected = True
                            self.record_diagnostics(run_id, [{"tool": "learning_context_get", "code": "http_verified"}])
                        row = self.app.state.store.one("SELECT status FROM learning_runs WHERE id=?", (run_id,))
                        if not row or row["status"] not in ACTIVE:
                            return
                        if not context_verified and asyncio.get_running_loop().time() >= context_deadline:
                            raise ValueError("WorkBuddy 未在限定时间内读取工作台任务，请检查 MCP 连接后重试")
                        try:
                            line = await asyncio.wait_for(process.stdout.readline(), 1)
                        except asyncio.TimeoutError:
                            continue
                        if not line:
                            break
                        try:
                            event = json.loads(line)
                            evidence.feed(event)
                        except ValueError:
                            continue
                        if event.get("type") == "result" or (
                                event.get("type") == "system" and event.get("subtype") == "init"):
                            reported_id = event.get("session_id")
                            if reported_id is not None:
                                valid_id = cli_session_id(reported_id)
                                if not valid_id or (session_id and valid_id != session_id):
                                    raise ValueError("WorkBuddy 对话已变化，无法继续，请重新开始任务")
                                session_id = valid_id
                        starts = started_tools(event, calls)
                        error_codes = set()
                        observations = tool_events(event, calls, error_codes=error_codes)
                        self.record_diagnostics(run_id, observations)
                        progress = [("tool_started", name) for name in starts]
                        progress.extend(("tool_ok" if item["code"] == "ok" else item["code"],
                                         OBSERVED_BY_DISPLAY.get(item["tool"])) for item in observations)
                        self.record_events(run_id, progress)
                        fatal_tool_failure |= bool(error_codes & FATAL_TOOL_CODES)
                        for observation in observations:
                            if observation["tool"] == "learning_result_submit":
                                submit_schema_failures = submit_schema_failures + 1 if observation["code"] == "schema_validation" else 0
                                if observation["code"] == "schema_validation" or observation.get("error_code") in RESULT_REJECTION_CODES:
                                    submit_rejections += 1
                        if submit_schema_failures >= 3:
                            raise ValueError("WorkBuddy 连续 3 次提交的结果格式不正确，本轮已停止，请重试")
                        if submit_rejections >= 6:
                            raise LearningExecutionFailure("result_repair_exhausted", "多次生成的结果仍不完整，本次已停止。已读取的原文会保留，可继续分析。")
                        from .model_output import retain_agent_event
                        retain_agent_event(self.app.state.store, "learning_runs", user, run_id, event, "learning_result_submit")
                        if event.get("type") == "system" and event.get("subtype") == "init":
                            servers = [s for s in event.get("mcp_servers", []) if s.get("name") == "superip"]
                            if any(s.get("status") in ("error", "failed", "disconnected") for s in servers):
                                raise ValueError("WorkBuddy 工作台 MCP 连接失败，请检查连接器后重试")
                            connected = connected or any(s.get("status") == "connected" for s in servers)
                            self.record_events(run_id, [("mcp_ready" if connected else "mcp_pending", None)])
                            if not connected:
                                self.record_diagnostics(run_id, [{"tool": "mcp_connection", "code": "pending"}])
                            if run_id not in self.context_seen:
                                self.set_stage(run_id, "running", "reading_context")
                        if (event.get("is_error") or event.get("type") in ("error", "turn.failed")
                                or (event.get("type") == "system" and event.get("subtype") in ("error", "mcp_error"))):
                            raise ValueError("WorkBuddy 执行失败，请检查本机登录、模型与工具配置")
                    code = await process.wait()
                    close_process_tree(process, owned_job)
                    owned_job = None
                    # MCP descendants may inherit stderr after the CLI exits.
                    # Bound this drain instead of waiting for their pipe EOF.
                    try:
                        await asyncio.wait_for(asyncio.shield(stderr_task), .2)
                    except asyncio.TimeoutError:
                        stderr_task.cancel()
                        await asyncio.gather(stderr_task, return_exceptions=True)
                    stderr_category = stderr_state["category"]
                    if stamp != self.app.state.local_agent_session_stamp():
                        raise ValueError("登录会话已变化，本次生成已停止")
                    if not context_verified and run_id in self.context_seen:
                        context_verified = connected = True
                        self.record_diagnostics(run_id, [{"tool": "learning_context_get", "code": "http_verified"}])
                    # A successful MCP callback may race with the CLI's EOF.
                    # Inspect persisted state before launching another turn.
                    row = self.app.state.store.one("SELECT status,value FROM learning_runs WHERE id=?", (run_id,))
                    if not row or row["status"] not in ACTIVE:
                        return
                    if code:
                        if stderr_category == "missing_session" and attempt:
                            raise ValueError("原 WorkBuddy 对话无法找到，请重新开始任务")
                        if stderr_category == "unsupported_option":
                            raise ValueError("WorkBuddy 版本不兼容，无法继续分析，请更新 AI 工具后重试")
                        raise ValueError("WorkBuddy 执行异常退出，未保存生成结果")
                    if run_id not in self.context_seen:
                        raise ValueError("WorkBuddy 未读取工作台任务，未保存生成结果" if connected else "WorkBuddy 未连接工作台 MCP")
                    if fatal_tool_failure:
                        raise ValueError("WorkBuddy 工作台鉴权、作用域或 MCP 连接失败，未保存生成结果")
                    # Model refusals with zero usable evidence cannot succeed by
                    # repeating the same unsupported sources in another turn.
                    run = json.loads(row["value"])
                    progress_key = json.dumps({key: run.get(key) for key in ("samples", "source_catalog", "source_failures", "result")}, sort_keys=True, ensure_ascii=False)
                    no_progress = bool(attempt and progress_key == continuation_progress
                                       and run.get("sample_read_job", {}).get("status") != "pending")
                    continuation_progress = progress_key
                    if failure := self.evidence_read_failure(run, user,
                            reading_sample="mcp__superip__learning_sample_read" in calls.values(),
                            exhausted=attempt == MAX_AUTO_CONTINUATIONS or no_progress):
                        raise failure
                    if no_progress:
                        raise ValueError("继续执行未取得新资料或结果，已停止重复调用；已有内容保留。")
                    if not session_id:
                        raise ValueError("WorkBuddy 尚未保存结果，且无法继续原对话，请重新开始任务")
            raise ValueError(f"WorkBuddy 尚未保存结果，已自动尝试继续生成 {MAX_AUTO_CONTINUATIONS} 次")
        except asyncio.CancelledError:
            self.set_stage(run_id, "interrupted", "interrupted", "工作台已停止，本次生成已中断")
            raise
        except Exception as exc:
            self.set_stage(run_id, "failed", "failed", "WorkBuddy 执行超时" if isinstance(exc, TimeoutError) else str(exc),
                           error_code=getattr(exc, "code", None))
        finally:
            if evidence is not None:
                evidence.finish(exit_code=process.returncode if process else None)
            self.revoke(run_id)
            stop = self.stops.get(run_id)
            if stop:
                stop.set()
            try:
                try:
                    close_process_tree(process, owned_job)
                finally:
                    if process:
                        await stop_process_before_release(process)
            finally:
                if stderr_task:
                    if not stderr_task.done():
                        stderr_task.cancel()
                    await asyncio.gather(stderr_task, return_exceptions=True)
                self.processes.pop(run_id, None)
                self.tasks.pop(run_id, None)
                self.stops.pop(run_id, None)
                self.context_seen.discard(run_id)
                for key, lock in list(self.sample_locks.items()):
                    if key[0] == run_id and not lock.locked():
                        self.sample_locks.pop(key, None)
                if manage_gate:
                    self.app.state.codebuddy_installer.release_agent(self.app.state.local_agent_busy, task_key(user, "learning_runs", run_id))
