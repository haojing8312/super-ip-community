"""Community composition root. No commercial session, hosted API or billing service."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, SecretStr

from .community_runtime.storage import Notice, SERVICES


class LocalOnly(httpx.BaseTransport):
    """Fail closed for any operation that still expects a hosted control plane."""

    def handle_request(self, request):
        return httpx.Response(
            404,
            json={
                "error": {"code": "community_local_only", "message": "此操作需要本机配置，未连接商业平台。"}
            },
        )


def ensure_local_identity(store, root):
    session = store.get_session()
    if session:
        if session.get("auth_protocol") != "community":
            raise ValueError("已拒绝打开其他版本的用户资料。")
        return
    store.set_session(
        {
            "auth_protocol": "community",
            "user": {"id": "local-creator", "username": "local", "display_name": "本机创作者"},
            "access_token": secrets.token_urlsafe(32),
            "session_id": secrets.token_hex(16),
            "tenant_id": 0,
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=3650)).isoformat(),
        }
    )


class Credential(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: SecretStr
    revision: str | None = None


def keys_router(app, authenticated, error):
    router = APIRouter(prefix="/api/community")
    import threading

    lock = threading.Lock()

    def check(request, service, revision):
        if request.headers.get("x-superip-agent") or request.headers.get("x-community-settings") != "1":
            raise error(403, "settings_only", "请在设置中心修改密钥。")
        if service not in SERVICES:
            raise error(404, "unknown_provider", "服务不存在。")
        if app.state.community_store.revision(service) != revision:
            raise error(409, "key_changed", "连接已变化，请重新打开设置。")

    def items():
        keys = app.state.community_store
        direct = keys.overrides()
        return [
            {"service": name, "revision": keys.revision(name), "direct": name in direct} for name in SERVICES
        ]

    @router.put("/connections/{service}/direct")
    def prefer(service: str, revision: str, enabled: bool, request: Request, auth=Depends(authenticated)):
        with lock:
            check(request, service, revision)
            try:
                app.state.community_store.direct(service, revision, enabled)
            except Notice as exc:
                raise error(409, "key_changed", str(exc)) from None
            return items()

    @router.get("/connections")
    def listing(auth=Depends(authenticated)):
        return items()

    @router.post("/connections/workbuddy/test")
    def verify_site(revision: str, request: Request, auth=Depends(authenticated)):
        check(request, "workbuddy", revision)
        try:
            ops = app.state.cloud_media.verify_workbuddy(str(auth["user"]["id"]), revision)
        except Notice as exc:
            raise error(400, "key_check_failed", str(exc)) from None
        except Exception:
            raise error(502, "key_check_unavailable", "无法核对资源站密钥，请检查网络后重试。") from None
        check(request, "workbuddy", revision)
        return {"operations": ops}

    @router.put("/connections/{service}")
    def save(service: str, body: Credential, request: Request, auth=Depends(authenticated)):
        with lock:
            check(request, service, body.revision)
            try:
                app.state.community_store.put(service, body.key.get_secret_value().strip())
            except Notice as exc:
                raise error(400, "invalid_key", str(exc)) from None
            return items()

    @router.delete("/connections/{service}")
    def remove(service: str, revision: str, request: Request, auth=Depends(authenticated)):
        with lock:
            check(request, service, revision)
            app.state.community_store.remove(service)
            return items()

    return router
