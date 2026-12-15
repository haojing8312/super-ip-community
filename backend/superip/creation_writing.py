"""Durable single-draft writing with the same text worker and candidate rules as rewriting."""
from .ai_policies import render_policy, builtin_text
from .task_concurrency import task_key
import asyncio
import hashlib
from copy import deepcopy
import json
import os
from pathlib import Path
import threading
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from .business_number_store import assign_number
from .creator import RequestId, timestamp
from .creation import CreationInput, context_changes
from .ip_profile import StrictInput, encoded
from .local_agent import cli_command
from .production import _read, _redact
from .rewrite_policy import FAST_REWRITE_MODEL
from .rewrite_runner import execute_text_rewrite
from .script_candidates import stage_candidate, apply_document_candidate
from .task_timing import record_transition
from .text_script import TEXT_POLICY, SIMPLIFIED_PROMPT, simplified, fields as script_fields

PROMPT = builtin_text('creation-writing.system')


class WritingStart(StrictInput):
    request_id: RequestId
    expected_version: int = Field(ge=1)
    model_policy: Literal["fast", "configured"] = "configured"


class WritingAction(StrictInput):
    request_id: RequestId
    action: Literal["adopt", "undo", "discard"]
    expected_creation_version: int = Field(ge=1)


class CreationWritingManager:
    def __init__(self, app, error):
        self.app, self.error = app, error
        self.initialized = False
        self.lock = threading.RLock()
        self.processes, self.tasks, self.context_seen = {}, {}, set()

    def initialize(self):
        with self.lock:
            if self.initialized:
                return
            with self.app.state.store.transaction() as db:
                db.execute("CREATE TABLE IF NOT EXISTS creation_writing_runs(id TEXT PRIMARY KEY,user_id TEXT,request_id TEXT,payload TEXT,status TEXT,value TEXT,UNIQUE(user_id,request_id))")
                for row in db.execute("SELECT value FROM creation_writing_runs WHERE status IN ('queued','running')").fetchall():
                    run = json.loads(row["value"])
                    run.update(status="interrupted", stage="interrupted", finished_at=timestamp(), error={"code": "interrupted", "message": "上次写稿已中断，原稿和已有候选仍保留"})
                    self.save(db, run)
            self.initialized = True

    def save(self, db, run):
        run["updated_at"] = timestamp()
        previous = db.execute("SELECT value FROM creation_writing_runs WHERE id=?", (run["id"],)).fetchone()
        if previous:
            record_transition(run, json.loads(previous["value"]), run["updated_at"])
        db.execute("UPDATE creation_writing_runs SET status=?,value=? WHERE id=?", (run["status"], encoded(run), run["id"]))

    def _set_stage(self, identifier, status, stage, message=None):
        with self.app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM creation_writing_runs WHERE id=?", (identifier,)).fetchone()
            if not row:
                return
            value = json.loads(row["value"])
            if value["status"] not in {"queued", "running"}:
                return
            value.update(status=status, stage=stage)
            if message:
                value["error"] = {"code": "writing_failed", "message": message.replace("改写", "写稿")}
            self.save(db, value)

    def record_preview(self, identifier, body, *, allow_stopped=False):
        with self.app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM creation_writing_runs WHERE id=?", (identifier,)).fetchone()
            if row:
                value = json.loads(row["value"])
                allowed = {"queued", "running"} | ({"failed", "interrupted", "cancelled"} if allow_stopped else set())
                if value.get("text_policy") == TEXT_POLICY:
                    body = simplified(body)
                if value["status"] in allowed:
                    value.update(preview_body=body[:30000], preview_seq=value.get("preview_seq", 0) + 1)
                    self.save(db, value)

    def record_execution(self, identifier, attempt):
        with self.app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM creation_writing_runs WHERE id=?", (identifier,)).fetchone()
            if row:
                value = json.loads(row["value"]); value["attempt"] = attempt; self.save(db, value)

    def revoke(self, identifier):
        return None  # The text-only worker has no business/API token.

    def completed(self, user, identifier, text):
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            run = _read(db, "creation_writing_runs", identifier, user, self.error)
            if run["status"] != "running":
                raise self.error(409, "not_active", "本次写稿已经结束")
            if not text.strip() or len(text) > 30000:
                raise self.error(400, "invalid_body", "正文为空或超过 30000 字，原稿仍保留")
            source = run["_source"]
            refs = ["material:" + item["id"] for item in source["materials"]]
            refs += ["report:" + report["id"] for report in source["context_snapshot"].get("reports", [])]
            if source["context_snapshot"].get("profile"):
                refs.append("profile")
            revision = {"title": source["selected_topic"]["title"], "body": text.strip(), "notes": "AI 生成的待确认稿件", "source_refs": refs,
                "actor": "agent", "created_at": timestamp(), "context_snapshot": source["context_snapshot"], "materials_snapshot": source["materials"]}
            if run.get("text_policy") == TEXT_POLICY:
                revision = script_fields(revision, strings=("title", "body", "notes"))
            stage_candidate(db, run, source, revision, original_revision=run.get("_source_original"))
            run.update(status="completed", stage="completed", finished_at=timestamp())
            self.save(db, run)
            return {"run": _redact(run)}

    async def start(self, user, creation_id, body):
        self.initialize()
        payload = encoded({"creation_id": creation_id, **body.model_dump(exclude={"request_id"})})
        with self.app.state.store.transaction() as db:
            old = db.execute("SELECT payload,value FROM creation_writing_runs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise self.error(409, "idempotency_conflict", "这个请求编号已经用于其他写稿内容")
                return {"run": _redact(json.loads(old["value"]))}
            source = _read(db, "creations", creation_id, user, self.error)
            if source["version"] != body.expected_version:
                raise self.error(409, "version_conflict", "稿件已有新版本，请重新读取后生成")
            if not source.get("selected_topic"):
                raise self.error(409, "topic_required", "请先选择一个选题，再生成正文")
            if context_changes(db, user, source["context_snapshot"]):
                raise self.error(409, "context_changed", "创作资料已经更新，请根据最新资料新建任务后再生成")
            previous = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1", (creation_id,)).fetchone()
            if db.execute("SELECT 1 FROM creation_writing_runs WHERE user_id=? AND json_extract(value,'$.creation_id')=? AND status IN ('queued','running') LIMIT 1", (user, creation_id)).fetchone():
                raise self.error(409, "writing_running", "已有正文正在生成，请先查看原任务")
        config = self.app.state.local_agent_config(user)
        model = FAST_REWRITE_MODEL if body.model_policy == "fast" else config.model or "hy3"
        from .ai_policies import model_for
        model = config.model if config.provider == "codex" else model_for("creation-writing.system", model)
        identifier = str(uuid4())
        try:
            command = cli_command(config.provider, config.executable)
            self.app.state.codebuddy_installer.reserve_agent(self.app.state.local_agent_busy, task_key(user, "creation_writing_runs", identifier), config.provider)
        except (ValueError, RuntimeError) as exc:
            raise self.error(409, "ai_unavailable", str(exc)) from None
        stamp = self.app.state.local_agent_session_stamp()
        try:
            with self.app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                prior = db.execute("SELECT payload,value FROM creation_writing_runs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
                if prior:
                    if prior["payload"] != payload:
                        raise self.error(409, "idempotency_conflict", "此请求编号已用于其他生成输入")
                    self.app.state.codebuddy_installer.release_agent(self.app.state.local_agent_busy, task_key(user, "creation_writing_runs", identifier))
                    return {"run": _redact(json.loads(prior["value"]))}
                if db.execute("SELECT 1 FROM creation_writing_runs WHERE user_id=? AND json_extract(value,'$.creation_id')=? AND status IN ('queued','running') LIMIT 1", (user, creation_id)).fetchone():
                    raise self.error(409, "writing_running", "当前稿件已有正文正在生成，请查看原任务")
                current = _read(db, "creations", creation_id, user, self.error)
                if current["version"] != source["version"]:
                    raise self.error(409, "version_conflict", "稿件已经修改，尚未开始生成")
                run = {"id": identifier, "text_policy": TEXT_POLICY, "request_id": body.request_id, "creation_id": creation_id, "kind": "writing" if source["format"] == "script" else "article", "title": source["selected_topic"]["title"],
                    "source_version": source["version"], "parent_task_id": creation_id, "parent_business_number": source.get("business_number"),
                    "status": "queued", "stage": "queued", "model": model, "model_policy": body.model_policy, "error": None, "revision": None,
                    "created_at": timestamp(), "updated_at": timestamp(), "_source": deepcopy(source), "_source_original": json.loads(previous["value"]) if previous else None,
                    "_runner_inputs": {"text": source["selected_topic"]["title"] + "\n" + source["brief"], "_agent_model": model},
                    "inputs": {"topic": source["selected_topic"]["title"], "format": source["format"]},
                    "writing_policy":"source-evidence-v2","_writing_prompt":render_policy('creation-writing.system', PROMPT)}
                assign_number(db, "creation_writing_runs", user, run)
                db.execute("INSERT INTO creation_writing_runs VALUES(?,?,?,?,?,?)", (identifier, user, body.request_id, payload, "queued", encoded(run)))
            directory = self.app.state.settings.data_dir / "agent-workspaces" / "writing" / identifier
            directory.mkdir(parents=True, exist_ok=True)
            source_request = {**source, "current_draft": json.loads(previous["value"]) if previous else None}
            request = lambda context: json.dumps({"topic": context["selected_topic"], "format": context["format"], "requirements": context["brief"], "materials": context["materials"], "current_manuscript": context.get("current_draft"), "context": context["context_snapshot"], "instruction": "按这些资料生成完整正文；保留已有正文中明确的事实和归属；只输出正文。"}, ensure_ascii=False)
            task = asyncio.create_task(execute_text_rewrite(self, identifier, user, command, render_policy('creation-writing.system', PROMPT), dict(os.environ), directory, model, stamp,
                read_context=lambda: deepcopy(source_request), save_draft=lambda context, text: self.completed(user, identifier, text), task_table="creation_writing_runs", make_request=request))
            self.tasks[identifier] = task
            return {"run": _redact(run)}
        except BaseException:
            self.app.state.codebuddy_installer.release_agent(self.app.state.local_agent_busy, task_key(user, "creation_writing_runs", identifier))
            self._set_stage(identifier, "failed", "failed", "写稿未能启动，原稿仍保留")
            raise

    async def shutdown(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def create_creation_writing_router(app, authenticated, error):
    router = APIRouter(prefix="/api")
    manager = app.state.creation_writing = CreationWritingManager(app, error)
    uid = lambda auth: str(auth["user"]["id"])
    def foreground(request):
        if request.headers.get("x-superip-agent"):
            raise error(403, "forbidden", "请在工作台中确认写稿操作")

    @router.post("/creations-and-writing")
    async def create_and_write(body: CreationInput, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth)
        if not body.topic.strip():
            raise error(400, "topic_required", "请先填写要写的主题")
        result = app.state.creation_create(user, body.model_dump())
        creation = result["creation"]
        manager.initialize()
        request_id = "draft-" + hashlib.sha256((creation["id"] + ":" + body.request_id).encode()).hexdigest()
        with app.state.store.transaction() as db:
            previous = db.execute("SELECT value FROM creation_writing_runs WHERE user_id=? AND request_id=?", (user, request_id)).fetchone()
        if previous:
            return {**result, "writing_run": _redact(json.loads(previous["value"]))}
        try:
            written = await manager.start(user, creation["id"], WritingStart(request_id=request_id, expected_version=1))
            return {**result, "writing_run": written["run"]}
        except Exception as exc:
            return {**result, "writing_error": getattr(exc, "message", None) or "正文未能启动，主题和资料已经保存，可在当前任务中重试"}

    @router.post("/creations/{creation_id}/writing-runs")
    async def start(creation_id: str, body: WritingStart, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return await manager.start(uid(auth), creation_id, body)

    @router.get("/creation-writing")
    def recent(auth=Depends(authenticated)):
        manager.initialize()
        with app.state.store.transaction() as db:
            return {"items": [_redact(json.loads(row[0])) for row in db.execute("SELECT value FROM creation_writing_runs WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (uid(auth),))]}

    @router.get("/creations/{creation_id}/writing-runs")
    def listing(creation_id: str, request_id: str | None = Query(default=None), auth=Depends(authenticated)):
        manager.initialize(); user = uid(auth)
        with app.state.store.transaction() as db:
            _read(db, "creations", creation_id, user, error)
            rows = db.execute("SELECT value FROM creation_writing_runs WHERE user_id=? AND json_extract(value,'$.creation_id')=?" + (" AND request_id=?" if request_id else "") + " ORDER BY rowid DESC LIMIT 100", (user, creation_id, request_id) if request_id else (user, creation_id))
            return {"items": [_redact(json.loads(row["value"])) for row in rows]}

    @router.post("/creation-writing/{identifier}/cancel")
    async def cancel(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth); manager.initialize()
        with app.state.store.transaction() as db:
            run = _read(db, "creation_writing_runs", identifier, user, error)
            if run["status"] in {"queued", "running"}:
                run.update(status="cancelled", stage="cancelled", finished_at=timestamp()); manager.save(db, run)
        task = manager.tasks.get(identifier)
        if task:
            task.cancel(); await asyncio.gather(task, return_exceptions=True)
        return {"run": _redact(run)}

    @router.post("/creation-writing/{identifier}/candidate")
    def candidate(identifier: str, body: WritingAction, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth); manager.initialize()
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            run = _read(db, "creation_writing_runs", identifier, user, error)
            proposal = run.get("candidate")
            if run["status"] != "completed" or not proposal:
                raise error(409, "candidate_not_ready", "还没有可采用的完整候选正文")
            payload = body.model_dump(exclude={"request_id"})
            previous = run.get("candidate_actions", {}).get(body.request_id)
            if previous:
                if previous != payload:
                    raise error(409, "idempotency_conflict", "这个操作编号已用于其他文案")
                return {"run": _redact(run)}
            state = "ready" if body.action in {"adopt", "discard"} else "adopted"
            if proposal["state"] != state:
                raise error(409, "candidate_changed", "这份候选的状态已经更新，请重新读取")
            if body.action == "discard":
                proposal["state"] = "discarded"
            else:
                creation = _read(db, "creations", run["creation_id"], user, error)
                if context_changes(db, user, creation["context_snapshot"]):
                    raise error(409, "context_changed", "创作资料已经更新，当前正文仍保留，请核对来源后再继续")
                apply_document_candidate(db, user, creation, proposal, run.get("_candidate_original"), body.action, body.expected_creation_version, error)
                if body.action == "adopt":
                    run["revision"] = proposal["adopted_revision"]
            run.setdefault("candidate_actions", {})[body.request_id] = payload
            manager.save(db, run)
            return {"run": _redact(run)}

    return router
