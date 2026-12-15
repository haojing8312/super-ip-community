"""Frozen copy review reports and explicit, version-safe draft adoption."""
from __future__ import annotations
from .ai_policies import render_policy, builtin_text, capture
from .task_concurrency import task_key

import asyncio
import hashlib
import json
import os
import secrets
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator

from .business_number_store import assign_number
from .copy_review_runner import ACTIVE, CopyReviewManager
from .creator import RequestId, timestamp
from .ip_profile import StrictInput, encoded
from .local_agent import cli_command, stop_process_before_release
from .video_copy import Identifier, _fingerprint, _project, _reference
from .workbuddy_setup import WorkBuddySetup
from .text_length import count_text
from .text_script import TEXT_POLICY, SIMPLIFIED_PROMPT, review as simplify_review


PROMPT_VERSION = "copy-review-v1"
REVIEW_PROMPT = builtin_text('copy-review.system')


class ReviewCreate(StrictInput):
    execution_strategy: Literal["direct", "agent"] | None = None
    request_id: RequestId
    project_id: Identifier
    creation_id: Identifier
    expected_version: int = Field(ge=1)
    revision: int = Field(ge=1)


class ReviewRisk(StrictInput):
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=30000)
    severity: Literal["low", "medium", "high"]
    reason: str = Field(min_length=1, max_length=5000)
    suggestion: str = Field(min_length=1, max_length=5000)

    @field_validator("reason", "suggestion")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("风险说明及建议不能为空")
        return value


class ReviewResult(StrictInput):
    risks: list[ReviewRisk] = Field(max_length=200)
    optimized_text: str = Field(min_length=1, max_length=30000)
    explanation: str = Field(min_length=1, max_length=10000)

    @field_validator("optimized_text", "explanation")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("优化正文和修改说明不能为空")
        return value


class ReviewSubmit(StrictInput):
    expected_version: int = Field(ge=1)
    result: ReviewResult


class ReviewAdopt(StrictInput):
    request_id: RequestId
    expected_version: int = Field(ge=1)


class CancelInput(StrictInput):
    pass


def _get(db, user, review_id, error):
    row = db.execute("SELECT value FROM copy_review_runs WHERE id=? AND user_id=?", (review_id, user)).fetchone()
    if row is None:
        raise error(404, "not_found", "文案检查记录不存在")
    return json.loads(row["value"])


def _creation(db, user, creation_id, error):
    row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (creation_id, user)).fetchone()
    if row is None:
        raise error(404, "not_found", "创作任务不存在")
    return json.loads(row["value"])


def _latest(db, creation_id):
    row = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1", (creation_id,)).fetchone()
    return json.loads(row["value"]) if row else None


def _source_hash(source):
    return hashlib.sha256(encoded(source).encode("utf-8")).hexdigest()


def _stale(db, user, review):
    row = db.execute("SELECT value FROM video_copy_projects WHERE id=? AND user_id=?", (review["project_id"], user)).fetchone()
    creation_row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (review["creation_id"], user)).fetchone()
    if not row or not creation_row:
        return True
    project, creation = json.loads(row["value"]), json.loads(creation_row["value"])
    if (project["current_creation_id"] != review["creation_id"] or
            project["creation_fingerprint"] != review["_input_fingerprint"] or
            creation["version"] != review["source_creation_version"]):
        return True
    reference = _reference(db, user, project)
    if not reference or _fingerprint(db, user, project, reference) != review["_input_fingerprint"]:
        return True
    draft = _latest(db, creation["id"])
    return not draft or draft["number"] != review["source_revision"] or _source_hash(
        {"title": draft["title"], "body": draft["body"]}) != review["source_hash"]


def _public(db, user, review):
    return {**{key: value for key, value in review.items() if not key.startswith("_")},
            "stale": _stale(db, user, review),
            "can_retry_save": bool(review.get("_direct_result_ready") and review["status"] in {"failed", "interrupted"})}


def _save(db, review):
    review["updated_at"] = timestamp()
    db.execute("UPDATE copy_review_runs SET status=?,value=? WHERE id=?",
               (review["status"], encoded(review), review["id"]))


@contextmanager
def _reserve_until_committed(app, user, review_id):
    """Keep commit/rollback failures from stranding the shared execution gate."""
    reserved = False

    def reserve():
        nonlocal reserved
        app.state.codebuddy_installer.reserve_agent(app.state.local_agent_busy, task_key(user, "copy_review_runs", review_id), "codebuddy")
        reserved = True

    try:
        yield reserve
    except BaseException:
        if reserved:
            app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, task_key(user, "copy_review_runs", review_id))
        raise


def create_copy_review_router(app, authenticated, error):
    router = APIRouter(prefix="/api/copy-reviews")
    manager = CopyReviewManager(app, error)
    app.state.copy_reviews = manager

    def require_user(request):
        # Foreground conversations also carry an Agent header. Adoption is an
        # explicit user action through GUI/CLI, never an agent-side write.
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户在工作台或 CLI 中执行此操作")

    @router.post("")
    async def create(body: ReviewCreate, request: Request, auth=Depends(authenticated)):
        require_user(request)
        user = str(auth["user"]["id"])
        payload_fields = body.model_dump(exclude={"request_id", "execution_strategy"})
        if body.execution_strategy is not None:
            payload_fields["execution_strategy"] = body.execution_strategy
        payload = encoded(payload_fields)
        # Configuration initializes its own small Store transaction. Read it
        # before taking the atomic source/creation snapshot below.
        config = app.state.local_agent_config(user)
        review_id = str(uuid.uuid4())
        with _reserve_until_committed(app, user, review_id) as reserve, app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload,value FROM copy_review_runs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他检查输入")
                return {"review": _public(db, user, json.loads(old["value"]))}
            project = _project(db, user, body.project_id, error)
            creation = _creation(db, user, body.creation_id, error)
            if project["current_creation_id"] != creation["id"]:
                raise error(409, "creation_changed", "当前任务已切换稿件，请刷新后检查")
            if creation["version"] != body.expected_version:
                raise error(409, "version_conflict", "稿件已变化，请保存并刷新后检查")
            draft = _latest(db, creation["id"])
            if not draft or draft["number"] != body.revision:
                raise error(409, "revision_changed", "只能检查最新已保存的稿件版本")
            if db.execute("SELECT 1 FROM copy_review_runs WHERE user_id=? AND json_extract(value,'$.creation_id')=? AND json_extract(value,'$.source_revision')=? AND status IN ('queued','running') LIMIT 1", (user, creation["id"], body.revision)).fetchone():
                raise error(409, "review_running", "当前稿件版本已在检查，请查看原任务")
            if not draft["body"].strip():
                raise error(409, "draft_required", "请先保存非空正文")
            if len(draft["body"]) > 30000:
                raise error(413, "review_too_long", "文案检查支持30000字以内，请缩短稿件后重试")
            reference = _reference(db, user, project)
            fingerprint = _fingerprint(db, user, project, reference) if reference else None
            if not fingerprint or fingerprint != project["creation_fingerprint"]:
                raise error(409, "input_changed", "生成输入已变化，请先按当前输入生成并保存新稿")
            model = config.model.strip()
            if body.execution_strategy == "agent" and not model:
                model = "hy3"  # Retain the existing agent protocol default only.
            try:
                command = cli_command(config.provider, config.executable)
                reserve()
            except (ValueError, RuntimeError) as exc:
                raise error(409, "codebuddy_unavailable", str(exc)) from None
            from .ai_policies import model_for
            model = config.model if config.provider=="codex" else model_for("direct-text.review" if body.execution_strategy != "agent" else "copy-review.system", model)
            token = secrets.token_urlsafe(32)
            source = {"title": draft["title"], "body": draft["body"]}
            review = {"_ai_policy_snapshot": capture("learning.", "direct-text", "copy-review.", "integrations/workbuddy/skills/"), "id": review_id, "text_policy": TEXT_POLICY, "version": 1, "_execution_strategy": body.execution_strategy or "direct", "project_id": project["id"], "creation_id": creation["id"],
                      "source_revision": draft["number"], "source_creation_version": creation["version"],
                      "source_hash": _source_hash(source), "source": source, "status": "queued",
                      "model": model, "_requested_model": model, "prompt_version": "copy-review-v2-direct" if body.execution_strategy != "agent" else PROMPT_VERSION, "result": None,
                      "created_at": timestamp(), "updated_at": timestamp(), "finished_at": None,
                      "error": None, "adopted_revision": None, "_input_fingerprint": fingerprint,
                      "_revision_snapshot": draft, "_adoption": None}
            assign_number(db, "copy_review_runs", user, review)
            db.execute("INSERT INTO copy_review_runs VALUES(?,?,?,?,?,?)", (review_id, user, body.request_id, payload, "queued", encoded(review)))
            initial = _public(db, user, review)
        try:
            bundle = WorkBuddySetup(app.state.settings.data_dir)
            env = dict(os.environ)
            env.update(SUPERIP_AGENT_TOKEN=token, SUPERIP_AGENT_SCENE="copy_review", SUPERIP_LOCAL_PORT=str(request.url.port or 33720))
            if not getattr(sys, "frozen", False):
                env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
            mcp = {"command": bundle.command, "args": bundle.args, "env": {key: env[key] for key in
                   ("SUPERIP_AGENT_TOKEN", "SUPERIP_AGENT_SCENE", "SUPERIP_LOCAL_PORT", "PYTHONPATH") if key in env}}
            env["_SUPERIP_MCP_CONFIG"] = json.dumps({"mcpServers": {"superip": mcp}})
            workdir = app.state.settings.data_dir / "agent-workspaces" / "copy-review" / review_id
            workdir.mkdir(parents=True, exist_ok=True)
            stamp = app.state.local_agent_session_stamp()
            manager.register_token(review_id, user, token, stamp)
            manager.tasks[review_id] = asyncio.create_task(manager.execute(
                review_id, user, command, render_policy('copy-review.system', REVIEW_PROMPT) + f"\n本次 review_id：{review_id}", env, workdir, model, stamp))
            return {"review": initial}
        except Exception as exc:
            manager.revoke(review_id)
            manager.set_status(review_id, "failed", "检查任务启动失败，请检查本地组件")
            app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, task_key(user, "copy_review_runs", review_id))
            raise error(503, "copy_review_start_failed", "检查任务启动失败，请检查本地组件") from exc

    @router.get("")
    def listing(project_id: str | None = None, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            if project_id is not None:
                _project(db, user, project_id, error)
                rows = db.execute("SELECT value FROM copy_review_runs WHERE user_id=? AND json_extract(value,'$.project_id')=? ORDER BY rowid DESC LIMIT 100", (user, project_id)).fetchall()
            else:
                rows = db.execute("SELECT value FROM copy_review_runs WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (user,)).fetchall()
            return {"items": [_public(db, user, json.loads(row["value"])) for row in rows]}

    @router.get("/{review_id}")
    def retrieve(review_id: str, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            return {"review": _public(db, user, _get(db, user, review_id, error))}

    @router.post("/{review_id}/retry-save")
    async def retry_save(review_id: str, request: Request, auth=Depends(authenticated)):
        require_user(request)
        user = str(auth["user"]["id"])
        workdir = app.state.settings.data_dir / "agent-workspaces" / "copy-review" / review_id
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            review = _get(db, user, review_id, error)
            if not _public(db, user, review)["can_retry_save"] or not (workdir / "direct-generated.json").is_file():
                raise error(409, "result_missing", "没有可恢复的完整检查报告，请重新检查")
            if review_id in manager.tasks and not manager.tasks[review_id].done():
                raise error(409, "task_finishing", "任务正在结束，请稍后恢复保存")
            review.update(status="queued", error=None, _save_only=True)
            review.pop("finished_at", None)
            _save(db, review)
        stamp = app.state.local_agent_session_stamp()
        manager.register_token(review_id, user, secrets.token_urlsafe(32), stamp)
        manager.tasks[review_id] = asyncio.create_task(manager.execute(review_id, user, [], "", {}, workdir,
            review.get("_requested_model") or review["model"], stamp, manage_gate=False))
        return {"review": _public(db, user, review)}

    @router.post("/{review_id}/cancel")
    async def cancel(review_id: str, request: Request, body: CancelInput = CancelInput(), auth=Depends(authenticated)):
        require_user(request)
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            review = _get(db, user, review_id, error)
            if review["status"] in ACTIVE:
                review.update(status="cancelled", finished_at=timestamp(), error={"code": "cancelled", "message": "用户已取消检查"})
                _save(db, review)
            result = _public(db, user, review)
        stop = manager.stops.get(review_id)
        if stop:
            stop.set()
        manager.revoke(review_id)
        process = manager.processes.get(review_id)
        if process:
            await stop_process_before_release(process)
        task = manager.tasks.get(review_id)
        if task:
            await asyncio.gather(task, return_exceptions=True)
        return {"review": result}

    @router.get("/{review_id}/context")
    def context(review_id: str, request: Request, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            review = _get(db, user, review_id, error)
            manager.check_token(request, review, user)
            manager.context_seen.add(review_id)
            return {"review": _public(db, user, review), "result_schema": {
                "expected_version": 1, "result": ReviewResult.model_json_schema(),
                "offsets": "start/end are zero-based Unicode code point offsets in source.body; end is exclusive; quote must match exactly",
                "limitations": "risks may be empty; optimized_text and explanation must be nonblank; no guarantee of compliance or platform approval"}}

    @router.post("/{review_id}/result")
    def submit(review_id: str, body: ReviewSubmit, request: Request, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            review = _get(db, user, review_id, error)
            manager.check_token(request, review, user)
            if body.expected_version != review["version"]:
                raise error(409, "version_conflict", "检查任务版本不一致，请重新读取上下文")
            if review_id not in manager.context_seen:
                raise error(409, "context_required", "请先读取本次检查的冻结上下文")
            source = review["source"]["body"]
            for index, risk in enumerate(body.result.risks):
                if risk.start >= risk.end or risk.end > len(source) or source[risk.start:risk.end] != risk.quote:
                    # Report valid candidate spans without silently repairing
                    # the model's report; its next submission must be exact.
                    candidates, offset = [], 0
                    while len(candidates) < 5:
                        found = source.find(risk.quote, offset)
                        if found < 0:
                            break
                        candidates.append(f"[{found},{found + len(risk.quote)})")
                        offset = found + 1
                    hint = "该 quote 在原文的可用位置：" + ", ".join(candidates) if candidates else "quote 不在冻结原文中，请逐字引用"
                    raise error(400, "invalid_risk_span", f"risks[{index}] 位置与冻结原文不一致。{hint}；偏移按 Unicode 码点计算")
            generated = body.result.model_dump()
            if review.get("text_policy") == TEXT_POLICY:
                generated = simplify_review(generated)
            review.update(status="completed", result=generated, finished_at=timestamp(), error=None)
            _save(db, review)
            result = _public(db, user, review)
        manager.revoke(review_id)
        return {"review": result}

    @router.post("/{review_id}/adopt")
    def adopt(review_id: str, body: ReviewAdopt, request: Request, auth=Depends(authenticated)):
        require_user(request)
        user = str(auth["user"]["id"])
        payload = encoded({"operation": "copy_review_adopt", "review_id": review_id, "expected_version": body.expected_version})
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            review = _get(db, user, review_id, error)
            old = review.get("_adoption")
            if old and old["request_id"] == body.request_id:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他采用输入")
                return {"review": _public(db, user, review), "creation_id": review["creation_id"], "revision": review["adopted_revision"]}
            previous = db.execute("SELECT payload FROM creation_operations WHERE creation_id=? AND request_id=?", (review["creation_id"], body.request_id)).fetchone()
            if previous:
                raise error(409, "idempotency_conflict", "此请求编号已用于其他创作操作")
            if old or review["adopted_revision"] is not None:
                raise error(409, "already_adopted", "这份检查报告已采用，请查看已保存版本")
            if review["status"] != "completed" or not review["result"]:
                raise error(409, "review_not_complete", "检查尚未完成，不能采用")
            creation = _creation(db, user, review["creation_id"], error)
            if creation["version"] != body.expected_version:
                raise error(409, "version_conflict", "稿件已变化，请刷新后保留当前修改")
            if _stale(db, user, review):
                raise error(409, "review_stale", "检查依据已变化，请重新检查当前稿件")
            now = timestamp()
            number = review["source_revision"] + 1
            revision = {**review["_revision_snapshot"], "number": number,
                        "body": review["result"]["optimized_text"], "actor": "user", "created_at": now,
                        "notes": (review["_revision_snapshot"].get("notes", "") +
                                  f"\n用户采用文案检查 {review_id} 的优化稿（来源第 {review['source_revision']} 版）。").strip()}
            revision["body_length"] = count_text(revision["body"])
            db.execute("INSERT INTO creation_revisions VALUES(?,?,?)", (creation["id"], number, encoded(revision)))
            creation.update(status="draft", version=creation["version"] + 1, updated_at=now)
            db.execute("UPDATE creations SET value=? WHERE id=?", (encoded(creation), creation["id"]))
            db.execute("INSERT INTO creation_operations VALUES(?,?,?)", (creation["id"], body.request_id, payload))
            review.update(adopted_revision=number, _adoption={"request_id": body.request_id, "payload": payload})
            _save(db, review)
            return {"review": _public(db, user, review), "creation_id": creation["id"], "revision": number}

    return router
