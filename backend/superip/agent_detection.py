"""Read-only CLI detection. A failed probe never means a missing installation."""
from pathlib import Path
import subprocess
import time

from .codebuddy_install import _default_run, _version_from_output, ProcessTreeUncertain
from .diagnostics.components import ComponentEvidence, process_observer


class AgentDetection:
    def __init__(self, command_for, *, evidence_root=None, runner=None):
        self.command_for = command_for
        self.runner = runner or _default_run
        self.evidence = ComponentEvidence(evidence_root, "workbuddy")

    @staticmethod
    def unknown(message, *, executable=None, installed=None):
        return {"state": "unverified", "installed": installed, "version": None,
                "executable": executable, "command": executable, "message": message}

    def confirm(self, provider, configured="", *, command=None):
        command = command or self.command_for(provider, configured)
        return {"state": "detected", "installed": True, "version": None,
                "executable": command[0], "command": command[0],
                "message": "已确认程序可运行；模型调用结果见测试信息。"}

    def detect(self, provider, configured=""):
        try:
            command = self.command_for(provider, configured.strip())
        except ValueError as error:
            # A present npm launcher without its runtime is not a missing CLI.
            from .codebuddy_install import find_codebuddy
            import shutil
            candidate = (find_codebuddy(configured) if provider == "codebuddy" else
                         configured or shutil.which(provider) or shutil.which(provider + ".cmd"))
            try:
                if candidate and Path(candidate).is_file():
                    return self.unknown(str(error), executable=str(Path(candidate).resolve()), installed=True)
            except OSError:
                return self.unknown("暂时无法读取程序位置，请重新检测。")
            return {"state": "missing", "installed": False, "version": None,
                    "executable": None, "command": None,
                    "message": "未找到指定路径的程序，请检查路径或留空自动检测。" if configured else "尚未找到可用的命令行程序。"}
        except OSError:
            return self.unknown("暂时无法读取程序位置，请重新检测。")
        argv = [*command, "--version"]
        event = self.evidence.command(argv, probe=True)
        started = time.perf_counter()
        self.evidence.record({**event, "phase": "process", "status": "starting", "timeout_seconds": 5})
        marker = process_observer.set(lambda details: self.evidence.record(
            {**event, **details, "phase": "process", "status": "running"}))
        try:
            result = self.runner(argv, 5)
            version = _version_from_output(result.stdout) if result.returncode == 0 else None
            self.evidence.record({**event, **getattr(result, "diagnostic_details", {}),
                "phase": "process", "status": "succeeded" if version else "failed",
                "exit_code": result.returncode, "duration_ms": round((time.perf_counter()-started)*1000)})
            if version:
                return {"state": "detected", "installed": True, "version": version,
                        "executable": command[0], "command": command[0],
                        "message": "已检测到程序；模型能否调用请单独测试。"}
            return self.unknown("已找到程序，暂时无法确认版本；可重新检测或测试模型调用。",
                                executable=command[0], installed=True)
        except (OSError, subprocess.TimeoutExpired, ProcessTreeUncertain) as error:
            self.evidence.record({**event, **getattr(error, "diagnostic_details", {}),
                "phase": "process", "status": "failed", "error_type": type(error).__name__,
                "timed_out": isinstance(error, (subprocess.TimeoutExpired, ProcessTreeUncertain)),
                "duration_ms": round((time.perf_counter()-started)*1000)})
            return self.unknown("已找到程序，版本检测未完成；可重新检测或测试模型调用。",
                                executable=command[0], installed=True)
        finally:
            process_observer.reset(marker)
