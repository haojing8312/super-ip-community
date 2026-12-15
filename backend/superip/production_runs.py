"""Durable, user-authorized single-item orchestration over production actions.

This module never renders media, calls a model directly, or publishes.
Automatic quotations use the same guarded cloud service as the UI.
Every child is submitted through the same guarded production service as the UI.
"""
from __future__ import annotations
from .ai_policies import capture as capture_policy, scope as policy_scope

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import threading
import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from typing import Literal

from .business_number_store import assign_number
from .cloud_media import CloudMediaError, _points
from .media_runner import MediaFailure
from .speech_controls import speech_profile, speech_values, validate_speech_controls
from .creator import RequestId, timestamp
from .ip_profile import StrictInput, encoded
from .production import production_project_busy

ACTIVE = {"running", "paused", "waiting_confirmation", "interrupted"}
TERMINAL_JOBS = {"succeeded", "failed", "cancelled", "interrupted", "reconciliation_required"}
SOURCE_CHANGES = {"input_changed", "asset_changed", "preset_asset_changed", "stale_input",
                  "source_not_current", "revision_not_approved", "version_conflict"}
AUTH_ERRORS = {"invalid_session", "account_disabled", "login_required", "unauthenticated",
               "agent_session_changed", "session_changed", "session_unavailable"}


class RunCreate(StrictInput):
    fee_policy: Literal["confirm_each", "automatic"] = "confirm_each"
    request_id: RequestId
    project_id: str = Field(min_length=1, max_length=128)
    preset_id: str = Field(min_length=1, max_length=128)
    preset_version: int = Field(ge=1)
    expected_creation_version: int = Field(ge=1)
    execution: Literal["local", "cloud"]


class RunVersion(StrictInput):
    expected_version: int = Field(ge=1)


class RunApproval(RunVersion):
    quote_id: str = Field(min_length=1, max_length=128)
    accepted_points: str | int | float


def _safe(value):
    if isinstance(value, dict):
        return {key: _safe(item) for key, item in value.items()
                if not key.startswith("_") and key not in {"path", "font_path", "output_path", "config"}}
    if isinstance(value, list):
        return [_safe(item) for item in value]
    return value


def _step(run):
    return next((item for item in run["steps"] if item["status"] != "succeeded"), None)


def _finished(run, kind):
    return next((item for item in run["steps"] if item["kind"] == kind and item["status"] == "succeeded"), None)


def _guard(creation):
    return {key: creation[key] for key in ("id", "version", "revision", "source_hash")}


def _new_step(run_id, kind, attempt=1):
    return {"kind": kind, "status": "pending", "job_id": None, "attempt": attempt,
            "request_id": f"run:{run_id}:{kind}:{attempt}", "error": None}


def _cloud_result_pending(run, item, job):
    return (run["execution"] == "cloud" and item["kind"] in {"narration", "avatar"}
            and job["status"] == "failed" and _unresolved_remote(job))


def _unresolved_remote(job):
    return (job.get("recovery_required") is True or job["status"] == "reconciliation_required" or
            (job["status"] == "failed" and job.get("execution") == "cloud"
             and (job.get("cloud_job_id") or job.get("remote_job_id"))
             and (job.get("error") or {}).get("code") != "cloud_generation_failed"))


def _hold_cloud_result(run, item, job):
    failure = {"code": "cloud_result_pending", "message": "原云端任务的结果尚未取回或核实。继续时只恢复原任务，不重新生成或重新确认费用。"}
    item.update(status=job["status"], error=job.get("error") or failure)
    run.update(status="interrupted", paused_reason="cloud_result_pending", error=failure, quote_input=None)


class ProductionRunManager:
    def __init__(self, app, error, *, poll_interval=2):
        self.app, self.error, self.poll_interval = app, error, poll_interval
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.wake = threading.Event()
        self.worker = None
        self.schema_store = None
        self.submitting = set()
        self.quoting = set()
        self.quote_retry_delays = (2, 4, 8)

    @property
    def store(self):
        store = self.app.state.store
        with self.lock:
            if self.schema_store is not store:
                with store.transaction() as db:
                    db.executescript("""
                        CREATE TABLE IF NOT EXISTS production_runs (
                            id TEXT PRIMARY KEY,user_id TEXT NOT NULL,project_id TEXT NOT NULL,
                            request_id TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL,
                            UNIQUE(user_id,request_id));
                        CREATE UNIQUE INDEX IF NOT EXISTS production_runs_active_project
                            ON production_runs(user_id,project_id)
                            WHERE status IN ('running','paused','waiting_confirmation','interrupted','queued','scheduled');
                        CREATE TABLE IF NOT EXISTS production_run_approvals (
                            user_id TEXT NOT NULL,quote_id TEXT NOT NULL,run_id TEXT NOT NULL,
                            kind TEXT NOT NULL,attempt INTEGER NOT NULL,value TEXT NOT NULL,
                            PRIMARY KEY(user_id,quote_id));
                        CREATE TABLE IF NOT EXISTS workflow_current_runs (
                            user_id TEXT NOT NULL,project_id TEXT NOT NULL,run_id TEXT NOT NULL,
                            PRIMARY KEY(user_id,project_id));
                        CREATE TABLE IF NOT EXISTS workflow_publications (
                            user_id TEXT NOT NULL,run_id TEXT NOT NULL,batch_id TEXT NOT NULL,
                            PRIMARY KEY(user_id,run_id,batch_id));
                    """)
                self.schema_store = store
        return store

    @property
    def actions(self):
        return self.app.state.production_actions

    @property
    def presets(self):
        if not hasattr(self.app.state, "production_presets"):
            from .production_presets import get_production_presets
            return get_production_presets(self.app, self.error)
        return self.app.state.production_presets

    def _read(self, user, identifier, db=None):
        query = "SELECT value,request_id FROM production_runs WHERE id=? AND user_id=?"
        row = db.execute(query, (identifier, user)).fetchone() if db is not None else self.store.one(query, (identifier, user))
        if not row:
            raise self.error(404, "not_found", "制作流程不存在或不属于当前账号")
        value = json.loads(row["value"])
        value.setdefault("request_id", row["request_id"])
        return value

    def _save(self, db, user, run):
        run["version"] += 1
        run["updated_at"] = timestamp()
        db.execute("UPDATE production_runs SET status=?,value=? WHERE id=? AND user_id=?",
                   (run["status"], encoded(run), run["id"], user))

    def _exclusive(self, db, user, project_id, excluding=""):
        row = db.execute("SELECT id FROM production_runs WHERE user_id=? AND project_id=? "
                         "AND status IN ('running','paused','waiting_confirmation','interrupted','queued','scheduled') AND id<>?",
                         (user, project_id, excluding)).fetchone()
        if row:
            raise self.error(409, "run_active", "这项内容已有未结束的制作流程，请先继续或处理原流程")

    def _production_busy(self, context, allowed=(), allowed_requests=()):
        if any((job.get("status") in {"queued", "running"} or _unresolved_remote(job)) and job.get("id") not in allowed and job.get("request_id") not in allowed_requests
               for job in context.get("jobs", [])):
            raise self.error(409, "production_busy", "这项内容仍有已提交的制作任务，请等待完成或核对原任务后再开始")

    def _reconcile_closed_submissions(self, user, project_id):
        # Cancellation stops the controller, not a submission already in flight.
        # A local request lookup establishes whether that invocation committed.
        rows = self.store.all("SELECT id,value FROM production_runs WHERE user_id=? AND project_id=? "
                              "AND status IN ('cancelled','stale','failed')", (user, project_id))
        for row in rows:
            closed = json.loads(row["value"])
            for item in closed["steps"]:
                if item["status"] != "submitting" or item.get("job_id"):
                    continue
                with self.lock:
                    if (user, closed["id"]) in self.submitting:
                        raise self.error(409, "submission_pending", "原流程的提交仍在核对，请稍后再开始新流程")
                found = self.actions.find(user, item["request_id"])["job"]
                with self.lock, self.store.transaction() as db:
                    current = self._read(user, closed["id"], db)
                    step = next(part for part in current["steps"] if part["request_id"] == item["request_id"])
                    if step["status"] == "submitting" and not step.get("job_id"):
                        step.update(status=found["status"] if found else "cancelled", job_id=found["id"] if found else None)
                        self._save(db, user, current)
                if found and (found["status"] in {"queued", "running"} or _unresolved_remote(found)):
                    raise self.error(409, "production_busy", "已结束流程的原任务仍在执行或核对，请勿重复生成")

    def recover(self, *, start_worker=True):
        with self.lock, self.store.transaction() as db:
            for row in db.execute("SELECT user_id,value FROM production_runs WHERE status='running'").fetchall():
                run = json.loads(row["value"])
                run.update(status="interrupted", paused_reason="service_restart",
                           error={"code": "service_restart", "message": "服务已重启。继续后复用成功步骤，并核对原云端任务。"})
                self._save(db, row["user_id"], run)
        self.stopping.clear()
        if start_worker and (not self.worker or not self.worker.is_alive()):
            self.worker = threading.Thread(target=self._loop, name="superip-production-runs", daemon=True)
            self.worker.start()

    def shutdown(self, timeout=120):
        self.stopping.set(); self.wake.set()
        with self.lock, self.store.transaction() as db:
            for row in db.execute("SELECT user_id,value FROM production_runs WHERE status='running'").fetchall():
                run = json.loads(row["value"])
                run.update(status="interrupted", paused_reason="service_restart",
                           error={"code": "service_restart", "message": "制作流程已停止推进，已提交的云端任务仍可能继续生成。"})
                self._save(db, row["user_id"], run)
        if self.worker:
            self.worker.join(timeout)
        return not self.worker or not self.worker.is_alive()

    def _loop(self):
        while not self.stopping.is_set():
            self.wake.clear()
            self.tick()
            self.wake.wait(self.poll_interval)

    def tick(self):
        """One bounded scheduler pass; useful with controlled production adapters."""
        for row in self.store.all("SELECT id,user_id FROM production_runs WHERE (status='running' OR (status='waiting_confirmation' AND json_extract(value,'$.fee_policy')='automatic')) AND COALESCE(json_extract(value,'$.schema_version'),1)<>2 ORDER BY rowid LIMIT 100"):
            if self.stopping.is_set():
                break
            try:
                self._advance(row["user_id"], row["id"])
            except Exception as exc:
                self._problem(row["user_id"], row["id"], exc)

    def _public_run(self, user, run):
        run["recovery_available"] = False
        if run["status"] in {"cancelled", "stale"}:
            # Read-only local lookup: ending a controller does not hide a late
            # child result and must not resume remote work as a side effect.
            for item in run["steps"]:
                if item["status"] in {"submitting", "queued", "running", "failed", "reconciliation_required"}:
                    found = self.actions.find(user, item["request_id"])["job"]
                    if found:
                        item.update(job_id=found["id"], status=found["status"], error=found.get("error"))
                        if _unresolved_remote(found): run["recovery_available"] = True
        return _safe(run)

    def get(self, user, identifier):
        return self._public_run(user, self._read(user, identifier))

    def execution(self, user, identifier):
        from .workflow_execution import execution_view
        with self.store.transaction() as db:
            return execution_view(db, user, self._read(user, identifier, db))

    def executions(self, user, project_id=None):
        return [self.execution(user, run["id"]) for run in self.listing(user, project_id)]

    def takeover(self, user, identifier, version):
        def apply(db, run):
            if run.get('_start_plan') and not run.get('_schedule_started_at'):
                raise self.error(409, 'schedule_not_started', '请先从任务总览查看或调整开始时间')
            if run["status"] in {"cancelled", "stale", "completed"}:
                raise self.error(409, "run_closed", "这项制作流程已结束，已有结果仍可查看")
            if (user, identifier) in self.submitting or any(part["status"] == "submitting" and not part.get("job_id") for part in run["steps"]):
                raise self.error(409, "submission_pending", "正在确认已提交的任务，请稍后再转为逐步制作")
            if run.get("control_mode") == "manual":
                return
            run.update(control_mode="manual", control_version=run.get("control_version", 1) + 1,
                       status="paused", paused_reason="manual_takeover", quote_input=None, error=None)
            from .workflow_execution_control import stop_branches
            stop_branches(db, user, run)
            identifiers = {attempt.get("job_id") for part in run["steps"] for attempt in [part, *part.get("_attempt_history", [])] if attempt.get("job_id")}
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "production_edit_batches" in tables:
                for row in db.execute("SELECT id,value FROM production_edit_batches WHERE user_id=? AND project_id=?", (user, run["project_id"])).fetchall():
                    batch = json.loads(row["value"])
                    if batch.get("source_job_id") not in identifiers:
                        continue
                    batch["_submission_status"] = "cancelled"
                    batch["_workflow_stop"] = True
                    identifiers.update(child["job_id"] for child in batch.get("children", []) if child.get("job_id"))
                    db.execute("UPDATE production_edit_batches SET value=? WHERE id=? AND user_id=?", (encoded(batch), row["id"], user))
            if "production_cover_batches" in tables:
                for row in db.execute("SELECT id,value FROM production_cover_batches WHERE user_id=?", (user,)).fetchall():
                    batch = json.loads(row["value"])
                    if batch.get("project_id") != run["project_id"] or not any((item.get("_payload") or {}).get("source_job_id") in identifiers for item in batch.get("items", [])):
                        continue
                    batch["cancel_requested"] = True
                    identifiers.update(item["job_id"] for item in batch.get("items", []) if item.get("job_id"))
                    db.execute("UPDATE production_cover_batches SET value=? WHERE id=? AND user_id=?", (encoded(batch), row["id"], user))
            # The production callback and takeover share the same DB transaction
            # lock. A late completion can archive output but cannot adopt it.
            for job_id in identifiers:
                row = db.execute("SELECT value FROM production_jobs WHERE id=? AND user_id=?", (job_id, user)).fetchone()
                if row:
                    job = json.loads(row[0])
                    job["_workflow_detached"] = True
                    db.execute("UPDATE production_jobs SET value=? WHERE id=? AND user_id=?", (encoded(job), job["id"], user))
        self._change(user, identifier, version, apply, stop_publication="pause")
        return self.get(user, identifier)

    def listing(self, user, project_id=None):
        rows = self.store.all("SELECT value,request_id FROM production_runs WHERE user_id=?"
                              + (" AND project_id=?" if project_id else "") + " ORDER BY rowid DESC LIMIT 100",
                              (user, project_id) if project_id else (user,))
        items = []
        for row in rows:
            value = json.loads(row["value"])
            value.setdefault("request_id", row["request_id"])
            items.append(self._public_run(user, value))
        return items

    def _check_session(self, run):
        if run.get("_session_stamp") != self.actions.session_stamp():
            raise self.error(401, "session_changed", "流程所属登录会话已变化，请登录原账号后继续")

    def _context(self, user, run):
        self._check_session(run)
        context = self.actions.context(user, run["project_id"])
        self._check_session(run)
        current = context.get("creation")
        if (not current or not current.get("approved") or _guard(current) != _guard(run["_creation"])):
            raise self.error(409, "input_changed", "口播稿或确认版本已变化，流程停止推进，已有结果仍保留")
        self.presets.validate_snapshot(user, run["preset_snapshot"])
        selected = context["workspace"]["selected"]
        for item in run["steps"]:
            if item["status"] == "succeeded" and selected.get(item["kind"]) != item["job_id"]:
                raise self.error(409, "source_not_current", "已选用的制作结果发生变化，请核对当前选择后重新开始流程")
        return context

    def create(self, user, body: RunCreate, *, authorize_start=False):
        inputs = body.model_dump(exclude={"request_id"})
        if body.fee_policy == "confirm_each":
            inputs.pop("fee_policy", None)
        payload = encoded(inputs)
        old = self.store.one("SELECT payload,value FROM production_runs WHERE user_id=? AND request_id=?", (user, body.request_id))
        if old:
            if old["payload"] != payload:
                raise self.error(409, "idempotency_conflict", "请求编号已用于其他制作流程输入")
            previous = json.loads(old["value"])
            previous.setdefault("request_id", body.request_id)
            return _safe(previous)
        stamp = self.actions.authorize(user)
        preset = self.presets.snapshot(user, body.preset_id, body.preset_version)
        if preset["options"]["avatar"].get("mode") == "narration":
            raise self.error(409, "new_workflow_required", "无数字人预设请从爆款流水线的一键成片使用。")
        narration = preset["options"]["narration"]
        if body.execution == "local" and narration.get("model_code") not in {None, "provider-default"}:
            raise self.error(409, "unsupported_model", "这个制作预设使用云端声音模型，请切换到云端生成，或选择使用本机声音模型的预设")
        if body.execution == "cloud":
            try:
                profile = (self.app.state.cloud_workbench.resolve_speech_model(user, narration["model_code"])
                           if narration.get("model_code") not in {None, "provider-default"} else speech_profile("cloud"))
                validate_speech_controls(profile, text="", **{key: value for key, value in speech_values(narration).items() if key != "model_code"})
            except (CloudMediaError, MediaFailure) as exc:
                raise self.error(409, "unsupported_cloud_speech_controls", exc.message) from None
        if stamp != self.actions.session_stamp():
            raise self.error(409, "session_changed", "登录状态已变化，请重新开始制作")
        context = self.actions.context(user, body.project_id)
        self._production_busy(context)
        self._reconcile_closed_submissions(user, body.project_id)
        creation = context.get("creation")
        if not creation or not creation.get("approved"):
            raise self.error(409, "revision_not_approved", "请先确认当前最新口播稿")
        if creation["version"] != body.expected_creation_version:
            raise self.error(409, "version_conflict", "稿件已有新版本，请重新读取后开始制作")
        identifier = str(uuid.uuid4())
        kinds = ["narration", "avatar"] + (["captions"] if preset["options"]["subtitles"]["enabled"] else []) + ["edit", "cover"]
        for kind in kinds:
            if body.execution == "cloud" and kind in {"narration", "avatar"}:
                continue
            capability = context.get("capabilities", {}).get(kind, {})
            if kind == "cover" and preset["options"]["cover"].get("engine") == "codebuddy" and not capability.get("ai_available"):
                raise self.error(409, "production_unavailable", "AI 封面需要安装并登录 WorkBuddy，请先检查设置")
            if capability.get("available", capability.get("configured")) is False:
                label = {"narration": "配音", "avatar": "数字人", "captions": "字幕", "edit": "剪辑", "cover": "封面"}[kind]
                raise self.error(409, "production_unavailable", f"{label}步骤的本机环境未准备，请先检查制作设置")
        avatar_kind = preset["asset_refs"]["avatar"]["kind"]
        avatar_settings = preset["options"]["avatar"]
        if avatar_kind == "avatar_image" and body.execution != "cloud":
            raise self.error(409, "cloud_required", "图片数字人需要云端生成，请切换生成方式")
        if body.execution == "cloud" and len(avatar_settings.get("shots") or []) > 1:
            raise self.error(409, "multi_shot_unsupported", "云端暂不支持多镜头，请选择本机生成或单形象")
        avatar_operation = "lip_sync"
        if body.execution == "cloud":
            capabilities = self.app.state.cloud_media.capabilities(user)
            enabled = lambda name: capabilities.get("enabled", False) and capabilities.get("operations", {}).get(name, {}).get("enabled", False)
            if avatar_kind == "avatar_image":
                quality = avatar_settings.get("quality")
                avatar_operation = "photo_avatar" if quality == "advanced" else "economy_avatar" if quality == "economy" or enabled("economy_avatar") else "photo_avatar"
            elif enabled("economy_avatar"):
                avatar_operation = "economy_avatar"
            if not enabled(avatar_operation):
                raise self.error(409, "avatar_unavailable", "当前数字人生成方式暂不可用，请检查设置后重试")
        now = timestamp()
        run = {"_ai_policy_snapshot": capture_policy(), "id": identifier, "request_id": body.request_id, "version": 1, "project_id": body.project_id,
               "creation": {key: creation[key] for key in ("id", "version", "revision", "title")},
               "preset_snapshot": deepcopy(preset), "execution": body.execution,
               "fee_policy": "automatic" if authorize_start else body.fee_policy, "status": "running",
               "stage": "narration", "steps": [_new_step(identifier, kind) for kind in kinds],
               "quote_input": None, "error": None, "paused_reason": None,
               "created_at": now, "updated_at": now, "_creation": deepcopy(creation), "_session_stamp": stamp, "_avatar_operation": avatar_operation}
        if getattr(getattr(self.app.state, "publishing", None), "manual_only", False):
            run["_organize_manual_copy"] = True
        content_center = None
        if hasattr(self.app.state, "media"):
            from .content_center import ContentCenterService
            content_center = getattr(self.app.state, "content_center", None) or ContentCenterService(self.store, self.app.state.media)
        with self.lock, self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload,value FROM production_runs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise self.error(409, "idempotency_conflict", "请求编号已用于其他制作流程输入")
                previous = json.loads(old["value"])
                previous.setdefault("request_id", body.request_id)
                return _safe(previous)
            if stamp != self.actions.session_stamp():
                raise self.error(409, "session_changed", "登录状态已变化，请重新开始制作")
            self._exclusive(db, user, body.project_id)
            # Context is intentionally bounded. Recheck every outstanding local
            # child under the creation transaction, including older remote jobs
            # whose failed local receipt is not a confirmed provider failure.
            if production_project_busy(db, user, body.project_id):
                raise self.error(409, "production_busy", "这项内容仍有已提交的制作任务，请等待完成或核对原任务后再开始")
            assign_number(db, "production_runs", user, run)
            db.execute("INSERT INTO production_runs VALUES(?,?,?,?,?,?,?)",
                       (identifier, user, body.project_id, body.request_id, payload, "running", encoded(run)))
            db.execute("INSERT INTO workflow_current_runs VALUES(?,?,?) ON CONFLICT(user_id,project_id) DO UPDATE SET run_id=excluded.run_id",
                       (user, body.project_id, identifier))
            if content_center:
                content_center.bind_workflow(db, user, body.project_id, identifier, creation)
        self.wake.set()
        return _safe(run)

    def _change(self, user, identifier, version, operation, *, stop_publication=None):
        with self.lock:
            original = self._read(user, identifier)
            if original["version"] != version:
                raise self.error(409, "version_conflict", "制作流程状态已变化，请刷新后重试")
            if stop_publication:
                self._stop_publication(user, original, stop_publication)
            with self.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                run = self._read(user, identifier, db)
                if run["version"] != version:
                    raise self.error(409, "version_conflict", "制作流程状态已变化，请刷新后重试")
                operation(db, run)
                self._save(db, user, run)
        self.wake.set()
        return _safe(run)

    def _stop_publication(self, user, run, action):
        identifier = run.get("_publishing_batch_id") or (run.get("_commands", {}).get("publishing") or {}).get("id")
        service = getattr(self.app.state, "publishing", None)
        if not identifier or service is None:
            return
        batch = service.get(user, identifier)
        if any(target.get("status") in {"draft", "queued"} for target in batch.get("targets", [])) and batch["status"] != "draft":
            try:
                service.queue.control(user, identifier, action, batch["version"])
            except Exception as exc:
                raise self.error(getattr(exc, "status", 409), getattr(exc, "code", "publication_control_pending"),
                                 "正在确认平台已接收的任务，请稍后再停止后续发布") from None

    def pause(self, user, identifier, version):
        def apply(db, run):
            if run["status"] not in {"running", "waiting_confirmation"}:
                raise self.error(409, "run_not_running", "当前流程不能暂停")
            run.update(_paused_from=run["status"], status="paused", paused_reason="user_paused")
            run["control_version"] = run.get("control_version", 1) + 1
            from .workflow_execution_control import stop_branches
            stop_branches(db, user, run)
        return self._change(user, identifier, version, apply, stop_publication="pause")

    def cancel(self, user, identifier, version):
        def apply(db, run):
            if run["status"] == "completed":
                raise self.error(409, "run_completed", "这项制作流程已经完成")
            run.update(status="cancelled", paused_reason="user_cancelled", quote_input=None,
                       error=None)
            run["control_version"] = run.get("control_version", 1) + 1
            from .workflow_execution_control import stop_branches
            stop_branches(db, user, run)
        return self._change(user, identifier, version, apply, stop_publication="cancel")

    def resume(self, user, identifier, version):
        stamp = self.actions.authorize(user)
        original = self._read(user, identifier)
        if original.get("schema_version") == 2:
            return self.app.state.workflow_automation.resume(user, identifier, {"expected_version": version})
        if original["version"] != version or original["status"] not in {"paused", "interrupted", "cancelled", "stale"}:
            raise self.error(409, "version_conflict", "制作流程状态已变化，请刷新后继续")
        if original["status"] in {"cancelled", "stale"}:
            return self._recover_ended(user, original, version, stamp)
        if original.get("control_mode") == "manual":
            return self._resume_manual(user, original, version, stamp)
        original["_session_stamp"] = stamp
        context = self._context(user, original)
        item = _step(original)
        self._production_busy(context, [item["job_id"]] if item and item.get("job_id") else [],
                              [item["request_id"]] if item and item["status"] == "submitting" else [])
        recovery = None
        if item and (item["status"] == "reconciliation_required" or original.get("paused_reason") == "cloud_result_pending"):
            recovery = self.actions.recover(user, item["job_id"])["job"]
            if recovery.get("id") != item["job_id"]:
                raise self.error(409, "source_not_current", "恢复结果与原云端任务不一致")
        def apply(db, run):
            if run["status"] not in {"paused", "interrupted"}:
                raise self.error(409, "run_not_paused", "当前流程无需继续")
            self._exclusive(db, user, run["project_id"], run["id"])
            if recovery and recovery["status"] == "reconciliation_required":
                _step(run).update(status="reconciliation_required", error=recovery.get("error"))
                run.update(status="interrupted", paused_reason="reconciliation_required", _session_stamp=stamp,
                           error={"code": "reconciliation_required", "message": "原云端任务仍待管理员核对，已保留原请求与积分状态。"})
                return
            if recovery and _cloud_result_pending(run, _step(run), recovery):
                _hold_cloud_result(run, _step(run), recovery)
                run["_session_stamp"] = stamp
                return
            if recovery and recovery["status"] == "failed":
                _step(run).update(status="failed", error=recovery.get("error"))
                run.update(status="failed", paused_reason=None, error=recovery.get("error"), _session_stamp=stamp)
                return
            if recovery:
                _step(run).update(status="queued", error=None)
            run["_restart_interrupted"] = run.get("paused_reason") == "service_restart"
            run.update(status="running", paused_reason=None, error=None, _session_stamp=stamp)
            run.update(control_mode="automatic", control_version=run.get("control_version", 1) + 1)
        return self._change(user, identifier, version, apply)

    def _resume_manual(self, user, original, version, stamp, *, expected_workspace_version=None, expected_creation_version=None):
        """Explicitly adopt the user's repaired, current dependency chain."""
        context = self.actions.context(user, original["project_id"])
        if ((expected_workspace_version is not None and context["workspace"]["version"] != expected_workspace_version)
                or (expected_creation_version is not None and (context.get("creation") or {}).get("version") != expected_creation_version)):
            raise self.error(409, "input_changed", "稿件或选用结果已变化，请重新确认当前内容")
        from .workflow_execution_control import optional_edit_jobs
        with self.store.transaction() as db:
            optional = optional_edit_jobs(db, user, original)
        self._production_busy(context, optional)
        creation = context.get("creation")
        if not creation or not creation.get("approved"):
            raise self.error(409, "revision_not_approved", "请先确认当前最新口播稿")
        self.presets.validate_snapshot(user, original["preset_snapshot"])
        selected = deepcopy(context["workspace"]["selected"])
        reusable = {}
        for part in original["steps"]:
            identifier = selected.get(part["kind"])
            if not identifier:
                continue
            job = self.actions.get(user, identifier)["job"]
            if (job.get("project_id") != original["project_id"] or job.get("kind") != part["kind"]
                    or job.get("creation_id") != creation["id"] or job.get("revision") != creation["revision"]
                    or job.get("status") != "succeeded" or job.get("stale")):
                continue
            source_kind = {"avatar": "narration", "captions": "avatar", "edit": "narration" if original.get("preset_snapshot", {}).get("options", {}).get("avatar", {}).get("mode") == "narration" else "avatar", "cover": "edit"}.get(part["kind"])
            if source_kind and job.get("source_job_id") != reusable.get(source_kind, {}).get("id"):
                continue
            reusable[part["kind"]] = job

        def apply(db, run):
            from .production import _current, _workspace
            if run.get("control_mode") != "manual":
                raise self.error(409, "version_conflict", "制作方式已变化，请刷新后继续")
            current = _current(db, user, run["project_id"], self.error, require=True)
            if _guard(current) != _guard(creation) or _workspace(db, user, run["project_id"])["selected"] != selected:
                raise self.error(409, "input_changed", "稿件或选用结果已变化，请重新查看后继续")
            if stamp != self.actions.session_stamp():
                raise self.error(409, "session_changed", "登录状态已变化，请重新登录后继续")
            for part in run["steps"]:
                job = reusable.get(part["kind"])
                if job and part.get("job_id") == job["id"]:
                    part.update(status="succeeded", error=None, _output=deepcopy(job.get("output") or {}))
                else:
                    if part.get("job_id") or part["status"] != "pending" or part.get("_approval") or part.get("_submission"):
                        self._reset_step(run, part)
                    if job:
                        part.update(job_id=job["id"], request_id=job["request_id"], status="succeeded",
                                    _output=deepcopy(job.get("output") or {}), error=None)
                part.pop("_approval", None)
                part.pop("_submission", None)
            run.update(_creation=deepcopy(creation), creation={key: creation[key] for key in ("id", "version", "revision", "title")},
                       status="running", control_mode="automatic", control_version=run.get("control_version", 1) + 1,
                       paused_reason=None, error=None, quote_input=None, _session_stamp=stamp,
                       stage=(_step(run) or {"kind": "completed"})["kind"])
        return self._change(user, original["id"], version, apply)

    def _recover_ended(self, user, original, version, stamp):
        # Finished controllers can still own a paid task needing reconciliation.
        # Recover its receipt/result without requiring the old script to remain
        # current, reviving the controller, or authorizing another paid stage.
        candidate = None
        for item in original["steps"]:
            if item.get("job_id") or item["status"] == "submitting":
                found = self.actions.find(user, item["request_id"])["job"]
                if found and _unresolved_remote(found):
                    candidate = (item, found)
                    break
        if not candidate:
            raise self.error(409, "run_not_recoverable", "此流程没有需要核对的原云端任务，结束状态保持不变")
        item, found = candidate
        recovery = self.actions.recover(user, found["id"])["job"]
        if recovery.get("id") != found["id"]:
            raise self.error(409, "source_not_current", "恢复结果与原云端任务不一致")
        def apply(db, run):
            if run["status"] != original["status"]:
                raise self.error(409, "version_conflict", "流程状态已变化，请刷新后核对")
            current = next(part for part in run["steps"] if part["request_id"] == item["request_id"])
            current.update(job_id=found["id"], status=recovery["status"], error=recovery.get("error"))
            run["_session_stamp"] = stamp
        self._change(user, original["id"], version, apply)
        return self.get(user, original["id"])

    def _reset_step(self, run, item):
        history = item.get("_attempt_history", []) + [{key: item.get(key) for key in ("attempt", "request_id", "job_id", "status", "error")}]
        fresh = _new_step(run["id"], item["kind"], item["attempt"] + 1)
        item.clear(); item.update(fresh, _attempt_history=history)

    def retry(self, user, identifier, version):
        stamp = self.actions.authorize(user)
        original = self._read(user, identifier)
        if original.get("schema_version") == 2:
            raise self.error(409, "automation_confirmation_required", "请在自动制作详情中核对本次剩余步骤后继续")
        original["_session_stamp"] = stamp
        self._production_busy(self._context(user, original))
        def apply(db, run):
            item = _step(run)
            if run["status"] != "failed" or item and item["status"] not in {"failed", "cancelled", "interrupted"}:
                raise self.error(409, "run_not_failed", "只有明确失败的步骤可以重新尝试；未知提交请继续核对原任务")
            self._exclusive(db, user, run["project_id"], run["id"])
            if item: self._reset_step(run, item)
            run.update(status="running", stage=item["kind"] if item else "completed", error=None, paused_reason=None, quote_input=None, _session_stamp=stamp)
            run.update(control_mode="automatic", control_version=run.get("control_version", 1) + 1)
        return self._change(user, identifier, version, apply)

    def _quote_input(self, run, item):
        options = run["preset_snapshot"]["options"]
        if item["kind"] == "narration":
            return {"operation": "tts", "project_id": run["project_id"], "voice_asset_id": options["narration"]["voice_id"],
                    **{key: value for key, value in options["narration"].items() if key != "voice_id"}}
        return {"operation": run.get("_avatar_operation", "lip_sync"), "project_id": run["project_id"],
                "avatar_asset_id": options["avatar"]["avatar_id"], "source_job_id": _finished(run, "narration")["job_id"]}

    def continue_automatically(self, user, identifier, version):
        original = self._read(user, identifier)
        if original.get("schema_version") == 2:
            raise self.error(409, "unsupported_workflow", "请在自动制作页面继续原任务")
        if original["version"] != version or original["status"] != "waiting_confirmation":
            raise self.error(409, "version_conflict", "制作阶段已变化，请重新读取")
        stamp = self.actions.authorize(user)
        original["_session_stamp"] = stamp
        self._context(user, original)
        def apply(db, run):
            part = _step(run)
            if not part or part["kind"] not in {"narration", "avatar"} or part.get("job_id") or part.get("_submission") or part.get("_approval"):
                raise self.error(409, "original_submission_exists", "原步骤已提交，请继续查询原任务")
            run.update(fee_policy="automatic", control_mode="automatic", control_version=run.get("control_version", 1) + 1,
                       _session_stamp=stamp, error=None, paused_reason=None,
                       quote_input=self._quote_input(run, part))
        return self._change(user, identifier, version, apply)

    def approve(self, user, identifier, body: RunApproval, *, before_approval=None):
        stamp = self.actions.authorize(user)
        original = self._read(user, identifier)
        if original.get("schema_version") == 2 and before_approval is None:
            before_approval = lambda db, run, points: self.app.state.workflow_automation._reserve_budget(db, user, run, points, confirmed=True)
        if original["version"] != body.expected_version or original["status"] != "waiting_confirmation":
            raise self.error(409, "version_conflict", "流程已不在这次费用确认阶段，请刷新")
        original["_session_stamp"] = stamp
        self._context(user, original)
        item = _step(original)
        prepared = self.app.state.cloud_workbench.prepared_quote(user, body.quote_id)
        quote, project = prepared["quote"], prepared.get("project") or {}
        points = _points(body.accepted_points)
        source = original["_creation"]
        expected_operation = original["quote_input"]["operation"]
        if item["kind"] == "narration" and speech_values(original["quote_input"])["model_code"] not in {"provider-default", "aihotbear-tts"}:
            expected_operation = "audio_generate"
        if (prepared["operation"] != expected_operation or _points(quote["points"]) != points
                or project.get("project_id") != original["project_id"] or project.get("creation_id") != source["id"]
                or project.get("revision") != source["revision"] or project.get("source_hash") != source["source_hash"]
                or project.get("text") != source["body"]):
            raise self.error(409, "quote_input_mismatch", "本次报价与流程阶段、稿件或确认积分不一致")
        try:
            expires = datetime.fromisoformat(quote["expiresAt"].replace("Z", "+00:00"))
            if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise self.error(409, "quote_expired", "本次报价已失效，请重新获取当前阶段的报价") from None
        assets, local = original["preset_snapshot"]["_asset_snapshots"], prepared["local"]
        role = "voice" if item["kind"] == "narration" else "avatar"
        if any(local.get(role, {}).get(key) != assets[role].get(key) for key in ("id", "sha256")):
            raise self.error(409, "quote_input_mismatch", "报价使用的声音或形象与冻结预设不一致")
        if item["kind"] == "narration":
            if speech_values(local.get("speech_controls", {})) != speech_values(original["quote_input"]):
                raise self.error(409, "quote_input_mismatch", "报价使用的声音设置与当前制作预设不一致")
            if "emotion_audio" in assets and any(local.get("emotion_audio", {}).get(key) != assets["emotion_audio"].get(key) for key in ("id", "sha256")):
                raise self.error(409, "quote_input_mismatch", "报价使用的情绪参考音频与当前制作预设不一致")
        if item["kind"] == "avatar":
            audio = _finished(original, "narration")
            if any(local.get("audio", {}).get(key) != expected for key, expected in
                   (("id", audio["job_id"]), ("sha256", audio["_output"]["sha256"]), ("duration", audio["_output"]["duration"]))):
                raise self.error(409, "quote_input_mismatch", "报价不是本流程实际生成的完整配音")
        def apply(db, run):
            current = _step(run)
            if run["status"] != "waiting_confirmation" or current["kind"] != item["kind"] or current["attempt"] != item["attempt"]:
                raise self.error(409, "run_not_waiting", "当前流程不再等待这次报价")
            used = db.execute("SELECT 1 FROM production_run_approvals WHERE user_id=? AND quote_id=?", (user, body.quote_id)).fetchone()
            if used:
                raise self.error(409, "quote_already_used", "这份报价已用于其他确认，请获取当前阶段的新报价")
            if before_approval:
                before_approval(db, run, points)
            approval = {"quote_id": body.quote_id, "accepted_points": points}
            db.execute("INSERT INTO production_run_approvals VALUES(?,?,?,?,?,?)",
                       (user, body.quote_id, identifier, item["kind"], item["attempt"], encoded(approval)))
            current["_approval"] = approval
            if stamp != self.actions.session_stamp():
                raise self.error(409, "session_changed", "登录状态已变化，尚未批准本次报价")
            run.update(status="running", quote_input=None, error=None, paused_reason=None, _session_stamp=stamp)
        return self._change(user, identifier, body.expected_version, apply)

    def _payload(self, run, item):
        preset = run["preset_snapshot"]["options"]
        kind, source_id = item["kind"], None
        if kind == "narration":
            options = {**deepcopy(preset["narration"]), "execution": run["execution"]}
        elif kind == "avatar":
            audio = _finished(run, "narration")
            source_id = audio["job_id"]
            shots = preset["avatar"].get("shots") or [{"avatar_id": preset["avatar"]["avatar_id"], "weight": 1}]
            duration = audio["_output"]["duration"]
            total = sum(shot["weight"] for shot in shots)
            resolved = [{"avatar_id": shot["avatar_id"], "duration": duration * shot["weight"] / total} for shot in shots]
            resolved[-1]["duration"] += duration - sum(shot["duration"] for shot in resolved)
            options = {"execution": run["execution"], "shots": resolved}
        elif kind == "captions":
            source_id, options = _finished(run, "avatar")["job_id"], {}
        elif kind == "edit":
            source_id = _finished(run, "avatar")["job_id"]
            captions = _finished(run, "captions")
            options = {**deepcopy(preset["edit"]), "captions": deepcopy(captions["_output"]["segments"]) if captions else [],
                       "style": deepcopy(preset["subtitles"]["style"]), "title": run["creation"]["title"]}
        else:
            source_id = _finished(run, "edit")["job_id"]
            cover = preset["cover"]
            options = {key: deepcopy(cover[key]) for key in ("template", "width", "height", "font", "mask", "background_asset_id")}
            options.update(at=0, layers=[{"text": run["creation"]["title"], "x": cover["width"] / 2, "y": cover["height"] / 2,
                                          "font_size": cover["font_size"], "color": cover["color"], "rotation": 0}])
            if cover.get("engine") == "codebuddy":
                options.update(engine="codebuddy", instruction=cover.get("instruction", ""), generate_metadata=True, layers=[])
                avatar = preset["avatar"]
                if avatar.get("mode", "presenter") == "presenter" and avatar.get("avatar_id"):
                    options.update(person_mode="selected", person_asset_id=avatar["avatar_id"])
        if run["execution"] == "cloud" and kind in {"narration", "avatar"}:
            options.update(quote_id=item["_approval"]["quote_id"], accepted_points=float(item["_approval"]["accepted_points"]))
        return {"request_id": item["request_id"], "project_id": run["project_id"], "kind": kind,
                "source_job_id": source_id, "options": options}

    def _problem(self, user, identifier, exc, *, unknown_submission=False):
        code = getattr(exc, "code", "production_run_failed")
        status = getattr(exc, "status", getattr(exc, "status_code", 500))
        message = getattr(exc, "message", "制作暂时无法继续。已有任务和生成结果会保留，请查看任务状态后重试。")
        with self.lock, self.store.transaction() as db:
            run = self._read(user, identifier, db)
            if run.get("control_mode") == "manual":
                return
            if code == "workflow_control_changed" and run["status"] != "running":
                return
            if run["status"] not in ACTIVE:
                return
            item = _step(run)
            failure = {"code": code, "message": message}
            if status in {401, 403} or code in AUTH_ERRORS:
                run.update(status="paused", paused_reason="auth_required", error=failure)
            elif code == "reconciliation_required":
                run.update(status="interrupted", paused_reason="reconciliation_required", error=failure)
                if item: item.update(status="reconciliation_required", error=failure)
            elif code in SOURCE_CHANGES or (code == 'not_found' and unknown_submission):
                # Preserve the existing protection at an uncertain submission
                # boundary; only definite prerequisite absence becomes failed.
                run.update(status="stale", paused_reason=None, error=failure, quote_input=None)
            elif unknown_submission and (status >= 500 or code in {"submission_uncertain", "unresolved_submission"}):
                failure = {"code": "submission_unknown", "message": "暂时无法确认是否提交成功。点击继续会查询原任务，不会重复提交收费任务。"}
                if run["status"] != "paused":
                    run.update(status="interrupted", paused_reason="submission_unknown")
                run["error"] = failure
                if item: item.update(status="submitting", error=failure)
            else:
                run.update(status="failed", error=failure, paused_reason=None, quote_input=None)
                if item: item.update(status="failed", error=failure)
            self._save(db, user, run)

    def defer_automatic_quote(self, user, original, exc):
        """Retry only the non-generating quote, never a paid submission."""
        expired = getattr(exc, "code", None) == "quote_expired"
        if not expired and getattr(exc, "status", getattr(exc, "status_code", 0)) < 500:
            return False
        with self.lock, self.store.transaction() as db:
            current = self._read(user, original["id"], db)
            if current["version"] != original["version"] or current["status"] != "waiting_confirmation":
                return True
            if (current.get("configuration", {}).get("fee_policy") or current.get("fee_policy")) != "automatic":
                return False
            part = _step(current)
            retry = part.get("_quote_retry", {})
            count = retry.get("count", 0)
            if count >= 3:
                return False
            if expired:
                part["_quote_generation"] = part.get("_quote_generation", 0) + 1
            part["_quote_retry"] = {"count": count + 1,
                "next_at": (datetime.now(timezone.utc) + timedelta(seconds=self.quote_retry_delays[count])).timestamp()}
            self._save(db, user, current)
            return True

    @staticmethod
    def automatic_quote_request_id(run, part):
        base = f"workflow:{run['id']}:{part['kind']}:quote:{part['attempt']}"
        generation = part.get("_quote_generation", 0)
        return base + (f":refresh:{generation}" if generation else "")

    def _advance(self, user, identifier):
        run = self._read(user, identifier)
        with policy_scope(run.get("_ai_policy_snapshot")):
            return self._advance_with_policy(user, identifier, run)

    def _advance_with_policy(self, user, identifier, run):
        if run["status"] == "waiting_confirmation" and run.get("fee_policy") == "automatic":
            if _step(run).get("_quote_retry", {}).get("next_at", 0) > datetime.now(timezone.utc).timestamp():
                return
            key = (user, identifier)
            with self.lock:
                if key in self.quoting:
                    return
                self.quoting.add(key)
            try:
                self._context(user, run)
                item = _step(run)
                try:
                    helper = self.app.state.cloud_workbench
                    quote = getattr(helper, "prepare_quote_nonblocking", helper.prepare_quote)(user,
                        {"request_id": self.automatic_quote_request_id(run, item), **deepcopy(run["quote_input"])})
                except Exception as exc:
                    if getattr(exc, "code", None) == "asset_preparing":
                        return
                    if self.defer_automatic_quote(user, run, exc):
                        return
                    raise
                if not self.stopping.is_set():
                    try:
                        self.approve(user, identifier, RunApproval(expected_version=run["version"], quote_id=quote["id"], accepted_points=quote["points"]))
                    except Exception as exc:
                        if self.defer_automatic_quote(user, run, exc):
                            return
                        if getattr(exc, "code", None) != "version_conflict" or self._read(user, identifier)["version"] == run["version"]:
                            raise
            finally:
                with self.lock:
                    self.quoting.discard(key)
            return
        if run["status"] != "running": return
        context = self._context(user, run)
        item = _step(run)
        if item is None:
            self.actions.publish_input(user, run["project_id"], **({"unified_copy": True} if run.get("_organize_manual_copy") else {}))
            with self.lock, self.store.transaction() as db:
                latest = self._read(user, identifier, db)
                if latest["status"] != "running" or _step(latest): return
                latest.update(status="completed", stage="completed", quote_input=None, error=None, paused_reason=None)
                self._save(db, user, latest)
            return
        if item["job_id"]:
            self._check_session(run)
            job = self.actions.get(user, item["job_id"])["job"]
            if job.get("stale"):
                raise self.error(409, "stale_input", "本流程的制作结果已过时，已停止后续步骤")
            with self.lock, self.store.transaction() as db:
                latest = self._read(user, identifier, db)
                current = _step(latest)
                if not current or current["job_id"] != item["job_id"] or latest["status"] not in ACTIVE or latest.get("control_mode") == "manual": return
                if current["status"] == job["status"] and job["status"] not in TERMINAL_JOBS: return
                if job["status"] == "succeeded":
                    current.update(status="succeeded", error=None, _output=deepcopy(job.get("output") or {}))
                    following = _step(latest)
                    latest["stage"] = following["kind"] if following else "completed"
                elif (job["status"] == "interrupted" and latest.pop("_restart_interrupted", False)
                      and (latest["execution"] == "local" or current["kind"] not in {"narration", "avatar"})):
                    self._reset_step(latest, current)
                elif job["status"] == "reconciliation_required":
                    failure = job.get("error") or {"code": "reconciliation_required", "message": "云端任务待管理员核对，请继续查询原任务，勿重新提交。"}
                    current.update(status="reconciliation_required", error=failure)
                    latest.update(status="interrupted", paused_reason="reconciliation_required", error=failure)
                elif _cloud_result_pending(latest, current, job):
                    _hold_cloud_result(latest, current, job)
                elif job["status"] in TERMINAL_JOBS:
                    failure = job.get("error") or {"code": job["status"], "message": "本步骤未完成，已保留之前成功的结果。"}
                    current.update(status=job["status"], error=failure)
                    latest.update(status="failed", error=failure, quote_input=None)
                else:
                    current["status"] = job["status"]
                self._save(db, user, latest)
            return
        if run["execution"] == "cloud" and item["kind"] in {"narration", "avatar"} and not item.get("_approval"):
            with self.lock, self.store.transaction() as db:
                latest = self._read(user, identifier, db)
                if latest["status"] != "running": return
                latest.update(status="waiting_confirmation", quote_input=self._quote_input(latest, _step(latest)), error=None)
                self._save(db, user, latest)
            return
        stamp = self.actions.authorize(user)
        # Authorize before hashing/DB mutation; final owner/session/input guards
        # are checked by the shared production adapter in its commit transaction.
        run["_session_stamp"] = stamp
        context = self._context(user, run)
        with self.lock, self.store.transaction() as db:
            latest = self._read(user, identifier, db)
            current = _step(latest)
            if latest["status"] != "running" or not current or current["request_id"] != item["request_id"] or current["job_id"] or self.stopping.is_set(): return
            if not current.get("_submission"):
                current["_submission"] = {"payload": self._payload(latest, current), "selected": deepcopy(context["workspace"]["selected"])}
            current["status"] = "submitting"
            latest["_session_stamp"] = stamp
            self._save(db, user, latest)
            submission = deepcopy(current["_submission"])
            self.submitting.add((user, identifier))
        if self.stopping.is_set():
            with self.lock: self.submitting.discard((user, identifier))
            return
        try:
            result = self.actions.create(user, submission["payload"], expected_creation=_guard(run["_creation"]),
                expected_assets=list(run["preset_snapshot"]["_asset_snapshots"].values()),
                expected_selected=submission["selected"], expected_session=stamp,
                workflow_control={"run_id": identifier, "control_version": run.get("control_version", 1)})
            job = result.get("job") if isinstance(result, dict) else None
            if (not isinstance(job, dict) or not job.get("id") or job.get("request_id") != item["request_id"]
                    or job.get("project_id") != run["project_id"] or job.get("kind") != item["kind"]):
                raise self.error(502, "submission_uncertain", "暂时无法确认是否提交成功")
        except Exception as exc:
            self._problem(user, identifier, exc, unknown_submission=True)
            return
        finally:
            with self.lock: self.submitting.discard((user, identifier))
        with self.lock, self.store.transaction() as db:
            latest = self._read(user, identifier, db)
            current = _step(latest)
            if current and current["request_id"] == item["request_id"] and latest["status"] in ACTIVE | {"cancelled", "stale"}:
                current.update(job_id=job["id"], status="queued", error=None)
                self._save(db, user, latest)


def create_production_runs_router(app, authenticated, error):
    router = APIRouter(prefix="/api/production/runs")
    manager = ProductionRunManager(app, error)
    app.state.production_runs = manager

    def user(auth): return str(auth["user"]["id"])
    def foreground(request):
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户明确开始或确认制作流程")

    @router.get("")
    def listing(project_id: str | None = None, auth=Depends(authenticated)):
        return {"items": manager.listing(user(auth), project_id)}

    @router.post("")
    def create(body: RunCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        from .task_speech_fees import mcp_task_start
        return {"run": manager.create(user(auth), body, authorize_start=mcp_task_start(request))}

    @router.get("/executions")
    def executions(project_id: str | None = None, auth=Depends(authenticated)):
        return {"items": manager.executions(user(auth), project_id)}

    @router.get("/{identifier}/execution")
    def execution(identifier: str, auth=Depends(authenticated)):
        return {"execution": manager.execution(user(auth), identifier)}

    @router.post("/{identifier}/takeover")
    def takeover(identifier: str, body: RunVersion, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        return {"run": manager.takeover(uid, identifier, body.expected_version), "execution": manager.execution(uid, identifier)}

    @router.get("/{identifier}")
    def get(identifier: str, auth=Depends(authenticated)):
        return {"run": manager.get(user(auth), identifier)}

    @router.post("/{identifier}/pause")
    def pause(identifier: str, body: RunVersion, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"run": manager.pause(user(auth), identifier, body.expected_version)}

    @router.post("/{identifier}/continue-automatically")
    def continue_automatically(identifier: str, body: RunVersion, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"run": manager.continue_automatically(user(auth), identifier, body.expected_version)}

    @router.post("/{identifier}/resume")
    def resume(identifier: str, body: RunVersion, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"run": manager.resume(user(auth), identifier, body.expected_version)}

    @router.post("/{identifier}/cancel")
    def cancel(identifier: str, body: RunVersion, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"run": manager.cancel(user(auth), identifier, body.expected_version)}

    @router.post("/{identifier}/retry")
    def retry(identifier: str, body: RunVersion, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"run": manager.retry(user(auth), identifier, body.expected_version)}

    @router.post("/{identifier}/approve")
    def approve(identifier: str, body: RunApproval, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"run": manager.approve(user(auth), identifier, body)}

    combined = APIRouter()
    combined.include_router(router)

    @combined.get("/api/production/projects/{project_id}/execution")
    def project_execution(project_id: str, auth=Depends(authenticated)):
        from .workflow_execution import current_execution
        uid = user(auth)
        with manager.store.transaction() as db:
            row = db.execute("SELECT 1 FROM video_copy_projects WHERE id=? AND user_id=?", (project_id, uid)).fetchone()
            if not row:
                raise error(404, "not_found", "项目不存在或不属于当前账号")
            return {"execution": current_execution(db, uid, project_id)}

    return combined
