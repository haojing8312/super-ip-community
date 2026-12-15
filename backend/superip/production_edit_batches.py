"""Durable user-authorized submission of independent numbered edit variants.

Only the existing production service executes work. Reads and startup recovery
never submit or retry a renderer, model, or paid task.
"""
from __future__ import annotations
from .ai_policies import capture as capture_policy, job_scope as policy_job_scope

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import threading
from types import SimpleNamespace
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator

from .business_number_store import assign_number
from .creator import RequestId, timestamp
from .ip_profile import StrictInput, encoded
from .media_runner import MediaFailure
from .material_library import MaterialRef, freeze_materials

AUTH_ERRORS = {"invalid_session", "account_disabled", "login_required", "unauthenticated",
               "agent_session_changed", "session_changed", "session_unavailable"}
SOURCE_ERRORS = {"input_changed", "asset_changed", "stale_input", "source_not_current",
                 "revision_not_approved", "version_conflict", "not_found"}


class EditBatchCreate(StrictInput):
    video_aspect: str | None = Field(default=None, pattern="^(landscape|portrait)$")
    request_id: RequestId
    project_id: str = Field(min_length=1, max_length=128)
    source_job_id: str = Field(min_length=1, max_length=128)
    effect_ids: list[str] = Field(min_length=1, max_length=8)
    presenter_mode: str = Field(default="presenter", pattern="^(presenter|narration)$")
    instruction: str = Field(default="", max_length=6000)
    materials: list[MaterialRef] | None = Field(default=None, max_length=5000)
    required_article_images: list[str] = Field(default_factory=list, max_length=300)

    @field_validator("effect_ids")
    @classmethod
    def effects(cls, values):
        from .editing_methods import METHOD_IDS
        from .editing_retirement import RETIRED_IDS
        if len(values) != len(set(values)) or any(value not in (*METHOD_IDS, *RETIRED_IDS) and not __import__("re").fullmatch(r"tpl\.[a-z0-9-]{1,48}\.[a-zA-Z0-9_-]{1,40}", value) for value in values):
            raise ValueError("请选择不重复的有效剪辑方式")
        return values


def _guard(creation):
    return {key: creation[key] for key in ("id", "version", "revision", "source_hash")}


def _failure(exc):
    code = getattr(exc, "code", "submission_uncertain")
    # Do not expose arbitrary exception strings, local paths, or provider details.
    message = ("登录状态已变化，请重新登录后继续。" if code in AUTH_ERRORS else
               "原视频或正文已变化，请重新选择视频。" if code in SOURCE_ERRORS else
               "暂时无法确认提交结果，请稍后继续原批次。" if code == "submission_uncertain" else
               "此剪辑暂时无法提交，其他结果会保留。")
    return {"code": code, "message": message}


class ProductionEditBatchManager:
    def __init__(self, app, error, *, resolve_effect=None, list_effects=None, actions=None, table="production_edit_batches"):
        if table not in {"production_edit_batches", "ai_edit_effect_batches"}:
            raise ValueError("Unknown edit batch table")
        self.table, self._actions = table, actions
        self.app, self.error = app, error
        self.resolve_effect, self.list_effects = resolve_effect, list_effects
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="edit-batch-submit")
        self.pending = set()
        self.stopping = threading.Event()
        self.schema_store = None

    @property
    def actions(self):
        return self._actions if self._actions is not None else self.app.state.production_actions

    @property
    def store(self):
        store = self.app.state.store
        with self.lock:
            if self.schema_store is not store:
                with store.transaction() as db:
                    db.execute(f"""CREATE TABLE IF NOT EXISTS {self.table} (
                        id TEXT PRIMARY KEY,user_id TEXT NOT NULL,project_id TEXT NOT NULL,
                        request_id TEXT NOT NULL,payload TEXT NOT NULL,value TEXT NOT NULL,
                        UNIQUE(user_id,request_id))""")
                self.schema_store = store
        return store

    def _read(self, user, identifier, db=None):
        query = f"SELECT value FROM {self.table} WHERE user_id=? AND id=?"
        row = db.execute(query, (user, identifier)).fetchone() if db is not None else self.store.one(query, (user, identifier))
        if not row:
            raise self.error(404, "not_found", "剪辑批次不存在或不属于当前账号")
        return json.loads(row["value"])

    def _save(self, user, batch):
        batch["updated_at"] = timestamp()
        with self.store.transaction() as db:
            db.execute(f"UPDATE {self.table} SET value=? WHERE user_id=? AND id=?",
                       (encoded(batch), user, batch["id"]))

    def _catalog(self, ids, snapshots=None, *, user=None, workflow_snapshots=None, video_aspect=None):
        from .editing_methods import resolve_effect, list_effects
        data_dir = getattr(getattr(self.app.state, "settings", None), "data_dir", None)
        listing = self.list_effects(data_dir) if self.list_effects else list_effects(data_dir, include_legacy=True)
        available = {item["id"]: item for item in listing}
        result = []
        for effect_id in ids:
            previous = next((item for item in [*(snapshots or []), *(workflow_snapshots or [])] if item["id"] == effect_id), None)
            if not (previous and effect_id.startswith("tpl.")) and not available.get(effect_id, {}).get("available"):
                raise self.error(409, "effect_unavailable", "所选剪辑暂不可用，请选择其他方式")
            if user is not None and hasattr(self.actions, "validate_edit_method"):
                self.actions.validate_edit_method(user, effect_id)
            previous = next((item for item in [*(snapshots or []), *(workflow_snapshots or [])] if item["id"] == effect_id), None)
            try:
                effect = (self.resolve_effect or resolve_effect)(effect_id,
                    revision=previous["revision"] if previous else None, data_dir=data_dir)
            except MediaFailure as exc:
                raise self.error(409, exc.code, "所选剪辑暂不可用，请选择其他方式") from None
            if video_aspect:
                aspects = effect.get("aspects") or ([effect["aspect"]] if effect.get("aspect") else list(effect.get("native_pack_refs", {})))
                if aspects and video_aspect not in aspects:
                    raise self.error(409, "template_aspect_mismatch", "模板与本次成片比例不一致，请重新选择。")
            frozen = {key: deepcopy(effect[key]) for key in ("id", "revision", "schema", "files", "sample", "provenance", "engine", "native_pack_ref", "native_pack_refs", "native_style_id", "native_bundle_digest") if key in effect}
            if previous is not None and frozen != {k:v for k,v in previous.items() if k!='_template_inputs'}:
                raise self.error(409, "effect_changed", "所选剪辑已更新，请重新选择")
            if effect.get('profile') in {'motiongit-content-v1', 'motiongit-content-v2'} and user is not None:
                from .motiongit_template_inputs import snapshot
                frozen['_template_inputs']=deepcopy(previous['_template_inputs']) if previous is not None and '_template_inputs' in previous else snapshot(data_dir,user,effect)
            result.append(frozen)
        return result

    def _freeze_context(self, context):
        return {"_creation": _guard(context["creation"]), "_source": deepcopy(context["source"])}

    @policy_job_scope(2)
    def _create_child(self, user, batch, child, effect, stamp):
        from .editing_methods import engine_for
        return self.actions.create(user, {"request_id": child["request_id"],
            "project_id": batch["project_id"], "source_job_id": batch["source_job_id"], "kind": "edit",
            "options": {**({"presenter_mode": "narration"} if batch.get("presenter_mode") == "narration" else {}), "engine": engine_for(effect["id"]), "effect_id": effect["id"], "effect_revision": effect["revision"],
                        "instruction": batch["instruction"], **({"materials": batch["materials"]} if "materials" in batch else {}),
                        **({"required_article_images": batch["required_article_images"]} if batch.get("required_article_images") else {})}},
            expected_creation=batch["_creation"], expected_session=stamp, edit_batch_id=batch["id"],
            **({"workflow_control": batch["_workflow_control"]} if batch.get("_workflow_control") else {}))

    def _context(self, user, batch):
        context = self.actions.validate_edit_source(user, batch["project_id"], batch["source_job_id"], **({"presenter_mode": "narration"} if batch.get("presenter_mode") == "narration" else {}))
        if _guard(context["creation"]) != batch["_creation"]:
            raise self.error(409, "input_changed", "正文已变化，请重新选择视频")
        if context["source"].get("output") != batch["_source"].get("output"):
            raise self.error(409, "source_not_current", "原视频已变化，请重新选择视频")

    def create(self, user, body, *, workflow_control=None, authorize_start=False):
        if isinstance(body, dict):
            body = EditBatchCreate.model_validate(body)
        payload = body.model_dump()
        if not payload.get("video_aspect"):
            payload.pop("video_aspect", None)
        if body.presenter_mode == "presenter":
            payload.pop("presenter_mode", None)
        if body.materials is None:
            payload.pop("materials", None)
        if not body.required_article_images:
            payload.pop("required_article_images", None)
        with self.lock:
            stamp = self.actions.authorize(user)
            row = self.store.one(f"SELECT payload,value FROM {self.table} WHERE user_id=? AND request_id=?",
                                 (user, body.request_id))
            if row:
                if json.loads(row["payload"]) != payload:
                    raise self.error(409, "idempotency_conflict", "这次提交编号已用于其他内容，请重新提交")
                batch = json.loads(row["value"])
                from .editing_retirement import retired_selection
                if any(retired_selection(item) for item in batch['effect_ids']):
                    return self.get(user, batch['id'])
                if workflow_control is not None:
                    from .workflow_execution_control import require_control
                    with self.store.transaction() as db:
                        require_control(db, user, body.project_id, self.error, workflow_control)
                    if batch.get("_workflow_control", {}).get("run_id") not in {None, workflow_control["run_id"]}:
                        raise self.error(409, "workflow_control_changed", "此剪辑批次不属于当前制作流程")
                    batch["_workflow_control"] = dict(workflow_control)
                    if batch.get("_workflow_stop"):
                        batch.update(_workflow_stop=False, _submission_status="interrupted")
                missing = any(not child.get("job_id") and not child.get("error") for child in batch["children"])
                if batch["_submission_status"] != "cancelled" and missing:
                    self._context(user, batch)
                    self._catalog(batch["effect_ids"], batch["_effects"], user=user)
                    batch.update(_session_stamp=stamp, _submission_status="queued", error=None)
                    self._save(user, batch)
                    self._schedule(user, batch["id"])
                return self.get(user, batch["id"])
            from .editing_retirement import require_supported
            for effect_id in body.effect_ids:
                try: require_supported(effect_id)
                except MediaFailure as exc: raise self.error(410, exc.code, exc.message) from None
            context = self.actions.validate_edit_source(user, body.project_id, body.source_job_id, **({"presenter_mode": "narration"} if body.presenter_mode == "narration" else {}))
            workflow_snapshots = []
            if workflow_control is not None:
                from .workflow_execution_control import require_control
                with self.store.transaction() as db:
                    require_control(db, user, body.project_id, self.error, workflow_control)
                    row = db.execute("SELECT value FROM production_runs WHERE id=? AND user_id=? AND project_id=?", (workflow_control["run_id"], user, body.project_id)).fetchone()
                    run = json.loads(row[0]) if row else {}
                    if run.get("schema_version") == 2:
                        if not set(body.effect_ids) <= set(run.get("configuration", {}).get("editing", {}).get("effect_ids", [])):
                            raise self.error(409, "effect_changed", "剪辑选择与原任务不一致，请重新查看任务。")
                        workflow_snapshots = run.get("_editing_template_snapshots", [])
            aspect = payload.get("video_aspect")
            if workflow_control is not None:
                frozen_aspect = run.get("preset_snapshot", {}).get("options", {}).get("video_aspect")
                if frozen_aspect and aspect and frozen_aspect != aspect:
                    raise self.error(409, "source_aspect_mismatch", "成片比例与原任务不一致，请重新查看任务。")
                aspect = frozen_aspect or aspect
            source = (context.get("source") or {}).get("output") or {}
            if aspect and body.presenter_mode == "presenter" and source.get("width") and source.get("height"):
                width, height = source["width"], source["height"]
                if not (width > height if aspect == "landscape" else height > width):
                    raise self.error(409, "source_aspect_mismatch", "人物视频与本次成片比例不一致，请重新选择。")
            effects = self._catalog(body.effect_ids, user=user, workflow_snapshots=workflow_snapshots,
                                    **({"video_aspect": aspect} if aspect else {}))
            if self.actions.session_stamp() != stamp:
                raise self.error(409, "session_changed", "登录状态已变化，请重新登录后继续")
            identifier, now = str(uuid4()), timestamp()
            batch = {**payload, "_ai_policy_snapshot": capture_policy(), "id": identifier, "created_at": now, "updated_at": now,
                     "error": None, "children": [
                         {"effect_id": effect_id, "request_id": f"edit-batch:{identifier}:{effect_id}",
                          "job_id": None, "error": None} for effect_id in body.effect_ids],
                     "_submission_status": "queued", "_session_stamp": stamp,
                     **self._freeze_context(context), "_effects": effects}
            if authorize_start:
                batch["_mcp_media_start"] = True
            if workflow_control is not None:
                batch["_workflow_control"] = dict(workflow_control)
            with self.store.transaction() as db:
                # Serialize the check and insertion across connections/managers.
                # No renderer, model call or background submission is inside it.
                db.execute("BEGIN IMMEDIATE")
                concurrent = db.execute(f"SELECT payload,value FROM {self.table} WHERE user_id=? AND request_id=?",
                                        (user, body.request_id)).fetchone()
                if concurrent:
                    if json.loads(concurrent["payload"]) != payload:
                        raise self.error(409, "idempotency_conflict", "这次提交编号已用于其他内容，请重新提交")
                else:
                    from .editing_batch_guard import require_new_batch
                    try:
                        require_new_batch(db, self.table, user, batch, self.error)
                    except Exception as exc:
                        if getattr(exc, 'code', None) == 'edit_already_active':
                            self._record_rejection(user, batch, exc)
                        raise
                    from .article_short import freeze_article
                    try:
                        article = freeze_article(self.app, db, user, context.get("creation", {}), effects,
                                                 payload.get("materials"), body.required_article_images)
                    except MediaFailure as exc:
                        raise self.error(409, exc.code, exc.message) from None
                    if article:
                        batch["_article_source"], batch["_material_candidates"] = article
                    elif body.materials is not None:
                        try:
                            batch["_material_candidates"] = freeze_materials(self.app, db, user, payload["materials"],
                                context.get("creation", {}).get("body", context.get("text", "")) + " " + body.instruction)
                        except MediaFailure as exc:
                            raise self.error(409, exc.code, exc.message) from None
                    batch['_template_inputs']={selected['id']:deepcopy(selected['_template_inputs']) for selected in effects if '_template_inputs' in selected}
                    assign_number(db, self.table, user, batch)
                    db.execute(f"INSERT INTO {self.table} VALUES(?,?,?,?,?,?)",
                               (identifier, user, body.project_id, body.request_id, encoded(payload), encoded(batch)))
            if concurrent:
                # Read only after releasing the transaction, never resubmit here.
                return self.get(user, json.loads(concurrent["value"])["id"])
            self._schedule(user, identifier)
            return self.get(user, identifier)

    def _record_rejection(self, user, batch, conflict):
        try:
            from .diagnostics.context import owner_key
            from .diagnostics.submission import request_hash
            self.app.state.support_diagnostics.record('edit_batch_rejected', component='editing',
                code='edit_already_active', visibility='member', owner_key=owner_key(user),
                project_id=batch['project_id'], source_job_id=batch['source_job_id'],
                task_id=getattr(conflict, 'active_edit_job_id', None) or getattr(conflict, 'active_edit_batch_id', None),
                parent_task_id=getattr(conflict, 'active_edit_batch_id', None),
                business_request_hash=request_hash(batch['request_id']),
                submission_origin='workflow' if batch.get('_workflow_control') else 'direct')
        except Exception:
            pass

    def _schedule(self, user, identifier):
        key = (user, identifier)
        if key in self.pending or self.stopping.is_set():
            return
        self.pending.add(key)
        self.pool.submit(self._submit, user, identifier)

    def _attach(self, user, identifier, index, job):
        with self.lock:
            batch = self._read(user, identifier)
            child = batch["children"][index]
            if not self._matches_child(batch, child, job):
                raise self.error(409, "edit_batch_child_mismatch", "视频版本与这次提交不一致，请重新查看任务")
            batch["children"][index].update(job_id=job["id"], error=None)
            self._save(user, batch)
            cancelled = batch["_submission_status"] == "cancelled" and not batch.get("_workflow_stop")
        if cancelled and job["status"] in {"queued", "running"}:
            self.actions.cancel(user, job["id"])

    @staticmethod
    def _matches_child(batch, child, job):
        from .editing_methods import engine_for
        effect = next((item for item in batch["_effects"] if item["id"] == child["effect_id"]), None)
        options = job.get("inputs", {}).get("options", {})
        return bool(effect and job.get("id") and job.get("request_id") == child["request_id"]
                    and job.get("project_id") == batch["project_id"] and job.get("kind") == "edit"
                    and job.get("source_job_id") == batch["source_job_id"]
                    and job.get("creation_id") == batch["_creation"]["id"]
                    and job.get("revision") == batch["_creation"]["revision"]
                    and options.get("engine") == engine_for(effect["id"])
                    and options.get("effect_id") == effect["id"] and options.get("effect_revision") == effect["revision"]
                    and options.get("instruction", "") == batch["instruction"]
                    and options.get("materials") == batch.get("materials")
                    and options.get("required_article_images", []) == batch.get("required_article_images", [])
                    and job.get("edit_batch_id") == batch["id"] and job.get("parent_task_id") == batch["id"])

    def _submit(self, user, identifier):
        try:
            index = 0
            while not self.stopping.is_set():
                with self.lock:
                    batch = self._read(user, identifier)
                    if batch["_submission_status"] not in {"queued", "submitting"}:
                        return
                    if index >= len(batch["children"]):
                        batch["_submission_status"] = "submitted"
                        self._save(user, batch)
                        return
                    child = batch["children"][index]
                    if child.get("job_id") or child.get("error"):
                        index += 1
                        continue
                    batch["_submission_status"] = "submitting"
                    self._save(user, batch)
                # Lookup is mandatory even when parent has no recorded child id.
                found = self.actions.find(user, child["request_id"])["job"]
                if found:
                    self._attach(user, identifier, index, found)
                    index += 1
                    continue
                try:
                    stamp = self.actions.authorize(user)
                    if stamp != batch["_session_stamp"] or self.actions.session_stamp() != stamp:
                        raise self.error(409, "session_changed", "登录状态已变化，请重新登录后继续")
                    self._context(user, batch)
                    with self.lock:
                        if self._read(user, identifier)["_submission_status"] == "cancelled" or self.stopping.is_set():
                            return
                    effect = next(item for item in batch["_effects"] if item["id"] == child["effect_id"])
                    result = self._create_child(user, batch, child, effect, stamp)
                    job = result["job"]
                    if job.get("request_id") != child["request_id"] or job.get("project_id") != batch["project_id"] or job.get("kind") != "edit":
                        raise self.error(502, "submission_uncertain", "暂时无法确认提交结果")
                    self._attach(user, identifier, index, job)
                except Exception as exc:
                    # Submission may have committed before its response was lost.
                    found = self.actions.find(user, child["request_id"])["job"]
                    if found:
                        self._attach(user, identifier, index, found)
                    else:
                        failure = _failure(exc)
                        with self.lock:
                            current = self._read(user, identifier)
                            if current["_submission_status"] == "cancelled":
                                return
                            if failure["code"] in AUTH_ERRORS | SOURCE_ERRORS | {"submission_uncertain"}:
                                current.update(_submission_status="needs_input" if failure["code"] in SOURCE_ERRORS else "interrupted", error=failure)
                                self._save(user, current)
                                return
                            current["children"][index]["error"] = failure
                            self._save(user, current)
                index += 1
        except Exception:
            with self.lock:
                batch = self._read(user, identifier)
                if batch["_submission_status"] != "cancelled":
                    batch.update(_submission_status="interrupted", error={"code": "submission_uncertain",
                                 "message": "暂时无法确认提交结果，请稍后继续原批次。"})
                    self._save(user, batch)
        finally:
            with self.lock:
                self.pending.discard((user, identifier))
                # A foreground retry can queue the same immutable request while
                # the prior submitter is leaving. Honor that explicit retry once
                # its old worker has released the slot; never restart interrupted
                # work merely because a worker ended.
                if not self.stopping.is_set() and self._read(user, identifier)["_submission_status"] == "queued":
                    self._schedule(user, identifier)

    def get(self, user, identifier):
        with self.lock:
            batch = self._read(user, identifier)
        jobs = []
        for child in batch["children"]:
            job = (self.actions.get(user, child["job_id"])["job"] if child.get("job_id") else
                   self.actions.find(user, child["request_id"])["job"])
            if job and self._matches_child(batch, child, job):
                jobs.append(job)
                child["job_id"] = job["id"]
            elif job:
                child.update(job_id=None, error={"code": "edit_batch_child_mismatch", "message": "视频版本与这次提交不一致，请重新查看任务"})
        states = [job["status"] for job in jobs]
        control = batch["_submission_status"]
        missing = any(not child.get("job_id") and not child.get("error") for child in batch["children"])
        if control == "cancelled": status = "cancelled"
        elif "running" in states: status = "running"
        elif "queued" in states: status = "queued"
        elif len(jobs) == len(batch["children"]) and all(state == "succeeded" for state in states): status = "succeeded"
        elif missing and control in {"interrupted", "needs_input"}: status = control
        elif missing and control in {"queued", "submitting"}: status = "queued"
        elif "succeeded" in states: status = "partial"
        elif "interrupted" in states or "reconciliation_required" in states: status = "interrupted"
        elif states and all(state == "cancelled" for state in states): status = "cancelled"
        else: status = "failed"
        public = {key: value for key, value in batch.items() if not key.startswith("_")}
        if status == "succeeded":
            public["error"] = None
        public.update(status=status, jobs=jobs, errors=[{"effect_id": child["effect_id"], **child["error"]}
                                                     for child in batch["children"] if child.get("error")])
        return public

    def listing(self, user, project_id=None):
        query, args = f"SELECT id FROM {self.table} WHERE user_id=?", [user]
        if project_id is not None:
            query += " AND project_id=?"
            args.append(project_id)
        return [self.get(user, row["id"]) for row in self.store.all(query + " ORDER BY rowid DESC", args)]

    def cancel(self, user, identifier):
        self.actions.authorize(user)
        with self.lock:
            batch = self._read(user, identifier)
            batch["_submission_status"] = "cancelled"
            batch["cancel_requested"] = True
            self._save(user, batch)
        for child in batch["children"]:
            job = self.actions.find(user, child["request_id"])["job"]
            if job and self._matches_child(batch, child, job) and job["status"] in {"queued", "running"}:
                self.actions.cancel(user, job["id"])
        return self.get(user, identifier)

    def recover(self):
        with self.lock:
            for row in self.store.all(f"SELECT user_id,value FROM {self.table}"):
                batch = json.loads(row["value"])
                if batch["_submission_status"] in {"queued", "submitting"}:
                    batch.update(_submission_status="interrupted", error={"code": "service_restart",
                                 "message": "应用已重新启动，已保留原任务。继续后只提交尚未开始的剪辑。"})
                    self._save(row["user_id"], batch)

    def shutdown(self):
        self.stopping.set()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.recover()


def create_production_edit_batches_router(app, authenticated, error):
    router = APIRouter(prefix="/api/production/edit-batches")
    manager = ProductionEditBatchManager(app, error)
    app.state.production_edit_batches = manager
    app.state.edit_batch_actions = SimpleNamespace(create=manager.create, get=manager.get,
                                                   listing=manager.listing, cancel=manager.cancel)

    def user(auth): return str(auth["user"]["id"])
    def foreground(request):
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户选择效果并开始剪辑")

    @router.post("")
    def create(body: EditBatchCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        from .task_speech_fees import mcp_task_start
        return {"batch": manager.create(user(auth), body, authorize_start=mcp_task_start(request))}

    @router.get("")
    def listing(project_id: str | None = None, auth=Depends(authenticated)):
        return {"items": manager.listing(user(auth), project_id)}

    @router.get("/{identifier}")
    def get(identifier: str, auth=Depends(authenticated)):
        return {"batch": manager.get(user(auth), identifier)}

    @router.post("/{identifier}/cancel")
    def cancel(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"batch": manager.cancel(user(auth), identifier)}

    return router
