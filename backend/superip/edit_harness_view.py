"""Readable views of a full-harness editing session (D6).

`timeline` is the plain-language progress a normal user sees; `sessions`
carries the complete CodeBuddy conversation (text, thinking, every tool call
and its output) for "查看详情" and support.
"""
from __future__ import annotations

import json
from pathlib import Path

from .edit_harness import STATE, WORKSPACE

TOOL_LABELS = {
    'motion': '运行模板命令', 'motion_wait': '等待模板命令', 'transcript': '读取口播时间', 'inspect_media': '检查音视频',
    'report_progress': '进度说明', 'finish': '交付', 'Read': '阅读文件', 'Write': '写入文件', 'Edit': '修改文件',
    'MultiEdit': '修改文件', 'Glob': '查找文件', 'Grep': '搜索内容', 'LS': '查看目录', 'Bash': '运行命令',
    'PowerShell': '运行命令', 'TodoWrite': '整理步骤',
}
MAX_TEXT = 20000


def locate(directory, depth=4):
    """The harness state lives beside the render directory, possibly nested below the task folder."""
    directory = Path(directory)
    if (directory / STATE).is_file():
        return directory
    found = []
    pending = [(directory, 0)]
    while pending:
        folder, level = pending.pop()
        try:
            children = list(folder.iterdir())
        except OSError:
            continue
        for child in children:
            if child.name == STATE and child.is_file():
                found.append(child.parent)
            elif child.is_dir() and not child.is_symlink() and level < depth and child.name not in {WORKSPACE, 'inputs', 'node_modules'}:
                pending.append((child, level + 1))
    return max(found, key=lambda p: (p / STATE).stat().st_mtime) if found else None


def _jsonl(path):
    rows = []
    try:
        with Path(path).open('r', encoding='utf-8', errors='replace') as file:
            for line in file:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return rows


def _clip(value, limit=MAX_TEXT):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + f'\n…（共 {len(text)} 字，已截断显示，完整内容见故障资料）'


def _tool_name(name):
    if isinstance(name, str) and name.startswith('mcp__'):
        return name.split('__', 2)[-1]
    return name or ''


def conversation(path):
    items = []
    names = {}
    for event in _jsonl(path):
        kind = event.get('type')
        if kind == 'system' and event.get('subtype') == 'init':
            items.append({'type': 'system', 'text': f"会话开始 · 模型 {event.get('model', '')}"})
            continue
        if kind == 'result':
            usage = event.get('usage') or {}
            items.append({'type': 'result', 'error': bool(event.get('is_error')), 'text': _clip(str(event.get('result') or '')),
                          'usage': {k: usage.get(k) for k in ('input_tokens', 'output_tokens', 'cache_read_input_tokens') if k in usage},
                          'turns': event.get('num_turns'), 'duration_ms': event.get('duration_ms')})
            continue
        message = event.get('message') if isinstance(event.get('message'), dict) else {}
        for block in message.get('content') or []:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'text' and kind == 'assistant' and str(block.get('text', '')).strip():
                items.append({'type': 'text', 'text': _clip(block['text'])})
            elif block.get('type') == 'thinking' and str(block.get('thinking', '')).strip():
                items.append({'type': 'thinking', 'text': _clip(block['thinking'])})
            elif block.get('type') == 'tool_use':
                name = block.get('name', '')
                if name == 'DeferExecuteTool' and isinstance(block.get('input'), dict):
                    name = block['input'].get('toolName', name)
                name = _tool_name(name)
                names[block.get('id')] = name
                items.append({'type': 'tool_call', 'id': block.get('id'), 'tool': name, 'label': TOOL_LABELS.get(name, name),
                              'input': _clip(block.get('input') or {}, 6000)})
            elif block.get('type') == 'tool_result':
                content = block.get('content')
                if isinstance(content, list):
                    content = '\n'.join(str(part.get('text', '')) for part in content if isinstance(part, dict))
                items.append({'type': 'tool_result', 'id': block.get('tool_use_id'), 'tool': names.get(block.get('tool_use_id'), ''),
                              'error': bool(block.get('is_error')), 'output': _clip(content or '')})
    return items


def timeline(workspace):
    rows = []
    for event in _jsonl(Path(workspace) / 'events.jsonl'):
        if event.get('kind') == 'progress':
            rows.append({'t': event.get('t'), 'level': 'ai', 'message': event.get('message', '')})
        elif event.get('kind') == 'host':
            name = event.get('event')
            if name in {'command', 'command_ok', 'environment', 'session_start', 'delivered'}:
                rows.append({'t': event.get('t'), 'level': 'info', 'message': event.get('message', '')})
            elif name in {'command_failed', 'acceptance_failed'}:
                rows.append({'t': event.get('t'), 'level': 'retry', 'message': event.get('message', '') + '，AI 正在根据报错调整'})
            elif name == 'failed':
                rows.append({'t': event.get('t'), 'level': 'error', 'message': event.get('message', '')})
    return rows


def view(directory, *, detail=True):
    base = locate(directory)
    if base is None:
        return {'available': False}
    try:
        state = json.loads((base / STATE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'available': False}
    workspace = base / WORKSPACE
    sessions = []
    for record in state.get('sessions', []):
        row = {k: record.get(k) for k in ('attempt', 'model', 'resumed', 'started_at', 'finished_at', 'usage', 'stuck')}
        row['finished'] = bool(record.get('finished'))
        if detail:
            row['items'] = conversation(workspace / record.get('log', f"logs/session-{record.get('attempt')}.jsonl"))
        sessions.append(row)
    status = 'completed' if state.get('result') else 'failed' if state.get('last_failure') else 'running'
    return {'available': True, 'executor': state.get('executor'), 'status': status, 'usage': state.get('usage', {}),
            'failure': (state.get('last_failure') or {}).get('message'), 'timeline': timeline(workspace), 'sessions': sessions}
