"""Durable browser writes share the publishing service's frozen files and history."""
from __future__ import annotations

import time
import re

from .browser_publish_platforms import PRIMARY_PLATFORMS, BrowserPublishError, publish
from .publishing_platform_registry import NATIVE_PLATFORMS


def execute(service, user_id, batch_id):
    value, targets, _ = service._read_batch(user_id, batch_id)
    if value["status"] != "queued":
        return
    attempted = False
    try:
        service._verify_frozen(user_id, value, targets)
        if value.get("parent_batch_id"):
            service._recheck_retry_sources(user_id, targets)
        from .publishing_connector_service import pin_batch
        from .publishing_official_page import is_official
        native_targets = [t for t in targets if not is_official(t)]
        pins = pin_batch(service, user_id, value, native_targets) if native_targets else {}
        for target in targets:
            if target["status"] != "queued":
                continue
            attempt = None
            result = None
            session_guard = None
            def guard():
                service._outbound_ready(user_id, value)
                if session_guard: session_guard()
            def before_submit(click):
                nonlocal attempt, attempted
                with service.outbound_lock, service.session_lock:
                    guard()
                    if attempt is not None or service.store.one(
                            "SELECT id FROM publishing_attempts WHERE batch_id=? AND kind=? LIMIT 1",
                            (batch_id, "browser_submit:" + target["id"])):
                        raise BrowserPublishError("duplicate_submission_blocked", "此账号已经提交过，请核对原发布结果", uncertain=True)
                    # Each target has its own write boundary; a restart must
                    # never submit a previously-clicked target again.
                    attempt = service._attempt(batch_id, "browser_submit:" + target["id"])
                    attempted = True
                    service._set_target(batch_id, target["id"], status="unknown", error="正在等待平台返回发布结果",
                                        submitted_at_epoch=time.time())
                    click()
            def progress(stage, message):
                with service.outbound_lock:
                    guard()
                    if attempt is not None:
                        raise BrowserPublishError("submit_already_started", "发布已经提交，请等待平台结果", uncertain=True)
                    service._set_batch(batch_id, status="uploading")
                    match = re.search(r"（(\d+(?:\.\d+)?)%）", message)
                    percentage = float(match.group(1)) if match else None
                    service._set_target(batch_id, target["id"], status="queued", progress_message=message, upload_progress=percentage)
            try:
                guard()
                if is_official(target):
                    service._set_target(batch_id, target["id"], status="needs_user_action",
                        handoff={"phase": "ready", "exposed": False},
                        message="素材和文案已准备，请打开官方页面核对并发布", error=None)
                    continue
                if target["platform"] in pins and pins[target["platform"]].get("error"):
                    error = pins[target["platform"]]["error"]
                    raise BrowserPublishError(error["code"], error["message"])
                if target["platform"] not in NATIVE_PLATFORMS:
                    raise BrowserPublishError("platform_deferred", "此平台暂未开放自动视频发布，请选择其他平台")
                if target["platform"] in {"bilibili", "kuaishou"} and target.get("publishing_contract") != "creator-five-v1":
                    raise BrowserPublishError("platform_confirmation_required", "此发布记录需要重新准备，请核对当前平台设置后再发布")
                with service.browser_accounts.session(user_id, target["account_id"]) as (page, account):
                    session_guard = getattr(page, '_superip_session_guard', None)
                    if account["platform"] != target["platform"]:
                        raise BrowserPublishError("account_mismatch", "发布账号与目标平台不一致")
                    if target["platform"] in NATIVE_PLATFORMS:
                        from .media import load_config
                        pin = pins[target["platform"]]
                        if pin["component"]["platform"] != target["platform"]:
                            raise BrowserPublishError("connector_pin_invalid", "发布连接与平台不一致，请重新准备此账号")
                        runtime = service.connector_updates.manager.load(pin["component"])
                        native = runtime.NativePublisher(page, target["platform"], account, user_id, service.store, guard,
                            rules=pin["rules"], ffprobe=load_config(service.store, user_id)["ffprobe"])
                        native.connector_key = pin["component"].get("sha256") or "builtin:" + pin["component"].get("host_version", "legacy")
                        prepared = native.prepare(target, value["video_path"], target.get("cover_path") or value["cover_path"], progress)
                        confirm_identity = getattr(service.browser_accounts, 'confirm_native_identity', None)
                        if confirm_identity: confirm_identity(user_id, page, account)
                        if target["platform"] in {"bilibili", "kuaishou"} and isinstance(prepared.get("result_identity"), dict):
                            service._set_target(batch_id, target["id"], upload_identity=prepared["result_identity"])
                        result = native.submit(prepared, before_submit)
                        if attempt is None or not isinstance(result, dict) or result.get("status") not in {"processing", "submitted", "unknown", "failed"}:
                            result = None
                            raise BrowserPublishError("result_unknown", "暂时无法核对平台结果，请勿重复发布", uncertain=True)
                        result = {key: item for key, item in result.items() if key in {"status", "work_id", "work_url", "message", "error"}}
                    else:
                        result = publish(page, target["platform"], account, target,
                            value["video_path"], target.get("cover_path") or value["cover_path"],
                            guard, before_submit, progress)
                    service._set_target(batch_id, target["id"], **result, progress_message=None)
                    if attempt: service._finish_attempt(attempt, result["status"])
            except Exception as exc:
                if result is not None:
                    # A later session-storage error cannot erase a real receipt.
                    service._set_target(batch_id, target["id"], **result, progress_message=None)
                    if attempt: service._finish_attempt(attempt, result["status"])
                    continue
                # A missing acknowledgement is never considered a safe failure.
                uncertain = attempt is not None or getattr(exc, "uncertain", False)
                code = getattr(exc, "code", "browser_publish_failed")
                if code == "publish_controlled":
                    return
                message = getattr(exc, "message", "平台发布操作未完成，作品尚未提交")
                if uncertain: message = "平台提交结果待核对，请勿重复发布"
                if code.startswith("session_") or code == "service_stopping":
                    if attempt:
                        service._set_target(batch_id, target["id"], status="unknown", error=message, progress_message=None)
                        service._finish_attempt(attempt, "unknown")
                    service._set_batch(batch_id, status="paused_auth", error={"code": code, "message": message})
                    return
                error = {"code":code, "message":message}
                diagnostic = getattr(exc, "diagnostic", None)
                if isinstance(diagnostic, dict):
                    error["diagnostic"] = {key: diagnostic.get(key) for key in ("operation", "http_status", "platform_code")}
                service._set_target(batch_id, target["id"], status="unknown" if uncertain else "failed",
                                    error=error, progress_message=None)
                if attempt: service._finish_attempt(attempt, "unknown")
            finally:
                # The account context has released its browser lease. Keep the
                # workbench/session checks, but never reuse that expired lease
                # when aggregating receipts or starting the next account.
                session_guard = None
        current = service._read_batch(user_id, batch_id)[1]
        with service.outbound_lock:
            guard()
            service._set_batch(batch_id, status="submitted" if any(t["status"] in {"submitted", "processing", "published", "unknown", "needs_user_action"}
                              for t in current) else "failed", error=None)
        try:
            refresh(service, user_id, value, current)
        except Exception:
            service._set_batch(batch_id, error={"code": "receipt_check_deferred", "message": "平台提交已记录，结果回查暂不可用，可稍后刷新"})
    except Exception as exc:
        if getattr(exc, "code", None) == "publish_controlled":
            return
        service._set_batch(batch_id, status="unknown" if attempted else "failed",
            error={"code": getattr(exc, "code", "browser_publish_failed"),
                   "message": "平台提交结果待核对" if attempted else getattr(exc, "message", "发布准备失败")})


def refresh(service, user_id, value, targets):
    """Read current moderation without erasing the original publication fact."""
    from .publishing_moderation import preserve_publication, read_failure
    for target in targets:
        platform, work_id = target["platform"], target.get("work_id")
        tracked = platform in {"xhs", "kuaishou"} and bool(work_id)
        if target["status"] not in {"processing", "submitted", "unknown"} and not tracked:
            continue
        if target.get("handoff") and not work_id:
            continue
        service._auth(user_id)
        try:
            with service.browser_accounts.session(user_id, target["account_id"]) as (page, account):
                if platform not in NATIVE_PLATFORMS:
                    continue
                manager = service.connector_updates.manager
                runtime = manager.load(manager.snapshot(platform))
                updates = runtime.refresh_target(page, platform, account, target, value,
                    lambda: service.browser_accounts.page_guard(user_id, page))
                service._auth(user_id)
                if updates:
                    service._set_target(value["id"], target["id"], **preserve_publication(target, updates))
                if tracked and (not updates or not updates.get("moderation")):
                    service._set_target(value["id"], target["id"], moderation=read_failure(
                        target.get("moderation"), "本次未读取到明确审核状态，上次结果暂未更新"))
        except Exception as exc:
            service._auth(user_id)
            if tracked:
                service._set_target(value["id"], target["id"], moderation=read_failure(target.get("moderation"),
                    getattr(exc, "message", "本次状态读取失败，上次审核结果暂未更新")))
            else:
                service._set_target(value["id"], target["id"], message="平台回查暂未取得可核验结果，可稍后刷新")
    return service.get(user_id, value["id"])
