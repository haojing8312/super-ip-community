"""CLI and shared HTTP adapter. Tools never open the local database."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import quote

import httpx


class ToolError(Exception):
    def __init__(self, code: str, message: str, exit_code: int = 1):
        super().__init__(message)
        self.code, self.message, self.exit_code = code, message, exit_code

    def as_dict(self):
        return {"error": {"code": self.code, "message": self.message}}


def local_port() -> int:
    from .config import load_configuration_environment
    load_configuration_environment()
    try:
        from .tenant_binding import default_local_port
        port = int(os.environ.get("SUPERIP_LOCAL_PORT") or default_local_port())
        if not 1 <= port <= 65535:
            raise ValueError()
        return port
    except ValueError:
        raise ToolError("invalid_configuration", "SUPERIP_LOCAL_PORT 必须是 1–65535 的端口", 2) from None


class WorkbenchClient:
    mcp_media_start = False

    def browser_status(self):
        return self._get('/api/browser/status')

    def browser_read_start(self, **body):
        return self._request('POST','/api/browser/jobs',payload=body)

    def browser_job_get(self, job_id):
        return self._get('/api/browser/jobs/'+quote(job_id,safe=''))

    def browser_job_cancel(self, job_id):
        return self._request('POST','/api/browser/jobs/'+quote(job_id,safe='')+'/cancel',payload={})

    def browser_result_import(self, job_id):
        return self._request('POST','/api/browser/jobs/'+quote(job_id,safe='')+'/import',payload={})

    def daily_topics_context_get(self, batch_id):
        return self._get('/api/daily-topics/batches/'+quote(batch_id,safe=''))

    def daily_topics_prepare(self, batch_id):
        return self._request('POST','/api/daily-topics/batches/'+quote(batch_id,safe='')+'/prepare',payload={})

    def daily_topics_submit(self, batch_id, **body):
        return self._request('POST','/api/daily-topics/batches/'+quote(batch_id,safe='')+'/result',payload=body)

    def __init__(self, *, port: int | None = None, transport=None):
        self.port = port if port is not None else local_port()
        self.transport = transport

    def _request(self, method: str, path: str, params=None, payload=None, *, timeout: float | None = None,
                 headers: dict[str, str] | None = None):
        if method.upper() == 'POST':
            from .editing_retirement import require_supported, MESSAGE
            from .media_runner import MediaFailure
            if '/talkcraft-runs' in path:
                raise ToolError('editing_engine_retired', MESSAGE, 2)
            data = payload if isinstance(payload, dict) else {}
            options = data.get('options') if isinstance(data.get('options'), dict) else {}
            identifiers = data.get('effect_ids') or ([data['effect_id']] if data.get('effect_id') else [])
            editing = path == '/api/production/edit-batches' or '/effects/batches' in path or '/effects/jobs' in path
            try:
                if path == '/api/production/jobs' and data.get('kind') == 'edit':
                    require_supported(options.get('effect_id'), options.get('engine'))
                if editing:
                    for identifier in identifiers: require_supported(identifier)
            except MediaFailure as exc:
                raise ToolError(exc.code, exc.message, 2) from None
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{self.port}",
                              timeout=httpx.Timeout(20, read=timeout) if timeout is not None else 20,
                              trust_env=False, follow_redirects=False, transport=self.transport) as client:
                request_headers = dict(headers or {})
                if self.mcp_media_start:
                    request_headers["x-superip-media-intent"] = "start-task"
                agent_token = os.environ.get("SUPERIP_AGENT_TOKEN")
                if agent_token:
                    request_headers["x-superip-agent"] = agent_token
                response = client.request(method, path, params=params, json=payload,
                                          headers=request_headers or None)
        except httpx.HTTPError:
            raise ToolError("service_unavailable", "无法连接本地工作台，请先启动超级 IP 工作台 EXE", 3) from None
        if response.is_redirect:
            raise ToolError("invalid_service", "本地端口响应异常，请检查工作台服务", 3)
        try:
            value = response.json()
        except ValueError:
            raise ToolError("invalid_service", "本地端口未返回工作台 JSON 响应", 3) from None
        if response.is_error:
            error = value.get("error", {}) if isinstance(value, dict) else {}
            raise ToolError(error.get("code", "request_failed"), error.get("message", "工作台请求失败"),
                            4 if response.status_code in (401, 403) else 1)
        if not isinstance(value, dict):
            raise ToolError("invalid_service", "工作台响应格式异常", 3)
        return value

    def workbuddy_connection_verify(self, challenge: str, client_name: str):
        self.health()
        return self._request("POST", "/api/workbuddy-setup/verify", payload={"challenge": challenge, "client_name": client_name})

    def _get(self, path: str, params=None):
        return self._request("GET", path, params=params)

    def creation_list(self):
        self.health()
        return self._get("/api/creations")

    @staticmethod
    def _content_center_id(value):
        if not isinstance(value, str) or not value.strip():
            raise ToolError("invalid_request", "内容、发布记录或复盘编号不能为空", 2)
        return quote(value, safe="")

    def _content_center_write(self, path, model, payload, *, method="POST"):
        from pydantic import ValidationError
        try:
            body = model.model_validate(payload).model_dump(mode="json")
        except ValidationError:
            raise ToolError("invalid_request", "内容中心字段不合法，请检查时间、版本和数据来源", 2) from None
        self.health()
        return self._request(method, "/api/content-center" + path, payload=body, timeout=300)

    def content_center_list(self, limit=50, offset=0, q="", stage="", source=""):
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise ToolError("invalid_request", "分页 limit 须为 1–200，offset 须为非负整数", 2)
        if stage not in ("", "draft", "ready", "published", "archived") or source not in (
                "", "workbench", "imported", "ledger", "manual") or not isinstance(q, str):
            raise ToolError("invalid_request", "内容筛选条件不合法", 2)
        self.health()
        return self._get("/api/content-center/items", {"limit": limit, "offset": offset, "q": q, "stage": stage, "source": source})

    def content_center_get(self, content_id):
        identifier = self._content_center_id(content_id)
        self.health()
        return self._get("/api/content-center/items/" + identifier)

    def content_center_create(self, request_id, title, format="script", topic="", direction="", body="", tags=None):
        from .content_center_inputs import ContentCreateInput
        return self._content_center_write("/items", ContentCreateInput, {
            "request_id": request_id, "title": title, "format": format, "topic": topic,
            "direction": direction, "body": body, "tags": [] if tags is None else tags})

    def content_center_import(self, request_id, output_path, title="", body="", topic="", direction="",
                              tags=None, content_id=None, cover_path=None, portrait_cover_path=None, landscape_cover_path=None):
        from .content_center_inputs import LocalImportInput
        return self._content_center_write("/items/local-import", LocalImportInput, {
            "request_id": request_id, "output_path": output_path, "title": title, "body": body,
            "topic": topic, "direction": direction, "tags": [] if tags is None else tags,
            "content_id": content_id, "cover_path": cover_path,
            "portrait_cover_path": portrait_cover_path, "landscape_cover_path": landscape_cover_path})

    def content_center_prepare(self, output_path, platform="general", context="", portrait_ratio="3:4", landscape_ratio="16:9"):
        from .content_center_inputs import LocalPrepareVideoInput
        try:
            payload = LocalPrepareVideoInput.model_validate(dict(output_path=output_path, platform=platform,
                context=context, portrait_ratio=portrait_ratio, landscape_ratio=landscape_ratio)).model_dump()
        except ValueError as exc:
            raise ToolError("invalid_request", "视频路径、平台或封面比例无效", 2) from exc
        self.health()
        return self._request("POST", "/api/content-center/imports/local-prepare", payload=payload, timeout=1200)

    def content_publication_add(self, content_id, request_id, platform, account_name, work_url, published_at,
                                title="", body="", tags=None, media_job_id=None):
        from .content_center_inputs import PublicationInput
        return self._content_center_write("/items/" + self._content_center_id(content_id) + "/publications", PublicationInput, {
            "request_id": request_id, "platform": platform, "account_name": account_name, "work_url": work_url,
            "published_at": published_at, "title": title, "body": body, "tags": [] if tags is None else tags,
            "media_job_id": media_job_id})

    def content_metrics_add(self, publication_id, request_id, observed_at, metrics, source="manual", source_note=""):
        from .content_center_inputs import MetricsInput
        return self._content_center_write("/publications/" + self._content_center_id(publication_id) + "/metrics", MetricsInput, {
            "request_id": request_id, "observed_at": observed_at, "metrics": metrics,
            "source": source, "source_note": source_note})

    def content_comment_add(self, publication_id, request_id, author, text, observed_at, source_note=""):
        from .content_center_inputs import CommentInput
        return self._content_center_write("/publications/" + self._content_center_id(publication_id) + "/comments", CommentInput, {
            "request_id": request_id, "author": author, "text": text, "observed_at": observed_at, "source_note": source_note})

    def content_review_list(self):
        self.health()
        return self._get("/api/content-center/reviews")

    def content_review_get(self, review_id):
        identifier = self._content_center_id(review_id)
        self.health()
        return self._get("/api/content-center/reviews/" + identifier)

    def content_review_create(self, request_id, period, start, end):
        from .content_center_inputs import ReviewInput
        return self._content_center_write("/reviews", ReviewInput, {
            "request_id": request_id, "period": period, "start": start, "end": end})

    def content_review_apply(self, review_id, request_id, suggestion_id, title, brief=""):
        from .content_center_inputs import ReviewActionInput
        return self._content_center_write("/reviews/" + self._content_center_id(review_id) + "/actions", ReviewActionInput, {
            "request_id": request_id, "suggestion_id": suggestion_id, "title": title, "brief": brief})

    def creation_get(self, creation_id: str):
        if not isinstance(creation_id, str) or not creation_id.strip():
            raise ToolError("invalid_request", "创作 ID 不能为空", 2)
        self.health()
        return self._get(f"/api/creations/{quote(creation_id, safe='')}")

    def _creation_write(self, creation_id, action, model, payload):
        from pydantic import ValidationError
        if not isinstance(creation_id, str) or not creation_id.strip():
            raise ToolError("invalid_request", "创作 ID 不能为空", 2)
        try:
            body = model.model_validate(payload).model_dump()
        except ValidationError:
            raise ToolError("invalid_request", "创作字段不合法，请检查版本、正文、来源和字段类型", 2) from None
        self.health()
        return self._request("POST", f"/api/creations/{quote(creation_id, safe='')}/{action}", payload=body)

    def creation_topics_submit(self, creation_id: str, request_id: str, expected_version: int, topics: list[dict]):
        from .creation import TopicsInput
        return self._creation_write(creation_id, "topics", TopicsInput,
            {"request_id": request_id, "expected_version": expected_version, "topics": topics})

    def creation_material_add(self, creation_id: str, request_id: str, expected_version: int,
                              title: str, text: str, url: str = ""):
        from .creation import MaterialInput
        return self._creation_write(creation_id, "materials", MaterialInput,
            {"request_id": request_id, "expected_version": expected_version, "title": title, "text": text, "url": url})

    def creation_draft_submit(self, creation_id: str, request_id: str, expected_version: int,
                              title: str, body: str, notes: str = "", source_refs: list[str] | None = None):
        from .creation import DraftInput
        return self._creation_write(creation_id, "drafts", DraftInput,
            {"request_id": request_id, "expected_version": expected_version, "title": title, "body": body,
             "notes": notes, "source_refs": [] if source_refs is None else source_refs})

    def creator_interview_get(self, interview_id: str | None = None):
        if interview_id is not None and (not isinstance(interview_id, str) or not interview_id.strip()):
            raise ToolError("invalid_request", "访谈 ID 无效", 2)
        self.health()
        return self._get("/api/creator/interview", {"interview_id": interview_id} if interview_id else None)

    def _creator_write(self, method, path, model, payload, *, timeout=None, exclude_none=False):
        from pydantic import ValidationError
        try:
            body = model.model_validate(payload).model_dump(exclude_none=exclude_none)
        except ValidationError:
            raise ToolError("invalid_request", "进度或计划字段不合法，请检查版本、状态和字段类型", 2) from None
        self.health()
        return self._request(method, path, payload=body, **({"timeout": timeout} if timeout is not None else {}))

    def creator_interview_start(self, request_id: str):
        from .creator import InterviewStartInput
        return self._creator_write("POST", "/api/creator/interview/start", InterviewStartInput, {"request_id": request_id})

    def creator_interview_checkpoint(self, interview_id: str, expected_version: int, status: str,
                                     summary: str, facts: list[str], suggestions: list[str], unknowns: list[str],
                                     next_question: str, linked_draft_id: str | None = None):
        from .creator import InterviewCheckpointInput
        if not isinstance(interview_id, str) or not interview_id.strip():
            raise ToolError("invalid_request", "访谈 ID 无效", 2)
        return self._creator_write("PUT", f"/api/creator/interview/{quote(interview_id, safe='')}", InterviewCheckpointInput,
            {"expected_version": expected_version, "status": status, "summary": summary, "facts": facts,
             "suggestions": suggestions, "unknowns": unknowns, "next_question": next_question, "linked_draft_id": linked_draft_id})

    def creator_plan_get(self):
        self.health()
        return self._get("/api/creator/plan")

    def creator_plan_draft_submit(self, request_id: str, base_version: int, profile_version: int, fields: dict):
        from .creator import PlanDraftInput
        return self._creator_write("POST", "/api/creator/plan/drafts", PlanDraftInput,
            {"request_id": request_id, "base_version": base_version, "profile_version": profile_version, "fields": fields})

    def creator_context_get(self, task: str, workspace_id: str | None = None, report_ids: list[str] | None = None):
        if task not in ("interview", "planning", "topic", "writing", "benchmark", "review"):
            raise ToolError("invalid_request", "不支持的任务类型", 2)
        if workspace_id is not None and (not isinstance(workspace_id, str) or not workspace_id.strip()):
            raise ToolError("invalid_request", "工作区 ID 无效", 2)
        if report_ids is not None and (not isinstance(report_ids, list) or len(report_ids) > 5
            or any(not isinstance(v, str) or not v.strip() or ',' in v for v in report_ids)):
            raise ToolError("invalid_request", "最多选择5份有效报告", 2)
        params = {"task": task}
        if workspace_id:
            params["workspace_id"] = workspace_id
        if report_ids:
            params["report_ids"] = ','.join(report_ids)
        self.health()
        return self._get("/api/creator/context", params)

    def ip_profile_get(self):
        self.health()
        return self._get("/api/ip/profile")

    def ip_working_get(self):
        self.health()
        return self._get("/api/ip/working")

    def media_context_get(self, creation_id: str | None = None, revision: int | None = None):
        if (creation_id is None) != (revision is None):
            raise ToolError("invalid_request", "稿件与确认版本须同时提供", 2)
        self.health()
        return self._get("/api/media/context", params={"creation_id": creation_id, "revision": revision} if creation_id is not None else None)

    def media_jobs_list(self):
        self.health()
        return self._get("/api/media/jobs")

    def publishing_history(self, limit: int = 50, offset: int = 0):
        """Read the current user's local publishing history; never submit content."""
        if not isinstance(limit, int) or not 1 <= limit <= 100 or not isinstance(offset, int) or offset < 0:
            raise ToolError("invalid_request", "发布历史分页参数无效", 2)
        self.health()
        return self._get("/api/publishing/batches", {"limit": limit, "offset": offset})

    def publishing_catalog(self):
        """Read actual locally authorized creator accounts; never publish."""
        self.health()
        return self._get("/api/publishing/browser/catalog")

    def manual_publishing_accounts(self):
        return self._get('/api/manual-publishing/accounts')

    def manual_publishing_plans(self):
        return self._get('/api/manual-publishing/plans')

    def manual_publishing_get(self, plan_id: str):
        return self._get('/api/manual-publishing/plans/'+quote(plan_id, safe=''))

    def manual_publishing_create(self, payload: dict):
        from .manual_publishing_models import ManualPlanInput
        body = ManualPlanInput.model_validate(payload)
        return self._request('POST', '/api/manual-publishing/plans', payload=body.wire_payload(), timeout=180)

    def manual_publishing_confirm(self, plan_id: str, target_id: str, payload: dict):
        from .manual_publishing_models import ManualAction
        body = ManualAction.model_validate(payload)
        return self._request('POST', '/api/manual-publishing/plans/'+quote(plan_id,safe='')+'/targets/'+quote(target_id,safe='')+'/confirm', payload=body.model_dump(exclude={'organized_copy','empty_title_fields'}))

    def publishing_login(self, platform: str):
        if platform not in {"douyin", "xhs", "bilibili", "wxSph"}:
            raise ToolError("invalid_request", "不支持的发布平台", 2)
        self.health()
        return self._request("POST", "/api/publishing/browser/logins", payload={"platform": platform})

    def publishing_login_status(self, login_id: str):
        self.health()
        return self._get(f"/api/publishing/browser/logins/{quote(login_id, safe='')}")

    def publishing_batch_get(self, batch_id: str):
        if not isinstance(batch_id, str) or not batch_id.strip():
            raise ToolError("invalid_request", "发布批次 ID 不能为空", 2)
        self.health()
        return self._get(f"/api/publishing/batches/{quote(batch_id, safe='')}")

    def ai_edit_projects_list(self):
        self.health()
        return self._get("/api/ai-edit/projects")

    def ai_edit_project_get(self, project_id: str):
        self.health()
        return self._get(f"/api/ai-edit/projects/{quote(project_id, safe='')}")

    def ai_edit_alignment_readiness(self, project_id: str):
        self.health()
        return self._get(f"/api/ai-edit/projects/{quote(project_id, safe='')}/alignment/readiness")

    def components_status(self):
        self.health()
        return self._request("GET", "/api/components/status", timeout=120)

    def setup_status(self):
        self.health()
        return self._request("GET", "/api/setup/status")

    def setup_plan(self, scope="recommended"):
        self.health()
        return self._request("POST", "/api/setup/plan", payload={"scope": scope}, timeout=120)

    def setup_start(self, request_id, plan_id, scope="recommended", install=False, model_test=False):
        self.health()
        return self._request("POST", "/api/setup/runs", payload={"request_id": request_id, "plan_id": plan_id,
            "scope": scope, "install": install, "model_test": model_test}, timeout=120)

    def setup_cancel(self, run_id):
        self.health()
        return self._request("POST", f"/api/setup/runs/{quote(run_id, safe='')}/cancel", payload={})

    def setup_diagnostics(self):
        self.health()
        return self._request("GET", "/api/setup/diagnostics")

    def components_check(self):
        self.health()
        return self._request("POST", "/api/components/check", payload={}, timeout=120)

    def component_prepare(self, component_id: str):
        self.health()
        return self._request("POST", f"/api/components/{quote(component_id, safe='')}/prepare", payload={}, timeout=120)

    def component_cancel(self, component_id: str):
        return self._request("POST", f"/api/components/{quote(component_id, safe='')}/cancel", payload={}, timeout=30)

    def ai_edit_effects_context(self, project_id: str):
        self.health()
        return self._get(f"/api/ai-edit/projects/{quote(project_id, safe='')}/effects/context")

    def ai_edit_effect_batches_list(self, project_id: str):
        self.health()
        return self._get(f"/api/ai-edit/projects/{quote(project_id, safe='')}/effects/batches")

    def ai_edit_effect_batch_get(self, batch_id: str):
        self.health()
        return self._get(f"/api/ai-edit/effect-batches/{quote(batch_id, safe='')}")

    def ai_edit_effect_batch_cancel(self, batch_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/effect-batches/{quote(batch_id, safe='')}/cancel", payload={})

    def ai_edit_effect_batch_create(self, project_id: str, request_id: str, expected_version: int,
                                    effect_ids: list[str], instruction: str = ""):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/effects/batches",
            payload={"request_id": request_id, "expected_version": expected_version,
                     "effect_ids": effect_ids, "instruction": instruction}, timeout=180)

    def ai_edit_effect_job_get(self, job_id: str):
        self.health()
        return self._get(f"/api/ai-edit/effect-jobs/{quote(job_id, safe='')}")

    def ai_edit_effect_job_cancel(self, job_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/effect-jobs/{quote(job_id, safe='')}/cancel", payload={})

    def ai_edit_effect_job_resume(self, job_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/effect-jobs/{quote(job_id, safe='')}/resume", payload={})

    def ai_edit_effect_job_create(self, project_id: str, request_id: str, expected_version: int,
                                  effect_id: str, instruction: str = "", effect_revision: str | None = None,
                                  reference_edit_job_id: str | None = None, target_time_range: dict | None = None):
        self.health()
        payload = {"request_id": request_id, "expected_version": expected_version,
                   "effect_id": effect_id, "instruction": instruction}
        if effect_revision is not None:
            payload["effect_revision"] = effect_revision
        if reference_edit_job_id is not None:
            payload["reference_edit_job_id"] = reference_edit_job_id
        if target_time_range is not None:
            payload["target_time_range"] = target_time_range
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/effects/jobs",
                             payload=payload, timeout=180)

    def ai_edit_effect_select(self, project_id: str, request_id: str, expected_version: int, job_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/effects/select",
            payload={"request_id": request_id, "expected_version": expected_version, "job_id": job_id})

    def ai_edit_alignment_setup_status(self, capability: str = "alignment"):
        self.health()
        query = "" if capability == "alignment" else f"?capability={quote(capability, safe='')}"
        return self._get("/api/ai-edit/alignment-setup" + query)


    def ai_edit_alignment_setup_get(self, run_id: str):
        self.health()
        return self._get(f"/api/ai-edit/alignment-setup/{quote(run_id, safe='')}")


    def ai_edit_alignment_start(self, project_id: str, request_id: str, expected_version: int):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/alignment",
                             payload={"request_id": request_id, "expected_version": expected_version}, timeout=60)

    def ai_edit_alignment_get(self, project_id: str, job_id: str):
        self.health()
        return self._get(f"/api/ai-edit/projects/{quote(project_id, safe='')}/alignment/jobs/{quote(job_id, safe='')}")

    def ai_edit_alignment_cancel(self, project_id: str, job_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/alignment/jobs/{quote(job_id, safe='')}/cancel",
                             payload={})

    def ai_edit_breaths_analyze(self, project_id: str, expected_version: int):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/breaths/analyze",
                             payload={"expected_version": expected_version}, timeout=120)

    def ai_edit_breaths_apply(self, project_id: str, request_id: str, expected_version: int,
                              candidate_ids: list[str]):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/breaths/apply",
                             payload={"request_id": request_id, "expected_version": expected_version,
                                      "candidate_ids": candidate_ids}, timeout=120)

    def ai_edit_breaths_auto_start(self, project_id: str, request_id: str, expected_version: int):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/breaths/auto-apply/jobs",
                             payload={"request_id": request_id, "expected_version": expected_version}, timeout=60)

    def ai_edit_breaths_auto_get(self, project_id: str, job_id: str):
        self.health()
        return self._get(f"/api/ai-edit/projects/{quote(project_id, safe='')}/breaths/auto-apply/jobs/{quote(job_id, safe='')}")

    def ai_edit_breaths_auto_cancel(self, project_id: str, job_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/breaths/auto-apply/jobs/{quote(job_id, safe='')}/cancel",
                             payload={})

    def ai_edit_tokens_remove(self, project_id: str, request_id: str, expected_version: int,
                              alignment_id: str, token_ids: list[str]):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/tokens/remove",
                             payload={"request_id": request_id, "expected_version": expected_version,
                                      "alignment_id": alignment_id, "token_ids": token_ids}, timeout=120)

    def ai_edit_talkcraft_start(self, project_id: str, request_id: str, expected_version: int,
                                provider: str | None = None):
        self.health()
        payload = {"request_id": request_id, "expected_version": expected_version}
        if provider:
            payload["provider"] = provider
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/talkcraft-runs",
                             payload=payload, timeout=120)

    def ai_edit_talkcraft_runs(self, project_id: str, limit: int = 20):
        self.health()
        return self._get(f"/api/ai-edit/projects/{quote(project_id, safe='')}/talkcraft-runs", {"limit": limit})

    def ai_edit_talkcraft_get(self, run_id: str):
        self.health()
        return self._get(f"/api/ai-edit/talkcraft-runs/{quote(run_id, safe='')}")

    def ai_edit_talkcraft_events(self, run_id: str, after: int = 0, limit: int = 100):
        self.health()
        return self._get(f"/api/ai-edit/talkcraft-runs/{quote(run_id, safe='')}/events",
                         {"after": after, "limit": limit})

    def ai_edit_talkcraft_artifacts(self, run_id: str):
        self.health()
        return self._get(f"/api/ai-edit/talkcraft-runs/{quote(run_id, safe='')}/artifacts")

    def ai_edit_talkcraft_cancel(self, run_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/talkcraft-runs/{quote(run_id, safe='')}/cancel",
                             payload={})

    def ai_edit_talkcraft_retry(self, run_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/talkcraft-runs/{quote(run_id, safe='')}/retry",
                             payload={})

    def ai_edit_publish_packs(self, project_id: str):
        self.health()
        return self._get(f"/api/ai-edit/projects/{quote(project_id, safe='')}/publish-packs")

    def ai_edit_publish_generate(self, project_id: str, request_id: str, platform: str):
        from .ai_edit_publishing import GenerateInput
        return self._creator_write("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/publish-packs/generate",
                                   GenerateInput, {"request_id": request_id, "platform": platform}, timeout=210)

    def ai_edit_publish_save(self, project_id: str, platform: str, expected_version: int,
                             title: str, description: str = "", tags: list[str] | None = None,
                             cover_lines: list[str] | None = None):
        from .ai_edit_publishing import MaterialInput
        return self._creator_write("PUT", f"/api/ai-edit/projects/{quote(project_id, safe='')}/publish-packs/{quote(platform, safe='')}",
                                   MaterialInput, {"platform": platform, "expected_version": expected_version,
                                                   "title": title, "description": description,
                                                   "tags": tags or [], "cover_lines": cover_lines or []})

    def ai_edit_cover_generate(self, project_id: str, platform: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/publish-packs/{quote(platform, safe='')}/cover",
                             payload={}, timeout=330)

    def ai_edit_project_create(self, request_id: str, source_id: str):
        from .ai_edit import CreateProject
        return self._creator_write("POST", "/api/ai-edit/projects", CreateProject,
                                   {"request_id": request_id, "source_id": source_id}, timeout=120)

    def ai_edit_project_from_media(self, request_id: str, media_job_id: str):
        from .ai_edit import CreateFromMedia
        return self._creator_write("POST", "/api/ai-edit/projects/from-media", CreateFromMedia,
                                   {"request_id": request_id, "media_job_id": media_job_id}, timeout=180)

    def ai_edit_transcription_create(self, project_id: str, request_id: str, expected_version: int):
        from .ai_edit import VersionAction
        return self._creator_write("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/transcriptions",
                                   VersionAction, {"request_id": request_id,
                                                   "expected_version": expected_version}, timeout=120)

    def ai_edit_transcription_get(self, project_id: str, job_id: str):
        self.health()
        return self._get(f"/api/ai-edit/projects/{quote(project_id, safe='')}/transcriptions/{quote(job_id, safe='')}")

    def ai_edit_transcript_update(self, project_id: str, request_id: str,
                                  expected_version: int, segments: list[dict]):
        from .ai_edit import TranscriptEdit
        return self._creator_write("PUT", f"/api/ai-edit/projects/{quote(project_id, safe='')}/transcript",
                                   TranscriptEdit, {"request_id": request_id,
                                                    "expected_version": expected_version,
                                                    "segments": segments}, timeout=120)

    def ai_edit_suggestions(self, project_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/suggestions",
                             payload={}, timeout=5500)

    def ai_edit_model_suggestions(self, project_id: str, request_id: str):
        from .ai_edit_advisor import AnalyzeInput
        return self._creator_write("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/model-suggestions",
                                   AnalyzeInput, {"request_id": request_id}, timeout=210)

    def ai_edit_cut(self, project_id: str, request_id: str, expected_version: int, remove: list[dict]):
        from .ai_edit import SaveVersion
        return self._creator_write("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/versions",
                                   SaveVersion, {"request_id": request_id, "expected_version": expected_version,
                                                 "remove": remove}, timeout=120)

    def ai_edit_undo(self, project_id: str, request_id: str, expected_version: int):
        from .ai_edit import VersionAction
        return self._creator_write("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/undo",
                                   VersionAction, {"request_id": request_id,
                                                   "expected_version": expected_version}, timeout=120)

    def ai_edit_job_get(self, job_id: str):
        self.health()
        return self._get(f"/api/ai-edit/jobs/{quote(job_id, safe='')}")

    def ai_edit_job_cancel(self, job_id: str):
        self.health()
        return self._request("POST", f"/api/ai-edit/jobs/{quote(job_id, safe='')}/cancel",
                             payload={}, timeout=60)

    def ai_edit_job_create(self, project_id: str, request_id: str, expected_version: int,
                           kind: str, template: str = "clean", style: dict | None = None):
        if kind not in ("render", "package") or not isinstance(expected_version, int) or expected_version < 1:
            raise ToolError("invalid_request", "剪辑任务类型或版本无效", 2)
        self.health()
        payload = {"request_id": request_id, "expected_version": expected_version, "kind": kind}
        if kind == "package":
            payload.update(template=template, style=style or {})
        return self._request("POST", f"/api/ai-edit/projects/{quote(project_id, safe='')}/jobs",
                             payload=payload, timeout=60)

    def ai_edit_render(self, project_id: str, request_id: str, expected_version: int):
        return self.ai_edit_job_create(project_id, request_id, expected_version, "render")

    def ai_edit_package(self, project_id: str, request_id: str, expected_version: int,
                        template: str = "clean", style: dict | None = None):
        return self.ai_edit_job_create(project_id, request_id, expected_version,
                                       "package", template, style)

    def media_result_import(self, request_id: str, title: str, output_path: str, script: str = "",
                            source_skill: str = "external-video", avatar_id: str | None = None,
                            voice_id: str | None = None, creation_id: str | None = None,
                            revision: int | None = None, parent_job_id: str | None = None,
                            handoff_id: str | None = None):
        from .media import MediaResultInput
        return self._creator_write("POST", "/api/media/results", MediaResultInput,
            {"request_id": request_id, "title": title, "output_path": output_path, "script": script,
             "source_skill": source_skill, "avatar_id": avatar_id, "voice_id": voice_id,
             "creation_id": creation_id, "revision": revision, "parent_job_id": parent_job_id,
             "handoff_id": handoff_id}, timeout=330)

    def media_handoffs_list(self):
        self.health()
        return self._get("/api/media/handoffs")

    def media_handoff_create(self, request_id: str, title: str, instruction: str, script: str = "",
                             avatar_id: str | None = None, voice_id: str | None = None,
                             creation_id: str | None = None, revision: int | None = None,
                             parent_job_id: str | None = None):
        from .media_handoff import HandoffCreateInput
        return self._creator_write("POST", "/api/media/handoffs", HandoffCreateInput,
            {"request_id": request_id, "title": title, "instruction": instruction, "script": script,
             "avatar_id": avatar_id, "voice_id": voice_id, "creation_id": creation_id,
             "revision": revision, "parent_job_id": parent_job_id})

    def media_handoff_get(self, handoff_id: str):
        if not isinstance(handoff_id, str) or not handoff_id.strip():
            raise ToolError("invalid_request", "交接单 ID 无效", 2)
        self.health()
        return self._get(f"/api/media/handoffs/{quote(handoff_id, safe='')}")

    def media_handoff_update(self, handoff_id: str, expected_version: int, status: str,
                             stage: str, error: str | None = None):
        from .media_handoff import HandoffUpdateInput
        return self._creator_write("POST", f"/api/media/handoffs/{quote(handoff_id, safe='')}/status",
            HandoffUpdateInput, {"expected_version": expected_version, "status": status,
                                 "stage": stage, "error": error})

    def media_preflight(self):
        self.health()
        return self._request("POST", "/api/media/preflight")

    def media_assets_get(self):
        self.health()
        return self._get("/api/media/assets")

    def video_download_create(self, request_id: str, source_input: str):
        self.health()
        return self._request("POST", "/api/media/video-downloads",
                             payload={"request_id": request_id, "source_input": source_input})

    def video_download_list(self):
        self.health()
        return self._get("/api/media/video-downloads")

    def video_download_get(self, job_id: str):
        self.health()
        return self._get(f"/api/media/video-downloads/{quote(job_id, safe='')}")

    def video_download_cancel(self, job_id: str):
        self.health()
        return self._request("POST", f"/api/media/video-downloads/{quote(job_id, safe='')}/cancel", payload={})

    def video_download_retry(self, job_id: str, request_id: str):
        self.health()
        return self._request("POST", f"/api/media/video-downloads/{quote(job_id, safe='')}/retry",
                             payload={"request_id": request_id})

    def video_source_get(self, source_id: str):
        self.health()
        return self._get(f"/api/media/video-sources/{quote(source_id, safe='')}")

    def video_source_import(self, request_id: str, file_path: str):
        self.health()
        if self._get("/api/session").get("status") != "authenticated":
            raise ToolError("login_required", "请先在工作台登录", 4)
        source = Path(file_path).expanduser()
        if source.suffix.lower() not in {".mp4", ".mov", ".webm", ".mp3", ".wav", ".m4a", ".flac"}:
            raise ToolError("unsupported_media", "请选择支持的本地音频或视频文件", 2)
        try:
            size = source.stat().st_size
            if not source.is_file() or not 0 < size <= 500 * 1024 * 1024:
                raise ToolError("invalid_media", "文件为空、不是普通文件或超过 500 MB", 2)
            headers = {"Content-Type": "application/octet-stream", "Content-Length": str(size)}
            token = os.environ.get("SUPERIP_AGENT_TOKEN")
            if token:
                headers["x-superip-agent"] = token
            with source.open("rb") as stream, httpx.Client(base_url=f"http://127.0.0.1:{self.port}",
                    timeout=httpx.Timeout(20, read=120, write=120), trust_env=False,
                    follow_redirects=False, transport=self.transport) as client:
                response = client.post("/api/media/video-imports", params={"request_id": request_id,
                    "filename": source.name}, headers=headers, content=stream)
        except OSError:
            raise ToolError("file_unavailable", "无法读取指定音视频文件", 2) from None
        except httpx.HTTPError:
            raise ToolError("service_unavailable", "文件导入连接中断，请在工作台核对任务状态后重试", 3) from None
        if response.is_redirect:
            raise ToolError("invalid_service", "本地工作台响应异常", 3)
        try:
            value = response.json()
        except ValueError:
            raise ToolError("invalid_service", "工作台未返回有效 JSON", 3) from None
        if response.is_error:
            error = value.get("error", {}) if isinstance(value, dict) else {}
            raise ToolError(error.get("code", "import_failed"), error.get("message", "文件导入失败"),
                            4 if response.status_code in (401, 403) else 1)
        if not isinstance(value, dict):
            raise ToolError("invalid_service", "工作台响应格式异常", 3)
        return value

    def video_source_text_create(self, source_id: str, request_id: str, text: str,
                                 base_text_id: str | None = None):
        """Append a correction; selection of a project's source version is separate."""
        self.health()
        return self._request("POST", f"/api/media/video-sources/{quote(source_id, safe='')}/texts",
                             payload={"request_id": request_id, "text": text,
                                      "base_text_id": base_text_id})

    def video_source_file_delete(self, source_id: str, *, confirm: bool = False):
        if not confirm:
            raise ToolError("confirmation_required", "删除本机下载文件需要 --confirm", 2)
        self.health()
        return self._request("DELETE", f"/api/media/video-sources/{quote(source_id, safe='')}/file")

    def video_asr_status(self):
        self.health()
        return self._get("/api/media/video-asr/status")

    def video_transcription_create(self, source_id: str, request_id: str):
        self.health()
        return self._request("POST", f"/api/media/video-sources/{quote(source_id, safe='')}/transcriptions",
                             payload={"request_id": request_id})

    def video_transcription_get(self, source_id: str, job_id: str):
        self.health()
        return self._get(f"/api/media/video-sources/{quote(source_id, safe='')}/transcriptions/{quote(job_id, safe='')}")

    def video_transcription_cancel(self, source_id: str, job_id: str):
        self.health()
        return self._request("POST", f"/api/media/video-sources/{quote(source_id, safe='')}/transcriptions/{quote(job_id, safe='')}/cancel",
                             payload={})

    def learning_templates(self):
        self.health()
        return self._get("/api/learning/templates")

    def prompt_templates_list(self, category: str | None = None):
        self.health()
        return self._get("/api/prompt-templates", params={"category": category} if category else None)

    def prompt_template_write(self, action: str, payload: dict):
        self.health()
        body = dict(payload)
        identifier = body.pop("template_id", None)
        if action == "create":
            return self._request("POST", "/api/prompt-templates", payload=body)
        if action not in ("update", "archive") or not isinstance(identifier, str) or not identifier:
            raise ToolError("invalid_request", "提示词操作需有效动作和template_id", 2)
        return self._request("PUT" if action == "update" else "POST",
            "/api/prompt-templates/" + quote(identifier, safe="") + ("/archive" if action == "archive" else ""), payload=body)

    def copy_review_list(self, project_id: str | None = None):
        self.health()
        return self._get("/api/copy-reviews", params={"project_id": project_id} if project_id else None)

    def copy_review_get(self, review_id: str):
        self.health()
        return self._get("/api/copy-reviews/" + quote(review_id, safe=""))

    def copy_review_create(self, **payload):
        self.health()
        return self._request("POST", "/api/copy-reviews", payload=payload)

    def copy_review_cancel(self, review_id: str):
        self.health()
        return self._request("POST", "/api/copy-reviews/" + quote(review_id, safe="") + "/cancel", payload={})

    def copy_review_adopt(self, review_id: str, request_id: str, expected_version: int):
        self.health()
        return self._request("POST", "/api/copy-reviews/" + quote(review_id, safe="") + "/adopt",
            payload={"request_id": request_id, "expected_version": expected_version})

    def copy_review_context_get(self, review_id: str):
        self.health()
        return self._get("/api/copy-reviews/" + quote(review_id, safe="") + "/context")

    def copy_review_result_submit(self, review_id: str, expected_version: int, result: dict):
        self.health()
        return self._request("POST", "/api/copy-reviews/" + quote(review_id, safe="") + "/result",
                             payload={"expected_version": expected_version, "result": result})

    def production_workspace_get(self, project_id: str):
        self.health()
        return self._get("/api/production/context", {"project_id": project_id})

    def connector_defaults_get(self):
        self.health()
        return self._get("/api/connector/defaults")

    def connector_workflow_start(self, **payload):
        from .connector_workflow import ConnectorStart
        return self._creator_write("POST", "/api/connector/workflows", ConnectorStart, payload, exclude_none=True)

    def connector_workflow_get(self, task_id):
        self.health()
        return self._get("/api/connector/workflows/" + quote(task_id, safe=""))

    def connector_workflow_list(self, limit=20):
        self.health()
        return self._get("/api/connector/workflows", params={"limit": limit})

    def connector_workflow_action(self, task_id, action, expected_version):
        from .connector_workflow import ConnectorAction
        if action not in {"pause", "resume", "cancel"}:
            raise ToolError("invalid_action", "不支持此任务操作")
        return self._creator_write("POST", "/api/connector/workflows/" + quote(task_id, safe="") + "/" + action,
                                   ConnectorAction, {"expected_version": expected_version})

    def production_presets_list(self):
        self.health()
        return self._get("/api/production/presets")

    def production_preset_get(self, preset_id: str):
        self.health()
        return self._get("/api/production/presets/" + quote(preset_id, safe=""))

    def production_preset_create(self, **payload):
        from .production_presets import PresetCreate
        return self._creator_write("POST", "/api/production/presets", PresetCreate, payload, timeout=180)

    def production_preset_update(self, preset_id: str, **payload):
        from .production_presets import PresetUpdate
        return self._creator_write("PUT", "/api/production/presets/" + quote(preset_id, safe=""),
                                   PresetUpdate, payload, timeout=180)

    def production_preset_archive(self, preset_id: str, expected_version: int):
        from .production_presets import PresetArchive
        return self._creator_write("POST", "/api/production/presets/" + quote(preset_id, safe="") + "/archive",
                                   PresetArchive, {"expected_version": expected_version})

    def production_runs_list(self, project_id: str):
        self.health()
        return self._get("/api/production/runs", {"project_id": project_id})

    def production_run_get(self, run_id: str):
        self.health()
        return self._get("/api/production/runs/" + quote(run_id, safe=""))

    def production_run_create(self, **payload):
        from .production_runs import RunCreate
        return self._creator_write("POST", "/api/production/runs", RunCreate, payload, timeout=180)

    def production_run_action(self, run_id: str, action: str, **payload):
        from .production_runs import RunVersion, RunApproval
        if action not in {"pause", "resume", "retry", "approve", "cancel"}:
            raise ToolError("invalid_request", "制作操作无效", 2)
        return self._creator_write("POST", "/api/production/runs/" + quote(run_id, safe="") + "/" + action,
                                   RunApproval if action == "approve" else RunVersion, payload, timeout=180)

    def production_delivery_export(self, project_id: str, output_path: str):
        """Download the authenticated verified ZIP without overwriting user files."""
        import tempfile
        import zipfile
        destination = Path(output_path).expanduser().absolute()
        if destination.exists() or destination.is_symlink() or not destination.parent.is_dir():
            raise ToolError("invalid_request", "请选择已存在目录中的新文件名，不能覆盖已有文件", 2)
        self.health()
        temporary = None
        try:
            headers = {"x-superip-agent": os.environ["SUPERIP_AGENT_TOKEN"]} if os.environ.get("SUPERIP_AGENT_TOKEN") else {}
            with httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=httpx.Timeout(20, read=600),
                              trust_env=False, follow_redirects=False, transport=self.transport) as client:
                with client.stream("GET", "/api/production/projects/" + quote(project_id, safe="") + "/delivery", headers=headers) as response:
                    if response.is_redirect:
                        raise ToolError("invalid_service", "工作台返回了无效下载地址", 3)
                    if not response.is_success:
                        response.read()
                        try:
                            failure = response.json().get("error", {})
                        except ValueError:
                            failure = {}
                        raise ToolError(failure.get("code", "delivery_failed"), failure.get("message", "发布包暂不可用"))
                    if response.headers.get("content-type", "").split(";")[0] not in {"application/zip", "application/octet-stream", "application/x-zip-compressed"}:
                        raise ToolError("invalid_response", "发布包响应格式异常", 3)
                    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".superip-delivery-", suffix=".part", delete=False) as handle:
                        temporary = Path(handle.name)
                        for chunk in response.iter_bytes(1024 * 1024):
                            handle.write(chunk)
            with zipfile.ZipFile(temporary) as package:
                if not {"video.mp4", "cover.png", "script.txt", "publish.txt", "manifest.json"}.issubset(package.namelist()):
                    raise ToolError("invalid_response", "发布包缺少必要文件", 3)
            # A same-directory hard link is atomic and fails if another writer
            # has since claimed the output name; no silent overwrite on POSIX.
            os.link(temporary, destination)
            return {"path": str(destination), "size": destination.stat().st_size, "published": False}
        except httpx.HTTPError:
            raise ToolError("service_unavailable", "发布包下载未完成，请重试", 3) from None
        except (OSError, zipfile.BadZipFile) as exc:
            raise ToolError("delivery_failed", f"发布包保存失败（{type(exc).__name__}），原文件保留", 3) from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def cloud_context_get(self):
        self.health()
        return self._get("/api/cloud-media/context")

    def avatar_scenes_capabilities(self):
        self.health()
        return self._get("/api/avatar-scenes/capabilities")

    def avatar_styles_catalog(self):
        self.health()
        return self._get("/api/avatar-style/catalog")

    def avatar_styles_refresh(self):
        self.health()
        return self._request("POST", "/api/avatar-style/catalog/refresh", payload={}, timeout=120)

    def avatar_scenes_list(self):
        self.health()
        return self._get("/api/avatar-scenes/batches")

    def avatar_scenes_get(self, batch_id: str):
        if not isinstance(batch_id, str) or not batch_id.strip() or len(batch_id) > 256:
            raise ToolError("invalid_request", "形象生成编号无效", 2)
        self.health()
        return self._get("/api/avatar-scenes/batches/" + quote(batch_id, safe=""))

    def avatar_scenes_quote(self, **payload):
        from .avatar_scenes import SceneQuoteInput
        return self._creator_write("POST", "/api/avatar-scenes/quotes", SceneQuoteInput, payload, timeout=300)

    def avatar_scenes_submit(self, batch_id: str, **payload):
        from .avatar_scenes import SceneSubmitInput
        return self._creator_write("POST", self._avatar_scenes_path(batch_id, "submit"), SceneSubmitInput, payload, timeout=120)

    @staticmethod
    def _avatar_scenes_path(batch_id, action):
        if not isinstance(batch_id, str) or not batch_id.strip() or len(batch_id) > 256:
            raise ToolError("invalid_request", "形象生成编号无效", 2)
        return "/api/avatar-scenes/batches/" + quote(batch_id, safe="") + "/" + action

    def avatar_scenes_recover(self, batch_id: str):
        path = self._avatar_scenes_path(batch_id, "recover")
        self.health()
        return self._request("POST", path, payload={}, timeout=120)

    def avatar_scenes_cancel(self, batch_id: str):
        path = self._avatar_scenes_path(batch_id, "cancel")
        self.health()
        return self._request("POST", path, payload={}, timeout=120)

    def avatar_scenes_save(self, batch_id: str, **payload):
        from .avatar_scenes import SceneSaveInput
        return self._creator_write("POST", self._avatar_scenes_path(batch_id, "save"), SceneSaveInput, payload, timeout=180)

    def cloud_asset_register(self, **payload):
        from .cloud_workbench import CloudAssetRegistrationInput
        return self._creator_write("POST", "/api/cloud-media/assets/register", CloudAssetRegistrationInput,
                                   payload, timeout=300)

    def cloud_quote_create(self, **payload):
        from .cloud_workbench import CloudQuoteInput
        return self._creator_write("POST", "/api/cloud-media/quotes", CloudQuoteInput,
                                   payload, timeout=300)

    def cloud_photo_retry_quote(self, job_id: str, request_id: str):
        from .cloud_workbench import CloudPhotoRetryInput
        if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 256:
            raise ToolError("invalid_request", "云端任务 ID 无效", 2)
        return self._creator_write("POST", "/api/cloud-media/jobs/" + quote(job_id, safe="") + "/retry-photo-quote",
                                   CloudPhotoRetryInput, {"request_id": request_id}, timeout=300)

    def cloud_preparation_start(self, preparation_kind: str, **payload):
        from .cloud_workbench import CloudAssetRegistrationInput, CloudQuoteInput
        if preparation_kind not in {"asset", "quote"}:
            raise ToolError("invalid_request", "素材准备类型无效", 2)
        path, model = ("asset-preparations", CloudAssetRegistrationInput) if preparation_kind == "asset" else ("quotes/preparations", CloudQuoteInput)
        return self._creator_write("POST", "/api/cloud-media/" + path, model, payload, timeout=30)

    def cloud_preparation_get(self, preparation_id: str):
        self.health()
        return self._get(self._cloud_preparation_path(preparation_id))

    def cloud_preparation_control(self, preparation_id: str, action: str):
        if action not in {"pause", "resume", "cancel"}:
            raise ToolError("invalid_request", "素材准备操作无效", 2)
        self.health()
        return self._request("POST", self._cloud_preparation_path(preparation_id) + "/" + action, payload={}, timeout=30)

    @staticmethod
    def _cloud_preparation_path(identifier):
        if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 128:
            raise ToolError("invalid_request", "素材准备编号无效", 2)
        return "/api/cloud-media/asset-preparations/" + quote(identifier, safe="")

    def cloud_avatar_template_save(self, job_id: str, **payload):
        from .cloud_workbench import CloudTemplateInput
        if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 256:
            raise ToolError("invalid_request", "云端任务 ID 无效", 2)
        return self._creator_write("POST", "/api/cloud-media/jobs/" + quote(job_id, safe="") + "/avatar-template", CloudTemplateInput, payload, timeout=300)

    def cloud_assembly_retry(self, job_id: str):
        if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 256:
            raise ToolError("invalid_request", "云端任务 ID 无效", 2)
        self.health()
        return self._request("POST", "/api/cloud-media/jobs/" + quote(job_id, safe="") + "/retry-assembly", payload={}, timeout=120)

    def cloud_job_start(self, **payload):
        from .cloud_workbench import CloudJobInput
        return self._creator_write("POST", "/api/cloud-media/jobs", CloudJobInput, payload, timeout=120)

    def cloud_billing_confirm(self, job_id: str, **payload):
        from .cloud_workbench import CloudBillingInput
        if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 256:
            raise ToolError("invalid_request", "云端任务 ID 无效", 2)
        return self._creator_write("POST", "/api/cloud-media/jobs/" + quote(job_id, safe="") + "/confirm-billing", CloudBillingInput, payload, timeout=120)

    def cloud_jobs_list(self):
        self.health()
        return self._get("/api/cloud-media/jobs")

    def cloud_speech_requests_get(self):
        self.health()
        return self._get("/api/speech/requests")

    def cloud_speech_confirm(self, request_id: str, quote_id: str, accepted_points):
        from .cloud_speech_routes import Consent
        return self._creator_write("POST", "/api/speech/requests/" + quote(request_id, safe="") + "/confirm",
            Consent, {"quote_id": quote_id, "accepted_points": str(accepted_points)}, timeout=120)

    def cloud_speech_cancel(self, request_id: str):
        self.health()
        return self._request("POST", "/api/speech/requests/" + quote(request_id, safe="") + "/cancel", payload={})

    def cloud_speech_recover(self, request_id: str, quote_id: str, accepted_points):
        from .cloud_speech_routes import Consent
        return self._creator_write("POST", "/api/speech/requests/" + quote(request_id, safe="") + "/recover",
            Consent, {"quote_id": quote_id, "accepted_points": str(accepted_points)}, timeout=120)

    def cloud_job_get(self, job_id: str):
        if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 256:
            raise ToolError("invalid_request", "云端任务 ID 无效", 2)
        self.health()
        return self._get("/api/cloud-media/jobs/" + quote(job_id, safe=""))

    def production_jobs_list(self, project_id: str | None = None):
        self.health()
        return self._get("/api/production/jobs", {"project_id": project_id} if project_id else None)

    def production_edit_effects_list(self):
        self.health()
        return self._get("/api/production/edit-effects")

    def production_edit_batches_list(self, project_id: str):
        self.health()
        return self._get("/api/production/edit-batches", {"project_id": project_id})

    def production_edit_batch_get(self, batch_id: str):
        self.health()
        return self._get("/api/production/edit-batches/" + quote(batch_id, safe=""))

    def production_edit_batch_create(self, **payload):
        from .production_edit_batches import EditBatchCreate
        return self._creator_write("POST", "/api/production/edit-batches", EditBatchCreate, payload, timeout=180)

    def production_edit_batch_cancel(self, batch_id: str):
        self.health()
        return self._request("POST", "/api/production/edit-batches/" + quote(batch_id, safe="") + "/cancel", payload={})

    def task_history_list(self, query: str = "", state: str = "all", limit: int = 40, before: str | None = None, *, kind: str = "", model: str = "", since: str = "", until: str = ""):
        if (not isinstance(query, str) or len(query) > 240 or state not in {"all", "running", "attention", "ended"}
                or type(limit) is not int or not 1 <= limit <= 100 or before is not None and (not isinstance(before, str) or len(before) > 1000)):
            raise ToolError("invalid_request", "任务查询条件无效", 2)
        self.health()
        return self._get("/api/task-activity/history", {"q": query, "state": state, "limit": limit, "kind": kind, "model": model, "since": since, "until": until, **({"before": before} if before else {})})

    def task_history_statistics(self, query: str = "", kind: str = "", model: str = "", since: str = "", until: str = ""):
        if any(not isinstance(value, str) or len(value) > 240 for value in (query, kind, model, since, until)):
            raise ToolError("invalid_request", "任务查询条件无效", 2)
        self.health()
        return self._get("/api/task-activity/analytics", {"q": query, "kind": kind, "model": model, "since": since, "until": until})

    def task_history_get(self, source: str, task_id: str, limit: int = 50, offset: int = 0):
        from .task_history import TABLES
        if (source not in TABLES or not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 256
                or type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0):
            raise ToolError("invalid_request", "任务编号或记录范围无效", 2)
        self.health()
        return self._get("/api/task-activity/history/" + source + "/" + quote(task_id, safe=""), {"limit": limit, "offset": offset})

    def production_job_create(self, **payload):
        from .production import JobCreate, OPTION_MODELS
        from pydantic import ValidationError
        try:
            body = JobCreate.model_validate(payload)
            OPTION_MODELS[body.kind].model_validate(body.options)
        except ValidationError:
            raise ToolError("invalid_request", "制作参数无效；素材使用已导入的 ID，不能传任意路径", 2) from None
        self.health()
        return self._request("POST", "/api/production/jobs", payload=body.model_dump(), timeout=120)

    def production_job_get(self, job_id: str):
        self.health()
        return self._get("/api/production/jobs/" + quote(job_id, safe=""))

    def production_job_cancel(self, job_id: str):
        self.health()
        return self._request("POST", "/api/production/jobs/" + quote(job_id, safe="") + "/cancel", payload={})

    def production_job_recover(self, job_id: str):
        self.health()
        return self._request("POST", "/api/production/jobs/" + quote(job_id, safe="") + "/recover", payload={}, timeout=600)

    def production_edit_resume(self, job_id: str):
        self.health()
        return self._request("POST", "/api/production/jobs/" + quote(job_id, safe="") + "/resume-edit", payload={})

    def production_select(self, **payload):
        from .production import Selection
        return self._creator_write("POST", "/api/production/select", Selection, payload)

    def production_metadata_update(self, project_id: str, **payload):
        from .production import MetadataUpdate
        return self._creator_write("PUT", "/api/production/projects/" + quote(project_id, safe="") + "/metadata", MetadataUpdate, payload)

    def production_publish_input(self, project_id: str):
        self.health()
        return self._get("/api/production/projects/" + quote(project_id, safe="") + "/publish-input")

    def production_refresh_video(self, project_id: str):
        self.health()
        return self._request("POST", "/api/production/projects/" + quote(project_id, safe="") + "/refresh-video", payload={}, timeout=660)

    def production_assets_get(self):
        self.health()
        return self._get("/api/production/assets")

    def production_voice_sample(self, **payload):
        from .production import VoiceSample
        return self._creator_write("POST", "/api/production/voice-sample", VoiceSample, payload, timeout=240)

    def production_context_get(self, job_id: str):
        self.health()
        return self._get("/api/production/jobs/" + quote(job_id, safe="") + "/context")

    def production_result_submit(self, job_id: str, result: dict):
        from .production import Metadata
        return self._creator_write("POST", "/api/production/jobs/" + quote(job_id, safe="") + "/result", Metadata, result)

    def production_asset_import(self, kind: str, name: str, file_path: str):
        if kind not in ("image", "bgm") or not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise ToolError("invalid_request", "素材类型或名称无效", 2)
        self.health()
        if self._get("/api/session").get("status") != "authenticated":
            raise ToolError("login_required", "请先在工作台登录", 4)
        source = Path(file_path).expanduser()
        allowed = {".png", ".jpg", ".jpeg", ".webp"} if kind == "image" else {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
        if source.suffix.lower() not in allowed:
            raise ToolError("unsupported_media", "素材文件类型不受支持", 2)
        try:
            size = source.stat().st_size
            if not source.is_file() or not 0 < size <= (10 if kind == "image" else 50) * 1024 * 1024:
                raise ToolError("invalid_media", "素材为空或超过大小限制", 2)
            headers = {"Content-Type": "application/octet-stream", "Content-Length": str(size), "X-Filename": quote(source.name, safe="")}
            token = os.environ.get("SUPERIP_AGENT_TOKEN")
            if token:
                headers["x-superip-agent"] = token
            with source.open("rb") as stream, httpx.Client(base_url=f"http://127.0.0.1:{self.port}",
                    timeout=httpx.Timeout(20, read=240, write=120), trust_env=False,
                    follow_redirects=False, transport=self.transport) as client:
                response = client.post("/api/production/assets/import", params={"kind": kind, "name": name}, headers=headers, content=stream)
        except OSError:
            raise ToolError("file_unavailable", "无法读取指定素材文件", 2) from None
        except httpx.HTTPError:
            raise ToolError("service_unavailable", "素材导入连接中断，请先核对工作台素材列表再重试", 3) from None
        if response.is_redirect:
            raise ToolError("invalid_service", "本地工作台响应异常", 3)
        try:
            value = response.json()
        except ValueError:
            raise ToolError("invalid_service", "工作台未返回有效 JSON", 3) from None
        if response.is_error:
            detail = value.get("error", {}) if isinstance(value, dict) else {}
            raise ToolError(detail.get("code", "import_failed"), detail.get("message", "素材导入失败"),
                            4 if response.status_code in (401, 403) else 1)
        if not isinstance(value, dict):
            raise ToolError("invalid_service", "工作台响应格式异常", 3)
        return value

    def learning_brain_list(self):
        self.health()
        return self._get("/api/learning/brains")

    def learning_brain_get(self, brain_id: str):
        self.health()
        return self._get(f"/api/learning/brains/{quote(brain_id, safe='')}")

    def learning_brain_create(self, request_id: str, name: str = "", homepage_url: str = "",
                              mode: str = "shallow", samples: list | None = None):
        self.health()
        return self._request("POST", "/api/learning/brains", payload={"request_id": request_id,
            "name": name, "homepage_url": homepage_url, "mode": mode, "samples": samples or []})

    def learning_brain_update(self, brain_id: str, expected_version: int, name: str,
                              homepage_url: str, mode: str, samples: list):
        self.health()
        return self._request("PUT", f"/api/learning/brains/{quote(brain_id, safe='')}", payload={
            "expected_version": expected_version, "name": name, "homepage_url": homepage_url,
            "mode": mode, "samples": samples})

    def learning_brain_archive(self, brain_id: str, expected_version: int):
        self.health()
        return self._request("DELETE", f"/api/learning/brains/{quote(brain_id, safe='')}",
                             payload={"expected_version": expected_version})

    def learning_run_list(self, kind: str | None = None, brain_id: str | None = None,
                          limit: int | None = None, before: int | None = None):
        self.health()
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 100):
            raise ToolError("invalid_learning_parameters", "limit 必须是1–100的整数", 2)
        if before is not None and (type(before) is not int or not 1 <= before <= 9223372036854775807):
            raise ToolError("invalid_learning_parameters", "before 必须使用上一页返回的有效游标", 2)
        return self._get("/api/learning/runs", params={key: value for key, value in
            {"kind": kind, "brain_id": brain_id, "limit": limit, "before": before}.items() if value is not None})

    def learning_run_create(self, request_id: str, kind: str, inputs: dict,
                            brain_id: str | None = None, brain_version: int | None = None,
                            parent_run_id: str | None = None, topic_id: str | None = None):
        self.health()
        return self._request("POST", "/api/learning/runs", payload={"request_id": request_id,
            "kind": kind, "inputs": inputs, "brain_id": brain_id, "brain_version": brain_version,
            "parent_run_id": parent_run_id, "topic_id": topic_id})

    def learning_run_get(self, run_id: str):
        self.health()
        return self._get(f"/api/learning/runs/{quote(run_id, safe='')}")

    def learning_run_cancel(self, run_id: str):
        self.health()
        return self._request("POST", f"/api/learning/runs/{quote(run_id, safe='')}/cancel", payload={})

    def learning_context_get(self, run_id: str, handoff_code: str = ""):
        self.health()
        return self._request("GET", f"/api/learning/runs/{quote(run_id, safe='')}/context",
                             headers={"x-superip-handoff-code": handoff_code} if handoff_code else None)

    def learning_sources_discover(self, run_id: str, handoff_code: str = ""):
        self.health()
        return self._request("POST", f"/api/learning/runs/{quote(run_id, safe='')}/sources/discover", payload={}, timeout=65,
                             headers={"x-superip-handoff-code": handoff_code} if handoff_code else None)

    def learning_browser_open(self, homepage_url: str):
        self.health()
        return self._request("POST", "/api/learning/browser/open", payload={"homepage_url": homepage_url})

    def learning_sample_read(self, run_id: str, url: str, handoff_code: str = ""):
        self.health()
        return self._request("POST", f"/api/learning/runs/{quote(run_id, safe='')}/samples/read",
                             payload={"url": url}, timeout=4800,
                             headers={"x-superip-handoff-code": handoff_code} if handoff_code else None)

    def learning_result_submit(self, run_id: str, expected_version: int, result: dict, handoff_code: str = ""):
        self.health()
        return self._request("POST", f"/api/learning/runs/{quote(run_id, safe='')}/result",
                             payload={"expected_version": expected_version, "result": result},
                             headers={"x-superip-handoff-code": handoff_code} if handoff_code else None)

    def learning_candidate_adopt(self, run_id: str, request_id: str, candidate_id: str):
        self.health()
        return self._request("POST", f"/api/learning/runs/{quote(run_id, safe='')}/adopt",
                             payload={"request_id": request_id, "candidate_id": candidate_id})

    def video_copy_context_get(self, run_id: str):
        if not isinstance(run_id, str) or not run_id.strip():
            raise ToolError("invalid_request", "仿写任务 ID 无效", 2)
        self.health()
        return self._get(f"/api/video-copy/runs/{quote(run_id, safe='')}/context")

    def video_copy_projects_list(self):
        self.health()
        return self._get("/api/video-copy/projects")

    def video_copy_project_get(self, project_id: str):
        self.health()
        return self._get(f"/api/video-copy/projects/{quote(project_id, safe='')}")

    def video_copy_manual_project_create(self, request_id: str, title: str | None = None,
                                          body: str | None = None, existing_creation_id: str | None = None,
                                          expected_version: int | None = None):
        from .video_copy import ManualProjectCreate
        return self._creator_write("POST", "/api/video-copy/manual-projects", ManualProjectCreate,
                                   {"request_id": request_id, "title": title, "body": body,
                                    "existing_creation_id": existing_creation_id, "expected_version": expected_version})

    def video_copy_project_create(self, request_id: str, source_id: str | None = None, **writing):
        if set(writing) - {"target_words", "prompt_template_id", "prompt_template_version"}:
            raise ToolError("invalid_request", "未知写稿字段", 2)
        self.health()
        return self._request("POST", "/api/video-copy/projects",
                             payload={"request_id": request_id, "source_id": source_id, **writing})

    def video_copy_inputs_update(self, project_id: str, **payload):
        self.health()
        return self._request("PUT", f"/api/video-copy/projects/{quote(project_id, safe='')}/inputs",
                             payload=payload)

    def video_copy_rewrite_start(self, project_id: str, request_id: str):
        self.health()
        return self._request("POST", f"/api/video-copy/projects/{quote(project_id, safe='')}/rewrite",
                             payload={"request_id": request_id})

    def video_copy_script_save(self, project_id: str, **payload):
        from .video_copy import ProjectScriptSave
        return self._creator_write("POST", f"/api/video-copy/projects/{quote(project_id, safe='')}/script",
                                   ProjectScriptSave, payload)

    def video_copy_run_get(self, run_id: str):
        self.health()
        return self._get(f"/api/video-copy/runs/{quote(run_id, safe='')}")

    def video_copy_run_cancel(self, run_id: str):
        self.health()
        return self._request("POST", f"/api/video-copy/runs/{quote(run_id, safe='')}/cancel", payload={})

    def video_copy_draft_submit(self, run_id: str, expected_version: int, title: str,
                                body: str, notes: str = ""):
        if not isinstance(run_id, str) or not run_id.strip():
            raise ToolError("invalid_request", "仿写任务 ID 无效", 2)
        self.health()
        return self._request("POST", f"/api/video-copy/runs/{quote(run_id, safe='')}/draft",
                             payload={"expected_version": expected_version, "title": title,
                                      "body": body, "notes": notes})

    def _reference_video_id(self, job_id: str):
        from .business_numbers import normalize_number
        number = normalize_number(job_id)
        if number:
            # The list is already scoped by the authenticated business service.
            # Resolve only this module, never a foreign user's/global registry.
            records = self._get("/api/remix/jobs")
            found = next((item for item in records.get("items", []) if item.get("business_number") == number), None)
            if not found:
                raise ToolError("not_found", "改编任务不存在或不属于当前账号", 2)
            return found["id"]
        return job_id

    def reference_video_get(self, job_id: str):
        self.health()
        job_id = self._reference_video_id(job_id)
        return self._get(f"/api/remix/jobs/{quote(job_id, safe='')}")

    def reference_video_environment_get(self):
        self.health()
        return self._get("/api/remix/environment")

    def reference_video_plan_history_get(self, job_id: str):
        self.health()
        job_id = self._reference_video_id(job_id)
        return self._get(f"/api/remix/jobs/{quote(job_id, safe='')}/plans")

    def reference_video_generation_models_get(self):
        self.health()
        return self._get("/api/remix/generation/models")

    def reference_video_generation_get(self, job_id: str):
        self.health()
        job_id = self._reference_video_id(job_id)
        return self._get(f"/api/remix/jobs/{quote(job_id, safe='')}/generation")

    def reference_video_presenters_get(self):
        self.health()
        return self._get("/api/remix/presenters")

    def reference_video_narration_get(self, job_id: str):
        self.health()
        job_id = self._reference_video_id(job_id)
        return self._get(f"/api/remix/jobs/{quote(job_id, safe='')}/narration")

    def reference_video_replacement_assets_get(self):
        self.health()
        return self._get("/api/remix/replacement/assets")

    def replica_capabilities_get(self):
        self.health()
        return self._get("/api/remix/scenarios/capabilities")

    def replica_analyze_local(self, **payload):
        """Only the desktop UI may request AI interpretation of the selected frames."""
        if os.environ.get("SUPERIP_AGENT_SCENE"):
            raise ToolError("agent_scope_denied", "此操作不属于当前页面的 Agent 场景", 4)
        if payload.get("mode", "local") != "local":
            raise ToolError("invalid_request", "此命令仅支持本地拆镜，请在工作台中确认 AI 拆解。", 2)
        from .viral_analysis import AnalysisInput
        return self._creator_write("POST", "/api/viral/analyze", AnalysisInput,
                                   {**payload, "mode": "local"}, timeout=210, exclude_none=True)

    def replica_job_create(self, **payload):
        from .remix import RemixInput
        self.health()
        return self._creator_write("POST", "/api/remix/jobs", RemixInput, payload)

    def replica_draft_save(self, job_id: str, **payload):
        from .replica_contract import DraftSave
        self.health()
        return self._creator_write("PUT", f"/api/remix/jobs/{quote(self._reference_video_id(job_id), safe='')}/scenario", DraftSave, payload)

    def replica_quote(self, job_id: str, **payload):
        from .replica_contract import ScenarioQuote
        self.health()
        return self._creator_write("POST", f"/api/remix/jobs/{quote(self._reference_video_id(job_id), safe='')}/scenario/quotes", ScenarioQuote, payload)

    def replica_result_select(self, job_id: str, **payload):
        from .replica_contract import SelectResult
        self.health()
        return self._creator_write("POST", f"/api/remix/jobs/{quote(self._reference_video_id(job_id), safe='')}/scenario/select", SelectResult, payload)

    def reference_video_replacement_quote(self, job_id: str, **payload):
        from .remix_replacement_contract import ReplacementQuote
        self.health()
        job_id = self._reference_video_id(job_id)
        return self._creator_write("POST", f"/api/remix/jobs/{quote(job_id, safe='')}/replacement/quotes", ReplacementQuote, payload)

    def reference_video_generation_submit(self, job_id: str, **payload):
        from .remix_generation import GenerationSubmitInput
        self.health()
        job_id = self._reference_video_id(job_id)
        return self._creator_write("POST", f"/api/remix/jobs/{quote(job_id, safe='')}/generation/submit", GenerationSubmitInput, payload)

    def reference_video_generation_recover(self, job_id: str, batch_id: str):
        from .remix_generation import GenerationRecoverInput
        self.health()
        job_id = self._reference_video_id(job_id)
        return self._creator_write("POST", f"/api/remix/jobs/{quote(job_id, safe='')}/generation/recover", GenerationRecoverInput, {"batch_id": batch_id})

    def reference_video_plan_submit(self, job_id: str, expected_version: int, analysis: str,
                                    own_script: str, segments: list, svml: str, svs_files: dict):
        from .remix import RemixPlan
        self.health()
        job_id = self._reference_video_id(job_id)
        return self._creator_write("PUT", f"/api/remix/jobs/{quote(job_id, safe='')}/plan", RemixPlan,
            {"expected_version": expected_version, "analysis": analysis, "own_script": own_script,
             "segments": segments, "svml": svml, "svs_files": svs_files})

    def media_job_get(self, job_id: str):
        if not isinstance(job_id, str) or not job_id.strip():
            raise ToolError("invalid_request", "生成任务 ID 无效", 2)
        self.health()
        return self._get(f"/api/media/jobs/{quote(job_id, safe='')}")


    def ip_working_save(self, expected_version: int, fields: dict[str, str],
                        facts: list[str], suggestions: list[str], unknowns: list[str],
                        expected_profile_version: int | None = None):
        from .ip_profile import WorkingSaveInput
        return self._creator_write("PUT", "/api/ip/working", WorkingSaveInput,
            {"expected_version": expected_version, "fields": fields,
             "facts": facts, "suggestions": suggestions, "unknowns": unknowns,
             "expected_profile_version": expected_profile_version})

    def ip_profile_draft_submit(self, request_id: str, base_version: int,
                                fields: dict[str, str], interview_summary: str = ""):
        if (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128
                or type(base_version) is not int or base_version < 0
                or not isinstance(fields, dict)
                or any(not isinstance(value, str) for value in fields.values())
                or not isinstance(interview_summary, str)):
            raise ToolError("invalid_request", "草稿须提供有效 request_id、非负版本和字符串字段", 2)
        self.health()
        return self._request("POST", "/api/ip/drafts", payload={
            "request_id": request_id, "base_version": base_version,
            "fields": fields, "interview_summary": interview_summary,
        })

    def health(self):
        value = self._get("/api/health")
        if value.get("service") != "super-ip-community" or value.get("status") != "ok":
            raise ToolError("port_conflict", "端口被其他服务占用，请检查工作台配置", 3)
        return value

    def knowledge_list(self):
        self.health()
        return self._get("/api/customer-service/documents")

    def knowledge_get(self, document_id: str):
        self._customer_id(document_id)
        self.health()
        return self._get("/api/customer-service/documents/" + quote(document_id, safe=""))

    def customer_inquiries_list(self):
        self.health()
        return self._get("/api/customer-service/inquiries")

    def customer_inquiry_get(self, inquiry_id: str):
        self._customer_id(inquiry_id)
        self.health()
        return self._get("/api/customer-service/inquiries/" + quote(inquiry_id, safe=""))

    @staticmethod
    def _customer_id(value):
        import re
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
            raise ToolError("invalid_request", "请提供有效的资料或咨询标识", 2)

    def benchmark_list(self):
        self.health()
        return self._get("/api/benchmarks")

    def benchmark_source_update(self, source_id: str, expected_version: int, title: str, kind: str,
                                url: str, notes: str, evidence_text: str, access_status: str):
        self.health()
        return self._request("PUT", f"/api/benchmarks/{quote(source_id, safe='')}", payload={
            "expected_version": expected_version, "title": title, "kind": kind, "url": url,
            "notes": notes, "evidence_text": evidence_text, "access_status": access_status})

    def benchmark_report_list(self):
        self.health()
        return self._get("/api/benchmarks/reports")

    def benchmark_report_submit(self, request_id: str, profile_version: int, source_versions: list[dict],
                                summary: str, findings: list[dict], recommendations: str = "", limitations: str = ""):
        self.health()
        return self._request("POST", "/api/benchmarks/reports", payload={
            "request_id": request_id, "profile_version": profile_version, "source_versions": source_versions,
            "summary": summary, "findings": findings, "recommendations": recommendations, "limitations": limitations})

    def status(self):
        return {"service": self.health(), "session": self._get("/api/session")}

    def benchmark_discovery_get(self, discovery_id: str):
        if not isinstance(discovery_id, str) or not discovery_id.strip():
            raise ToolError("invalid_request", "寻找对标任务 ID 不能为空", 2)
        self.health()
        return self._get(f"/api/benchmarks/discoveries/{quote(discovery_id, safe='')}")

    def benchmark_discovery_submit(self, discovery_id: str, request_id: str, status: str,
                                   queries: list[str], provider: str, coverage_notes: str, candidates: list[dict]):
        from pydantic import ValidationError
        from .discovery import DiscoveryResultInput
        if not isinstance(discovery_id, str) or not discovery_id.strip():
            raise ToolError("invalid_request", "寻找对标任务 ID 不能为空", 2)
        try:
            body = DiscoveryResultInput.model_validate({"request_id": request_id, "status": status,
                "queries": queries, "provider": provider, "coverage_notes": coverage_notes, "candidates": candidates})
        except ValidationError:
            raise ToolError("invalid_request", "搜索结果字段或主页证据不符合要求", 2) from None
        self.health()
        return self._request("POST", f"/api/benchmarks/discoveries/{quote(discovery_id, safe='')}/result", payload=body.model_dump())

    def workspace_list(self):
        self.health()
        return self._get("/api/workspaces")

    def content_list(self, workspace_id: str, limit: int = 50, offset: int = 0, status: str | None = None):
        if not workspace_id.strip() or not 1 <= limit <= 200 or offset < 0:
            raise ToolError("invalid_request", "工作区 ID 不能为空；limit 为 1–200，offset 不小于 0", 2)
        self.health()
        params = {"limit": limit, "offset": offset}
        if status is not None:
            params["status"] = status
        return self._get(f"/api/workspaces/{quote(workspace_id, safe='')}/contents", params)

    def job_get(self, job_id: str):
        if not job_id.strip():
            raise ToolError("invalid_request", "任务 ID 不能为空", 2)
        self.health()
        return self._get(f"/api/jobs/{quote(job_id, safe='')}")


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ToolError("invalid_arguments", message, 2)


def _follow_ai_edit_talkcraft(client: WorkbenchClient, run_id: str, *, after: int = 0) -> int:
    """Print persisted events as NDJSON; detaching never cancels the server run."""
    cursor = after
    while True:
        page = client.ai_edit_talkcraft_events(run_id, after=cursor, limit=100)
        items = page.get("items", [])
        if not isinstance(items, list):
            raise ToolError("invalid_service", "包装任务事件格式异常", 3)
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("seq"), int):
                raise ToolError("invalid_service", "包装任务事件格式异常", 3)
            if item["seq"] > cursor:
                print(json.dumps(item, ensure_ascii=False), flush=True)
                cursor = item["seq"]
        cursor = max(cursor, int(page.get("next_seq", cursor)))
        status = page.get("status")
        if status in {"succeeded", "failed", "cancelled", "interrupted", "needs_input"} and not page.get("has_more"):
            print(json.dumps({"kind": "run_finished", "run_id": run_id, "status": status},
                             ensure_ascii=False), flush=True)
            return 0 if status == "succeeded" else 1
        if not page.get("has_more"):
            time.sleep(.75)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    private_args = list(sys.argv[1:] if argv is None else argv)
    if private_args == ["_motiongit-agent-tools"]:
        if not os.environ.get("SUPERIP_MOTION_TOKEN"):
            return 2
        from .motiongit_agent import run_tools
        run_tools()
        return 0
    if private_args == ["_harness-tools"]:
        if not os.environ.get("SUPERIP_HARNESS_TOKEN"):
            return 2
        from .edit_harness_tools import run_tools as run_harness_tools
        run_harness_tools()
        return 0
    parser = JsonArgumentParser(prog="superip", description="超级 IP 工作台本地工具")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=JsonArgumentParser)
    commands.add_parser("status", help="检查服务与登录状态")
    dependency_cache = commands.add_parser('dependency-cache', help='导出已校验的公共依赖缓存，不上传或发布').add_subparsers(dest='action',required=True)
    dependency_export = dependency_cache.add_parser('export')
    dependency_export.add_argument('--data-dir',required=True,help='工作台资料目录，仅读取公共依赖缓存')
    dependency_export.add_argument('--output',required=True,help='新的缓存导出目录')
    dependency_export.add_argument('--url-map',help='通用文件服务上传后返回的公开URL映射JSON，可选')
    diagnostics = commands.add_parser("diagnostics", help="本机故障资料（无需启动工作台后台）").add_subparsers(dest="action", required=True)
    diagnostics.add_parser("tool", help="打开独立的故障资料保存窗口")
    diagnostics_export = diagnostics.add_parser("export", help="导出机器级故障资料，不读取会员任务")
    diagnostics_export.add_argument("--output", required=True, help="ZIP绝对保存路径")
    diagnostics_inspect = diagnostics.add_parser('inspect', help='离线校验故障资料并输出安全摘要')
    diagnostics_inspect.add_argument('archive', help='故障 ZIP 文件路径')
    diagnostics_inspect.add_argument('--symbols', help='本次构建的私有符号归档目录，仅供维护人员使用')
    dump_writer = diagnostics.add_parser('_write-dump', help=argparse.SUPPRESS)
    for name in ('root', 'execution_id', 'pid', 'created', 'parent', 'root_pid', 'root_created'):
        dump_writer.add_argument(name)
    dump_export = diagnostics.add_parser('dump-export', help='单独保存敏感转储，须确认可能包含凭据和内容')
    dump_export.add_argument('--execution-id', required=True)
    dump_export.add_argument('--output', required=True)
    dump_export.add_argument('--acknowledge-sensitive', action='store_true', required=True)
    reference = commands.add_parser("reference", help="参考视频人物与商品替换").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    reference.add_parser("assets")
    reference.add_parser("scenarios")
    reference.add_parser("scenario-analyze", help="在本机拆解已导入的视频片段，不使用 AI 或提交生成").add_argument(
        "--file", required=True, help="UTF-8 JSON，含 reference_asset_id、start_seconds、duration_seconds，可指定 expected_version")
    for action in ("scenario-create", "scenario-save", "scenario-quote", "scenario-select"):
        reference.add_parser(action).add_argument("--file", required=True, help="UTF-8 JSON场景输入；此操作不提交付费生成")
    for action in ("get", "generation"):
        reference.add_parser(action).add_argument("job_id")
    for action in ("quote", "submit"):
        reference.add_parser(action).add_argument("--file", required=True, help="UTF-8 JSON；submit仅用于用户已确认的原报价")
    reference_recover = reference.add_parser("recover")
    reference_recover.add_argument("job_id")
    reference_recover.add_argument("batch_id")
    tasks = commands.add_parser("tasks", help="查询任务、步骤和历史耗时").add_subparsers(dest="action", required=True)
    tasks_list = tasks.add_parser("list")
    tasks_list.add_argument("--query", default="")
    tasks_list.add_argument("--state", choices=["all", "running", "attention", "ended"], default="all")
    tasks_list.add_argument("--limit", type=int, default=40)
    tasks_list.add_argument("--before")
    tasks_stats = tasks.add_parser("stats")
    tasks_stats.add_argument("--query", default="")
    for task_parser in (tasks_list, tasks_stats):
        for option in ("kind", "model", "since", "until"):
            task_parser.add_argument("--" + option, default="")
    tasks_get = tasks.add_parser("get")
    tasks_get.add_argument("source")
    tasks_get.add_argument("task_id")
    tasks_get.add_argument("--limit", type=int, default=50)
    tasks_get.add_argument("--offset", type=int, default=0)
    knowledge = commands.add_parser("knowledge", help="读取当前会员的企业知识").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    knowledge.add_parser("list")
    knowledge.add_parser("get").add_argument("document_id")
    customer = commands.add_parser("customer", help="读取当前会员的咨询记录").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    customer.add_parser("list")
    customer.add_parser("get").add_argument("inquiry_id")
    commands.add_parser("serve", help="启动本地服务（前台）")
    commands.add_parser("stop", help="退出本产品后台服务")
    commands.add_parser("desktop", help="打开工作台独立窗口")
    commands.add_parser("mcp", help="启动 stdio MCP，不会启动业务服务").add_argument(
        "--tool-profile", choices=["standard", "creation", "editing", "production", "source", "replica", "learning", "publishing", "account", "maintenance", "legacy"], default="standard")
    workspace = commands.add_parser("workspace").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    workspace.add_parser("list")
    components = commands.add_parser("components", help="统一检查和按需准备本机组件").add_subparsers(
        dest="action", required=True, parser_class=JsonArgumentParser)
    components.add_parser("status")
    components.add_parser("check")
    components.add_parser("prepare").add_argument("component_id", choices=("customer-service", "video-render"))
    components.add_parser("cancel").add_argument("component_id", choices=("customer-service", "video-render"))
    setup = commands.add_parser("setup", help="首次使用准备、检查与恢复").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    setup.add_parser("status")
    setup.add_parser("diagnostics")
    setup.add_parser("plan").add_argument("--scope", choices=("recommended", "complete"), default="recommended")
    start_setup = setup.add_parser("start")
    start_setup.add_argument("--request-id", required=True)
    start_setup.add_argument("--plan-id", required=True)
    start_setup.add_argument("--scope", choices=("recommended", "complete"), default="recommended")
    start_setup.add_argument("--install", action="store_true", help="确认自动安装缺失组件")
    start_setup.add_argument("--model-test", action="store_true", help="允许真实模型短回复测试，可能消耗额度")
    setup.add_parser("cancel").add_argument("run_id")
    content = commands.add_parser("content").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    listing = content.add_parser("list")
    listing.add_argument("--workspace", required=True)
    listing.add_argument("--limit", type=int, default=50)
    listing.add_argument("--offset", type=int, default=0)
    listing.add_argument("--status")
    center = commands.add_parser("content-center", help="统一原创作品、真实统计与运营复盘").add_subparsers(
        dest="action", required=True, parser_class=JsonArgumentParser)
    center_list = center.add_parser("list")
    center_list.add_argument("--limit", type=int, default=50)
    center_list.add_argument("--offset", type=int, default=0)
    center_list.add_argument("--q", default="")
    center_list.add_argument("--stage", default="")
    center_list.add_argument("--source", default="")
    center.add_parser("get").add_argument("content_id")
    center.add_parser("reviews")
    center.add_parser("review-get").add_argument("review_id")
    for action, identifier in (("create", None), ("import", None), ("prepare", None), ("publication", "content_id"),
                               ("metrics", "publication_id"), ("comment", "publication_id"),
                               ("review-create", None), ("review-apply", "review_id")):
        operation = center.add_parser(action)
        if identifier:
            operation.add_argument(identifier)
        operation.add_argument("--file", required=True, help="UTF-8 JSON；prepare 会调用已配置的 AI，不会发起平台发布")
    job = commands.add_parser("job").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    job.add_parser("get").add_argument("job_id")
    profile = commands.add_parser("profile").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    profile.add_parser("get")
    draft = profile.add_parser("draft").add_subparsers(dest="draft_action", required=True, parser_class=JsonArgumentParser)
    draft.add_parser("submit").add_argument("--file", required=True, help="UTF-8 JSON：request_id、base_version、fields、interview_summary")
    benchmark = commands.add_parser("benchmark").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    benchmark.add_parser("list")
    benchmark.add_parser("update").add_argument("--file", required=True)
    benchmark.add_parser("reports")
    benchmark.add_parser("submit").add_argument("--file", required=True)
    discovery = commands.add_parser("discovery").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    discovery.add_parser("get").add_argument("discovery_id")
    discovery.add_parser("submit").add_argument("--file", required=True)
    creator = commands.add_parser("creator").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    context_parser = creator.add_parser("context")
    context_parser.add_argument("--task", required=True)
    context_parser.add_argument("--workspace")
    context_parser.add_argument("--report", action="append")
    creator.add_parser("interview").add_argument("--id")
    creator.add_parser("start").add_argument("--request-id", required=True)
    creator.add_parser("checkpoint").add_argument("--file", required=True)
    creator.add_parser("plan")
    creator.add_parser("propose-plan").add_argument("--file", required=True)
    creation = commands.add_parser("creation").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    creation.add_parser("list")
    creation.add_parser("get").add_argument("creation_id")
    for operation in ("topics", "material", "draft"):
        creation.add_parser(operation).add_argument("--file", required=True)
    media = commands.add_parser("media").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    media_context = media.add_parser("context")
    media_context.add_argument("--creation-id")
    media_context.add_argument("--revision", type=int)
    media.add_parser("list")
    media.add_parser("get").add_argument("job_id")
    media.add_parser("handoffs")
    media.add_parser("handoff-create").add_argument("--file", required=True)
    media.add_parser("handoff-get").add_argument("handoff_id")
    media.add_parser("handoff-update").add_argument("--file", required=True)
    media.add_parser("preflight")
    media.add_parser("download-create").add_argument("--file", required=True)
    media.add_parser("download-list")
    media.add_parser("download-get").add_argument("job_id")
    media.add_parser("download-cancel").add_argument("job_id")
    download_retry = media.add_parser("download-retry")
    download_retry.add_argument("job_id")
    download_retry.add_argument("--request-id", required=True)
    media.add_parser("source-get").add_argument("source_id")
    source_import = media.add_parser("source-import", help="导入本地音视频为原文提取来源，不改原文件")
    source_import.add_argument("file_path")
    source_import.add_argument("--request-id", required=True)
    media.add_parser("source-text-create").add_argument("--file", required=True,
        help="UTF-8 JSON：source_id、request_id、text、base_text_id（可选）")
    source_delete = media.add_parser("source-delete-file")
    source_delete.add_argument("source_id")
    source_delete.add_argument("--confirm", action="store_true")
    media.add_parser("asr-status")
    transcription_create = media.add_parser("transcription-create")
    transcription_create.add_argument("source_id")
    transcription_create.add_argument("--request-id", required=True)
    transcription_get = media.add_parser("transcription-get")
    transcription_get.add_argument("source_id")
    transcription_get.add_argument("job_id")
    transcription_cancel = media.add_parser("transcription-cancel")
    transcription_cancel.add_argument("source_id")
    transcription_cancel.add_argument("job_id")
    for operation in ("import",):
        media.add_parser(operation).add_argument("--file", required=True)
    publishing = commands.add_parser("publishing", help="发布账号授权与发布历史").add_subparsers(
        dest="action", required=True, parser_class=JsonArgumentParser)
    publishing_history = publishing.add_parser("history")
    publishing_history.add_argument("--limit", type=int, default=50)
    publishing_history.add_argument("--offset", type=int, default=0)
    publishing.add_parser("get").add_argument("batch_id")
    publishing.add_parser("accounts")
    publishing.add_parser("login").add_argument("platform", choices=["douyin", "xhs", "bilibili", "wxSph"])
    publishing.add_parser("login-status").add_argument("login_id")
    manual = commands.add_parser('manual-publishing', help='人工发布清单，不向平台自动发表').add_subparsers(dest='action', required=True, parser_class=JsonArgumentParser)
    manual.add_parser('list'); manual.add_parser('accounts')
    manual.add_parser('get').add_argument('plan_id')
    manual.add_parser('create').add_argument('--input', required=True, help='本地JSON清单请求文件')
    receipt = manual.add_parser('confirm')
    receipt.add_argument('plan_id'); receipt.add_argument('target_id'); receipt.add_argument('--input', required=True, help='含明确人工确认的本地JSON请求文件')
    ai_edit = commands.add_parser("ai-edit", help="已录视频 AI 剪辑，共用工作台账号和业务服务").add_subparsers(
        dest="action", required=True, parser_class=JsonArgumentParser)
    ai_edit.add_parser("list")
    for action in ("effects-context", "effect-batches"):
        ai_edit.add_parser(action).add_argument("project_id")
    for action in ("effect-batch", "effect-batch-cancel"):
        ai_edit.add_parser(action).add_argument("batch_id")
    for action in ("effect-job", "effect-job-cancel", "effect-job-resume"):
        ai_edit.add_parser(action).add_argument("job_id")
    for action in ("effect-batch-create", "effect-job-create", "effect-select"):
        ai_edit.add_parser(action).add_argument("--file", required=True, help="包含项目和当前剪辑版本的 UTF-8 JSON")
    for action in ("get", "packs", "suggest"):
        ai_edit.add_parser(action).add_argument("project_id")
    transcription_get = ai_edit.add_parser("transcription-get")
    transcription_get.add_argument("project_id")
    transcription_get.add_argument("job_id")
    ai_edit.add_parser("job-get").add_argument("job_id")
    ai_edit.add_parser("job-cancel").add_argument("job_id")
    for action in ("create", "from-media", "model-suggest", "cut", "undo", "render", "package",
                    "publish-generate", "publish-save", "cover-generate",
                    "transcription-create", "transcript-update"):
        ai_edit.add_parser(action).add_argument("--file", required=True,
            help="UTF-8 JSON对象；剪切仅保存可撤销版本，发布仍须在界面逐账号确认")
    for action in ("alignment-readiness",):
        ai_edit.add_parser(action).add_argument("project_id")
    for action in ("setup-status",):
        ai_edit.add_parser(action).add_argument("--capability", choices=("asr", "alignment"), default="alignment")
    ai_edit.add_parser("setup-get").add_argument("run_id")
    alignment_get = ai_edit.add_parser("alignment-get")
    alignment_get.add_argument("project_id")
    alignment_get.add_argument("job_id")
    alignment_cancel = ai_edit.add_parser("alignment-cancel")
    alignment_cancel.add_argument("project_id")
    alignment_cancel.add_argument("job_id")
    breath_auto_get = ai_edit.add_parser("breaths-auto-get")
    breath_auto_get.add_argument("project_id")
    breath_auto_get.add_argument("job_id")
    breath_auto_cancel = ai_edit.add_parser("breaths-auto-cancel")
    breath_auto_cancel.add_argument("project_id")
    breath_auto_cancel.add_argument("job_id")
    for action in ("alignment-start", "breaths-analyze", "breaths-apply", "breaths-auto-start", "tokens-remove"):
        ai_edit.add_parser(action).add_argument("--file", required=True, help="UTF-8 JSON 对象，必须使用当前项目版本")
    talkcraft = ai_edit.add_parser("talkcraft", help="只读查看旧版口播包装记录；制作入口已停用").add_subparsers(
        dest="talkcraft_action", required=True, parser_class=JsonArgumentParser)
    talkcraft_start = talkcraft.add_parser("start")
    talkcraft_start.add_argument("--file", required=True, help="含 project_id、request_id、expected_version 的 UTF-8 JSON")
    talkcraft_start.add_argument("--follow", action="store_true", help="启动后持续逐条输出任务事件；关闭终端不取消任务")
    talkcraft_runs = talkcraft.add_parser("runs")
    talkcraft_runs.add_argument("project_id")
    talkcraft_runs.add_argument("--limit", type=int, default=20)
    for action in ("get", "cancel", "retry", "artifacts"):
        talkcraft.add_parser(action).add_argument("run_id")
    talkcraft_events = talkcraft.add_parser("events")
    talkcraft_events.add_argument("run_id")
    talkcraft_events.add_argument("--after", type=int, default=0)
    talkcraft_events.add_argument("--limit", type=int, default=100)
    talkcraft_follow = talkcraft.add_parser("follow")
    talkcraft_follow.add_argument("run_id")
    talkcraft_follow.add_argument("--after", type=int, default=0)
    writing = commands.add_parser("writing", help="提示词管理与文案检查").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    writing.add_parser("templates").add_argument("--category", choices=("writing", "title"))
    writing.add_parser("reviews").add_argument("--project-id")
    for action in ("review", "cancel", "context"):
        writing.add_parser(action).add_argument("review_id")
    for action in ("template-create", "template-update", "template-archive", "create", "submit", "adopt"):
        writing.add_parser(action).add_argument("--file", required=True, help="UTF-8 JSON；采用仅在用户明确选择后执行")
    production = commands.add_parser("production", help="配音、数字人、剪辑、封面与发布准备").add_subparsers(
        dest="action", required=True, parser_class=JsonArgumentParser)
    for action in ("context", "publish-input", "refresh-video"):
        production.add_parser(action).add_argument("project_id")
    production.add_parser("jobs").add_argument("--project-id")
    production.add_parser("effects")
    production.add_parser("edit-batches").add_argument("project_id")
    production.add_parser("edit-batch").add_argument("batch_id")
    production.add_parser("edit-batch-cancel").add_argument("batch_id")
    production.add_parser("presets")
    production.add_parser("preset").add_argument("preset_id")
    production.add_parser("runs").add_argument("project_id")
    production.add_parser("run").add_argument("run_id")
    delivery = production.add_parser("delivery")
    delivery.add_argument("project_id")
    delivery.add_argument("--output", required=True)
    for action in ("get", "cancel", "recover", "resume-edit", "agent-context"):
        production.add_parser(action).add_argument("job_id")
    production.add_parser("assets")
    for action in ("create", "select", "metadata", "voice-sample", "submit", "preset-create", "preset-update",
                   "preset-archive", "run-create", "run-action", "edit-batch-create"):
        production.add_parser(action).add_argument("--file", required=True, help="UTF-8 JSON对象；制作请求仅引用素材ID")
    asset_import = production.add_parser("asset-import")
    asset_import.add_argument("--kind", choices=("image", "bgm"), required=True)
    asset_import.add_argument("--name", required=True)
    asset_import.add_argument("--file", required=True, help="用户明确选择的本机图片或背景音乐文件")
    cloud = commands.add_parser("cloud", help="云端声音克隆、配音和数字人视频，使用管理端积分").add_subparsers(
        dest="action", required=True, parser_class=JsonArgumentParser)
    for action in ("context", "jobs", "speech-requests"):
        cloud.add_parser(action)
    cloud.add_parser("speech-cancel").add_argument("request_id")
    cloud.add_parser("speech-recover").add_argument("--file", required=True, help="用户明确同意后按原请求编号恢复")
    cloud.add_parser("speech-confirm").add_argument("--file", required=True, help="仅在用户确认语音报价后提供request_id、quote_id、accepted_points")
    cloud.add_parser("get").add_argument("job_id")
    cloud.add_parser("retry-assembly").add_argument("job_id")
    prepare = cloud.add_parser("prepare")
    prepare.add_argument("--kind", choices=("asset", "quote"), required=True)
    prepare.add_argument("--file", required=True)
    cloud.add_parser("preparation").add_argument("preparation_id")
    preparation_control = cloud.add_parser("preparation-control")
    preparation_control.add_argument("preparation_id")
    preparation_control.add_argument("control_action", choices=("pause", "resume", "cancel"))
    for action in ("asset-register", "quote", "retry-photo-quote", "start", "confirm-billing", "template-save"):
        cloud.add_parser(action).add_argument("--file", required=True,
            help="UTF-8 JSON；start 必须含 request_id、quote_id 和用户确认的 accepted_points")
    avatar_scenes = commands.add_parser("avatar-scenes", help="多场景人物图片生成与保存").add_subparsers(
        dest="action", required=True, parser_class=JsonArgumentParser)
    for action in ("capabilities", "list", "catalog", "refresh-catalog"):
        avatar_scenes.add_parser(action)
    for action in ("get", "recover", "cancel"):
        avatar_scenes.add_parser(action).add_argument("batch_id")
    for action in ("quote", "submit", "save"):
        avatar_scenes.add_parser(action).add_argument("--file", required=True,
            help="UTF-8 JSON；submit需batch_id与用户确认的accepted_points")
    learning = commands.add_parser("learning", help="学习对标：选题、营销文案与账号风格").add_subparsers(
        dest="action", required=True, parser_class=JsonArgumentParser)
    learning.add_parser("templates")
    learning.add_parser("brains")
    learning.add_parser("brain").add_argument("brain_id")
    learning_list = learning.add_parser("runs")
    learning_list.add_argument("--kind", choices=("topics", "marketing", "brain", "scripts"))
    learning_list.add_argument("--brain-id")
    learning_list.add_argument("--limit", type=int, help="每页1–100条，默认100")
    learning_list.add_argument("--before", type=int, help="上一页返回的next_cursor，用于读取更早记录")
    for action in ("run", "cancel", "context"):
        learning.add_parser(action).add_argument("run_id")
    for action in ("brain-create", "brain-update", "brain-archive", "create", "sample", "submit", "adopt", "discover", "browser-open"):
        learning.add_parser(action).add_argument("--file", required=True, help="UTF-8 JSON，字段见学习对标契约")
    video_copy = commands.add_parser("video-copy").add_subparsers(dest="action", required=True, parser_class=JsonArgumentParser)
    video_copy.add_parser("list")
    video_copy.add_parser("get").add_argument("project_id")
    video_copy.add_parser("create").add_argument("--file", required=True)
    video_copy.add_parser("manual-create").add_argument("--file", required=True)
    video_copy.add_parser("inputs").add_argument("--file", required=True)
    video_copy.add_parser("script-save").add_argument("--file", required=True)
    rewrite = video_copy.add_parser("rewrite")
    rewrite.add_argument("project_id")
    rewrite.add_argument("--request-id", required=True)
    video_copy.add_parser("run").add_argument("run_id")
    video_copy.add_parser("cancel").add_argument("run_id")
    try:
        args = parser.parse_args(argv)
        if args.command == 'dependency-cache':
            from .dependency_cache import export_cache
            try:
                mapping=json.loads(Path(args.url_map).read_text(encoding='utf-8')) if args.url_map else None
                result=export_cache(Path(args.data_dir),Path(args.output),url_map=mapping)
            except (OSError,ValueError) as exc:
                raise ToolError('dependency_cache_export_failed',str(exc),2) from None
            print(json.dumps(result,ensure_ascii=False))
            return 0
        if args.command == "diagnostics":
            if args.action == '_write-dump':
                from .diagnostics.native_dump import write_dump
                import psutil
                try:
                    return write_dump(args.root, args.execution_id, int(args.pid), float(args.created), int(args.parent),
                                      int(args.root_pid), float(args.root_created))
                except psutil.AccessDenied:
                    return 5
                except psutil.NoSuchProcess:
                    return 6
                except PermissionError:
                    return 7
                except OSError:
                    return 8
                except Exception:
                    return 4
            if args.action == 'dump-export':
                from .diagnostics.native_dump import export_dump
                from .diagnostics.offline import data_root
                from .diagnostics.quota import QuotaUnavailable
                try:
                    print(json.dumps(export_dump(data_root(), args.execution_id, Path(args.output),
                        acknowledged=args.acknowledge_sensitive)))
                    return 0
                except (ValueError, OSError, QuotaUnavailable):
                    print(json.dumps({'status': 'failed', 'code': 'sensitive_export_failed'}))
                    return 2
            if args.action == 'inspect':
                from .diagnostics.inspect_bundle import inspect_bundle, InspectionError
                try:
                    print(json.dumps(inspect_bundle(Path(args.archive), symbols=args.symbols), ensure_ascii=False))
                    return 0
                except InspectionError as exc:
                    print(json.dumps({'valid': False, 'code': str(exc)}, ensure_ascii=False))
                    return 2
            from .diagnostics.bundle import DiagnosticBundle, BundleError
            from .diagnostics.offline import data_root, run_tool
            try:
                if args.action == "tool":
                    result = run_tool()
                else:
                    output = Path(args.output)
                    if not output.is_absolute():
                        raise BundleError("请选择绝对保存路径。")
                    result = DiagnosticBundle(data_root()).save(output)
                print(json.dumps(result, ensure_ascii=False))
                return 0
            except (BundleError, OSError, ValueError):
                raise ToolError("diagnostics_export_failed", "故障资料未能保存，请检查工作目录、保存位置和磁盘空间。") from None
        if args.command == "serve":
            from .runtime import run_service
            run_service()
            return 0
        if args.command == "desktop":
            from .desktop import main as desktop_main
            return desktop_main() or 0
        if args.command == "mcp":
            from .mcp_server import run
            run(profile=args.tool_profile)
            return 0
        if args.command == "stop":
            from .runtime import stop_service
            print(json.dumps(stop_service(), ensure_ascii=False))
            return 0
        client = WorkbenchClient()
        if args.command == "status":
            value = client.status()
        elif args.command == "reference":
            if args.action == "scenarios":
                value = client.replica_capabilities_get()
            elif args.action.startswith("scenario-"):
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = {"scenario-analyze": client.replica_analyze_local,
                              "scenario-create": client.replica_job_create, "scenario-save": client.replica_draft_save,
                              "scenario-quote": client.replica_quote, "scenario-select": client.replica_result_select}[args.action]
                    value = method(**payload)
                except (OSError, ValueError, TypeError):
                    raise ToolError("invalid_request", "请提供本次场景设置的UTF-8 JSON文件", 2) from None
            elif args.action == "assets":
                value = client.reference_video_replacement_assets_get()
            elif args.action == "get":
                value = client.reference_video_get(args.job_id)
            elif args.action == "generation":
                value = client.reference_video_generation_get(args.job_id)
            elif args.action == "recover":
                value = client.reference_video_generation_recover(args.job_id, args.batch_id)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = client.reference_video_replacement_quote if args.action == "quote" else client.reference_video_generation_submit
                    value = method(**payload)
                except (OSError, ValueError, TypeError):
                    raise ToolError("invalid_request", "请提供包含原任务编号和本次设置的UTF-8 JSON文件", 2) from None
        elif args.command == "tasks":
            if args.action == "get":
                value = client.task_history_get(args.source, args.task_id, args.limit, args.offset)
            else:
                filters = {key: getattr(args, key) for key in ("kind", "model", "since", "until")}
                value = (client.task_history_statistics(args.query, **filters) if args.action == "stats"
                         else client.task_history_list(args.query, args.state, args.limit, args.before, **filters))
        elif args.command == "knowledge":
            value = client.knowledge_list() if args.action == "list" else client.knowledge_get(args.document_id)
        elif args.command == "customer":
            value = client.customer_inquiries_list() if args.action == "list" else client.customer_inquiry_get(args.inquiry_id)
        elif args.command == "workspace":
            value = client.workspace_list()
        elif args.command == "components":
            if args.action == "status":
                value = client.components_status()
            elif args.action == "check":
                value = client.components_check()
            elif args.action == "cancel":
                value = client.component_cancel(args.component_id)
            else:
                value = client.component_prepare(args.component_id)
        elif args.command == "setup":
            if args.action == "status":
                value = client.setup_status()
            elif args.action == "diagnostics":
                value = client.setup_diagnostics()
            elif args.action == "plan":
                value = client.setup_plan(args.scope)
            elif args.action == "cancel":
                value = client.setup_cancel(args.run_id)
            else:
                value = client.setup_start(args.request_id, args.plan_id, args.scope, args.install, args.model_test)
        elif args.command == "content":
            value = client.content_list(args.workspace, args.limit, args.offset, args.status)
        elif args.command == "content-center":
            if args.action == "list":
                value = client.content_center_list(args.limit, args.offset, args.q, args.stage, args.source)
            elif args.action == "get":
                value = client.content_center_get(args.content_id)
            elif args.action == "reviews":
                value = client.content_review_list()
            elif args.action == "review-get":
                value = client.content_review_get(args.review_id)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    methods = {"create": "content_center_create", "import": "content_center_import", "prepare": "content_center_prepare",
                               "publication": "content_publication_add", "metrics": "content_metrics_add",
                               "comment": "content_comment_add", "review-create": "content_review_create",
                               "review-apply": "content_review_apply"}
                    identifiers = {key: getattr(args, key) for key in ("content_id", "publication_id", "review_id")
                                   if hasattr(args, key)}
                    if identifiers.keys() & payload.keys():
                        raise ValueError()
                    value = getattr(client, methods[args.action])(**identifiers, **payload)
                except (OSError, ValueError, TypeError):
                    raise ToolError("invalid_request", "无法读取内容中心 JSON，请检查文件、字段和对象编号", 2) from None
        elif args.command == 'manual-publishing':
            if args.action == 'list': value = client.manual_publishing_plans()
            elif args.action == 'accounts': value = client.manual_publishing_accounts()
            elif args.action == 'get': value = client.manual_publishing_get(args.plan_id)
            elif args.action == 'create': value = client.manual_publishing_create(json.loads(Path(args.input).read_text(encoding='utf-8-sig')))
            else: value = client.manual_publishing_confirm(args.plan_id, args.target_id, json.loads(Path(args.input).read_text(encoding='utf-8-sig')))
        elif args.command == "publishing":
            if args.action == "accounts":
                value = client.publishing_catalog()
            elif args.action == "login":
                value = client.publishing_login(args.platform)
            elif args.action == "login-status":
                value = client.publishing_login_status(args.login_id)
            else:
                value = (client.publishing_history(args.limit, args.offset) if args.action == "history"
                         else client.publishing_batch_get(args.batch_id))
        elif args.command == "ai-edit":
            if args.action == "list":
                value = client.ai_edit_projects_list()
            elif args.action == "effects-context":
                value = client.ai_edit_effects_context(args.project_id)
            elif args.action == "effect-batches":
                value = client.ai_edit_effect_batches_list(args.project_id)
            elif args.action == "effect-batch":
                value = client.ai_edit_effect_batch_get(args.batch_id)
            elif args.action == "effect-batch-cancel":
                value = client.ai_edit_effect_batch_cancel(args.batch_id)
            elif args.action == "effect-job":
                value = client.ai_edit_effect_job_get(args.job_id)
            elif args.action == "effect-job-cancel":
                value = client.ai_edit_effect_job_cancel(args.job_id)
            elif args.action == "effect-job-resume":
                value = client.ai_edit_effect_job_resume(args.job_id)
            elif args.action == "get":
                value = client.ai_edit_project_get(args.project_id)
            elif args.action == "packs":
                value = client.ai_edit_publish_packs(args.project_id)
            elif args.action == "suggest":
                value = client.ai_edit_suggestions(args.project_id)
            elif args.action == "transcription-get":
                value = client.ai_edit_transcription_get(args.project_id, args.job_id)
            elif args.action == "job-get":
                value = client.ai_edit_job_get(args.job_id)
            elif args.action == "job-cancel":
                value = client.ai_edit_job_cancel(args.job_id)
            elif args.action == "alignment-readiness":
                value = client.ai_edit_alignment_readiness(args.project_id)
            elif args.action == "setup-status":
                value = client.ai_edit_alignment_setup_status(**({"capability": args.capability} if args.capability != "alignment" else {}))
            elif args.action == "setup-get":
                value = client.ai_edit_alignment_setup_get(args.run_id)
            elif args.action == "alignment-get":
                value = client.ai_edit_alignment_get(args.project_id, args.job_id)
            elif args.action == "alignment-cancel":
                value = client.ai_edit_alignment_cancel(args.project_id, args.job_id)
            elif args.action == "breaths-auto-get":
                value = client.ai_edit_breaths_auto_get(args.project_id, args.job_id)
            elif args.action == "breaths-auto-cancel":
                value = client.ai_edit_breaths_auto_cancel(args.project_id, args.job_id)
            elif args.action == "talkcraft":
                action = args.talkcraft_action
                if action == "start":
                    try:
                        payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                        if not isinstance(payload, dict):
                            raise ValueError()
                        value = client.ai_edit_talkcraft_start(**payload)
                    except (OSError, ValueError, TypeError):
                        raise ToolError("invalid_request", "包装任务参数须为有效 UTF-8 JSON 对象", 2) from None
                    if args.follow:
                        run = value.get("run") if isinstance(value, dict) else None
                        run_id = run.get("id") if isinstance(run, dict) else None
                        if not isinstance(run_id, str) or not run_id:
                            raise ToolError("invalid_service", "包装任务没有返回任务 ID", 3)
                        print(json.dumps({"kind": "run_started", "run": run}, ensure_ascii=False), flush=True)
                        try:
                            return _follow_ai_edit_talkcraft(client, run_id)
                        except KeyboardInterrupt:
                            print(json.dumps({"kind": "follow_detached", "run_id": run_id}, ensure_ascii=False), flush=True)
                            return 130
                elif action == "runs":
                    value = client.ai_edit_talkcraft_runs(args.project_id, args.limit)
                elif action == "get":
                    value = client.ai_edit_talkcraft_get(args.run_id)
                elif action == "events":
                    value = client.ai_edit_talkcraft_events(args.run_id, args.after, args.limit)
                elif action == "artifacts":
                    value = client.ai_edit_talkcraft_artifacts(args.run_id)
                elif action == "cancel":
                    value = client.ai_edit_talkcraft_cancel(args.run_id)
                elif action == "retry":
                    value = client.ai_edit_talkcraft_retry(args.run_id)
                else:
                    try:
                        return _follow_ai_edit_talkcraft(client, args.run_id, after=args.after)
                    except KeyboardInterrupt:
                        print(json.dumps({"kind": "follow_detached", "run_id": args.run_id}, ensure_ascii=False), flush=True)
                        return 130
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = {
                        "create": client.ai_edit_project_create,
                        "effect-batch-create": client.ai_edit_effect_batch_create,
                        "effect-job-create": client.ai_edit_effect_job_create,
                        "effect-select": client.ai_edit_effect_select,
                        "from-media": client.ai_edit_project_from_media,
                        "transcription-create": client.ai_edit_transcription_create,
                        "transcript-update": client.ai_edit_transcript_update,
                        "model-suggest": client.ai_edit_model_suggestions,
                        "cut": client.ai_edit_cut,
                        "undo": client.ai_edit_undo,
                        "render": client.ai_edit_render,
                        "package": client.ai_edit_package,
                        "publish-generate": client.ai_edit_publish_generate,
                        "publish-save": client.ai_edit_publish_save,
                        "cover-generate": client.ai_edit_cover_generate,
                        "alignment-start": client.ai_edit_alignment_start,
                        "breaths-analyze": client.ai_edit_breaths_analyze,
                        "breaths-apply": client.ai_edit_breaths_apply,
                        "breaths-auto-start": client.ai_edit_breaths_auto_start,
                        "tokens-remove": client.ai_edit_tokens_remove,
                    }[args.action]
                    value = method(**payload)
                except (OSError, ValueError, TypeError, KeyError):
                    raise ToolError("invalid_request", "AI 剪辑参数须为符合接口的 UTF-8 JSON 对象", 2) from None
        elif args.command == "media":
            if args.action == "context":
                value = client.media_context_get(args.creation_id, args.revision)
            elif args.action == "list":
                value = client.media_jobs_list()
            elif args.action == "get":
                value = client.media_job_get(args.job_id)
            elif args.action == "handoffs":
                value = client.media_handoffs_list()
            elif args.action == "handoff-create":
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    value = client.media_handoff_create(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合交接单创建接口的 UTF-8 JSON 对象", 2) from None
            elif args.action == "handoff-get":
                value = client.media_handoff_get(args.handoff_id)
            elif args.action == "preflight":
                value = client.media_preflight()
            elif args.action == "download-create":
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    value = client.video_download_create(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须包含 request_id 和 source_input", 2) from None
            elif args.action == "download-list":
                value = client.video_download_list()
            elif args.action == "download-get":
                value = client.video_download_get(args.job_id)
            elif args.action == "download-cancel":
                value = client.video_download_cancel(args.job_id)
            elif args.action == "download-retry":
                value = client.video_download_retry(args.job_id, args.request_id)
            elif args.action == "source-get":
                value = client.video_source_get(args.source_id)
            elif args.action == "source-import":
                value = client.video_source_import(args.request_id, args.file_path)
            elif args.action == "source-text-create":
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    value = client.video_source_text_create(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须包含 source_id、request_id、text，可选 base_text_id", 2) from None
            elif args.action == "source-delete-file":
                value = client.video_source_file_delete(args.source_id, confirm=args.confirm)
            elif args.action == "asr-status":
                value = client.video_asr_status()
            elif args.action == "transcription-create":
                value = client.video_transcription_create(args.source_id, args.request_id)
            elif args.action == "transcription-get":
                value = client.video_transcription_get(args.source_id, args.job_id)
            elif args.action == "transcription-cancel":
                value = client.video_transcription_cancel(args.source_id, args.job_id)
            elif args.action == "handoff-update":
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    value = client.media_handoff_update(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合交接单接口的 UTF-8 JSON 对象", 2) from None
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = client.media_result_import
                    value = method(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合媒体接口的 UTF-8 JSON 对象", 2) from None
        elif args.command == "avatar-scenes":
            if args.action in ("capabilities", "list", "catalog", "refresh-catalog"):
                value = {"capabilities": client.avatar_scenes_capabilities, "list": client.avatar_scenes_list,
                         "catalog": client.avatar_styles_catalog, "refresh-catalog": client.avatar_styles_refresh}[args.action]()
            elif args.action in ("get", "recover", "cancel"):
                value = {"get": client.avatar_scenes_get, "recover": client.avatar_scenes_recover,
                         "cancel": client.avatar_scenes_cancel}[args.action](args.batch_id)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    value = {"quote": client.avatar_scenes_quote, "submit": client.avatar_scenes_submit,
                             "save": client.avatar_scenes_save}[args.action](**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为人物图片生成的JSON对象；提交须包含用户确认的积分", 2) from None
        elif args.command == "cloud":
            if args.action in ("context", "jobs", "speech-requests"):
                method = {"context": client.cloud_context_get,
                          "jobs": client.cloud_jobs_list, "speech-requests": client.cloud_speech_requests_get}[args.action]
                value = method()
            elif args.action == "get":
                value = client.cloud_job_get(args.job_id)
            elif args.action == "speech-cancel":
                value = client.cloud_speech_cancel(args.request_id)
            elif args.action == "retry-assembly":
                value = client.cloud_assembly_retry(args.job_id)
            elif args.action == "preparation":
                value = client.cloud_preparation_get(args.preparation_id)
            elif args.action == "preparation-control":
                value = client.cloud_preparation_control(args.preparation_id, args.control_action)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    if args.action == "prepare":
                        value = client.cloud_preparation_start(args.kind, **payload)
                        print(json.dumps(value, ensure_ascii=False))
                        return 0
                    method = {"speech-recover": client.cloud_speech_recover, "speech-confirm": client.cloud_speech_confirm, "asset-register": client.cloud_asset_register, "quote": client.cloud_quote_create, "retry-photo-quote": client.cloud_photo_retry_quote,
                              "start": client.cloud_job_start, "confirm-billing": client.cloud_billing_confirm,
                              "template-save": client.cloud_avatar_template_save}[args.action]
                    value = method(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合云端接口的 UTF-8 JSON 对象；生成必须确认报价积分", 2) from None
        elif args.command == "production":
            if args.action == "effects":
                value = client.production_edit_effects_list()
            elif args.action == "edit-batches":
                value = client.production_edit_batches_list(args.project_id)
            elif args.action == "edit-batch":
                value = client.production_edit_batch_get(args.batch_id)
            elif args.action == "edit-batch-cancel":
                value = client.production_edit_batch_cancel(args.batch_id)
            elif args.action == "presets":
                value = client.production_presets_list()
            elif args.action == "preset":
                value = client.production_preset_get(args.preset_id)
            elif args.action == "runs":
                value = client.production_runs_list(args.project_id)
            elif args.action == "run":
                value = client.production_run_get(args.run_id)
            elif args.action == "delivery":
                value = client.production_delivery_export(args.project_id, args.output)
            elif args.action in ("context", "publish-input", "refresh-video"):
                method = {"context": client.production_workspace_get, "publish-input": client.production_publish_input,
                          "refresh-video": client.production_refresh_video}[args.action]
                value = method(args.project_id)
            elif args.action == "jobs":
                value = client.production_jobs_list(args.project_id)
            elif args.action in ("get", "cancel", "recover", "resume-edit", "agent-context"):
                method = {"get": client.production_job_get, "cancel": client.production_job_cancel, "recover": client.production_job_recover,
                          "resume-edit": client.production_edit_resume, "agent-context": client.production_context_get}[args.action]
                value = method(args.job_id)
            elif args.action == "assets":
                value = client.production_assets_get()
            elif args.action == "asset-import":
                value = client.production_asset_import(args.kind, args.name, args.file)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = {"create": client.production_job_create, "edit-batch-create": client.production_edit_batch_create, "select": client.production_select,
                              "preset-create": client.production_preset_create, "preset-update": client.production_preset_update,
                              "preset-archive": client.production_preset_archive, "run-create": client.production_run_create,
                              "run-action": client.production_run_action,
                              "metadata": client.production_metadata_update, "voice-sample": client.production_voice_sample,
                              "submit": client.production_result_submit}[args.action]
                    value = method(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合制作接口的 UTF-8 JSON 对象", 2) from None
        elif args.command == "writing":
            if args.action == "templates":
                value = client.prompt_templates_list(args.category)
            elif args.action == "reviews":
                value = client.copy_review_list(args.project_id)
            elif args.action in ("review", "cancel", "context"):
                method = {"review": client.copy_review_get, "cancel": client.copy_review_cancel,
                          "context": client.copy_review_context_get}[args.action]
                value = method(args.review_id)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    if args.action.startswith("template-"):
                        value = client.prompt_template_write(args.action.removeprefix("template-"), payload)
                    else:
                        method = {"create": client.copy_review_create, "submit": client.copy_review_result_submit,
                                  "adopt": client.copy_review_adopt}[args.action]
                        value = method(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须符合写稿契约的UTF-8 JSON对象", 2) from None
        elif args.command == "learning":
            if args.action == "templates":
                value = client.learning_templates()
            elif args.action == "brains":
                value = client.learning_brain_list()
            elif args.action == "brain":
                value = client.learning_brain_get(args.brain_id)
            elif args.action == "runs":
                value = client.learning_run_list(args.kind, args.brain_id, args.limit, args.before)
            elif args.action in ("run", "cancel", "context"):
                method = {"run": client.learning_run_get, "cancel": client.learning_run_cancel,
                          "context": client.learning_context_get}[args.action]
                value = method(args.run_id)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = {"brain-create": client.learning_brain_create, "brain-update": client.learning_brain_update,
                              "brain-archive": client.learning_brain_archive, "create": client.learning_run_create,
                              "sample": client.learning_sample_read, "submit": client.learning_result_submit,
                              "discover": client.learning_sources_discover, "browser-open": client.learning_browser_open,
                              "adopt": client.learning_candidate_adopt}[args.action]
                    value = method(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合学习对标契约的 UTF-8 JSON 对象", 2) from None
        elif args.command == "video-copy":
            if args.action == "list":
                value = client.video_copy_projects_list()
            elif args.action == "get":
                value = client.video_copy_project_get(args.project_id)
            elif args.action == "run":
                value = client.video_copy_run_get(args.run_id)
            elif args.action == "cancel":
                value = client.video_copy_run_cancel(args.run_id)
            elif args.action == "rewrite":
                value = client.video_copy_rewrite_start(args.project_id, args.request_id)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = {"create": client.video_copy_project_create,
                              "manual-create": client.video_copy_manual_project_create,
                              "script-save": client.video_copy_script_save,
                              "inputs": client.video_copy_inputs_update}[args.action]
                    value = method(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合对标视频写稿接口的 UTF-8 JSON 对象", 2) from None
        elif args.command == "creation":
            if args.action == "list":
                value = client.creation_list()
            elif args.action == "get":
                value = client.creation_get(args.creation_id)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = {"topics": client.creation_topics_submit, "material": client.creation_material_add,
                              "draft": client.creation_draft_submit}[args.action]
                    value = method(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合创作接口的 UTF-8 JSON 对象", 2) from None
        elif args.command == "creator":
            if args.action == "context":
                value = client.creator_context_get(args.task, args.workspace, args.report)
            elif args.action == "interview":
                value = client.creator_interview_get(args.id)
            elif args.action == "start":
                value = client.creator_interview_start(args.request_id)
            elif args.action == "plan":
                value = client.creator_plan_get()
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = client.creator_interview_checkpoint if args.action == "checkpoint" else client.creator_plan_draft_submit
                    value = method(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合续访/计划契约的 UTF-8 JSON 对象", 2) from None
        elif args.command == "profile":
            if args.action == "get":
                value = client.ip_profile_get()
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    value = client.ip_profile_draft_submit(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "草稿文件须为有效 UTF-8 JSON 对象，包含 request_id、base_version、fields", 2) from None
        elif args.command == "discovery":
            if args.action == "get":
                value = client.benchmark_discovery_get(args.discovery_id)
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    value = client.benchmark_discovery_submit(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为包含 discovery_id 和搜索结果的 UTF-8 JSON 对象", 2) from None
        elif args.command == "benchmark":
            if args.action == "list":
                value = client.benchmark_list()
            elif args.action == "reports":
                value = client.benchmark_report_list()
            else:
                try:
                    payload = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
                    if not isinstance(payload, dict):
                        raise ValueError()
                    method = client.benchmark_source_update if args.action == "update" else client.benchmark_report_submit
                    value = method(**payload)
                except (OSError, ValueError, TypeError, AttributeError):
                    raise ToolError("invalid_request", "文件须为符合对标接口的 UTF-8 JSON 对象", 2) from None
        else:
            value = client.job_get(args.job_id)
        print(json.dumps(value, ensure_ascii=False))
        return 0
    except ToolError as exc:
        print(json.dumps(exc.as_dict(), ensure_ascii=False))
        return exc.exit_code
    except RuntimeError as exc:
        print(json.dumps({"error": {"code": "runtime_error", "message": str(exc)}}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
