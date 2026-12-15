"""Bounded CodeBuddy metadata generation, using only a scoped HTTP/MCP result."""
from .ai_policies import render_policy, builtin_text
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

from .agent_protocol import session_id as valid_session_id
from .agent_models import _model_id
from .local_agent import cli_command
from .media_runner import MediaFailure, child_options, terminate_tree


from .local_process import _WindowsProcessJob, _reap
from .text_script import TEXT_POLICY, SIMPLIFIED_PROMPT, publication

PUBLICATION_PROMPT = builtin_text('publication.metadata')


def _legacy_metadata(inputs, workdir: Path, config, stop, progress, *, read_result, is_valid):
    from .diagnostics.agent_evidence import AgentEvidence
    evidence = AgentEvidence(workdir)
    if stop.is_set():
        raise MediaFailure("cancelled", "发布文案生成已取消")
    if not is_valid():
        raise MediaFailure("session_changed", "登录会话已变化，本次文案生成停止")
    allowed = ["ToolSearch", "DeferExecuteTool", "mcp__superip__production_context_get",
               "mcp__superip__production_result_submit"]
    provider=config.get("provider","codebuddy")
    model = _model_id(config["model"]) if provider=="codex" and config.get("model") else ("" if provider=="codex" else _model_id(config.get("model") or "hy3"))
    if model is None or (not model and provider!="codex") or model.startswith("-"):
        raise MediaFailure("unsupported_model", "模型标识无效，请检查 AI 写作工具或提示词模板的模型设置")
    try:
        command = cli_command("codebuddy", config.get("codebuddy_executable", ""))
    except ValueError as exc:
        raise MediaFailure("runtime_unavailable", "无法找到CodeBuddy，请检查本地AI设置") from exc
    prompt = (
        render_policy('production-metadata.-legacy-metadata.1', None, {'v0': f"{inputs['_job_id']}", 'v1': SIMPLIFIED_PROMPT}))
    model = model if provider=="codex" else getattr(prompt, "policy_model", "") or model
    command += ["-p", "--verbose", "--output-format", "stream-json", "--setting-sources", "project,local",
                "--strict-mcp-config", "--mcp-config", inputs["_mcp_config"],
                "--tools", "ToolSearch,DeferExecuteTool", "--allowedTools", ",".join(allowed),
                "--settings", json.dumps({"permissions": {"allow": allowed}}), "--model", model, prompt]
    env = dict(os.environ)
    env.update(inputs["_agent_env"])
    workdir.mkdir(parents=True, exist_ok=True)
    events = {"requested_model": model, "reported_models": [], "provider": "codebuddy", "automatic_continuations": 0}
    cli_session = None
    mcp_connected = False
    process = None
    reader = None
    owned_job = None
    stream_failed = threading.Event()
    try:
        if stop.is_set() or not is_valid():
            raise MediaFailure("cancelled" if stop.is_set() else "session_changed", "任务状态已变化，发布文案生成已停止")
        process = subprocess.Popen(command, cwd=str(workdir), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False, **child_options())
        if os.name == "nt":
            owned_job = _WindowsProcessJob(process)

        def consume(child):
            nonlocal cli_session, mcp_connected
            assert child.stdout is not None
            for line in iter(lambda: child.stdout.readline(1024 * 1024 + 1), b""):
                if len(line) > 1024 * 1024:
                    stream_failed.set()
                    return
                try:
                    value = json.loads(line)
                    evidence.feed(value)
                    if not isinstance(value, dict):
                        continue
                    if value.get("type") == "system" and value.get("subtype") == "init" and value.get("session_id") is not None:
                        reported = valid_session_id(value["session_id"])
                        if not reported or (cli_session and reported != cli_session):
                            stream_failed.set()
                            return
                        cli_session = reported
                        servers = value.get("mcp_servers")
                        mcp_connected = isinstance(servers, list) and any(
                            isinstance(server, dict) and server.get("name") == "superip" and server.get("status") == "connected"
                            for server in servers)
                    message = value.get("message") if isinstance(value.get("message"), dict) else {}
                    observed = value.get("model") or message.get("model")
                    if isinstance(observed, str) and len(observed) <= 128 and len(events["reported_models"]) < 16 and observed not in events["reported_models"]:
                        events["reported_models"].append(observed)
                    if value.get("is_error") or value.get("type") in ("error", "turn.failed"):
                        stream_failed.set()
                except (ValueError, TypeError):
                    continue

        reader = threading.Thread(target=consume, args=(process,), daemon=True)
        reader.start()
        progress("正在生成标题、描述和封面文字", 25)
        deadline = time.monotonic() + 600
        while True:
            if stop.is_set():
                raise MediaFailure("cancelled", "发布文案生成已取消")
            if not is_valid():
                raise MediaFailure("session_changed", "登录会话已变化，本次文案生成停止")
            result = read_result()
            if result is not None:
                progress("文案已保存", 95)
                return {**result, "execution": events}
            if stream_failed.is_set():
                raise MediaFailure("metadata_failed", "AI 生成未完成，请检查模型和连接后重试")
            if process.poll() is not None:
                # Allow the last committed HTTP callback to become observable.
                result = read_result()
                if result is not None:
                    return {**result, "execution": events}
                reader.join(timeout=2)
                result = read_result()
                if result is not None:
                    return {**result, "execution": events}
                if (process.returncode == 0 and not reader.is_alive() and not stream_failed.is_set()
                        and cli_session and mcp_connected and events["automatic_continuations"] < 2
                        and time.monotonic() < deadline and not stop.is_set() and is_valid()):
                    _reap(process, owned_job)
                    owned_job = None
                    process.stdout.close()
                    mcp_connected = False
                    # Same task/token/input, same CLI session; never create a
                    # second production job or accept an unsaved chat answer.
                    continuation = (f"继续当前发布文案任务 {inputs['_job_id']}。再次读取 production_context_get，"
                                    "按字段要求生成结果并通过 production_result_submit 保存，不要只说明计划。")
                    process = subprocess.Popen([*command[:-1], "--resume", cli_session, continuation],
                        cwd=str(workdir), env=env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False, **child_options())
                    if os.name == "nt": owned_job = _WindowsProcessJob(process)
                    reader = threading.Thread(target=consume, args=(process,), daemon=True)
                    reader.start()
                    events["automatic_continuations"] += 1
                    progress("正在继续生成并保存发布文案", 50)
                    continue
                raise MediaFailure("metadata_not_saved", "CodeBuddy未保存发布文案，本次有界尝试已结束，可重试并保留已有内容")
            if time.monotonic() >= deadline:
                raise MediaFailure("metadata_timeout", "生成发布文案超时，可重试并保留已有内容")
            stop.wait(.25)
    except OSError as exc:
        raise MediaFailure("runtime_unavailable", "无法启动CodeBuddy，请检查本地AI设置") from exc
    finally:
        evidence.finish(exit_code=process.returncode if process is not None else None)
        if process is not None:
            _reap(process, owned_job)
        if reader is not None:
            reader.join(timeout=2)
        if process is not None and process.stdout is not None and (reader is None or not reader.is_alive()):
            process.stdout.close()


def render_metadata(inputs, workdir: Path, config, stop, progress, *, read_result, is_valid):
    # Old externally managed tasks keep their original recovery contract.
    if "text" not in inputs:
        return _legacy_metadata(inputs, workdir, config, stop, progress, read_result=read_result, is_valid=is_valid)
    from types import SimpleNamespace
    from .local_text_results import cached_result, generate_json, publication_fields
    def check():
        if stop.is_set():
            raise MediaFailure("cancelled", "发布文案生成已取消")
        if not is_valid():
            raise MediaFailure("session_changed", "登录会话已变化，本次文案生成停止")
    check()
    class Guard:
        def is_set(self):
            check()
            return False
    prior = read_result()
    if prior is not None:
        return prior
    provider=config.get("provider","codebuddy")
    model = _model_id(config["model"]) if provider=="codex" and config.get("model") else ("" if provider=="codex" else _model_id(config.get("model") or "hy3"))
    if model is None or (not model and provider!="codex") or model.startswith("-"):
        raise MediaFailure("unsupported_model", "模型标识无效，请检查 AI 写作工具或提示词模板的模型设置")
    agent = SimpleNamespace(provider=provider, executable=config.get("codebuddy_executable", ""), model=model)
    data = {"source": inputs["text"], "source_title": inputs.get("source_title", ""),
            "style": (inputs.get("prompt_template_snapshot") or {}).get("content", "")}
    prompt = render_policy("publication.metadata", PUBLICATION_PROMPT)
    channel_snapshot = inputs.get("_publishing_channels")
    manual_prompt = inputs.get("_manual_title_prompt")
    if channel_snapshot:
        from .publishing_rules import generation_prompt
        data["publishing_channels"] = channel_snapshot
        prompt = prompt.replace("只返回上述四个字段。", "") + generation_prompt(channel_snapshot)
    model = model if provider=="codex" else getattr(prompt, "policy_model", "") or model
    agent.model = model
    if manual_prompt:
        prompt = prompt.replace("只返回上述四个字段。", "") + "\n" + manual_prompt
        data["manual_title_requirements"] = manual_prompt
    def generate():
        if inputs.get("_save_only"):
            raise MediaFailure("result_missing", "没有可恢复的发布文案，请重新生成")
        progress("正在准备文字生成工具", 10)
        metrics = {}
        def phase(value):
            label, percent = {
                'startup': ('正在准备文字生成工具', 10),
                'input': ('正在发送本次文案', 15),
                'session_initialization': ('正在准备文字生成工具', 20),
                'first_body': ('正在等待 AI 返回文案', 25),
                'generation': ('正在接收标题与简介', 60),
            }[value]
            progress(label, percent)
        def preserve_raw(text):
            (Path(workdir) / "channel-copy-raw.txt").write_text(text, encoding="utf-8")
            if config.get("_on_raw"):
                config["_on_raw"](text)
        raw = generate_json(agent, prompt, data, workdir, stop=Guard(), task="publication",
                            on_metrics=metrics.update, runtime=config.get('_text_runtime'),
                            runtime_scope=config.get('_text_runtime_scope'), on_phase=phase,
                            on_raw=preserve_raw)
        if channel_snapshot and inputs.get("_base_metadata"):
            from copy import deepcopy
            fields, warnings = deepcopy(inputs["_base_metadata"]), []
        else:
            fields, warnings = publication_fields(raw)
        if channel_snapshot:
            from .publishing_rules import generated_copies
            copies, copy_warnings = generated_copies(raw, channel_snapshot)
            fields.update(channel_metadata=copies, channel_rules_revision=channel_snapshot["revision"])
            warnings.extend(copy_warnings)
        if manual_prompt:
            from .manual_platform_copy import generated_titles
            titles = generated_titles(raw, facts=data["source_title"] + "\n" + data["source"])
            if titles:
                fields["manual_titles"] = titles
        return {**fields, "warnings": warnings, "execution": {"mode": "local-text", "requested_model": model,
                 "automatic_continuations": 0, "model_calls": 1, "reported_models": metrics.get("reported_models", []),
                 "generation_seconds": metrics.get("duration_seconds"), "first_text_seconds": metrics.get("first_text_seconds"),
                 "prewarmed": metrics.get('prewarmed', False), "initialization_seconds": metrics.get('first_init_seconds')}}
    try:
        output = cached_result(workdir, "metadata-generated", {"job": inputs.get("_job_id"), "provider":provider, "model": model, "data": data},
                               generate, check=check)
        if inputs.get("_text_policy") == TEXT_POLICY:
            output = publication(output)
        if channel_snapshot and inputs.get("_base_metadata"):
            from .publishing_rules import preserved_base
            output.update(preserved_base(inputs))
        progress("正在保存发布文案", 90)
        return output
    except TimeoutError as exc:
        raise MediaFailure("metadata_timeout", str(exc) if getattr(exc, "category", None) == "text_timeout"
                           else "发布文案等待超时，原有内容已保留，请稍后重试") from exc
    except (ValueError, OSError, RuntimeError) as exc:
        raise MediaFailure("metadata_failed", "发布文案未完整生成，原有内容已保留，请检查模型连接后重试") from exc
