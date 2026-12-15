"""Observe actual local stages and model events without storing reasoning text."""
import json
import re
import time
import logging
from pathlib import Path
from threading import RLock

from .rewrite_stream import TextRewriteStream

logger = logging.getLogger(__name__)


class ModelTiming:
    def __init__(self):
        self.started = time.monotonic()
        self.stream = TextRewriteStream()
        self.first_event = self.first_text = None
        self.thinking = 0
        self.models = set()
        self.offset = 0
        self.pending = b''
        self.evidence = None

    def feed(self, event):
        if not isinstance(event, dict):
            return
        if self.evidence is not None:
            self.evidence.feed(event)
        elapsed = round(time.monotonic() - self.started, 3)
        if self.first_event is None:
            self.first_event = elapsed
        message = event.get('message') or {}
        model = event.get('model') or (message.get('model') if isinstance(message, dict) else None)
        if isinstance(model, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}', model):
            self.models.add(model)
        inner = event.get('event', event)
        delta = inner.get('delta') if isinstance(inner, dict) else None
        if isinstance(delta, dict):
            self.thinking += len(str(delta.get('thinking', delta.get('reasoning', ''))))
        self.stream.feed(event)
        if self.stream.text and self.first_text is None:
            self.first_text = elapsed

    def read_path(self, path):
        path = Path(path)
        if not path.is_file():
            return
        with path.open('rb') as stream:
            stream.seek(self.offset)
            chunk = stream.read(2 * 1024 * 1024)
        self.offset += len(chunk)
        self.pending += chunk
        while b'\n' in self.pending:
            line, self.pending = self.pending.split(b'\n', 1)
            try:
                self.feed(json.loads(line))
            except (ValueError, UnicodeError):
                if self.evidence is not None:
                    self.evidence.invalid_record()
                continue

    def result(self):
        return {'first_event_seconds': self.first_event, 'first_text_seconds': self.first_text,
                'thinking_characters': self.thinking, 'reported_models': sorted(self.models),
                'duration_seconds': round(time.monotonic() - self.started, 3)}


def redact_thinking_file(path):
    """Keep visible output/debug events; retain no model reasoning content."""
    path = Path(path)
    if not path.is_file():
        return
    lines = []
    for line in path.read_bytes().splitlines():
        try:
            item = json.loads(line)
        except (ValueError, UnicodeError):
            lines.append(line.decode('utf-8', errors='replace'))
            continue
        if not isinstance(item, dict):
            continue
        inner = item.get('event', item)
        if isinstance(inner, dict):
            block = inner.get('content_block')
            if isinstance(block, dict) and block.get('type') in {'thinking', 'reasoning', 'redacted_thinking'}:
                inner['content_block'] = {'type': block['type']}
            delta = inner.get('delta')
            if isinstance(delta, dict):
                for key in ('thinking', 'reasoning', 'signature'):
                    delta.pop(key, None)
        message = item.get('message')
        if isinstance(message, dict) and isinstance(message.get('content'), list):
            message['content'] = [block for block in message['content'] if not isinstance(block, dict)
                                  or block.get('type') not in {'thinking', 'redacted_thinking', 'reasoning'}]
        lines.append(json.dumps(item, ensure_ascii=False))
    path.write_text('\n'.join(lines)+'\n', encoding='utf-8')


class StageTiming:
    def __init__(self, path):
        self.path = Path(path)
        self.started = self.changed = time.monotonic()
        self.stage = None
        self.seconds = {}
        self.lock = RLock()

    def transition(self, stage):
        with self.lock:
            now = time.monotonic()
            if stage != self.stage:
                if self.stage:
                    self.seconds[self.stage] = self.seconds.get(self.stage, 0) + now - self.changed
                self.stage, self.changed = stage, now
                from .diagnostics.events import emit, path_context
                emit('stage_changed', **{**path_context(self.path.parent), 'stage': stage, 'component': 'editing'})
            self.save(now)

    def save(self, now=None):
        with self.lock:
            now = time.monotonic() if now is None else now
            seconds = dict(self.seconds)
            if self.stage:
                seconds[self.stage] = seconds.get(self.stage, 0) + now - self.changed
            value = {'elapsed_seconds': round(now - self.started, 3),
                     'stages_seconds': {key: round(value, 3) for key, value in seconds.items()}}
            try:
                temporary = self.path.with_suffix('.tmp')
                temporary.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
                temporary.replace(self.path)
            except OSError:
                logger.warning('Could not write stage timing')
            return value
