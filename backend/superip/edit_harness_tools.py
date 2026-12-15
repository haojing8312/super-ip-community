"""Task-scoped tool host for the full-harness MotionGit executor.

The agent works with ordinary file tools inside its task workspace. Template
commands still execute through the host's verified runtime (package integrity,
dependency gateway, toolchain PATH), so the agent gets MotionGit's native
`motion run ...` semantics and the complete raw output of every command.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import threading
import time

from .media_runner import MediaFailure

OPERATIONS = ('contract', 'capabilities', 'setup', 'check-params', 'plan', 'prepare', 'preview', 'render', 'doctor')
WAIT_SECONDS = 240
LOG_TAIL = 24000
REPEAT_LIMIT = 5


def split_command(command):
    """Accept the guide's own spelling: `motion run <pkg> --instance X plan ...`."""
    if isinstance(command, list):
        tokens = [str(item) for item in command]
    else:
        text = str(command or '').strip()
        try:
            tokens = shlex.split(text, posix=os.name != 'nt' or '"' not in text and "'" not in text)
        except ValueError:
            tokens = text.split()
        tokens = [token.strip('"').strip("'") if os.name == 'nt' else token for token in tokens]
    while tokens and (tokens[0] in {'node', 'motion', 'python', 'python3'} or tokens[0].replace('\\', '/').endswith('assistant/motion.mjs')):
        tokens = tokens[1:]
    if tokens[:1] == ['run']:
        tokens = tokens[1:]
    operation, workflow, args, index = None, None, [], 0
    while index < len(tokens):
        token = tokens[index]
        if operation is None:
            if token in {'--instance', '--cache'} and index + 1 < len(tokens):
                index += 2
                continue
            if token == '--workflow' and index + 1 < len(tokens):
                workflow = tokens[index + 1]
                index += 2
                continue
            if token in OPERATIONS:
                operation = token
            # Anything else before the operation is the package placeholder.
            index += 1
            continue
        if token in {'--instance', '--cache'} and index + 1 < len(tokens):
            index += 2
            continue
        if token == '--workflow' and index + 1 < len(tokens) and operation == 'contract':
            workflow = tokens[index + 1]
            index += 2
            continue
        args.append(token)
        index += 1
    if operation is None:
        raise ValueError('没有识别到模板操作。可用操作：' + ', '.join(OPERATIONS))
    return operation, workflow, args


def resolve_args(args, workspace, instance):
    """Make relative path arguments absolute inside the workspace; keep options and values."""
    result = []
    workspace = Path(workspace).resolve()
    aliases = {'<instance>': instance, '<inputs>': instance / 'inputs', '<params.json>': instance / 'parameters.json',
               '<instance/plan>': instance / 'plan', '<instance/project>': instance / 'project',
               '<instance/video.mp4>': instance / 'video.mp4'}
    for token in args:
        if token in aliases:
            result.append(str(Path(aliases[token]).resolve()))
            continue
        if token.startswith(('-', '@')) or '<' in token or re.fullmatch(r'[\d.,:\[\]\s-]+', token) or token in {'zh', 'en'}:
            result.append(token)
            continue
        candidate = Path(token)
        if not candidate.is_absolute():
            candidate = workspace / candidate
        resolved = candidate.resolve()
        if ('/' in token or '\\' in token or '.' in Path(token).name or resolved.exists()) and resolved.is_relative_to(workspace):
            result.append(str(resolved))
        elif candidate.is_absolute() and not resolved.is_relative_to(workspace) and ('/' in token or '\\' in token):
            raise ValueError(f'路径必须位于本任务工作区内：{token}')
        else:
            result.append(token)
    return result


def _tail(path, limit=LOG_TAIL):
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ''
    text = data.decode('utf-8', errors='replace')
    return text if len(text) <= limit else '…（前文省略，完整日志见 log_file）\n' + text[-limit:]


class HarnessTools:
    """Executes one template operation at a time; every request is journaled."""

    def __init__(self, executor):
        self.executor = executor
        self.context = copy_context()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='harness-motion')
        self.lock = threading.Lock()
        self.operations = {}
        self.running = None
        self.failures = {}
        self.last_activity = time.monotonic()
        self.finished = None
        self.stuck = None

    def touch(self):
        self.last_activity = time.monotonic()

    def busy(self):
        with self.lock:
            return self.running is not None

    # -- dispatch -------------------------------------------------------
    def dispatch(self, value):
        self.touch()
        action = value.get('action')
        handler = {
            'motion': self.motion, 'wait': self.wait, 'transcript': self.transcript, 'inspect_media': self.inspect_media,
            'progress': self.progress, 'finish': self.finish, 'community_layout': self.community_layout,
        }.get(action)
        if handler is None:
            return {'ok': False, 'error': 'unknown_action'}
        try:
            result = handler(value)
        except ValueError as exc:
            result = {'ok': False, 'error': str(exc)}
        self.executor.journal('tool', {'action': action, 'request': _brief(value), 'response': _brief(result)})
        return result

    def community_layout(self, value):
        from .community_runtime.templates import save_layout
        with self.lock:
            if self.running or self.finished:
                return {'ok': False, 'error': '当前命令尚未完成或已交付'}
            return save_layout(self.executor, value.get('parameters'))

    def motion(self, value):
        operation, workflow, args = split_command(value.get('command'))
        if value.get('workflow'):
            workflow = str(value['workflow'])
        if operation == 'new':
            return {'ok': False, 'error': '制作实例已经由宿主创建好，请直接使用 instance/ 目录。'}
        args = resolve_args(args, self.executor.workspace, self.executor.instance)
        with self.lock:
            if self.running:
                return {'ok': False, 'error': '上一条模板命令仍在运行，请先调用 motion_wait。', 'operation_id': self.running}
            identifier = secrets.token_hex(8)
            self.running = identifier
            self.operations[identifier] = self.pool.submit(self.context.copy().run, self._execute, identifier, operation, workflow, args)
        return self._await(identifier, WAIT_SECONDS)

    def wait(self, value):
        identifier = str(value.get('operation_id') or '')
        if identifier not in self.operations:
            return {'ok': False, 'error': '未知的 operation_id'}
        return self._await(identifier, max(5, min(WAIT_SECONDS, float(value.get('wait_seconds') or WAIT_SECONDS))))

    def _await(self, identifier, seconds):
        future = self.operations[identifier]
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if future.done():
                return future.result()
            time.sleep(.5)
            self.touch()
        return {'ok': None, 'status': 'running', 'operation_id': identifier,
                'next': '命令仍在运行（渲染可能需要较长时间）。调用 motion_wait 继续等待，不要重复启动同一命令。'}

    def _execute(self, identifier, operation, workflow, args):
        executor = self.executor
        started = time.time()
        label = {'contract': '读取模板合同', 'capabilities': '读取模板能力', 'setup': '准备模板组件', 'check-params': '检查剪辑参数',
                 'plan': '规划剪辑画面', 'prepare': '准备画面素材', 'preview': '生成预览画面', 'render': '渲染视频',
                 'doctor': '检查模板环境'}[operation]
        executor.host_event('command', label, {'operation': operation, 'args': args})
        before = set(executor.directory.glob(operation + '-*.log'))
        try:
            result = executor.runtime.call(operation, *args, instance=executor.instance, workflow=workflow,
                                           timeout=executor.command_timeout(operation), allow_plain=True)
            logs = sorted(set(executor.directory.glob(operation + '-*.log')) - before, key=lambda p: p.stat().st_mtime)
            response = {'ok': True, 'operation': operation, 'result': result,
                        'log_file': _relative(logs[-1], executor) if logs else None,
                        'output': _tail(logs[-1], 6000) if logs else '', 'seconds': round(time.time() - started, 1)}
            self.failures.pop((operation, tuple(args)), None)
            executor.host_event('command_ok', label + '完成', {'operation': operation})
            return response
        except MediaFailure as failure:
            if failure.code == 'cancelled' or executor.stop.is_set():
                return {'ok': False, 'operation': operation, 'code': 'cancelled', 'error': '任务已停止。'}
            log = failure.details.get('native_log')
            log_path = executor.directory / log if log else None
            raw = _tail(log_path) if log_path else ''
            first = next((line for line in raw.splitlines() if re.search(r'error|failed|invalid|must|required|不|错误|失败', line, re.I)), raw[:200])
            key = (operation, tuple(args))
            signature = hashlib.sha256(first.encode('utf-8', 'replace')).hexdigest()[:16]
            history = self.failures.setdefault(key, [])
            history.append(signature)
            repeated = sum(1 for item in history if item == signature)
            response = {'ok': False, 'operation': operation, 'code': failure.code, 'host_message': failure.message,
                        'output': raw or failure.message, 'log_file': _relative(log_path, executor) if log_path else None,
                        'environment_problem': executor.environment_code(failure.code),
                        'seconds': round(time.time() - started, 1)}
            if response['environment_problem']:
                response['next'] = ('这是运行环境问题（不是参数问题），不要修改参数重试。调用 finish(status="environment_error") 并说明原因，'
                                    '宿主会修复环境后让你继续。')
            elif repeated >= REPEAT_LIMIT:
                self.stuck = {'operation': operation, 'error': first[:500], 'repeated': repeated}
                response['next'] = (f'同一命令以相同错误失败了 {repeated} 次。不要再原样重试：换一种参数或方案；'
                                    '如果确认此模板无法完成本次素材，调用 finish(status="cannot_complete") 并写明原因。')
            else:
                response['next'] = '阅读完整输出（必要时 Read log_file），按模板说明修改参数或方案后再运行。'
            executor.host_event('command_failed', label + '未通过', {'operation': operation, 'code': failure.code, 'first_error': first[:500]})
            return response
        finally:
            with self.lock:
                if self.running == identifier:
                    self.running = None
            self.touch()

    def transcript(self, value):
        return self.executor.transcript()

    def inspect_media(self, value):
        return self.executor.inspect_media(str(value.get('path') or ''))

    def progress(self, value):
        message = str(value.get('message') or '').strip()[:200]
        if message:
            self.executor.agent_progress(message, value.get('percent'))
        return {'ok': True}

    def finish(self, value):
        status = value.get('status')
        if status not in {'completed', 'cannot_complete', 'environment_error'}:
            return {'ok': False, 'error': 'status 只能是 completed、cannot_complete 或 environment_error'}
        if self.busy():
            return {'ok': False, 'error': '仍有模板命令在运行，请先等待它结束。'}
        record = {'status': status, 'output': str(value.get('output') or ''), 'summary': str(value.get('summary') or '')[:4000],
                  'narration_included': value.get('narration_included'), 'at': time.time()}
        if status == 'completed':
            try:
                record['output'] = str(self.executor.output_path(record['output']))
            except ValueError as exc:
                return {'ok': False, 'error': str(exc)}
        self.finished = record
        return {'ok': True, 'next': '已交卷，宿主正在检查成片。请结束本次会话，不要再调用其他工具。'}

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)


def _relative(path, executor):
    if not path:
        return None
    try:
        return Path(path).resolve().relative_to(executor.workspace.resolve()).as_posix()
    except ValueError:
        # Runtime logs live in the task directory; mirror them for the agent.
        mirror = executor.workspace / 'logs' / Path(path).name
        try:
            mirror.parent.mkdir(parents=True, exist_ok=True)
            mirror.write_bytes(Path(path).read_bytes())
            return mirror.relative_to(executor.workspace).as_posix()
        except OSError:
            return None


def _brief(value, limit=1500):
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + '…'


@contextmanager
def serve(tools):
    token = secrets.token_hex(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != '/tools' or not secrets.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + token):
                self.send_error(403)
                return
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 4 * 1024 * 1024:
                    self.send_error(413)
                    return
                value = json.loads(self.rfile.read(size))
                if not isinstance(value, dict):
                    raise ValueError()
                data = json.dumps(tools.dispatch(value), ensure_ascii=False, default=str).encode()
            except (ValueError, TypeError):
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, token
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def run_tools():
    """Private MCP subprocess launched by CodeBuddy. The token never enters model context."""
    import httpx
    from mcp.server.fastmcp import FastMCP
    port = int(os.environ['SUPERIP_HARNESS_PORT'])
    token = os.environ['SUPERIP_HARNESS_TOKEN']
    name = os.environ['SUPERIP_HARNESS_SERVER']
    if not 1 <= port <= 65535 or len(token) != 64:
        raise ValueError('invalid tool capability')
    server = FastMCP(name, log_level='WARNING')

    def request(action, timeout=WAIT_SECONDS + 60, **values):
        with httpx.Client(trust_env=False, timeout=timeout) as client:
            response = client.post(f'http://127.0.0.1:{port}/tools', headers={'Authorization': 'Bearer ' + token},
                                   json={'action': action, **values})
            response.raise_for_status()
            return response.json()

    @server.tool()
    def community_layout(parameters: dict) -> dict:
        """仅用于内置社区模板。保存本次的 title、subtitle、captions，无需文件路径。"""
        return request('community_layout', parameters=parameters)

    @server.tool()
    def motion(command: str, workflow: str = '') -> dict:
        """运行一条模板命令，等同于模板说明中的 `motion run <package> --instance <instance> <操作> ...`。

        直接照抄模板指南里的命令写法即可；包名和 --instance 会自动绑定到本任务。
        相对路径以工作区为根（例如 instance/parameters.json、instance/plan）。
        返回完整输出；失败时请阅读 output，必要时用 Read 读取 log_file 全文。
        长命令超过约 4 分钟会返回 operation_id，此时调用 motion_wait。
        """
        return request('motion', command=command, workflow=workflow)

    @server.tool()
    def motion_wait(operation_id: str, wait_seconds: float = WAIT_SECONDS) -> dict:
        """继续等待仍在运行的模板命令（例如渲染），返回其最终结果。"""
        return request('wait', operation_id=operation_id, wait_seconds=wait_seconds)

    @server.tool()
    def transcript() -> dict:
        """获取口播的逐句（含逐字，如有）时间。首次调用时宿主会识别语音，结果写入 instance/inputs/transcript.json。"""
        return request('transcript', timeout=1800)

    @server.tool()
    def inspect_media(path: str) -> dict:
        """查看工作区内某个音视频文件的真实时长、帧率、帧数、分辨率和音视频轨道。"""
        return request('inspect_media', path=path)

    @server.tool()
    def report_progress(message: str, percent: int | None = None) -> dict:
        """用一句普通用户能看懂的中文告诉用户你正在做什么（例如“发现第 3 段标题过长，正在调整”）。"""
        return request('progress', message=message, percent=percent)

    @server.tool()
    def finish(status: str, output: str = '', narration_included: bool | None = None, summary: str = '') -> dict:
        """交卷。status：completed（成片已渲染）、cannot_complete（确认此模板无法完成本次素材）、
        environment_error（命令找不到、依赖/浏览器/磁盘等运行环境问题）。
        completed 时 output 填成片路径（工作区相对路径），narration_included 说明成片里是否已包含完整口播声音。
        summary 用中文简要说明做了什么或失败原因。
        """
        return request('finish', status=status, output=output, narration_included=narration_included, summary=summary)

    server.run(transport='stdio')
