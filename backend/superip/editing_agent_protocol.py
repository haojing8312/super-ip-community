"""Separate CLI completion from a connected, actually executing editing agent."""
import re
import time

MCP_READY_SECONDS = 120
UNEXECUTED_TOOL_TEXT = re.compile(r'<\s*/?\s*(?:[|｜]*DSML[|｜]*\b|tool_call\b|function_calls\b|invoke\b)', re.I)
FAILURE_MESSAGES = {
    'agent_budget_exhausted': '本次制作已到执行次数上限，已完成步骤保留，可查看进度后继续原任务。',
    'studio_auth_required': 'AI 剪辑工具需要重新登录，本次剪辑已停止。请在设置中心检查 WorkBuddy 登录后继续原任务。',
    'studio_tools_unavailable': '剪辑工具未能连接，本次未完成。已有文件保留，请查看故障资料后重试。',
    'studio_tools_timeout': '等待剪辑工具连接超时，本次已停止。已有文件保留，请查看故障资料后重试。',
    'studio_tool_protocol': 'AI 未能实际执行剪辑操作，本次已停止。已有文件保留，请查看故障资料后重试。',
    'studio_no_tool_execution': 'AI 没有完成实际剪辑操作，尚未生成成片。请查看故障资料后重试。',
    'studio_quota_required': 'AI 工具额度或余额不足，已有片段保留。请补充额度后继续原任务。',
    'studio_rate_limited': 'AI 工具请求过于频繁，已有片段保留。请稍后继续原任务。',
    'studio_agent_failed': 'AI 剪辑执行失败，已有文件保留，请查看故障资料后重试。',
}
BUILTINS = 'ToolSearch,DeferExecuteTool'
# --tools is the positive builtin boundary. Never deny '*' as it also covers
# the MCP tools that this very invocation explicitly needs to use.
DENIED_BUILTINS = ','.join((
    'Bash', 'PowerShell', 'Read', 'Write', 'Edit', 'MultiEdit', 'Glob', 'Grep', 'LS', 'Task', 'Agent',
    'Skill', 'SkillManage', 'WebFetch', 'WebSearch', 'NotebookEdit', 'REPL', 'ComputerUse', 'LSP',
    'ImageGen', 'VideoGen', 'Artifact', 'ArtifactControl', 'EnterWorktree', 'LeaveWorktree',
    'TaskCreate', 'TaskGet', 'TaskUpdate', 'TaskList', 'TaskStop', 'TaskOutput', 'TeamCreate', 'TeamDelete',
    'SendMessage', 'SendUserMessage', 'WeChatReply', 'WeComReply', 'PushNotification', 'ReportFindings',
    'CronCreate', 'CronDelete', 'CronList', 'Workflow', 'Monitor', 'A2AGetAgentCard', 'A2ASendMessage',
    'A2AGetTask', 'A2ACancelTask', 'MessageColleague', 'SpeakInChannel', 'ListMcpResources', 'ReadMcpResource',
    'AskUserQuestion', 'AskUserForStructuredInput', 'EnterPlanMode', 'ExitPlanMode', 'StructuredOutput',
))


def mcp_environment():
    return {'CODEBUDDY_DEFER_TOOL_LOADING': '0', 'CODEBUDDY_REPL_ENABLED': '0',
            'CODEBUDDY_FIRST_RUN_MCP_PREWAIT_TIMEOUT_MS': str(MCP_READY_SECONDS*1000),
            'MCP_TIMEOUT': str(MCP_READY_SECONDS*1000)}


class EditingAgentProtocol:
    def __init__(self, server=None):
        self.server = server
        self.connected = False
        self.connection_failed = False
        self.unexecuted = False
        self.calls = set()
        self.results = set()
        self.last_result = None
        self.started = time.monotonic()

    def owns(self, name):
        return isinstance(name, str) and (name == self.server if self.server else bool(re.fullmatch(r'(?:talkcraft|motiongit)_[a-f0-9]{12}', name)))

    def feed(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get('type')
        child = event.get("item") or {}
        if isinstance(child,dict) and child.get("type")=="mcp_tool_call" and self.owns(child.get("server")):
            self.connected = True
            self.calls.add(child.get("id"))
            if kind == "item.completed":
                self.results.add(child.get("id"))
                self.last_result = {"is_error":child.get("status")=="failed"}
                if child.get("status") == "failed":
                    self.connection_failed = True
        if kind == 'system':
            for field in ('mcp_servers', 'mcp_servers_unavailable'):
                servers = event.get(field, [])
                for row in servers if isinstance(servers, list) else []:
                    if isinstance(row, dict) and self.owns(row.get('name')):
                        status = row.get('status')
                        self.connected |= status in {'connected', 'ready'}
                        self.connection_failed |= status in {'failed', 'error', 'unauthorized', 'disconnected'}
            if event.get('subtype') == 'mcp_status' and self.owns(event.get('name')):
                self.connected |= event.get('state') == 'ready'
                self.connection_failed |= event.get('state') in {'failed', 'timeout'}
        message = event.get('message') if isinstance(event.get('message'), dict) else {}
        blocks = message.get('content', [])
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict):
                continue
            if kind == 'assistant' and block.get('type') == 'text' and UNEXECUTED_TOOL_TEXT.search(str(block.get('text', ''))):
                self.unexecuted = True
            if block.get('type') == 'tool_use':
                name = block.get('name', '')
                if name == 'DeferExecuteTool' and isinstance(block.get('input'), dict):
                    name = block['input'].get('toolName', '')
                if isinstance(name, str) and name.startswith('mcp__'):
                    parts = name.split('__', 2)
                    if len(parts) == 3 and self.owns(parts[1]) and isinstance(block.get('id'), str):
                        self.calls.add(block['id'])
            if block.get('type') == 'tool_result' and block.get('tool_use_id') in self.calls:
                self.results.add(block['tool_use_id'])
                self.connected |= block.get('is_error') is not True
        if kind == 'result':
            self.last_result = event
            if UNEXECUTED_TOOL_TEXT.search(str(event.get('result', ''))):
                self.unexecuted = True

    def failure(self, *, finished=False, exit_code=None):
        if self.last_result and self.last_result.get('is_error'):
            from .diagnostics.agent_evidence import terminal_failure
            evidence = terminal_failure(self.last_result)
            categories = evidence['categories']
            status = evidence.get('http_status')
            if 'authentication' in categories:
                return 'studio_auth_required'
            if 'quota' in categories:
                return 'studio_quota_required'
            if status in {401, 403}:
                return 'studio_auth_required'
            if 'rate_limit' in categories or status == 429:
                return 'studio_rate_limited'
            if finished and ('network' in categories or 'timeout' in categories or status in {502, 503, 504}):
                return 'agent_connection_lost'
        if self.unexecuted:
            return 'studio_tool_protocol'
        if self.connection_failed and not self.connected:
            return 'studio_tools_unavailable'
        if not self.connected and time.monotonic()-self.started > MCP_READY_SECONDS+10:
            return 'studio_tools_timeout'
        if finished:
            if self.connected and self.last_result and self.last_result.get('is_error') and any(
                isinstance(item, str) and re.fullmatch(r'Max turns \(\d+\) exceeded[.!]?', item.strip(), re.I)
                for item in (self.last_result.get('errors') or []) if isinstance(self.last_result.get('errors'), list)):
                return 'agent_budget_exhausted'
            if not self.connected:
                return 'studio_tools_unavailable'
            if exit_code or self.last_result and self.last_result.get('is_error'):
                return 'studio_agent_failed'
            if not self.calls or not self.results:
                return 'studio_no_tool_execution'
        return None
