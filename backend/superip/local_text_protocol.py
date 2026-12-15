"""Shared bounded framing and task budgets for cold and prepared text calls.

Wire bytes are not authored characters. JSON escaping can use twelve bytes for
one non-BMP character, and stream envelopes/snapshots add further overhead.
Only two complete records are queued; total wire/event budgets bound noisy
children independently of the caller's existing deadlines and cancellation.
"""
from dataclasses import dataclass
from queue import Full


@dataclass(frozen=True)
class OutputBudget:
    profile: str
    characters: int
    wire_bytes: int
    events: int

    @property
    def record_bytes(self):
        return self.characters * 12 + 128 * 1024


BUDGETS = {
    'connection': OutputBudget('connection', 4096, 4*1024**2, 10000),
    'text': OutputBudget('text', 128*1024, 32*1024**2, 100000),
    'plan': OutputBudget('plan', 1024*1024, 128*1024**2, 200000),
}
PLAN_TASKS = {'motiongit-content-plan', 'motiongit-helper-plan', 'motiongit-plan', 'talkcraft-parameters'}
PROFILE_ENV = 'SUPERIP_TEXT_OUTPUT_PROFILE'


def budget_for(task):
    return BUDGETS['plan' if task in PLAN_TASKS else 'connection' if task == 'connection' else 'text']


class LocalTextError(ValueError):
    def __init__(self, category, message):
        self.category = self.code = category
        self.details = {}
        super().__init__(message)


class TextOutputError(LocalTextError):
    MESSAGES = {
        'text_wire_limit': 'AI 返回的数据量超过本次处理上限，未取得完整结果，已有素材已保留。请减少内容或调整模型后重试。',
        'text_record_limit': 'AI 返回的单条数据过大，未取得完整结果，已有素材已保留。请减少内容或调整模型后重试。',
        'text_event_limit': 'AI 返回了过多流式消息，未取得完整结果，已有素材已保留。请调整模型后重试。',
        'text_body_limit': 'AI 生成内容超过本次任务可处理长度，已有素材已保留。请减少内容或分段制作。',
        'text_protocol_invalid': 'AI 返回的数据格式不完整，未继续制作，已有素材已保留，请重试。',
        'text_pipe_failed': 'AI 数据接收中断，未取得完整结果，已有素材已保留，请重试。',
        'text_result_incomplete': 'AI 未正常结束或未返回完整结果，已有素材已保留，请重试。',
        'text_unexpected_tool': 'AI 返回了非正文内容，已保留原稿，请重试。',
    }

    def __init__(self, category):
        super().__init__(category, self.MESSAGES[category])


def output_facts(value):
    """Allowlisted evidence, re-projected on export; no content/model/path fields."""
    if not isinstance(value, dict):
        return {}
    result = {k: value[k] for k in ('stdout_bytes', 'event_count', 'max_record_bytes', 'body_characters',
              'wire_limit_bytes', 'record_limit_bytes', 'body_limit_characters', 'event_limit')
              if type(value.get(k)) is int and 0 <= value[k] < 2**63}
    for key in ('terminal_seen', 'completed', 'output_limit_hit'):
        if type(value.get(key)) is bool:
            result[key] = value[key]
    if isinstance(value.get('output_profile'), str) and value['output_profile'] in BUDGETS:
        result['output_profile'] = value['output_profile']
    for key in ('failure_phase', 'timeout_phase'):
        if isinstance(value.get(key), str) and value[key] in {'startup', 'input', 'session_initialization', 'first_body', 'generation', 'total'}:
            result[key] = value[key]
    if isinstance(value.get('error_origin'), str) and value['error_origin'] in {*TextOutputError.MESSAGES, 'stream_eof', 'invalid_result', 'event_error'}:
        result['error_origin'] = value['error_origin']
    return result


def initial_metrics(budget):
    return dict(stdout_bytes=0, event_count=0, max_record_bytes=0, body_characters=0,
                output_profile=budget.profile, wire_limit_bytes=budget.wire_bytes,
                record_limit_bytes=budget.record_bytes, body_limit_characters=budget.characters,
                event_limit=budget.events, terminal_seen=False, output_limit_hit=False)


def read_records(stream, events, closed, budget, metrics):
    """Never queue a fragment as JSON. A sentinel preserves the failure category."""
    def put(value):
        while not closed.is_set():
            try:
                events.put(value, timeout=.1)
                return
            except Full:
                continue
    try:
        while not closed.is_set():
            # Read at most one byte past either limit, even on an unterminated line.
            remaining = budget.wire_bytes - metrics['stdout_bytes']
            line = stream.readline(min(budget.record_bytes, remaining) + 1)
            metrics['stdout_bytes'] += len(line)
            metrics['max_record_bytes'] = max(metrics['max_record_bytes'], len(line))
            if metrics['stdout_bytes'] > budget.wire_bytes:
                raise TextOutputError('text_wire_limit')
            if len(line) > budget.record_bytes:
                raise TextOutputError('text_record_limit')
            if line:
                metrics['event_count'] += 1
                if metrics['event_count'] > budget.events:
                    raise TextOutputError('text_event_limit')
            put(line)
            if not line:
                return
    except TextOutputError as exc:
        put(exc)
    except (OSError, ValueError):
        put(TextOutputError('text_pipe_failed'))
