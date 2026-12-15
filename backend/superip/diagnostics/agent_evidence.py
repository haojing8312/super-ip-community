"""Always-on, content-free AI/tool evidence, shared by capture and legacy export.

No prompts, tool arguments, documents, model prose, or reasoning are retained.
Tool failures retain bounded technical exception excerpts and fixed categories.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import threading
import time
import uuid

from .error_details import error_excerpt, process_failure_details
from .event_schema import utc_now
from .projection import exit_details, timestamp
from .safe_io import safe_path

MAX_CALLS = 256
MAX_STREAM = 64 * 1024**2
LABEL = re.compile(r'[A-Za-z0-9_.:/-]{1,128}\Z')
SIGNALS = {
    'tool_disconnected': r'\[MCP\].*(?:Not connected|Connection closed)|MCP.*connection.*(?:failed|closed)',
    'tool_unavailable': r'unknown tool|tool.*not found|no tools available|工具.*(?:不可用|未找到)',
    'permission_denied': r'permission denied|not allowed|not permitted|权限不足|无权',
    'authentication': r'unauthorized|invalid.?api.?key|authentication.?failed|authentication required|not logged in|please.*(?:/login|sign in)|请先登录|未登录|登录失效',
    'quota': r'insufficient.*(?:credits|quota|balance)|quota exceeded|余额不足|额度(?:不足|已用尽|用尽|耗尽)|购买加量包.*更多额度',
    'rate_limit': r'rate.limit|too many requests',
    'network': r'ECONNREFUSED|ENOTFOUND|ETIMEDOUT|fetch failed|connection reset',
    'timeout': r'timed out|timeout|超时',
}


def label(value):
    if not isinstance(value, str) or not LABEL.fullmatch(value) or '://' in value or re.match(r'^[A-Za-z]:/', value):
        return 'unknown'
    return re.sub(r'talkcraft_[a-f0-9]{12}', 'talkcraft', value)


def failure_text(value):
    # Bounded before parsing; no generic serialisation of the whole event.
    if isinstance(value, list):
        text = '\n'.join(str(x.get('text', x.get('message', '')))[:4000] if isinstance(x, dict) else str(x)[:4000]
                         for x in value[:16])
    elif isinstance(value, dict):
        text = str(value.get('message', ''))[:8000]
    else:
        text = str(value or '')[:8000]
    return {'categories': [code for code, pattern in SIGNALS.items() if re.search(pattern, text, re.I)],
            'error': error_excerpt(text)}


def terminal_failure(event):
    """Read only designated error fields, never model result/prose or tool inputs."""
    values = []
    def collect(value, depth=0):
        if depth > 3 or len(values) >= 32:
            return
        if isinstance(value, str):
            values.append(value[:4000])
        elif isinstance(value, list):
            for item in value[:16]:
                collect(item, depth + 1)
        elif isinstance(value, dict):
            for key in ('message', 'text', 'error', 'code', 'category'):
                if key in value:
                    collect(value[key], depth + 1)
    for field in ('errors', 'error', 'errors_info'):
        collect(event.get(field))
    evidence = failure_text('\n'.join(values)[:8000])
    statuses = [event, event.get('error'), *(event.get('errors_info') if isinstance(event.get('errors_info'), list) else [])]
    for value in statuses[:18]:
        if isinstance(value, dict):
            status = value.get('status', value.get('statusCode'))
            if type(status) is int and 100 <= status <= 599:
                evidence['http_status'] = status
                break
    if not evidence['error']['error_observed'] and evidence['categories']:
        # Plain provider messages often have no exception heading. Export a
        # fixed useful reason, never arbitrary server text or credentials.
        evidence['error'] = error_excerpt('ProviderError: ' + ', '.join(evidence['categories']))
    return evidence


def project_snapshot(value):
    """Revalidate persisted evidence at the export boundary."""
    if not isinstance(value, dict) or value.get('schema') != 1:
        return None
    out = {'schema': 1, 'policy': 'agent_evidence_v1', 'calls': [], 'servers': [], 'counters': {}}
    out['server_events'] = [{'name': label(s.get('name')), 'status': label(s.get('status'))}
                            for s in value.get('server_events', [])[-64:] if isinstance(s, dict)] if isinstance(value.get('server_events'), list) else []
    for key in ('provider', 'requested_model', 'finish_reason', 'status', 'termination_code'):
        out[key] = label(value.get(key))
    for key in ('started_at', 'updated_at', 'finished_at'):
        if timestamp(value.get(key)):
            out[key] = value[key]
    for key in ('attempt', 'duration_ms', 'parse_errors', 'omitted_calls', 'omitted_errors', 'write_failures', 'write_pending', 'write_retries', 'source_bytes', 'num_turns'):
        if type(value.get(key)) is int and 0 <= value[key] < 2**63:
            out[key] = value[key]
    for key in ('initialized', 'terminal_seen', 'process_finished', 'tools_expected', 'source_truncated'):
        out[key] = value.get(key) is True
    out['capture_mode'] = 'legacy_projection' if value.get('capture_mode') == 'legacy_projection' else 'live'
    out.update(exit_details(value.get('exit_code')))
    out['models'] = [label(v) for v in value.get('models', [])[:16]] if isinstance(value.get('models'), list) else []
    out['available_tools'] = [label(v) for v in value.get('available_tools', [])[:128]] if isinstance(value.get('available_tools'), list) else []
    out['denied_tools'] = [label(v) for v in value.get('denied_tools', [])[:32]] if isinstance(value.get('denied_tools'), list) else []
    out['protocol_tools'] = [label(v) for v in value.get('protocol_tools', [])[:16]] if isinstance(value.get('protocol_tools'), list) else []
    for key in ('events', 'tool_calls', 'tool_results', 'tool_errors', 'assistant_messages', 'text_characters', 'permission_denials', 'unexecuted_protocol_messages'):
        number = value.get('counters', {}).get(key) if isinstance(value.get('counters'), dict) else None
        if type(number) is int and 0 <= number < 2**63:
            out['counters'][key] = number
    for item in value.get('servers', [])[:32] if isinstance(value.get('servers'), list) else []:
        if isinstance(item, dict):
            out['servers'].append({'name': label(item.get('name')), 'status': label(item.get('status'))})
    for item in value.get('calls', [])[:MAX_CALLS] if isinstance(value.get('calls'), list) else []:
        if not isinstance(item, dict):
            continue
        row = {key: label(item.get(key)) for key in ('id', 'name', 'status')}
        if item.get('target'):
            row['target'] = label(item['target'])
        for key in ('started_at', 'finished_at'):
            if timestamp(item.get(key)):
                row[key] = item[key]
        for key in ('duration_ms', 'result_bytes'):
            if type(item.get(key)) is int and 0 <= item[key] < 2**63:
                row[key] = item[key]
        if isinstance(item.get('error'), dict):
            row['error'] = process_failure_details({'error': item['error']}).get('error', {})
            row['error']['errors'] = [{**e, 'message': e.get('message', '')[:512]} for e in row['error'].get('errors', [])[-3:]]
            row['error']['frames'] = [f[:256] for f in row['error'].get('frames', [])[-4:]]
        row['categories'] = [v for v in item.get('categories', []) if isinstance(v, str) and v in SIGNALS][:16] if isinstance(item.get('categories'), list) else []
        out['calls'].append(row)
    for field in ('terminal_error', 'controller_error'):
        terminal = value.get(field)
        if isinstance(terminal, dict):
            out[field] = {'error': process_failure_details({'error': terminal.get('error')}).get('error', {}),
                         'categories': [v for v in terminal.get('categories', []) if isinstance(v, str) and v in SIGNALS][:16] if isinstance(terminal.get('categories'), list) else []}
            if type(terminal.get('http_status')) is int and 100 <= terminal['http_status'] <= 599:
                out[field]['http_status'] = terminal['http_status']
            out[field]['error']['errors'] = [{**e, 'message': e.get('message', '')[:512]} for e in out[field]['error'].get('errors', [])[-3:]]
            out[field]['error']['frames'] = [f[:256] for f in out[field]['error'].get('frames', [])[-4:]]
    out['findings'] = []
    if out['counters'].get('unexecuted_protocol_messages'):
        out['findings'].append('unexecuted_tool_protocol')
    if out['tools_expected'] and out['terminal_seen'] and not out['counters'].get('tool_calls'):
        out['findings'].append('completed_without_tool_calls')
    if out['counters'].get('tool_errors'):
        out['findings'].append('tool_errors_observed')
    if out['counters'].get('permission_denials'):
        out['findings'].append('tool_permission_denied')
    if not out['terminal_seen']:
        out['findings'].append('terminal_result_not_observed')
    if any(c['status'] == 'started' for c in out['calls']):
        out['findings'].append('tool_result_not_observed')
    return out


class AgentEvidence:
    def __init__(self, directory=None, *, attempt=1, model='', provider='codebuddy', tools_expected=False, log=None, kind='agent', owner=None):
        self.directory = Path(directory).absolute() if directory is not None else None
        if kind not in {'agent', 'tool'}:
            raise ValueError('invalid evidence kind')
        self.identifier = uuid.uuid4().hex
        self.path = self.directory / f'{kind}-evidence-{self.identifier}.json' if self.directory else None
        self.owner = owner
        self.store_path = None
        self.log = log
        self.clock = time.monotonic()
        self.lock = threading.RLock()
        self.calls = {}
        self.call_clocks = {}
        self.value = {'schema': 1, 'provider': provider, 'requested_model': model,
                      'attempt': attempt, 'started_at': utc_now(), 'status': 'running',
                      'tools_expected': tools_expected, 'models': [], 'available_tools': [],
                      'servers': [], 'server_events': [], 'calls': [], 'counters': Counter(), 'parse_errors': 0,
                      'omitted_calls': 0, 'omitted_errors': 0, 'write_failures': 0, 'write_pending': 0, 'write_retries': 0}
        self.save()

    def feed(self, event):
        try:
            with self.lock:
                if not isinstance(event, dict):
                    self.value['parse_errors'] += 1
                    return
                counts = self.value['counters']
                counts['events'] += 1
                message = event.get('message') if isinstance(event.get('message'), dict) else {}
                model = event.get('model') or message.get('model')
                if model and label(model) not in self.value['models'] and len(self.value['models']) < 16:
                    self.value['models'].append(label(model))
                usage = event.get('modelUsage')
                if isinstance(usage, dict):
                    for name in list(usage)[:16]:
                        if label(name) not in self.value['models'] and len(self.value['models']) < 16:
                            self.value['models'].append(label(name))
                kind = event.get('type')
                important = False
                if kind == 'system' and event.get('subtype') == 'init':
                    self.value['initialized'] = True
                    self.value['available_tools'] = [label(v) for v in event.get('tools', [])[:128]] if isinstance(event.get('tools'), list) else []
                    self.value['servers'] = []
                    for field in ('mcp_servers', 'mcp_servers_unavailable'):
                        self.value['servers'].extend({'name': label(x.get('name')), 'status': label(x.get('status'))}
                                                    for x in event.get(field, [])[:32] if isinstance(x, dict)) if isinstance(event.get(field), list) else None
                    self.value['server_events'].extend(self.value['servers'])
                    self.value['server_events'] = self.value['server_events'][-64:]
                    important = True
                if kind == 'system' and event.get('subtype') == 'mcp_status' and event.get('name'):
                    name = label(event['name'])
                    self.value['servers'] = [s for s in self.value['servers'] if s['name'] != name] + [{'name': name, 'status': label(event.get('state'))}]
                    self.value['server_events'] = (self.value['server_events'] + [{'name': name, 'status': label(event.get('state'))}])[-64:]
                    important = True
                if kind == 'assistant':
                    counts['assistant_messages'] += 1
                blocks = message.get('content', [])
                for block in blocks[:256] if isinstance(blocks, list) else []:
                    if not isinstance(block, dict):
                        continue
                    if block.get('type') == 'text' and kind == 'assistant':
                        counts['text_characters'] += len(str(block.get('text', '')))
                        if self._protocol_text(block.get('text')):
                            important = True
                    if block.get('type') in {'tool_use', 'tool_result'}:
                        self._tool(block)
                        important = True
                if kind in {'result', 'turn.completed', 'turn.failed', 'error'}:
                    self._protocol_text(event.get('result'))
                    self.value.update(terminal_seen=True, finish_reason=label(event.get('subtype') or kind),
                                      status='failed' if event.get('is_error') or kind in {'turn.failed', 'error'} else 'succeeded')
                    errors = event.get('errors') or event.get('error') or event.get('errors_info')
                    if type(event.get('num_turns')) is int:
                        self.value['num_turns'] = event['num_turns']
                    if errors:
                        self.value['terminal_error'] = terminal_failure(event)
                    denials = event.get('permission_denials')
                    if isinstance(denials, list):
                        counts['permission_denials'] += len(denials)
                        self.value['denied_tools'] = [label(row.get('tool_name')) for row in denials[:32] if isinstance(row, dict)]
                    important = True
                if important:
                    self.save()
        except Exception:
            self.value['parse_errors'] += 1

    def _protocol_text(self, value):
        from ..editing_agent_protocol import UNEXECUTED_TOOL_TEXT
        if not isinstance(value, str) or not UNEXECUTED_TOOL_TEXT.search(value):
            return False
        self.value['counters']['unexecuted_protocol_messages'] += 1
        names = self.value.setdefault('protocol_tools', [])
        for name in re.findall(r'invoke\s+name=["\']([A-Za-z0-9_.:-]{1,128})["\']', value[:65536]):
            if label(name) not in names and len(names) < 16:
                names.append(label(name))
        return True

    def invalid_record(self, *, truncated=False):
        with self.lock:
            self.value['parse_errors'] += 1
            if truncated:
                self.value['source_truncated'] = True
            self.save()

    def _tool(self, block):
        identifier = block.get('id') if block.get('type') == 'tool_use' else block.get('tool_use_id')
        key = hashlib.sha256(str(identifier or 'unmatched').encode()).hexdigest()[:24]
        counts = self.value['counters']
        if block.get('type') == 'tool_use':
            if key in self.calls:
                return
            counts['tool_calls'] += 1
            row = {'id': key, 'name': label(block.get('name')), 'status': 'started', 'started_at': utc_now()}
            if block.get('name') == 'DeferExecuteTool' and isinstance(block.get('input'), dict):
                row['target'] = label(block['input'].get('toolName'))
            self.call_clocks[key] = time.monotonic()
        else:
            counts['tool_results'] += 1
            row = self.calls.get(key, {'id': key, 'name': 'unknown'})
            failed = block.get('is_error') is True or block.get('isError') is True
            row.update(status='failed' if failed else 'succeeded', finished_at=utc_now())
            if key in self.call_clocks:
                row['duration_ms'] = round((time.monotonic() - self.call_clocks.pop(key)) * 1000)
            if failed:
                counts['tool_errors'] += 1
                row.update(failure_text(block.get('content')))
            else:
                target = row.get('target') or row.get('name', '')
                if target.startswith('mcp__') and len(target.split('__', 2)) == 3:
                    server = target.split('__', 2)[1]
                    state = {'name': server, 'status': 'connected'}
                    self.value['servers'] = [s for s in self.value['servers'] if s['name'] != server] + [state]
                    self.value['server_events'] = (self.value['server_events'] + [state])[-64:]
        self.calls[key] = row
        if len(self.calls) > MAX_CALLS:
            victim = next((k for k, v in self.calls.items() if v['status'] == 'succeeded'), next(iter(self.calls)))
            if self.calls.pop(victim)['status'] != 'succeeded':
                self.value['omitted_errors'] += 1
            self.call_clocks.pop(victim, None)
            self.value['omitted_calls'] += 1

    def finish(self, *, exit_code=None, error=None):
        with self.lock:
            self.value.update(process_finished=True, finished_at=utc_now(), exit_code=exit_code)
            if error is not None:
                self.value['status'] = 'failed'
                self.value['termination_code'] = label(getattr(error, 'code', None))
                self.value['controller_error'] = failure_text(type(error).__name__ + ': ' + str(error))
                if not self.value.get('terminal_error'):
                    self.value['terminal_error'] = self.value['controller_error']
            elif type(exit_code) is int and exit_code != 0:
                self.value['status'] = 'failed'
            elif not self.value.get('terminal_seen'):
                self.value['status'] = 'interrupted' if exit_code is None else 'failed'
            self.save()
            try:
                from .events import emit, path_context
                fields = path_context(self.directory) if self.directory else {}
                if self.owner is not None:
                    from .context import owner_key
                    fields['owner_key'] = owner_key(self.owner)
                target = self.log.record if self.log is not None else emit
                summary = self.snapshot()
                # The full journal is a separate task artifact. A compact copy
                # keeps failures visible to ordinary account/machine exports.
                summary['calls'] = [c for c in summary['calls'] if c['status'] == 'failed'][-2:]
                for call in summary['calls']:
                    call['error'] = {'errors': call.get('error', {}).get('errors', [])[-1:], 'frames': []}
                summary['omitted_calls'] = max(summary.get('omitted_calls', 0), summary['counters'].get('tool_calls', 0)-len(summary['calls']))
                for field, limit in (('available_tools', 16), ('models', 4), ('servers', 4), ('server_events', 4)):
                    summary[field] = summary[field][:limit]
                target('agent_execution_finished', **{**fields, 'component': 'agent', 'status': self.value.get('status'),
                       'severity': 'error' if summary['counters'].get('tool_errors') else 'info',
                       'agent_evidence': summary})
            except Exception:
                self.value['write_failures'] += 1

    def snapshot(self):
        return project_snapshot({**self.value, 'calls': list(self.calls.values()),
                                 'duration_ms': round((time.monotonic() - self.clock) * 1000)})

    def save(self):
        self.value['updated_at'] = utc_now()
        # Each snapshot contains the cumulative call/error history. A later
        # successful snapshot repairs a missed intermediate write. Historical
        # failures stay visible, but are not permanent missing-evidence flags.
        self.value['write_pending'] = 0
        def write(operation):
            from .quota import QuotaUnavailable
            deadline = time.perf_counter() + .3
            while True:
                try:
                    return operation()
                except (OSError, QuotaUnavailable) as exc:
                    transient = (isinstance(exc, QuotaUnavailable) and str(exc) == 'busy') or getattr(exc, 'winerror', None) in (32, 33)
                    if not transient or time.perf_counter() >= deadline:
                        raise
                    self.value['write_retries'] += 1
                    time.sleep(.02)
        if self.directory is not None:
            try:
                from .execution_store import persist
                write(lambda: persist(self))
            except Exception:
                self.value['write_failures'] += 1
                self.value['write_pending'] += 1
        if self.path is None:
            return
        temporary = self.path.with_suffix('.tmp')
        try:
            if not safe_path(self.directory, self.path) or not safe_path(self.directory, temporary):
                raise OSError('unsafe diagnostic path')
            def local_write():
                temporary.write_text(json.dumps(self.snapshot(), ensure_ascii=False), encoding='utf-8')
                temporary.replace(self.path)
            write(local_write)
        except OSError:
            self.value['write_failures'] += 1
            self.value['write_pending'] += 1


def read_agent_stream(root, path, *, tools_expected=False, max_bytes=MAX_STREAM):
    """Recover existing old tasks automatically; bounded stream, never tail-only JSON."""
    if not safe_path(root, path):
        return None, {'status': 'unsafe_path'}
    trace = AgentEvidence(tools_expected=tools_expected)
    trace.value['capture_mode'] = 'legacy_projection'
    size = read = 0
    try:
        with path.open('rb') as stream:
            import os
            size = os.fstat(stream.fileno()).st_size
            while read < max_bytes:
                line = stream.readline(min(1024**2 + 1, max_bytes - read))
                if not line:
                    break
                read += len(line)
                if len(line) > 1024**2:
                    trace.value['parse_errors'] += 1
                    # Consume the remainder, never parse an interior JSON fragment.
                    while line and not line.endswith(b'\n') and read < max_bytes:
                        line = stream.readline(min(1024**2, max_bytes-read)); read += len(line)
                    continue
                try:
                    trace.feed(json.loads(line))
                except (ValueError, UnicodeError):
                    trace.value['parse_errors'] += 1
    except FileNotFoundError:
        return None, {'status': 'missing'}
    except OSError:
        return None, {'status': 'unreadable'}
    trace.value.update(source_bytes=size, source_truncated=read < size)
    result = trace.snapshot()
    # Export-time parsing cannot reconstruct execution time. Never invent it.
    for key in ('started_at', 'updated_at', 'finished_at', 'duration_ms'):
        result.pop(key, None)
    for call in result['calls']:
        for key in ('started_at', 'finished_at', 'duration_ms'):
            call.pop(key, None)
    return result, {'status': 'truncated' if read < size else 'collected', 'source_bytes': size, 'read_bytes': read,
                              'parse_errors': trace.value['parse_errors'], 'legacy_projection': True}


def read_agent_document(root, path):
    """Legacy reviewer --output-format=json, not arbitrary project JSON."""
    from .safe_io import read_tail
    raw, info = read_tail(root, path, 1024**2)
    if raw is None or info['status'] == 'truncated':
        return None, info
    try:
        value = json.loads(raw)
        if not isinstance(value, (dict, list)):
            raise ValueError()
    except (ValueError, UnicodeError):
        return None, {**info, 'status': 'invalid_format'}
    trace = AgentEvidence(tools_expected=True)
    trace.value['capture_mode'] = 'legacy_projection'
    records = value if isinstance(value, list) else [value]
    for item in records[:2048]:
        if isinstance(item, dict) and 'type' not in item and isinstance(item.get('result'), str):
            item = {**item, 'type': 'result'}
        trace.feed(item)
    result = trace.snapshot()
    for key in ('started_at', 'updated_at', 'finished_at', 'duration_ms'):
        result.pop(key, None)
    for call in result['calls']:
        for key in ('started_at', 'finished_at', 'duration_ms'):
            call.pop(key, None)
    return result, {**info, 'legacy_projection': True, 'status': 'truncated' if len(records)>2048 else 'collected'}
