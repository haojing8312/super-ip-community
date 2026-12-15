"""Extract draft tool arguments from real CLI deltas; never expose reasoning."""
import json
import re
from .local_text_protocol import BUDGETS, TextOutputError


class TextRewriteStream:
    """Only visible text; completed snapshots never duplicate streamed deltas."""
    def __init__(self, max_characters=None):
        self.text = ""
        self.thinking = False
        self.complete = False
        self.observed_characters = 0
        self.max_characters = BUDGETS['text'].characters if max_characters is None else max_characters

    def accept(self, text, *, append=False):
        self.observed_characters = len(text) + (len(self.text) if append else 0)
        if self.observed_characters > self.max_characters:
            raise TextOutputError('text_body_limit')
        self.text = self.text + text if append else text

    def feed(self, item):
        event = item.get("event", item)
        if not isinstance(event, dict):
            return
        delta = event.get("delta", {})
        if event.get("type") == "content_block_delta":
            if delta.get("type") == "text_delta":
                self.accept(str(delta.get("text", "")), append=True)
            elif delta.get("type") in ("thinking_delta", "reasoning_delta"):
                self.thinking = True
        if event.get("type") == "content_block_start":
            block = event.get("content_block", {})
            if block.get("type") in ("thinking", "reasoning"):
                self.thinking = True
            if block.get("type") == "tool_use":
                raise TextOutputError('text_unexpected_tool')
        if item.get("type") == "assistant":
            message = item.get("message", {})
            blocks = message.get("content", [])
            if any(block.get("type") == "tool_use" for block in blocks):
                raise TextOutputError('text_unexpected_tool')
            text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
            if text:
                if self.text and not text.startswith(self.text):
                    raise TextOutputError('text_protocol_invalid')
                self.accept(text)
            if message.get("stop_reason") in ("max_tokens", "length"):
                raise TextOutputError('text_result_incomplete')
        if event.get("type") == "message_delta" and delta.get("stop_reason") in ("max_tokens", "length"):
            raise TextOutputError('text_result_incomplete')
        if item.get("type") == "result" and item.get("subtype") == "success" and not item.get("is_error"):
            text = item.get("result")
            if isinstance(text, str) and text:
                if self.text and not text.startswith(self.text):
                    raise TextOutputError('text_protocol_invalid')
                self.accept(text)
            self.complete = True


def partial_body(raw):
    match = re.search(r'(?<!\\)"body"\s*:\s*"', raw)
    if not match:
        return None
    start = match.end()
    cursor = start
    while cursor < len(raw):
        if raw[cursor] == '"':
            break
        if raw[cursor] == '\\':
            if cursor + 1 >= len(raw):
                break
            size = 6 if raw[cursor + 1] == 'u' else 2
            if cursor + size > len(raw):
                break
            cursor += size
        else:
            cursor += 1
    try:
        # Complete only the enclosing string; incomplete escapes stay buffered.
        value = json.loads('"' + raw[start:cursor] + '"')
        return value.encode('utf-16', 'surrogatepass').decode('utf-16', 'ignore')[:30000]
    except (ValueError, UnicodeError):
        return None


class RewriteStream:
    def __init__(self):
        self.blocks = {}
        self.visible_text = ""

    def feed(self, item):
        event = item.get('event', item)
        if not isinstance(event, dict):
            return None
        kind = event.get('type')
        index = event.get('index', 0)
        if kind == 'message_start':
            self.blocks.clear()
            self.visible_text = ""
        if kind == 'content_block_delta' and event.get('delta', {}).get('type') == 'text_delta':
            self.visible_text = (self.visible_text + str(event['delta'].get('text', '')))[:131072]
            marker = '<spoken_script>'
            if marker in self.visible_text:
                body = self.visible_text.split(marker, 1)[1].split('</spoken_script>', 1)[0]
                # Hide an incomplete closing tag, including fragments split across deltas.
                tail = body.rfind('<')
                if tail >= 0 and '</spoken_script>'.startswith(body[tail:]):
                    body = body[:tail]
                return body[:30000]
        if kind == 'content_block_start':
            block = event.get('content_block', {})
            if block.get('type') == 'tool_use':
                self.blocks[index] = {'name': block.get('name', ''), 'raw': ''}
        if kind == 'content_block_delta' and index in self.blocks:
            delta = event.get('delta', {})
            if delta.get('type') != 'input_json_delta':
                return None
            block = self.blocks[index]
            block['raw'] = (block['raw'] + str(delta.get('partial_json', '')))[:262144]
            if 'video_copy_draft_submit' in block['name'] or (
                    block['name'] == 'DeferExecuteTool' and 'video_copy_draft_submit' in block['raw']):
                return partial_body(block['raw'])
        if item.get('type') == 'assistant':
            for block in item.get('message', {}).get('content', []):
                if block.get('type') != 'tool_use':
                    continue
                raw = json.dumps(block.get('input', {}), ensure_ascii=False)
                if 'video_copy_draft_submit' in block.get('name', '') or (
                        block.get('name') == 'DeferExecuteTool' and 'video_copy_draft_submit' in raw):
                    return partial_body(raw)
        return None
