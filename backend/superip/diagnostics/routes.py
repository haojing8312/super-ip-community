"""Local machine collection and explicitly authenticated member projections."""
from __future__ import annotations

import asyncio
import hashlib
import inspect
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field
from typing import Literal
from starlette.concurrency import run_in_threadpool

from .bundle import DiagnosticBundle
from .projection import choice, identifier, speech_job, STATUSES, timestamp
from .safe_io import read_json


class ExportFailure(BaseModel):
    http_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    code: str | None = Field(default=None, pattern=r'^[A-Za-z_][A-Za-z0-9_.-]{0,95}$')
    error_type: str | None = Field(default=None, pattern=r'^[A-Za-z_][A-Za-z0-9_.-]{0,95}$')


class BundleRequest(BaseModel):
    include_task_files: bool = Field(default=False, strict=True)
    browser_events: list[dict] = Field(default_factory=list, max_length=100)
    execution_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    account_unavailable: bool = Field(default=False, strict=True)
    focus_id: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{1,128}$')
    export_failure: ExportFailure | None = None


class CaptureRequest(BaseModel):
    module: Literal['service', 'speech', 'desktop', 'customer', 'updater']
    minutes: int = Field(default=30, ge=1, le=30, strict=True)
    native_dump: bool = Field(default=False, strict=True)


def create_router(app, authenticated, error):
    router = APIRouter(prefix="/api/support")
    root = app.state.settings.data_dir
    from .sessions import CaptureSession
    from .quota import QuotaUnavailable
    try:
        session = CaptureSession(root)
    except (QuotaUnavailable, OSError):
        session = None
    app.state.diagnostic_capture = session

    @router.get('/capture')
    def capture_status():
        return session.status() if session else {'active': False, 'unavailable': True}

    @router.get('/dumps')
    def sensitive_inventory():
        from .native_dump import inventory
        return {'items': inventory(root)}

    @router.post('/capture')
    async def capture_start(request: Request):
        # Reuse the streaming body bound, including for invalid requests.
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 4096:
                raise error(413, 'invalid_request', '诊断请求过大，请刷新后重试。')
        from pydantic import ValidationError
        try:
            value = CaptureRequest.model_validate_json(raw)
            if session is None:
                raise QuotaUnavailable('unavailable')
            result = await run_in_threadpool(session.start, value.module, value.minutes, value.native_dump)
            app.state.support_diagnostics.record('capture_started', component=value.module)
            return result
        except (ValidationError, ValueError):
            raise error(409, 'diagnostic_capture_conflict', '请先停止当前诊断，并选择有效的范围和时间。') from None
        except (QuotaUnavailable, OSError):
            raise error(503, 'diagnostic_capture_unavailable', '详细诊断暂时无法开启，请检查工作目录和磁盘空间。') from None

    @router.delete('/capture')
    def capture_stop():
        try:
            return session.stop() if session else {'active': False}
        except (QuotaUnavailable, OSError):
            raise error(503, 'diagnostic_capture_unavailable', '详细诊断状态未能保存，请退出工作台后重试。') from None

    def response(bundle, *, include_task_files=False):
        from .bundle import BundleError
        try:
            archive = bundle.archive()
        except BundleError as exc:
            if exc.code == 'missing_record':
                raise error(404, "diagnostic_record_missing", "这次问题的记录已不可用，请选择其他问题。") from None
            raise error(409, "diagnostic_export_unavailable", "故障资料正在导出或暂时不可用，请稍后重试。") from None
        if include_task_files:
            from .full_task_export import build_packet
            packet=build_packet(app,bundle,archive)
            if packet:
                path,partial=packet
                return FileResponse(path,media_type='application/zip',filename=f'diagnostics-{bundle.report_id[:12]}.zip',
                                    headers={'Cache-Control':'no-store','X-SuperIP-Diagnostics-Evidence':'incomplete' if partial else 'complete',
                                             'X-SuperIP-Task-Files':'1','X-SuperIP-Report-Id':bundle.report_id},
                                    background=BackgroundTask(path.unlink,missing_ok=True))
        return Response(archive, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="diagnostics-{bundle.report_id[:12]}.zip"',
            "Cache-Control": "no-store", "X-SuperIP-Diagnostics-Partial": str(bundle.partial).lower(),
            'X-SuperIP-Diagnostics-Evidence': bundle.coverage.get('status', 'unknown')})

    def preparation(auth, bundle):
        owner = str(auth["user"]["id"])
        value, _ = read_json(root, root / "setup" / (hashlib.sha256(owner.encode()).hexdigest() + ".json"))
        run = value.get("run") if value and isinstance(value.get("run"), dict) else {}
        items = run.get("items") if isinstance(run.get("items"), list) else []
        result = {"status": choice(run.get("status"), STATUSES),
                "items": [{"id": identifier(i.get("id")), "status": choice(i.get("status"), STATUSES),
                           "error_code": identifier(i.get("error_code")), "checked_at": timestamp(i.get("checked_at")),
                           "failure_stage": identifier(i.get("failure_stage")), "error_type": identifier(i.get("error_type"))}
                          for i in items[:40] if isinstance(i, dict)]}
        failure, _ = read_json(root, root / 'setup-checks' / hashlib.sha256(owner.encode()).hexdigest()[:24]
                              / 'render' / 'diagnostic-process-failure.json')
        if failure:
            from .error_details import process_failure_details
            result['render_failure'] = {**process_failure_details(failure), 'captured_at': timestamp(failure.get('captured_at'))}
        platform = getattr(app.state, 'source_platform_setup', None)
        if platform is not None:
            source_failure = bundle.attempt('source_platform', lambda: platform.diagnostics(owner), {'status':'unavailable'})
            if source_failure:
                result['source_platform_failure'] = source_failure
        browser = getattr(app.state, 'browser_service', None)
        if browser is not None:
            from .account import browser_history
            result['platform_browser'] = bundle.attempt('platform_browser', lambda: browser_history(app, owner), {'status':'unavailable'})
            bundle.sources.extend(result['platform_browser'].get('sources', []))
        installer = getattr(app.state, 'codebuddy_installer', None)
        if installer is not None and callable(getattr(installer, 'diagnostics', None)):
            result['workbuddy_runtime'] = bundle.attempt('workbuddy_state', installer.diagnostics, {'status':'unavailable'})
        return result

    @router.get("/problems")
    def problems():
        from .safe_io import safe_path
        from itertools import islice
        directory = root / "runtimes/ai-edit-alignment/diagnostic-runs"
        items = []
        if safe_path(root, directory) and directory.is_dir():
            try:
                import re
                for path in islice(directory.iterdir(), 128):
                    if not re.fullmatch(r"[a-f0-9]{32}\.json", path.name):
                        continue
                    from .quota import QuotaStore
                    if QuotaStore(root).speech_expired(path):
                        continue
                    record, _ = read_json(root, path, 16384)
                    if record and choice(record.get("status"), {"failed", "cancelled", "interrupted"}) != "unknown":
                        items.append({"kind": "machine", "execution_id": path.stem, "label": "语音组件准备",
                                      "status": record["status"], "at": timestamp(record.get("finished_at"))})
            except OSError:
                pass
        if items:
            return {"items": sorted(items, key=lambda i: i.get("at") or "", reverse=True)[:20]}
        job, _ = read_json(root, root / "runtimes/ai-edit-alignment/setup-job.json")
        item = speech_job(job) if job else None
        return {"items": ([{"kind": "machine", "label": "语音组件准备", "status": item["status"],
                            "at": item.get("finished_at", item.get("updated_at"))}] if item else [])}

    async def payload(request):
        from pydantic import ValidationError
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 64 * 1024:
                raise error(413, "diagnostic_request_too_large", "故障资料请求过大，请刷新页面后重试。")
        try:
            return BundleRequest.model_validate_json(raw or b'{}')
        except ValidationError:
            raise error(400, "invalid_request", "故障资料请求无效，请重新选择问题。") from None

    @router.post("/bundle")
    async def machine_bundle(request: Request):
        value = await payload(request)
        bundle = DiagnosticBundle(root, browser_events=value.browser_events, execution_id=value.execution_id,
                                  scope_note='account_unavailable' if value.account_unavailable else None)
        if value.export_failure:
            from .export_request import failure_note
            note = value.export_failure
            bundle.export_notes = [failure_note('browser_export_response', status=note.http_status,
                                               code=note.code, error_type=note.error_type)]
        return await run_in_threadpool(response, bundle)

    @router.post('/events')
    async def browser_events(request: Request):
        value = await payload(request)
        from .event_schema import browser_event
        accepted = 0
        for row in value.browser_events:
            projected = browser_event(row)
            if projected is None:
                continue
            event = projected.get('event')
            if event not in {'http_failure', 'connection_failure', 'javascript_error', 'unhandled_rejection', 'read_recovered'}:
                continue
            fields = {k: v for k, v in projected.items() if k != 'event'}
            app.state.support_diagnostics.record(event, component='frontend', severity='info' if event == 'read_recovered' else 'warning', **fields)
            accepted += 1
        return {'accepted': accepted}

    @router.post("/preparation/bundle")
    async def preparation_bundle(request: Request, auth=Depends(authenticated)):
        value = await payload(request)
        def collect():
            bundle = DiagnosticBundle(root, browser_events=value.browser_events, owner=str(auth['user']['id']))
            bundle.setup_report = bundle.attempt('preparation', lambda: preparation(auth, bundle), {'status': 'unavailable'})
            return response(bundle)
        return await run_in_threadpool(collect)

    @router.post('/account/bundle')
    async def account_bundle(request: Request, auth=Depends(authenticated)):
        value = await payload(request)
        def collect():
            from .account import recent_task_reports
            bundle = DiagnosticBundle(root, browser_events=value.browser_events, owner=str(auth['user']['id']))
            reports, selection = bundle.attempt('recent_tasks', lambda: recent_task_reports(app, str(auth['user']['id'])),
                                               ([], {'sources': [], 'status': 'unavailable'}))
            bundle.task_reports = reports
            bundle.setup_report = bundle.attempt('preparation', lambda: preparation(auth, bundle), {'status': 'unavailable'})
            bundle.sources.extend(selection.pop('sources'))
            # Selection metadata is part of collect, never a pre-populated files
            # dictionary that would accidentally bypass the collector.
            bundle.selection = selection
            return response(bundle)
        return await run_in_threadpool(collect)

    @router.post('/export')
    async def unified_export(request: Request):
        value = await payload(request)
        from .export_request import failure_note
        auth = None
        notes = []
        try:
            # Preserve the real authentication and Agent scope checks. A denied
            # account contributes no private data, but must not prevent a ZIP.
            kwargs = {'request': request} if 'request' in inspect.signature(authenticated).parameters else {}
            auth = await asyncio.wait_for(run_in_threadpool(authenticated, **kwargs), timeout=8)
        except Exception as exc:
            notes.append(failure_note('account_context', status=getattr(exc, 'status', None),
                                      code=getattr(exc, 'code', None), error_type=type(exc).__name__))

        def collect():
            owner = str(auth['user']['id']) if auth else None
            bundle = DiagnosticBundle(root, browser_events=value.browser_events, owner=owner,
                                      scope_note='account_context_unavailable' if auth is None else None)
            bundle.export_notes = notes
            if owner is not None:
                from .account import recent_task_reports, account_catalog
                reports, selection = bundle.attempt('recent_tasks', lambda: recent_task_reports(app, owner, focus_id=value.focus_id, limit=128),
                                                    ([], {'sources': [], 'status': 'unavailable'}))
                bundle.task_reports = reports
                bundle.selection = {k: v for k, v in selection.items() if k != 'sources'}
                bundle.sources.extend(selection.get('sources', []))
                bundle.task_catalog = bundle.attempt('account_catalog', lambda: account_catalog(app, owner), {'records': [], 'status': 'unavailable'})
                bundle.setup_report = bundle.attempt('preparation', lambda: preparation(auth, bundle), {'status': 'unavailable'})
            return response(bundle,include_task_files=value.include_task_files)
        return await run_in_threadpool(collect)

    @router.post("/tasks/{scope}/{task_id}/bundle")
    async def task_bundle(scope: str, task_id: str, request: Request, auth=Depends(authenticated)):
        from ..edit_task_support import owned_task, task_report
        value = await payload(request)
        def collect():
            job, task_root, directory = owned_task(app, error, scope, task_id, auth)
            bundle = DiagnosticBundle(root, browser_events=value.browser_events, owner=str(auth['user']['id']))
            bundle.task_report = bundle.attempt('task_evidence', lambda: task_report(job, task_root, directory, scope),
                {'task': {'id': job['id'], 'status': job.get('status')}, 'directory_available': directory.is_dir(), 'files': []})
            bundle.setup_report = bundle.attempt('preparation', lambda: preparation(auth, bundle), {'status': 'unavailable'})
            return response(bundle,include_task_files=value.include_task_files)
        return await run_in_threadpool(collect)

    return router
