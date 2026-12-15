"""Durable, account-bound official-page handoff. Never clicks Publish."""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import threading
import time
from urllib.parse import urlsplit, parse_qs

from fastapi import Depends
from pydantic import Field, StrictBool

from .ip_profile import StrictInput
from .browser_publish_platforms import BrowserPublishError, read_identity, PLATFORMS
from .publishing_official_page import SUPPORTED, is_official, prepare_page, verify_account
from .publishing_native.response import receipt_from_response


def _error(code, message):
    from .publishing import PublishingError
    return PublishingError(code, message, 409)


class HandoffInput(StrictInput):
    expected_version: int = Field(ge=1)
    snapshot_hash: str = Field(min_length=64, max_length=64)
    confirm: StrictBool


class WorkAssociationInput(HandoffInput):
    work: str = Field(min_length=1, max_length=2048)


def work_identifier(platform, value):
    text = value.strip()
    if "://" in text:
        parsed = urlsplit(text)
        hosts = {"xhs":{"www.xiaohongshu.com", "xiaohongshu.com"},"kuaishou":{"www.kuaishou.com", "kuaishou.com"},
                 "douyin":{"www.douyin.com", "douyin.com"},"wxSph":{"channels.weixin.qq.com"}}[platform]
        prefixes = {"xhs":("/explore/", "/discovery/item/"),"kuaishou":("/short-video/",),"douyin":("/video/",),"wxSph":("/platform/post/detail",)}[platform]
        if parsed.scheme != "https" or parsed.hostname not in hosts or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise _error("invalid_work", "请填写对应平台作品的完整链接或作品编号")
        prefix = next((p for p in prefixes if parsed.path.startswith(p)), None)
        if not prefix:
            raise _error("invalid_work", "请复制作品详情链接，或填写作品编号")
        text = (parse_qs(parsed.query).get("objectId", [""])[0] if platform == "wxSph" else parsed.path[len(prefix):].rstrip("/"))
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", text):
        raise _error("invalid_work", "作品编号无法识别，请检查后重试")
    return text


def submission_matches(platform, value, target):
    if not isinstance(value, dict):
        return False
    if platform == "xhs":
        common = value.get("common")
        return isinstance(common, dict) and common.get("title") == target["title"] and common.get("desc") == target["body"]
    if platform == "douyin":
        item = value.get("item")
        common = item.get("common") if isinstance(item, dict) else None
        return isinstance(common, dict) and common.get("item_title") == target["title"] and common.get("caption") == target["body"]
    if platform == "wxSph":
        desc = value.get("objectDesc")
        shorts = desc.get("shortTitle", []) if isinstance(desc, dict) else None
        if not isinstance(shorts, list) or len(shorts) > 1 or (shorts and not isinstance(shorts[0], dict)): return False
        short = shorts[0].get("shortTitle", "") if shorts else ""
        return isinstance(desc, dict) and desc.get("description") == target["body"] and short == target.get("option", {}).get("short_title", "")
    return value.get("caption") == target["body"]


class OfficialHandoffs:
    def __init__(self, service):
        self.service = service
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="official-publishing")
        self.lock = threading.RLock()
        self.active = set()

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)

    def state(self, user_id, batch_id, target_id, body):
        batch, targets, _ = self.service._read_batch(user_id, batch_id)
        target = next((t for t in targets if t["id"] == target_id), None)
        if not target or target["platform"] not in SUPPORTED or not target["account_id"].startswith("browser:"):
            raise _error("handoff_unavailable", "请选择支持官方页面核对的本机账号")
        if not body.confirm or batch["version"] != body.expected_version or batch["snapshot_hash"] != body.snapshot_hash:
            raise _error("version_conflict", "请刷新记录并确认本次操作")
        if batch["status"] in {"draft", "queued", "uploading", "creating_flow", "scheduled", "paused_auth", "paused"}:
            raise _error("handoff_unavailable", "请先确认本次发布，或等待当前操作完成")
        return batch, target, targets

    def start(self, user_id, batch_id, target_id, body):
        service = self.service
        service.require_legacy_execution(user_id)
        with service.outbound_lock, self.lock:
            batch, target, targets = self.state(user_id, batch_id, target_id, body)
            if target_id in self.active:
                return service.get(user_id, batch_id)
            if len(self.active) >= 2:
                raise _error("handoff_busy", "请先完成已打开的官方页面操作")
            if service.closing_requested.is_set():
                raise _error("service_stopping", "工作台正在退出，请稍后重试")
            first = is_official(target) and target["status"] == "needs_user_action" and not target.get("handoff", {}).get("exposed")
            if first:
                if batch.get("media_released"):
                    raise _error("media_unavailable", "本机素材已清理，无法准备官方页面")
                service._verify_frozen(user_id, batch, targets)
            elif target["status"] not in {"unknown", "processing", "submitted", "published", "failed", "needs_user_action"}:
                raise _error("handoff_unavailable", "这条记录当前不能打开官方页面")
            self.active.add(target_id)
            try:
                self.pool.submit(self.run, user_id, batch_id, target_id, first)
            except Exception:
                self.active.discard(target_id)
                raise
        return service.get(user_id, batch_id)

    def run(self, user_id, batch_id, target_id, prepare):
        service = self.service
        exposed = False
        attempt = None
        try:
            batch, targets, _ = service._read_batch(user_id, batch_id)
            target = next(t for t in targets if t["id"] == target_id)
        except Exception:
            # Logout or cancellation can happen after dispatch, before this
            # worker begins. Do not leave a permanently occupied handoff slot.
            with self.lock:
                self.active.discard(target_id)
            return
        handoff = dict(target.get("handoff") or {})
        def save(**values):
            handoff.update(values)
            service._set_target(batch_id, target_id, handoff=dict(handoff))
        try:
            save(phase="preparing" if prepare else handoff.get("phase", "checking"), error=None)
            with service.browser_accounts.session(user_id, target["account_id"]) as (page, account):
                def guard():
                    if service.closing_requested.is_set():
                        raise BrowserPublishError("service_stopping", "工作台正在退出，请稍后核对官方记录")
                    service.browser_accounts.page_guard(user_id, page)
                if account["platform"] != target["platform"]:
                    raise BrowserPublishError("account_mismatch", "平台账号不一致，请重新核对")
                reveal = getattr(page, "_superip_reveal", None)
                if reveal is None:
                    raise BrowserPublishError("browser_desktop_required", "请在桌面工作台中打开官方页面")
                current_url = urlsplit(page.url) if hasattr(page, "url") else None
                composer_url = urlsplit(PLATFORMS[account["platform"]]["url"])
                resume = (not prepare and handoff.get("exposed") and not target.get("work_id") and not handoff.get("candidate")
                          and current_url and current_url.hostname == composer_url.hostname
                          and current_url.path.rstrip("/") == composer_url.path.rstrip("/"))
                if resume:
                    actual = read_identity(page, account["platform"])
                    if not actual or str(actual["uid"]) != str(account["uid"]):
                        raise BrowserPublishError("platform_login_required", "请重新登录原账号后核对已有官方草稿")
                if not prepare and not resume:
                    verify_account(page, account, guard, manager=True)
                    reveal()
                    save(manager_opened_at_epoch=time.time())
                    return
                prepared = prepare_page(page, account, target, batch, guard) if prepare else {}
                # Persist a boundary before the person can interact with this
                # page. A restart cannot silently prepare another submission.
                guard()
                if resume:
                    previous = service.store.one("SELECT id FROM publishing_attempts WHERE batch_id=? AND kind=? ORDER BY created_at DESC LIMIT 1",
                                                 (batch_id, "official_page:" + target_id))
                    if not previous:
                        raise BrowserPublishError("handoff_unverified", "原官方页面操作记录不完整，请先核对已发表作品")
                    attempt = previous["id"]
                else:
                    attempt = service._attempt(batch_id, "official_page:" + target_id)
                opened = handoff.get("opened_at_epoch") or time.time()
                save(**prepared, phase="waiting_user", exposed=True, opened_at_epoch=opened)
                service._set_target(batch_id, target_id, submitted_at_epoch=target.get("submitted_at_epoch") or opened,
                    message="请在官方页面核对内容、声明和查看权限，由你点击发布")
                responses = []
                def observe(response):
                    try:
                        request = response.request
                        if request.method != "POST": return
                        from .publishing_native.defaults import RECEIPT_SPECS
                        spec = RECEIPT_SPECS[account["platform"]]
                        url = urlsplit(response.url)
                        hosts = {spec["receipt_host"], "creator.xiaohongshu.com"} if account["platform"] == "xhs" else {spec["receipt_host"]}
                        if url.hostname in hosts and url.path.rstrip("/") in {p.rstrip("/") for p in spec["submit_paths"]}:
                            responses.append(response)
                    except Exception:
                        pass
                page.on("response", observe)
                try:
                    reveal(); exposed = True
                    deadline = time.monotonic() + 1200
                    while time.monotonic() < deadline:
                        guard()
                        while responses:
                            response = responses.pop(0)
                            raw = response.text()
                            if len(raw) > 1024 * 1024: continue
                            actual = read_identity(page, account["platform"])
                            if not actual or str(actual["uid"]) != str(account["uid"]):
                                raise BrowserPublishError("account_mismatch", "账号发生变化，请到官方记录核对原作品")
                            result = receipt_from_response(account["platform"], response.url, "POST", json.loads(raw))
                            matches = submission_matches(account["platform"], response.request.post_data_json, target)
                            if result and matches:
                                # The person can replace media on the official
                                # page. Require explicit association, not title-
                                # only automatic claims about the frozen video.
                                save(phase="response_observed", candidate=result,
                                     candidate_account_uid=str(account["uid"]))
                                service._set_target(batch_id, target_id, status="unknown",
                                    message="已收到官方页面结果，请返回工作台核对并关联本次作品", error=None)
                                return
                        if getattr(page, "_superip_is_visible", lambda: True)() is False:
                            break
                        page.wait_for_timeout(500)
                    save(phase="needs_check")
                    service._set_target(batch_id, target_id, status="unknown",
                        message="官方页面操作已结束，请核对作品记录；工作台不会自动重新发表", error=None)
                finally:
                    page.remove_listener("response", observe)
        except Exception as exc:
            from .diagnostics.error_details import redact_error
            save(phase="needs_check" if exposed or handoff.get("exposed") else "needs_retry",
                 error=redact_error(getattr(exc, "message", "官方页面操作未完成，请稍后重试")))
            if exposed or handoff.get("exposed"):
                service._set_target(batch_id, target_id, status="unknown", message="请先核对官方作品记录，避免重复发表")
        finally:
            if attempt:
                service._finish_attempt(attempt, "unknown", "official_page_requires_result_association")
            with self.lock:
                self.active.discard(target_id)

    def associate(self, user_id, batch_id, target_id, body):
        service = self.service
        with service.outbound_lock, self.lock:
            batch, target, _ = self.state(user_id, batch_id, target_id, body)
            if target_id in self.active:
                raise _error("handoff_busy", "请先返回工作台并等待官方页面读取完成")
            handoff = dict(target.get("handoff") or {})
            candidate = handoff.get("candidate")
            if not isinstance(candidate, dict) or handoff.get("phase") != "response_observed":
                raise _error("handoff_unverified", "没有可关联的平台结果，请打开官方记录核对")
            row = service.browser_accounts._row(user_id, target["account_id"])
            if str(row["uid"]) != handoff.get("candidate_account_uid"):
                raise _error("account_mismatch", "原发布账号发生变化，请重新核对")
            if candidate.get("status") == "failed":
                updates = {"status": "failed", "error": candidate.get("error")}
            elif candidate.get("work_id"):
                # This confirms the person's association, never an audit pass.
                updates = {k: candidate[k] for k in ("work_id", "work_url") if k in candidate}
                updates.update(status="processing", error=None, message="已关联本次作品，正在核对审核与可见性")
            else:
                raise _error("handoff_unverified", "平台尚未返回作品编号，请继续核对官方记录")
            handoff.update(phase="associated", associated_at_epoch=time.time(), association_source="user_confirmed_official_response")
            service._set_target(batch_id, target_id, **updates, handoff=handoff)
            with service.store.transaction() as db:
                db.execute("UPDATE publishing_attempts SET status=?,detail=? WHERE batch_id=? AND kind=?",
                    (updates["status"], "user_confirmed_official_response", batch_id, "official_page:" + target_id))
        return service.get(user_id, batch_id)

    def associate_work(self, user_id, batch_id, target_id, body):
        service = self.service
        with self.lock:
            batch, target, _ = self.state(user_id, batch_id, target_id, body)
            if target_id in self.active:
                raise _error("handoff_busy", "请先返回工作台并等待官方页面读取完成")
            work_id = work_identifier(target["platform"], body.work)
            if target.get("work_id") and target["work_id"] != work_id:
                raise _error("work_conflict", "这条任务已有不同的作品编号，请核对原记录")
        with service.browser_accounts.session(user_id, target["account_id"]) as (page, account):
            if account["platform"] != target["platform"]:
                raise _error("account_mismatch", "账号与目标平台不一致")
            manager = service.connector_updates.manager
            updates = manager.load(manager.snapshot(target["platform"])).refresh_target(page,
                target["platform"], account, {**target, "work_id": work_id}, batch,
                lambda: service.browser_accounts.page_guard(user_id, page))
            if not updates or updates.get("work_id") != work_id or not updates.get("moderation"):
                raise _error("work_unverified", "未在原账号读取到这条作品，请核对作品编号并稍后重试")
        with service.outbound_lock, self.lock:
            _, current, _ = self.state(user_id, batch_id, target_id, body)
            if target_id in self.active or current.get("work_id") not in (None, work_id):
                raise _error("work_conflict", "任务状态已变化，请刷新后核对")
            from .publishing_moderation import preserve_publication
            handoff = {**(current.get("handoff") or {}), "phase": "associated",
                       "associated_at_epoch": time.time(), "association_source": "user_confirmed_owner_verified_work"}
            updates = {k: v for k, v in updates.items() if k in {"status", "work_id", "work_url", "moderation", "error"}}
            updates = preserve_publication({**current, "work_id": work_id}, updates)
            # Association is not contradictory resubmission; preserve historical
            # failure status if it exists and add the verified work separately.
            if current["status"] == "failed" and updates.get("status") != "published": updates.pop("status", None)
            service._set_target(batch_id, target_id, **updates, handoff=handoff)
        return service.get(user_id, batch_id)


def register_handoffs(router, app, authenticated, invoke):
    @router.post("/batches/{batch_id}/targets/{target_id}/official-page", status_code=202)
    def open_page(batch_id: str, target_id: str, body: HandoffInput, auth=Depends(authenticated)):
        return {"batch": invoke(app.state.publishing.handoffs.start, auth, batch_id, target_id, body)}

    @router.post("/batches/{batch_id}/targets/{target_id}/official-result")
    def associate(batch_id: str, target_id: str, body: HandoffInput, auth=Depends(authenticated)):
        return {"batch": invoke(app.state.publishing.handoffs.associate, auth, batch_id, target_id, body)}

    @router.post("/batches/{batch_id}/targets/{target_id}/official-work")
    def associate_work(batch_id: str, target_id: str, body: WorkAssociationInput, auth=Depends(authenticated)):
        return {"batch": invoke(app.state.publishing.handoffs.associate_work, auth, batch_id, target_id, body)}
