"""Shared GUI/CLI/MCP service. No media runtime imports at startup."""
import asyncio
import json
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .config import Settings
from .integrations import IntegrationError, IntegrationManager
from .store import Store
from .session_secrets import SessionStorageError


def now():
    return datetime.now(timezone.utc).isoformat()


class JavaScriptStaticFiles(StaticFiles):
    def __init__(self, *args, features=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.features = features

    async def get_response(self, path, scope):
        if self.features and path in {".", "", "index.html"}:
            content, sequence = await asyncio.to_thread(self.features.web_response)
            if content is not None:
                return Response(content, media_type="text/html", headers={"cache-control": "no-store",
                    "x-superip-feature-sequence": str(sequence)})
        elif self.features:
            content = await asyncio.to_thread(self.features.public_web_asset, path)
            if content is not None:
                import mimetypes
                mime = "text/javascript" if Path(path).suffix in {".js", ".mjs"} else mimetypes.guess_type(path)[0] or "application/octet-stream"
                return Response(content, media_type=mime, headers={"cache-control": "no-store"})
        return await super().get_response(path, scope)

    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = super().file_response(full_path, stat_result, scope, status_code)
        suffix = Path(full_path).suffix.lower()
        if suffix in {".js", ".mjs"}:
            response.headers["content-type"] = "text/javascript; charset=utf-8"
        elif suffix == ".html":
            response.headers["cache-control"] = "no-store"
        return response


class ApiError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


class WorkspaceInput(BaseModel):
    root_path: str = Field(min_length=1)
    name: str | None = None


class IntegrationInput(BaseModel):
    api_key: str | None = Field(default=None, max_length=2048)
    base_url: str | None = Field(default=None, max_length=256)


class WorkDirectoryInput(BaseModel):
    selected_directory: str = Field(min_length=1, max_length=4096)


def create_app(settings=None, *, control_transport=None, parser=None, media_runner=None, media_probe=None,
                integration_transport=None, secret_protector=None, update_transport=None,
                publishing_transport=None, cloud_media_transport=None, allow_workdir_changes=False,
                session_protector=None, recharge_transport=None, feature_transport=None):
    settings = settings or Settings.from_env()
    if settings.auth_protocol != "community" or settings.tenant_id != 0 or settings.feature_updates:
        raise ValueError("只支持社区版独立工作区")
    community = True
    if community:
        from .community import LocalOnly, ensure_local_identity, keys_router
        if settings.control_base_url != "https://community.invalid":
            raise ValueError("社区版不能使用商业服务地址")
        control_transport = cloud_media_transport = recharge_transport = update_transport = LocalOnly()
        # The original location manager is kept, using a separate community anchor.
    from .tenant_binding import claim
    claim(settings.data_dir, settings.control_base_url, settings.tenant_id)
    session_lock = threading.RLock()
    session_generation = 0
    stopping = threading.Event()

    def cloud_session_provider(user_key):
        from .cloud_media import CloudAuthenticationError
        with session_lock:
            session = app.state.store.get_session()
            if not session or str(session.get("user", {}).get("id", "")) != str(user_key):
                raise CloudAuthenticationError("invalid_session", "云端任务所属账号已退出，请重新登录原账号", 401)
            if session.get("tenant_id", 0) != settings.tenant_id:
                raise CloudAuthenticationError("tenant_mismatch", "本机登录属于另一工作台，请重新登录", 409)
        with session_lock:
            current = app.state.store.get_session()
            if not current or str(current.get("user", {}).get("id", "")) != str(user_key):
                raise CloudAuthenticationError("invalid_session", "云端任务所属账号已退出，请重新登录原账号", 401)
            return {**current, "user_key": str(user_key)}

    @asynccontextmanager
    async def lifespan(app):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        store = Store(settings.data_dir / "workbench.sqlite3", session_protector=session_protector,
                      diagnostics=app.state.support_diagnostics)
        app.state.store = store
        if community:
            from .community_runtime.storage import Store as ConnectionStore
            app.state.community_store = ConnectionStore(Settings.default_data_dir().parent)
            ensure_local_identity(store, settings.data_dir)
        from .browser_service import BrowserService
        app.state.browser_service = BrowserService(store, settings.data_dir, ApiError)
        from .article_service import ArticleService
        app.state.article_sources = ArticleService(app, ApiError)
        from .customer_service import setup_customer_tables
        setup_customer_tables(store)
        app.state.customer_native.schema()
        app.state.environment_setup.adapter.recover()
        from .cloud_media import CloudMediaService
        if community:
            from functools import partial
            from .community_runtime.service import PersonalMedia
            CloudMediaService = partial(PersonalMedia, connections=app.state.community_store)
        app.state.cloud_media = CloudMediaService(
            settings.control_base_url, cloud_session_provider,
            settings.data_dir / "workbench.sqlite3", settings.data_dir / "cloud-media",
            transport=cloud_media_transport if cloud_media_transport is not None else control_transport,
            timeout=max(30, settings.control_timeout), upload_limit_bytes=200 * 1024 * 1024,
        )
        # Speech execution is cloud-only. Retained local records never enable a model runner.
        from .cloud_speech import CloudSpeechService
        app.state.cloud_speech = CloudSpeechService(store, app.state.cloud_media, settings.data_dir / "speech")
        store.cloud_speech = app.state.cloud_speech
        from .material_catalog import cleanup_catalog_files
        cleanup_catalog_files(app)
        app.state.integrations = IntegrationManager(
            store, protector=secret_protector, transport=integration_transport,
            timeout=settings.control_timeout,
        )
        from .media import MediaManager
        app.state.media = MediaManager(store, settings.data_dir, media_runner, media_probe)
        from .video_download import VideoDownloadManager
        app.state.video_downloads = VideoDownloadManager(store, settings.data_dir, probe=app.state.media.probe)
        from .transcript_proofreading import ExtractionProofreader
        app.state.video_downloads.proofreader_factory = lambda user: ExtractionProofreader(app, user)
        app.state.video_downloads.browser_service = app.state.browser_service
        app.state.video_copy.recover()
        app.state.learning.recover()
        app.state.copy_reviews.recover()
        from .edit_harness_report import ReportQueue
        app.state.edit_harness_reports = ReportQueue(app, store)
        app.state.production.recover()
        app.state.production_edit_batches.recover()
        app.state.ai_edit_effects.recover()
        app.state.ai_edit_effect_batches.recover()
        app.state.production_runs.recover()
        app.state.voice_synthesis.recover()
        from .remix import RemixManager
        app.state.remix = RemixManager(store, settings.data_dir)
        from .publishing import PublishService
        app.state.publishing = PublishService(
            store, settings.data_dir, app.state.integrations, app.state.media,
            authenticated, transport=publishing_transport, session_lock=session_lock,
            manual_only=True,
        )
        app.state.publishing.browser_accounts.native_service = lambda: app.state.browser_service
        from .manual_publishing import ManualPublishing
        app.state.manual_publishing = ManualPublishing(app.state.publishing, app.state.browser_service,
                                                       preparation=app.state.publish_preparation)
        from .updater import UpdateManager
        app.state.updater = UpdateManager(settings, store, transport=update_transport)
        app.state.updater.workdir_change_enabled = allow_workdir_changes
        stopping.clear()
        with store.transaction() as db:
            db.execute("UPDATE jobs SET status='interrupted',finished_at=?,error=? WHERE status IN ('queued','running')",
                       (now(), json.dumps({"code": "interrupted", "message": "服务已中断，请重新扫描"})))
        app.state.avatar_scenes.start()
        app.state.avatar_style_catalog.start()
        app.state.avatar_backgrounds.start()
        app.state.avatar_outfits.start()
        app.state.remix_workflow.start()
        app.state.remix_generation.start()
        await app.state.workflow_automation.start()
        await app.state.connector_workflow.start()
        await app.state.topic_library.start()
        app.state.feature_updates.start()
        app.state.ai_policy_sync.start(enabled=control_transport is None and cloud_media_transport is None)
        if not community:
            app.state.edit_harness_reports.start()
        from .community_runtime.leads import LeadDesk
        app.state.leads = LeadDesk(app)
        app.state.leads.start()
        yield
        await asyncio.to_thread(app.state.leads.close)
        app.state.connector_workflow.stopping = True
        if not await asyncio.to_thread(app.state.ai_policy_sync.close):
            raise RuntimeError("AI配置同步尚未安全停止，保留当前工作目录")
        if not await asyncio.to_thread(app.state.feature_updates.close):
            raise RuntimeError("功能更新尚未安全停止，保留当前工作目录")
        capture = getattr(app.state, 'diagnostic_capture', None)
        if capture is not None:
            try:
                capture.stop()
            except Exception:
                pass
        await app.state.topic_library.close()
        await app.state.connector_workflow.shutdown()
        await app.state.workflow_automation.shutdown()
        if not await asyncio.to_thread(app.state.remix_workflow.shutdown):
            raise RuntimeError("参考视频制作尚未安全停止，请稍后重试关闭")
        if not await asyncio.to_thread(app.state.remix_generation.shutdown):
            raise RuntimeError("镜头生成尚未安全停止，请稍后重试关闭")
        if not await asyncio.to_thread(app.state.avatar_scenes.shutdown):
            raise RuntimeError("图片生成任务尚未安全停止，请稍后重试关闭")
        if not await asyncio.to_thread(app.state.avatar_style_catalog.shutdown):
            raise RuntimeError("形象素材更新尚未安全停止，请稍后重试关闭")
        if not await asyncio.to_thread(app.state.avatar_outfits.shutdown):
            raise RuntimeError("我的服装更新尚未安全停止，请稍后重试关闭")
        if not await asyncio.to_thread(app.state.avatar_backgrounds.shutdown):
            raise RuntimeError("我的背景更新尚未安全停止，请稍后重试关闭")
        if not await asyncio.to_thread(app.state.remix.environment.shutdown):
            raise RuntimeError("视频合成环境准备尚未安全停止，请稍后重试关闭")
        await app.state.environment_setup.shutdown()
        if not await asyncio.to_thread(app.state.runtime_components.shutdown):
            raise RuntimeError("组件准备尚未安全停止")
        await asyncio.to_thread(app.state.source_platform_setup.close)
        await asyncio.to_thread(app.state.article_sources.close)
        app.state.browser_service.close()
        if not await asyncio.to_thread(app.state.production_runs.shutdown):
            raise RuntimeError("自动制作调度未能停止，请保留工作台数据后重试关闭")
        app.state.updater.close()
        stopping.set()
        app.state.publishing.close()
        await asyncio.to_thread(app.state.ai_edit_effect_batches.shutdown)
        if not await asyncio.to_thread(app.state.ai_edit_effects.shutdown, 360):
            raise RuntimeError("AI 效果剪辑未能在停机期限内安全结束")
        if hasattr(app.state, "ai_edit_jobs"):
            stopped = await asyncio.to_thread(app.state.ai_edit_jobs.shutdown, 360)
            if not stopped:
                # Keep dependent media/store objects alive until the media worker
                # actually stops. A later restart may otherwise race its writes.
                raise RuntimeError("AI 剪辑后台制作未能在停机期限内安全结束")
        await asyncio.to_thread(app.state.voice_synthesis.shutdown)
        if getattr(app.state, "creation_writing", None):
            await app.state.creation_writing.shutdown()
        await app.state.video_copy.shutdown()
        await app.state.learning.shutdown()
        await app.state.copy_reviews.shutdown()
        await asyncio.to_thread(app.state.text_prewarm.close)
        await app.state.customer_runtime.close()
        await app.state.customer_native.close()
        await asyncio.to_thread(app.state.production_edit_batches.shutdown)
        await asyncio.to_thread(app.state.production.shutdown)
        if getattr(app.state, "content_prepare_runs", None):
            app.state.content_prepare_runs.close()
        app.state.video_downloads.shutdown()
        if getattr(app.state, "material_library", None):
            app.state.material_library.shutdown()
        app.state.media.shutdown()
        app.state.remix.shutdown()
        app.state.integrations.close()
        if hasattr(app.state, "cloud_quote_preparations"):
            app.state.cloud_quote_preparations.close()
        await asyncio.to_thread(app.state.edit_harness_reports.close)
        app.state.cloud_media.close()
        if app.state.cloud_speech is not None:
            app.state.cloud_speech.close()
        with store.transaction() as db:
            db.execute("UPDATE jobs SET status='interrupted',finished_at=?,error=? WHERE status IN ('queued','running')",
                       (now(), json.dumps({"code": "interrupted", "message": "服务已退出，请重新扫描"})))
        app.state.support_diagnostics.record('service_stopped')
        app.state.support_diagnostics.close()
        # Daemon scan workers may still be unwinding; they check stopping before committing.
        # SQLite closes when this app is released; do not close underneath a worker.

    app = FastAPI(title="Super IP Workbench", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    from .feature_updates import FeatureUpdates
    from .feature_trust import ORIGIN as feature_origin
    app.state.feature_updates = FeatureUpdates(settings.data_dir, settings.static_dir, __version__,
        enabled=settings.feature_updates and settings.control_base_url.rstrip("/") == feature_origin,
        tenant_id=settings.tenant_id, transport=feature_transport, candidate_url=settings.feature_release_url)
    from .support_diagnostics import SupportDiagnostics
    app.state.support_diagnostics = SupportDiagnostics(settings.data_dir)
    from .diagnostics.events import install_logging
    install_logging(app.state.support_diagnostics)
    app.state.support_diagnostics.record("service_started")
    from .runtime_paths import configure as configure_runtime_paths
    from .runtime_components import RuntimeComponentManager
    configure_runtime_paths(settings.data_dir)
    app.state.runtime_components = RuntimeComponentManager(settings.data_dir)
    from .customer_runtime import CustomerRuntime
    app.state.customer_runtime = CustomerRuntime(settings.data_dir)

    @app.exception_handler(ApiError)
    async def api_error(request, exc):
        route = request.scope.get("route")
        app.state.support_diagnostics.record("api_error", operation=getattr(route, "path", "unmatched"),
            method=request.method, status=exc.status, code=exc.code,
            request_id=getattr(request.state, "diagnostic_id", "unknown"))
        error = {"code": exc.code, "message": exc.message}
        details = getattr(exc, "details", None)
        if exc.code in {"duplicate_video_pending", "duplicate_content_published"} and isinstance(details, dict):
            fields = ("batch_id", "target_id", "platform", "account_name", "status", "created_at")
            error["details"] = {"conflicts": [
                {key: item[key] for key in fields if isinstance(item.get(key), str)}
                for item in details.get("conflicts", []) if isinstance(item, dict)
            ]}
        return JSONResponse(status_code=exc.status, content={"error": error})

    @app.exception_handler(SessionStorageError)
    async def session_storage_error(request, exc):
        app.state.support_diagnostics.record("session_storage_error", code=exc.code, status=exc.status)
        return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}})

    from .cloud_media import CloudMediaError

    @app.exception_handler(CloudMediaError)
    async def cloud_media_error(request, exc):
        return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        from .workflow_validation_errors import project_workflow_validation_error, workflow_validation_operation
        route_template = getattr(request.scope.get("route"), "path", "")
        content = project_workflow_validation_error(route_template, request.method, exc)
        if content is not None:
            app.state.support_diagnostics.record("workflow_validation_error",
                operation=workflow_validation_operation(route_template, request.method),
                status=400, code=content["error"]["code"],
                request_id=getattr(request.state, "diagnostic_id", "unknown"))
            return JSONResponse(status_code=400, content=content)
        return JSONResponse(status_code=400, content={"error": {"code": "invalid_request", "message": "请求字段不合法"}})

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        # Prevent arbitrary websites from driving the shared desktop session.
        allowed_hosts = {"127.0.0.1", "localhost", "::1"}
        if control_transport is not None and not community:
            allowed_hosts.add("testserver")
        if request.url.hostname not in allowed_hosts:
            return JSONResponse(status_code=403, content={"error": {"code": "invalid_host", "message": "仅允许本地工作台访问"}})
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            return JSONResponse(status_code=403, content={"error": {"code": "invalid_origin", "message": "仅允许本地工作台访问"}})
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse(status_code=403, content={"error": {"code": "invalid_origin", "message": "仅允许本地工作台访问"}})
        if community and request.url.path.startswith(("/api/session/", "/api/recharge", "/api/points/", "/api/points-ledger", "/api/updates/", "/api/update/", "/api/client-trials", "/api/feature-updates/check")):
            return JSONResponse(status_code=404, content={"error":{"code":"local_only","message":"社区版不提供此平台服务"}})
        request.state.diagnostic_id = uuid.uuid4().hex
        from .support_diagnostics import request_id
        diagnostic_context = request_id.set(request.state.diagnostic_id)
        from .diagnostics.context import current as event_context, recorder as event_recorder
        event_token = event_context.set({'trace_id': request.state.diagnostic_id})
        recorder_token = event_recorder.set(app.state.support_diagnostics)
        from .read_timing import current as timing_current, Timings
        timing = Timings()
        timing_context = timing_current.set(timing)
        started = time.monotonic()
        try:
            response = await call_next(request)
        except Exception as exc:
            app.state.support_diagnostics.record("api_exception",
                operation=getattr(request.scope.get("route"), "path", "unmatched"),
                error_type=type(exc).__name__, request_id=request.state.diagnostic_id)
            raise
        finally:
            timing_current.reset(timing_context)
            with timing.lock:
                durations = list(timing.totals.items())
            for category, duration in durations:
                if duration >= 0.05:
                    app.state.support_diagnostics.record('read_timing',
                        operation=getattr(request.scope.get('route'), 'path', 'unmatched'),
                        category=category, duration_ms=round(duration * 1000), request_id=request.state.diagnostic_id)
            request_id.reset(diagnostic_context)
            event_context.reset(event_token)
            event_recorder.reset(recorder_token)
        if request.url.path.startswith("/api/") and not request.url.path.startswith('/api/support/'):
            app.state.support_diagnostics.record("api_request",
                operation=getattr(request.scope.get("route"), "path", "unmatched"),
                method=request.method, status=response.status_code,
                duration_ms=round((time.monotonic() - started) * 1000), request_id=request.state.diagnostic_id)
        response.headers["X-SuperIP-Diagnostic-ID"] = request.state.diagnostic_id
        response.headers["X-SuperIP-Version"] = __version__
        return response

    @app.get("/api/support/diagnostics")
    def support_diagnostics():
        # Technical-only local report: intentionally independent of cloud auth.
        return JSONResponse(app.state.support_diagnostics.report(), headers={"Cache-Control": "no-store"})

    def session_summary(result):
        if not isinstance(result, dict) or not isinstance(result.get("user"), dict):
            raise ApiError(503, "control_unavailable", "账号服务响应异常")
        user = result["user"]
        if any(not isinstance(user.get(key), str) for key in ("id", "username", "display_name")) or not user["id"] or not user["username"]:
            raise ApiError(503, "control_unavailable", "账号服务响应异常")
        try:
            expires = datetime.fromisoformat(result["expires_at"].replace("Z", "+00:00"))
            if expires.tzinfo is None:
                raise ValueError()
        except (KeyError, ValueError, TypeError, AttributeError):
            raise ApiError(503, "control_unavailable", "账号服务响应异常") from None
        return {"user": {key:user[key] for key in ("id","username","display_name")}, "expires_at": result["expires_at"]}

    def account_check(session, generation):
        if community:
            if session.get("auth_protocol")!="community":
                raise ApiError(403,"invalid_session","请使用社区版独立工作目录")
            return session
    def authenticated(request: Request = None):
        nonlocal session_generation
        with session_lock:
            session = app.state.store.get_session()
            if not session:
                raise ApiError(401, "login_required", "请先在工作台登录")
            if session.get("tenant_id", 0) != settings.tenant_id:
                raise ApiError(409, "tenant_mismatch", "本机登录属于另一工作台，请清除本机登录后重新登录")
            generation = session_generation
            agent_token = request.headers.get("x-superip-agent") if request else None
            agent_scope = None
            expected = None
            if agent_token:
                token_record = getattr(app.state, "local_agent_tokens", {}).get(agent_token)
                stamp = getattr(app.state, "local_agent_session_stamp", lambda: None)()
                if isinstance(token_record, dict):
                    expected = token_record.get("stamp")
                    agent_scope = token_record.get("scope")
                    if not isinstance(agent_scope, dict):
                        raise ApiError(403, "agent_scope_denied", "Agent 任务缺少访问范围")
                else:
                    expected = token_record
                if not expected or expected != stamp:
                    raise ApiError(403, "agent_session_changed", "Agent 所属登录会话已结束")
                if agent_scope is not None and (request.method, request.url.path) not in {
                    tuple(item) for item in agent_scope.get("allowed", ())
                }:
                    raise ApiError(403, "agent_scope_denied", "此操作不属于当前 Agent 任务")
        try:
            result = account_check(session, generation)
        except ApiError as exc:
            with session_lock:
                current = app.state.store.get_session()
                same_session = bool(current and session_generation == generation
                    and current.get("access_token") == session["access_token"])
                if exc.status in (401, 403) and same_session:
                    app.state.store.set_session(None)
                    session_generation += 1
            if not same_session:
                raise ApiError(409, "session_changed", "登录状态已变化，请重新读取") from None
            raise
        summary = session_summary(result)
        with session_lock:
            current = app.state.store.get_session()
            if not current or session_generation != generation or current.get("access_token") != session["access_token"]:
                raise ApiError(409, "session_changed", "登录状态已变化，请重新读取")
            stored_user = session.get("user")
            if isinstance(stored_user, dict) and stored_user.get("id") and summary["user"]["id"] != stored_user["id"]:
                raise ApiError(503, "control_unavailable", "账号服务身份与本地会话不一致")
            if agent_token:
                token_record = getattr(app.state, "local_agent_tokens", {}).get(agent_token)
                current_expected = token_record.get("stamp") if isinstance(token_record, dict) else token_record
                if current_expected != expected or current_expected != getattr(
                        app.state, "local_agent_session_stamp", lambda: None)():
                    raise ApiError(403, "agent_session_changed", "Agent 所属登录会话已结束")
            if agent_scope is not None and summary["user"]["id"] != agent_scope.get("user_id"):
                raise ApiError(403, "agent_scope_denied", "Agent 任务与当前账号不一致")
            if request is not None:
                # Long-lived responses must retain the exact session validated
                # above, even if another login happens before their handler runs.
                request.state.auth_session_stamp = app.state.local_agent_session_stamp()
            if agent_token and agent_scope is None:
                app.state.local_agent_verified_tokens[agent_token] = expected
        return summary

    def workspace(workspace_id, auth):
        result = app.state.store.one("SELECT * FROM workspaces WHERE id=? AND user_id=?", (workspace_id, str(auth["user"]["id"])))
        if not result:
            raise ApiError(404, "not_found", "工作区不存在")
        return result

    def public_workspace(row):
        return {key: row[key] for key in ("id", "name", "root_path", "last_scan_job_id")}

    @app.get("/api/health")
    def health():
        from .updater import build_identity
        from .runtime import service_data_dir_identity
        from .workdir import isolated_data_dir_override
        mode = ("restricted" if not allow_workdir_changes else
                "environment" if isolated_data_dir_override() else "managed")
        return {"status": "ok", "service": "super-ip-community" if community else "super-ip-workbench", "version": __version__,
                "commit": build_identity(settings),
                "data_dir_identity": service_data_dir_identity(settings.data_dir),
                "workdir_mode": mode}

    if community:
        app.include_router(keys_router(app, authenticated, ApiError))

    @app.get("/api/session")
    def session_status():
        if not app.state.store.get_session():
            return {"status": "login_required"}
        return {"status": "authenticated", **authenticated(),
                "local_file_routes": list(getattr(app.state, "local_file_routes", {}))}

    @app.get("/api/tenant/bootstrap")
    def tenant_bootstrap():
        if community:
            return {"tenantId":"0","name":"超级 IP 工作台 · 社区版","logoUrl":"","accentColor":"#dec28d","available":True,"revision":1}
    @app.get("/api/display-preferences")
    def display_preferences(auth=Depends(authenticated)):
        if community:
            return {"gray_member":False,"gray_features":[]}
    def integration_call(action):
        try:
            return action()
        except IntegrationError as exc:
            raise ApiError(exc.status, exc.code, exc.message) from None

    def integration_mutation(user_id, action):
        # Serialize Key/region mutations with publishing's authorization boundary.
        with session_lock:
            session = app.state.store.get_session()
            if not session or str(session.get("user", {}).get("id")) != user_id:
                raise ApiError(403, "session_changed", "登录账号已改变，请重新操作")
            return integration_call(action)

    @app.get("/api/settings/integrations")
    def integration_list(auth=Depends(authenticated)):
        return integration_call(lambda: app.state.integrations.list(str(auth["user"]["id"])))

    @app.put("/api/settings/integrations/{provider_id}")
    def integration_save(provider_id: str, body: IntegrationInput, auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        return integration_mutation(user_id, lambda: app.state.integrations.save(
            user_id, provider_id, body.api_key, body.base_url,
        ))

    @app.post("/api/settings/integrations/{provider_id}/test")
    def integration_test(provider_id: str, body: IntegrationInput, auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        return integration_call(lambda: app.state.integrations.test(
            user_id, provider_id, body.api_key, body.base_url,
        ))

    @app.delete("/api/settings/integrations/{provider_id}")
    def integration_remove(provider_id: str, auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        return integration_mutation(user_id, lambda: app.state.integrations.remove(
            user_id, provider_id,
        ))

    @app.get("/api/settings/work-directory")
    def work_directory_status(auth=Depends(authenticated)):
        if not allow_workdir_changes:
            return {"data_dir": str(settings.data_dir), "selected_directory": str(settings.data_dir.parent),
                    "pending_directory": None, "pending_data_dir": None,
                    "requires_restart": False, "env_override": False,
                    "change_allowed": False, "restriction_reason": "restricted_service",
                    "welcome_needed": False}
        from .workdir import WorkdirError, get_workdir_status
        try:
            return get_workdir_status()
        except WorkdirError as exc:
            raise ApiError(409, "workdir_unavailable", str(exc)) from None

    @app.get("/api/settings/work-directory/restart-status")
    def work_directory_restart_status(auth=Depends(authenticated)):
        from .workdir_tasks import restart_status
        return restart_status(app, str(auth["user"]["id"]))

    @app.post("/api/settings/work-directory")
    def work_directory_save(body: WorkDirectoryInput, auth=Depends(authenticated)):
        if not allow_workdir_changes:
            raise ApiError(409, "workdir_unavailable", "隔离服务不能修改用户工作目录")
        from .workdir import WorkdirError, stage_workdir_change
        with app.state.updater.lock:
            if app.state.updater.installing or app.state.updater.scheduled:
                raise ApiError(409, "update_in_progress", "软件更新正在进行或已预约，请完成更新后再更换工作目录")
            if app.state.environment_setup.running:
                raise ApiError(409, "setup_in_progress", "首次使用准备正在进行，请先取消准备，再更换保存位置")
            if app.state.remix.environment.active:
                raise ApiError(409, "hypit_setup_in_progress", "视频合成环境正在准备，请完成后再更换保存位置")
            if app.state.source_platform_setup.running:
                raise ApiError(409, "source_login_in_progress", "平台登录窗口正在使用，请先取消登录或等待检查完成，再更换保存位置")
            if any(app.state.runtime_components.status(identifier).get("status") in {"running", "running_other"}
                   for identifier in ("customer-service", "video-render")):
                raise ApiError(409, "component_setup_in_progress", "组件正在准备，请先取消准备，再更换工作目录")
            try:
                return stage_workdir_change(body.selected_directory)
            except WorkdirError as exc:
                raise ApiError(400, "invalid_work_directory", str(exc)) from None

    @app.post("/api/settings/work-directory/welcome")
    def work_directory_welcome(auth=Depends(authenticated)):
        if not allow_workdir_changes:
            raise ApiError(409, "workdir_unavailable", "当前后台不是桌面受管服务，无法保存工作目录提示")
        from .workdir import WorkdirError, acknowledge_workdir_welcome

        try:
            return acknowledge_workdir_welcome()
        except WorkdirError as exc:
            raise ApiError(409, "workdir_unavailable", str(exc)) from None

    @app.post("/api/workspaces")
    def register(body: WorkspaceInput, auth=Depends(authenticated)):
        root = Path(body.root_path).expanduser()
        if not root.is_absolute() or not root.is_dir():
            raise ApiError(400, "invalid_workspace", "请选择现有的绝对目录")
        if root.is_symlink() or (hasattr(root, "is_junction") and root.is_junction()):
            raise ApiError(400, "invalid_workspace", "请选择原始目录，不使用目录联接")
        root = root.resolve()
        if settings.data_dir.resolve().is_relative_to(root):
            raise ApiError(400, "invalid_workspace", "工作区不能包含工作台应用数据目录")
        key = os.path.normcase(str(root))
        store = app.state.store
        with store.transaction() as db:
            row = db.execute("SELECT * FROM workspaces WHERE user_id=? AND path_key=?", (str(auth["user"]["id"]), key)).fetchone()
            created = row is None
            if created:
                wid = str(uuid.uuid4())
                db.execute("INSERT INTO workspaces(id,user_id,name,root_path,path_key) VALUES(?,?,?,?,?)",
                           (wid, str(auth["user"]["id"]), (body.name or root.name).strip() or root.name, str(root), key))
                row = db.execute("SELECT * FROM workspaces WHERE id=?", (wid,)).fetchone()
        return JSONResponse(status_code=201 if created else 200, content={"workspace": public_workspace(row)})

    @app.get("/api/workspaces")
    def list_workspaces(auth=Depends(authenticated)):
        rows = app.state.store.all("SELECT * FROM workspaces WHERE user_id=? ORDER BY rowid", (str(auth["user"]["id"]),))
        return {"items": [public_workspace(row) for row in rows]}

    def run_scan(job_id, target):
        store = app.state.store
        try:
            with store.transaction() as db:
                if stopping.is_set():
                    return
                db.execute("UPDATE jobs SET status='running',started_at=? WHERE id=?", (now(), job_id))
            if parser is None:
                from .indexer import parse_workspace
                result = parse_workspace(target["root_path"])
            else:
                result = parser(target["root_path"])
            with store.transaction() as db:
                if stopping.is_set():
                    return
                # Preserve missing source records rather than deleting user history.
                for old in db.execute("SELECT * FROM variants WHERE workspace_id=?", (target["id"],)).fetchall():
                    value = json.loads(old["value"])
                    value["source_status"] = "source_missing"
                    db.execute("UPDATE variants SET value=? WHERE workspace_id=? AND content_id=? AND variant_id=?",
                               (json.dumps(value, ensure_ascii=False), target["id"], old["content_id"], old["variant_id"]))
                for content in result["contents"]:
                    for variant in content["variants"]:
                        db.execute("INSERT INTO variants VALUES(?,?,?,?) ON CONFLICT(workspace_id,content_id,variant_id) DO UPDATE SET value=excluded.value",
                                   (target["id"], content["content_id"], variant["variant_id"], json.dumps(variant, ensure_ascii=False)))
                summary = result["summary"]
                summary = {**summary, "source_sha256": result.get("source_sha256")}
                db.execute("UPDATE jobs SET status='succeeded',processed=?,total=?,summary=?,finished_at=? WHERE id=?",
                           (summary["source_rows"], summary["source_rows"], json.dumps(summary, ensure_ascii=False), now(), job_id))
        except Exception as exc:
            error = {"code": getattr(exc, "code", "scan_failed"), "message": getattr(exc, "message", "扫描失败，请检查台账格式后重试")}
            if getattr(exc, "details", None) is not None:
                error["details"] = exc.details
            with store.transaction() as db:
                if not stopping.is_set():
                    db.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE id=?",
                               (json.dumps(error, ensure_ascii=False), now(), job_id))

    @app.post("/api/workspaces/{workspace_id}/scan", status_code=202)
    def scan(workspace_id: str, auth=Depends(authenticated)):
        target = workspace(workspace_id, auth)
        with app.state.store.transaction() as db:
            active = db.execute("SELECT id,status FROM jobs WHERE workspace_id=? AND status IN ('queued','running')", (workspace_id,)).fetchone()
            if active:
                return {"job_id": active["id"], "status": active["status"]}
            jid = str(uuid.uuid4())
            db.execute("INSERT INTO jobs(id,workspace_id,status,created_at) VALUES(?,?,'queued',?)", (jid, workspace_id, now()))
            db.execute("UPDATE workspaces SET last_scan_job_id=? WHERE id=?", (jid, workspace_id))
        threading.Thread(target=run_scan, args=(jid, target), name="superip-scan", daemon=True).start()
        return {"job_id": jid, "status": "queued"}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, auth=Depends(authenticated)):
        row = app.state.store.one("SELECT j.* FROM jobs j JOIN workspaces w ON w.id=j.workspace_id WHERE j.id=? AND w.user_id=?", (job_id, str(auth["user"]["id"])))
        if not row:
            raise ApiError(404, "not_found", "任务不存在")
        row["job_id"] = row.pop("id")
        for key in ("summary", "error"):
            row[key] = json.loads(row[key]) if row[key] else None
        return row

    @app.get("/api/workspaces/{workspace_id}/contents")
    def contents(workspace_id: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), status: str | None = None, auth=Depends(authenticated)):
        workspace(workspace_id, auth)
        rows = app.state.store.all("SELECT * FROM variants WHERE workspace_id=? ORDER BY content_id,variant_id", (workspace_id,))
        grouped = {}
        for row in rows:
            variant = json.loads(row["value"])
            if status is None or variant["source_status"] == status:
                grouped.setdefault(row["content_id"], []).append(variant)
        items = [{"content_id": cid, "variants": variants} for cid, variants in grouped.items()]
        return {"items": items[offset:offset + limit], "total": len(items), "limit": limit, "offset": offset}

    from .ip_profile import create_ip_router
    app.include_router(create_ip_router(app, authenticated, ApiError))
    from .benchmark import create_benchmark_router
    app.include_router(create_benchmark_router(app, authenticated, ApiError))
    from .browser_service import register_browser
    register_browser(app, authenticated, ApiError)
    from .community_runtime.leads import register_leads
    register_leads(app, authenticated, ApiError)
    from .article_service import register_articles
    register_articles(app, authenticated)
    from .discovery import create_discovery_router
    app.include_router(create_discovery_router(app, authenticated, ApiError))
    from .creator import create_creator_router
    app.include_router(create_creator_router(app, authenticated, ApiError))
    from .creation import create_creation_router
    app.include_router(create_creation_router(app, authenticated, ApiError))
    from .daily_topics import register_daily_topics
    register_daily_topics(app, authenticated, ApiError)
    from .topic_library import register_topic_library
    register_topic_library(app, authenticated, ApiError)
    from .media import create_media_router
    app.include_router(create_media_router(app, authenticated, ApiError))
    from .local_files import create_local_files_router
    app.include_router(create_local_files_router(app, authenticated, ApiError))
    from .material_catalog import create_material_catalog_router
    app.include_router(create_material_catalog_router(app, authenticated, ApiError))
    from .video_download import create_video_download_router
    app.include_router(create_video_download_router(app, authenticated, ApiError))
    from .video_import import create_video_import_router
    app.include_router(create_video_import_router(app, authenticated, ApiError))
    from .media_handoff import create_media_handoff_router
    app.include_router(create_media_handoff_router(app, authenticated, ApiError))
    from .media_preflight import create_media_preflight_router
    app.include_router(create_media_preflight_router(app, authenticated))

    from .remix import create_remix_router
    app.include_router(create_remix_router(app, authenticated, ApiError))

    from .workbuddy_setup import create_workbuddy_setup_router
    app.include_router(create_workbuddy_setup_router(app, authenticated, ApiError))
    from .agent_connections import create_agent_connections_router
    app.include_router(create_agent_connections_router(app, authenticated, ApiError))
    from .task_activity import create_task_activity_router
    app.include_router(create_task_activity_router(app, authenticated))

    from .updater import register_updates
    register_updates(app, authenticated, ApiError)

    from .local_agent import register_local_agents
    register_local_agents(app, authenticated, ApiError)

    from .video_copy import create_video_copy_router
    from .prompt_templates import create_prompt_template_router
    app.include_router(create_prompt_template_router(app, authenticated, ApiError))
    app.include_router(create_video_copy_router(app, authenticated, ApiError))
    from .learning import create_learning_router
    app.include_router(create_learning_router(app, authenticated, ApiError))
    from .copy_review import create_copy_review_router
    app.include_router(create_copy_review_router(app, authenticated, ApiError))
    from .production import create_production_router
    from .cloud_workbench import create_cloud_media_router
    app.include_router(create_cloud_media_router(app, authenticated, ApiError))
    from .cloud_speech_routes import create_cloud_speech_router
    app.include_router(create_cloud_speech_router(app, authenticated, ApiError))
    from .remix_generation import create_remix_generation_router
    from .remix_workflow import create_remix_workflow_router
    from .remix_replacement import create_remix_replacement_router
    app.include_router(create_remix_generation_router(app, authenticated, ApiError))
    app.include_router(create_remix_workflow_router(app, authenticated, ApiError))
    app.include_router(create_remix_replacement_router(app, authenticated, ApiError))
    from .replica import create_replica_router
    app.include_router(create_replica_router(app, authenticated, ApiError))
    from .viral_analysis import create_viral_router
    app.include_router(create_viral_router(app, authenticated, ApiError))
    from .avatar_scenes import create_avatar_scene_router
    app.include_router(create_avatar_scene_router(app, authenticated, ApiError))
    from .avatar_style_catalog import create_avatar_style_catalog_router
    app.include_router(create_avatar_style_catalog_router(app, authenticated, ApiError))
    app.include_router(create_production_router(app, authenticated, ApiError))
    from .production_effect_routes import create_production_effects_router
    from .production_edit_batches import create_production_edit_batches_router
    app.include_router(create_production_effects_router(app, authenticated, ApiError))
    from .edit_template_routes import create_template_library_router
    app.include_router(create_template_library_router(app, authenticated, ApiError))
    from .ai_policies import install as install_ai_policies
    install_ai_policies(app, authenticated, ApiError)
    app.include_router(create_production_edit_batches_router(app, authenticated, ApiError))
    from .production_presets import create_production_presets_router
    from .production_runs import create_production_runs_router
    app.include_router(create_production_presets_router(app, authenticated, ApiError))
    app.include_router(create_production_runs_router(app, authenticated, ApiError))
    from .workflow_execution_automation import create_workflow_automation_router
    app.include_router(create_workflow_automation_router(app, authenticated, ApiError))
    from .connector_workflow import create_connector_workflow_router
    app.include_router(create_connector_workflow_router(app, authenticated, ApiError))
    from .ai_edit import create_ai_edit_router
    app.include_router(create_ai_edit_router(app, authenticated, ApiError))
    from .ai_edit_effects import create_ai_edit_effects_router
    app.include_router(create_ai_edit_effects_router(app, authenticated, ApiError))
    from .edit_task_support import create_edit_task_support_router
    app.include_router(create_edit_task_support_router(app, authenticated, ApiError))
    from .diagnostics.routes import create_router as create_diagnostics_router
    app.include_router(create_diagnostics_router(app, authenticated, ApiError))
    from .ai_edit_publishing import create_ai_edit_publishing_router
    app.include_router(create_ai_edit_publishing_router(app, authenticated, ApiError))
    from .publish_preparation import create_publish_preparation_router
    app.include_router(create_publish_preparation_router(app, authenticated, ApiError))
    from .creation_writing import create_creation_writing_router
    app.include_router(create_creation_writing_router(app, authenticated, ApiError))
    from .ai_edit_advisor import create_ai_edit_advisor_router
    app.include_router(create_ai_edit_advisor_router(app, authenticated, ApiError))
    from .ai_edit_jobs import create_ai_edit_jobs_router
    app.include_router(create_ai_edit_jobs_router(app, authenticated, ApiError))
    from .legacy_edit_history import create_legacy_edit_history_router
    app.include_router(create_legacy_edit_history_router(app, authenticated, ApiError))
    from .ai_edit_setup_routes import create_ai_edit_setup_router
    app.include_router(create_ai_edit_setup_router(app, authenticated, ApiError, settings.data_dir,
                                                workdir_status=lambda: work_directory_status(None),
                                                preparation_lock=lambda: app.state.updater.lock))
    from .components import create_components_router
    app.include_router(create_components_router(app, authenticated, ApiError, settings.data_dir, session_lock))
    from .setup_routes import create_setup_router
    app.include_router(create_setup_router(app, authenticated, ApiError,
        directory=lambda: work_directory_status(None),
        confirm_directory=lambda: work_directory_welcome(None) if allow_workdir_changes else None))
    from .text_script import create_text_script_router
    app.include_router(create_text_script_router(authenticated))
    from .voice_management import create_voice_management_router
    app.include_router(create_voice_management_router(app, authenticated, ApiError))

    from .publishing import create_publishing_router
    app.include_router(create_publishing_router(app, authenticated, ApiError))
    from .manual_publishing_routes import register as register_manual_publishing
    register_manual_publishing(app, authenticated, ApiError)

    from .content_center_routes import create_content_center_router
    app.include_router(create_content_center_router(app, authenticated, ApiError))

    from .customer_service import create_customer_service_router
    app.include_router(create_customer_service_router(app, authenticated, ApiError, session_lock))
    from .customer_native import create_customer_native_router
    app.include_router(create_customer_native_router(app, authenticated, ApiError, session_lock))

    @app.get("/api/feature-updates/status")
    def feature_update_status():
        # Only public package identity/health; no session, policy text or file paths.
        return app.state.feature_updates.status()

    @app.post("/api/feature-updates/check")
    def feature_update_check(user=Depends(authenticated)):
        return app.state.feature_updates.request_check()

    @app.get("/_feature_content/{content_id}/{name:path}", include_in_schema=False)
    async def feature_content(content_id: str, name: str):
        import mimetypes
        raw = await asyncio.to_thread(app.state.feature_updates.asset, content_id, name)
        if raw is None:
            raise ApiError(404, "feature_asset_unavailable", "功能资源暂不可用，请重新打开页面")
        mime = "text/javascript" if Path(name).suffix in {".js", ".mjs"} else mimetypes.guess_type(name)[0] or "application/octet-stream"
        return Response(raw, media_type=mime, headers={"cache-control": "public, max-age=31536000, immutable"})

    if settings.static_dir and settings.static_dir.is_dir():
        app.mount("/", JavaScriptStaticFiles(directory=str(settings.static_dir), html=True,
                  features=app.state.feature_updates), name="frontend")
    return app
