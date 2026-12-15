"""A bounded, tool-free vision turn. Source media never grants tool access."""
from .ai_policies import render_policy
import base64
import json
import os
from pathlib import Path
import subprocess
import threading
import time

from pydantic import Field

from .ip_profile import StrictInput
from .local_agent import cli_command
from .media_runner import MediaFailure, child_options
from .production_metadata import _WindowsProcessJob, _reap
from .remix import Segment
from .local_model_policy import child_policy
from .execution_timing import ModelTiming


class AnalysisResult(StrictInput):
    analysis: str = Field(min_length=1, max_length=24000)
    own_script: str = Field(min_length=1, max_length=12000)
    segments: list[Segment] = Field(min_length=1, max_length=60)


def analyze_reference(job, config, directory, stop, valid):
    policy = child_policy('semantic')
    try:
        command = cli_command(config.provider,config.executable)
    except ValueError as exc:
        raise MediaFailure("codebuddy_unavailable", "未找到 AI 工具，请先在设置中安装或选择 CodeBuddy。") from exc
    model = config.model if config.provider == "codebuddy" and config.model else "hy3"
    prompt = (
        render_policy('remix-analysis.analyze-reference.1', None, {})
    )
    facts = {"brief": job["brief"], "transcript": job.get("transcript", ""),
             "reference_duration": job["reference"]["duration"], "presenter_script": job.get("presenter_script"),
             "frames": [{"time": frame["time"], "index": frame["index"]} for frame in job["frames"]]}
    content = [{"type": "text", "text": json.dumps(facts, ensure_ascii=False)}]
    root = Path(directory).resolve()
    for frame in job["frames"][:12]:
        path = Path(frame["path"]).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > 5 * 1024 * 1024:
            raise MediaFailure("frame_missing", "参考画面无法读取，请重新导入参考视频。")
        mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        content += [{"type": "text", "text": f"采样时间 {frame['time']} 秒"},
                    {"type": "image", "source": {"type": "base64", "media_type": mime,
                        "data": base64.b64encode(path.read_bytes()).decode("ascii")}}]
    from .ai_policies import model_for
    model = model_for("remix-analysis.analyze-reference.1", model)
    invocation = [*command, "-p", "--verbose", "--output-format", "stream-json", "--input-format", "stream-json", "--include-partial-messages",
                  "--setting-sources", "project,local", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                  "--tools", "", "--no-session-persistence", "--max-turns", "1", "--system-prompt", prompt,
                  "--settings", json.dumps(policy['settings']), "--model", model]
    env = {k: v for k, v in os.environ.items() if k not in {
        "SUPERIP_AGENT_TOKEN", "SUPERIP_AGENT_SCENE", "SUPERIP_LOCAL_PORT", "_SUPERIP_MCP_CONFIG"}}
    env.update(policy['environment'])
    if config.provider=="codex":
        from .channel_protocol import codex_text
        model=config.model
        invocation,env=codex_text(command,model,[f["path"] for f in job["frames"][:12]])

    timing = ModelTiming()
    from .diagnostics.agent_evidence import AgentEvidence
    timing.evidence = AgentEvidence(directory, model=model)
    process = owned = writer = reader = None
    result, failed = [], threading.Event()
    try:
        process = subprocess.Popen(invocation, cwd=str(root), env=env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **child_options())
        if os.name == "nt":
            owned = _WindowsProcessJob(process)

        def consume():
            try:
                last=""
                for line in iter(lambda: process.stdout.readline(2**22), b""):
                    if len(line) >= 2**22:
                        failed.set(); return
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    timing.feed(event)
                    if config.provider=="codex":
                        from .channel_protocol import text_event
                        event=text_event(event,last)
                        if event.get("type")=="assistant":
                            last=event["message"]["content"][0]["text"]
                    if event.get("type") == "result":
                        if event.get("subtype") != "success" or event.get("is_error"):
                            failed.set()
                        else:
                            result.append(event.get("result", ""))
                        process.stdin.close()
            except (OSError, ValueError):
                failed.set()
        reader = threading.Thread(target=consume, daemon=True)
        reader.start()
        def send():
            try:
                if config.provider=="codex":
                    process.stdin.write((str(prompt)+"\n"+"\n".join(c["text"] for c in content if c["type"]=="text")).encode())
                    process.stdin.close()
                    return
                process.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": content}}, ensure_ascii=False) + "\n").encode("utf-8"))
                process.stdin.flush()
            except (OSError, ValueError):
                failed.set()
        writer = threading.Thread(target=send, daemon=True)
        writer.start()
        deadline = time.monotonic() + 300
        while process.poll() is None:
            if stop.wait(.2) or not valid():
                raise MediaFailure("interrupted", "分析已停止，原方案会保留。")
            if failed.is_set() or time.monotonic() > deadline:
                raise MediaFailure("analysis_failed", "AI 未完成参考分析，请检查 AI 工具登录和模型是否支持图片，原方案已保留。")
            if timing.first_text is None and time.monotonic() - timing.started > 90:
                raise MediaFailure('analysis_timeout', '参考分析等待较久，已停止并保留原方案，请检查图片模型后重试。')
        reader.join(5)
        if process.returncode or failed.is_set() or len(result) != 1:
            raise MediaFailure("analysis_failed", "AI 未完整返回分析，请检查 AI 工具登录和模型是否支持图片，原方案已保留。")
        raw = result[0].strip()
        if raw.startswith("```json") and raw.endswith("```"):
            raw = raw[7:-3].strip()
        value = AnalysisResult.model_validate_json(raw)
        if not value.analysis.strip() or not value.own_script.strip() or any(s.end > job["reference"]["duration"] + .1 for s in value.segments):
            raise ValueError("invalid reference boundaries")
        if job.get("presenter_script") and value.own_script != job["presenter_script"]:
            raise ValueError("presenter text changed")
        return value.model_dump(), model
    except (OSError, ValueError, TypeError) as exc:
        raise MediaFailure("analysis_failed", "参考分析未能完成，请检查 AI 工具登录和模型设置，原方案已保留。") from exc
    finally:
        timing.evidence.finish(exit_code=process.returncode if process is not None else None)
        if process:
            _reap(process, owned)
            if writer:
                writer.join(5)
            if reader:
                reader.join(5)
        try:
            (root / 'reference-analysis-timing.json').write_text(json.dumps({**timing.result(), 'policy': policy['name']}, ensure_ascii=False), encoding='utf-8')
        except OSError:
            pass  # Measurement failure must not discard an otherwise usable plan.
