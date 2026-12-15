"""Native workbench channel adapters. Keep the configured channel with the command."""

import json
import os
import re
from pathlib import Path


class AgentCommand(list):
    def __init__(self, provider, args):
        super().__init__(args)
        self.provider = provider


def safe_env():
    keep = {
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "HOME",
        "CODEX_HOME",
        "WINDIR",
        "SYSTEMROOT",
        "COMSPEC",
        "PATHEXT",
        "PATH",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "HOMEDRIVE",
        "HOMEPATH",
        "USERNAME",
        "SYSTEMDRIVE",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LANG",
        "NODE_COMPILE_CACHE",
        "PYTHONDONTWRITEBYTECODE",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def codex_text(command, model="", images=()):
    cmd = [
        *command,
        "exec",
        "--json",
        "--ephemeral",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "-c",
        'approval_policy="never"',
        "-c",
        "features.shell_tool=false",
        "-c",
        "features.multi_agent=false",
        "-c",
        'web_search="disabled"',
    ]
    if model:
        cmd += ["--model", model]
    for image in images:
        cmd += ["--image", str(Path(image).resolve())]
    return [*cmd, "-"], safe_env()


def text_event(item, text):
    """Only final answer events become visible output. No reasoning, tool output or duplication."""
    kind = item.get("type")
    if kind == "thread.started":
        return {"type": "system", "subtype": "init"}
    if kind == "item.completed":
        part = item.get("item") or {}
        if part.get("type") == "agent_message" and part.get("phase") != "commentary":
            return {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": part.get("text", "")}]},
            }
    if kind == "turn.completed":
        return {"type": "result", "subtype": "success", "result": text}
    return item


def codex_harness(command, model, server, conf, resume=None, *, community_layout=False):
    """Expose only the task's native tools. Use an explicit thread or start from frozen files."""
    if not re.fullmatch(r"harness_[a-zA-Z0-9_]+", server):
        raise ValueError("无效剪辑工具名称")
    env = safe_env()
    env.update(conf["env"])
    tools = [
        "motion",
        "motion_wait",
        "transcript",
        "inspect_media",
        "report_progress",
        "finish",
    ]
    if community_layout:
        tools.append("community_layout")
    args = [
        *command,
        "exec",
        "--json",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--sandbox",
        "workspace-write",
        "-c",
        'approval_policy="never"',
        "-c",
        'web_search="disabled"',
        "-c",
        "features.multi_agent=false",
    ]
    if community_layout:
        args += ["-c", "features.shell_tool=false"]
    opts = dict(
        command=conf["command"],
        args=conf["args"],
        env_vars=list(conf["env"]),
        enabled_tools=tools,
        tool_timeout_sec=1860,
        required=True,
    )
    for tool in tools:
        opts["tools." + tool + ".approval_mode"] = "approve"
    for key, value in opts.items():
        args += [
            "-c",
            f"mcp_servers.{server}.{key}=" + json.dumps(value, ensure_ascii=False),
        ]
    if model:
        args += ["--model", model]
    if resume:
        args += ["resume", resume]
    return [*args, "-"], env, None


def probe_codex(executable):
    """Program presence plus a real tools/list exchange, without a model call."""
    import asyncio
    import subprocess
    from .edit_connection_check import _ProbeHost, tool_config
    from .edit_harness_tools import serve
    from .local_agent import cli_command
    from .media_runner import child_options
    import uuid

    async def check():
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        name = "harness_" + uuid.uuid4().hex[:12]
        with serve(_ProbeHost()) as (port, token):
            entry = tool_config(name, port, token)["mcpServers"][name]
            async with stdio_client(StdioServerParameters(**entry)) as streams:
                async with ClientSession(*streams) as client:
                    await client.initialize()
                    listed = await client.list_tools()
                    return {
                        "motion",
                        "motion_wait",
                        "finish",
                        "inspect_media",
                        "transcript",
                        "report_progress",
                    }.issubset({t.name for t in listed.tools})

    async def run():
        return await asyncio.wait_for(check(), 45)

    try:
        subprocess.run(
            [*cli_command("codex", executable), "--version"],
            env=safe_env(),
            timeout=12,
            check=True,
            capture_output=True,
            **child_options(),
        )
        if asyncio.run(run()):
            return {
                "connected": True,
                "message": "已检测到 Codex，剪辑工具响应正常。登录和模型权限将在生成时核对。",
            }
    except Exception:
        pass
    return {"connected": False, "message": "请检查 Codex 程序路径与剪辑工具。"}


def codex_tools(command, model, raw, allowed, *, web=False):
    """Only business tools already scoped by the original workbench authorization."""
    conf = json.loads(raw)["mcpServers"]["superip"]
    names = [k.removeprefix("mcp__superip__") for k in allowed if k.startswith("mcp__superip__")]
    args, env = codex_text(command, model)
    args.pop()
    if web:
        args[args.index('web_search="disabled"')] = 'web_search="live"'
    env.update(conf["env"])
    env["SIP_COMMUNITY_PORT"] = str(env.get("SUPERIP_LOCAL_PORT", "34720"))
    env["SIP_COMMUNITY_HOME"] = os.environ.get("SIP_COMMUNITY_HOME", "E:/super-ip-community-data")
    opts = dict(
        command=conf["command"],
        args=conf["args"],
        env_vars=[*conf["env"], "SIP_COMMUNITY_PORT", "SIP_COMMUNITY_HOME"],
        enabled_tools=names,
        required=True,
    )
    for name in names:
        opts["tools." + name + ".approval_mode"] = "approve"
    for k, v in opts.items():
        args += ["-c", "mcp_servers.superip." + k + "=" + json.dumps(v, ensure_ascii=False)]
    return args, env
