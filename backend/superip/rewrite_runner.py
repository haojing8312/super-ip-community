"""Task-frozen outline, writing and review; validation and saving stay local."""
from .task_concurrency import task_key
import asyncio
import json
import os
import time

from .local_agent import stop_process_before_release
from .rewrite_policy import text_request
from .rewrite_stream import TextRewriteStream

TOTAL_TIMEOUT = 1800
FIRST_BODY_TIMEOUT = 180
IDLE_TIMEOUT = 120
PREVIEW_INTERVAL = .12


async def execute_text_rewrite(manager, run_id, user, command, prompt, env, workdir, model, stamp,
                               *, read_context, save_draft, task_table="video_copy_runs", make_request=text_request):
    if task_table not in {"video_copy_runs", "creation_writing_runs"}:
        raise ValueError("Invalid internal writing task source")
    provider = getattr(command, "provider", "codebuddy")
    process = None
    from .diagnostics.agent_evidence import AgentEvidence
    evidence = AgentEvidence(workdir, provider=provider, model=model, owner=user, log=getattr(manager.app.state, 'support_diagnostics', None))
    stream = None
    display_enabled = True
    preview_transform = lambda value: value

    def preserve_preview():
        if display_enabled and stream and stream.text:
            manager.record_preview(run_id, preview_transform(stream.text), allow_stopped=True)

    def active():
        if stamp != manager.app.state.local_agent_session_stamp():
            raise ValueError("登录状态已变化，改写已停止，原稿保留。")
        row = manager.app.state.store.one(f"SELECT status FROM {task_table} WHERE id=? AND user_id=?", (run_id, user))
        return bool(row and row["status"] in ("queued", "running"))

    try:
        if not active():
            return
        manager._set_stage(run_id, "running", "preparing")
        context = read_context()
        request_text = make_request(context)
        # Source text travels over stdin, never in process arguments. No MCP,
        # hooks or business tokens are exposed to the text generation child.
        child_env = {key: value for key, value in env.items()
                     if key not in ("SUPERIP_AGENT_TOKEN", "SUPERIP_AGENT_SCENE", "SUPERIP_LOCAL_PORT", "_SUPERIP_MCP_CONFIG")}
        child_env["MAX_THINKING_TOKENS"] = "1024"  # Requested budget, not a hard provider limit.
        settings = {"disableAllHooks": True, "alwaysThinkingEnabled": False, "reasoningEffort": "low",
                    "memory": {"autoMemoryEnabled": False}}
        async def generate(prompt, request_text, *, reviewing=False, planning=False, transform=None):
            nonlocal process, stream, display_enabled, preview_transform
            display_enabled = not planning
            preview_transform = transform or (lambda value: value)
            round_settings, round_env = settings, child_env
            if reviewing and context.get("rewrite_review_execution") == "semantic":
                from .local_model_policy import child_policy
                policy = child_policy('semantic')
                round_settings = policy['settings']
                round_env = {**child_env, **policy['environment']}
            invocation = [*command, "-p", "--verbose", "--output-format", "stream-json", "--include-partial-messages",
                          "--input-format", "stream-json", "--setting-sources", "project,local",
                          "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--tools", "",
                          "--no-session-persistence", "--max-turns", "1", "--system-prompt", prompt,
                          "--settings", json.dumps(round_settings)]
            round_model = getattr(prompt, 'policy_model', '') or (context.get('rewrite_review_model') if reviewing and context.get('model_policy') == 'fast' else None) or model
            if round_model:
                invocation.extend(["--model", round_model])
            if not active():
                return
            if provider == "codex":
                from .channel_protocol import codex_text
                invocation, round_env = codex_text(command,model)
            stream = TextRewriteStream()
            manager._set_stage(run_id, "running", "understanding" if planning else "reviewing" if reviewing else "starting")
            process = await asyncio.create_subprocess_exec(*invocation, cwd=str(workdir), env=round_env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                limit=2**22, **({"creationflags": 0x08000000} if os.name == "nt" else {}))
            manager.processes[run_id] = process
            if planning:
                manager.record_meaning_plan(run_id, None)
            elif reviewing:
                manager.record_review(run_id, "running", draft=initial_text)
            else:
                manager.record_execution(run_id, 1)
            message = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": request_text}]}}
            data = str(prompt)+"\n\n"+request_text if provider=="codex" else json.dumps(message, ensure_ascii=False)
            process.stdin.write((data + "\n").encode("utf-8"))
            await process.stdin.drain()
            if provider == "codex":
                process.stdin.close()
            began, emitted, last_text = time.monotonic(), 0.0, ""
            last_progress = began
            thought_seen, succeeded = False, False

            def flush():
                nonlocal emitted, last_text
                if not planning and stream.text and stream.text != last_text:
                    manager.record_preview(run_id, preview_transform(stream.text))
                    emitted, last_text = time.monotonic(), stream.text

            while True:
                if not active():
                    return
                idle_limit = IDLE_TIMEOUT if stream.text or thought_seen else FIRST_BODY_TIMEOUT
                if time.monotonic() - last_progress > idle_limit:
                    raise TimeoutError()
                try:
                    line = await asyncio.wait_for(process.stdout.readline(), .25)
                except asyncio.TimeoutError:
                    flush()
                    continue
                if not line:
                    break
                try:
                    item = json.loads(line)
                    evidence.feed(item)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "system" and item.get("subtype") == "init" and not stream.text:
                    manager._set_stage(run_id, "running", "understanding" if planning else "reviewing" if reviewing else "waiting")
                if item.get("is_error") or item.get("type") in ("error", "turn.failed"):
                    raise ValueError("AI 未完成改写，请检查 AI 工具登录或在改写设置中切换模型，原稿已保留。")
                if provider == "codex":
                    from .channel_protocol import text_event
                    item = text_event(item,stream.text)
                before = stream.text
                stream.feed(item)
                event = item.get("event", item)
                delta = event.get("delta", {}) if isinstance(event, dict) else {}
                if stream.text != before or (delta.get("type") in ("thinking_delta", "reasoning_delta")
                                              and (delta.get("thinking") or delta.get("reasoning"))):
                    last_progress = time.monotonic()
                if stream.thinking and not thought_seen and not stream.text:
                    manager._set_stage(run_id, "running", "understanding" if planning else "reviewing" if reviewing else "thinking")
                    thought_seen = True
                if stream.text and time.monotonic() - emitted >= PREVIEW_INTERVAL:
                    flush()
                if item.get("type") == "result":
                    succeeded = item.get("subtype") == "success" and not item.get("is_error")
                    # The SDK treats EOF as a disconnected client. Keep the
                    # channel alive until the terminal result has arrived.
                    process.stdin.close()
            code = await process.wait()
            if not active():
                return
            flush()
            if code != 0 or not succeeded or not stream.complete or not stream.text.strip():
                raise ValueError("正文未完整生成，原稿已保留，请重新改写。")
            return stream.text.strip()

        async with asyncio.timeout(TOTAL_TIMEOUT):
            single_pass = context.get("rewrite_policy_version") == "single-pass-rewrite-v1"
            outline_prompt = None if single_pass else context.get("rewrite_outline_prompt")
            review_prompt = None if single_pass else context.get("rewrite_review_prompt")
            if outline_prompt:
                from .rewrite_meaning import read_meaning_plan, meaning_request, assemble_meaning, writing_sections
                request = json.loads(request_text)
                raw_plan = await generate(outline_prompt, json.dumps({**request, 'task': 'meaning_plan'}, ensure_ascii=False), planning=True)
                if not active():
                    return
                manager.record_meaning_plan(run_id, None, raw=raw_plan)
                plan = read_meaning_plan(raw_plan, request['source'])
                manager.record_meaning_plan(run_id, plan)
                process = None
                if plan['source_middle_words']:
                    writing_request = meaning_request(request, plan)
                    full_request = json.loads(writing_request)
                    sections = writing_sections(full_request)
                    completed = []
                    if len(sections) > 1:
                        plan['length_sections'] = [{'target_words':s['target_words'],'initial_target_words':s['target_words'],'state':'pending'} for s in sections]
                        manager.record_meaning_plan(run_id, plan)
                    for index, section in enumerate(sections):
                        if len(sections) > 1:
                            if full_request.get('remaining_length_budget'):
                                from .rewrite_policy import rewrite_length_intent
                                from .text_length import count_text
                                completed_words = sum(count_text(text) for text in completed)
                                remaining = max(1, full_request['target_words'] - completed_words)
                                left = len(sections) - index
                                section['target_words'] = max(1, (remaining + left - 1)//left)
                                section['length_intent'] = rewrite_length_intent(section['target_words'],section['source_words'])
                                section['length_intent']['guidance'] += f"整篇中间正文目标{full_request['target_words']}字，已完成{completed_words}字。剩余{left}部分，本部分承担约{section['target_words']}字；只写本部分新内容，不能重写前面。"
                                plan['length_sections'][index]['target_words'] = section['target_words']
                            plan['length_sections'][index]['state'] = 'writing'
                            manager.record_meaning_plan(run_id, plan)
                            section['previous_ending'] = completed[-1][-400:] if completed else ''
                        render = lambda text, prefix=tuple(completed): assemble_meaning(plan, '\n\n'.join([*prefix,text]))
                        middle = await generate(prompt, json.dumps(section,ensure_ascii=False), transform=render)
                        if not active():
                            return
                        if review_prompt:
                            if len(sections) > 1:
                                plan['length_sections'][index]['draft_words'] = sum(not ch.isspace() for ch in middle)
                            initial_text = middle
                            review_request = {key:value for key,value in section.items() if key not in {'profile','style','audience'}}
                            review_request.update(draft=middle, draft_words=sum(not char.isspace() for char in middle))
                            if len(sections) > 1:
                                plan['length_sections'][index]['state'] = 'reviewing'
                                manager.record_meaning_plan(run_id, plan)
                            process = None
                            middle = await generate(review_prompt, json.dumps(review_request, ensure_ascii=False), reviewing=True, transform=render)
                            if not active():
                                return
                            manager.record_review(run_id, 'completed')
                        completed.append(middle)
                        if len(sections) > 1:
                            plan['length_sections'][index].update(state='completed',actual_words=sum(not ch.isspace() for ch in middle))
                            manager.record_meaning_plan(run_id, plan)
                    middle = '\n\n'.join(completed)
                else:
                    middle = ''
                final_text = assemble_meaning(plan, middle, complete=True)
                manager.record_preview(run_id, final_text)
            else:
                initial_text = await generate(prompt, request_text)
                if not active():
                    return
                final_text = initial_text
            if review_prompt and not outline_prompt:
                # A fixed quality review, never a length-triggered retry. The
                # source/version and both prompts belong to the original run.
                process = None  # The first child has already exited and been reaped.
                review_request = json.loads(request_text)
                if context.get("rewrite_policy_version") == "meaning-rewrite-v8":
                    # Review the original facts and the actual draft. Re-reading
                    # a profile/template here can encourage a second expansion.
                    review_request.pop("profile", None)
                    review_request.pop("style", None)
                    review_request.pop("audience", None)
                review_request["draft"] = initial_text
                review_request["draft_words"] = sum(not char.isspace() for char in initial_text)
                if context.get("rewrite_policy_version") in {"meaning-rewrite-v7", "meaning-rewrite-v8"}:
                    reference_words = review_request.get("target_words") or review_request.get("source_words")
                    review_request["review_task"] = (
                        f"原文{review_request.get('source_words')}字，初稿{review_request['draft_words']}字，"
                        f"本次参考{reference_words}字。保持意思和句式变化，删除初稿多余的铺垫、重复解释与总结，"
                        "尽量贴近参考篇幅；事实完整比字数达标重要。请直接给出紧凑的最终正文。"
                    )
                final_text = await generate(review_prompt, json.dumps(review_request, ensure_ascii=False), reviewing=True)
                if not active():
                    return
                manager.record_review(run_id, "completed")
            manager._set_stage(run_id, "running", "saving")
            # No await between session/cancel check and the guarded save.
            if not active():
                return
            result = save_draft(context, final_text)
            if "error" not in result:
                return
            raise ValueError(result["error"]["message"])
    except asyncio.CancelledError:
        preserve_preview()
        manager._set_stage(run_id, "interrupted", "interrupted", message="改写已停止，原稿保留。")
        raise
    except TimeoutError:
        preserve_preview()
        manager._set_stage(run_id, "failed", "failed", message="本次生成等待超时，原稿与已收到的正文均已保留，可恢复文字继续编辑或稍后重试。")
    except Exception as exc:
        preserve_preview()
        message = getattr(exc, "message", None) or (str(exc) if isinstance(exc, ValueError) else "改写未完成，原稿已保留，请重试。")
        manager._set_stage(run_id, "failed", "failed", message=message)
    finally:
        evidence.finish(exit_code=process.returncode if process else None)
        manager.revoke(run_id)
        try:
            if process:
                await stop_process_before_release(process)
        finally:
            manager.processes.pop(run_id, None)
            manager.context_seen.discard(run_id)
            manager.tasks.pop(run_id, None)
            manager.app.state.codebuddy_installer.release_agent(manager.app.state.local_agent_busy, task_key(user, task_table, run_id))
