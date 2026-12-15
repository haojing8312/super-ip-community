"""Detect and install the official CodeBuddy Code CLI on Windows.

Only fixed vendor endpoints and fixed commands are used.  The installer never
executes a downloaded script, a URL supplied by a caller, or archive paths.
"""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import platform as platform_info
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable
from urllib.parse import urlsplit
import zipfile

import httpx


PACKAGE = "@tencent-ai/codebuddy-code"
AGENT_BUSY_MESSAGE = "当前 AI 任务已在执行，请查看原任务进度，勿重复提交。"
NPM_REGISTRY = "https://registry.npmjs.org/"
NPM_LATEST = NPM_REGISTRY + "@tencent-ai%2Fcodebuddy-code/latest"
NATIVE_RELEASES = (
    "https://acc-1258344699.cos.accelerate.myqcloud.com/"
    "@tencent-ai/codebuddy-code/releases"
)
NATIVE_ARCHIVE = "codebuddy-code_Windows_x86_64.zip"
VERSION_RE = re.compile(r"\b(?:v)?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\b")
STRICT_VERSION_RE = re.compile(r"\A\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?\Z")
MAX_ARCHIVE_BYTES = 300 * 1024 * 1024
MAX_BINARY_BYTES = 600 * 1024 * 1024
LATEST_TTL_SECONDS = 300
HIDDEN_WINDOW = 0x08000000


class InstallError(ValueError):
    """A deliberately worded error that is safe to show in the settings UI."""


class ProcessTreeUncertain(RuntimeError):
    """The timed-out process may still have children changing the install."""

    def __init__(self, message, *, diagnostic_details=None):
        super().__init__(message)
        self.diagnostic_details = diagnostic_details or {}


def native_executable(environ=None):
    """Return the vendor's standard per-user Windows executable path."""
    local = (os.environ if environ is None else environ).get("LOCALAPPDATA")
    return Path(local) / "codebuddy" / "bin" / "codebuddy.exe" if local else None


def find_codebuddy(configured="", *, which=None, environ=None):
    """Use the same search order as the business Agent's CodeBuddy command."""
    if configured:
        return Path(configured)
    which = which or shutil.which
    found = which("codebuddy") or which("codebuddy.cmd")
    if found:
        return Path(found)
    native = native_executable(environ)
    return native if native and native.is_file() else None


def _default_run(argv, timeout):
    from .diagnostics.components import PipeCapture, process_observer
    from .diagnostics.error_details import error_excerpt
    from .diagnostics.projection import process_log
    needs_output = argv[-1] == "--version" or argv[1:] == ["prefix", "-g"]
    process = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, env={**os.environ, 'DISABLE_AUTOUPDATER': '1'},
        stdout=subprocess.PIPE if needs_output else subprocess.DEVNULL,
        stderr=subprocess.PIPE, shell=False,
        creationflags=(HIDDEN_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0,
        start_new_session=os.name != "nt",
    )
    stdout_capture=PipeCapture(getattr(process,'stdout',None),1024*1024)
    stderr_capture=PipeCapture(getattr(process,'stderr',None))
    observer=process_observer.get()
    if observer:
        try:observer({'pid':process.pid})
        except Exception:pass

    def wait(seconds):
        if callable(getattr(process,'wait',None)):
            process.wait(timeout=seconds)
            return stdout_capture.result()
        # Injectable old test runners need not implement real OS pipe handles.
        return process.communicate(timeout=seconds)[0]

    def details(**values):
        raw=stderr_capture.result()
        technical=process_log(raw)
        return {'pid':process.pid,'exit_code':process.poll(),'stdout_bytes':stdout_capture.total,
                'stderr_bytes':stderr_capture.total,'error':error_excerpt(raw.decode('utf-8',errors='replace')),
                'signatures':technical['signatures'],'os_error_codes':technical['os_error_codes'],**values}
    try:
        stdout = wait(timeout)
    except subprocess.TimeoutExpired as timeout_error:
        tree_stopped = False
        terminate_exit_code = None
        if os.name == "nt":
            try:
                killed = subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=10, check=False,
                    creationflags=HIDDEN_WINDOW,
                )
                tree_stopped = killed.returncode == 0
                terminate_exit_code = killed.returncode
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
                tree_stopped = True
            except ProcessLookupError:
                tree_stopped = True
            except OSError:
                pass
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        try:
            wait(5)
        except subprocess.TimeoutExpired:
            tree_stopped = False
            try:
                process.kill()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        evidence=details(timed_out=True,tree_stopped=tree_stopped,parent_stopped=process.poll() is not None,
                         terminate_exit_code=terminate_exit_code)
        if not tree_stopped or process.poll() is None:
            raise ProcessTreeUncertain("安装进程未确认停止，已暂停自动安装与更新；请先结束残留的 WorkBuddy 安装进程，再重启工作台",
                                       diagnostic_details=evidence) from timeout_error
        timeout_error.diagnostic_details=evidence
        raise timeout_error
    result=subprocess.CompletedProcess(argv, process.returncode, stdout or b"")
    result.diagnostic_details=details(parent_stopped=True)
    return result


def _version_from_output(output):
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    match = VERSION_RE.search(str(output)[:256])
    return match.group(1) if match else None


def _version_key(version):
    core, _, prerelease = version.partition("-")
    stable = (1,) if not prerelease else (0, *(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in prerelease.split(".")
    ))
    return (*map(int, core.split(".")), stable)


class CodeBuddyInstaller:
    """One process-wide operation gate with injectable command and HTTP seams."""

    clock = staticmethod(time.monotonic)

    def __init__(self, *, command_for: Callable[[Path], list[str]], runner=None,
                 which=None, environ=None, platform=None, fetch_bytes=None,
                 download_file=None, machine=None, evidence_root=None, allow_install=True):
        self.command_for = command_for
        self.runner = runner or _default_run
        self.which = which or shutil.which
        self.environ = environ if environ is not None else os.environ
        self.platform = platform or sys.platform
        self.machine = machine or platform_info.machine()
        self.fetch_bytes = fetch_bytes or self._fetch_bytes
        self.download_file = download_file or self._download_file
        self._lock = threading.RLock()
        self._operation = {"state": "idle", "action": None, "message": ""}
        self._task = None
        self._latest_cache = {}
        self._quarantined = False
        self._quarantine_probe_only = False
        from .diagnostics.components import ComponentEvidence
        self.evidence = ComponentEvidence(evidence_root, 'workbuddy')
        self._quarantine_cause = None
        self.allow_install = allow_install

    def diagnostics(self):
        with self._lock:
            return {'observed_at':self.evidence.current.get('at'),'quarantined':self._quarantined,
                    'probe_only':self._quarantine_probe_only,'operation_running':self._operation['state']=='running',
                    'cause_id':self._quarantine_cause,'write_failures':self.evidence.write_failures}

    @property
    def running(self):
        with self._lock:
            return self._operation["state"] == "running"

    @property
    def quarantined(self):
        with self._lock:
            return self._quarantined

    def _windows_x64(self):
        architectures = {
            str(self.machine).upper(),
            str(self.environ.get("PROCESSOR_ARCHITECTURE", "")).upper(),
            str(self.environ.get("PROCESSOR_ARCHITEW6432", "")).upper(),
        }
        return self.platform == "win32" and bool(architectures & {"AMD64", "X86_64"})

    def operation(self):
        with self._lock:
            return dict(self._operation)

    def reserve_agent(self, busy, uid, provider="codebuddy"):
        """Reserve one exact task while excluding installer changes."""
        with self._lock:
            if self._operation["state"] == "running":
                raise RuntimeError("WorkBuddy 正在安装或更新，请稍后对话")
            if self._quarantined and not self._quarantine_probe_only and provider == "codebuddy":
                self.evidence.record({'phase':'agent_reservation','status':'blocked','cause_id':self._quarantine_cause,
                                      'quarantined':True,'probe_only':False})
                raise RuntimeError("WorkBuddy 安装进程未确认停止；请先结束残留安装进程，再重启工作台")
            if uid in busy:
                raise ValueError(AGENT_BUSY_MESSAGE)
            busy.add(uid)

    def release_agent(self, busy, uid):
        with self._lock:
            busy.discard(uid)

    def _quarantine_message(self):
        with self._lock:
            if self._quarantine_probe_only:
                return ("WorkBuddy 检查进程超时且尚未确认退出；已暂停自动检查、安装和更新。"
                        "现有剪辑与对话可继续，请在任务结束后重启工作台再检查")
            return "安装进程未确认停止，已暂停自动安装与更新；请先结束残留的 WorkBuddy 安装进程，再重启工作台"

    def _run(self, argv, timeout, *, probe=False):
        # Command arguments are fixed here; the caller's only input is action.
        with self._lock:
            if self._quarantined:
                raise InstallError(self._quarantine_message())
        from .diagnostics.components import process_observer
        from .diagnostics.event_schema import utc_now
        command = self.evidence.command(argv, probe=probe)
        started = time.perf_counter()
        self.evidence.record({**command,'phase':'process','status':'starting','timeout_seconds':int(timeout)})
        marker = process_observer.set(lambda details: self.evidence.record({**command,**details,'phase':'process','status':'running'}))
        try:
            result = self.runner(list(map(str, argv)), timeout)
            self.evidence.record({**command,**getattr(result,'diagnostic_details',{}),'phase':'process',
                                  'status':'succeeded' if result.returncode==0 else 'failed','exit_code':result.returncode,
                                  'duration_ms':round((time.perf_counter()-started)*1000),'finished_at':utc_now()})
            return result
        except ProcessTreeUncertain as exc:
            with self._lock:
                # Read-only checks cannot change the installation. Keep further
                # probes/installations stopped, but do not lock existing agents.
                # An in-flight install failure always takes precedence.
                self._quarantine_probe_only = probe and (
                    not self._quarantined or self._quarantine_probe_only)
                self._quarantined = True
                self._quarantine_cause = command['id']
            self.evidence.record({**command,**getattr(exc,'diagnostic_details',{}),'phase':'cleanup','status':'cleanup_uncertain',
                                  'quarantined':True,'probe_only':self._quarantine_probe_only,'error_type':type(exc).__name__,
                                  'duration_ms':round((time.perf_counter()-started)*1000),'finished_at':utc_now()})
            raise InstallError(self._quarantine_message()) from None
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.evidence.record({**command,**getattr(exc,'diagnostic_details',{}),'phase':'process','status':'failed',
                                  'timed_out':isinstance(exc,subprocess.TimeoutExpired),'error_type':type(exc).__name__,
                                  'errno':getattr(exc,'errno',None),'winerror':getattr(exc,'winerror',None),
                                  'duration_ms':round((time.perf_counter()-started)*1000),'finished_at':utc_now()})
            return None
        finally:
            process_observer.reset(marker)

    def _command_version(self, executable):
        try:
            argv = self.command_for(executable)
        except (ValueError, OSError):
            return None
        try:
            result = self._run([*argv, "--version"], 3, probe=True)
        except InstallError:
            return None
        if result is None or result.returncode != 0:
            return None
        return _version_from_output(result.stdout)

    def _npm_ready(self):
        node = self.which("node")
        npm = self.which("npm.cmd") or self.which("npm")
        if not node or not npm:
            return None
        try:
            result = self._run([node, "--version"], 2, probe=True)
        except InstallError:
            return None
        version = _version_from_output(result.stdout) if result and result.returncode == 0 else None
        return str(npm) if version and _version_key(version) >= _version_key("18.20.0") else None

    def _npm_source(self, executable):
        if executable.suffix.lower() not in (".cmd", ".ps1", ".bat"):
            return False
        npm = self.which("npm.cmd") or self.which("npm")
        if not npm:
            return False
        try:
            result = self._run([npm, "prefix", "-g"], 2, probe=True)
        except InstallError:
            return False
        if not result or result.returncode != 0:
            return False
        try:
            prefix = Path(result.stdout.decode("utf-8", errors="strict").strip()).resolve(strict=True)
            launcher = executable.resolve(strict=True)
            package = prefix / "node_modules" / "@tencent-ai" / "codebuddy-code"
            resolved_package = package.resolve(strict=True)
            manifest = json.loads((package / "package.json").read_text(encoding="utf-8"))
            command = self.command_for(executable)
            script = Path(command[1]).resolve(strict=True)
            expected = (package / "bin" / "codebuddy").resolve(strict=True)
        except (OSError, ValueError, UnicodeError, IndexError, TypeError, KeyError):
            return False
        return (
            os.path.normcase(str(launcher.parent)) == os.path.normcase(str(prefix))
            and launcher.name.lower() in ("codebuddy.cmd", "codebuddy.ps1", "codebuddy.bat")
            and resolved_package.is_relative_to(prefix)
            and script.is_relative_to(resolved_package)
            and manifest.get("name") == PACKAGE
            and os.path.normcase(str(script)) == os.path.normcase(str(expected))
        )

    def _source(self, executable, configured):
        if configured:
            return "other"
        native = native_executable(self.environ)
        if native and not native.is_symlink() and os.path.normcase(str(executable.absolute())) == os.path.normcase(str(native.absolute())):
            return "native"
        if self._npm_source(executable):
            return "npm"
        return "other"

    @staticmethod
    def _check_url(url):
        parts = urlsplit(url)
        allowed = {"registry.npmjs.org", "acc-1258344699.cos.accelerate.myqcloud.com"}
        if parts.scheme != "https" or parts.hostname not in allowed or parts.username or parts.password or parts.port:
            raise InstallError("安装源地址不安全")

    @classmethod
    def _stream_response(cls, url, max_bytes, destination=None):
        cls._check_url(url)
        deadline = cls.clock() + (180 if destination else 6)
        with httpx.Client(timeout=httpx.Timeout(4, connect=2), follow_redirects=False) as client:
            with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                if response.is_redirect:
                    raise InstallError("安装源发生重定向，已停止下载")
                response.raise_for_status()
                declared = response.headers.get("content-length")
                if declared and int(declared) > max_bytes:
                    raise InstallError("下载文件超过大小限制")
                total = 0
                pieces = []
                output = destination.open("wb") if destination else None
                try:
                    for part in response.iter_raw():
                        if cls.clock() > deadline:
                            raise TimeoutError("安装源下载超时")
                        total += len(part)
                        if total > max_bytes:
                            raise InstallError("下载文件超过大小限制")
                        if output:
                            output.write(part)
                        else:
                            pieces.append(part)
                    if cls.clock() > deadline:
                        raise TimeoutError("安装源下载超时")
                finally:
                    if output:
                        output.close()
                return b"" if destination else b"".join(pieces)

    @classmethod
    def _fetch_bytes(cls, url, max_bytes):
        return cls._stream_response(url, max_bytes)

    @classmethod
    def _download_file(cls, url, destination, max_bytes):
        cls._stream_response(url, max_bytes, destination)

    def _latest(self, source):
        key = "native" if source == "native" else "npm"
        with self._lock:
            cached = self._latest_cache.get(key)
            if cached and time.monotonic() < cached[0]:
                return cached[1]
        try:
            if key == "native":
                value = self.fetch_bytes(NATIVE_RELEASES + "/latest", 128).decode("utf-8").strip()
            else:
                raw = self.fetch_bytes(NPM_LATEST, 64 * 1024)
                value = json.loads(raw)["version"]
            if not isinstance(value, str) or not STRICT_VERSION_RE.fullmatch(value):
                raise InstallError("版本号格式不正确")
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, UnicodeError, TimeoutError):
            value = None
        with self._lock:
            self._latest_cache[key] = (time.monotonic() + (LATEST_TTL_SECONDS if value else 15), value)
        return value

    def _quarantine_status(self):
        return {
            "installed": False, "version": None, "executable": None,
            "install_source": "other", "latest_version": None,
            "update_available": None, "can_install": False, "can_update": False,
            "message": self._quarantine_message(),
            "operation": self.operation(),
        }

    def status(self, configured="", *, include_latest=True, ignore_operation=False):
        if self.quarantined:
            return self._quarantine_status()
        configured = configured.strip()
        path = find_codebuddy(configured, which=self.which, environ=self.environ)
        executable = str(path.resolve()) if path and path.is_file() else None
        version = self._command_version(path) if executable else None
        if self.quarantined:
            return self._quarantine_status()
        installed = bool(version)
        source = self._source(path, configured) if executable else ("other" if configured else "missing")
        if self.quarantined:
            return self._quarantine_status()
        npm = self._npm_ready() if source in ("npm", "missing") else None
        if self.quarantined:
            return self._quarantine_status()
        latest_kind = source if source in ("npm", "native") else (("npm" if npm else "native") if not executable else None)
        running = self.running and not ignore_operation
        if include_latest and latest_kind and running:
            with self._lock:
                cached = self._latest_cache.get(latest_kind)
                latest = cached[1] if cached and time.monotonic() < cached[0] else None
        else:
            latest = self._latest(latest_kind) if include_latest and latest_kind else None
        update_available = (_version_key(latest) > _version_key(version)) if latest and version else None
        can_install = bool(self._windows_x64() and not executable and not configured
                           and latest is not None and not running and not self.quarantined)
        can_update = bool(
            self._windows_x64() and installed and source in ("npm", "native")
            and (source != "npm" or npm) and update_available is True
            and not running and not self.quarantined
        )
        if self.quarantined:
            return self._quarantine_status()
        elif self.platform != "win32":
            message = "自动安装和更新目前仅支持 Windows 客户端"
        elif not self._windows_x64():
            message = "自动安装和更新目前仅支持 64 位 Windows 客户端"
        elif configured:
            message = "使用自定义程序路径；请手动维护此安装" if installed else "自定义程序未通过版本验证，请检查路径"
        elif executable and not installed:
            message = "已找到 WorkBuddy 程序，但版本验证失败；请手动检查安装"
        elif installed and source == "other":
            message = "已检测到其他来源的 WorkBuddy；请使用原安装方式手动更新"
        elif installed and source == "npm" and not npm:
            message = "npm 安装需要 Node.js 18.20 或更高版本才能更新"
        elif installed and latest is None:
            message = "已安装 WorkBuddy，暂时无法查询官方最新版本"
        elif installed and update_available:
            message = "发现 WorkBuddy 新版本，可以更新"
        elif installed:
            message = "WorkBuddy 已是最新版本"
        elif latest is None:
            message = "未安装 WorkBuddy；暂时无法查询官方最新版本"
        else:
            message = "未安装 WorkBuddy，可以一键安装"
        return {
            "installed": installed, "version": version, "executable": executable,
            "install_source": source, "latest_version": latest,
            "update_available": update_available, "can_install": can_install,
            "can_update": can_update, "message": message, "operation": self.operation(),
        }

    def _native_install(self, version):
        if not STRICT_VERSION_RE.fullmatch(version):
            raise InstallError("官方版本号无效")
        base = NATIVE_RELEASES + "/download/" + version + "/"
        checksum_text = self.fetch_bytes(base + "checksums.txt", 64 * 1024).decode("utf-8")
        pattern = re.compile(r"^([0-9a-fA-F]{64})\s+\*?" + re.escape(NATIVE_ARCHIVE) + r"$", re.MULTILINE)
        matches = pattern.findall(checksum_text)
        if len(matches) != 1:
            raise InstallError("官方校验清单缺少唯一的 Windows 安装包校验值")
        with tempfile.TemporaryDirectory(prefix="superip-codebuddy-") as work:
            folder = Path(work)
            archive = folder / NATIVE_ARCHIVE
            self.download_file(base + NATIVE_ARCHIVE, archive, MAX_ARCHIVE_BYTES)
            with archive.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            if digest.lower() != matches[0].lower():
                raise InstallError("WorkBuddy 安装包 SHA-256 校验失败")
            with zipfile.ZipFile(archive) as package:
                entries = [item for item in package.infolist() if item.filename == "codebuddy.exe"]
                if len(entries) != 1 or entries[0].file_size > MAX_BINARY_BYTES:
                    raise InstallError("WorkBuddy 安装包内容不符合预期")
                binary = folder / "codebuddy.exe"
                with package.open(entries[0]) as source, binary.open("wb") as target:
                    total = 0
                    while chunk := source.read(64 * 1024):
                        total += len(chunk)
                        if total > MAX_BINARY_BYTES:
                            raise InstallError("WorkBuddy 可执行文件超过大小限制")
                        target.write(chunk)
            result = self._run([binary, "install", version], 300)
            if result is None or result.returncode != 0:
                raise InstallError("WorkBuddy 原生安装程序未成功完成")

    def _perform(self, action, configured, busy_check):
        if not self.allow_install:
            raise InstallError("工作台已停止安装或更新 WorkBuddy，请使用官方指南准备程序后重新检测。")
        if busy_check():
            raise InstallError("本地 Agent 正在对话，请等待结束后再安装或更新")
        before = self.status(configured, ignore_operation=True)
        if self.quarantined:
            raise InstallError(before["message"])
        if before["installed"] and before["update_available"] is False:
            return "WorkBuddy 已是最新版本"
        if action == "install":
            if not before["can_install"]:
                raise InstallError(before["message"] if before["installed"] else "当前程序路径不允许自动安装")
            source = "npm" if self._npm_ready() else "native"
        else:
            if not before["can_update"]:
                raise InstallError(before["message"] if before["installed"] else "未检测到可自动更新的 WorkBuddy")
            source = before["install_source"]
        latest = before["latest_version"]
        if latest is None:
            raise InstallError("暂时无法核对官方最新版本，请稍后重试")
        if busy_check():
            raise InstallError("本地 Agent 正在对话，请等待结束后再安装或更新")
        if source == "npm":
            npm = self._npm_ready()
            if not npm:
                raise InstallError("npm 安装需要 Node.js 18.20 或更高版本")
            result = self._run([npm, "install", "-g", PACKAGE + "@latest",
                                "--registry=" + NPM_REGISTRY], 600)
            if result is None or result.returncode != 0:
                raise InstallError("npm 安装 WorkBuddy 失败，请检查网络和 Node.js")
        elif action == "update":
            result = self._run([before["executable"], "update"], 300)
            if result is None or result.returncode != 0:
                raise InstallError("WorkBuddy 原生更新失败")
        else:
            self._native_install(latest)
        after = self.status(configured, include_latest=False)
        if not after["installed"] or after["install_source"] != source:
            raise InstallError("安装程序已退出，但工作台入口未通过版本验证；请检查 PATH 或安装位置")
        if _version_key(after["version"]) < _version_key(latest):
            raise InstallError("安装程序已退出，但工作台仍检测到旧版本；请检查 PATH 优先级")
        return "WorkBuddy 已安装并通过版本验证" if action == "install" else "WorkBuddy 已更新并通过版本验证"

    def start(self, action, configured="", *, busy_check=lambda: False):
        if not self.allow_install:
            raise InstallError("工作台已停止安装或更新 WorkBuddy，请使用官方指南准备程序后重新检测。")
        if action not in ("install", "update"):
            raise ValueError("不支持的操作")
        with self._lock:
            if self._quarantined:
                raise RuntimeError(self._quarantine_message())
            if self._operation["state"] == "running":
                raise RuntimeError("已有 WorkBuddy 安装或更新任务正在运行")
            if busy_check():
                raise ValueError("本地 Agent 正在对话，请等待结束后再安装或更新")
            self._operation = {"state": "running", "action": action,
                               "message": "正在安装 WorkBuddy…" if action == "install" else "正在更新 WorkBuddy…"}
            self._task = asyncio.create_task(self._worker(action, configured, busy_check))
            return dict(self._operation)

    async def _worker(self, action, configured, busy_check):
        try:
            message = await asyncio.to_thread(self._perform, action, configured, busy_check)
            state = "succeeded"
        except Exception as error:
            # Never return subprocess output or exception details that may contain
            # local paths, login state, registry credentials, or downloaded data.
            message = str(error) if isinstance(error, InstallError) else "WorkBuddy 安装或更新失败，请检查网络后重试"
            state = "failed"
        with self._lock:
            self._operation = {"state": state, "action": action, "message": message}
            self._latest_cache.clear()

    async def wait(self):
        task = self._task
        if task:
            await task
