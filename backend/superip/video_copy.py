"""Persisted video-to-script projects and tightly scoped CodeBuddy rewrite runs."""
from __future__ import annotations
from .task_concurrency import task_key

import asyncio
import hashlib
import json
import os
import secrets
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field, StringConstraints, model_validator

from .business_number_store import assign_number
from .creation import create_user_script_creation, create_video_copy_creation
from .creator import RequestId, profile_version, timestamp
from .ip_profile import StrictInput, encoded
from .local_agent import cli_command, stop_process_before_release
from .prompt_templates import builtin_templates, resolve_template
from .text_length import count_text
from .text_script import TEXT_POLICY, simplified, fields as script_fields
from .rewrite_policy import FAST_REWRITE_MODEL, RewriteMode, RewriteModelPolicy, capture_rewrite, context_for_mode, rewrite_length_policy


Identifier = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=128)]


class ProjectCreate(StrictInput):
    request_id: RequestId
    source_id: Identifier | None = None
    target_words: int | None = Field(default=None, gt=0)
    prompt_template_id: str = Field(default="", max_length=128)
    prompt_template_version: int | None = Field(default=None, ge=1)


class ProjectInputs(StrictInput):
    expected_version: int = Field(ge=1)
    source_id: Identifier | None = None
    text_id: Identifier | None = None
    product: str = Field(default="", max_length=500)
    selling_points: str = Field(default="", max_length=5000)
    audience: str = Field(default="", max_length=1000)
    style: str = Field(default="", max_length=5000)
    target_seconds: int | None = Field(default=60, ge=15, le=600)
    target_words: int | None = Field(default=None, gt=0)
    prompt_template_id: str = Field(default="", max_length=128)
    prompt_template_version: int | None = Field(default=None, ge=1)


class ManualProjectCreate(StrictInput):
    request_id: RequestId
    title: str | None = Field(default=None, min_length=1, max_length=300)
    body: str | None = Field(default=None, min_length=1, max_length=30000)
    existing_creation_id: Identifier | None = None
    expected_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def exactly_one_source(self):
        if self.existing_creation_id:
            if self.expected_version is None or self.title is not None or self.body is not None:
                raise ValueError("existing scripts require only their id and expected version")
        elif (self.expected_version is not None or not self.title or not self.title.strip()
              or not self.body or not self.body.strip()):
            raise ValueError("a manual script requires a nonblank title and body")
        return self


class RewriteStart(StrictInput):
    request_id: RequestId
    expected_project_version: int | None = Field(default=None,ge=1)
    rewrite_mode: RewriteMode = "preserve"
    model_policy: RewriteModelPolicy | None = None
    candidate_mode: bool = False
    expected_profile_version: int | None = Field(default=None, ge=0)


class RewriteCandidateAction(StrictInput):
    request_id: RequestId
    action: Literal["adopt", "undo", "discard"]
    expected_project_version: int = Field(ge=1)
    expected_creation_version: int = Field(ge=1)


class ProjectScriptSave(StrictInput):
    request_id: RequestId
    expected_version: int = Field(ge=1)
    expected_creation_id: Identifier | None = None
    expected_creation_version: int | None = Field(default=None, ge=1)
    body: str = Field(min_length=1, max_length=30000)
    approve: bool = False


class AgentDraft(StrictInput):
    expected_version: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=300)
    body: str = Field(max_length=30000)
    notes: str = Field(default="", max_length=5000)


def _source(db, user, source_id):
    if not source_id:
        return None
    row = db.execute("SELECT value FROM video_sources WHERE id=? AND user_id=?", (source_id, user)).fetchone()
    return json.loads(row["value"]) if row else None


def _text(db, user, source_id, text_id):
    if not source_id or not text_id:
        return None
    row = db.execute("SELECT value FROM video_source_texts WHERE id=? AND source_id=? AND user_id=?",
                     (text_id, source_id, user)).fetchone()
    return json.loads(row["value"]) if row else None


def _texts(db, user, source_id):
    if not source_id:
        return []
    rows = db.execute("SELECT value FROM video_source_texts WHERE source_id=? AND user_id=? ORDER BY rowid",
                      (source_id, user)).fetchall()
    return [json.loads(row["value"]) for row in rows]


def _project(db, user, project_id, error):
    row = db.execute("SELECT value FROM video_copy_projects WHERE id=? AND user_id=?", (project_id, user)).fetchone()
    if row is None:
        raise error(404, "not_found", "对标视频写稿任务不存在")
    return json.loads(row["value"])


def _run(db, user, run_id, error):
    row = db.execute("SELECT value FROM video_copy_runs WHERE id=? AND user_id=?", (run_id, user)).fetchone()
    if row is None:
        raise error(404, "not_found", "仿写任务不存在")
    return json.loads(row["value"])


def _save_project(db, value):
    value["version"] += 1
    value["updated_at"] = timestamp()
    db.execute("UPDATE video_copy_projects SET value=? WHERE id=?", (encoded(value), value["id"]))


def _save_run(db, value):
    db.execute("UPDATE video_copy_runs SET status=?,value=? WHERE id=?",
               (value["status"], encoded(value), value["id"]))


WRITING_FIELDS = ("target_words", "prompt_template_id", "prompt_template_version", "prompt_template_snapshot")


def _apply_writing_inputs(db, user, project, body, error):
    if "target_words" in body.model_fields_set:
        project["target_words"] = body.target_words
    if {"prompt_template_id", "prompt_template_version"} & body.model_fields_set:
        identifier = body.prompt_template_id if "prompt_template_id" in body.model_fields_set else project.get("prompt_template_id", "")
        version = body.prompt_template_version if "prompt_template_version" in body.model_fields_set else None
        previous = project.get("prompt_template_snapshot")
        if identifier and previous and previous["id"] == identifier and previous["version"] == version:
            snapshot = previous
        elif identifier:
            snapshot = resolve_template(db, user, identifier, version, error)
        else:
            snapshot = None
        project.update(prompt_template_id=identifier, prompt_template_version=snapshot["version"] if snapshot else None,
                       prompt_template_snapshot=snapshot)


def _fingerprint(db, user, project, text, *, context_profile_version=None):
    if project.get("script_origin"):
        # Supplied manuscripts do not depend on AI marketing inputs or a later
        # IP change. Creation revisions still invalidate downstream media.
        return hashlib.sha256(encoded({"script_origin": project["script_origin"]}).encode("utf-8")).hexdigest()
    return hashlib.sha256(encoded({
        "source_id": project["source_id"], "text_id": text["id"], "text_version": text["version"],
        "product": project["product"], "selling_points": project["selling_points"],
        "audience": project["audience"], "style": project["style"],
        "target_seconds": project["target_seconds"], "profile_version": (0 if project.get("_profile_independent") else
            project.get("_rewrite_profile_version", profile_version(db, user)) if context_profile_version is None else context_profile_version),
        **({"writing": {key: project.get(key) for key in WRITING_FIELDS}}
           if project.get("target_words") is not None or project.get("prompt_template_snapshot") else {}),
        **({"generated_origin": project["generated_origin"]} if project.get("generated_origin") else {}),
    }).encode("utf-8")).hexdigest()


def _writing_context(project):
    if not project.get("_profile_independent"):
        return None
    return {"task": "writing", "profile": None, "plan": None, "interview": None,
            "workspace": None, "reports": [], "versions": {"profile": 0, "plan": 0},
            "missing": [], "warnings": [], "profile_independent": True}


def _reference(db, user, project):
    script = project.get("script_origin")
    if script:
        return {"id": script["creation_id"] + ":" + str(script["revision"]), "kind": script["kind"],
                "version": script["revision"], "title": script["title"], "text": script["body"]}
    origin = project.get("generated_origin")
    if origin:
        return {"id": origin["run_id"] + ":" + origin["candidate_id"], "kind": "learning_candidate",
                "version": origin["version"], "title": origin["title"], "text": origin["body"]}
    return _text(db, user, project["source_id"], project["text_id"])


def _material_matches(material, run):
    origin = run.get("generated_origin")
    if origin:
        return material.get("origin_snapshot") == origin
    return (material.get("source_text_id") == run["text_id"] and
            material.get("source_text_version") == run["text_version"])


def _rewrite_material(db, user, creation, run, error):
    source = run.get("script_source")
    if source:
        row = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1",
                         (creation["id"],)).fetchone()
        latest = json.loads(row["value"]) if row else None
        if (creation["version"] != source["creation_version"] or not latest
                or latest["number"] != source["revision"] or latest["body"] != source["text"]):
            raise error(409, "version_conflict", "稿件已修改，当前内容保留，请按最新正文重新改写")
        return {"id": source["material_id"], "source_type": "user_text", "title": source["title"],
                "text": source["text"], "url": "", "source_creation_id": creation["id"],
                "source_revision": source["revision"]}
    material = creation["materials"][0]
    if not _material_matches(material, run):
        raise error(409, "input_changed", "原文版本已更新，本轮执行停止")
    return material


def create_learning_project(db, user, error, *, run, candidate, request_id):
    """User-selected immutable candidate becomes an unapproved normal draft."""
    inputs = run["inputs"]
    origin = {"kind": "learning_candidate", "run_id": run["id"], "candidate_id": candidate["id"],
              "title": candidate["title"], "body": candidate["body"], "version": 1,
              "brain_id": run["brain_id"], "brain_version": run["brain_version"],
              "input_snapshot": inputs, "learning_kind": run["parent_kind"] or run["kind"]}
    now = timestamp()
    project = {"id": str(uuid.uuid4()), "version": 1, "source_id": None, "text_id": None,
               "generated_origin": origin, "product": inputs["product_name"] or inputs["industry"] or candidate["title"],
               "selling_points": inputs["selling_points"], "audience": inputs["audience"],
               "style": inputs["persona_direction"], "target_seconds": max(15, min(600, round(inputs["target_words"] / 4))),
               "current_creation_id": None, "creation_ids": [], "creation_fingerprint": None,
               "latest_run_id": None, "status": "reviewing", "created_at": now, "updated_at": now}
    if run.get("length_policy"):
        template = next(item for item in builtin_templates() if item["id"] == "builtin-general")
        project.update(target_words=inputs["target_words"], prompt_template_id=template["id"],
                       prompt_template_version=template["version"], prompt_template_snapshot=template)
    reference = _reference(db, user, project)
    creation = create_video_copy_creation(db, user, error, request_id=request_id + ":creation", source=None,
        source_text=reference, inputs={k: project[k] for k in ("product", "selling_points", "audience", "style", "target_seconds")},
        generated_origin=origin, context_snapshot=run["context_snapshot"])
    material = creation["materials"][0]
    refs = ["material:" + material["id"]]
    if creation["context_snapshot"]["profile"]:
        refs.append("profile")
    revision = {"number": 1, "title": candidate["title"], "body": candidate["body"],
                "notes": candidate.get("notes", ""), "source_refs": refs, "actor": "agent", "created_at": now,
                "context_snapshot": creation["context_snapshot"], "materials_snapshot": creation["materials"]}
    db.execute("INSERT INTO creation_revisions VALUES(?,?,?)", (creation["id"], 1, encoded(revision)))
    creation.update(status="draft", version=2)
    db.execute("UPDATE creations SET value=? WHERE id=?", (encoded(creation), creation["id"]))
    project.update(current_creation_id=creation["id"], creation_ids=[creation["id"]],
                   creation_fingerprint=_fingerprint(db, user, project, reference,
                       context_profile_version=run["context_snapshot"]["versions"]["profile"]))
    assign_number(db, "video_copy_projects", user, project)
    db.execute("INSERT INTO video_copy_projects VALUES(?,?,?,?,?)", (project["id"], user, request_id,
               encoded({"generated_origin": origin}), encoded(project)))
    return project


class VideoCopyManager:
    def __init__(self, app, error):
        self.app = app
        self.context_seen: set[str] = set()
        self.error = error
        self.tasks: dict[str, asyncio.Task] = {}
        self.processes = {}
        self.tokens: dict[str, str] = {}

    def recover(self):
        """A restarted process cannot own the old child or its MCP token."""
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT value FROM video_copy_runs WHERE status IN ('queued','running')").fetchall()
            for row in rows:
                value = json.loads(row["value"])
                value.update(status="interrupted", stage="interrupted", finished_at=timestamp(),
                             error={"code": "interrupted", "message": "工作台已停止，本次仿写已中断，请重新生成"})
                _save_run(db, value)
                project_row = db.execute("SELECT value FROM video_copy_projects WHERE id=?",
                                         (value["project_id"],)).fetchone()
                if project_row:
                    project = json.loads(project_row["value"])
                    if project["latest_run_id"] == value["id"]:
                        project["status"] = "editing"
                        _save_project(db, project)

    async def shutdown(self):
        # Persist terminal state before terminating children, so their EOF
        # cannot race in as a misleading model failure during normal shutdown.
        self.recover()
        for run_id in list(self.tokens):
            self.revoke(run_id)
        for process in list(self.processes.values()):
            await stop_process_before_release(process)
        if self.tasks:
            await asyncio.gather(*list(self.tasks.values()), return_exceptions=True)

    def register_token(self, run_id, user, token, stamp):
        self.context_seen.discard(run_id)
        context_path = f"/api/video-copy/runs/{run_id}/context"
        draft_path = f"/api/video-copy/runs/{run_id}/draft"
        self.app.state.local_agent_tokens[token] = {
            "stamp": stamp,
            "scope": {"run_id": run_id, "user_id": user,
                      "allowed": [["GET", context_path], ["POST", draft_path]]},
        }
        self.tokens[run_id] = token

    def revoke(self, run_id):
        token = self.tokens.pop(run_id, None)
        if token:
            self.app.state.local_agent_tokens.pop(token, None)

    def check_run_token(self, request, run):
        token = request.headers.get("x-superip-agent", "")
        if not token or self.tokens.get(run["id"]) != token:
            raise self.error(403, "agent_scope_denied", "仿写任务令牌无效")
        if run["status"] != "running":
            raise self.error(409, "run_not_active", "仿写任务已结束或取消")

    def _set_stage(self, run_id, status, stage, *, message=None):
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM video_copy_runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                return
            run = json.loads(row["value"])
            if run["status"] not in ("queued", "running"):
                return
            run["status"] = status
            run["stage"] = stage
            if status == "running" and not run["started_at"]:
                run["started_at"] = timestamp()
            if status in ("failed", "interrupted"):
                run["finished_at"] = timestamp()
                run["error"] = {"code": status, "message": message or "仿写未完成"}
            _save_run(db, run)
            if status in ("failed", "interrupted"):
                project_row = db.execute("SELECT value FROM video_copy_projects WHERE id=?",
                                         (run["project_id"],)).fetchone()
                if project_row:
                    project = json.loads(project_row["value"])
                    if project["latest_run_id"] == run_id:
                        project["status"] = "editing"
                        _save_project(db, project)

    async def execute(self, run_id, user, command, prompt, env, workdir, model, stamp):
        from .rewrite_runner import execute_text_rewrite
        await execute_text_rewrite(self, run_id, user, command, prompt, env, workdir, model, stamp,
            read_context=lambda: read_rewrite_context(self.app, user, run_id, self.error),
            save_draft=lambda context, text: save_rewrite_draft(self.app, user, run_id, AgentDraft(
                expected_version=context["creation_version"],
                title=context["selected_text"].get("title") or "改写文案", body=text,
                notes={"preserve": "保留原意改写", "persona": "结合我的人设改写", "business": "按本次业务要求改编"}[context["rewrite_mode"]]), self.error))

    def record_execution(self, run_id, attempt):
        with self.app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM video_copy_runs WHERE id=?", (run_id,)).fetchone()
            if row:
                run = json.loads(row["value"])
                if run["status"] == "running":
                    run.update(engine="text-v1", generation_attempt=attempt)
                    _save_run(db, run)

    def record_preview(self, run_id, text, *, allow_stopped=False):
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM video_copy_runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                return
            run = json.loads(row["value"])
            allowed = {"queued", "running"} | ({"failed", "interrupted", "cancelled"} if allow_stopped else set())
            if run.get("text_policy") == TEXT_POLICY:
                text = simplified(text)
            if run["status"] not in allowed or run.get("preview_body") == text:
                return
            if text and not run.get("first_body_at"):
                run["first_body_at"] = timestamp()
            run.update(preview_body=text[:30000], preview_seq=run.get("preview_seq", 0) + 1)
            if run["status"] in {"queued", "running"}:
                run["stage"] = "reviewing" if run.get("review_status") == "running" else "generating"
            _save_run(db, run)

    def record_review(self, run_id, status, *, draft=None):
        with self.app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM video_copy_runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                return
            run = json.loads(row["value"])
            if run["status"] != "running":
                return
            run["review_status"] = status
            if status == "running":
                run.update(review_calls=run.get('review_calls', 0)+1, stage="reviewing", unreviewed_body=draft)
            _save_run(db, run)

    def record_meaning_plan(self, run_id, plan, *, raw=None):
        with self.app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM video_copy_runs WHERE id=?", (run_id,)).fetchone()
            if row:
                run = json.loads(row["value"])
                if run["status"] == "running":
                    run.update(meaning_plan=plan, outline_calls=1)
                    if raw is not None:
                        run['meaning_plan_raw'] = raw
                    _save_run(db, run)


def read_rewrite_context(app, user, run_id, error):
    manager = app.state.video_copy
    with app.state.store.transaction() as db:
        run = _run(db, user, run_id, error)
        if run["status"] != "running":
            raise error(409, "run_not_active", "改写已结束或取消")
        project = _project(db, user, run["project_id"], error)
        if project["current_creation_id"] != run["creation_id"] or project["creation_fingerprint"] != run["fingerprint"]:
            raise error(409, "input_changed", "写稿输入已更新，本轮执行停止")
        if any(project.get(key) != run["inputs"][key] for key in run["inputs"]):
            raise error(409, "input_changed", "写稿要求已更新，本轮执行停止")
        row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (run["creation_id"], user)).fetchone()
        if not row:
            raise error(404, "not_found", "创作任务不存在")
        creation = json.loads(row["value"])
        material = _rewrite_material(db, user, creation, run, error)
        # Both the text worker and scoped MCP callers use this ownership and
        # version-checked context; no additional model round trip is required.
        manager.context_seen.add(run_id)
        run["stage"] = "preparing"
        _save_run(db, run)
        return context_for_mode({"run_id": run_id, "project_id": project["id"], "creation_id": creation["id"],
                "creation_version": creation["version"], "selected_text": {
                    "kind": material["source_type"], "text": material["text"],
                    "title": material.get("title") or "改写文案",
                    "source_url": material["url"], "video_source_id": material.get("video_source_id"),
                    "text_id": run["text_id"], "version": run["text_version"]},
                "profile": (run["rewrite_context"]["profile"] if run.get("rewrite_context") else creation["context_snapshot"]["profile"]),
                "source_is_user_script": bool(run.get("script_source")),
                "rewrite_policy_version": run.get("rewrite_context", {}).get("policy", {}).get("version"),
                "rewrite_policy_revision": (run.get("rewrite_context", {}).get("policy", {}).get("distribution") or {}).get("revision") or run.get("rewrite_context", {}).get("policy", {}).get("revision"),
                "rewrite_review_prompt": run.get("rewrite_context", {}).get("policy", {}).get("review_prompt"),
                "rewrite_outline_prompt": run.get("rewrite_context", {}).get("policy", {}).get("outline_prompt"),
                "rewrite_review_execution": run.get("rewrite_context", {}).get("policy", {}).get("review_execution"),
                "rewrite_review_model": run.get("rewrite_context", {}).get("policy", {}).get("review_model"),
                "model_policy": run.get("model_policy", "configured"),
                "inputs": {key: project[key] for key in
                           ("product", "selling_points", "audience", "style", "target_seconds")},
                "target_words": run.get("inputs", {}).get("target_words"),
                "length_policy": run.get("length_policy"),
                "prompt_template_snapshot": run.get("prompt_template_snapshot"),
                "model": run.get("model"),
                "current_draft": (lambda row: json.loads(row["value"]) if row else None)(
                    db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1",
                               (creation["id"],)).fetchone())}, run.get("rewrite_mode", "business"))



def save_rewrite_draft(app, user, run_id, body, error):
    with app.state.store.transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        run = _run(db, user, run_id, error)
        if run["status"] != "running":
            raise error(409, "run_not_active", "改写已结束或取消")
        project = _project(db, user, run["project_id"], error)
        if project["current_creation_id"] != run["creation_id"] or project["creation_fingerprint"] != run["fingerprint"]:
            raise error(409, "input_changed", "写稿输入已更新，本轮执行停止")
        if any(project.get(key) != run["inputs"][key] for key in run["inputs"]):
            raise error(409, "input_changed", "写稿要求已更新，本轮执行停止")
        row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (run["creation_id"], user)).fetchone()
        if not row:
            raise error(404, "not_found", "创作任务不存在")
        creation = json.loads(row["value"])
        if creation["version"] != body.expected_version:
            raise error(409, "version_conflict", "用户已修改稿件，请重新读取，不覆盖修改")
        material = _rewrite_material(db, user, creation, run, error)
        policy = run.get("length_policy")
        if not body.title.strip() or not body.body.strip():
            raise error(400, "invalid_request", "标题和正文不能为空，请提交完整文案")
        number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM creation_revisions WHERE creation_id=?",
                            (creation["id"],)).fetchone()[0]
        refs = ["material:" + material["id"]]
        if run.get("rewrite_mode", "business") in {"persona", "business"} and (
                run["rewrite_context"]["profile"] if run.get("rewrite_context") else creation["context_snapshot"]["profile"]):
            refs.append("profile")
        revision = {"number": number, "title": body.title.strip(), "body": body.body.strip(),
                    "notes": body.notes, "source_refs": refs, "actor": "agent",
                    "created_at": timestamp(), "context_snapshot": creation["context_snapshot"],
                    "materials_snapshot": [material, *creation["materials"][1:]] if run.get("script_source") else creation["materials"]}
        if run.get("rewrite_context"):
            revision.update(rewrite_mode=run["rewrite_mode"],
                            rewrite_profile_snapshot=run["rewrite_context"]["profile"],
                            rewrite_policy_version=run["rewrite_context"]["policy"]["version"])
        if run.get("text_policy") == TEXT_POLICY:
            revision = script_fields(revision, strings=("title", "body", "notes"))
        if policy:
            revision.update(body_length=count_text(revision["body"]), target_words=policy["target"])
        if run.get("prompt_template_snapshot"):
            revision["prompt_template_snapshot"] = run["prompt_template_snapshot"]
        if run.get("candidate_mode"):
            from .video_copy_candidates import stage_candidate
            stage_candidate(db, run, creation, revision)
            run.update(status="completed", stage="completed", finished_at=timestamp())
            _save_run(db, run)
            project["status"] = "reviewing"
            _save_project(db, project)
            return {"run": run, "creation_id": creation["id"], "revision": None}
        db.execute("INSERT INTO creation_revisions VALUES(?,?,?)",
                   (creation["id"], number, encoded(revision)))
        creation["version"] += 1
        creation["status"] = "draft"
        creation["updated_at"] = timestamp()
        db.execute("UPDATE creations SET value=? WHERE id=?", (encoded(creation), creation["id"]))
        run.update(status="completed", stage="completed", revision=number, finished_at=timestamp())
        _save_run(db, run)
        project["status"] = "reviewing"
        _save_project(db, project)
        return {"run": run, "creation_id": creation["id"], "revision": number}


def create_video_copy_router(app, authenticated, error):
    router = APIRouter(prefix="/api/video-copy")
    manager = VideoCopyManager(app, error)
    app.state.video_copy = manager

    def project_detail(db, user, project):
        source = app.state.video_downloads.get_source(user, project["source_id"]) if project["source_id"] else None
        selected = _reference(db, user, project)
        creation = None
        if project["current_creation_id"]:
            row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?",
                             (project["current_creation_id"], user)).fetchone()
            if row:
                from .creation import context_changes
                creation = json.loads(row["value"])
                revisions = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 20",
                                       (creation["id"],)).fetchall()
                revision_values = [json.loads(item["value"]) for item in revisions]
                creation = {**creation, "current_draft": revision_values[0] if revision_values else None,
                            "revisions": [{key: item[key] for key in ("number", "title", "actor", "created_at")}
                                          for item in revision_values],
                            "context_changes": context_changes(db, user, creation["context_snapshot"])}
                creation["is_context_stale"] = bool(creation["context_changes"])
        run = None
        if project["latest_run_id"]:
            row = db.execute("SELECT value FROM video_copy_runs WHERE id=? AND user_id=?",
                             (project["latest_run_id"], user)).fetchone()
            run = json.loads(row["value"]) if row else None
        stale = bool(project["current_creation_id"] and selected and
                     project["creation_fingerprint"] != _fingerprint(db, user, project, selected))
        return {"project": {**project, "is_input_stale": stale}, "source": source,
                "texts": _texts(db, user, project["source_id"]), "reference": selected,
                "creation": creation, "run": run}

    @router.post("/manual-projects")
    def create_manual(body: ManualProjectCreate, auth=Depends(authenticated)):
        return create_manual_owned(str(auth["user"]["id"]), body)

    def create_manual_owned(user, body, *, article=None):
        fields = body.model_dump(exclude={"request_id"}, exclude_none=True)
        if "title" in fields:
            fields["title"] = fields["title"].strip()
        # An article is supplied only by the owned capture-to-draft service.
        payload = encoded({"origin": "direct_script", **fields, **({"article": article} if article else {})})
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload,value FROM video_copy_projects WHERE user_id=? AND request_id=?",
                             (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他稿件输入")
                return {"project": json.loads(old["value"])}
            if body.existing_creation_id:
                row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?",
                                 (body.existing_creation_id, user)).fetchone()
                if not row:
                    raise error(404, "not_found", "稿件不存在或不属于当前账号")
                creation = json.loads(row["value"])
                if creation["version"] != body.expected_version:
                    raise error(409, "version_conflict", "稿件已有新版本，请重新读取后继续")
                row = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1",
                                 (creation["id"],)).fetchone()
                revision = json.loads(row["value"]) if row else None
                if (creation["format"] != "script" or creation["status"] != "approved" or not revision
                        or creation.get("approved_revision") != revision["number"]):
                    raise error(409, "revision_not_approved", "请先确认当前最新口播稿，再进入视频制作")
                kind = "existing_creation"
            else:
                creation = create_user_script_creation(db, user, error, request_id="manual:" + body.request_id,
                                                       title=fields["title"], body=body.body, article=article)
                revision = {"title": fields["title"], "body": body.body, "number": 1}
                kind = "user_text"
            origin = {"kind": kind, "creation_id": creation["id"], "revision": revision["number"],
                      "title": revision["title"], "body": revision["body"]}
            if article is not None:
                origin["article"] = article
            now = timestamp()
            project = {"id": str(uuid.uuid4()), "version": 1, "source_id": None, "text_id": None,
                       "script_origin": origin, "product": revision["title"], "selling_points": "",
                       "audience": "", "style": "", "target_seconds": 60,
                       "current_creation_id": creation["id"], "creation_ids": [creation["id"]],
                       "latest_run_id": None, "status": "reviewing", "created_at": now, "updated_at": now}
            project["creation_fingerprint"] = _fingerprint(db, user, project, _reference(db, user, project))
            assign_number(db, "video_copy_projects", user, project)
            db.execute("INSERT INTO video_copy_projects VALUES(?,?,?,?,?)", (project["id"], user, body.request_id,
                       payload, encoded(project)))
            return {"project": project}

    @router.post("/projects")
    def create(body: ProjectCreate, auth=Depends(authenticated)):
        return create_owned(str(auth["user"]["id"]), body)

    def create_owned(user, body):
        create_fields = body.model_dump(exclude={"request_id"})
        for key in ("target_words", "prompt_template_id", "prompt_template_version"):
            if not create_fields[key]:
                create_fields.pop(key)
        payload = encoded(create_fields)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload,value FROM video_copy_projects WHERE user_id=? AND request_id=?",
                             (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他写稿任务")
                return {"project": json.loads(old["value"])}
            if body.source_id and not _source(db, user, body.source_id):
                raise error(404, "not_found", "参考视频不存在")
            now = timestamp()
            value = {"id": str(uuid.uuid4()), "version": 1, "source_id": body.source_id,
                     "text_id": None, "product": "", "selling_points": "", "audience": "", "style": "",
                     "target_seconds": 60, "current_creation_id": None, "creation_ids": [],
                     "creation_fingerprint": None, "latest_run_id": None, "status": "editing",
                     "created_at": now, "updated_at": now}
            _apply_writing_inputs(db, user, value, body, error)
            assign_number(db, "video_copy_projects", user, value)
            db.execute("INSERT INTO video_copy_projects VALUES(?,?,?,?,?)",
                       (value["id"], user, body.request_id, payload, encoded(value)))
            return {"project": value}

    @router.get("/projects")
    def listing(auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            rows = db.execute("SELECT value FROM video_copy_projects WHERE user_id=? ORDER BY rowid DESC LIMIT 100",
                              (user,)).fetchall()
            return {"items": [json.loads(row["value"]) for row in rows]}

    @router.get("/projects/{project_id}")
    def retrieve(project_id: str, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            return project_detail(db, user, _project(db, user, project_id, error))

    @router.put("/projects/{project_id}/inputs")
    def update_inputs(project_id: str, body: ProjectInputs, auth=Depends(authenticated)):
        return update_inputs_owned(str(auth["user"]["id"]), project_id, body)

    def update_inputs_owned(user, project_id, body, *, workflow_control=None, profile_independent=False):
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            from .workflow_execution_control import require_control
            require_control(db, user, project_id, error, workflow_control)
            project = _project(db, user, project_id, error)
            if profile_independent:
                controlled = (db.execute("SELECT value FROM production_runs WHERE user_id=? AND project_id=? AND id=?",
                    (user, project_id, (workflow_control or {}).get("run_id"))).fetchone() if workflow_control else None)
                provenance = json.loads(controlled["value"]) if controlled else {}
                if not (provenance.get("_estimate_binding") or provenance.get("_estimate_history")):
                    raise error(409, "estimate_required", "请先确认本次制作范围")
                project["_profile_independent"] = True
            if project["version"] != body.expected_version:
                raise error(409, "version_conflict", "写稿输入已变化，请刷新后保留修改")
            if project.get("script_origin") and (body.source_id or body.text_id):
                raise error(409, "origin_conflict", "当前任务使用已有稿件，更换参考素材请新建任务")
            if project.get("generated_origin") and (body.source_id or body.text_id):
                raise error(409, "origin_conflict", "此任务来自生成文案；请新建任务提取视频原文")
            source = _source(db, user, body.source_id)
            if body.source_id and not source:
                raise error(404, "not_found", "参考视频不存在")
            if body.text_id and not _text(db, user, body.source_id, body.text_id):
                raise error(404, "not_found", "选定原文版本不存在")
            project.update(body.model_dump(exclude={"expected_version", "target_words", "prompt_template_id", "prompt_template_version"}))
            _apply_writing_inputs(db, user, project, body, error)
            project["status"] = "editing"
            _save_project(db, project)
            return {"project": project}

    @router.post("/projects/{project_id}/script")
    def save_script(project_id: str, body: ProjectScriptSave, auth=Depends(authenticated)):
        """Save the visible manuscript, optionally accepting it, without invoking AI."""
        return save_script_owned(str(auth["user"]["id"]), project_id, body)

    def save_script_owned(user, project_id, body, *, workflow_control=None):
        if not body.body.strip():
            raise error(422, "empty_script", "请填写口播正文后继续")
        signature = hashlib.sha256(encoded(body.model_dump(exclude={"request_id"})).encode()).hexdigest()
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            from .workflow_execution_control import require_control
            require_control(db, user, project_id, error, workflow_control)
            project = _project(db, user, project_id, error)
            detail = project_detail(db, user, project)
            current = detail["creation"]
            old = project.get("script_saves", {}).get(body.request_id)
            if old:
                if old["signature"] != signature:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他正文，请核对后重试")
                if (project["version"] != old["project_version"] or not current
                        or current["id"] != old["creation_id"] or current["version"] != old["creation_version"]):
                    raise error(409, "version_conflict", "稿件在上次保存后已有变化，请重新读取并核对")
                return detail
            if (project["version"] != body.expected_version
                    or (current["id"] if current else None) != body.expected_creation_id
                    or (current["version"] if current else None) != body.expected_creation_version):
                raise error(409, "version_conflict", "稿件或来源已在另一窗口更新，当前编辑保留，请重新读取并核对")
            if db.execute("SELECT 1 FROM video_copy_runs WHERE project_id=? AND user_id=? AND status IN ('queued','running')",
                          (project_id, user)).fetchone():
                raise error(409, "rewrite_running", "AI 正在改写，请等待完成或取消后继续")
            selected = _reference(db, user, project)
            if not selected:
                raise error(409, "source_required", "请先选用原文或输入一份口播稿")
            fingerprint = _fingerprint(db, user, project, selected)
            # Changed source/context gets a new immutable source snapshot. The old
            # manuscript and media remain in history instead of being overwritten.
            if not current or detail["project"]["is_input_stale"]:
                current = create_video_copy_creation(
                    db, user, error, request_id="script:" + str(uuid.uuid4()),
                    source=_source(db, user, project["source_id"]), source_text=selected,
                    inputs=project, generated_origin=project.get("generated_origin"), context_snapshot=_writing_context(project))
                project["current_creation_id"] = current["id"]
                project["creation_ids"].append(current["id"])
                project["creation_fingerprint"] = fingerprint
            else:
                current = {key: value for key, value in current.items()
                           if key not in {"current_draft", "revisions", "context_changes", "is_context_stale"}}
            row = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1",
                             (current["id"],)).fetchone()
            previous = json.loads(row["value"]) if row else None
            changed = not previous or previous["body"] != body.body
            if changed:
                number = previous["number"] + 1 if previous else 1
                revision = {"number": number, "title": previous["title"] if previous else body.body.strip().splitlines()[0][:40],
                            "body": body.body, "notes": previous["notes"] if previous else "",
                            "source_refs": previous["source_refs"] if previous else ["material:" + m["id"] for m in current["materials"]],
                            "actor": "user", "created_at": timestamp(), "context_snapshot": current["context_snapshot"],
                            "materials_snapshot": current["materials"]}
                db.execute("INSERT INTO creation_revisions VALUES(?,?,?)", (current["id"], number, encoded(revision)))
                current.update(status="draft", approved_revision=None)
            else:
                number = previous["number"]
            if body.approve:
                current.update(status="approved", approved_revision=number)
            current["version"] += 1
            current["updated_at"] = timestamp()
            db.execute("UPDATE creations SET value=? WHERE id=? AND user_id=?", (encoded(current), current["id"], user))
            project["status"] = "approved" if body.approve else "editing"
            project.setdefault("script_saves", {})[body.request_id] = {
                "signature": signature, "project_version": project["version"] + 1,
                "creation_id": current["id"], "creation_version": current["version"]}
            _save_project(db, project)
            return project_detail(db, user, project)

    @router.post("/projects/{project_id}/rewrite")
    async def rewrite(project_id: str, body: RewriteStart, request: Request, auth=Depends(authenticated)):
        return await rewrite_owned(str(auth["user"]["id"]), project_id, body)

    async def rewrite_owned(user, project_id, body, *, workflow_control=None, frozen_rewrite=None):
        config = app.state.local_agent_config(user)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            from .workflow_execution_control import require_control
            require_control(db, user, project_id, error, workflow_control)
            project = _project(db, user, project_id, error)
            source = _source(db, user, project["source_id"])
            selected = _reference(db, user, project)
            script_source = None
            if project.get("script_origin"):
                row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (project["current_creation_id"], user)).fetchone()
                if not row:
                    raise error(404, "not_found", "稿件不存在或不属于当前账号")
                current_creation = json.loads(row["value"])
                row = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1", (current_creation["id"],)).fetchone()
                latest = json.loads(row["value"]) if row else None
                if not latest:
                    raise error(409, "source_required", "请先保存要改写的正文")
                script_source = {"creation_version": current_creation["version"], "revision": latest["number"],
                                 "title": latest["title"], "text": latest["body"],
                                 "material_id": current_creation["materials"][0]["id"] if current_creation["materials"] else "script:" + current_creation["id"]}
                selected = {"id": current_creation["id"] + ":" + str(latest["number"]), "kind": "user_text",
                            "version": latest["number"], "title": latest["title"], "text": latest["body"]}
            if not selected or (not source and not project.get("generated_origin") and not script_source):
                raise error(409, "source_required", "请先选择参考视频和原文版本")
            if not selected["text"].strip():
                raise error(409, "source_required", "请先填写要改写的正文")
            old = db.execute("SELECT payload,value FROM video_copy_runs WHERE user_id=? AND request_id=?",
                             (user, body.request_id)).fetchone()
            old_run = json.loads(old["value"]) if old else {}
            fingerprint_profile_version = old_run.get("fingerprint_profile_version", profile_version(db, user))
            fingerprint = _fingerprint(db, user, project, selected, context_profile_version=fingerprint_profile_version)
            prompt_snapshot = project.get("prompt_template_snapshot")
            # An omitted option follows settings. Replays retain the original
            # choice, including pre-fix requests that implicitly selected GLM.
            model_policy = body.model_policy or old_run.get("model_policy") or "configured"
            payload_value = {"project_id": project_id, "fingerprint": fingerprint,
                             **({"rewrite_mode": body.rewrite_mode} if body.rewrite_mode != "preserve" else {}),
                             **({"candidate_mode": True} if body.candidate_mode else {})}
            if body.expected_profile_version is not None:
                payload_value["expected_profile_version"] = body.expected_profile_version
            if script_source:
                payload_value["script_source"] = script_source
                payload_value["script_inputs"] = {key: project.get(key) for key in
                    ("product", "selling_points", "audience", "style", "target_seconds", *WRITING_FIELDS)}
            payload = encoded({**payload_value, "model_policy": model_policy})
            if old:
                if script_source and old_run.get("script_source"):
                    payload_value["script_source"] = old_run["script_source"]
                    payload = encoded({**payload_value, "model_policy": model_policy})
                legacy_replay = body.model_policy is None and "model_policy" not in old_run and old["payload"] == encoded(payload_value)
                if old["payload"] != payload and not legacy_replay:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他仿写输入")
                return {"run": old_run, "project": project, "creation_id": old_run["creation_id"]}
            if body.expected_project_version is not None and project['version']!=body.expected_project_version:
                raise error(409,'version_conflict','工作流输入已变化，请核对后再改写。')
            if frozen_rewrite is not None:
                if not workflow_control or frozen_rewrite["owner_id"] != str(user) or frozen_rewrite["mode"] != body.rewrite_mode:
                    raise error(409, "rewrite_context_changed", "本次改写设置已变化，请重新开始。")
                rewrite_context = frozen_rewrite
            else:
                from .rewrite_policy import get_policy_snapshot
                rewrite_context = capture_rewrite(db, user, body.rewrite_mode, error, body.expected_profile_version,
                    policy_snapshot=get_policy_snapshot(app))
            if body.rewrite_mode == "business" and not (project["product"].strip() or project["selling_points"].strip()):
                raise error(400, "business_required", "请先在改写设置中填写本次产品或业务事实，再进行业务改编。")
            active = db.execute("SELECT 1 FROM video_copy_runs WHERE user_id=? AND project_id=? AND status IN ('queued','running') LIMIT 1",
                                (user, project_id)).fetchone()
            if active:
                raise error(409, "agent_busy", "请先停止或完成当前仿写任务")
            selected_model = (FAST_REWRITE_MODEL if model_policy == "fast" else
                              (prompt_snapshot or {}).get("model") or (config.model) or "hy3")
            selected_model = rewrite_context["policy"].get("model") or selected_model
            if config.provider == "codex":
                selected_model = config.model
            configured = config.executable
            run_id = str(uuid.uuid4())
            try:
                command = cli_command(config.provider, configured)
                app.state.codebuddy_installer.reserve_agent(app.state.local_agent_busy, task_key(user, "video_copy_runs", run_id), config.provider)
            except (ValueError, RuntimeError) as exc:
                if isinstance(exc, ValueError) and task_key(user, "video_copy_runs", run_id) in app.state.local_agent_busy:
                    raise error(409, "agent_busy", "当前改写任务已在执行，请查看原任务进度") from None
                raise error(409, "codebuddy_unavailable", str(exc)) from None
            try:
                if project["creation_fingerprint"] == fingerprint and project["current_creation_id"]:
                    creation_id = project["current_creation_id"]
                else:
                    creation = create_video_copy_creation(db, user, error,
                        request_id="video-copy:" + str(uuid.uuid4()), source=source,
                        source_text=selected, inputs={k: project[k] for k in
                            ("product", "selling_points", "audience", "style", "target_seconds")},
                        generated_origin=project.get("generated_origin"), context_snapshot=_writing_context(project))
                    creation_id = creation["id"]
                    project["current_creation_id"] = creation_id
                    project["creation_ids"].append(creation_id)
                    project["creation_fingerprint"] = fingerprint
                if workflow_control is not None and getattr(app.state, "workflow_automation", None):
                    app.state.workflow_automation.bind_creation(db, user, project_id, creation_id, workflow_control["run_id"])
                token = secrets.token_urlsafe(32)
                now = timestamp()
                run = {"id": run_id, "text_policy": TEXT_POLICY, "project_id": project_id, "creation_id": creation_id,
                       "source_id": source["id"] if source else None, "text_id": selected["id"],
                       "generated_origin": project.get("generated_origin"),
                       "text_version": selected["version"], "fingerprint": fingerprint,
                       "inputs": {key: project[key] for key in
                                  ("source_id", "text_id", "product", "selling_points", "audience", "style", "target_seconds")},
                       "status": "queued", "stage": "queued", "error": None, "revision": None,
                       "created_at": now, "started_at": None, "finished_at": None}
                run["inputs"].update({key: project.get(key) for key in WRITING_FIELDS})
                run.update(model=selected_model, model_policy=model_policy, rewrite_mode=body.rewrite_mode, prompt_template_snapshot=prompt_snapshot,
                           candidate_mode=bool(body.candidate_mode or script_source),
                           length_policy=rewrite_length_policy(project.get("target_words") or count_text(selected["text"]),
                               priority=rewrite_context["policy"]["version"] == "single-pass-rewrite-v1" or str((rewrite_context["policy"].get("distribution") or {}).get("revision") or rewrite_context["policy"].get("revision", "")).startswith("length-priority-")))
                run.update(rewrite_context=rewrite_context,
                           fingerprint_profile_version=0 if project.get("_profile_independent") else fingerprint_profile_version)
                project["_rewrite_profile_version"] = run["fingerprint_profile_version"]
                if script_source:
                    run["script_source"] = script_source
                assign_number(db, "video_copy_runs", user, run)
                db.execute("INSERT INTO video_copy_runs VALUES(?,?,?,?,?,?,?)",
                           (run_id, user, project_id, body.request_id, payload, "queued", encoded(run)))
                project["latest_run_id"] = run_id
                project["status"] = "rewriting"
                _save_project(db, project)
            except BaseException:
                app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, task_key(user, "video_copy_runs", run_id))
                raise
        task = None
        try:
            prompt = run["rewrite_context"]["policy"]["prompt"]
            env = dict(os.environ)
            # Kept for the scoped compatibility endpoints, never sent to the model child.
            env["SUPERIP_AGENT_TOKEN"] = token
            workdir = app.state.settings.data_dir / "agent-workspaces" / "video-copy" / run_id
            workdir.mkdir(parents=True, exist_ok=True)
            stamp = app.state.local_agent_session_stamp()
            manager.register_token(run_id, user, token, stamp)
            task = asyncio.create_task(manager.execute(run_id, user, command, prompt, env, workdir,
                                                       selected_model, stamp))
            manager.tasks[run_id] = task
            return {"run": run, "project": project, "creation_id": creation_id}
        except Exception as exc:
            # The row has committed but the child does not own the gate yet.
            # Never leave a queued run and a reserved account on setup errors.
            manager.revoke(run_id)
            try:
                manager._set_stage(run_id, "failed", "failed", message=str(exc))
            finally:
                if task:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, task_key(user, "video_copy_runs", run_id))
            if isinstance(exc, error):
                raise
            raise error(503, "rewrite_start_failed", "仿写任务启动失败，请检查本地组件") from exc

    @router.get("/runs/{run_id}")
    def run_status(run_id: str, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            return {"run": _run(db, user, run_id, error)}

    @router.get("/runs/{run_id}/stream")
    async def stream_run(run_id: str, request: Request, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        stamp = app.state.local_agent_session_stamp()
        with app.state.store.transaction() as db:
            _run(db, user, run_id, error)

        async def updates():
            previous = None
            heartbeat = time.monotonic()
            auth_checked = time.monotonic()
            while stamp == app.state.local_agent_session_stamp() and not await request.is_disconnected():
                if time.monotonic() - auth_checked >= 15:
                    try:
                        current_auth = await asyncio.to_thread(authenticated, request)
                    except Exception:
                        break
                    if str(current_auth["user"]["id"]) != user or stamp != app.state.local_agent_session_stamp():
                        break
                    auth_checked = time.monotonic()
                with app.state.store.transaction() as db:
                    value = _run(db, user, run_id, error)
                snapshot = {key: value.get(key) for key in ("id", "status", "stage", "preview_body", "preview_seq", "revision", "error")}
                serialized = encoded(snapshot)
                if serialized != previous:
                    yield serialized + "\n"
                    previous = serialized
                    heartbeat = time.monotonic()
                elif time.monotonic() - heartbeat > 10:
                    yield "\n"
                    heartbeat = time.monotonic()
                if value["status"] not in {"queued", "running"}:
                    break
                await asyncio.sleep(.12)
        return StreamingResponse(updates(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @router.post("/runs/{run_id}/cancel")
    async def cancel(run_id: str, auth=Depends(authenticated)):
        return await cancel_owned(str(auth["user"]["id"]),run_id)

    async def cancel_owned(user,run_id):
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            run = _run(db, user, run_id, error)
            if run["status"] in ("queued", "running"):
                run.update(status="cancelled", stage="cancelled", finished_at=timestamp(),
                           error={"code": "cancelled", "message": "用户已取消仿写"})
                _save_run(db, run)
                project = _project(db, user, run["project_id"], error)
                if project["latest_run_id"] == run_id:
                    project["status"] = "editing"
                    _save_project(db, project)
        manager.revoke(run_id)
        process = manager.processes.get(run_id)
        if process:
            await stop_process_before_release(process)
        task = manager.tasks.get(run_id)
        if task:
            await asyncio.gather(task, return_exceptions=True)
        return {"run": run}

    @router.get("/runs/{run_id}/context")
    def agent_context(run_id: str, request: Request, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            manager.check_run_token(request, _run(db, user, run_id, error))
        return read_rewrite_context(app, user, run_id, error)

    @router.post("/runs/{run_id}/candidate")
    def candidate_action(run_id: str, body: RewriteCandidateAction, auth=Depends(authenticated)):
        return {"run": adopt_owned(str(auth["user"]["id"]), run_id, body)}

    @router.post("/runs/{run_id}/draft")
    def agent_draft(run_id: str, body: AgentDraft, request: Request, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            manager.check_run_token(request, _run(db, user, run_id, error))
        result = save_rewrite_draft(app, user, run_id, body, error)
        return JSONResponse(status_code=400, content=result) if "error" in result else result

    def detail_owned(user, project_id):
        with app.state.store.transaction() as db:
            return project_detail(db, user, _project(db, user, project_id, error))

    def run_owned(user, run_id):
        with app.state.store.transaction() as db:
            return _run(db, user, run_id, error)

    def adopt_owned(user, run_id, body, *, workflow_control=None):
        from .video_copy_candidates import apply_candidate
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            from .workflow_execution_control import require_control
            require_control(db, user, _run(db, user, run_id, error)["project_id"], error, workflow_control)
            return apply_candidate(db, user, run_id, body, error)

    app.state.video_copy_actions = SimpleNamespace(create=create_owned, create_manual=create_manual_owned,
        update_inputs=update_inputs_owned, save_script=save_script_owned, rewrite=rewrite_owned,
        detail=detail_owned, get_run=run_owned, apply_candidate=adopt_owned,cancel=cancel_owned)
    return router
