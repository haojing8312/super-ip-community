"""Probe the real editing tool handshake without starting a model or a task."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from .edit_harness_tools import serve
from .local_process import _WindowsProcessJob, _reap
from .media_runner import child_options


def tool_config(server, port, token):
    env = {"SUPERIP_HARNESS_SERVER": server, "SUPERIP_HARNESS_PORT": str(port), "SUPERIP_HARNESS_TOKEN": token}
    if getattr(sys, "frozen", False):
        command, args = str(Path(sys.executable).with_name("superip-cli.exe")), ["_harness-tools"]
    else:
        command, args = sys.executable, ["-m", "superip", "_harness-tools"]
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    return {"mcpServers": {server: {"command": command, "args": args, "env": env}}}


class _ProbeHost:
    def dispatch(self, value):
        return {"ok": False, "error": "连接检测期间不执行剪辑操作。"}


def check_edit_connection(configured, directory):
    from .local_agent import cli_command
    try:
        command = cli_command("codebuddy", configured)
    except ValueError:
        return {"connected": False, "message": "未找到可启动的剪辑助手。请在设置中心的「AI 与视频工具」核对程序路径，再检测连接。"}
    server = "harness_" + uuid4().hex[:12]
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory, ignore_cleanup_errors=True) as tmp, serve(_ProbeHost()) as (port, token):
            root = Path(tmp)
            profile = root / "profile"
            settings = profile / ".codebuddy"
            settings.mkdir(parents=True)
            (settings / ".mcp.json").write_text(json.dumps(tool_config(server, port, token)), encoding="utf-8")
            env = {**os.environ, "HOME": str(profile), "USERPROFILE": str(profile),
                   "CODEBUDDY_CONFIG_DIR": str(settings), "WORKBUDDY_CONFIG_DIR": str(settings),
                   "APPDATA": str(profile / "roaming"), "LOCALAPPDATA": str(profile / "local"),
                   "XDG_CONFIG_HOME": str(profile), "XDG_CACHE_HOME": str(profile / "cache"),
                   "DISABLE_AUTOUPDATER": "1", "NO_COLOR": "1"}
            process = subprocess.Popen([*command, "mcp", "get", server], cwd=root, env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, **child_options())
            owned = None
            try:
                if os.name == "nt":
                    owned = _WindowsProcessJob(process)
                output, _ = process.communicate(timeout=90)
                connected = process.returncode == 0 and re.search(
                    r"(?im)^\s*Status:\s*(?:✓\s*)?Connected\s*$", output.decode("utf-8", "replace"))
            finally:
                _reap(process, owned)
    except subprocess.TimeoutExpired:
        return {"connected": False, "message": "检测连接超时。可以重新检测，或直接尝试继续原任务。"}
    except (OSError, subprocess.SubprocessError):
        return {"connected": False, "message": "这次未能完成连接检测。请核对剪辑助手的程序路径后再检测。"}
    if connected:
        return {"connected": True, "message": "剪辑工具已连接，可以继续原任务。"}
    return {"connected": False, "message": "这次未能确认剪辑连接。请到设置中心的「AI 与视频工具」核对程序路径后再检测，或直接尝试继续原任务。"}
