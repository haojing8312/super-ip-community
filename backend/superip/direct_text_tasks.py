"""Single-pass language work; existing authenticated APIs validate and save results."""
from .ai_policies import render_policy
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import httpx

from .local_text_results import cached_result, generate_json, ResultFormatError
from .local_text_runner import run_threaded
from .model_output import retain_output
from .text_length import length_violation, count_text

LENGTH_INSTRUCTION = (
    "只按已有事实与原意调整各段篇幅，不自行计数，不重写整篇。"
    '返回合法JSON，例如{"candidates":[{"id":"输入id","paragraphs":[{"index":0,"alternatives":["完整段落A。","完整段落B。"]}]}]}，只用输入中的id和index。'
    "direction=shorten：A只写一句核心摘要，B写最多两句简短摘要，不写铺垫、例子或重复总结；保留关键观点、步骤及事实条件。"
    "direction=expand：A把原段充分解释为三到四句，B解释为五到六句，说明原有方法与适用情境，不只是换词。"
    "每段都要给A和B。程序可以组合原段和两种改写，不要求全篇使用同一压缩或展开幅度。"
    "保留事实、数字、条件与否定，不添加经历、功能、数据、价格或效果承诺。"
    "每份alternative必须是独立完整段落字符串，不是句子片段。程序会计算真实字数，选择合适的完整段落组合。"
)


class DirectTextFailure(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def length_parts(body):
    parts = [part.strip() for part in body.split('\n\n') if part.strip()]
    if len(parts) < 3:
        parts, current = [], ''
        for sentence in re.split(r'(?<=[。！？；])', body):
            current += sentence
            if count_text(current) >= 55:
                parts.append(current.strip()); current = ''
        if current.strip():
            parts.append(current.strip())
    return parts if 0 < len(parts) <= 24 else [body]


def paragraph_variant(body, item, target):
    def text_value(value):
        if isinstance(value, dict):
            value = value.get('text') or value.get('body')
        return value.strip() if isinstance(value, str) else ''
    parts = length_parts(body)
    replacements = {}
    for row in item.get('paragraphs', []) if isinstance(item.get('paragraphs'), list) else []:
        if isinstance(row, dict) and isinstance(row.get('alternatives'), dict):
            row = {**row, 'alternatives': list(row['alternatives'].values())}
        if (isinstance(row, dict) and type(row.get('index')) is int and 0 <= row['index'] < len(parts)
                and isinstance(row.get('alternatives'), list) and row['index'] not in replacements):
            replacements[row['index']] = [text for value in row['alternatives'][:3]
                if (text := text_value(value)) and count_text(text) <= target * 2]
    states = {0: (0, [])}
    for index, original in enumerate(parts):
        after = {}
        for size, (changes, selected) in states.items():
            for text in dict.fromkeys([original, *replacements.get(index, [])]):
                length = size + count_text(text)
                # Only complete, model-written alternatives are selected. No
                # source paragraph, sentence ending or fact is cut by length.
                if length > max(count_text(body), target * 2):
                    continue
                changed = changes + (text != original)
                if length not in after or changed < after[length][0]:
                    after[length] = (changed, [*selected, text])
        states = after
    valid = [(changes, abs(size-target), selected) for size, (changes, selected) in states.items()
             if not length_violation(''.join(selected), target)]
    if valid:
        return '\n\n'.join(min(valid, key=lambda value: value[:2])[2])
    if states:
        _, (_, selected) = min(states.items(), key=lambda value: (abs(value[0]-target), value[1][0]))
        return '\n\n'.join(selected)
    return body



async def business_request(app, token, method, path, payload=None):
    # Reuse every middleware/authentication/ownership/version check. No synthetic
    # user identity, role header or direct unvalidated result write is introduced.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://127.0.0.1:33720", timeout=30) as client:
        response = await client.request(method, path, headers={"x-superip-agent": token}, json=payload)
    if response.status_code >= 500:
        raise DirectTextFailure("text_save_failed" if method == "POST" else "service_unavailable",
                                "文字已生成，但保存未完成，请稍后恢复保存。" if method == "POST" else "暂时无法读取任务信息，请稍后重试。")
    value = response.json()
    if response.status_code >= 400:
        error = value.get("error", {})
        raise DirectTextFailure(error.get("code", "invalid_result"), error.get("message", "文字结果未完整保存，原稿已保留"))
    return value


def canonical_learning(raw, required):
    if not isinstance(raw, dict):
        raise ValueError("AI 未返回完整结果")
    fields = set(required["result_fields"])
    result = {key: raw[key] for key in fields if key in raw}
    for key in ("topics", "candidates"):
        if required.get('topic_count' if key == 'topics' else 'candidate_count') == 0:
            result[key] = []
            continue
        values = result.get(key, [])
        if not isinstance(values, list):
            raise ValueError("选题或文案格式不完整")
        seen = set()
        for index, value in enumerate(values):
            if not isinstance(value, dict):
                raise ValueError("选题或文案格式不完整")
            if key == 'candidates' and 'source_refs' in value:
                refs = value['source_refs']
                if (not isinstance(refs, list) or any(not isinstance(ref, str)
                        or ref not in required.get('source_refs', []) for ref in refs)):
                    raise DirectTextFailure('invalid_reference', '文案引用超出了本次资料范围，请重新生成。')
            allowed = {'id', 'title', 'body', 'notes'} if key == 'candidates' else {'id', 'title', 'hook', 'angle', 'source_refs'}
            value = {name: item for name, item in value.items() if name in allowed}
            values[index] = value
            identifier = value.get("id")
            if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", identifier) or identifier in seen:
                identifier = ("t" if key == "topics" else "c") + str(index + 1)
                while identifier in seen:
                    identifier += "x"
                value["id"] = identifier
            seen.add(identifier)
        result[key] = values
    return result


def canonical_review(source, raw):
    from .copy_review import ReviewRisk, ReviewResult
    from pydantic import ValidationError
    if not isinstance(raw, dict):
        raise ValueError("AI 未返回完整检查结果")
    accepted, skipped, seen = [], 0, set()
    risks = raw.get("risks", [])
    if not isinstance(risks, list):
        risks, skipped = [], 1
    for risk in risks[:200]:
        if not isinstance(risk, dict) or not isinstance(risk.get("quote"), str) or not risk["quote"]:
            skipped += 1
            continue
        quote = risk["quote"]
        start = source.find(quote)
        if start < 0 or source.find(quote, start + 1) >= 0:
            # Repeated text needs an explicitly correct source span; guessing a
            # location would make the report misleading.
            supplied = risk.get("start")
            if type(supplied) is not int or supplied < 0 or source[supplied:supplied + len(quote)] != quote:
                skipped += 1
                continue
            start = supplied
        try:
            value = ReviewRisk.model_validate({key: risk.get(key) for key in ("quote", "severity", "reason", "suggestion")} | {"start": start, "end": start + len(quote)}).model_dump()
        except ValidationError:
            skipped += 1
            continue
        if (value["start"], value["end"]) not in seen:
            accepted.append(value)
            seen.add((value["start"], value["end"]))
    explanation = raw.get("explanation")
    if not isinstance(explanation, str) or not explanation.strip():
        explanation = "建议仅依据当前文案，未核实外部事实，请结合实际资料检查。"
    if skipped:
        explanation += f"\n有{skipped}条建议格式不完整或无法定位到原句，已省略；空列表不代表没有问题。"
    optimized = raw.get("optimized_text")
    if not isinstance(optimized, str) or not optimized.strip() or len(optimized) > 30000:
        optimized = source
        explanation += "\n本次保留原文，可按建议逐条调整。"
    return ReviewResult(risks=accepted, optimized_text=optimized, explanation=explanation[:10000]).model_dump()


def write_measurements(manager, table, identifier, user, measurements):
    if table not in {"learning_runs", "copy_review_runs"}:
        raise ValueError("Invalid internal text task source")
    with manager.app.state.store.transaction() as db:
        row = db.execute(f"SELECT value FROM {table} WHERE id=? AND user_id=?", (identifier, user)).fetchone()
        if not row:
            return
        value = json.loads(row["value"])
        value["_direct_execution"] = measurements
        value["_direct_result_ready"] = True
        reported = [model for measurement in measurements for model in measurement.get("reported_models", [])]
        if reported:
            value["model"] = reported[-1]
        db.execute(f"UPDATE {table} SET value=? WHERE id=? AND user_id=?", (json.dumps(value, ensure_ascii=False), identifier, user))


def mark_unusable(manager, table, identifier, user):
    with manager.app.state.store.transaction() as db:
        row = db.execute(f"SELECT value FROM {table} WHERE id=? AND user_id=?", (identifier, user)).fetchone()
        if row:
            value = json.loads(row["value"])
            value["_direct_result_ready"] = False
            db.execute(f"UPDATE {table} SET value=? WHERE id=? AND user_id=?", (json.dumps(value, ensure_ascii=False), identifier, user))


async def submit_result(manager, table, identifier, user, token, prefix, version, result):
    try:
        return await business_request(manager.app, token, "POST", prefix + "/result", {"expected_version": version, "result": result})
    except DirectTextFailure as exc:
        if exc.code not in {"text_save_failed", "session_changed", "agent_session_changed", "login_required", "unauthorized"}:
            mark_unusable(manager, table, identifier, user)
        raise


async def learning_text(manager, run_id, user, command, workdir, model, stamp, skill_text):
    token = manager.tokens[run_id]
    prefix = "/api/learning/runs/" + run_id
    context = await business_request(manager.app, token, "GET", prefix + "/context")
    run, required = context["run"], context["result_requirements"]
    data = {key: run.get(key) for key in ("kind", "inputs", "context_snapshot", "samples", "selected_topic", "parent_result")}
    data["requirements"] = required
    from .learning import LearningResult
    data["result_schema"] = LearningResult.model_json_schema()
    if run['kind'] == 'scripts' and isinstance(data.get('parent_result'), dict):
        # Only the chosen topic is a writing instruction. Other parent topics
        # remain in the original task, but are not competing drafting inputs.
        data['parent_result'] = {key: value for key, value in data['parent_result'].items() if key not in {'topics', 'candidates'}}
    data["skill_method"] = skill_text
    config = SimpleNamespace(provider=getattr(command, "provider", "codebuddy"), executable="", model=model or "")
    stop = manager.stops[run_id]
    def check():
        if stop.is_set():
            raise DirectTextFailure("cancelled", "生成已停止，原稿已保留")
        if stamp != manager.app.state.local_agent_session_stamp():
            raise DirectTextFailure("session_changed", "登录状态已变化，生成已停止")
    class Guard:
        def is_set(self):
            check()
            return False
    def generate():
        private = manager.app.state.store.one("SELECT value FROM learning_runs WHERE id=? AND user_id=?", (run_id, user))
        if json.loads(private["value"]).get("_save_only"):
            raise DirectTextFailure("result_missing", "没有可恢复的完整文案，请重新生成")
        measurements = []
        deadline = time.monotonic() + 180
        instruction = (render_policy('direct-text-tasks.instruction.1', None))
        instruction += f"本次每份正文参考{required['target_words']}字；以自然完整的表达为准，即使skill_method中有字数范围也仅作参考。"
        raw = generate_json(config, instruction, data, workdir,
            stop=Guard(), task="learning-text", timeout=max(1, deadline-time.monotonic()),
            command_override=command, on_metrics=measurements.append,
            runtime=getattr(manager.app.state, 'text_prewarm', None), runtime_scope=(user, stamp),
            on_raw=lambda text: (retain_output(manager.app.state.store, "learning_runs", user, run_id, text), (Path(workdir) / "direct-first-1.txt").write_text(text, encoding="utf-8")))
        (Path(workdir) / "direct-first.txt").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        result = canonical_learning(raw, required)
        return {"result": result, "measurements": measurements}
    def work(*, stop):
        return cached_result(workdir, "direct-generated", {"provider": config.provider, "model": config.model, "input": data, "skill": skill_text}, generate, check=check)
    generated = await run_threaded(work, stop=stop)
    check()
    write_measurements(manager, "learning_runs", run_id, user, generated["measurements"])
    await submit_result(manager, "learning_runs", run_id, user, token, prefix, run["version"], generated["result"])


async def review_text(manager, review_id, user, command, workdir, model, stamp):
    token = manager.tokens[review_id]
    prefix = "/api/copy-reviews/" + review_id
    packet = await business_request(manager.app, token, "GET", prefix + "/context")
    review = packet["review"]
    source = review["source"]["body"]
    stop = manager.stops[review_id]
    def check():
        if stop.is_set():
            raise DirectTextFailure("cancelled", "文案检查已停止，原稿已保留")
        if stamp != manager.app.state.local_agent_session_stamp():
            raise DirectTextFailure("session_changed", "登录状态已变化，检查已停止")
    class Guard:
        def is_set(self):
            check()
            return False
    config = SimpleNamespace(provider=getattr(command, "provider", "codebuddy"), executable="", model=model or "")
    def generate():
        private = manager.app.state.store.one("SELECT value FROM copy_review_runs WHERE id=? AND user_id=?", (review_id, user))
        if json.loads(private["value"]).get("_save_only"):
            raise DirectTextFailure("result_missing", "没有可恢复的完整检查报告，请重新检查")
        measurements = []
        instruction = render_policy("direct-text.review", None)
        deadline = time.monotonic() + min(300, max(180, len(source) / 100))
        raw = generate_json(config, instruction,
            {"source": review["source"]}, workdir, stop=Guard(), task="copy-review",
            timeout=max(1, deadline-time.monotonic()), command_override=command, on_metrics=measurements.append,
            runtime=getattr(manager.app.state, 'text_prewarm', None), runtime_scope=(user, stamp),
            on_raw=lambda text: (retain_output(manager.app.state.store, "copy_review_runs", user, review_id, text), (Path(workdir) / "review-first-1.txt").write_text(text, encoding="utf-8")))
        return {"result": canonical_review(source, raw), "measurements": measurements}
    def work(*, stop):
        return cached_result(workdir, "direct-generated", {"provider": config.provider, "model": config.model, "source_hash": review["source_hash"]}, generate, check=check)
    generated = await run_threaded(work, stop=stop)
    check()
    write_measurements(manager, "copy_review_runs", review_id, user, generated["measurements"])
    await submit_result(manager, "copy_review_runs", review_id, user, token, prefix, review["version"], generated["result"])
