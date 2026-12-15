"""A task-scoped CodeBuddy tool loop around the verified MotionGit entry."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

import httpx

from .media_runner import MediaFailure, child_options

OPERATION_WAIT_SECONDS=300


class Stop:
    def __init__(self, parent, session=lambda: True):
        self.parent, self.session, self.local = parent, session, threading.Event()

    def is_set(self):
        return self.local.is_set() or self.parent.is_set() or not self.session()

    def wait(self, seconds):
        return self.local.wait(seconds) or self.is_set()


class ToolHost:
    """One background operation, one immutable context, no arbitrary commands."""
    def __init__(self, controller):
        self.controller = controller
        self.context = copy_context()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='motion-operation')
        self.lock = threading.Lock()
        self.future, self.identifier, self.request = None, None, None
        self.closing=False

    def dispatch(self, value):
        action = value.get('action')
        if action == 'context':
            return self.controller.context()
        if action == 'failure':
            return self.controller.inspect_failure(value.get('offset',0),value.get('limit',6000),value.get('history_index'))
        if action == 'artifacts':
            offset,limit=value.get('offset',0),value.get('limit',50)
            items=self.controller.list_artifacts(offset,limit)
            return {'artifacts':items,'next_offset':offset+len(items) if len(items)==limit else None}
        if action in {'artifact','preview_image'}:
            method=self.controller.inspect_artifact if action=='artifact' else self.controller.inspect_preview
            return method(value.get('artifact_id'))
        if action == 'contract':
            return self.controller.read_contract(value.get('section'), value.get('path') or [],
                                                 value.get('offset', 0), value.get('limit', 6000))
        if action == 'report':
            return self.controller.read_report(value.get('name'), value.get('offset', 0), value.get('limit', 6000))
        if action == 'poll':
            with self.lock:
                if value.get('operation_id') != self.identifier or self.future is None:
                    return {'ok': False, 'code': 'unknown_operation'}
                future = self.future
            try:
                result = future.result(timeout=min(OPERATION_WAIT_SECONDS, max(0, float(value.get('wait_seconds', OPERATION_WAIT_SECONDS)))))
            except TimeoutError:
                return {'ok': True, 'status': 'running', 'operation_id': self.identifier}
            return {'status': 'finished', 'operation_id': self.identifier, **result}
        if action not in {'execute', 'parameters', 'repair', 'finish','validate_candidate','observe_preview'}:
            return {'ok': False, 'code': 'unsupported_operation'}
        with self.lock:
            if self.closing:return {'ok':False,'code':'tool_session_closed','message':'Task host is retaining the active operation; no new operations are accepted.'}
            if self.future and not self.future.done():
                return {'ok': True, 'status': 'running', 'operation_id': self.identifier,
                        'message': 'An operation is already running. Poll it; do not submit another.'}
            self.identifier, self.request = secrets.token_hex(12), value
            self.future = self.pool.submit(self.context.copy().run, self._work, value)
            return {'ok': True, 'status': 'running', 'operation_id': self.identifier}

    def _work(self, value):
        try:
            if value.get('action')=='validate_candidate':
                return {'ok':True,'result':self.controller.validate_candidate(value.get('parameters'),value.get('hypothesis',''))}
            if value.get('action')=='observe_preview':
                return {'ok':True,'result':self.controller.observe_preview(value.get('artifact_id'),value.get('question'))}
            return {'ok': True, 'result': self.controller.perform(value)}
        except MediaFailure as exc:
            return {'ok': False, 'code': exc.code, 'message': exc.message, 'details': exc.details,
                    'next': 'Read context and choose an allowed recovery. Do not claim completion.'}
        except Exception as exc:
            # Keep private exception bodies in task logs, not model-facing data.
            from .diagnostics.error_details import error_excerpt
            return {'ok': False, 'code': 'motion_tool_failed', 'error_type': type(exc).__name__,
                    'error': error_excerpt(f'{type(exc).__name__}: {exc}')}

    def close(self):
        with self.lock:self.closing=True
        self.pool.shutdown(wait=True, cancel_futures=True)


@contextmanager
def serve(controller):
    host, token = ToolHost(controller), secrets.token_hex(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != '/tools' or not secrets.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + token):
                self.send_error(403)
                return
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 2 * 1024 * 1024:
                    self.send_error(413)
                    return
                value = json.loads(self.rfile.read(size))
                if not isinstance(value, dict):
                    raise ValueError()
                result = host.dispatch(value)
                data = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
            except MediaFailure as exc:
                # Read-only tools can reject a stale artifact or a changed
                # checkpoint. Return the business error over the same channel
                # as execution errors so the model can refresh its evidence.
                data=json.dumps({'ok':False,'code':exc.code,'message':exc.message,'details':exc.details,
                                 'next':'Read context and refresh the artifact list.'},ensure_ascii=False).encode()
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
        if getattr(controller,'task_owned_operations',False) and not controller.stop.is_set():
            # Tool transport lifetime does not own an already authorized native
            # operation. Its own timeout/user/session stop still applies.
            host.close()
        else:
            controller.stop.local.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        controller.stop.local.set()
        host.close()


def run_tools():
    """Private MCP subprocess. The capability token never enters model context."""
    from mcp.server.fastmcp import FastMCP
    port = int(os.environ['SUPERIP_MOTION_PORT'])
    token = os.environ['SUPERIP_MOTION_TOKEN']
    name = os.environ['SUPERIP_MOTION_SERVER']
    if not 1 <= port <= 65535 or len(token) != 64:
        raise ValueError('invalid tool capability')
    server = FastMCP(name, log_level='WARNING')

    def request(action, **values):
        timeout=max(55,min(OPERATION_WAIT_SECONDS,float(values.get('wait_seconds',OPERATION_WAIT_SECONDS)))+15) if action=='poll' else 55
        with httpx.Client(trust_env=False, timeout=timeout) as client:
            response = client.post(f'http://127.0.0.1:{port}/tools', headers={'Authorization': 'Bearer ' + token},
                                   json={'action': action, **values})
            response.raise_for_status()
            return response.json()

    def operation(action,**values):
        result=request(action,**values)
        if result.get('status')=='running' and result.get('operation_id'):
            return request('poll',operation_id=result['operation_id'],wait_seconds=OPERATION_WAIT_SECONDS)
        return result

    @server.tool()
    def get_context() -> dict:
        """Read contract section index, mandatory reading list, completed stages and last failure."""
        return request('context')

    @server.tool()
    def inspect_failure(offset: int=0, limit: int=6000, history_index: int|None=None) -> dict:
        """Read the current or an earlier failure. get_context provides failure_history_count.

        Optional history_index is zero-based. Evidence is bounded and redacted.
        """
        return request('failure',offset=offset,limit=limit,history_index=history_index)

    @server.tool()
    def list_artifacts(offset: int=0, limit: int=50) -> dict:
        """List opaque IDs for checkpointed media and preview images owned by this task."""
        return request('artifacts',offset=offset,limit=limit)

    @server.tool()
    def inspect_artifact(artifact_id: str) -> dict:
        """Probe a verified task artifact. No arbitrary paths or remote URLs are accepted."""
        return request('artifact',artifact_id=artifact_id)

    @server.tool()
    def inspect_preview(artifact_id: str, question: str='检查画面中有证据的文字裁切、不可读重叠或人物错误裁切。') -> dict:
        """Start a bounded visual observation by the configured image-capable reviewer.

        Poll the operation. Returns technical observations to text planners; never
        approves a project, creates new media, or requires planner image support.
        """
        return operation('observe_preview',artifact_id=artifact_id,question=question)

    @server.tool()
    def read_contract(section: str, path: list[str] | None = None, offset: int = 0, limit: int = 6000) -> dict:
        """Read bounded JSON text from a verified contract section. Follow next_offset until complete.

        Optional path selects nested object keys, e.g. template_guide / ['referenced_documents','README.md'].
        Read mandatory sections in full at the root before submitting parameters. Never guess missing schema.
        """
        return request('contract', section=section, path=path or [], offset=offset, limit=limit)

    @server.tool()
    def read_report(name: str, offset: int = 0, limit: int = 6000) -> dict:
        """Read a saved public plan/preview report by its name from get_context. Inspect blockers before revising parameters."""
        return request('report', name=name, offset=offset, limit=limit)

    @server.tool()
    def execute_step(step: str) -> dict:
        """Execute one declared step and await its real result inside the tool.

        Poll only if status is still running. Host UI progress continues while
        waiting; repeated LLM polling is unnecessary for deterministic work.
        """
        return operation('execute', step=step)

    @server.tool()
    def submit_parameters(parameters: dict) -> dict:
        """Submit the authored parameter object. Host binds original audio/media and checks schema."""
        return operation('parameters', parameters=parameters)

    @server.tool()
    def validate_candidate(parameters: dict, hypothesis: str='') -> dict:
        """Check a candidate through the actual native validator, preserving accepted files and stages.

        Poll the operation. Success is not a commit: submit_parameters still validates and commits.
        """
        return operation('validate_candidate',parameters=parameters,hypothesis=hypothesis)

    @server.tool()
    def recover_dependencies() -> dict:
        """Recover the last retryable setup failure using exact verified dependencies; bounded per run."""
        return operation('repair')

    @server.tool()
    def poll_operation(operation_id: str, wait_seconds: float = OPERATION_WAIT_SECONDS) -> dict:
        """Await a still-running operation (up to 300s). Do not poll finished results."""
        return request('poll', operation_id=operation_id, wait_seconds=max(30,min(OPERATION_WAIT_SECONDS,wait_seconds)))

    @server.tool()
    def finish() -> dict:
        """Verify all required steps completed. This cannot skip rendering or host output acceptance."""
        return request('finish')

    server.run(transport='stdio')


def command(app, user, directory, port, token, model):
    from .local_agent import cli_command
    from .editing_agent_protocol import BUILTINS, DENIED_BUILTINS, mcp_environment
    config = app.state.local_agent_config(user)
    if config.provider != 'codebuddy':
        raise MediaFailure('motion_agent_unavailable', '请先在设置中心连接本地 AI，再继续剪辑。')
    cmd = cli_command('codebuddy', config.executable)
    server = 'motiongit_' + secrets.token_hex(6)
    executable = ([str(Path(sys.executable).with_name('superip-cli.exe'))] if getattr(sys, 'frozen', False)
                  else [sys.executable, '-m', 'superip'])
    tool_env = {'SUPERIP_MOTION_PORT': str(port), 'SUPERIP_MOTION_TOKEN': token, 'SUPERIP_MOTION_SERVER': server}
    if not getattr(sys, 'frozen', False):
        tool_env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1])
    path = directory / ('motion-agent-mcp-' + secrets.token_hex(8) + '.json')
    path.write_text(json.dumps({'mcpServers': {server: {'command': executable[0],
                    'args': executable[1:] + ['_motiongit-agent-tools'], 'env': tool_env}}}), encoding='utf-8')
    cmd += ['-p', '--agent', 'cli', '--verbose', '--output-format', 'stream-json', '--tools', BUILTINS,
            '--allowedTools', f'{BUILTINS},mcp__{server}__*', '--disallowedTools', DENIED_BUILTINS,
            '--permission-mode', 'dontAsk', '--strict-mcp-config', '--mcp-config', str(path),
            '--setting-sources', 'project,local', '--no-session-persistence', '--settings', '{"disableAllHooks":true}',
            '--model', model, '--max-turns', '256']
    env = {**os.environ, **mcp_environment(), 'DISABLE_AUTOUPDATER': '1', 'CODEBUDDY_REPL_ENABLED': '0',
           'CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS': '1', 'MCP_TOOL_TIMEOUT': '360000',
           'CODEBUDDY_DISABLE_MCP_LARGE_OUTPUT_FILES': '1'}
    return cmd, env, server, path


def run(app, user, job, directory, controller):
    if all(step in controller.state['completed'] for step in controller.steps) and not getattr(controller,'force_parameter_repair',False):
        controller.perform({'action': 'finish'})
        return
    from .ai_policies import render_policy, model_for
    from .diagnostics.agent_evidence import AgentEvidence
    from .editing_agent_slot import reserve_editing_agent
    from .local_agent import task_key
    from .editing_agent_protocol import EditingAgentProtocol, FAILURE_MESSAGES
    from .local_process import _reap, _WindowsProcessJob
    selected = app.state.local_agent_config(user)
    model = getattr(controller,'model_override',None) or model_for('motiongit-agent.run.1', getattr(selected, 'model', '') or
                      model_for('motiongit-helper.instruction.1', 'deepseek-v4.1-flash'))
    attempt = controller.begin_attempt()
    suffix = str(attempt)
    evidence = AgentEvidence(directory, attempt=attempt, model=model, tools_expected=True, owner=user)
    reserved, process, owned, reader, config_path = False, None, None, None, None
    finished = threading.Event()
    reported_models = set()
    def event(stage, message, percent):
        controller.progress(message, percent)
    try:
        reserve_editing_agent(app, user, job, controller.stop, event)
        reserved = True
        with serve(controller) as (port, token):
            cmd, env, server, config_path = command(app, user, directory, port, token, model)
            protocol = EditingAgentProtocol(server)
            with (directory / f'motion-agent-{suffix}.stderr.log').open('wb') as errors:
                process = subprocess.Popen(cmd, cwd=directory, env=env, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=errors, **child_options())
                if os.name == 'nt':
                    owned = _WindowsProcessJob(process)
                process.stdin.write(str(getattr(controller,'execution_prompt',None) or render_policy('motiongit-agent.run.1', None, {})).encode('utf-8'))
                process.stdin.close()
                def read():
                    try:
                        with (directory / f'motion-agent-{suffix}.jsonl').open('wb') as log:
                            total = 0
                            for line in process.stdout:
                                total += len(line)
                                if total > 32 * 1024 * 1024:
                                    evidence.invalid_record(truncated=True)
                                    break
                                log.write(line); log.flush()
                                try:
                                    value = json.loads(line)
                                    evidence.feed(value); protocol.feed(value)
                                    reported = value.get('model') or (value.get('message') or {}).get('model')
                                    if reported:reported_models.add(reported)
                                except (ValueError, TypeError, AttributeError):
                                    evidence.invalid_record()
                    finally:
                        finished.set()
                reader = threading.Thread(target=read, daemon=True)
                reader.start()
                deadline = time.monotonic() + 5400
                while not finished.wait(.25):
                    controller.check()
                    if reported_models - {model}:
                        raise MediaFailure('model_mismatch', '制作模型与本次选定模型不一致，已有工程保留。')
                    error = protocol.failure()
                    if error:
                        raise MediaFailure(error, FAILURE_MESSAGES.get(error, '模板工具连接中断，已有工程保留，可继续原任务。'))
                    if time.monotonic() > deadline:
                        raise MediaFailure('motion_agent_timeout', '本次剪辑已到时间上限，已有工程保留，可继续原任务。')
                process.wait(timeout=10)
                controller.check()
                if reported_models - {model}:
                    raise MediaFailure('model_mismatch', '制作模型与本次选定模型不一致，已有工程保留。')
                error = protocol.failure(finished=True, exit_code=process.returncode)
                if error:
                    raise MediaFailure(error, FAILURE_MESSAGES.get(error, '模板制作暂未完成，已有工程保留，可继续原任务。'))
        # Leaving serve() drains any task-owned submit before interpreting its
        # outcome. The model can exit while that submit is still checkpointing.
        if not controller.finished:
            if controller.last_failure:
                failure = controller.last_failure
                raise MediaFailure(failure['code'], failure['message'], details=failure)
            raise MediaFailure('motion_agent_incomplete', '模板制作尚未完成全部步骤，已有工程保留，可继续原任务。',
                               details={'last_failure': controller.last_failure})
    finally:
        error = sys.exc_info()[1]
        controller.stop.local.set()
        if process is not None:
            _reap(process, owned)
        if reader:
            reader.join(timeout=3)
        evidence.finish(exit_code=process.returncode if process else None, error=error)
        if config_path:
            config_path.unlink(missing_ok=True)
        if reserved:
            app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, task_key(user, 'production', job['id']))
