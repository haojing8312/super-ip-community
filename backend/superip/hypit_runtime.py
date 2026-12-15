"""Pinned, independently installed Hypit runtime for reference video projects."""
from __future__ import annotations

import base64
from contextlib import nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback
import uuid

import httpx

from .media import load_config
from .media_runner import MediaFailure, child_options, terminate_tree
from .runtime_paths import shared_node

HYPIT_VERSION = "0.3.1"
NPM_VERSION = "11.6.2"
REGISTRY = "https://registry.npmjs.org/"
OLD_MODULES = frozenset({"media-pipeline", "media-track", "typography-track",
                         "render-hyperframes", "svs", "run-markup",
                         "provider-media-local", "provider-hyperframes-local"})


def plan_compatibility(source, sheets=None):
    declarations=[]
    for text in [source,*(sheets or {}).values()]:
        markup=re.sub(r"<!--.*?-->|<!\[CDATA\[.*?\]\]>","",text,flags=re.DOTALL)
        declarations.extend(re.findall(r"<(?:\?svml|import)\b[^>]*>",markup))
    old=any(re.search(r'''\b(?:from|using)\s*=\s*(['"])@hypit/'''+re.escape(name)+r'''(?:@[^'"]*)?\1''',declaration)
            for name in OLD_MODULES for declaration in declarations)
    return {"status": "needs_update" if old else "current", "version": HYPIT_VERSION,
            "message": "这份画面方案使用旧版格式。请让 WorkBuddy 读取原方案并保存兼容新版的方案，口播稿可保留。" if old else ""}


def validate_runtime(config):
    entry = Path(config.get("hypit_entry") or "")
    if not entry.is_file():
        raise MediaFailure("hypit_unavailable", "视频合成环境尚未准备，请点击“准备视频合成环境”后再制作。")
    node = config.get("node_executable") or str(shared_node())
    try:
        result = subprocess.run([node, "--version"], capture_output=True, timeout=15,
                                stdin=subprocess.DEVNULL, **child_options())
        match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)\s*", result.stdout.decode().strip())
        if result.returncode or not match or tuple(map(int, match.groups())) < (22, 15, 0):
            raise MediaFailure("hypit_node_incompatible", "视频合成需要 Node.js 22.15 或更高版本，请准备环境或检查高级设置。")
        result = subprocess.run([node, str(entry), "--version"], capture_output=True,
                                timeout=30, stdin=subprocess.DEVNULL, **child_options())
        version = result.stdout.decode("utf-8", errors="replace").strip()
        if result.returncode or version != HYPIT_VERSION:
            raise MediaFailure("hypit_version_incompatible", f"当前视频合成工具与方案格式不兼容，请准备 Hypit {HYPIT_VERSION} 后再制作。")
        return version
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise MediaFailure("hypit_unavailable", "无法运行视频合成工具，请重新检查环境或调整高级设置。") from exc


def existing_browsers(media, managed_root):
    """Look only in known browser caches; never scan user media directories."""
    candidates=[]
    if media.get("render_browser"):
        candidates.append(Path(media["render_browser"]))
    roots=[Path(managed_root), Path.home()/".cache/hypit/html-rasterizer/chrome",
           Path(os.environ.get("LOCALAPPDATA",Path.home()/"AppData/Local"))/"ms-playwright"]
    for root in roots:
        if root.is_dir():
            candidates.extend(sorted(root.rglob("chrome-headless-shell.exe"),key=lambda p:p.stat().st_mtime,reverse=True))
    return list(dict.fromkeys(str(p.resolve()) for p in candidates if p.is_file()))[:4]


def runtime_environment(state_home, node=None, ffmpeg=None):
    paths=[str(Path(item).parent) for item in (node,ffmpeg) if item]
    if os.name=="nt":
        windows=Path(os.environ.get("SystemRoot","C:/Windows"))
        paths += [str(windows/"System32"),str(windows/"System32/WindowsPowerShell/v1.0")]
    paths.append(os.environ.get("PATH",""))
    return {**os.environ,"PATH":os.pathsep.join(paths),"HYPIT_STATE_HOME":str(state_home)}


def write_project(directory, source, sheets, config, media, browser_cache=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "main.svml").write_text(source, encoding="utf-8")
    for name, text in sheets.items():
        (directory / name).write_text(text, encoding="utf-8")
    (directory / "final.svrun").write_text(
        '<?svml using="@hypit/markup/run@1"?>\n<svrun version="1"><author source="./main.svml"/><target output="final.video"/></svrun>',
        encoding="utf-8")
    (directory / "package.json").write_text(json.dumps({"name": "superip-reference-video", "private": True,
        "type": "module", "hypit": {"project": True}}), encoding="utf-8")
    tools = {"ffmpegPath": media["ffmpeg"], "ffprobePath": media["ffprobe"]}
    browser = {**tools, "workers": 1, "browserGpu": "software"}
    if config.get("chrome_path"):
        browser["chromePath"] = config["chrome_path"]
    elif browser_cache:
        browser["browserCacheDirectory"] = str(browser_cache)
    profile = {"format": "hypit.runtime-local@1", "dataRoot": ".hypit/execution", "credentials": {},
        "endpoints": {"media.local": {"use": "@hypit/media-local", "config": tools},
                      "hyperframes.local": {"use": "@hypit/provider-html-local", "config": browser}}, "bindings": {}}
    (directory / "hypit.runtime.json").write_text(json.dumps(profile), encoding="utf-8")


class HypitEnvironment:
    """Durable per-account preparation; GET only reads status and file identities."""

    def __init__(self, manager):
        self.manager = manager
        self.root = manager.root.parent / "runtimes" / "hypit"
        self.lock = threading.Lock()
        self.active = set()
        self.threads = {}
        self.app = None
        with manager.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS remix_environment(user_id TEXT PRIMARY KEY,value TEXT NOT NULL)")
            for row in db.execute("SELECT user_id,value FROM remix_environment"):
                value = json.loads(row["value"])
                if value["status"] in {"checking", "preparing"}:
                    value.update(status="interrupted", message="上次环境准备已中断，请重新检查或继续准备。", stage="准备已中断")
                    db.execute("UPDATE remix_environment SET value=? WHERE user_id=?", (json.dumps(value), row["user_id"]))

    def owner_root(self, user):
        return self.root / hashlib.sha256(user.encode()).hexdigest()[:24] / HYPIT_VERSION

    def fingerprint(self, user, browser_path=None):
        config = self.manager.config(user)
        media = load_config(self.manager.store, user)
        if browser_path is None:
            row=self.manager.store.one("SELECT value FROM remix_environment WHERE user_id=?",(user,))
            browser_path=json.loads(row["value"]).get("browser_path","") if row else ""
        identities = []
        for value in [config["node_executable"], config["hypit_entry"], config["chrome_path"], browser_path or "",media["ffmpeg"], media["ffprobe"]]:
            path = Path(shutil.which(value) or value) if value else None
            try:
                st = path.stat()
                identities.append([str(path.resolve()), st.st_size, st.st_mtime_ns])
            except (OSError, AttributeError):
                identities.append([value, None])
        return hashlib.sha256(json.dumps([config, identities], sort_keys=True).encode()).hexdigest()

    def status(self, user):
        row = self.manager.store.one("SELECT value FROM remix_environment WHERE user_id=?", (user,))
        value = json.loads(row["value"]) if row else {"status": "unchecked", "stage": "等待检查", "message": "", "error": None, "version": None}
        if value["status"] not in {"checking", "preparing"} and value.get("fingerprint") != self.fingerprint(user):
            missing = not Path(self.manager.config(user)["hypit_entry"]).is_file()
            value = {"status": "missing" if missing else "unchecked", "stage": "等待检查",
                "message": "视频合成环境尚未准备。你可以先分析参考视频和修改口播稿。" if missing else "视频合成设置已变化，请重新检查。",
                "error": None, "version": None}
        return {k: v for k, v in {**value, "required_version": HYPIT_VERSION,
                                  "can_prepare": value["status"] not in {"checking", "preparing"}}.items() if k not in {"fingerprint","browser_path"}}

    def save(self, user, **changes):
        row = self.manager.store.one("SELECT value FROM remix_environment WHERE user_id=?", (user,))
        value = json.loads(row["value"]) if row else {}
        value.update(changes)
        with self.manager.store.transaction() as db:
            db.execute("INSERT INTO remix_environment VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value",
                       (user, json.dumps(value, ensure_ascii=False)))

    def start(self, user, prepare=False):
        updater = getattr(self.app.state, "updater", None) if self.app else None
        with updater.lock if updater else nullcontext(), self.lock:
            if user in self.active:
                return self.status(user)
            self.checkpoint(user)
            if self.manager.active:
                raise MediaFailure("hypit_busy", "视频正在制作，请完成后再准备合成环境。")
            self.active.add(user)
            self.save(user, status="preparing" if prepare else "checking", stage="正在准备" if prepare else "正在检查",
                message="需要联网下载视频合成工具。" if prepare else "正在检查视频合成工具。", error=None, version=None)
            thread=threading.Thread(target=self.run, args=(user, prepare), daemon=True, name="superip-hypit-setup")
            self.threads[user]=thread
            thread.start()
        return self.status(user)

    def shutdown(self, timeout=90):
        self.manager.stop.set()
        with self.lock:threads=list(self.threads.values())
        deadline=time.monotonic()+timeout
        for thread in threads:
            thread.join(max(0,deadline-time.monotonic()))
        return all(not thread.is_alive() for thread in threads)

    def checkpoint(self, user):
        if self.manager.stop.is_set():
            raise MediaFailure("interrupted", "准备已中断，可以稍后继续。")
        if self.app:
            from .setup_service import PreparationIssue
            try:self.app.state.environment_setup.adapter.guard(user)
            except PreparationIssue as exc:raise MediaFailure(exc.code,exc.message) from exc

    def process(self, user, args, cwd, timeout=120):
        self.checkpoint(user)
        env = runtime_environment(self.owner_root(user)/"state",node=args[0])
        cwd.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(list(map(str, args)), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=output, stderr=errors, **child_options())
            try:
                deadline = time.monotonic() + timeout
                while process.poll() is None:
                    self.checkpoint(user)
                    if time.monotonic() > deadline:
                        raise MediaFailure("hypit_setup_timeout", "环境准备用时较长，请检查网络后重试。")
                    time.sleep(.2)
                output.seek(0)
                text = output.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
                errors.seek(0)
                detail = errors.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
                log = self.owner_root(user) / "environment.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                with log.open("a", encoding="utf-8") as handle:
                    handle.write(text + "\n" + detail + "\n")
                if process.returncode:
                    if "programs" in args and "prepare" in args:
                        raise MediaFailure("hypit_browser_unavailable", "合成浏览器未能准备。请检查网络后重试，或在高级设置选择已有的合成浏览器。")
                    raise MediaFailure("hypit_setup_failed", "视频合成环境检查未通过，请检查浏览器和视频工具设置后重试。")
                return text
            finally:
                terminate_tree(process)

    def install_npm(self, user, directory):
        target = directory / "npm"
        if (target / ".prepared").is_file() and (target / "bin/npm-cli.js").is_file():
            return target / "bin/npm-cli.js"
        broker=getattr(self,'dependency_broker',None)
        if broker is not None:
            archive,metadata=broker.npm_bootstrap(NPM_VERSION)
            raw=bytearray(archive.read_bytes())
            if len(raw)>20*1024*1024:raise MediaFailure('hypit_download_invalid','下载文件大小异常，请重试。')
        else:
            return HypitEnvironment._install_npm_official(self,user,directory)
        return HypitEnvironment._extract_npm(self,user,target,raw,metadata)

    def _install_npm_official(self,user,directory):
        target=directory/'npm'
        with httpx.Client(timeout=60, trust_env=False, follow_redirects=False) as client:
            response = client.get(REGISTRY + "npm/" + NPM_VERSION)
            response.raise_for_status()
            metadata = response.json()["dist"]
            if metadata["tarball"] != REGISTRY + f"npm/-/npm-{NPM_VERSION}.tgz":
                raise MediaFailure("hypit_download_invalid", "下载来源不正确，请稍后重试。")
            raw = bytearray()
            with client.stream("GET", metadata["tarball"]) as response:
                response.raise_for_status()
                for block in response.iter_bytes(256 * 1024):
                    self.checkpoint(user)
                    raw.extend(block)
                    if len(raw) > 20 * 1024 * 1024:
                        raise MediaFailure("hypit_download_invalid", "下载文件大小异常，请重试。")
        return HypitEnvironment._extract_npm(self,user,target,raw,metadata)

    def _extract_npm(self,user,target,raw,metadata):
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(raw).digest()).decode()
        if integrity != metadata["integrity"]:
            raise MediaFailure("hypit_download_invalid", "下载文件校验未通过，请重试。")
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
            for item in archive:
                self.checkpoint(user)
                parts = Path(item.name).parts
                if not parts or parts[0] != "package" or item.issym() or item.islnk():
                    raise MediaFailure("hypit_download_invalid", "下载文件结构异常，请重试。")
                dest = (target / Path(*parts[1:])).resolve()
                if not dest.is_relative_to(target.resolve()):
                    raise MediaFailure("hypit_download_invalid", "下载文件路径异常，请重试。")
                if item.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                elif item.isfile():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(item) as source, dest.open("wb") as out:
                        shutil.copyfileobj(source, out)
        (target / ".prepared").write_text(NPM_VERSION, encoding="utf-8")
        return target / "bin/npm-cli.js"

    def run(self, user, prepare):
        initial = self.manager.config(user)
        config = dict(initial)
        directory = self.owner_root(user)
        try:
            self.checkpoint(user)
            if prepare:
                node = str(shared_node())
                self.save(user, stage="正在下载视频合成工具", message="正在下载，完成后会自动检查。")
                skills = (Path(sys._MEIPASS) / "workbuddy/skills" if getattr(sys, "frozen", False)
                          else Path(__file__).resolve().parents[2] / "integrations/workbuddy/skills")
                lock_root = skills / "superip-reference-video" / "references/runtime"
                lock_digest=hashlib.sha256((lock_root/"package-lock.json").read_bytes()).hexdigest()
                marker=directory/"installed-cli.json"
                reused=False
                try:
                    saved=json.loads(marker.read_text(encoding="utf-8"))
                    entry=Path(saved["entry"]).resolve()
                    if saved.get("lock_sha256")==lock_digest and entry.is_relative_to(directory.resolve()):
                        validate_runtime({"node_executable":node,"hypit_entry":str(entry)})
                        config.update(node_executable=node,hypit_entry=str(entry))
                        reused=True
                except (OSError,ValueError,KeyError,TypeError,MediaFailure):pass
                if not reused:
                    npm = self.install_npm(user, directory)
                    # A failed install never removes or mutates a previously working runtime.
                    install = directory / ("installation-" + uuid.uuid4().hex)
                    install.mkdir(parents=True, exist_ok=True)
                    for name in ("package.json", "package-lock.json"):
                        shutil.copyfile(lock_root / name, install / name)
                    npm_config=directory/"npmrc"
                    npm_config.write_text("registry="+REGISTRY+"\nlegacy-peer-deps=true\n",encoding="utf-8")
                    self.process(user, [node, npm, "ci", "--legacy-peer-deps", "--ignore-scripts", "--no-audit", "--no-fund",
                        "--userconfig",npm_config,"--cache",directory/"npm-cache","--registry", REGISTRY], install, timeout=900)
                    config.update(node_executable=node, hypit_entry=str(install / "node_modules/@hypit/hypit/bin/hypit.mjs"))
                    validate_runtime(config)
                    partial=marker.with_suffix(".tmp")
                    partial.write_text(json.dumps({"entry":config["hypit_entry"],"lock_sha256":lock_digest}),encoding="utf-8")
                    partial.replace(marker)
                if self.app:
                    self.app.state.environment_setup.adapter.video(user, {"install": True},
                        lambda stage, message, **kw: self.save(user, stage=message, message=message), lambda: self.checkpoint(user))
            self.save(user, stage="正在检查合成工具", message="正在检查浏览器和视频工具。")
            validate_runtime(config)
            media = load_config(self.manager.store, user)
            checked_fingerprint = self.fingerprint(user)
            for key in ("ffmpeg", "ffprobe"):
                self.process(user, [media[key], "-version"], directory, timeout=15)
            options=self.process(user,[media["ffmpeg"],"-hide_banner","-h","full"],directory,timeout=15)
            if "-fps_mode" not in options:
                if prepare and self.app and media["ffmpeg"] in {"", "ffmpeg"}:
                    adapter=self.app.state.environment_setup.adapter
                    paths=adapter.install_video(lambda stage,message,**kw:self.save(user,stage=message,message=message),lambda:self.checkpoint(user))
                    adapter.save_media(user,paths,lambda:self.checkpoint(user),before=media)
                    media=load_config(self.manager.store,user)
                    checked_fingerprint=self.fingerprint(user)
                else:
                    raise MediaFailure("hypit_video_tools_incompatible","视频读写工具版本不支持合成，请在制作设置选择新版 FFmpeg 后重试。")
            probe = directory / "check-project"
            write_project(probe, '<svml/>', {}, config, media,directory/"browser-cache")
            base = [config["node_executable"], config["hypit_entry"]]
            if prepare:
                if not config.get("chrome_path"):
                    self.save(user,stage="正在检查已有浏览器",message="正在查找可以复用的合成浏览器。")
                    for browser_path in existing_browsers(media,directory/"browser-cache"):
                        candidate={**config,"chrome_path":browser_path}
                        write_project(probe,'<svml/>',{},candidate,media)
                        try:
                            doctor=json.loads(self.process(user,[*base,"doctor","--runtime",probe/"hypit.runtime.json","--json"],probe,timeout=45))
                            if doctor.get("ok") is True:
                                config=candidate
                                break
                        except (MediaFailure,ValueError):
                            self.checkpoint(user)
                    write_project(probe,'<svml/>',{},config,media,directory/"browser-cache")
                self.process(user, [*base, "programs", "prepare", "--runtime", probe / "hypit.runtime.json", "--endpoint", "hyperframes.local", "--json"], probe, timeout=900)
            result=json.loads(self.process(user, [*base, "doctor", "--runtime", probe / "hypit.runtime.json", "--json"], probe))
            if result.get("format")!="hypit.cli-doctor@1" or result.get("ok") is not True or result.get("profileSource")!="argument":
                raise MediaFailure("hypit_setup_failed", "视频合成环境检查未通过，请检查浏览器和视频工具设置后重试。")
            self.checkpoint(user)
            with self.manager.store.transaction() as db:
                if self.manager.config(user) != initial or self.fingerprint(user) != checked_fingerprint:
                    raise MediaFailure("hypit_config_changed", "合成设置在检查期间发生变化，请重新检查；已下载的工具会保留。")
                if prepare:
                    db.execute("INSERT INTO remix_config VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value", (user, json.dumps(config)))
                selected_browser=config.get("chrome_path","")
                for diagnostic in result.get("diagnostics",[]):
                    if diagnostic.get("code")=="HTML_BROWSER_SELECTION" and diagnostic.get("subject")=="hyperframes.local":
                        selected_browser=diagnostic.get("message","").split(": ",1)[-1]
                ready={"status":"ready","stage":"","message":"","error":None,"version":HYPIT_VERSION,
                    "browser_path":selected_browser,"fingerprint":self.fingerprint(user,selected_browser)}
                db.execute("INSERT INTO remix_environment VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value",(user,json.dumps(ready,ensure_ascii=False)))
        except Exception as exc:
            try:
                directory.mkdir(parents=True,exist_ok=True)
                (directory/"environment-error.log").write_text(traceback.format_exc(),encoding="utf-8")
            except OSError:pass
            message = getattr(exc, "message", "视频合成环境准备未完成，请检查网络和保存位置后重试。")
            code=getattr(exc,"code","hypit_setup_failed")
            if isinstance(exc,httpx.RequestError):
                code="hypit_download_network"
                message="视频合成工具下载未完成，请检查网络后重试。"
            self.save(user, status="interrupted" if self.manager.stop.is_set() else "failed", stage="准备未完成" if prepare else "检查未通过",
                message=message, error={"code": code, "message": message},
                fingerprint=self.fingerprint(user))
        finally:
            with self.lock:
                self.active.discard(user)
                self.threads.pop(user,None)
