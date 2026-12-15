"""Per-workbench-user creator sessions, acquired only through official login UI."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import uuid

from .browser_publish_platforms import PLATFORMS, PRIMARY_PLATFORMS, REGION, BILIBILI_STATEMENTS, BrowserPublishError, read_identity, observe_identity, open_creator, wait_identity
from .integrations import WindowsDpapiProtector
from .session_secrets import SessionCodec
from .publishing_platform_registry import AUTHORIZATION_PLATFORMS, capabilities


def now():
    return datetime.now(timezone.utc).isoformat()


class BrowserSessionProtector(WindowsDpapiProtector):
    entropy = b"super-ip-workbench/creator-browser/v1"


class BrowserAccounts:
    def __init__(self, store, auth, stop, *, include_deferred=False):
        self.store, self.auth, self.stop = store, auth, stop
        self.include_deferred = include_deferred
        self.codec = SessionCodec(BrowserSessionProtector())
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="creator-login")
        self.locks = [threading.RLock() for _ in range(32)]
        self.pending = {}
        self.lock = threading.RLock()
        self.metadata_cache = {}
        self.native_service = lambda: None
        with store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS publishing_browser_accounts ("
                       "id TEXT PRIMARY KEY,user_id TEXT NOT NULL,platform TEXT NOT NULL,"
                       "uid TEXT NOT NULL,value TEXT NOT NULL,secret TEXT NOT NULL,"
                       "UNIQUE(user_id,platform,uid))")

    def close(self):
        with self.lock:
            for job in self.pending.values():
                job["cancel"].set()
        self.pool.shutdown(wait=True, cancel_futures=True)

    @staticmethod
    def runtime():
        for channel, folder, exe in (("msedge", "Microsoft/Edge/Application", "msedge.exe"),
                                     ("chrome", "Google/Chrome/Application", "chrome.exe")):
            for env in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
                base = os.environ.get(env)
                if base and (Path(base) / folder / exe).is_file():
                    return {"available": True, "channel": channel, "message": "浏览器已就绪"}
        return {"available": False, "channel": None, "message": "请先安装 Microsoft Edge 或 Google Chrome"}

    @contextmanager
    def browser(self, *, state=None, interactive=False, user_id=None, platform=None, account_id=None, stop=None):
        native = self.native_service()
        if native and (native.available() or native.required):
            if user_id is None or platform is None:
                raise BrowserPublishError('account_not_found', '请先选择平台账号')
            sessions = native.sessions
            profile = (sessions.profiles.for_account(user_id, account_id) if account_id else
                       sessions.profiles.new_login(user_id, platform))
            with sessions.page(user_id, profile, operation='login' if interactive else 'publishing', visible=interactive, stop=stop or self.stop) as (context, page, guard):
                page._superip_session_guard = guard
                page._superip_reveal = lambda: sessions.reveal(user_id, profile['id'])
                page._superip_is_visible = lambda: sessions.visible(profile['id'])
                context._superip_profile_id = profile['id']
                if state and not profile['initialized']:
                    from .native_browser_controls import allowed_navigation
                    cookies = [c for c in state.get('cookies', []) if isinstance(c, dict) and
                               allowed_navigation(profile['platform'], 'https://' + str(c.get('domain', '')).lstrip('.') + '/')]
                    context.add_cookies(cookies)
                    for origin in state.get('origins', []):
                        url = origin.get('origin', '')
                        if not allowed_navigation(profile['platform'], url): continue
                        guard(); page.goto(url, wait_until='domcontentloaded', timeout=35000)
                        if page.evaluate('location.origin') == url:
                            page.evaluate('(items)=>{for(const item of items)localStorage.setItem(item.name,item.value)}', origin.get('localStorage', []))
                    sessions.profiles.initialized(user_id, profile['id'])
                yield context, page
            return
        from playwright.sync_api import sync_playwright
        runtime = self.runtime()
        if not runtime["available"]:
            raise BrowserPublishError("browser_missing", runtime["message"])
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(channel=runtime["channel"], headless=not interactive)
            except Exception:
                raise BrowserPublishError("browser_start_failed", "发布浏览器启动失败，请关闭冲突窗口后重试") from None
            try:
                context = browser.new_context(storage_state=state, locale="zh-CN", viewport={"width": 1280, "height": 900})
                context.set_default_timeout(20000)
                yield context, context.new_page()
            finally:
                browser.close()

    def _row(self, user_id, account_id):
        row = self.store.one("SELECT * FROM publishing_browser_accounts WHERE user_id=? AND id=?", (user_id, account_id))
        if not row:
            raise BrowserPublishError("account_not_found", "发布账号不存在，请先授权登录")
        return dict(row)

    def accounts(self, user_id):
        self.auth(user_id)
        return [json.loads(row["value"]) for row in self.store.all(
            "SELECT value FROM publishing_browser_accounts WHERE user_id=? ORDER BY platform,id", (user_id,))]

    def runtime_status(self):
        native = self.native_service()
        if native and (native.available() or native.required):
            return {'available': native.available(), 'channel': 'embedded',
                    'message': '内置浏览器已连接' if native.available() else '请在工作台桌面窗口中连接平台账号'}
        return self.runtime()

    def catalog(self, user_id):
        accounts = self.accounts(user_id)
        if not self.include_deferred:
            accounts = [account for account in accounts if account["platform"] in AUTHORIZATION_PLATFORMS]
        runtime = self.runtime_status()
        return {"configured": runtime["available"], "region": REGION, "runtime": runtime,
                "accounts": accounts, "platforms": self.platforms(self.include_deferred), "provider": "browser"}

    def set_group(self, user_id, account_id, group):
        self.auth(user_id)
        lock = self.locks[int(hashlib.sha256(account_id.encode()).hexdigest(), 16) % len(self.locks)]
        with lock, self.store.transaction() as db:
            row = self._row(user_id, account_id)
            value = json.loads(row["value"])
            value["group"] = group.strip()
            db.execute("UPDATE publishing_browser_accounts SET value=? WHERE id=? AND user_id=?",
                       (json.dumps(value, ensure_ascii=False), account_id, user_id))
        return value

    @staticmethod
    def platforms(include_deferred=False):
        from .publishing_rules import rule_for
        return [{"id": key, "name": spec["name"], **capabilities(key),
                 "video_supported": capabilities(key)["video_publish_supported"],
                 **({"reason": spec["reason"]} if spec.get("reason") else {}),
                 "content_limits": {"title_max": spec["title_max"], "length_unit": "utf16",
                                    "title_field": spec.get("title_field", True),
                                    **({"body_length_unit": rule_for(key)["body_length_unit"]} if rule_for(key) and rule_for(key).get("body_length_unit") else {}),
                                    **({"body_max": spec["body_max"]} if "body_max" in spec else {})},
                 **({"copy_rules": rule_for(key)} if rule_for(key) else {}),
                 "media_rules": {"video_formats": ["mp4"]}, "auth_type": "browser"}
                for key, spec in PLATFORMS.items() if include_deferred or key in AUTHORIZATION_PLATFORMS]

    def credentials(self, user_id):
        self.auth(user_id)
        return {"base_url": REGION, "generation": hashlib.sha256(f"{REGION}:{user_id}".encode()).hexdigest()}

    def page_guard(self, user_id, page):
        self.auth(user_id)
        guard = getattr(page, '_superip_session_guard', None)
        if guard: guard()

    def platform_metadata(self, user_id, account_id):
        """Read current platform constraints, scoped to this authorized account."""
        self.auth(user_id)
        row = self._row(user_id, account_id)
        native = self.native_service()
        if native and (native.available() or native.required):
            identity = native.sessions.profiles.for_account(user_id, account_id)['id']
        else:
            identity = hashlib.sha256(row["secret"].encode()).hexdigest()
        key = (str(user_id), account_id, identity)
        with self.lock:
            cached = self.metadata_cache.get(key)
            if cached and time.monotonic() - cached[0] < 300:
                return cached[1]
        from .publishing_native.creator_api import CreatorHTTP
        with self.session(user_id, account_id) as (page, account):
            observed = observe_identity(page, account["platform"])
            open_creator(page, PLATFORMS[account["platform"]]["url"])
            actual = wait_identity(page, account["platform"], observed, lambda: self.page_guard(user_id, page))
            if not actual or actual["uid"] != account["uid"]:
                raise BrowserPublishError("platform_login_required", "无法核验当前平台账号，请重新授权后重试")
            native = self.native_service()
            if native and hasattr(page.context, '_superip_profile_id'):
                native.sessions.profiles.bind_verified(user_id, page.context._superip_profile_id, account_id, actual['uid'])
            client = CreatorHTTP(page, account["platform"], lambda: self.page_guard(user_id, page))
            value = client.request("types" if account["platform"] == "bilibili" else "config").get("data", {})
            if not isinstance(value, dict):
                raise BrowserPublishError("platform_options_unavailable", "暂时无法读取平台发布设置，请稍后重试")
            if account["platform"] == "bilibili" and value.get("type_mode"):
                value["human_types"] = client.request("human_types").get("data", {})
        with self.lock:
            if len(self.metadata_cache) > 50:
                self.metadata_cache.clear()
            self.metadata_cache[key] = (time.monotonic(), value)
        return value

    def start_login(self, user_id, platform, account_id=None):
        self.auth(user_id)
        if platform not in PLATFORMS or (not self.include_deferred and platform not in AUTHORIZATION_PLATFORMS):
            raise BrowserPublishError("unknown_platform", "请选择支持的发布平台")
        if account_id and self._row(user_id, account_id)['platform'] != platform:
            raise BrowserPublishError('account_mismatch', '平台与账号不匹配')
        if not self.runtime_status()["available"]:
            raise BrowserPublishError("browser_missing", self.runtime_status()["message"])
        with self.lock:
            for key, job in self.pending.items():
                if job["user_id"] == user_id and job["status"] == "waiting":
                    if job.get('expected_account_id') != account_id:
                        raise BrowserPublishError('authorization_in_progress', '请先完成或取消当前账号的登录')
                    if job["platform"] != platform:
                        raise BrowserPublishError("authorization_in_progress", f"请先完成或取消已打开的{PLATFORMS[job['platform']]['name']}授权窗口，再授权{PLATFORMS[platform]['name']}")
                    return self.login_status(user_id, key)
            # Retain only a bounded set of completed login metadata, never cookies.
            finished = [key for key, job in self.pending.items() if job["status"] != "waiting"]
            for key in finished[:-20]: self.pending.pop(key, None)
            login_id = str(uuid.uuid4())
            self.pending[login_id] = {"id": login_id, "user_id": user_id, "platform": platform,
                "status": "waiting", "expected_account_id": account_id,
                "message": "请在平台页面扫码或登录", "cancel": threading.Event()}
            self.pool.submit(self._login, user_id, platform, login_id)
        return self.login_status(user_id, login_id)

    def login_status(self, user_id, login_id):
        self.auth(user_id)
        with self.lock:
            job = self.pending.get(login_id)
            if not job or job["user_id"] != user_id:
                raise BrowserPublishError("login_not_found", "授权会话已结束，请重新发起")
            return {key: value for key, value in job.items() if key not in {"user_id", "cancel"}}

    def cancel_login(self, user_id, login_id):
        self.login_status(user_id, login_id)
        with self.lock:
            self.pending[login_id]["cancel"].set()
            self.pending[login_id].update(status="cancelled", message="已取消授权")
        return {"cancelled": True}

    def _login(self, user_id, platform, login_id):
        job = self.pending[login_id]
        try:
            # This window is opened only following the user's "授权登录" action.
            expected = job.get('expected_account_id')
            with self.browser(interactive=True, user_id=user_id, platform=platform, account_id=expected, stop=job['cancel']) as (context, page):
                observed = observe_identity(page, platform)
                open_creator(page, PLATFORMS[platform]["url"])
                if platform == "kuaishou":
                    button = page.get_by_text("立即登录", exact=True).first
                    if button.count() and button.is_visible():
                        button.click()
                deadline = time.monotonic() + 300
                while time.monotonic() < deadline and not job["cancel"].is_set() and not self.stop.is_set():
                    self.page_guard(user_id, page)
                    identity = read_identity(page, platform) or observed
                    if identity:
                        self.page_guard(user_id, page)
                        if job['cancel'].is_set():break
                        account_id = "browser:" + hashlib.sha256(f"{user_id}:{platform}:{identity['uid']}".encode()).hexdigest()[:32]
                        if expected and account_id != expected:
                            raise BrowserPublishError('account_mismatch', '当前登录的不是本次任务的原账号，请重新登录原账号')
                        native = self.native_service()
                        if native and hasattr(context, '_superip_profile_id'):
                            bindings = native.sessions.profiles.accounts(user_id, platform)
                            if any(b['account_id'] == account_id and b['profile_id'] != context._superip_profile_id for b in bindings):
                                raise BrowserPublishError('account_profile_exists', '这个账号已经连接，请在原账号卡片点击重新授权')
                        account = {"id": account_id, "platform": platform, **identity, "status": "authorized",
                                   "selectable": True, "checked_at": now(), "provider": "browser"}
                        secret = self.codec.encode(context.storage_state())
                        with self.store.transaction() as db:
                            old = db.execute("SELECT value FROM publishing_browser_accounts WHERE id=? AND user_id=?", (account_id, user_id)).fetchone()
                            if old:
                                account["group"] = json.loads(old["value"]).get("group", "")
                            db.execute("INSERT INTO publishing_browser_accounts(id,user_id,platform,uid,value,secret) "
                                "VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value,secret=excluded.secret",
                                (account_id, user_id, platform, identity["uid"], json.dumps(account, ensure_ascii=False), secret))
                        native = self.native_service()
                        if native and hasattr(context, '_superip_profile_id'):
                            native.sessions.profiles.bind_verified(user_id, context._superip_profile_id, account_id, identity['uid'])
                        self.metadata_cache.clear()
                        with self.lock: job.update(status="authorized", account=account, message="授权成功")
                        return
                    page.wait_for_timeout(2000)
            with self.lock: job.update(status="cancelled" if job["cancel"].is_set() else "expired", message="授权已结束，可以重新登录")
        except Exception as exc:
            with self.lock:
                if job['cancel'].is_set():job.update(status='cancelled',message='已取消授权')
                else:job.update(status="failed", message=exc.message if isinstance(exc, BrowserPublishError) else "授权窗口已关闭或账号信息读取失败，请重试")

    @contextmanager
    def session(self, user_id, account_id):
        self.auth(user_id)
        lock = self.locks[int(hashlib.sha256(account_id.encode()).hexdigest(), 16) % len(self.locks)]
        native = self.native_service()
        # Native leases are exact per account and fail explicitly when busy;
        # do not hold an HTTP worker behind a long upload or a hash collision.
        with nullcontext() if native and (native.available() or native.required) else lock:
            if self.stop.is_set():
                raise BrowserPublishError("service_stopping", "工作台正在退出，请重新打开后操作")
            self.auth(user_id)
            row = self._row(user_id, account_id)
            state, _ = self.codec.decode(row["secret"])
            with self.browser(state=state, user_id=user_id, platform=row['platform'], account_id=account_id) as (context, page):
                def save_session():
                    self.page_guard(user_id, page)
                    if getattr(context, '_superip_profile_id', None):
                        # WebView2 already persists this account's profile. A full
                        # Playwright snapshot opens a visible temporary page for
                        # cross-origin storage; never do that in background work.
                        # Keep the existing encrypted snapshot for legacy migration.
                        return
                    secret = self.codec.encode(context.storage_state())
                    with self.store.transaction() as db:
                        # A parallel explicit reauthorization wins over the old
                        # page's cookie renewal, even across service instances.
                        db.execute("UPDATE publishing_browser_accounts SET secret=? WHERE user_id=? AND id=? AND secret=?",
                            (secret, user_id, account_id, row["secret"]))
                try:
                    yield page, json.loads(row["value"])
                except BaseException as exc:
                    if getattr(exc, "code", None) not in {"account_mismatch", "platform_login_required"}:
                        try:
                            save_session()
                        except Exception:
                            # Preserve the actual operation/unknown-submit error.
                            pass
                    raise
                else:
                    save_session()

    def check(self, user_id, account_id):
        with self.session(user_id, account_id) as (page, account):
            observed = observe_identity(page, account["platform"])
            open_creator(page, PLATFORMS[account["platform"]]["url"])
            identity = wait_identity(page, account["platform"], observed, lambda: self.page_guard(user_id, page))
            valid = bool(identity and identity["uid"] == account["uid"])
            account.update(status="authorized" if valid else "unverified", selectable=valid, checked_at=now(),
                           reason=None if valid else "暂时无法核验授权，请刷新或重新授权")
            if valid:
                account["nickname"] = identity["nickname"]
                self.confirm_native_identity(user_id, page, account)
            with self.store.transaction() as db:
                db.execute("UPDATE publishing_browser_accounts SET value=? WHERE user_id=? AND id=?",
                    (json.dumps(account, ensure_ascii=False), user_id, account_id))
            return account

    def confirm_native_identity(self, user_id, page, account):
        native = self.native_service()
        if native and hasattr(page.context, '_superip_profile_id'):
            native.sessions.profiles.bind_verified(user_id, page.context._superip_profile_id, account['id'], account['uid'])


class BrowserCatalogClient:
    """Metadata only; media operations are executed by the durable batch worker."""
    def __init__(self, service, user_id):
        self.service, self.user_id = service, user_id

    def platforms(self):
        return self.service.platforms(self.service.include_deferred)

    def accounts(self):
        return self.service.accounts(self.user_id)

    def options(self, platform, account_id):
        self.service.auth(self.user_id)
        account = self.service._row(self.user_id, account_id)
        if account["platform"] != platform:
            raise BrowserPublishError("account_mismatch", "平台与账号不匹配")
        fields = []
        if platform == "wxSph":
            from .publishing_rules import rule_for
            rule = rule_for(platform)
            fields = [{"name": "short_title", "label": "短标题（选填，填写时6至16个字符）", "required": False,
                       "value_type": "text", "min_length": rule["short_title_min"], "max_length": rule["short_title_max"],
                       "pattern": rule["short_title_pattern"]}]
        if platform in {"douyin", "wxSph"}:
            from .publishing_official_page import option_schema
            fields = option_schema(platform)["fields"]
        elif platform == "bilibili":
            from .publishing_native.bilibili import categories, human_categories
            from .publishing_rules import rule_for
            metadata = self.service.platform_metadata(self.user_id, account_id)
            fields = [{"name": "category", "label": "投稿分区", "required": True, "value_type": "tree", "choices": categories(metadata)},
                      {"name": "copyright", "label": "视频类型", "required": True, "value_type": "list",
                       "choices": [{"value": 1, "label": "自制"}, {"value": 2, "label": "转载"}]},
                      {"name": "source", "label": "转载来源（转载时必填）", "required": False, "value_type": "text", "max_length": 200},
                      {"name": "creation_statement", "label": "创作声明", "required": True, "value_type": "list",
                       "choices": [{"value": m["content"], "label": m["content"]}
                           for m in (metadata.get("neutral_mark") or {}).get("mark_list", []) if isinstance(m, dict) and isinstance(m.get("content"), str)]},
                      {"name": "tags", "label": "投稿标签（1至10个，支持 #话题）", "required": True, "value_type": "text", "max_length": rule_for(platform)["tag_text_max"]}]
            if metadata.get("type_mode"):
                fields.insert(1, {"name": "human_type2", "label": "内容分类", "required": True,
                                  "value_type": "list", "choices": human_categories(metadata.get("human_types"))})
        elif platform == "kuaishou":
            metadata = self.service.platform_metadata(self.user_id, account_id)
            statements = metadata.get("authorStatementList") or []
            choices = [{"value": str(s["id"]), "label": s["text"]} for s in statements
                       if isinstance(s, dict) and type(s.get("id")) is int and isinstance(s.get("text"), str)]
            if not choices:
                choices = [{"value": "none", "label": "无声明"}, {"value": "ai", "label": "内容为AI生成"},
                           {"value": "fiction", "label": "演绎情节，仅供娱乐"}, {"value": "opinion", "label": "个人观点，仅供参考"}]
            fields = [{"name": "visibility", "label": "查看权限", "required": True, "value_type": "list",
                       "choices": [{"value": "public", "label": "所有人可见"}, {"value": "friends", "label": "好友可见"}, {"value": "private", "label": "仅自己可见"}]},
                      {"name": "creation_statement", "label": "创作声明", "required": True, "value_type": "list", "choices": choices}]
        return {"fields": fields}

    def close(self):
        pass
