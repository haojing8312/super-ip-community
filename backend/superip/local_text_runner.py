"""Bounded single-pass text generation with task-scoped model settings."""
from __future__ import annotations
from .task_concurrency import task_key, TaskExecutor

import hashlib
import json
import logging
import os
import re
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
import time

from .local_agent import cli_command
from .media_runner import child_options
from .rewrite_stream import TextRewriteStream
from .text_script import SIMPLIFIED_PROMPT
from .local_text_protocol import (LocalTextError, TextOutputError, budget_for, PROFILE_ENV,
                                  initial_metrics, read_records, output_facts)

logger = logging.getLogger(__name__)


async def run_threaded(function, *args, stop=None, **kwargs):
    """Async callers retain ownership until a cancelled worker has reaped its child."""
    import asyncio
    from threading import Event
    cancellation = stop or Event()
    started, finished = Event(), Event()
    def work():
        started.set()
        try:
            return function(*args, stop=cancellation, **kwargs)
        finally:
            finished.set()
    executor = TaskExecutor(thread_name_prefix='superip-text-call')
    task = asyncio.wrap_future(executor.submit(work))
    task.add_done_callback(lambda _: executor.shutdown(wait=False))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        cancellation.set()
        while not finished.is_set():
            if task.done() and not started.is_set():
                break
            try:
                await asyncio.sleep(.05)
            except asyncio.CancelledError:
                continue
        try:
            await asyncio.shield(task)
        except (Exception, asyncio.CancelledError):
            pass
        raise


class LocalTextTimeout(TimeoutError):
    """Observed deadline phase; never claims an upstream cause from silence."""
    def __init__(self, phase):
        self.phase = phase
        self.category = "text_timeout"
        self.code = self.category
        self.details = {}
        messages = {
            "startup": "AI 工具启动等待超时，现有内容已保留，请稍后重试。",
            "input": "AI 工具接收内容超时，现有内容已保留，请稍后重试。",
            "session_initialization": "AI 工具尚未完成本次准备，等待已超时，现有内容已保留，请稍后重试。",
            "first_body": "等待 AI 返回正文超时，现有内容已保留，请稍后重试。",
            "total": "AI 文字生成超时，现有内容已保留，请稍后重试。",
        }
        super().__init__(messages[phase])


def cli_error(stdout=b"", stderr=b"", exit_code=1):
    from .support_diagnostics import cli_failure_evidence
    category = cli_failure_evidence(stdout, stderr, exit_code)["category"]
    messages = {"login_required": "模型服务提示登录或授权无效，请重新登录后重试。",
                "quota_exceeded": "模型服务提示额度或余额不足，请检查后重试。",
                "rate_limited": "模型服务请求过于频繁，请稍后重试。",
                "model_unavailable": "当前模型不可用，请选择其他模型后重试。",
                "cli_arguments": "当前 AI 工具不支持本次调用参数，请检查工具版本。",
                "network_error": "模型服务连接失败，请检查网络后重试。"}
    return LocalTextError(category, messages.get(category, "AI 未返回完整文字，请检查模型连接后重试。"))


def event_diagnostics(item):
    """Only protocol labels and structured codes; no error details or text."""
    types = {"system", "stream_event", "assistant", "user", "result", "error", "turn.failed", "control_response", "control_request", "rate_limit_event"}
    subtypes = {"success", "error_during_execution", "error_max_turns", "error_max_budget_usd", "error_max_structured_output_retries", "error", "cancelled", "interrupted"}
    kind = item.get("type")
    result = {"last_event_type": kind if isinstance(kind, str) and kind in types else "other"}
    if not isinstance(kind, str) or kind not in {"result", "error", "turn.failed"}:
        return result
    subtype = item.get("subtype")
    result["terminal_subtype"] = subtype if isinstance(subtype, str) and subtype in subtypes else "other" if subtype is not None else None
    fields = [item, item.get("error")]
    info = item.get("errors_info")
    if isinstance(info, list):
        fields += info[:8]
    for value in fields:
        if not isinstance(value, dict):
            continue
        status = value.get("status", value.get("statusCode"))
        if type(status) is int and 100 <= status <= 599:
            result.setdefault("terminal_status_code", status)
        category = value.get("category")
        if isinstance(category, str) and category in {"network", "auth", "quota", "model_service"}:
            result.setdefault("terminal_error_category", category)
        code = value.get("code", value.get("error_code"))
        if type(code) is int and 0 <= code <= 999999999:
            result.setdefault("terminal_error_code", code)
        elif isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,47}|[0-9]{1,9}", code):
            result.setdefault("terminal_error_code", code)
    return result


def text_invocation(config, prompt, command_override=None, runtime=None, *, task='text'):
    if config.provider == "codex":
        from .channel_protocol import codex_text
        return codex_text(command_override or cli_command(config.provider, config.executable), config.model)
    if config.provider != "codebuddy":
        raise RuntimeError("请在本地 AI 设置中选择并测试 WorkBuddy 后重试")
    command = list(command_override) if command_override else cli_command("codebuddy", config.executable)
    entry = Path(command[1]) if len(command) == 2 else None
    lightweight = bool(entry and entry.name == 'codebuddy' and
                       (entry.parent.parent / 'dist/codebuddy-lite-wb.mjs').is_file())
    settings = {"disableAllHooks": True, "alwaysThinkingEnabled": False,
                "reasoningEffort": "minimal", "memory": {"autoMemoryEnabled": False}}
    command += ["-p", "--verbose", "--output-format", "stream-json", "--include-partial-messages",
                "--input-format", "stream-json", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--tools", "", "--no-session-persistence", "--setting-sources", "project,local",
                "--max-turns", "1", "--system-prompt", prompt + "\n" + SIMPLIFIED_PROMPT, "--settings", json.dumps(settings)]
    if config.model:
        command += ["--model", config.model]
    env = {key: value for key, value in os.environ.items()
           if key not in {"SUPERIP_AGENT_TOKEN", "SUPERIP_AGENT_SCENE", "SUPERIP_LOCAL_PORT", "_SUPERIP_MCP_CONFIG"}}
    # Only this child: do not change the user's saved AI settings or model.
    env["MAX_THINKING_TOKENS"] = "0"
    env['DISABLE_AUTOUPDATER'] = '1'
    env['CODEBUDDY_CODE_DISABLE_AUTO_MEMORY'] = '1'
    # Part of prewarm identity: a short-text process cannot inherit a plan budget.
    env[PROFILE_ENV] = budget_for(task).profile
    if lightweight:
        env['CODEBUDDY_FORCE_LITE_WB_BUNDLE'] = '1'
    if runtime is not None:
        env['NODE_COMPILE_CACHE'] = str(runtime.root / 'compile-cache')
    return command, env


def run_text(config, prompt, payload, directory, *, app=None, user=None,
             stop=None, timeout=180, first_text_timeout=60, initialization_timeout=None,
             task="text", on_text=None, on_metrics=None, command_override=None,
             allow_legacy_result=False, runtime=None, runtime_scope=None, on_phase=None, image_paths=None, slot_reserved=False):
    from .local_process import _WindowsProcessJob, _reap
    from .diagnostics.process_events import ProcessEvents
    diagnostic = ProcessEvents(directory, 'writing', log=getattr(getattr(app, 'state', None), 'support_diagnostics', None))
    if config.provider == "codex":
        runtime = None
    if config.provider != "codex" and runtime is None and app is not None and task != 'connection':
        runtime = getattr(app.state, 'text_prewarm', None)
        if runtime:
            runtime_scope = (user, app.state.local_agent_session_stamp())
    selected_model = getattr(prompt, "policy_model", "") or getattr(payload, "policy_model", "")
    image_blocks=[]
    if image_paths:
        # Optional bounded visual review uses the same owned CLI lifecycle.
        # Bind the actual sent image bytes into policy/cache identity.
        import base64,io
        from PIL import Image
        if len(image_paths)>6:raise ValueError('预览图片数量超过检查范围')
        identities=[];total=0
        for name in image_paths:
            path=Path(name)
            if path.is_symlink() or not path.is_file():raise ValueError('预览图片不可读取')
            total+=path.stat().st_size
            if total>16*1024*1024:raise ValueError('预览图片过大')
            with Image.open(path) as opened:
                picture=opened.convert('RGB');picture.thumbnail((1280,1280));buffer=io.BytesIO();picture.save(buffer,format='JPEG',quality=85)
            data=buffer.getvalue();identities.append(hashlib.sha256(data).hexdigest())
            image_blocks.append({'type':'image','source':{'type':'base64','media_type':'image/jpeg','data':base64.b64encode(data).decode()}})
        payload=str(payload)+'\nAttached resized JPEG derivatives SHA256 (not original PNG hashes): '+json.dumps(identities)
    if selected_model and config.provider != "codex":
        from types import SimpleNamespace
        config = SimpleNamespace(provider=config.provider, executable=config.executable, model=selected_model)
    from .ai_policies import freeze_call
    from types import SimpleNamespace
    prompt, frozen_model = freeze_call(directory, task, prompt, payload, config.model)
    config = SimpleNamespace(provider=config.provider, executable=config.executable, model=frozen_model)
    budget = budget_for(task)
    command, env = text_invocation(config, prompt, command_override, runtime, task=task)
    if config.provider == "codex" and image_paths:
        from .channel_protocol import codex_text
        command, env = codex_text(command_override or cli_command("codex",config.executable),config.model,image_paths)
    initialization_timeout = first_text_timeout if initialization_timeout is None else initialization_timeout
    root = Path(directory).resolve() / (task + "-model-sandbox")
    sandbox = root / hashlib.sha256((user or "isolated-test").encode()).hexdigest()[:16]
    if root.is_symlink() or sandbox.is_symlink():
        raise RuntimeError("本地模型工作目录无效，请检查工作台资料目录")
    sandbox.mkdir(parents=True, exist_ok=True)
    from .diagnostics.agent_evidence import AgentEvidence
    evidence = AgentEvidence(sandbox, provider=config.provider, model=config.model, owner=user, log=getattr(getattr(app, 'state', None), 'support_diagnostics', None))
    process = owned_job = reader = writer = error_reader = prepared = None
    error_bytes = bytearray()
    reserved = False
    events = Queue(maxsize=2)
    from threading import Event
    closed = Event()
    stream = TextRewriteStream(max_characters=budget.characters)
    output_metrics = initial_metrics(budget)
    started = time.monotonic()
    metrics = {"task": task, "model": config.model, "first_event_seconds": None, "first_text_seconds": None,
               "thinking_characters": 0, "completed": False, "reported_models": [],
               "popen_seconds": None, "popen_completed_seconds": None, "input_sent_seconds": None, "first_init_seconds": None,
               "stdout_bytes": 0, "stderr_bytes": 0, "input_sent": False, "input_failed": False,
               "failure_phase": None, "timeout_phase": None, "exit_code": None, "reaped_exit_code": None,
               "stderr_category": None, "last_event_type": None, "terminal_subtype": None,
               "terminal_error_code": None, "terminal_status_code": None, "terminal_error_category": None,
               "eof": False, "output_limit_hit": False, "error_origin": None,
               "prewarmed": False, "prewarm_seconds": None, "acquire_seconds": 0,
               "initialization_timeout": initialization_timeout, "first_text_timeout": first_text_timeout,
               "total_timeout": timeout, "first_body_wait_seconds": None}
    phase = "startup"
    reported_phase = None

    def report_phase(value):
        nonlocal reported_phase
        if value != reported_phase:
            reported_phase = value
            if on_phase:
                on_phase(value)

    def check():
        if stop is not None and stop.is_set():
            raise RuntimeError("文字生成已取消")

    def read():
        read_records(process.stdout, events, closed, budget, output_metrics)

    try:
        check()
        if app is not None and user is not None and not slot_reserved:
            app.state.codebuddy_installer.reserve_agent(app.state.local_agent_busy, task_key(user, "text", Path(directory).resolve()), config.provider)
            reserved = True
        check()
        report_phase('startup')
        popen_started = time.monotonic()
        if runtime is not None and runtime_scope:
            prepared = runtime.take(command, env, runtime_scope, stop)
            metrics['acquire_seconds'] = round(time.monotonic() - popen_started, 3)
        popen_started = time.monotonic()
        if prepared:
            process, owned_job = prepared.process, prepared.job
            events, closed, error_bytes = prepared.events, prepared.closed, prepared.errors
            reader, error_reader = prepared.reader, prepared.error_reader
            output_metrics = prepared.output_metrics
            metrics.update(prewarmed=True, prewarm_seconds=prepared.initialized_seconds)
        else:
            check()
            process = subprocess.Popen(command, cwd=sandbox, env=env, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False, **child_options())
        check()
        diagnostic.start(process.pid)
        metrics["popen_seconds"] = round(time.monotonic() - popen_started, 3)
        metrics["popen_completed_seconds"] = round(time.monotonic() - started, 3)
        phase = "input"
        if os.name == "nt" and not prepared:
            owned_job = _WindowsProcessJob(process)
        if not prepared:
            reader = Thread(target=read, daemon=True)
            reader.start()
        def read_errors():
            while not closed.is_set():
                chunk = process.stderr.read1(4096)
                if not chunk:
                    return
                metrics["stderr_bytes"] += len(chunk)
                error_bytes.extend(chunk[:max(0, 65536 - len(error_bytes))])
        if not prepared:
            error_reader = Thread(target=read_errors, daemon=True)
            error_reader.start()
        message = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": payload},*image_blocks]}}
        check()
        if time.monotonic() - started > min(timeout, initialization_timeout):
            phase = 'total' if time.monotonic() - started > timeout else 'startup'
            metrics['timeout_phase'] = phase
            raise LocalTextTimeout(phase)
        def send():
            try:
                if config.provider == "codex":
                    process.stdin.write((str(prompt)+"\n\n"+str(payload)+"\n").encode("utf-8"))
                    process.stdin.close()
                    metrics["input_sent"] = True
                    return
                process.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
                process.stdin.flush()
                metrics["input_sent_seconds"] = round(time.monotonic() - started, 3)
                metrics["input_sent"] = True
            except OSError:
                # The main loop observes child exit/cancellation without exposing input.
                metrics["input_failed"] = True
        writer = Thread(target=send, daemon=True)
        writer.start()
        while True:
            check()
            elapsed = time.monotonic() - started
            initialized = metrics['first_init_seconds']
            body_wait = elapsed - initialized if initialized is not None else None
            if elapsed > timeout or (not stream.text and (
                    body_wait is not None and body_wait > first_text_timeout or
                    body_wait is None and elapsed > initialization_timeout)):
                timeout_phase = ("total" if elapsed > timeout else "startup"
                                 if metrics["popen_completed_seconds"] >= initialization_timeout else "input"
                                 if not metrics["input_sent"] else "session_initialization"
                                 if initialized is None else "first_body")
                metrics["timeout_phase"] = timeout_phase
                phase = timeout_phase
                raise LocalTextTimeout(timeout_phase)
            phase = ("input" if not metrics["input_sent"] else "generation" if stream.text else
                     "session_initialization" if initialized is None else "first_body")
            report_phase(phase)
            try:
                line = events.get(timeout=.1)
            except Empty:
                continue
            if isinstance(line, TextOutputError):
                raise line
            if not line:
                metrics["eof"] = line == b""
                metrics["error_origin"] = "output_limit" if line is None else "stream_eof"
                try:
                    process.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    pass
                error_reader.join(timeout=.2)
                exit_code = process.poll()
                failure = cli_error(stderr=bytes(error_bytes), exit_code=exit_code if exit_code is not None else 1)
                if failure.category in {'process_failed', 'unexpected_reply'}:
                    failure = TextOutputError('text_result_incomplete')
                raise failure
            try:
                item = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                evidence.invalid_record()
                raise TextOutputError('text_protocol_invalid') from None
            if not isinstance(item, dict):
                raise TextOutputError('text_protocol_invalid')
            if config.provider == "codex":
                from .channel_protocol import text_event
                item = text_event(item,stream.text)
            if item.get('type') == 'result':
                output_metrics['terminal_seen'] = True
            metrics.update(event_diagnostics(item))
            evidence.feed(item)
            # Connection checks historically accept CLI result-only replies.
            # Draft generation retains strict success/subtype validation.
            if (allow_legacy_result and task == "connection" and item.get("type") == "result" and "subtype" not in item
                    and not item.get("is_error") and isinstance(item.get("result"), str)):
                item = {**item, "subtype": "success"}
            elapsed = round(time.monotonic() - started, 3)
            if metrics["first_event_seconds"] is None:
                metrics["first_event_seconds"] = elapsed
            if item.get("type") == "system" and item.get("subtype") == "init" and metrics["first_init_seconds"] is None:
                metrics["first_init_seconds"] = elapsed
            message = item.get("message") if isinstance(item.get("message"), dict) else {}
            observed = item.get("model") or message.get("model")
            if (isinstance(observed, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", observed)
                    and observed not in metrics["reported_models"] and len(metrics["reported_models"]) < 16):
                metrics["reported_models"].append(observed)
            event = item.get("event", item)
            delta = event.get("delta", {}) if isinstance(event, dict) else {}
            if isinstance(delta, dict):
                metrics["thinking_characters"] += len(str(delta.get("thinking", delta.get("reasoning", ""))))
            if item.get("is_error") or item.get("type") in {"error", "turn.failed"}:
                metrics["error_origin"] = "event_error"
                raise cli_error(json.dumps(item).encode(), bytes(error_bytes))
            stream.feed(item)
            output_metrics['body_characters'] = len(stream.text)
            if stream.text and metrics["first_text_seconds"] is None:
                metrics["first_text_seconds"] = elapsed
                metrics['first_body_wait_seconds'] = round(elapsed - (metrics['first_init_seconds'] or 0), 3)
            if on_text and stream.text:
                on_text(stream.text)
            if item.get("type") == "result":
                if not stream.complete or not stream.text.strip():
                    metrics["error_origin"] = "invalid_result"
                    raise TextOutputError('text_result_incomplete')
                check()
                metrics["completed"] = True
                return stream.text.strip()
    except BaseException as exc:
        metrics["failure_phase"] = phase
        output_metrics['body_characters'] = stream.observed_characters
        if isinstance(exc, TextOutputError):
            if metrics['error_origin'] != 'stream_eof':
                metrics['error_origin'] = exc.category
            output_metrics['output_limit_hit'] = exc.category.endswith('_limit')
        if isinstance(exc, (LocalTextError, LocalTextTimeout)):
            exc.details = {'text_output': output_facts({**metrics, **output_metrics})}
        raise
    finally:
        # Session guards can raise instead of returning True. Cleanup must still
        # run, and must not replace the original cancellation/session error.
        try:
            was_cancelled = bool(stop is not None and stop.is_set())
        except Exception:
            was_cancelled = True
        if prepared:
            metrics.update(stderr_bytes=prepared.stderr_bytes)
        metrics.update(output_metrics)
        closed.set()
        diagnostic.finish(status='succeeded' if metrics.get('completed') else 'cancelled' if was_cancelled else 'failed',
                          exit_code=process.poll() if process is not None else None,
                          code=metrics.get('error_origin'), details={'text_output': output_facts(metrics)})
        try:
            if process is not None:
                metrics["exit_code"] = process.poll()
                _reap(process, owned_job)
                metrics["reaped_exit_code"] = process.poll()
                if reader:
                    reader.join(timeout=2)
                if writer:
                    writer.join(timeout=2)
                if error_reader:
                    error_reader.join(timeout=2)
                for handle in (process.stdin, process.stdout, process.stderr):
                    if handle:
                        try:
                            handle.close()
                        except OSError:
                            pass
        finally:
            if error_bytes:
                from .support_diagnostics import cli_failure_evidence
                category = cli_failure_evidence(b"", bytes(error_bytes), metrics["exit_code"] or 1)["category"]
                metrics["stderr_category"] = category if category not in {"process_failed", "unexpected_reply"} else "unclassified"
            if reserved:
                app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, task_key(user, "text", Path(directory).resolve()))
            metrics["duration_seconds"] = round(time.monotonic() - started, 3)
            evidence.finish(exit_code=metrics.get('exit_code'))
            if on_metrics:
                try:
                    on_metrics(dict(metrics))
                except Exception:
                    logger.warning("Could not report text timing")
            # Timings only, never input, output, thinking content or credentials.
            logger.info("Local text timing: %s", json.dumps(metrics, ensure_ascii=False))
            try:
                (sandbox / "timing.json").write_text(json.dumps(metrics, ensure_ascii=False), encoding="utf-8")
            except OSError:
                logger.warning("Could not save text timing")
            # No automatic second generation: this only sends SDK initialize.
            if runtime is not None and runtime_scope and metrics['completed'] and not was_cancelled:
                try:
                    runtime.prepare(command, env, runtime_scope)
                except Exception:
                    logger.warning('Could not prepare next text process')
