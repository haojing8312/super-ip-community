"""Fixed preparation adapters; no user supplied commands or download sources."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

import httpx

from . import __version__
from .components import ComponentCatalog
from .local_agent import AgentConfig, cli_command
from .media import MediaConfig, load_config
from .media_runner import terminate_tree
from .setup_service import PreparationIssue
from .runtime_paths import component_root, shared_node

FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.2-essentials_build.zip"
FFMPEG_SHA256 = "60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba"
FFMPEG_MAX_BYTES = 180 * 1024 * 1024
FFMPEG_BYTES = 114768076
FFMPEG_SOURCES = (
    "https://mirror.community.invalid/components/video/ffmpeg-9.0.2/ffmpeg-9.0.2-essentials_build.zip",
    "https://community.invalid/components/video/ffmpeg-9.0.2/ffmpeg-9.0.2-essentials_build.zip",
    "https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/ffmpeg-9.0.2-essentials_build.zip",
    FFMPEG_URL,
)
FFMPEG_DOWNLOAD_HOSTS = {
    "mirror.community.invalid", "community.invalid",
    "www.gyan.dev", "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
}


def render_root():
    return component_root("video-render")


def find_render_browser(config):
    runtime = render_root() / 'runtime'
    if getattr(sys, 'frozen', False) or (runtime / 'browser-pin.json').is_file():
        from .render_browser import pinned_browser
        from .media_runner import MediaFailure
        try:
            return pinned_browser(runtime)
        except MediaFailure:
            return None
    choices = [config.get("render_browser", ""), os.environ.get("SUPERIP_TALKCRAFT_BROWSER", ""),
               r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
               r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
               r"C:\Program Files\Google\Chrome\Application\chrome.exe",
               r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]
    return next((str(Path(p).resolve()) for p in choices if p and Path(p).is_file()), None)


def file_identity(value):
    path = Path(shutil.which(value) or value) if value else None
    try:
        stat = path.stat()
        return [str(path.resolve()), stat.st_size, stat.st_mtime_ns]
    except (OSError, AttributeError):
        return [value, None]


def run_process(command, *, cwd, checkpoint, timeout=120):
    """Poll a bounded child process without exposing raw output to the UI."""
    checkpoint()
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(list(map(str, command)), cwd=cwd, stdout=output, stderr=subprocess.STDOUT,
                                   **({"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}))
        deadline = time.monotonic() + timeout
        def fail(message, code):
            from .diagnostics.error_details import error_excerpt
            from .support_diagnostics import utc_now
            try:
                output.seek(0, 2)
                size = output.tell()
                output.seek(0)
                first = output.read(65536)
                output.seek(max(len(first), size - 65536))
                evidence = {"action": "setup_render", "code": code, "exit_code": process.poll(),
                            "duration_ms": round((time.monotonic() - deadline + timeout) * 1000),
                            "captured_at": utc_now(), "error": error_excerpt((first + b'\n' + output.read(65536)).decode('utf-8', errors='replace'))}
                (Path(cwd) / 'diagnostic-process-failure.json').write_text(json.dumps(evidence, ensure_ascii=False), encoding='utf-8')
            except OSError:
                pass
            raise PreparationIssue(message, code=code)
        try:
            while process.poll() is None:
                checkpoint()
                if time.monotonic() > deadline:
                    fail("试运行用时较长，已停止。请关闭占用电脑的程序后重试。", "probe_timeout")
                time.sleep(.15)
            if process.returncode:
                fail("组件已找到，但实际运行未通过。点击重新检查可再次验证。", "probe_failed")
            output.seek(0)
            return output.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                                   creationflags=0x08000000)
                else:
                    import signal
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=15)


class SetupRuntime:
    def __init__(self, app, authenticated, directory, confirm_directory):
        self.app, self.authenticated = app, authenticated
        self.directory, self.confirm_directory = directory, confirm_directory
        self.root = app.state.settings.data_dir
        self.catalog = ComponentCatalog(app, self.root)
        self.login_process = None
        from .managed_codebuddy import ManagedCodeBuddy
        self.managed_agent = ManagedCodeBuddy(self.root)

    def close_login(self):
        if self.login_process is not None:
            terminate_tree(self.login_process)
            self.login_process = None

    def session_stamp(self):
        return self.app.state.local_agent_session_stamp()

    def mutation_lock(self):
        updater = getattr(self.app.state, "updater", None)
        return updater.lock if updater else nullcontext()

    def guard(self, owner):
        session = self.app.state.store.get_session()
        if not session or str(session.get("user", {}).get("id")) != owner:
            raise PreparationIssue("请登录原账号后继续准备。", code="session_changed", status="interrupted")
        updater = getattr(self.app.state, "updater", None)
        if updater and (updater.installing or updater.scheduled):
            raise PreparationIssue("软件正在更新，请更新完成后再准备。", code="update_busy")

    def fingerprint(self, owner):
        return self._hash(self.item_fingerprints(owner))

    def fingerprint_for_items(self, items):
        return self._hash(items)

    @staticmethod
    def _hash(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def legacy_fingerprint(self, owner):
        """Read pre-component records without treating their old hash as new evidence."""
        config = load_config(self.app.state.store, owner)
        agent = self.app.state.local_agent_config(owner).model_dump()
        paths = [config.get(k, "") for k in ("ffmpeg", "ffprobe", "asr_python", "asr_model_dir", "align_python", "align_model_dir", "render_browser")]
        paths += [agent.get("executable") or agent["provider"], str(shared_node(render_root() / "runtime")),
                  str(render_root() / "runtime/package-lock.json")]
        value = [__version__, str(self.root.resolve()), self.session_stamp(), config, agent, [file_identity(p) for p in paths]]
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def item_fingerprints(self, owner):
        """Only inputs consumed by each real probe; no login, defaults or product version.

        Directory mtimes change when caches are written. Inspect dependencies
        without importing libraries, scanning speech models or running subprocesses.
        """
        config = load_config(self.app.state.store, owner)
        agent = self.app.state.local_agent_config(owner).model_dump()

        video = [file_identity(config.get(key) or key) for key in ("ffmpeg", "ffprobe")]
        try:
            command = cli_command(agent["provider"], agent.get("executable", ""))
        except ValueError:
            command = [agent.get("executable") or agent["provider"]]
        runtime = render_root() / "runtime"
        render = [video, file_identity(str(shared_node(runtime))), file_identity(find_render_browser(config)),
                  [file_identity(str(runtime / "node_modules" / package / "package.json"))
                   for package in ("@remotion/renderer", "@remotion/bundler", "remotion", "react")]]
        inputs = {"directory": [str(self.root.resolve()), self.root.is_dir()], "video": video,
                  "agent": [agent, [file_identity(p) for p in command]],
                  "render": render}
        return {key: self._hash(value) for key, value in inputs.items()}

    def plan(self, owner, scope):
        config = load_config(self.app.state.store, owner)
        video_missing = not all(shutil.which(config.get(k) or k) for k in ("ffmpeg", "ffprobe"))
        directory = self.directory()
        try:
            free = shutil.disk_usage(self.root).free
        except OSError:
            free = None
        return {"id": hashlib.sha256((self.fingerprint(owner) + scope + json.dumps(directory, sort_keys=True)).encode()).hexdigest(),
                "scope": scope, "download_bytes": FFMPEG_MAX_BYTES if video_missing else 0,
                "download_is_estimate": True,
                "required_free_bytes": 2 * 1024**3,
                "free_bytes": free, "directory": directory,
                "notice": "下载量为估算；AI 助手和缺失的渲染浏览器会另行下载。已有可用组件会复用。"}

    def recover(self):
        with self.app.state.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS environment_setup_jobs (user_id TEXT PRIMARY KEY, status TEXT NOT NULL)")
            db.execute("UPDATE environment_setup_jobs SET status='interrupted' WHERE status='running'")
            db.execute("CREATE TABLE IF NOT EXISTS source_platform_setup_jobs (user_id TEXT PRIMARY KEY, status TEXT NOT NULL)")
            db.execute("UPDATE source_platform_setup_jobs SET status='interrupted' WHERE status='running'")

    def reserve_run(self, owner):
        with self.app.state.store.transaction() as db:
            db.execute("INSERT INTO environment_setup_jobs VALUES(?, 'running') ON CONFLICT(user_id) DO UPDATE SET status='running'", (owner,))

    def release_run(self, owner):
        with self.app.state.store.transaction() as db:
            db.execute("UPDATE environment_setup_jobs SET status='finished' WHERE user_id=?", (owner,))

    def save_media(self, owner, patch, checkpoint, before=None):
        with self.mutation_lock():
            checkpoint()
            current = load_config(self.app.state.store, owner)
            if before is not None and any(current.get(k) != before.get(k) for k in patch):
                raise PreparationIssue("制作设置刚刚发生变化，请重新检查后继续。", code="config_changed")
            validated = MediaConfig.model_validate({**{key: value for key, value in current.items()
                                                     if key in MediaConfig.model_fields}, **patch}).model_dump()
            with self.app.state.store.transaction() as db:
                db.execute("INSERT INTO media_config(user_id,value) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value",
                           (owner, json.dumps(validated, ensure_ascii=False)))

    async def prepare(self, key, owner, run, report, checkpoint, stop):
        try:
            checkpoint()
            if key == "agent":
                return await self.agent(owner, run, report, checkpoint)
            if key in {"asr", "alignment"}:
                raise PreparationIssue("本机语音组件已停止支持，历史记录和结果仍可查看。", code="local_speech_retired", action="none", status="unsupported")
            method = self.directory_check if key == "directory" else getattr(self, key)
            return await asyncio.to_thread(method, owner, run, report, checkpoint)
        except httpx.HTTPStatusError as exc:
            raise PreparationIssue("组件下载服务暂时不可用，请稍后重试。", code=f"download_http_{exc.response.status_code}") from None
        except httpx.RequestError:
            raise PreparationIssue("组件下载连接中断，请检查网络后重试。已下载的文件会尽量复用。", code="download_network") from None
        except OSError as exc:
            if exc.errno == 28 or getattr(exc, "winerror", None) == 112:
                raise PreparationIssue("磁盘空间不足，请释放空间后继续准备。", code="disk_space_low", action="directory") from None
            raise PreparationIssue("文件暂时无法读写，请检查保存位置权限，或关闭占用文件的程序后重试。", code="file_access_failed") from None

    def directory_check(self, owner, run, report, checkpoint):
        checkpoint()
        if shutil.disk_usage(self.root).free < 256 * 1024**2:
            raise PreparationIssue("保存位置空间不足，请更换位置或释放空间。", code="disk_space_low", action="directory")
        with tempfile.TemporaryDirectory(prefix="check-", dir=self.scratch(owner)) as folder:
            path = Path(folder) / "写入检查.txt"
            path.write_text("超级 IP 工作台", encoding="utf-8")
            moved = path.with_name("读取检查.txt")
            path.rename(moved)
            if moved.read_text(encoding="utf-8") != "超级 IP 工作台":
                raise PreparationIssue("保存位置读写检查未通过，请选择其他文件夹。", action="directory")
        return {"message": "资料可以正常保存和读取。", "evidence": "write_rename_read"}

    def scratch(self, owner):
        path = self.root / "setup-checks" / hashlib.sha256(owner.encode()).hexdigest()[:24]
        path.mkdir(parents=True, exist_ok=True)
        return path

    def video(self, owner, run, report, checkpoint):
        config = load_config(self.app.state.store, owner)
        original = dict(config)
        paths = None
        checked = self.catalog._video(config)
        if checked["status"] != "ready":
            if not run["install"]:
                raise PreparationIssue("视频读写工具需要准备，点击自动准备即可安装。", code="video_missing")
            if os.name != "nt":
                raise PreparationIssue("自动准备视频工具目前支持 Windows。", status="unsupported")
            if any(config.get(k) not in (None, "", k) and not str(config[k]).startswith(str(self.root / "runtimes/video-tools")) for k in ("ffmpeg", "ffprobe")):
                raise PreparationIssue("你指定的视频工具运行异常，请在制作设置检查；现有路径已保留。", action="media")
            paths = self.install_video(report, checkpoint)
            config.update(paths)
        report("verifying", "正在制作一段测试视频，检查画面、声音和字幕…")
        with tempfile.TemporaryDirectory(prefix="video-", dir=self.scratch(owner)) as folder:
            self.video_probe(config, Path(folder), checkpoint)
        if paths:
            report("configuring", "正在保存视频工具位置…")
            self.save_media(owner, paths, checkpoint, before=original)
        return {"message": "测试视频已导出，画面、音轨和字幕编码检查通过。", "evidence": "encode_subtitle_probe_decode"}

    def install_video(self, report, checkpoint):
        target = self.root / "runtimes/video-tools/ffmpeg-9.0.2"
        cache = self.root / "components/downloads"
        cache.mkdir(parents=True, exist_ok=True)
        archive = cache / "ffmpeg-9.0.2.zip"
        def digest(path):
            with path.open("rb") as handle:
                return hashlib.file_digest(handle, "sha256").hexdigest()
        if not archive.is_file() or digest(archive) != FFMPEG_SHA256:
            # An older invalid archive must never hide an incomplete new download.
            archive.unlink(missing_ok=True)
            partial = archive.with_suffix(".partial")
            if partial.is_file() and partial.stat().st_size == FFMPEG_BYTES and digest(partial) == FFMPEG_SHA256:
                partial.replace(archive)
            last_error = None
            for source_index, source in enumerate(FFMPEG_SOURCES):
                checkpoint()
                if archive.is_file():
                    break
                for attempt in range(2):
                    checkpoint()
                    offset = partial.stat().st_size if partial.exists() else 0
                    if offset == FFMPEG_BYTES and digest(partial) == FFMPEG_SHA256:
                        partial.replace(archive)
                        break
                    if offset >= FFMPEG_BYTES:
                        partial.unlink()  # Only our own invalid cache file.
                        offset = 0
                    report("downloading", "正在继续下载视频工具…" if offset else "正在下载视频工具…",
                           downloaded_bytes=offset, total_bytes=FFMPEG_BYTES, bytes_per_second=0)
                    try:
                        headers = {"Accept-Encoding": "identity"}
                        if offset:
                            headers["Range"] = f"bytes={offset}-"
                        with httpx.Client(timeout=httpx.Timeout(15, connect=8), follow_redirects=True, max_redirects=5) as client:
                            with client.stream("GET", source, headers=headers) as response:
                                response.raise_for_status()
                                if any(url.scheme != "https" or url.host not in FFMPEG_DOWNLOAD_HOSTS
                                       for url in [*(item.url for item in response.history), response.url]):
                                    raise PreparationIssue("组件来源未通过检查，请稍后重试。", code="download_source_invalid")
                                if response.status_code == 206:
                                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("content-range", ""))
                                    if not match or not (int(match[1]) == offset <= int(match[2]) < int(match[3]) == FFMPEG_BYTES):
                                        raise httpx.ReadError("invalid download range")
                                elif response.status_code == 200:
                                    offset = 0  # This source ignores Range; safely replace rather than append.
                                else:
                                    raise httpx.ReadError("unexpected download response")
                                if response.headers.get("content-encoding", "identity") != "identity":
                                    raise httpx.ReadError("encoded download cannot be resumed")
                                started, initial, last = time.monotonic(), offset, 0.
                                with partial.open("ab" if offset else "wb") as handle:
                                    # Unbuffered chunks preserve even small transfers before a disconnect.
                                    for chunk in response.iter_bytes():
                                        checkpoint()
                                        if offset + len(chunk) > FFMPEG_BYTES:
                                            raise PreparationIssue("视频工具下载大小异常，请重试。", code="download_size_invalid")
                                        handle.write(chunk)
                                        offset += len(chunk)
                                        elapsed = time.monotonic() - started
                                        if elapsed > 1200:
                                            raise PreparationIssue("本次下载用时较长，已保留下载进度，请稍后继续准备。", code="download_timeout")
                                        if offset < FFMPEG_BYTES and source_index < len(FFMPEG_SOURCES)-1 and elapsed > 20 and (offset-initial)/elapsed < 128 * 1024:
                                            raise httpx.ReadTimeout("source too slow")
                                        if time.monotonic() - last > 1:
                                            last = time.monotonic()
                                            report("downloading", "正在下载视频工具…", downloaded_bytes=offset, total_bytes=FFMPEG_BYTES,
                                                   bytes_per_second=int((offset-initial)/max(.1, last-started)))
                        if offset < FFMPEG_BYTES:
                            raise httpx.ReadError("incomplete download")
                        if digest(partial) != FFMPEG_SHA256:
                            partial.unlink()
                            last_error = PreparationIssue("下载的文件不完整，请重新准备视频读写组件。", code="download_hash_invalid")
                            break
                        partial.replace(archive)
                        break
                    except (httpx.RequestError, httpx.HTTPStatusError) as exc:
                        last_error = exc
                        if isinstance(exc, httpx.HTTPStatusError) or (
                                isinstance(exc, httpx.ReadTimeout) and source_index < len(FFMPEG_SOURCES)-1):
                            break
                        if attempt == 0:
                            report("downloading", "下载连接中断，正在从已有进度继续…")
                    except PreparationIssue as exc:
                        if exc.code != "download_size_invalid":
                            raise
                        partial.unlink(missing_ok=True)
                        last_error = exc
                        break
                if not archive.is_file() and source_index < len(FFMPEG_SOURCES)-1:
                    report("downloading", "当前下载较慢或暂不可用，正在切换来源并续传…")
            if not archive.is_file():
                raise last_error or PreparationIssue("组件下载未完成，请重试。")
        checkpoint()
        report("installing", "正在安装视频工具，无需配置路径…")
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as bundle:
            for name in ("ffmpeg.exe", "ffprobe.exe", "LICENSE", "README.txt"):
                matches = [i for i in bundle.infolist() if Path(i.filename).name == name]
                if len(matches) != 1 or matches[0].file_size > 250 * 1024**2:
                    raise PreparationIssue("视频工具安装包内容异常，请重试。", code="archive_invalid")
                checkpoint()
                destination = target / name
                stage = target / (name + ".new")
                with bundle.open(matches[0]) as source, stage.open("wb") as output:
                    shutil.copyfileobj(source, output)
                stage.replace(destination)
        return {k: str(target / (k + ".exe")) for k in ("ffmpeg", "ffprobe")}

    def video_probe(self, config, folder, checkpoint):
        (folder / "sample.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n超级 IP 工作台准备检查\n", encoding="utf-8")
        ffmpeg, probe = config["ffmpeg"], config["ffprobe"]
        run_process([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=0x262626:s=640x360:r=24:d=1",
                     "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-vf", "subtitles=sample.srt", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                     "-c:a", "aac", "-t", "1", "sample.mp4"], cwd=folder, checkpoint=checkpoint)
        data = json.loads(run_process([probe, "-v", "error", "-show_streams", "-show_format", "-of", "json", "sample.mp4"], cwd=folder, checkpoint=checkpoint))
        if not {"audio", "video"}.issubset({s.get("codec_type") for s in data["streams"]}) or float(data["format"]["duration"]) < .9:
            raise PreparationIssue("视频工具检查未通过，请重新准备视频工具。", code="media_probe_invalid")
        run_process([ffmpeg, "-v", "error", "-i", "sample.mp4", "-f", "null", "-"], cwd=folder, checkpoint=checkpoint)
        run_process([ffmpeg, "-v", "error", "-i", "sample.mp4", "-frames:v", "1", "cover.png"], cwd=folder, checkpoint=checkpoint)
        from PIL import Image
        with Image.open(folder / "cover.png") as image:
            image.verify()

    async def agent(self, owner, run, report, checkpoint):
        config = self.app.state.local_agent_config(owner)
        saved = self.app.state.store.one("SELECT value FROM local_agent_settings WHERE user_id=?", (owner,))
        if not saved and run["install"]:
            config = AgentConfig(provider="codebuddy")
        try:
            cli_command(config.provider, config.executable)
        except ValueError:
            if not run['install']:
                raise PreparationIssue('AI 助手尚未准备，请开始自动准备。', action='retry', code='agent_missing') from None
            before_config = self.app.state.local_agent_config(owner)
            def install():
                installer = self.app.state.codebuddy_installer
                with installer._lock:
                    if installer.running or installer.quarantined or self.app.state.local_agent_busy:
                        raise PreparationIssue('AI 助手正在使用，空闲后可继续准备。', code='agent_busy')
                    installer._operation = {'state': 'running', 'action': 'prepare', 'message': '正在准备 AI 助手'}
                try:
                    return self.managed_agent.ensure(checkpoint, report)
                finally:
                    with installer._lock:
                        installer._operation = {'state': 'idle', 'action': None, 'message': ''}
            executable = await asyncio.to_thread(install)
            checkpoint()
            if self.app.state.local_agent_config(owner) != before_config:
                raise PreparationIssue('AI 设置刚刚变化，已保留新的设置。', code='config_changed')
            if saved:
                from .atomic_json import _atomic_json
                backup = self.root / 'setup' / 'previous-agent-settings' / (hashlib.sha256(owner.encode()).hexdigest() + '.json')
                if not backup.exists():
                    _atomic_json(backup, before_config.model_dump())
            config = AgentConfig(provider='codebuddy', executable=executable)
            self.app.state.setup_agent_save(config, {'user': {'id': owner}})
        checkpoint()
        if not saved and run["install"]:
            self.app.state.setup_agent_save(config, {"user": {"id": owner}})
        if not run["model_test"]:
            from .agent_models import discover_agent_models, ModelDiscoveryError
            try:
                result = await discover_agent_models(cli_command(config.provider, config.executable),
                                                     provider=config.provider, cwd=self.scratch(owner))
            except ModelDiscoveryError:
                raise PreparationIssue('AI 助手连接暂未确认，请稍后重试。', code='agent_probe_failed') from None
            checkpoint()
            if not result.get('account_available'):
                raise PreparationIssue('请登录 AI 助手，完成后将自动继续。', status='waiting_user', action='login', code='agent_login_required')
            if self.app.state.local_agent_config(owner) != config:
                raise PreparationIssue('AI 设置刚刚变化，请重新准备。', code='config_changed')
            return {'message': 'AI 助手与账号配置已读取；首次创作时验证实际模型调用。',
                    'evidence': 'sdk_account_configuration_only'}
        report("verifying", "正在测试 AI 助手能否回复，最多等待一分钟…")
        try:
            await self.app.state.setup_agent_test(config, {"user": {"id": owner}})
        except Exception:
            raise PreparationIssue("AI 助手还没有成功回复。请完成登录；已登录可检查模型或额度后重试。", status="waiting_user", action="login", code="agent_test_failed") from None
        checkpoint()
        if saved and self.app.state.local_agent_config(owner) != config:
            raise PreparationIssue("AI 设置刚刚发生变化，请重新检查。", code="config_changed")
        path = self.scratch(owner) / "agent-check.txt"
        path.write_text("SUPERIP_AGENT_OK", encoding="utf-8")
        if path.read_text(encoding="utf-8") != "SUPERIP_AGENT_OK":
            raise PreparationIssue("AI 回复保存检查未通过。")
        return {"message": "AI 已成功回复，可以读取和保存文件；工作台工具请在具体任务中检查。", "evidence": "model_reply_and_local_readback"}

    def render(self, owner, run, report, checkpoint):
        config = load_config(self.app.state.store, owner)
        native_manager = getattr(self.app.state, 'runtime_components', None)
        if native_manager and native_manager.status('native-edit', owner=owner)['status'] not in {'ready', 'unavailable'}:
            if not run['install']:
                raise PreparationIssue('剪辑工具尚未准备，请开始自动准备。', code='native_runtime_missing')
            from .runtime_components import RuntimeComponentError
            try:
                with self.app.state.updater.lock:
                    checkpoint()
                    native_state = native_manager.prepare(owner, 'native-edit')
            except RuntimeComponentError as exc:
                raise PreparationIssue(exc.message, code=exc.code,
                    action='directory' if 'disk' in exc.code else 'retry') from None
            while native_state['status'] in {'running', 'running_other'}:
                try:
                    checkpoint()
                except BaseException:
                    if native_state['status'] == 'running':
                        native_manager.cancel(owner, 'native-edit')
                    raise
                report('downloading', native_state.get('message') or '正在准备 AI 剪辑工具…')
                time.sleep(.2)
                native_state = native_manager.status('native-edit', owner=owner)
            if native_state['status'] != 'ready':
                raise PreparationIssue(native_state.get('message') or '剪辑工具准备失败，进度已保留。', code='native_runtime_missing')
        manager = getattr(self.app.state, "runtime_components", None)
        if manager and manager.status("video-render", owner=owner)["status"] not in {"ready", "unavailable"}:
            if not run["install"]:
                raise PreparationIssue("请先准备视频包装组件，再继续检查。", code="render_runtime_missing")
            from .runtime_components import RuntimeComponentError
            try:
                with self.app.state.updater.lock:
                    checkpoint()
                    state = manager.prepare(owner, "video-render")
                while state["status"] in {"running", "running_other"}:
                    try:
                        checkpoint()
                    except BaseException:
                        if state["status"] == "running":
                            manager.cancel(owner, "video-render")
                        raise
                    report("downloading", state.get("message") or "正在准备视频包装组件…")
                    time.sleep(.2)
                    state = manager.status("video-render", owner=owner)
                if state["status"] != "ready":
                    raise PreparationIssue(state.get("message") or "视频包装组件未准备完成，请重试。", code="render_runtime_missing")
            except RuntimeComponentError as exc:
                raise PreparationIssue(exc.message, code=exc.code) from None
        runtime = render_root() / "runtime"
        node = shared_node(runtime)
        renderer = runtime / "node_modules/@remotion/renderer"
        if not node.is_file() or not renderer.is_dir():
            raise PreparationIssue("视频包装组件不完整，请在组件与依赖中准备后重试。", code="render_runtime_missing")
        browser = find_render_browser(config)
        downloaded_browser = False
        folder = self.scratch(owner) / "render"
        folder.mkdir(exist_ok=True)
        if not browser:
            if getattr(sys, 'frozen', False):
                raise PreparationIssue('随包渲染浏览器未通过校验，请重试组件准备。', code='render_runtime_missing', action='retry')
            if not run["install"]:
                raise PreparationIssue("视频包装需要渲染浏览器，点击自动准备即可获取。", code="browser_missing")
            report("downloading", "正在获取视频包装所需的浏览器…")
            script = "const r=require(process.argv[1]);r.ensureBrowser({logLevel:'error'}).then(b=>console.log(JSON.stringify(b))).catch(()=>process.exit(1))"
            output = run_process([node, "-e", script, renderer], cwd=folder, checkpoint=checkpoint, timeout=600)
            try:
                browser = json.loads(output.strip().splitlines()[-1])["path"]
            except (ValueError, KeyError, IndexError):
                raise PreparationIssue("渲染浏览器未能下载完成，请检查网络后重试。", code="browser_download_failed") from None
            downloaded_browser = True
        report("verifying", "正在检查视频包装能否正常生成画面…")
        # Compile and render an isolated Remotion composition using the shipped packages.
        # No demo media, user media, or third-party page is loaded.
        import math, struct, wave
        public = folder / "public"
        public.mkdir(exist_ok=True)
        with wave.open(str(public / "tone.wav"), "wb") as audio:
            audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(16000)
            audio.writeframes(b"".join(struct.pack("<h", int(2000 * math.sin(i * 440 * 2 * math.pi / 16000))) for i in range(16000)))
        entry = folder / "index.tsx"
        entry.write_text("import React from 'react'; import {registerRoot,Composition,AbsoluteFill,Audio,staticFile} from 'remotion';\n"
            "const Scene=()=> <AbsoluteFill style={{background:'#242424',color:'#dbc18c',fontSize:32,justifyContent:'center',alignItems:'center'}}>超级 IP 工作台<Audio src={staticFile('tone.wav')}/></AbsoluteFill>;\n"
            "registerRoot(()=> <Composition id='SetupCheck' component={Scene} durationInFrames={24} fps={24} width={640} height={360}/>);", encoding="utf-8")
        script = r'''const path=require('path');const root=process.argv[1];const {bundle}=require(path.join(root,'@remotion/bundler'));const r=require(path.join(root,'@remotion/renderer'));(async()=>{const url=await bundle({entryPoint:process.argv[2],publicDir:process.argv[3],outDir:process.argv[4],webpackOverride:c=>({...c,resolve:{...c.resolve,modules:[root,...(c.resolve?.modules||[])]}})});const composition=await r.selectComposition({serveUrl:url,id:'SetupCheck',browserExecutable:process.argv[5],logLevel:'error'});await r.renderMedia({serveUrl:url,composition,codec:'h264',outputLocation:process.argv[6],browserExecutable:process.argv[5],concurrency:1,logLevel:'error'});})().catch(error=>{process.stderr.write(String(error.stack||error)+'\n');process.exitCode=1;});'''
        run_process([node, "-e", script, runtime / "node_modules", entry, public, folder / "bundle", browser, folder / "render.mp4"],
                    cwd=folder, checkpoint=checkpoint, timeout=240)
        data = json.loads(run_process([config["ffprobe"], "-v", "error", "-show_streams", "-show_format", "-of", "json", "render.mp4"], cwd=folder, checkpoint=checkpoint))
        if not {"video", "audio"}.issubset({v.get("codec_type") for v in data["streams"]}) or float(data["format"]["duration"]) < .9:
            raise PreparationIssue("视频包装检查未通过，请重新检查。", code="render_invalid")
        run_process([config["ffmpeg"], "-v", "error", "-i", "render.mp4", "-f", "null", "-"], cwd=folder, checkpoint=checkpoint)
        if downloaded_browser:
            self.save_media(owner, {"render_browser": browser}, checkpoint, before=config)
        return {"message": "视频包装检查通过，画面和声音可以正常播放。", "evidence": "remotion_render_audio_video_decode"}

    def extras(self, owner, scope):
        auth = {"user": {"id": owner}}
        results = []
        platform_setup = getattr(self.app.state, "source_platform_setup", None)
        if platform_setup:
            try:
                if platform_setup.status(owner)["status"] not in {"ready", "opening", "checking", "waiting_login", "cancelling"}:
                    platform_setup.start(owner, interactive=False)
            except ValueError:
                pass  # The always-visible login step supplies the specific next action.
        try:
            cloud = self.app.state.cloud_media.capabilities(owner)
            results.append({"id": "cloud", "title": "云端配音与数字人", "status": "checked" if cloud.get("enabled") else "waiting_user",
                            "message": "已检查服务接入；生成时还需声音、形象及足够积分，未执行付费测试。", "action": "media"})
        except Exception:
            results.append({"id": "cloud", "title": "云端配音与数字人", "status": "waiting_user", "message": "暂时无法检查服务，请稍后重试。", "action": "media"})
        if scope == "complete":
            for item in (self.catalog._workbuddy(owner), *self.catalog._production(load_config(self.app.state.store, owner))):
                results.append({"id": item["id"], "title": item["title"], "status": "checked" if item["status"] in {"ready", "optional"} else "waiting_user",
                                "message": item["message"], "action": "workbuddy" if item["id"] == "workbuddy" else "media"})
            try:
                publishing = self.app.state.publishing.browser_accounts.catalog(owner)
                for platform in publishing.get("platforms", []):
                    accounts = [item for item in publishing.get("accounts", []) if item.get("platform") == platform["id"] and item.get("selectable") is True]
                    message = ("账号授权已保存。发布前请检查目标账号和作品，提交后可查看发布结果。" if accounts else "尚未保存有效授权，请在官方窗口登录。")
                    if not publishing.get("configured"):
                        message = "需要可用的 Edge 或 Chrome 浏览器后才能登录平台。"
                    results.append({"id": "platform-" + platform["id"], "title": platform["name"],
                                    "status": "checked" if accounts else "waiting_user", "message": message, "action": "publishing"})
            except Exception:
                results.append({"id": "platforms", "title": "平台账号与发布", "status": "waiting_user",
                                "message": "暂时无法读取平台授权，请打开平台连接重新检查。", "action": "publishing"})
        return results
