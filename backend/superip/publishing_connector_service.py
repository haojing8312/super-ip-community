"""Local publishing maintenance, with immutable versions for each write batch."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import threading
import time

from fastapi import Depends

from .browser_publish_platforms import BrowserPublishError
from .publishing_platform_registry import NATIVE_PLATFORMS
from .publishing_connectors import PublishingConnectors, ConnectorError
from .publishing_native.rules import RulesRepository


class PublishingConnectorService:
    def __init__(self, root, auth, *, manager=None):
        self.manager = manager or PublishingConnectors(root / "connectors")
        self.auth, self.root = auth, root
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="superip-publishing-updates")
        self.jobs, self.last_check = {}, {}
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True
        self.pool.shutdown(wait=True, cancel_futures=True)

    def status(self, user_id):
        self.auth(user_id)
        with self.lock:
            value = self.manager.status()
            value["checks"] = deepcopy(self.jobs)
            return value

    def check(self, user_id, platform):
        self.auth(user_id)
        if platform not in NATIVE_PLATFORMS:
            raise BrowserPublishError("platform_unsupported", "此平台暂不支持连接更新")
        with self.lock:
            if self.closed:
                raise BrowserPublishError("service_stopping", "工作台正在关闭，请稍后重试")
            if self.jobs.get(platform, {}).get("state") != "checking":
                self.jobs[platform] = {"state": "checking", "message": "正在检查连接更新…"}
                self.pool.submit(self._update, user_id, platform)
        return self.status(user_id)

    def _update(self, user_id, platform):
        try:
            self.auth(user_id)
            result = self.manager.update(platform)
            outcome = {"state": "updated" if result["updated"] else "current",
                       "message": "连接已更新，下次发布时使用。" if result["updated"] else "当前连接版本保持不变。"}
        except Exception as exc:
            # No inference that a generic site/network failure needs a full upgrade.
            outcome = {"state": "error", "code": getattr(exc, "code", "connector_check_failed"),
                       "message": exc.message if isinstance(exc, ConnectorError)
                       else "暂时无法检查连接更新，当前连接已保留，请稍后重试。"}
        with self.lock:
            self.jobs[platform] = outcome
            self.last_check[platform] = time.monotonic()

    def before_batch(self, user_id, platforms):
        """Schedule maintenance; distribution outages never block a publication."""
        for platform in platforms:
            self.auth(user_id)
            with self.lock:
                due = time.monotonic() - self.last_check.get(platform, float("-inf")) >= 3600
                if self.closed or not due or self.jobs.get(platform, {}).get("state") == "checking":
                    continue
                self.jobs[platform] = {"state": "checking", "message": "正在检查连接更新…"}
                self.pool.submit(self._update, user_id, platform)


def pin_batch(service, user_id, batch, targets):
    """Freeze before any upload; rechecks/resumes never replace a batch's choice."""
    platforms = sorted({t["platform"] for t in targets if t["platform"] in NATIVE_PLATFORMS})
    maintenance = service.connector_updates
    if not batch.get("connector_pins"):
        maintenance.before_batch(user_id, platforms)
    with service.outbound_lock:
        # Authentication takes the session lock and then reads the Store.
        # Never wait for it while holding the Store lock: a concurrent session
        # refresh would hold the session lock while waiting for this transaction.
        service._outbound_ready(user_id, batch)
        with service.store.transaction() as db:
            row = db.execute("SELECT value FROM publishing_batches WHERE id=? AND user_id=?", (batch["id"], user_id)).fetchone()
            if not row:
                raise BrowserPublishError("publish_controlled", "发布记录已变化，请刷新查看")
            current = json.loads(row["value"])
            pins = current.get("connector_pins")
            if not pins:
                rules_path = service.root / "protocol-rules/active.json"
                pins = {}
                for platform in platforms:
                    try:
                        component = maintenance.manager.snapshot(platform)
                        rules = (RulesRepository(rules_path.parent).snapshot()
                                 if component["kind"] == "builtin" and rules_path.exists() else None)
                        pins[platform] = {"component": component, "rules": rules}
                    except (ConnectorError, BrowserPublishError) as exc:
                        pins[platform] = {"error": {"code": exc.code, "message": exc.message}}
                current["connector_pins"] = pins
                db.execute("UPDATE publishing_batches SET value=? WHERE id=? AND user_id=?",
                           (json.dumps(current, ensure_ascii=False, separators=(",", ":")), batch["id"], user_id))
            if not isinstance(pins, dict):
                pins = {}
            for platform in platforms:
                if platform not in pins:
                    pins[platform] = {"error": {"code": "connector_pin_invalid", "message": "无法读取这次发布使用的连接版本，请重新准备此账号"}}
            batch["connector_pins"] = deepcopy(pins)
    return pins


def register_connector_updates(router, app, authenticated, invoke):
    @router.post("/browser/connectors/refresh", status_code=202)
    def refresh(auth=Depends(authenticated)):
        invoke(app.state.publishing.connector_updates.before_batch, auth, NATIVE_PLATFORMS)
        return invoke(app.state.publishing.connector_updates.status, auth)

    @router.get("/browser/connectors")
    def status(auth=Depends(authenticated)):
        return invoke(app.state.publishing.connector_updates.status, auth)

    @router.post("/browser/connectors/{platform}/check", status_code=202)
    def check(platform: str, auth=Depends(authenticated)):
        return invoke(app.state.publishing.connector_updates.check, auth, platform)
