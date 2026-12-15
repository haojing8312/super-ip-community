"""The GUI, CLI and MCP share these owned speech-consent operations."""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .media_runner import MediaFailure
from typing import Literal
import json


class TaskFeeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal['video', 'production', 'ai-edit']
    source_id: str = Field(min_length=1, max_length=160)
    request_id: str = Field(min_length=1, max_length=160)
    operations: list[Literal['speech_transcribe', 'speech_align']] = Field(min_length=1, max_length=2)
    expected_version: int | None = Field(default=None, ge=1)
    settlement: Literal['actual_usage'] | None = None


class Consent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quote_id: str = Field(min_length=1, max_length=160)
    accepted_points: str = Field(min_length=1, max_length=40)

    @field_validator("accepted_points")
    @classmethod
    def points(cls, value):
        from .cloud_media import _points, CloudMediaError
        try:
            return _points(value)
        except CloudMediaError:
            raise ValueError("积分数值不合法") from None


class SourceConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=160)
    request_id: str = Field(min_length=1, max_length=160)
    accepted_rate: str = Field(min_length=1, max_length=40)

    @field_validator("accepted_rate")
    @classmethod
    def rate(cls, value):
        return Consent.points(value)


def create_cloud_speech_router(app, authenticated, error):
    router = APIRouter(prefix="/api/speech")
    def service():
        value = getattr(app.state, "cloud_speech", None)
        if value is None:
            raise error(503, "speech_unavailable", "云语音尚未开放")
        return value
    def uid(auth): return str(auth["user"]["id"])
    def call(fn):
        try: return fn()
        except MediaFailure as exc: raise error(409, exc.code, exc.message) from None
    @router.post('/task-fees')
    def task_fee(body: TaskFeeInput, auth=Depends(authenticated)):
        from .task_speech_fees import prepare
        from .media import load_config
        user = uid(auth)
        if body.scope == 'video':
            source = app.state.video_downloads.get_source(user, body.source_id)
            path = (source or {}).get('managed_file_path')
        elif body.scope == 'production':
            row = app.state.store.one('SELECT value FROM production_jobs WHERE user_id=? AND id=?', (user, body.source_id))
            source = json.loads(row['value']) if row else {}
            path = source.get('_output_path') if source.get('status') == 'succeeded' else None
        else:
            from .ai_edit import get_ai_edit_service, AiEditFailure
            editor = get_ai_edit_service(app)
            try:
                source = editor._read(user, body.source_id)
                if body.expected_version is None:
                    raise error(422, 'version_required', '请重新读取当前剪辑版本')
                editor._expected(source, body.expected_version)
                path = editor._source_file(source)
            except AiEditFailure as exc:
                raise error(exc.status, exc.code, exc.message) from None
        if not path:
            raise error(404, 'not_found', '本次任务的原素材不存在或不属于当前账号')
        return {'fee': call(lambda: prepare(service(), user, body.scope, body.source_id, body.request_id,
                                           path, sorted(set(body.operations)), load_config(app.state.store, user),
                                           actual_usage=body.settlement == 'actual_usage'))}
    @router.post('/task-fees/{key}/accept')
    def accept_task_fee(key: str, body: Consent, request: Request, auth=Depends(authenticated)):
        from .task_speech_fees import accept
        if request.headers.get('x-superip-agent'):
            raise error(403, 'agent_scope_denied', '请由用户确认本次任务积分')
        if body.quote_id != key:
            raise error(409, 'speech_quote_changed', '本次任务报价已变化')
        return {'fee': call(lambda: accept(service(), uid(auth), key, body.accepted_points))}
    @router.get("/pricing")
    def price(auth=Depends(authenticated)):
        from .speech_source_consent import pricing
        return call(lambda: pricing(service(), uid(auth)))
    @router.post("/source-consents")
    def source_consent(body: SourceConsent, request: Request, auth=Depends(authenticated)):
        from .speech_source_consent import authorize
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户确认本次转写单价")
        source = app.state.video_downloads.get_source(uid(auth), body.source_id)
        if not source or not source.get("managed_file_path"):
            raise error(404, "not_found", "原视频不存在或不属于当前账号")
        return call(lambda: authorize(service(), uid(auth), source["managed_file_path"], body.request_id, body.accepted_rate))
    @router.get("/requests")
    def listing(auth=Depends(authenticated)):
        value = getattr(app.state, "cloud_speech", None)
        return {"items": value.requests(uid(auth)) if value else []}
    @router.post("/requests/{key}/confirm")
    def confirm(key: str, body: Consent, auth=Depends(authenticated)):
        return {"request": call(lambda: service().confirm(uid(auth), key, body.quote_id, body.accepted_points))}
    @router.post("/requests/{key}/cancel")
    def cancel(key: str, auth=Depends(authenticated)):
        return {"request": call(lambda: service().cancel(uid(auth), key))}
    @router.post("/requests/{key}/recover")
    def recover(key: str, body: Consent, auth=Depends(authenticated)):
        return {"request": call(lambda: service().recover(uid(auth), key, body.quote_id, body.accepted_points))}
    @router.get("/requests/{key}")
    def status(key: str, auth=Depends(authenticated)):
        return {"request": call(lambda: service().poll(uid(auth), key))}
    @router.post("/requests/{key}/refresh-quote")
    def refresh_quote(key: str, auth=Depends(authenticated)):
        return {"request": call(lambda: service().refresh_quote(uid(auth), key))}
    return router
