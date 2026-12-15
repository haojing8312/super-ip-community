"""Local parsing and reusable results; no extra model correction passes."""
import hashlib
import json
from pathlib import Path
import re

from .local_text_runner import run_text
from .local_text_protocol import LocalTextError

class ResultFormatError(LocalTextError):
    def __init__(self, message):
        super().__init__('text_result_invalid', message)

_BARE_KEY = re.compile(r'(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*):')


def quote_object_keys(text):
    output, index, quoted, escaped = [], 0, False, False
    while index < len(text):
        char = text[index]
        output.append(char); index += 1
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '{,':
            match = _BARE_KEY.match(text, index)
            if match:
                output.append(match[1] + json.dumps(match[2]) + match[3] + ':')
                index = match.end()
    return ''.join(output)


def close_returned_containers(text):
    """Repair mismatched inner closers only when the entire root was returned."""
    if not text.startswith('{') or not text.endswith('}'):
        return text
    output, stack, quoted, escaped = [], [], False, False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '{[':
            stack.append(char)
        elif char in '}]':
            opener = '{' if char == '}' else '['
            if opener not in stack:
                return text
            while stack[-1] != opener:
                output.append('}' if stack.pop() == '{' else ']')
            stack.pop()
        output.append(char)
    return ''.join(output) if not stack and not quoted else text


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ResultFormatError('AI 返回的文字格式存在歧义，请重试')
        result[key] = value
    return result


def parse_object(text):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip().lstrip("\ufeff"), flags=re.I)
    text = quote_object_keys(text)
    try:
        value = json.loads(close_returned_containers(text), object_pairs_hook=unique_fields)
    except ValueError:
        # Preserve complete, valid field values when only root separators have
        # stray commas/quotes. Never invent missing text or close truncated JSON.
        if not text.startswith("{") or not text.endswith("}"):
            raise ResultFormatError("AI 返回的文字格式不完整，已保留原有内容，请重试") from None
        decoder, value, cursor = json.JSONDecoder(strict=False, object_pairs_hook=unique_fields), {}, 1
        for match in re.finditer(r'(?<!\\)"([A-Za-z_][A-Za-z0-9_]*)"\s*:\s*', text):
            if match.start() < cursor:
                continue
            if text[cursor:match.start()].strip(' ,"\r\n\t') or match[1] in value:
                raise ResultFormatError("AI 返回的文字格式存在歧义，请重试") from None
            try:
                item, end = decoder.raw_decode(text, match.end())
            except ValueError:
                raise ResultFormatError("AI 返回的文字内容不完整，请重试") from None
            value[match[1]], cursor = item, end
        if not value or text[cursor:].strip(' ,"\r\n\t') != "}":
            raise ResultFormatError("AI 返回的文字内容不完整，请重试") from None
    if not isinstance(value, dict):
        raise ResultFormatError("AI 未返回完整结果，请重试")
    def valid(item):
        if isinstance(item, str):
            return not any(ord(char) < 32 and char not in '\r\n\t' for char in item)
        if isinstance(item, dict):
            return all(valid(key) and valid(child) for key, child in item.items())
        if isinstance(item, list):
            return all(valid(child) for child in item)
        return True
    if not valid(value):
        raise ResultFormatError("AI 返回了无法显示的文字，请重试")
    return value


JSON_INSTRUCTION = "直接生成一次，不展开思考或反复检查。只返回JSON对象，不要解释。"


def generate_json(config, instruction, data, directory, *, app=None, user=None, stop=None,
                  task="structured-text", timeout=180, first_text_timeout=60, on_text=None, on_metrics=None,
                  command_override=None, on_raw=None, runtime=None, runtime_scope=None, on_phase=None):
    text = run_text(config, instruction + JSON_INSTRUCTION,
                    json.dumps(data, ensure_ascii=False) if not isinstance(data, str) else data,
                    directory, app=app, user=user, stop=stop, task=task, timeout=timeout,
                    first_text_timeout=first_text_timeout, on_text=on_text, on_metrics=on_metrics, command_override=command_override,
                    runtime=runtime, runtime_scope=runtime_scope, on_phase=on_phase)
    if on_raw:
        on_raw(text)
    return parse_object(text)


def publication_fields(raw, *, title_limit=200, description_limit=10000, tag_length=30, line_length=14):
    if not isinstance(raw, dict):
        raise ValueError("AI 未返回发布文案，请重试")
    from .text_script import publication
    raw = publication(raw)
    title, description = raw.get("title"), raw.get("description", "")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > title_limit:
        raise ValueError("标题为空或过长，原有内容已保留，请调整后重试")
    if not isinstance(description, str) or len(description.strip()) > description_limit:
        raise ValueError("发布简介不完整或过长，原有内容已保留，请调整后重试")
    if any(ord(c) < 32 and c not in "\n\t" for c in title + description):
        raise ValueError("发布文案包含无法显示的字符，请重试")
    result = {"title": title.strip(), "description": description.strip()}
    warnings = []
    for key, limit, length, label in (("tags", 10, tag_length, "标签"), ("cover_lines", 3, line_length, "封面文字")):
        source = raw.get(key, [])
        accepted = []
        changed = not isinstance(source, list)
        for value in source if isinstance(source, list) else []:
            if not isinstance(value, str):
                changed = True
                continue
            normalized = value.strip().lstrip("#＃").strip() if key == "tags" else value.strip()
            if (not normalized or len(normalized) > length or normalized in accepted
                    or any(ord(c) < 32 for c in normalized) or len(accepted) >= limit):
                changed = True
                continue
            accepted.append(normalized)
        result[key] = accepted
        if changed:
            warnings.append(f"部分{label}不符合要求，已保留有效项；标题和简介仍可使用。")
    return result, warnings


def cached_result(directory, stage, identity, generate, *, check=lambda: None):
    """Same frozen input resumes a completed stage without regenerating it."""
    check()
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    target = folder / (stage + ".json")
    if target.is_symlink():
        raise ValueError("结果保存位置无效，请检查资料目录")
    if target.is_file():
        value = json.loads(target.read_text(encoding="utf-8"))
        if value.get("identity") == fingerprint:
            check()
            return value["result"]
    result = generate()
    check()
    temporary = target.with_suffix(".tmp")
    if temporary.is_symlink():
        raise ValueError("结果保存位置无效，请检查资料目录")
    temporary.write_text(json.dumps({"identity": fingerprint, "result": result}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)
    return result
