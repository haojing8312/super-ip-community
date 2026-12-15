"""Bounded multimodal indexing through the user's existing WorkBuddy connection."""
from __future__ import annotations
from .ai_policies import render_policy, parameters_for, model_for
from .material_observations import parse_observations, require_direct_vision

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import re
import threading
import time

from .local_agent import cli_command
from .local_model_policy import child_policy
from .media_runner import MediaFailure, child_options
from .production_metadata import _WindowsProcessJob, _reap

POLICY = "material-observations-v4"


def frames_for(path, kind, duration, directory, config, stop):
    """Sample bounded windows, preserving the actual observation times."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if kind == "image":
        times = [0.0]
    else:
        # Cover the entire source in windows; each window is a separate vision turn.
        params = parameters_for("material-analysis.analyze-frames.1")
        maximum = params.get("max_frames", 12)
        count = max(3, min(maximum, int(duration / params.get("sample_interval", 10)) + 1))
        last = max(0.0, duration - .05)
        times = sorted({round(min(last, duration * (i + .5) / count), 3) for i in range(count)})
        try:
            scenes = subprocess.run([config["ffmpeg"], "-nostdin", "-v", "info", "-i", str(path),
                "-an", "-vf", "scale=160:-2,select='gt(scene,0.35)',showinfo", "-frames:v", "60", "-f", "null", "-"],
                capture_output=True, timeout=60, **child_options())
            changes = [float(value) for value in re.findall(rb"pts_time:([0-9.]+)", scenes.stderr)]
            times = sorted(set(times + [round(max(0, min(duration - .05, t + offset)), 3) for t in changes for offset in (-.15, .15)]))
            if len(times) > maximum:
                times = [times[round(i * (len(times) - 1) / (maximum - 1))] for i in range(maximum)]
        except subprocess.TimeoutExpired:
            pass  # Explicit sampled observations remain usable; no claim of full scene coverage.
    frames, seen = [], set()
    for i, at in enumerate(times):
        if stop.is_set():
            raise MediaFailure("interrupted", "整理已停止，素材已保留。")
        target = directory / f"frame-{i}.jpg"
        args = [config["ffmpeg"], "-nostdin", "-y", "-v", "error"]
        if kind != "image":
            args += ["-ss", str(at)]
        args += ["-i", str(path), "-frames:v", "1", "-vf", "scale='min(%d,iw)':-2" % parameters_for("material-analysis.analyze-frames.1").get("frame_width", 1024), str(target)]
        result = subprocess.run(args, capture_output=True, timeout=60, **child_options())
        if result.returncode or not target.is_file():
            raise MediaFailure("material_frames_failed", "无法读取素材画面，请检查文件后重试。")
        fingerprint = hashlib.sha256(target.read_bytes()).hexdigest()
        if fingerprint not in seen:
            seen.add(fingerprint)
            frames.append({"time": at, "path": str(target), "sha256": fingerprint})
    return frames


def analyze_frames(frames, duration, categories, config, directory, stop, valid=lambda: True):
    from .diagnostics.agent_evidence import AgentEvidence
    evidence = AgentEvidence(directory)
    if config.provider not in ("codebuddy","codex"):
        raise MediaFailure("material_model_unavailable", "请在AI工具连接中选择已登录的 WorkBuddy，并选择支持图片的模型。")
    try:
        command = cli_command(config.provider,config.executable)
    except ValueError as exc:
        raise MediaFailure("material_model_unavailable", "无法连接 WorkBuddy，请检查AI工具连接。") from exc
    policy = child_policy("semantic")
    model = model_for("material-analysis.analyze-frames.1", config.model or "glm-5.3-flash")
    if config.provider=="codebuddy":require_direct_vision(model)
    prompt = render_policy("material-analysis.analyze-frames.1", None, {})
    window = {"start": frames[0].get("window_start", 0), "end": frames[-1].get("window_end", duration)}
    content = [{"type": "text", "text": json.dumps({"duration": duration, "window": window,
                "image_only": duration == 0, "observed_times": [f["time"] for f in frames]}, ensure_ascii=False)}]
    for index, frame in enumerate(frames):
        content.extend([{"type": "text", "text": f"图片编号 {index}，采样时刻 {frame['time']} 秒"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                         "data": base64.b64encode(Path(frame["path"]).read_bytes()).decode("ascii")}}])
    args = [*command, "-p", "--verbose", "--output-format", "stream-json", "--input-format", "stream-json",
            "--setting-sources", "project,local", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--tools", "", "--no-session-persistence", "--max-turns", "1", "--system-prompt", prompt,
            "--settings", json.dumps(policy["settings"]), "--model", model]
    env = {k: v for k, v in os.environ.items() if k not in {
        "SUPERIP_AGENT_TOKEN", "SUPERIP_AGENT_SCENE", "SUPERIP_LOCAL_PORT", "_SUPERIP_MCP_CONFIG"}}
    env.update(policy["environment"])
    if config.provider=="codex":
        from .channel_protocol import codex_text
        model=config.model
        args,env=codex_text(command,model,[f["path"] for f in frames])

    process = owned = None
    results, failure = [], threading.Event()
    started = time.monotonic()
    try:
        process = subprocess.Popen(args, cwd=str(directory), env=env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **child_options())
        if os.name == "nt":
            owned = _WindowsProcessJob(process)
        def read():
            try:
                last=""
                for line in iter(lambda: process.stdout.readline(2 ** 22), b""):
                    if len(line) >= 2 ** 22:
                        failure.set(); return
                    try:
                        event = json.loads(line)
                        evidence.feed(event)
                    except ValueError:
                        continue
                    if config.provider=="codex":
                        from .channel_protocol import text_event
                        event=text_event(event,last)
                        if event.get("type")=="assistant":
                            last=event["message"]["content"][0]["text"]
                    if event.get("type") == "result":
                        if event.get("is_error") or event.get("subtype") != "success":
                            failure.set()
                        else:
                            results.append(event.get("result", ""))
                        process.stdin.close()
            except (OSError, ValueError):
                failure.set()
        def send():
            try:
                if config.provider=="codex":
                    process.stdin.write((str(prompt)+"\n"+"\n".join(c["text"] for c in content if c["type"]=="text")).encode())
                    process.stdin.close()
                    return
                process.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": content}}, ensure_ascii=False) + "\n").encode())
                process.stdin.flush()
            except (OSError, ValueError):
                failure.set()
        reader = threading.Thread(target=read, daemon=True); reader.start()
        writer = threading.Thread(target=send, daemon=True); writer.start()
        while process.poll() is None:
            if stop.wait(.2) or not valid():
                raise MediaFailure("interrupted", "整理已停止，素材已保留。")
            if failure.is_set() or time.monotonic() - started > 300:
                raise MediaFailure("material_analysis_failed", "WorkBuddy未完成图片分析，请检查登录和可用额度后重试。")
        reader.join(5)
        if process.returncode or failure.is_set() or len(results) != 1:
            raise MediaFailure("material_analysis_failed", "WorkBuddy未完成图片分析，请检查登录和可用额度后重试。")
        raw = results[0].strip()
        if raw.startswith("```json") and raw.endswith("```"):
            raw = raw[7:-3].strip()
        value = json.loads(raw)
        value = parse_observations(value, frames, duration, window, content_tags)
        return value, {"model": model, "policy": POLICY, "elapsed_seconds": round(time.monotonic() - started, 2),
                       "frames": [{k: f[k] for k in ("time", "sha256")} for f in frames]}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        failure = MediaFailure("material_analysis_invalid", "AI没有返回完整的逐帧识别结果，素材已保留。可查看技术详情后重新整理。")
        failure.raw_output = results[-1][:30000] if results and isinstance(results[-1], str) else ""
        failure.raw_output_truncated = bool(results and isinstance(results[-1], str) and len(results[-1]) > 30000)
        raise failure from exc
    finally:
        evidence.finish(exit_code=process.returncode if process is not None else None)
        if process:
            _reap(process, owned)


def clean_tags(values):
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
        raise ValueError("Tags must be strings")
    return list(dict.fromkeys(v.strip().casefold() for v in values if v.strip()))[:12]


def content_tags(values):
    aliases = {"ui截图": "界面截图", "软件截图": "界面截图", "软件界面截图": "界面截图"}
    return list(dict.fromkeys(aliases.get(t, t) for t in clean_tags(values)
                             if t not in {"图片", "视频"} and not t.startswith(("部门：", "部门:", "用途：", "用途:"))))
