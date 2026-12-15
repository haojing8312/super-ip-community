"""Prepare the exact browser profile used by Douyin extraction and research."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

from .atomic_json import _atomic_json, _read_json
from .learning_catalog import browser_profile, profile_in_use

SELF_PATH = "/aweme/v1/web/user/profile/self/"
SELF_URL = "https://www.douyin.com" + SELF_PATH + "?aid=6383"
FAILURE_MESSAGES = {
    "certificate_error": "连接抖音时证书校验失败，请检查电脑日期或网络代理后重新检查。",
    "profile_busy": "抖音专用浏览器正被使用，请关闭其他验证窗口或等待提取完成后重试。",
    "edge_missing": "未找到 Microsoft Edge 浏览器。请安装或修复 Edge，确认可以正常打开后重试。",
    "access_denied": "系统拒绝启动登录组件或访问浏览器资料，请检查工作目录权限及安全软件的拦截记录。",
    "driver_unavailable": "登录所需的浏览器组件未能启动，请在“帮助与诊断”导出故障资料，并检查安装文件是否完整。",
    "browser_launch_timeout": "Edge 登录窗口启动超时，请确认 Edge 可以正常打开，关闭工作台专用登录窗口后重试。",
    "browser_launch_failed": "Edge 登录窗口未能启动，请确认 Edge 可以正常打开；仍失败时，请在“帮助与诊断”导出故障资料。",
    "navigation_failed": "抖音页面未能打开，请检查网络、代理及电脑日期后重试。",
    "verification_failed": "暂时无法核实抖音登录，请重新检查；仍失败时，请在“帮助与诊断”导出故障资料。",
}
FAILURE_STAGES = {"profile", "driver", "browser_launch", "navigation", "verification"}


def signed_in(value):
    """Only a positive current-user response counts, never mere cookie presence."""
    if not isinstance(value, dict) or value.get("status_code") != 0:
        return False
    user = value.get("user")
    if not isinstance(user, dict):
        return False
    uid = user.get("uid")
    return (isinstance(uid, (str, int)) and not isinstance(uid, bool) and len(str(uid)) <= 30 and str(uid).isdigit()
            and int(uid) > 0 and isinstance(user.get("nickname"), str) and bool(user["nickname"].strip()))


def browser_error_code(exc, stage="verification"):
    raw = str(exc).lower()
    if "err_cert_" in raw or "certificate" in raw:
        return "certificate_error"
    if "processsingleton" in raw or "user data directory is already in use" in raw:
        return "profile_busy"
    if "msedge" in raw and ("not found" in raw or "doesn't exist" in raw):
        return "edge_missing"
    if isinstance(exc, PermissionError) or any(text in raw for text in ("access denied", "access is denied", "[winerror 5]", "eacces", "permission denied")):
        return "access_denied"
    if stage == "driver":
        return "driver_unavailable"
    if stage == "browser_launch":
        return "browser_launch_timeout" if "timeout" in raw or isinstance(exc, TimeoutError) else "browser_launch_failed"
    return "navigation_failed" if stage == "navigation" else "verification_failed"


def browser_error_message(exc, stage="verification"):
    return FAILURE_MESSAGES[browser_error_code(exc, stage)]


class SourcePlatformSetup:
    def __init__(self, data_dir, current_owner, directory_ready, activity=None):
        self.root = Path(data_dir).resolve()
        self.current_owner, self.directory_ready = current_owner, directory_ready
        self.activity = activity or (lambda owner, running: None)
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="source-platform-login")
        self.future = None
        self.owner = None
        self.stop = threading.Event()
        self.live = {}
        self.native_service = lambda: None
        self.native_jobs = {}

    @property
    def running(self):
        return self.future is not None and not self.future.done()

    def _file(self, owner):
        return self.root / "setup" / ("source-platform-" + hashlib.sha256(owner.encode()).hexdigest() + ".json")

    def diagnostics(self, owner):
        """Only the authenticated owner's last failure; never browser data."""
        from .diagnostics.safe_io import read_json
        from .diagnostics.error_details import error_excerpt
        from .diagnostics.projection import timestamp, exit_details
        value, _ = read_json(self.root, self._file(owner).with_suffix(".failure.json"), 16384)
        if (not value or not isinstance(value.get("code"), str) or value["code"] not in FAILURE_MESSAGES
                or not isinstance(value.get("stage"), str) or value["stage"] not in FAILURE_STAGES):
            return None
        result = {"code": value["code"], "stage": value["stage"], "at": timestamp(value.get("at")),
                  "browser_opened": value.get("browser_opened") is True}
        if type(value.get("duration_ms")) is int and value["duration_ms"] >= 0:
            result["duration_ms"] = value["duration_ms"]
        result.update(exit_details(value.get("exit_code")))
        # Re-project local evidence on export; never trust arbitrary JSON content.
        result["error"] = error_excerpt(str(value.get("error", ""))[:4000])
        return result

    def _record_failure(self, owner, exc, stage, browser_opened, started):
        from .diagnostics.error_details import redact_error
        from .diagnostics.events import emit
        from .diagnostics.context import owner_key
        from .diagnostics.safe_io import safe_path
        code = browser_error_code(exc, stage)
        value = {"code": code, "stage": stage, "at": datetime.now(timezone.utc).isoformat(),
                 "browser_opened": browser_opened, "duration_ms": int((time.monotonic() - started) * 1000),
                 "error": type(exc).__name__ + ": " + redact_error(str(exc))}
        match = re.search(r"exitCode=(-?\d{1,10})", str(exc))
        if match:
            value["exit_code"] = int(match[1])
        from .diagnostics.components import ComponentEvidence
        # Machine rescue packets must not include another account's exception
        # prose. Keep structural OS evidence here; the richer excerpt remains
        # in the authenticated per-account failure record above.
        ComponentEvidence(self.root, 'source-browser').record({'operation':'douyin_login','phase':stage,'status':'failed',
            'code':code,'error_type':type(exc).__name__,'browser_opened':browser_opened,
            'errno':getattr(exc,'errno',None),'winerror':getattr(exc,'winerror',None),
            'os_error_names':re.findall(r'\b(?:EACCES|EPERM|ENOENT|ENOMEM|ENOSPC|EIO|ETIMEDOUT|ECONNREFUSED|ECONNRESET)\b',str(exc)),
            'duration_ms':value['duration_ms'],**({'exit_code':value['exit_code']} if match else {})})
        emit("source_platform_failed", severity="error", component="source_platform", operation="douyin_login",
             owner_key=owner_key(owner), code=code, stage=stage, error_type=type(exc).__name__,
             duration_ms=value["duration_ms"], **({"exit_code": value["exit_code"]} if match else {}))
        path = self._file(owner).with_suffix(".failure.json")
        try:
            if safe_path(self.root, path):
                _atomic_json(path, value)
        except OSError:
            # Diagnostic storage failure must not hide the original login failure.
            pass

    def _fingerprint(self, owner):
        profile = browser_profile(self.root, owner)
        result = [str(profile)]
        for name in ("Default/Network/Cookies", "Default/Cookies"):
            path = profile / name
            try:
                stat = path.stat(); result.append([name, stat.st_size, stat.st_mtime_ns])
            except OSError:
                result.append([name, None])
        return hashlib.sha256(repr(result).encode()).hexdigest()

    def status(self, owner):
        native = self.native_service()
        if native and (native.available() or native.required):
            if not native.available():
                return {'status':'check_failed','message':'内置平台窗口尚未连接，请重新打开工作台；仍失败时导出故障资料。',
                        'embedded':True,'busy_other':False,'platform':'douyin','title':'抖音视频提取登录'}
            jobs = [j for j in native.listing(owner) if j['input']['platform']=='douyin' and j['input']['operation']=='connect']
            if jobs:
                job=jobs[0]
                ready=job['status']=='succeeded' and (job.get('result') or {}).get('login_verified')
                state='ready' if ready else {'queued':'opening','reading':'checking','waiting_user':'waiting_login'}.get(job['status'],'check_failed')
                return {'status':state,'message':job['message'],'checked_at':job['updated_at'],
                        'busy_other':False,'platform':'douyin','title':'抖音视频提取登录','embedded':True}
            return {'status':'not_checked','message':'请在工作台的平台页面登录抖音。','embedded':True,'busy_other':False}
        with self.lock:
            value = dict(self.live.get(owner) or _read_json(self._file(owner)) or {
                "status": "not_checked", "message": "提取抖音视频前，需要在工作台专用浏览器登录一次。"})
            if owner not in self.live and value["status"] in {"opening", "checking", "waiting_login", "cancelling"}:
                value.update(status="needs_check", message="上次平台登录检查未完成，请重新检查。")
            if value["status"] == "ready":
                try:
                    fresh = datetime.fromisoformat(value["checked_at"]) > datetime.now(timezone.utc) - timedelta(hours=24)
                except (ValueError, KeyError):
                    fresh = False
                if not fresh or value.get("fingerprint") != self._fingerprint(owner):
                    value.update(status="needs_check", message="浏览器登录状态已变化或较久未检查，请重新检查。")
            value.pop("fingerprint", None)
            return {**value, "busy_other": self.running and self.owner != owner,
                    "title": "抖音视频提取登录", "platform": "douyin"}

    def _set(self, owner, status, message, *, persist=False):
        value = {"status": status, "message": message}
        if persist:
            value.update(checked_at=datetime.now(timezone.utc).isoformat(), fingerprint=self._fingerprint(owner))
        with self.lock:
            self.live[owner] = value
        if persist:
            try:
                _atomic_json(self._file(owner), value)
            except OSError:
                if status not in {"check_failed", "needs_login"}:
                    raise

    def start(self, owner, *, interactive):
        with self.lock:
            if self.current_owner() != owner:
                raise ValueError("请先登录工作台。")
            if not self.directory_ready():
                raise ValueError("请先确认保存位置并开始自动准备，再登录抖音。")
            native = self.native_service()
            if native and (native.available() or native.required):
                import uuid
                from .browser_service import BrowserRead
                previous=self.native_jobs.get(owner)
                if previous and native.get(owner,previous)['status'] in {'queued','reading','waiting_user'}:
                    return self.status(owner)
                if not interactive and not self.native_jobs.get(owner):
                    return self.status(owner)
                job=native.start(owner,BrowserRead(request_id='platform-connect-'+uuid.uuid4().hex,
                    platform='douyin',operation='connect'))
                self.native_jobs[owner]=job['id']
                return self.status(owner)
            if self.running:
                if self.owner == owner:
                    return self.status(owner)
                raise ValueError("另一位用户正在检查平台登录，请稍后重试。")
            self.owner, self.stop = owner, threading.Event()
            self._set(owner, "opening" if interactive else "checking", "正在打开抖音登录窗口…" if interactive else "正在检查抖音登录…", persist=True)
            self.activity(owner, True)
            self.future = self.pool.submit(self._run, owner, interactive, self.stop)
        return self.status(owner)

    def _run(self, owner, interactive, stop):
        stage, browser_opened, started = "profile", False, time.monotonic()
        try:
            profile = browser_profile(self.root, owner)
            if profile.resolve() != profile or not profile.is_relative_to(self.root):
                raise ValueError("Invalid profile location")
            if not interactive and not profile.exists():
                self._set(owner, "needs_login", "尚未登录抖音。点击“登录抖音”，扫码或按官网提示完成登录。", persist=True)
                return
            if profile_in_use(profile):
                self._set(owner, "browser_busy", "专用浏览器正在使用中。请关闭其他验证窗口或等待提取结束，再重新检查。")
                return
            stage = "driver"
            from playwright.sync_api import sync_playwright
            verified = False
            responded = False
            with sync_playwright() as playwright:
                stage = "browser_launch"
                context = playwright.chromium.launch_persistent_context(str(profile), channel="msedge",
                    headless=not interactive, accept_downloads=False, timeout=15000,
                    viewport={"width": 1100, "height": 760})
                browser_opened = True
                try:
                    context.set_default_timeout(10000)
                    page = context.pages[0] if context.pages else context.new_page()
                    def capture(response):
                        nonlocal verified, responded
                        parsed = urlsplit(response.url)
                        if parsed.scheme != "https" or parsed.hostname != "www.douyin.com" or parsed.path.rstrip('/') != SELF_PATH.rstrip('/'):
                            return
                        try:
                            if response.status == 200:
                                body = response.body()
                                if len(body) > 512000:
                                    return
                                import json
                                value = json.loads(body)
                                verified = signed_in(value)
                                responded = True
                        except Exception:
                            pass
                    page.on("response", capture)
                    stage = "navigation"
                    page.goto("https://www.douyin.com/user/self", wait_until="domcontentloaded", timeout=30000)
                    stage = "verification"
                    self._set(owner, "waiting_login" if interactive else "checking",
                              "请在打开的抖音窗口扫码或登录。验证成功后窗口会自动关闭。" if interactive else "正在验证专用浏览器中的登录状态…")
                    deadline = time.monotonic() + (600 if interactive else 25)
                    last_probe = 0.
                    while time.monotonic() < deadline and not stop.is_set() and self.current_owner() == owner and not page.is_closed():
                        if verified:
                            break
                        if time.monotonic() - last_probe > 4:
                            last_probe = time.monotonic()
                            try:
                                response = context.request.get(SELF_URL, timeout=5000)
                                if response.ok and len(response.body()) < 512000:
                                    verified = signed_in(response.json())
                                    responded = True
                                response.dispose()
                            except Exception:
                                pass
                        page.wait_for_timeout(500)
                finally:
                    context.close()
            if stop.is_set() or self.current_owner() != owner:
                self._set(owner, "cancelled", "本次登录检查已停止，已有资料保留。")
            elif verified:
                self._set(owner, "ready", "专用浏览器登录已验证。提取文案与 IP 大脑将复用此登录；具体作品仍可能要求验证。", persist=True)
            else:
                self._set(owner, "needs_login" if responded else "check_failed",
                          "尚未确认登录成功，请重新登录并完成平台验证。" if responded else
                          "暂时无法核实平台登录。请检查网络，或重新打开登录窗口完成验证。", persist=True)
        except Exception as exc:
            if stop.is_set() or self.current_owner() != owner:
                self._set(owner, "cancelled", "本次登录检查已停止，已有资料保留。")
            elif browser_opened and "has been closed" in str(exc).lower():
                self._record_failure(owner, exc, stage, browser_opened, started)
                self._set(owner, "needs_login", "登录窗口已关闭，尚未完成自动验证。可点击“检查已有登录”继续核验。", persist=True)
            else:
                self._record_failure(owner, exc, stage, browser_opened, started)
                self._set(owner, "check_failed", browser_error_message(exc, stage), persist=True)
        finally:
            self.activity(owner, False)

    def cancel(self, owner):
        native=self.native_service()
        if native and owner in self.native_jobs:
            native.cancel(owner,self.native_jobs[owner])
            return self.status(owner)
        with self.lock:
            if self.owner == owner and self.running:
                self.stop.set()
                self._set(owner, "cancelling", "正在关闭本次登录窗口…")
        return self.status(owner)

    def close(self):
        self.stop.set()
        self.pool.shutdown(wait=True, cancel_futures=True)
