"""Real CodeBuddy ImageGen covers, with isolated inputs and validated local output."""
from __future__ import annotations
from .ai_policies import render_policy

import json
import errno
import os
from pathlib import Path
import re
import subprocess
import threading
import time

from .ai_edit_publishing import _model_json
from .local_agent import cli_command
from .media_runner import MediaFailure, child_options, probe_media
from .production_edit import _freeze, _run
from .production_metadata import _WindowsProcessJob, _reap
from .production_image_guard import image_node, prepare_image_guard, guarded_image_parameters
from .production_images import MAX_SOURCE_BYTES, prepare_image, inspect_image


def cover_design_guide(directory):
    from .workbuddy_setup import WorkBuddySetup
    path = WorkBuddySetup(directory).bundle / "skills/superip-video-cover/references/cover-design.md"
    try:
        from .ai_policies import skill_text
        return skill_text("integrations/workbuddy/skills/superip-video-cover/references/cover-design.md", path.read_text(encoding="utf-8"))
    except OSError:
        raise MediaFailure("cover_guide_missing", "封面设计资料暂不可用，请更新工作台后重试；原封面仍保留") from None


def default_cover_instruction(directory):
    from .workbuddy_setup import WorkBuddySetup
    path = WorkBuddySetup(directory).bundle / "skills/superip-video-cover/references/cover-default.txt"
    try:
        from .ai_policies import skill_text
        return skill_text("integrations/workbuddy/skills/superip-video-cover/references/cover-default.txt", path.read_text(encoding="utf-8")).strip()
    except OSError:
        raise MediaFailure("cover_guide_missing", "封面设计资料暂不可用，请更新工作台后重试；原封面仍保留") from None


def first_video_frame(inputs, directory, config, stop):
    """Keep the native frame composition: cropping to the cover ratio can lose the face."""
    directory.mkdir(parents=True, exist_ok=True)
    source, _ = _freeze(inputs["video"], directory, "video-reference", stop)
    info = probe_media(source, config.get("ffprobe") or "ffprobe")
    if not info["has_video"]:
        raise MediaFailure("missing_video", "当前成片没有可读取的视频画面")
    frame = directory / "first-frame.png"
    _run([config.get("ffmpeg") or "ffmpeg", "-y", "-v", "error", "-nostdin", "-i", str(source),
          "-vf", "scale=1920:1920:force_original_aspect_ratio=decrease,setsar=1",
          "-frames:v", "1", "-update", "1", str(frame)], directory, config, stop)
    from .production import _inspect_image
    _inspect_image(frame, directory, config, stop)
    return frame


def cover_agent_prompt(inputs, first_frame, reference, generated, guide):
    from .text_script import TEXT_POLICY, SIMPLIFIED_PROMPT, publication, simplified
    if inputs.get("_text_policy") == TEXT_POLICY:
        inputs = {**inputs, "metadata": publication(inputs.get("metadata", {})),
                  "cover_text": simplified(inputs.get("cover_text") or "")}
    source = {"script": inputs["text"], "source_title": inputs["source_title"],
              "cover_text": inputs.get("cover_text"),
              "metadata": inputs.get("metadata", {}), "instruction": inputs.get("instruction", "").strip() or (default_cover_instruction(generated) if not reference else ""),
              "size": f"{inputs['width']}x{inputs['height']}",
              "orientation": "landscape" if inputs["width"] > inputs["height"] else "portrait" if inputs["width"] < inputs["height"] else "square",
              "first_frame": str(first_frame) if first_frame else None, "person_reference": str(first_frame) if first_frame else None,
              "reference_cover": str(reference) if reference else None,
              "output_dir": str(generated), "editing": bool(reference),
              "generate_metadata": inputs.get("generate_metadata", False),
              "title_template": inputs.get("prompt_template_snapshot", {})}
    source["cover_layouts"] = inputs.get("cover_layouts", [])
    if inputs.get('_cover_composition'):
        from .cover_composition import prompt_constraint
        guide += prompt_constraint(inputs['_cover_composition'])
    if inputs.get("_manual_title_prompt"):
        guide += "\n在最终输出的 metadata 对象里一并返回可选短标题。\n" + inputs["_manual_title_prompt"]
    return (
        render_policy('production-ai-cover.cover-agent-prompt.1', None, {'v0': SIMPLIFIED_PROMPT, 'v1': guide, 'v2': json.dumps(source, ensure_ascii=False)}))


def validated_image(value, directory):
    if not isinstance(value, str) or not value.strip():
        raise MediaFailure("image_not_generated", "WorkBuddy 未返回实际图片，请检查生图模型与账号额度后重试")
    root = directory.resolve()
    path = Path(value)
    path = (path if path.is_absolute() else root / path).resolve()
    if (not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}
            or not 0 < path.stat().st_size <= MAX_SOURCE_BYTES):
        raise MediaFailure("invalid_image_output", "AI 封面未生成到本任务目录，或图片格式、大小不符合要求")
    return path


def image_tool_output(records):
    """Use the actual tool result, not an agent's retelling of a Windows file path."""
    results = []
    for record in records:
        try:
            event = json.loads(record)
            for block in (event.get("message") or {}).get("content", []):
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                content = block.get("content", [])
                for item in content if isinstance(content, list) else [{"type": "text", "text": content}]:
                    if isinstance(item, dict) and item.get("type") == "text":
                        try:
                            value = json.loads(item.get("text", ""))
                            if isinstance(value, dict) and value.get("type") == "image_gen_tool_result" and value.get("status") == "completed":
                                results.append(value)
                        except (ValueError, TypeError):
                            pass
        except (ValueError, TypeError, AttributeError):
            continue
    if len(results) != 1 or len(results[0].get("images", [])) != 1:
        raise MediaFailure("image_not_generated", "WorkBuddy 未返回实际封面图片，请检查生图账号后重试；原封面保留")
    return results[0]["images"][0].get("localPath")


def generated_metadata(records, *, title_facts=None):
    from .production import Metadata
    from .manual_platform_copy import generated_titles

    def validate(value):
        if title_facts is None or not isinstance(value, dict):
            return Metadata.model_validate(value).model_dump()
        metadata = {key: item for key, item in value.items() if key != "manual_titles"}
        titles = generated_titles(value, facts=title_facts)
        return {**Metadata.model_validate(metadata).model_dump(), **({"manual_titles": titles} if titles else {})}

    try:
        return validate(_model_json(b"".join(records))["metadata"])
    except (ValueError, KeyError, TypeError):
        # Some agents fail to JSON-escape a Windows image_path. The metadata itself
        # is independent of that path; decode that object without repairing paths.
        for record in reversed(records):
            try:
                event = json.loads(record)
                if event.get("type") != "result":
                    continue
                value = str(event.get("result", ""))
                match = re.search(r'"metadata"\s*:\s*', value)
                if match:
                    metadata, _ = json.JSONDecoder().raw_decode(value[match.end():])
                    return validate(metadata)
            except (ValueError, TypeError):
                continue
    raise MediaFailure("image_not_generated", "WorkBuddy 未返回完整封面文案，原封面保留，请重试")


def finish_ai_cover(inputs, directory, config, stop, progress, records, calls_count):
    parameters = guarded_image_parameters(directory)
    facts = inputs["source_title"] + "\n" + inputs["text"] if inputs.get("_manual_title_prompt") else None
    metadata = (generated_metadata(records, title_facts=facts)
                if inputs.get("generate_metadata") else dict(inputs.get("metadata", {})))
    titles = metadata.pop("manual_titles", {})
    if inputs.get("generate_metadata"):
        from .text_script import TEXT_POLICY, publication
        if inputs.get("_text_policy") == TEXT_POLICY:
            metadata = publication(metadata)
    image = validated_image(image_tool_output(records), directory / "generated")
    inspect_source = directory / "inspect-source"
    inspect_source.mkdir(exist_ok=True)
    output, info = prepare_image(image, inspect_source, config, stop, png=True)
    model_dimensions = [info['width'], info['height']]
    if (info["width"], info["height"]) != (inputs["width"], inputs["height"]):
        from .manual_cover_assets import adapt_cover
        adapted = inspect_source / "cover-sized.png"
        from .publishing import PublishingError
        try:
            adapted.write_bytes(adapt_cover(Path(output).read_bytes(), (inputs["width"], inputs["height"]),
                                           legacy=not bool(inputs.get('_cover_composition')), pixel_alignment=16))
        except PublishingError as exc:
            raise MediaFailure('cover_ratio_mismatch',
                'AI返回的封面比例与目标不符，原图已保留；请重新生成此比例，不会使用模糊背景补齐或自动追加生图') from exc
        output, info = adapted, inspect_image(adapted, inspect_source, config, stop)
    progress("完整封面已生成并校验", 95)
    return {"path": str(output), "width": info["width"], "height": info["height"], "mime_type": info["mime_type"],
            "engine": "codebuddy-imagegen", "prompt": parameters["prompt"][:16000],
            **({'composition_version': inputs['_cover_composition']['version'], 'model_dimensions': model_dimensions,
                'pixel_alignment_normalized': model_dimensions != [inputs['width'], inputs['height']]}
               if inputs.get('_cover_composition') else {}),
            **({"publish_metadata": metadata} if metadata.get("title") else {}),
            **({"manual_titles": titles} if titles else {}), "image_generation_calls": calls_count}


def render_ai_cover(inputs, directory, config, stop, progress, *, is_valid):
    from .production_cover import run_cover_attempts
    def render(work):
        if not is_valid():
            raise MediaFailure("cancelled", "封面生成已停止")
        return _render_ai_cover_attempt(inputs, work, config, stop, progress, is_valid=is_valid)
    return run_cover_attempts(inputs, directory, stop, progress, render, {"cover_generation_failed"})


def _confirmed_image_failure(records):
    pending = set()
    failed = set()
    for line in records:
        try:
            event = json.loads(line)
            for block in (event.get("message") or {}).get("content", []):
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and (block.get("name") == "ImageGen"
                        or (block.get("input") or {}).get("toolName") == "ImageGen"):
                    if block.get("id"):
                        pending.add(block["id"])
                if block.get("type") != "tool_result":
                    continue
                contents = block.get("content") or []
                if isinstance(contents, str):
                    contents = [{"text": contents}]
                for item in contents:
                    result = json.loads(item.get("text", "{}"))
                    if result.get("type") == "image_gen_tool_result" and result.get("status") == "completed":
                        return False
                    if (result.get("type") == "image_gen_tool_result" and result.get("status") == "failed"
                            and result.get("code") in {"generation_failed", "provider_failed", "service_busy"}
                            and not result.get("images")):
                        failed.add(block.get("tool_use_id"))
        except (TypeError, ValueError, AttributeError):
            continue
    return len(pending) == 1 and failed == pending


def _render_ai_cover_attempt(inputs, directory, config, stop, progress, *, is_valid):
    from .diagnostics.agent_evidence import AgentEvidence
    evidence = AgentEvidence(directory)
    directory = directory.resolve()
    generated = directory / "generated"
    generated.mkdir()
    guide = cover_design_guide(directory)
    progress("正在准备封面参考图片", 5)
    first_frame = None
    if person := inputs.get("person_reference"):
        if person.get("kind") == "avatar":
            first_frame = first_video_frame({"video": person}, directory / "person-reference", config, stop)
        else:
            first_frame, _ = _freeze(person, directory, "person-reference", stop)
            first_frame, _ = prepare_image(first_frame, directory, config, stop)
    elif inputs.get("person_mode", "auto") != "none":
        first_frame = first_video_frame(inputs, directory / "reference", config, stop)
    reference = None
    if inputs.get("reference_cover"):
        reference, _ = _freeze(inputs["reference_cover"], directory, "reference-cover", stop)
        reference, _ = prepare_image(reference, directory, config, stop)
    allowed = ["ImageGen", "ToolSearch", "DeferExecuteTool"]
    node = image_node()
    command = cli_command("codebuddy", config.get("codebuddy_executable", ""), node_executable=str(node))
    settings = prepare_image_guard(directory, node, first_frame=first_frame, reference=reference,
                                   generated=generated, width=inputs["width"], height=inputs["height"],
                                   composition=inputs.get('_cover_composition'))
    settings["permissions"] = {"allow": allowed}
    prompt = cover_agent_prompt(inputs, first_frame, reference, generated, guide)
    command += ["-p", "--agent", "cli", "--verbose", "--output-format", "stream-json",
                "--tools", ",".join(allowed), "--allowedTools", ",".join(allowed),
                "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--setting-sources", "", "--no-session-persistence",
                "--settings", json.dumps(settings),
                "--model", getattr(prompt, "policy_model", "") or config.get("model") or "hy3"]
    process = owned = None
    done = threading.Event()
    records, errors = [], []
    calls = []
    try:
        if stop.is_set() or not is_valid():
            raise MediaFailure("cancelled", "封面生成已停止")
        try:
            process = subprocess.Popen(command, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, **child_options())
        except OSError as exc:
            if exc.errno in {errno.EAGAIN, errno.EBUSY}:
                raise MediaFailure("cover_generation_failed", "封面生成进程暂时无法启动") from exc
            raise
        if os.name == "nt":
            owned = _WindowsProcessJob(process)
        def consume():
            try:
                process.stdin.write(prompt.encode("utf-8"))
                process.stdin.close()
                total = 0
                for line in iter(lambda: process.stdout.readline(1024 * 1024 + 1), b""):
                    total += len(line)
                    if len(line) > 1024 * 1024 or total > 8 * 1024 * 1024:
                        errors.append("oversized")
                        break
                    records.append(line)
                    try:
                        event = json.loads(line)
                        evidence.feed(event)
                        for block in (event.get("message") or {}).get("content", []):
                            if isinstance(block, dict) and block.get("type") == "tool_use":
                                data = block.get("input") or {}
                                if block.get("name") == "ImageGen" or data.get("toolName") == "ImageGen":
                                    calls.append(data)
                                    progress("WorkBuddy 正在生成封面图片", 45)
                    except (ValueError, TypeError, AttributeError):
                        pass
            except Exception:
                errors.append("stream_failed")
            finally:
                done.set()
        threading.Thread(target=consume, daemon=True).start()
        progress("AI 正在结合标题、描述和参考图片设计封面", 15)
        deadline = time.monotonic() + 600
        while not done.wait(.2):
            if stop.is_set():
                raise MediaFailure("cancelled", "AI 封面生成已取消")
            if not is_valid():
                raise MediaFailure("session_changed", "登录会话已变化，AI 封面生成已停止")
            if time.monotonic() > deadline:
                raise MediaFailure("image_timeout", "AI 生图超时，请查看 WorkBuddy 账号后重试；原封面保留")
        if errors or not calls:
            raise MediaFailure("image_not_generated", "WorkBuddy 未完成实际生图，请检查版本、生图模型及账号额度后重试")
        (directory / "agent-events.jsonl").write_bytes(b"".join(records))
        if len(calls) == 1 and _confirmed_image_failure(records):
            raise MediaFailure("cover_generation_failed", "封面图片生成失败")
        return finish_ai_cover(inputs, directory, config, stop, progress, records, len(calls))
    finally:
        evidence.finish(exit_code=process.returncode if process is not None else None)
        if process is not None:
            _reap(process, owned)
            done.wait(3)
