"""Source-bound publishing copy and channel cover sets, shared by the local API."""
from __future__ import annotations
from .ai_policies import capture as capture_policy, scope as policy_scope

from copy import deepcopy
import base64
import hashlib
import io
import json
from pathlib import Path
import threading
import time
from uuid import uuid4
import zipfile
import unicodedata
from datetime import datetime

from fastapi import Depends, Request, Response
from fastapi.responses import FileResponse
from pydantic import Field, field_validator

from .local_files import file_route
from .ip_profile import encoded
from .creator import timestamp
from .business_number_store import assign_number
from .production import (StrictInput, Metadata, JobCreate, Identifier, RequestId,
                         _current, _current_metadata, _workspace, _save_workspace,
                         _read, _stale, _sha256, _select, _redact)

CHANNELS = ("douyin", "xiaohongshu", "wechat_channels", "bilibili", "kuaishou")
NAMES = dict(zip(CHANNELS, ("抖音", "小红书", "视频号", "B站", "快手")))
POLICY_VERSION = "20261014-1"


def local_title_layers(text, width, height):
    """Fit user text inside the canvas instead of clipping a long single line."""
    size = min(width / 12, 96)
    while True:
        limit = max(4, int(width * .82 / (size * .55)))
        lines, current, units = [], "", 0
        for char in text:
            cost = 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
            if char == "\n" or units + cost > limit:
                if current: lines.append(current)
                current, units = "", 0
                if char == "\n": continue
            current += char; units += cost
        if current: lines.append(current)
        if len(lines) * size * 1.5 <= height * .42 or size <= 18: break
        size *= .9
    return [{"text": "\n".join(lines), "x": width / 2, "y": height * .72,
             "font_size": size, "color": "#DEC28D"}]


class ChannelCopy(StrictInput):
    title: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=10000)
    short_title: str = Field(default="", max_length=200)
    tags: list[str] | None = Field(default=None, max_length=30)

    @field_validator("tags")
    @classmethod
    def valid_tags(cls, value):
        return Metadata.short_strings(value) if value is not None else value


class WorkspaceMetadata(StrictInput):
    title: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=10000)
    tags: list[str] = Field(default_factory=list, max_length=30)
    cover_lines: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("tags", "cover_lines")
    @classmethod
    def short_strings(cls, value):
        return Metadata.short_strings(value)


class WorkspaceUpdate(StrictInput):
    expected_version: int = Field(ge=1)
    expected_metadata_version: int = Field(ge=1)
    expected_source_job_id: Identifier | None = None
    channels: list[str] = Field(max_length=5)
    metadata: WorkspaceMetadata
    follow_title: bool = True
    cover_text: str = Field(default="", max_length=200)
    instruction: str = Field(default="", max_length=6000)
    creation_id: Identifier
    revision: int = Field(ge=1)
    channel_metadata: dict[str, ChannelCopy] = Field(default_factory=dict, max_length=5)
    candidate_job_id: Identifier | None = None
    undo_metadata: WorkspaceMetadata | None = None
    person_mode: str = "auto"
    person_asset_id: Identifier | None = None
    default_person: bool | None = None


class BatchCreate(StrictInput):
    request_id: RequestId
    expected_version: int = Field(ge=1)
    source_job_id: Identifier
    mode: str = "missing"
    engine: str = "codebuddy"
    slots: list[str] = Field(default_factory=list, max_length=10)
    reference: bool = False
    plan_only: bool = False
    confirmed_calls: int | None = Field(default=None, ge=0, le=6)
    background_asset_id: Identifier | None = None
    channel_instruction: str | None = Field(default=None, max_length=6000)
    channel_text: str | None = Field(default=None, max_length=200)


class CoverSelection(StrictInput):
    expected_version: int = Field(ge=1)
    slot: str
    job_id: Identifier


class FrameChoice(StrictInput):
    expected_version: int = Field(ge=1)
    source_job_id: Identifier
    at: float = Field(ge=0, allow_inf_nan=False)
    frame_index: int | None = Field(default=None, ge=0)


class CoverRestore(StrictInput):
    expected_version: int = Field(ge=1)
    slot: str


def source_key(creation):
    return f"{creation['id']}:{creation['revision']}"


def saved_state(db, user, project, creation):
    row = db.execute("SELECT value FROM production_title_cover WHERE user_id=? AND project_id=? AND source_key=?",
                     (user, project, source_key(creation))).fetchone()
    return json.loads(row["value"]) if row else {
        "version": 1, "channels": [], "follow_title": False, "cover_text": "", "instruction": "",
        "selected": {}, "history": [], "channel_metadata": {}, "source_key": source_key(creation)}


def save_state(db, user, project, creation, state):
    state["version"] += 1
    db.execute("INSERT INTO production_title_cover VALUES(?,?,?,?) ON CONFLICT(user_id,project_id,source_key) DO UPDATE SET value=excluded.value",
               (user, project, source_key(creation), encoded(state)))


def effective_text(db, user, project, creation, state):
    metadata = _current_metadata(_workspace(db, user, project), creation)
    return metadata["title"] if state["follow_title"] else state["cover_text"]


def uploaded_cover(inputs):
    # New complete-image uploads are independent of AI typography/person settings.
    # Older jobs retain their original matching policy.
    return inputs.get("engine") == "local" and bool(inputs.get("background")) and inputs.get("background_fit") in {"contain", "contain_blur"}


def person_matches(inputs, state):
    mode = state.get("person_mode", "auto")
    if mode == "none":
        return inputs.get("person_mode") == "none"
    if mode == "selected":
        return inputs.get("person_reference", {}).get("id") == state.get("person_asset_id")
    return True


def cover_matches(db, user, job, creation):
    """Called by production._stale without re-entering production job traversal."""
    state = saved_state(db, user, job["project_id"], creation)
    inputs = job["_runner_inputs"]
    if uploaded_cover(inputs):
        return True
    base_text = effective_text(db, user, job["project_id"], creation, state)
    return person_matches(inputs, state) and any(inputs.get("cover_text") == state.get("channel_texts", {}).get(s.split(":")[0], base_text)
               and inputs.get("instruction", "") == state.get("channel_instructions", {}).get(s.split(":")[0], state["instruction"])
               for s in inputs.get("channel_slots", []) or ["general:main"])


from .cover_platforms import channel_slots, layout_snapshot


class TitleCoverService:
    def __init__(self, app, error, backend=None):
        from .title_cover_backend import ProductionTitleCoverBackend
        self.app, self.error = app, error
        self.backend = backend or ProductionTitleCoverBackend(app, error)
        self.running, self.lock, self.stop = set(), threading.RLock(), threading.Event()
        self.threads = {}
        self._schema_store = None
        if getattr(app.state, "store", None) is not None:
            self.initialize()

    def initialize(self):
        with self.lock:
            store = self.app.state.store
            if self._schema_store is store:
                return
            with store.transaction() as db:
                db.execute("CREATE TABLE IF NOT EXISTS production_title_cover(user_id TEXT,project_id TEXT,source_key TEXT,value TEXT,PRIMARY KEY(user_id,project_id,source_key))")
                db.execute("CREATE TABLE IF NOT EXISTS production_cover_batches(id TEXT PRIMARY KEY,user_id TEXT,project_id TEXT,request_id TEXT,value TEXT,UNIQUE(user_id,request_id))")
                db.execute("CREATE TABLE IF NOT EXISTS production_cover_people(user_id TEXT PRIMARY KEY,asset_id TEXT)")
            self._schema_store = store

    def source(self, db, user, project, creation):
        return self.backend.source(db, user, project, creation)

    def text(self, db, user, project, creation, state):
        metadata = _current_metadata(self.backend.workspace(db, user, project), creation)
        return metadata["title"] if state["follow_title"] else state["cover_text"]

    def linked_person(self, db, user, project, creation):
        source = self.source(db, user, project, creation)
        seen = set()
        while source and source["id"] not in seen:
            seen.add(source["id"])
            shots = source.get("_runner_inputs", {}).get("shots", [])
            linked = next((s.get("avatar") for s in shots if s.get("avatar", {}).get("kind") in {"image", "avatar_image"}), None)
            if linked:
                from .production import _asset
                try:
                    asset = _asset(db, user, linked["id"], {"image", "avatar_image"}, self.error)
                    return asset["id"] if Path(asset["path"]).is_file() else None
                except Exception as exc:
                    if getattr(exc, "status", getattr(exc, "status_code", None)) == 404:
                        return None
                    raise
            parent = source.get("source_job_id")
            source = self.backend.read_job(db, user, parent) if parent else None
        return None

    def view(self, db, user, project):
        from .publishing_rules import public_rules
        creation = self.backend.current(db, user, project)
        state = saved_state(db, user, project, creation)
        workspace = self.backend.workspace(db, user, project)
        source = self.source(db, user, project, creation)
        slots = [dict(slot) for slot in channel_slots(source or {}) if slot["channel"] in state["channels"]]
        for slot in slots:
            identifier = state["selected"].get(slot["key"])
            job = self.backend.read_job(db, user, identifier) if identifier else None
            slot.update(job_id=identifier, ready=bool(job and job["status"] == "succeeded"
                and job["source_job_id"] == (source or {}).get("id") and not self.backend.stale(db, user, job)
                and job["output"]["width"] == slot["width"] and job["output"]["height"] == slot["height"]),
                file_url=self.backend.file_url(identifier) if job and job["status"] == "succeeded" else None)
            slot["uploaded"] = bool(job and uploaded_cover(job["_runner_inputs"]))
            if slot["ready"] and not slot["uploaded"]:
                slot["ready"] = (person_matches(job["_runner_inputs"], state)
                    and job["_runner_inputs"].get("instruction", "") == state.get("channel_instructions", {}).get(slot["channel"], state["instruction"])
                    and job["_runner_inputs"].get("cover_text") == state.get("channel_texts", {}).get(slot["channel"], self.text(db, user, project, creation, state)))
        batches = [self.public(json.loads(row["value"])) for row in db.execute(
            "SELECT value FROM production_cover_batches WHERE user_id=? AND project_id=? ORDER BY rowid DESC LIMIT 30", (user, project))
            if json.loads(row["value"])["source_key"] == source_key(creation)]
        metadata = _current_metadata(workspace, creation)
        default = db.execute("SELECT asset_id FROM production_cover_people WHERE user_id=?", (user,)).fetchone()
        from .production_ai_cover import default_cover_instruction
        general_id = workspace['selected'].get('cover')
        general = self.backend.read_job(db, user, general_id) if general_id else None
        final_ready = bool(general and general['status'] == 'succeeded'
            and general['source_job_id'] == (source or {}).get('id')
            and general.get('_runner_inputs', {}).get('channel_slots') == ['general:final']
            and not self.backend.stale(db, user, general))
        return {**deepcopy(state), "metadata": metadata, "metadata_version": workspace["metadata_version"],
                "default_instruction": default_cover_instruction(self.app.state.settings.data_dir),
                "default_person_asset_id": default["asset_id"] if default else None,
                "linked_person_asset_id": self.linked_person(db, user, project, creation),
                "creation_id": creation["id"], "revision": creation["revision"], "source_job_id": (source or {}).get("id"),
                "policy_version": POLICY_VERSION, "slots": slots, "batches": batches,
                "ready": bool(metadata["title"].strip() and (slots and all(s["ready"] for s in slots) or not state['channels'] and final_ready)),
                "channel_rules": public_rules(), "publish_channels": list(state["channels"])}

    @staticmethod
    def public(batch):
        return _redact(batch)

    def write_batch(self, db, user, batch):
        batch["updated_at"] = timestamp()
        if batch["status"] == "running": batch.setdefault("started_at", batch["updated_at"])
        if batch["status"] not in {"queued", "running", "stopping"} and not batch.get("finished_at"):
            batch["finished_at"] = batch["updated_at"]
            batch["elapsed_seconds"] = (datetime.fromisoformat(batch["finished_at"]) - datetime.fromisoformat(batch.get("started_at", batch["created_at"]))).total_seconds()
        db.execute("INSERT INTO production_cover_batches VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                   (batch["id"], user, batch["project_id"], batch["request_id"], encoded(batch)))

    def schedule(self, user, identifier):
        with self.lock:
            if identifier in self.running or self.stop.is_set(): return
            self.running.add(identifier)
        def work():
            try: self.run(user, identifier)
            finally:
                with self.lock:
                    self.running.discard(identifier)
                    self.threads.pop(identifier, None)
        thread = threading.Thread(target=work, name="superip-channel-covers", daemon=True)
        with self.lock: self.threads[identifier] = thread
        thread.start()

    def run(self, user, identifier):
        while not self.stop.is_set():
            try:
                with self.app.state.store.transaction() as db:
                    batch = _read(db, "production_cover_batches", identifier, user, self.error)
                    if batch["status"] not in {"queued", "running", "stopping"}: return
                    creation = self.backend.current(db, user, batch["project_id"])
                    state = saved_state(db, user, batch["project_id"], creation)
                    changed = (source_key(creation) != batch["source_key"] or
                        (batch.get("operation") != "adapt" and (
                        self.text(db, user, batch["project_id"], creation, state) != batch["_text"] or
                        state["instruction"] != batch["_instruction"] or
                        ("_person" in batch and batch["_person"] != [state.get("person_mode", "auto"), state.get("person_asset_id")]) or
                        batch["_session"] != self.app.state.local_agent_session_stamp())))
                    item = next((i for i in batch["items"] if i["status"] in {"queued", "running"}), None)
                    if not item:
                        batch["status"] = "input_changed" if changed else "partial" if any(i["status"] == "failed" for i in batch["items"]) else "cancelled" if batch.get("cancel_requested") else "succeeded"
                        self.write_batch(db, user, batch); return
                    if (changed or batch.get("cancel_requested")) and not item.get("job_id"):
                        for pending in batch["items"]:
                            if pending["status"] == "queued": pending["status"] = "cancelled"
                        batch["status"] = "input_changed" if changed else "cancelled"
                        self.write_batch(db, user, batch); return
                    payload = deepcopy(item["_payload"])
                    if not item.get("job_id") and not any(s.split(":")[0] in state["channels"] for s in item["slots"]):
                        item["status"] = "cancelled"; self.write_batch(db, user, batch); continue
                    port = batch["_port"]
                # The durable request is written before invoking the shared action.
                # Replay always finds its original production job, including after a restart.
                if not item.get("job_id"):
                    try:
                        with self.app.state.store.transaction() as db:
                            fresh_batch = _read(db, "production_cover_batches", identifier, user, self.error)
                            if fresh_batch.get("cancel_requested") or self.stop.is_set(): continue
                            with policy_scope(fresh_batch.get("_ai_policy_snapshot")):
                                job = self.backend.create(user, payload, port,
                                    **({"workflow_control": fresh_batch["_workflow_control"]} if fresh_batch.get("_workflow_control") else {}))["job"]
                    except Exception as exc:
                        if getattr(exc, "code", "") in {"agent_busy", "local_agent_busy", "job_running"}:
                            self.stop.wait(1); continue
                        raise
                    with self.app.state.store.transaction() as db:
                        batch = _read(db, "production_cover_batches", identifier, user, self.error)
                        item = next(i for i in batch["items"] if i["request_id"] == payload["request_id"])
                        item.update(job_id=job["id"], status="running"); batch["status"] = "running"
                        self.write_batch(db, user, batch)
                else:
                    job = self.backend.get(user, item["job_id"])["job"]
                if job["status"] in {"queued", "running"}:
                    self.stop.wait(.6); continue
                with self.app.state.store.transaction() as db:
                    batch = _read(db, "production_cover_batches", identifier, user, self.error)
                    item = next(i for i in batch["items"] if i["request_id"] == payload["request_id"])
                    item.update(status="succeeded" if job["status"] == "succeeded" else "failed", error=job.get("error"))
                    creation = self.backend.current(db, user, batch["project_id"])
                    state = saved_state(db, user, batch["project_id"], creation)
                    if job["status"] == "succeeded" and not job["stale"] and not batch.get("cancel_requested") and source_key(creation) == batch["source_key"]:
                        # Respect manual selections made while generation was running.
                        for slot in item["slots"]:
                            if state["selected"].get(slot) == batch["_selected"].get(slot):
                                previous = state["selected"].get(slot)
                                if previous: state.setdefault("previous_selected", {})[slot] = previous
                                state["selected"][slot] = job["id"]
                        save_state(db, user, batch["project_id"], creation, state)
                        workspace = self.backend.workspace(db, user, batch["project_id"])
                        first = next((state["selected"].get(s["key"]) for s in channel_slots(self.source(db, user, batch["project_id"], creation) or {}) if s["channel"] in state["channels"] and state["selected"].get(s["key"])), None)
                        if first:
                            self.backend.select(db, user, workspace, self.backend.read_job(db, user, first))
                            self.backend.save_workspace(db, user, workspace)
                    self.write_batch(db, user, batch)
            except Exception as exc:
                with self.app.state.store.transaction() as db:
                    batch = _read(db, "production_cover_batches", identifier, user, self.error)
                    active = next((i for i in batch["items"] if i["status"] in {"queued", "running"}), None)
                    if active:
                        active.update(status="failed", error={"code": getattr(exc, "code", "cover_failed"),
                            "message": getattr(exc, "message", "此封面暂未生成，请查看任务后重试")})
                    else: batch["status"] = "partial"
                    self.write_batch(db, user, batch)

    def shutdown(self):
        self.stop.set()
        with self.lock: threads = list(self.threads.values())
        for thread in threads:
            if thread is not threading.current_thread() and thread.ident is not None: thread.join(timeout=5)


def register(router, app, authenticated, error, backend=None, service_name="title_cover"):
    service = TitleCoverService(app, error, backend)
    setattr(app.state, service_name, service)
    uid = lambda auth: str(auth["user"]["id"])

    def foreground(request):
        if request.headers.get("x-superip-agent"):
            raise error(403, "forbidden", "此操作需要在工作台中确认")

    @router.get("/projects/{project}/title-cover")
    def view(project: str, auth=Depends(authenticated)):
        user = uid(auth)
        with app.state.store.transaction() as db:
            result = service.view(db, user, project)
            for batch in result["batches"]:
                if batch["status"] in {"queued", "running", "stopping"}: service.schedule(user, batch["id"])
            return result

    @router.put("/projects/{project}/title-cover")
    def update(project: str, body: WorkspaceUpdate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return update_owned(uid(auth), project, body)

    def update_owned(user, project, body, *, workflow_control=None):
        if len(set(body.channels)) != len(body.channels) or any(c not in CHANNELS for c in body.channels) or any(c not in CHANNELS for c in body.channel_metadata):
            raise error(400, "invalid_channels", "请选择支持的发布渠道")
        with app.state.store.transaction() as db:
            from .workflow_execution_control import require_control
            require_control(db, user, project, error, workflow_control)
            creation = service.backend.current(db, user, project)
            if creation["id"] != body.creation_id or creation["revision"] != body.revision:
                raise error(409, "input_changed", "稿件已变化，当前编辑仍保留，请重新读取")
            state = saved_state(db, user, project, creation); workspace = service.backend.workspace(db, user, project)
            source = service.source(db, user, project, creation)
            if body.expected_source_job_id and body.expected_source_job_id != (source or {}).get("id"):
                raise error(409, "input_changed", "当前视频已变化，原文案仍保留，请重新读取")
            if state["version"] != body.expected_version or workspace["metadata_version"] != body.expected_metadata_version:
                raise error(409, "version_conflict", "另一窗口已更新内容，当前输入仍保留，请先核对最新内容")
            metadata = body.metadata.model_dump()
            if body.person_mode not in {"auto", "selected", "none"}:
                raise error(400, "invalid_person", "请选择有效的人物照片")
            if body.person_asset_id:
                from .production import _asset
                try:
                    asset = _asset(db, user, body.person_asset_id, {"image", "avatar_image"}, error)
                    if not Path(asset["path"]).is_file():
                        raise error(409, "person_unavailable", "人物照片暂不可用，请更换照片")
                except Exception as exc:
                    if getattr(exc, "status", getattr(exc, "status_code", None)) == 404:
                        raise error(404, "person_unavailable", "人物照片暂不可用，请更换照片") from None
                    raise
            if body.person_mode == "selected" and not body.person_asset_id:
                raise error(400, "missing_person", "请选择人物照片")
            current = _current_metadata(workspace, creation)
            if body.candidate_job_id:
                if body.candidate_job_id in state.get("adopted_candidates", []):
                    raise error(409, "already_applied", "这次文案已经填入，请保留当前编辑")
                candidate = service.backend.read_job(db, user, body.candidate_job_id)
                if (candidate["project_id"] != project or candidate["kind"] != "metadata" or candidate["status"] != "succeeded"
                        or service.backend.stale(db, user, candidate) or {k: candidate["output"].get(k) for k in Metadata.model_fields} != metadata):
                    raise error(409, "invalid_candidate", "此候选不属于当前稿件，请重新生成或保留当前文案")
            fields = {"channels": body.channels, "follow_title": body.follow_title,
                      "cover_text": body.cover_text.strip(), "instruction": body.instruction.strip(),
                      "channel_metadata": {k: v.model_dump(exclude_none=True) for k, v in body.channel_metadata.items()},
                      "undo_metadata": body.undo_metadata.model_dump() if body.undo_metadata else None,
                      "person_mode": body.person_mode, "person_asset_id": body.person_asset_id}
            if body.default_person is not None:
                if body.default_person and body.person_asset_id:
                    db.execute("INSERT INTO production_cover_people VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET asset_id=excluded.asset_id", (user, body.person_asset_id))
                elif not body.default_person:
                    db.execute("DELETE FROM production_cover_people WHERE user_id=? AND asset_id=?", (user, body.person_asset_id))
            if (current == metadata and (not body.candidate_job_id or body.candidate_job_id in state.get("adopted_candidates", []))
                    and all(state.get(k, {} if k == "channel_metadata" else None) == v for k, v in fields.items())):
                return service.view(db, user, project)
            if current != metadata:
                state["history"] = ([{"metadata": current, "at": timestamp()}] + state["history"])[:30]
                workspace["metadata"] = metadata; workspace["metadata_version"] += 1
                workspace["metadata_source"] = {"creation_id": creation["id"], "revision": creation["revision"]}
            from .manual_platform_copy import adopt_titles, invalidate_titles
            state.update(fields)
            if body.candidate_job_id:
                state["adopted_candidates"] = list(dict.fromkeys([*state.get("adopted_candidates", []), body.candidate_job_id]))
                source_id = (source or {}).get("id")
                adopted_output = candidate["output"] if candidate.get("source_job_id") == source_id else {}
                adopt_titles(workspace, creation, source_id, candidate["id"], adopted_output)
            else:
                invalidate_titles(workspace, current, metadata)
            if current != metadata or body.candidate_job_id:
                service.backend.save_workspace(db, user, workspace)
            save_state(db, user, project, creation, state)
            return service.view(db, user, project)

    @router.post("/projects/{project}/cover-batches")
    def create(project: str, body: BatchCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return create_owned(uid(auth), project, body, request.url.port or 33720)

    def create_owned(user, project, body, port=33720, *, workflow_control=None):
        payload = encoded(body.model_dump(exclude={"request_id"}))
        with app.state.store.transaction() as db:
            from .workflow_execution_control import require_control
            require_control(db, user, project, error, workflow_control)
            previous = db.execute("SELECT value FROM production_cover_batches WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if previous:
                batch = json.loads(previous["value"])
                if batch["project_id"] != project or batch["_payload"] != payload: raise error(409, "idempotency_conflict", "此请求编号已用于其他封面输入")
                service.schedule(user, batch["id"]); return {"batch": service.public(batch)}
            creation = service.backend.current(db, user, project)
            state = saved_state(db, user, project, creation); value = service.view(db, user, project)
            if value["version"] != body.expected_version: raise error(409, "version_conflict", "封面设置已变化，请核对最新内容")
            if value["source_job_id"] != body.source_job_id: raise error(409, "source_not_current", "请先选择当前稿件的剪辑成片")
            if body.mode not in {"missing", "regenerate"} or body.engine not in {"codebuddy", "local"}:
                raise error(400, "invalid_options", "封面生成选项不可用")
            if any(b["status"] in {"queued", "running", "stopping"} for b in value["batches"]):
                raise error(409, "batch_running", "当前封面仍在生成，请先查看原任务")
            text = service.text(db, user, project, creation, state)
            adapting = body.engine == "local" and bool(body.background_asset_id)
            if adapting:
                from .production import _asset
                _asset(db, user, body.background_asset_id, {"image"}, error)
            if not text.strip() and not adapting: raise error(409, "missing_title", "请先填写标题或封面文字")
            chosen = [s for s in value["slots"] if (not body.slots or s["key"] in body.slots) and (body.mode == "regenerate" or not s["ready"])]
            if adapting:
                # A flattened image can serve only matching ratios. Other slots
                # remain missing and can be generated/uploaded independently.
                asset = _asset(db, user, body.background_asset_id, {"image"}, error)
                from PIL import Image, ImageOps
                try:
                    with Image.open(asset['path']) as uploaded:
                        if uploaded.width * uploaded.height > 24_000_000:
                            raise ValueError('oversized cover')
                        width, height = ImageOps.exif_transpose(uploaded).size
                except (OSError, ValueError, Image.DecompressionBombError):
                    raise error(400, 'invalid_cover', '封面图片无法读取，请重新选择 PNG、JPG 或 WebP 图片') from None
                chosen = [s for s in chosen if width and height and
                          abs(width * s['height'] - height * s['width']) <= max(width, height) * 2]
                if not chosen:
                    raise error(409, 'cover_ratio_missing', '这张完整封面与所选用途比例不同，请分别生成或上传对应比例，不使用模糊背景补齐')
            if any(s not in [i["key"] for i in value["slots"]] for s in body.slots) or not chosen:
                raise error(409, "nothing_to_generate", "所选渠道没有需要生成的封面")
            if (body.channel_instruction is not None or body.channel_text is not None) and (body.mode != "regenerate" or len({s["channel"] for s in chosen}) != 1):
                raise error(400, "invalid_scope", "请为一个渠道填写单独修改要求")
            if body.engine == "codebuddy" and state.get("person_mode", "auto") == "auto" and not service.linked_person(db, user, project, creation):
                raise error(409, "person_choice_required", "请选择封面人物照片，可从形象库选择、上传或从视频选画面")
            groups = {}
            for slot in chosen:
                instruction = body.channel_instruction if body.channel_instruction is not None else state.get("channel_instructions", {}).get(slot["channel"], state["instruction"])
                slot_text = body.channel_text if body.channel_text is not None else state.get("channel_texts", {}).get(slot["channel"], text)
                if adapting:
                    instruction, slot_text = "", ""
                if not slot_text.strip() and not adapting: raise error(400, "missing_cover_text", "请填写封面文字")
                key = (slot["width"], slot["height"], state["selected"].get(slot["key"]) if body.reference else None, instruction, slot_text)
                groups.setdefault(key, []).append(slot["key"])
            if body.plan_only:
                return {"plan": {"calls": len(groups), "engine": body.engine,
                    "items": [{"width": w, "height": h, "slots": slots} for (w, h, _, _, _), slots in groups.items()]}}
            if body.engine == "codebuddy" and body.confirmed_calls != len(groups):
                raise error(409, "confirmation_required", "生成范围已变化，请核对本次生图数量后确认")
            items = []
            if body.channel_instruction is not None:
                state.setdefault("channel_instructions", {})[chosen[0]["channel"]] = body.channel_instruction
            if body.channel_text is not None:
                state.setdefault("channel_texts", {})[chosen[0]["channel"]] = body.channel_text
            if body.channel_instruction is not None or body.channel_text is not None:
                save_state(db, user, project, creation, state)
            for (width, height, reference, instruction, slot_text), slots in groups.items():
                rid = str(uuid4())
                options = {"engine": body.engine, "width": width, "height": height, "auto_select": False,
                    "cover_text": slot_text, "instruction": instruction, "generate_metadata": False,
                    "channel_slots": slots, "reference_cover_job_id": reference}
                options["cover_layouts"] = layout_snapshot([s for s in chosen if s["key"] in slots])
                options.update(person_mode=state.get("person_mode", "auto"), person_asset_id=state.get("person_asset_id"))
                if options["person_mode"] == "auto":
                    # The current video's own image always outranks an account default.
                    linked = service.linked_person(db, user, project, creation)
                    if linked:
                        options.update(person_mode="selected", person_asset_id=linked)
                    elif body.engine == "codebuddy":
                        raise error(409, "person_choice_required", "请选择封面人物照片，可从形象库选择、上传或从视频选画面")
                if body.engine == "local":
                    options.update(layers=local_title_layers(slot_text, width, height), template="default",
                        mask={"enabled": True, "color": "#000000", "opacity": .25, "roundness": 0})
                    if body.background_asset_id:
                        options.update(background_asset_id=body.background_asset_id, background_fit="contain_blur",
                            layers=[], template="default", mask={"enabled": False}, person_mode="none", person_asset_id=None)
                items.append({"request_id": rid, "slots": slots, "width": width, "height": height, "status": "queued", "job_id": None,
                    "_payload": {"request_id": rid, "project_id": project, "kind": "cover", "source_job_id": body.source_job_id, "options": options}})
            batch = {"_ai_policy_snapshot": capture_policy("production-ai-cover.", "integrations/workbuddy/skills/superip-video-cover/"), "id": str(uuid4()), "request_id": body.request_id, "project_id": project,
                "source_key": source_key(creation), "status": "queued", "items": items, "created_at": timestamp(),
                "cancel_requested": False, "_payload": payload, "_selected": deepcopy(state["selected"]),
                "_text": text, "_instruction": state["instruction"], "_port": port,
                "_person": [state.get("person_mode", "auto"), state.get("person_asset_id")],
                "_session": app.state.local_agent_session_stamp()}
            if adapting:
                batch.update(operation="adapt", background_asset_id=body.background_asset_id)
            if workflow_control is not None:
                batch["_workflow_control"] = dict(workflow_control)
            assign_number(db, "production_cover_batches", user, batch)
            service.write_batch(db, user, batch)
        service.schedule(user, batch["id"])
        return {"batch": service.public(batch)}

    @router.post("/cover-batches/{identifier}/stop")
    def stop(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth)
        with app.state.store.transaction() as db:
            batch = _read(db, "production_cover_batches", identifier, user, error)
            if batch["status"] in {"queued", "running"}:
                batch.update(cancel_requested=True, status="stopping"); service.write_batch(db, user, batch)
            return {"batch": service.public(batch)}

    def video_source(db, user, project):
        creation = service.backend.current(db, user, project)
        source = service.source(db, user, project, creation)
        if not source:
            raise error(409, "source_unavailable", "请先选用当前视频")
        asset = {"path": source.get("_output_path") or source["output"].get("path"),
                 "sha256": source["output"].get("sha256")}
        from .production import _freeze_snapshot
        if not asset["path"]:
            raise error(409, "source_unavailable", "当前视频暂不可用，请重新选择")
        _freeze_snapshot(asset, threading.Event())
        return source, asset

    @file_route(router, app, "/projects/{project}/title-cover/video")
    def video(project: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            _, asset = video_source(db, uid(auth), project)
        return FileResponse(asset["path"], media_type="video/mp4")

    @router.post("/projects/{project}/title-cover/frame")
    def frame(project: str, body: FrameChoice, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth)
        from .media_runner import MediaFailure
        try:
            return service.video_frames.confirm(user, project, body)
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from exc

    @router.post("/projects/{project}/title-cover/select")
    def select(project: str, body: CoverSelection, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return select_owned(uid(auth), project, body)

    def select_owned(user, project, body, *, workflow_control=None):
        with app.state.store.transaction() as db:
            from .workflow_execution_control import require_control
            require_control(db, user, project, error, workflow_control)
            creation = service.backend.current(db, user, project)
            state = saved_state(db, user, project, creation); value = service.view(db, user, project)
            slot = next((s for s in value["slots"] if s["key"] == body.slot), None)
            job = service.backend.read_job(db, user, body.job_id)
            if state["version"] != body.expected_version: raise error(409, "version_conflict", "封面选择已变化，请重新读取")
            if (not slot or job["project_id"] != project or job["kind"] != "cover" or job["status"] != "succeeded"
                or service.backend.stale(db, user, job) or (job["output"]["width"], job["output"]["height"]) != (slot["width"], slot["height"])):
                raise error(409, "invalid_cover", "此封面不适合当前渠道或稿件")
            if not uploaded_cover(job["_runner_inputs"]) and (job["_runner_inputs"].get("cover_text") != state.get("channel_texts", {}).get(slot["channel"], service.text(db, user, project, creation, state))
                    or job["_runner_inputs"].get("instruction", "") != state.get("channel_instructions", {}).get(slot["channel"], state["instruction"])):
                raise error(409, "invalid_cover", "此封面文字或要求与当前渠道不同，请重新生成或上传已有封面")
            previous = state["selected"].get(body.slot)
            if previous and previous != job["id"]: state.setdefault("previous_selected", {})[body.slot] = previous
            state["selected"][body.slot] = job["id"]; save_state(db, user, project, creation, state)
            return service.view(db, user, project)

    @router.post("/projects/{project}/title-cover/restore")
    def restore(project: str, body: CoverRestore, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth)
        with app.state.store.transaction() as db:
            creation = service.backend.current(db, user, project)
            state = saved_state(db, user, project, creation)
            value = service.view(db, user, project)
            if state["version"] != body.expected_version:
                raise error(409, "version_conflict", "封面已更新，请重新读取")
            previous = state.get("previous_selected", {}).get(body.slot)
            if not previous:
                raise error(409, "no_previous_cover", "当前展示位置没有可恢复的上一张封面")
            job = service.backend.read_job(db, user, previous)
            slot = next((s for s in value["slots"] if s["key"] == body.slot), None)
            if (not slot or job["kind"] != "cover" or job["status"] != "succeeded" or job["project_id"] != project
                    or job["creation_id"] != creation["id"] or job["revision"] != creation["revision"]
                    or job["source_job_id"] != value["source_job_id"]
                    or (job["output"]["width"], job["output"]["height"]) != (slot["width"], slot["height"])):
                raise error(409, "invalid_cover", "上一张封面不属于当前视频，请重新生成")
            service.backend.checked_cover(db, user, job["id"])
            inputs = job["_runner_inputs"]
            if not uploaded_cover(inputs):
                state["person_mode"] = inputs.get("person_mode", "auto")
                state["person_asset_id"] = inputs.get("person_asset_id")
                state.setdefault("channel_texts", {})[slot["channel"]] = inputs.get("cover_text", "")
                state.setdefault("channel_instructions", {})[slot["channel"]] = inputs.get("instruction", "")
            current = state["selected"].get(body.slot)
            state["selected"][body.slot] = job["id"]
            state["previous_selected"][body.slot] = current
            save_state(db, user, project, creation, state)
            return service.view(db, user, project)

    @file_route(router, app, "/projects/{project}/title-cover/export")
    def export(project: str, auth=Depends(authenticated), *, unified_copy: bool = False):
        user = uid(auth); output = io.BytesIO()
        with app.state.store.transaction() as db:
            value = service.view(db, user, project)
            if not value["ready"]: raise error(409, "covers_incomplete", "请先完成所选渠道的封面")
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("发布文案.txt", value["metadata"]["title"] + "\n\n" + value["metadata"]["description"] + "\n\n" + " ".join("#" + t for t in value["metadata"]["tags"]))
                for channel in ([] if unified_copy else value["channels"]):
                    copy = value.get("channel_metadata", {}).get(channel, {})
                    if any(copy.values()):
                        from .publishing_rules import inline_body
                        tags = copy.get("tags", value["metadata"]["tags"])
                        description = copy.get("description") or value["metadata"]["description"]
                        if channel != "bilibili": description = inline_body(description, tags)
                        archive.writestr(NAMES[channel] + "发布文案.txt", (copy.get("title") or value["metadata"]["title"]) + "\n\n" +
                            description + ("\n\n投稿标签：" + " ".join("#" + tag for tag in tags) if channel == "bilibili" and tags else "") +
                            ("\n\n短标题：" + copy["short_title"] if copy.get("short_title") else ""))
                for slot in value["slots"]:
                    archive.writestr(slot["name"] + ".png", service.backend.checked_cover(db, user, slot["job_id"]))
        directory = service.backend.root / "exports" / hashlib.sha256((user + project + value["source_key"]).encode()).hexdigest()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (str(uuid4()) + ".zip")
        path.write_bytes(output.getvalue())
        return FileResponse(path, media_type="application/zip", filename="发布资料.zip")

    @file_route(router, app, "/projects/{project}/title-cover/export-unified")
    def export_unified(project: str, auth=Depends(authenticated)):
        return export(project, auth, unified_copy=True)

    service.update = update_owned
    service.create = create_owned
    service.select = select_owned
    from .final_video_delivery import register as register_final_video
    register_final_video(router, app, authenticated, error, service, video_source, foreground)
    return service


def checked_cover(app, db, user, identifier, error):
    job = _read(db, "production_jobs", identifier, user, error)
    path = Path(job["_output_path"]).resolve()
    if not path.is_relative_to(app.state.production.root / identifier) or not path.is_file() or path.stat().st_size > 10 * 1024 * 1024:
        raise error(409, "invalid_cover", "封面文件不可用，请重新生成")
    if _sha256(path, threading.Event()) != job["output"]["sha256"]:
        raise error(409, "asset_changed", "封面文件已变化，请重新选择")
    return path.read_bytes()


def publish_projection(app, db, user, project, error, service=None, *, unified_copy=False):
    service = service or app.state.title_cover
    value = service.view(db, user, project)
    if not value["channels"]: return {}
    if not value["ready"] and not unified_copy:
        raise error(409, "covers_incomplete", "请先完成所选渠道的封面")
    covers, variants = {}, {}
    for slot in value["slots"]:
        if slot["channel"] in value["publish_channels"] and slot["ready"]:
            data = "data:image/png;base64," + base64.b64encode(service.backend.checked_cover(db, user, slot["job_id"])).decode("ascii")
            variants.setdefault(slot["channel"], []).append({"usage": slot["key"], "data_url": data})
            covers.setdefault(slot["channel"], data)
    # Manual publishing uses the current shared copy. Keep saved legacy channel
    # captions intact for old requests and historical material exports.
    if unified_copy:
        return {"channels": value["publish_channels"], "channel_covers": covers, "channel_cover_variants": variants, "channel_metadata": {}}
    copies = {k: dict(v) for k, v in value.get("channel_metadata", {}).items() if k in value["publish_channels"]}
    # Topic lists stay per channel; the publishing adapter composes them once.
    from .publishing_rules import copy_issues
    for channel in value["publish_channels"]:
        copy = copies.get(channel, {})
        effective = {"title": copy.get("title") or value["metadata"]["title"],
                     "description": copy.get("description") or value["metadata"]["description"],
                     "short_title": copy.get("short_title", ""), "tags": copy.get("tags", value["metadata"]["tags"])}
        issues = copy_issues(channel, effective)
        if issues: raise error(409, "channel_copy_invalid", NAMES[channel] + "：" + "；".join(issues))
    return {"channels": value["publish_channels"], "channel_covers": covers, "channel_cover_variants": variants, "channel_metadata": copies}
