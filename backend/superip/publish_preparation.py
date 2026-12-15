"""Prepare publishing materials from an actual finished video, outside a workflow."""
from __future__ import annotations
from .task_concurrency import TaskExecutor

from copy import deepcopy
import hashlib
from .ai_policies import job_scope as policy_job_scope
import json
from pathlib import Path
import threading
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import Field

from .business_number_store import assign_number
from .creator import timestamp
from .ip_profile import StrictInput, encoded
from .local_files import file_route
from .media import load_config, public_job
from .media_runner import MediaFailure
from .production import Metadata, MetadataOptions, CoverOptions, JobCreate, _read, _redact, _current, _workspace, _stale, _current_metadata, _asset, _freeze_snapshot, _sha256
from .production_title_cover import saved_state, register as register_title_cover, publish_projection
from .title_cover_backend import ProductionTitleCoverBackend
from .preparation_speech import PreparationSpeech, SpeechStart


class OpenPreparation(StrictInput):
    source_kind: Literal["ai_edit", "media", "content"]
    source_id: str = Field(min_length=1, max_length=256)


class PreparationText(StrictInput):
    expected_version: int = Field(ge=1)
    body: str = Field(min_length=1, max_length=30000)


class PreparationBackend(ProductionTitleCoverBackend):
    def __init__(self, app, error):
        super().__init__(app, error)
        self.initialized = False
        self.lock = threading.RLock()
        self.stops = {}
        self.pool = None
        self.text_pool = None

    @property
    def root(self):
        return self.app.state.settings.data_dir / "publish-preparation"

    def initialize(self):
        with self.lock:
            if self.initialized:
                return
            with self.app.state.store.transaction() as db:
                db.execute("CREATE TABLE IF NOT EXISTS publish_preparation_workspaces(id TEXT PRIMARY KEY,user_id TEXT,source_key TEXT,value TEXT,UNIQUE(user_id,source_key))")
                db.execute("CREATE TABLE IF NOT EXISTS publish_preparation_jobs(id TEXT PRIMARY KEY,user_id TEXT,request_id TEXT,payload TEXT,status TEXT,value TEXT,UNIQUE(user_id,request_id))")
                for row in db.execute("SELECT value FROM publish_preparation_jobs WHERE status IN ('queued','running')").fetchall():
                    value = json.loads(row["value"])
                    value.update(status="interrupted", stage="本次生成已中断，已保存的文案和封面仍保留", error={"code": "interrupted", "message": "服务已重启，请查看原任务后再生成"}, updated_at=timestamp())
                    db.execute("UPDATE publish_preparation_jobs SET status=?,value=? WHERE id=?", (value["status"], encoded(value), value["id"]))
            self.pool = TaskExecutor(thread_name_prefix="superip-publishing-material")
            self.text_pool = TaskExecutor(thread_name_prefix="superip-publishing-text")
            self.initialized = True

    def descriptor(self, db, user, kind, identifier):
        content = None
        if kind == "ai_edit":
            from .ai_edit import get_ai_edit_service, AiEditFailure
            from .ai_edit_publishing import _transcript_text
            try:
                project = get_ai_edit_service(self.app).get_project(user, identifier)
            except AiEditFailure as exc:
                raise self.error(exc.status, exc.code, exc.message) from None
            media_id = project.get("media_job_id")
            text = _transcript_text(project)
            revision = project.get("current_version", 1)
            title = project.get("name") or project.get("title") or "剪辑成片"
        elif kind == "content":
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='content_center_items'").fetchone():
                raise self.error(404, "not_found", "内容记录不存在")
            content = _read(db, "content_center_items", identifier, user, self.error)
            media_id, text, revision, title = content.get("current_media_job_id"), None, content["version"], content["title"]
        else:
            media_id, text, revision, title = identifier, None, None, None
        if not media_id:
            raise self.error(409, "render_required", "请先保存最终成片，再准备标题封面")
        media = _read(db, "media_jobs", media_id, user, self.error)
        path = Path(media.get("output_path") or "").resolve()
        if media.get("status") != "succeeded" or not path.is_file():
            raise self.error(409, "source_unavailable", "最终视频暂不可用，请重新打开成片后重试")
        stat = path.stat()
        digest = media.get("output_metadata", {}).get("sha256") or media.get("sha256")
        # A strong hash is frozen on opening; subsequent source reads use the
        # immutable identity, file size and modification time as the change gate.
        identity = {"kind": kind, "id": identifier, "media_id": media_id, "revision": revision or media.get("revision") or 1,
                    "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "text": text if text is not None else ("" if media.get("origin") == "content_center_import" else media.get("script", ""))}
        return {**identity, "key": hashlib.sha256(encoded(identity).encode()).hexdigest(), "title": title or media.get("title") or "视频作品",
                "video": {**(media.get("output_metadata") or {}), "id": media_id, "path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, **({"sha256": digest} if digest else {})}, "media": media,
                "metadata": {"title": content["title"], "description": content.get("body", ""), "tags": content.get("tags", []), "cover_lines": []} if content and media.get("publication_metadata_ready") is not False else None}

    def record(self, db, user, project):
        self.initialize()
        return self.checked_record(db, user, project)

    def checked_record(self, db, user, project):
        value = _read(db, "publish_preparation_workspaces", project, user, self.error)
        actual = self.descriptor(db, user, value["source_kind"], value["source_id"])
        if actual["key"] != value["source_identity"]:
            raise self.error(409, "source_changed", "最终视频或正文已有新版本，请从最新成片重新打开标题封面")
        return value

    @staticmethod
    def public_workspace(value):
        keys = ("id", "version", "source_kind", "source_id", "source_version", "media_job_id", "source_title", "source_text", "content_version", "legacy_materials")
        return {key: value[key] for key in keys if key in value}

    def restore_legacy(self, db, user, value):
        if value["source_kind"] != "ai_edit" or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_edit_publish_packs_v2'").fetchone():
            return
        from .production_title_cover import CHANNELS
        packs = [json.loads(row["value"]) for row in db.execute(
            "SELECT value FROM ai_edit_publish_packs_v2 WHERE user_id=? AND project_id=? AND source_version=? AND media_job_id=?",
            (user, value["source_id"], value["source_version"], value["media_job_id"]))]
        packs = [pack for pack in packs if pack.get("platform") in CHANNELS and pack.get("title", "").strip()]
        if not packs:
            return
        packs.sort(key=lambda pack: CHANNELS.index(pack["platform"]))
        preferred = packs[0]
        value["workspace"]["metadata"] = {key: preferred.get(key, [] if key in {"tags", "cover_lines"} else "") for key in Metadata.model_fields}
        value["workspace"]["metadata_source"] = {"creation_id": value["id"], "revision": value["content_version"]}
        value["legacy_materials"] = []
        value["_legacy_covers"] = {}
        for pack in packs:
            public = {key: pack.get(key) for key in ("id", "platform", "title", "description", "version", "source_version")}
            path = Path(pack.get("cover_path") or "").resolve()
            if path.is_file() and path.is_relative_to((self.app.state.settings.data_dir / "ai-edit-covers" / pack["id"]).resolve()):
                stat = path.stat()
                value["_legacy_covers"][pack["id"]] = {"path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": _sha256(path, threading.Event())}
                public["file_url"] = f"/api/publish-preparation/projects/{value['id']}/legacy-covers/{pack['id']}"
            value["legacy_materials"].append(public)
        state = {"version": 1, "channels": [pack["platform"] for pack in packs], "follow_title": True, "cover_text": "", "instruction": "", "selected": {}, "history": [],
                 "channel_metadata": {pack["platform"]: {"title": pack["title"], "description": pack.get("description", ""), "short_title": ""} for pack in packs}, "source_key": f"{value['id']}:{value['content_version']}"}
        db.execute("INSERT INTO production_title_cover VALUES(?,?,?,?)", (user, value["id"], state["source_key"], encoded(state)))

    def current(self, db, user, project, require=True):
        value = self.record(db, user, project)
        return {"id": value["id"], "version": value["version"], "revision": value["content_version"],
                "title": value["source_title"], "body": value["source_text"], "approved": True}

    def workspace(self, db, user, project):
        return deepcopy(self.record(db, user, project)["workspace"])

    def save_workspace(self, db, user, workspace):
        value = self.record(db, user, workspace["project_id"])
        workspace["version"] += 1
        value["workspace"] = workspace
        db.execute("UPDATE publish_preparation_workspaces SET value=? WHERE id=? AND user_id=?", (encoded(value), value["id"], user))

    def source(self, db, user, project, creation):
        value = self.record(db, user, project)
        return {"id": value["media_job_id"], "status": "succeeded", "output": value["video"], "source_kind": value["source_kind"]}

    def read_job(self, db, user, identifier):
        return _read(db, "publish_preparation_jobs", identifier, user, self.error)

    def stale(self, db, user, job):
        try:
            current = self.current(db, user, job["project_id"])
            if current["revision"] != job["revision"]:
                return True
            if job["kind"] == "cover":
                from .production_title_cover import person_matches, uploaded_cover
                state = saved_state(db, user, job["project_id"], current)
                base = _current_metadata(self.workspace(db, user, job["project_id"]), current)["title"] if state["follow_title"] else state["cover_text"]
                inputs = job["_runner_inputs"]
                if uploaded_cover(inputs):
                    return False
                return not person_matches(inputs, state) or not any(inputs.get("cover_text") == state.get("channel_texts", {}).get(slot.split(":")[0], base)
                    and inputs.get("instruction", "") == state.get("channel_instructions", {}).get(slot.split(":")[0], state["instruction"])
                    for slot in inputs.get("channel_slots", []) or ["general:main"])
            return False
        except Exception as exc:
            if getattr(exc, "status", None) in {404, 409}:
                return True
            raise

    def select(self, db, user, workspace, job):
        workspace["selected"][job["kind"]] = job["id"]

    def file_url(self, identifier):
        return f"/api/publish-preparation/jobs/{identifier}/file"

    def public(self, db, user, job):
        result = _redact(job)
        result["can_retry_save"] = bool(job.get("_generated_text_ready") and job["status"] in {"failed", "interrupted"})
        result["stale"] = self.stale(db, user, job)
        if job["kind"] == "cover" and job["status"] == "succeeded":
            result["file_url"] = self.file_url(job["id"])
        return result

    def get(self, user, identifier):
        with self.app.state.store.transaction() as db:
            return {"job": self.public(db, user, self.read_job(db, user, identifier))}

    def create(self, user, payload, port):
        self.initialize()
        body = JobCreate.model_validate(payload)
        if body.kind not in {"metadata", "cover"}:
            raise self.error(400, "invalid_task", "这里只能生成标题文案和封面")
        options = (MetadataOptions if body.kind == "metadata" else CoverOptions).model_validate(body.options).model_dump()
        if options.get("auto_apply") or options.get("auto_select") or options.get("generate_metadata"):
            raise self.error(400, "explicit_selection_required", "请先预览候选结果，再选择要使用的版本")
        signature = encoded(body.model_dump(exclude={"request_id"}))
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload,value FROM publish_preparation_jobs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != signature:
                    raise self.error(409, "idempotency_conflict", "此请求编号已用于其他生成内容")
                return {"job": self.public(db, user, json.loads(old["value"]))}
            value = self.record(db, user, body.project_id)
            creation = self.current(db, user, body.project_id)
            if body.source_job_id != value["media_job_id"]:
                raise self.error(409, "source_changed", "本次生成引用的视频与当前成片不同")
            if body.kind == "metadata" and not creation["body"].strip():
                raise self.error(409, "text_required", "请先填写视频内容，再生成标题与简介")
            if db.execute("SELECT 1 FROM publish_preparation_jobs WHERE user_id=? AND json_extract(value,'$.project_id')=? AND status IN ('queued','running') LIMIT 1", (user, body.project_id)).fetchone():
                raise self.error(409, "job_running", "当前内容已有生成任务正在处理，请查看原任务")
            config = load_config(self.app.state.store, user)
            from .text_script import TEXT_POLICY
            inputs = {"text": creation["body"], "source_title": creation["title"], "video": deepcopy(value["video"]),
                      **options, "_text_policy": TEXT_POLICY}
            from .prompt_templates import resolve_template
            if body.kind == "metadata":
                from .publishing_rules import freeze_channels
                from .production_title_cover import saved_state
                if options.get("unified_copy"):
                    from .manual_platform_copy import TITLE_PROMPT
                    inputs["_manual_title_prompt"] = TITLE_PROMPT
                try:
                    inputs["_publishing_channels"] = None if options.get("unified_copy") else freeze_channels(options.get("channels") or saved_state(db, user, body.project_id, creation)["channels"])
                except ValueError as exc:
                    raise self.error(400, "invalid_channels", str(exc)) from None
                if options.get("channel_only"):
                    inputs["_base_metadata"] = deepcopy(_current_metadata(value["workspace"], creation))
                    if not inputs["_base_metadata"]["title"]:
                        raise self.error(400, "metadata_required", "请先准备基础文案，再单独调整渠道")
                inputs["prompt_template_snapshot"] = resolve_template(db, user, options["prompt_template_id"], options["prompt_template_version"], self.error, category="title")
                agent = self.app.state.local_agent_config(user)
                inputs["_agent_model"] = inputs["prompt_template_snapshot"].get("model") or (agent.model if agent.provider == "codebuddy" else "") or "hy3"
            else:
                if options["person_mode"] == "selected":
                    if not options["person_asset_id"]:
                        raise self.error(400, "missing_person", "请选择人物照片")
                    inputs["person_reference"] = _asset(db, user, options["person_asset_id"], {"image", "avatar_image"}, self.error)
                inputs["metadata"] = _current_metadata(value["workspace"], creation)
                inputs["metadata"]["cover_lines"] = [options["cover_text"]] if options["cover_text"] is not None else inputs["metadata"]["cover_lines"]
                if options["background_asset_id"]:
                    inputs["background"] = _asset(db, user, options["background_asset_id"], {"image"}, self.error)
                if options["reference_cover_job_id"]:
                    reference = self.read_job(db, user, options["reference_cover_job_id"])
                    if reference["project_id"] != body.project_id or reference["source_job_id"] != body.source_job_id or reference["status"] != "succeeded" or reference["kind"] != "cover":
                        raise self.error(409, "invalid_cover_reference", "参考封面不属于当前成片")
                    inputs["reference_cover"] = {"id": reference["id"], "path": reference["_output_path"], **reference["output"]}
            _freeze_snapshot(inputs, threading.Event())
            if body.kind == 'cover':
                from .final_video_frames import require_final_frame
                require_final_frame(inputs, body.source_job_id, self.error)
            identifier = str(uuid4())
            from .ai_policies import capture
            job = {"_ai_policy_snapshot": capture(), "id": identifier, "request_id": body.request_id, "project_id": body.project_id, "creation_id": creation["id"], "revision": creation["revision"],
                   "kind": body.kind, "source_job_id": body.source_job_id, "status": "queued", "stage": "等待处理", "progress": 0, "error": None, "output": None,
                   "inputs": {"options": options}, "created_at": timestamp(), "updated_at": timestamp(), "_runner_inputs": inputs,
                   "_config": config, "_session_stamp": self.app.state.local_agent_session_stamp(), "_port": port}
            assign_number(db, "publish_preparation_jobs", user, job)
            db.execute("INSERT INTO publish_preparation_jobs VALUES(?,?,?,?,?,?)", (identifier, user, body.request_id, signature, "queued", encoded(job)))
        stop = self.stops[identifier] = threading.Event()
        try:
            (self.text_pool if job['kind'] == 'metadata' else self.pool).submit(self.execute, user, job, stop)
        except RuntimeError:
            self.stops.pop(identifier, None)
            job.update(status="failed", stage="本次生成未能启动",
                       error={"code": "start_failed", "message": "系统暂时无法启动本次生成，原有内容已保留，请稍后重试"})
            self.update(user, identifier, status=job["status"], stage=job["stage"], error=job["error"])
        with self.app.state.store.transaction() as db:
            return {"job": self.public(db, user, job)}

    def update(self, user, identifier, **changes):
        with self.app.state.store.transaction() as db:
            value = self.read_job(db, user, identifier)
            if value["status"] not in {"queued", "running"}:
                return
            from .task_timing import record_transition
            before = deepcopy(value)
            value.update(changes, updated_at=timestamp())
            record_transition(value, before, value["updated_at"])
            db.execute("UPDATE publish_preparation_jobs SET status=?,value=? WHERE id=? AND user_id=?", (value["status"], encoded(value), identifier, user))

    @policy_job_scope(2)
    def execute(self, user, job, stop):
        identifier = job["id"]
        directory = self.root / identifier
        try:
            with self.app.state.store.transaction() as db:
                if self.stale(db, user, job):
                    raise MediaFailure("source_changed", "成片或正文已更新，请从最新成片重新生成")
            if stop.is_set():
                raise MediaFailure("cancelled", "本次生成已停止")
            self.update(user, identifier, status="running", stage="正在准备生成")
            directory.mkdir(parents=True, exist_ok=True)
            _freeze_snapshot(job["_runner_inputs"], stop)
            progress = lambda stage, percent: self.update(user, identifier, stage=stage, progress=min(99, max(0, int(percent))))
            if job["kind"] == "metadata":
                output = self.app.state.production.metadata(user, job, directory, stop, progress, task_table="publish_preparation_jobs", api_prefix="/api/production")
                from .text_script import TEXT_POLICY, publication
                if job["_runner_inputs"].get("_text_policy") == TEXT_POLICY:
                    output = publication(output)
                from .publishing_rules import channel_output
                from .manual_platform_copy import generated_titles
                titles = generated_titles(output) if job["_runner_inputs"].get("_manual_title_prompt") else {}
                output = {**Metadata.model_validate({key: output[key] for key in Metadata.model_fields}).model_dump(),
                          **channel_output(output, job["_runner_inputs"]),
                          **({"manual_titles": titles} if titles else {}),
                          **({"warnings": output["warnings"]} if output.get("warnings") else {}),
                          **({"execution": output["execution"]} if output.get("execution") else {})}
            else:
                output = (self.app.state.production.ai_cover(user, job, directory, stop, progress) if job["_runner_inputs"].get("engine") == "codebuddy"
                          else self.app.state.production.runners["cover"](job["_runner_inputs"], directory, job["_config"], stop, progress))
                path = Path(output["path"]).resolve()
                if not path.is_relative_to(directory.resolve()) or not path.is_file():
                    raise MediaFailure("invalid_output", "封面文件无法读取，请重试")
                output["sha256"] = _sha256(path, stop)
                job["_output_path"] = str(path)
                output.pop("path", None)
            if stop.is_set():
                raise MediaFailure("cancelled", "本次生成已停止，已保存内容仍保留")
            self.update(user, identifier, status="succeeded", stage="已完成", progress=100, output=output, **({"_output_path": job["_output_path"]} if "_output_path" in job else {}))
        except Exception as exc:
            self.update(user, identifier, status="cancelled" if stop.is_set() else "failed", stage="已停止" if stop.is_set() else "生成未完成",
                        error={"code": getattr(exc, "code", "generation_failed"), "message": getattr(exc, "message", "生成未完成，原有文案和封面仍保留，请重试")})
        finally:
            if self.stops.get(identifier) is stop:
                self.stops.pop(identifier, None)

    def shutdown(self):
        if getattr(self, "speech", None):
            self.speech.shutdown()
        for stop in list(self.stops.values()):
            stop.set()
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)
        if self.text_pool:
            self.text_pool.shutdown(wait=True, cancel_futures=True)


def create_publish_preparation_router(app, authenticated, error):
    router = APIRouter(prefix="/api/publish-preparation")
    backend = PreparationBackend(app, error)
    covers = register_title_cover(router, app, authenticated, error, backend, "publish_preparation_covers")
    app.state.publish_preparation = backend
    speech = backend.speech = PreparationSpeech(app, backend, error)
    uid = lambda auth: str(auth["user"]["id"])

    def foreground(request):
        if request.headers.get("x-superip-agent"):
            raise error(403, "forbidden", "请在工作台中确认这次操作")

    @router.get("/projects/{project}/speech")
    def speech_read(project: str, auth=Depends(authenticated)):
        return speech.read(uid(auth), project)

    @router.get("/speech-jobs")
    def speech_jobs(auth=Depends(authenticated)):
        speech.initialize()
        with app.state.store.transaction() as db:
            return {"items": [speech.public(json.loads(row["value"])) for row in db.execute("SELECT value FROM preparation_speech_jobs WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (uid(auth),))]}

    @router.get("/speech-jobs/{identifier}")
    def speech_job(identifier: str, auth=Depends(authenticated)):
        speech.initialize()
        with app.state.store.transaction() as db:
            return {"job": speech.public(_read(db, "preparation_speech_jobs", identifier, uid(auth), error))}

    @router.post("/projects/{project}/speech")
    def speech_start(project: str, body: SpeechStart, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return speech.start(uid(auth), project, body)

    @router.post("/projects/{project}/speech/{identifier}/cancel")
    def speech_cancel(project: str, identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return speech.cancel(uid(auth), project, identifier)

    @router.post("/workspaces")
    def open_workspace(body: OpenPreparation, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return open_workspace_owned(uid(auth), body)

    def open_workspace_owned(user, body):
        backend.initialize()
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            source = backend.descriptor(db, user, body.source_kind, body.source_id)
            if body.source_kind in {"media", "content"}:
                row = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND id=?", (user, source["media_id"])).fetchone()
                if row:
                    original = json.loads(row["value"])
                    try:
                        current = _current(db, user, original["project_id"], error, require=True)
                        selected = _workspace(db, user, original["project_id"])
                        valid = original["kind"] == "edit" and selected["selected"].get("edit") == original["id"] and not _stale(db, user, original, error)
                        if valid and body.source_kind == "content":
                            metadata = _current_metadata(selected, current)
                            valid = all(metadata.get(key) == source["metadata"].get(key) for key in ("title", "description", "tags"))
                    except Exception as exc:
                        if getattr(exc, "status", None) not in {404, 409}:
                            raise
                        valid = False
                    if valid:
                        return {"workspace": {"id": original["project_id"], "production_project_id": original["project_id"], "version": current["version"],
                            "source_kind": body.source_kind, "source_id": body.source_id, "source_version": current["revision"], "content_version": current["revision"],
                            "source_title": current["title"], "source_text": current["body"], "media_job_id": source["media_id"]}}
            row = db.execute("SELECT value FROM publish_preparation_workspaces WHERE user_id=? AND source_key=?", (user, source["key"])).fetchone()
            if row:
                return {"workspace": backend.public_workspace(json.loads(row["value"]))}
            value = {"id": str(uuid4()), "version": 1, "source_kind": body.source_kind, "source_id": body.source_id,
                "source_identity": source["key"], "source_version": source["revision"], "media_job_id": source["media_id"],
                "source_title": source["title"], "source_text": source["text"], "content_version": 1, "video": source["video"],
                "workspace": {"project_id": "", "version": 1, "selected": {"edit": source["media_id"]}, "metadata_version": 1,
                              "metadata": {"title": "", "description": "", "tags": [], "cover_lines": []}, "metadata_source": None}}
            value["workspace"]["project_id"] = value["id"]
            if source.get("metadata"):
                value["workspace"]["metadata"] = source["metadata"]
                value["workspace"]["metadata_source"] = {"creation_id": value["id"], "revision": 1}
            backend.restore_legacy(db, user, value)
            value.update(created_at=timestamp(), updated_at=timestamp())
            assign_number(db, "publish_preparation_workspaces", user, value)
            db.execute("INSERT INTO publish_preparation_workspaces VALUES(?,?,?,?)", (value["id"], user, source["key"], encoded(value)))
            return {"workspace": backend.public_workspace(value)}

    @router.get("/projects/{project}/context")
    def context(project: str, auth=Depends(authenticated)):
        user = uid(auth); backend.initialize()
        with app.state.store.transaction() as db:
            creation = backend.current(db, user, project)
            jobs = [backend.public(db, user, json.loads(row["value"])) for row in db.execute("SELECT value FROM publish_preparation_jobs WHERE user_id=? ORDER BY rowid DESC", (user,)) if json.loads(row["value"])["project_id"] == project]
            assets = [_redact(json.loads(row["value"])) for row in db.execute("SELECT value FROM production_assets WHERE user_id=?", (user,))]
            for row in db.execute("SELECT value FROM media_assets WHERE user_id=?", (user,)):
                asset = json.loads(row["value"])
                if asset.get("kind") == "avatar_image":
                    assets.append({**_redact(asset), "file_url": f"/api/media/assets/{asset['id']}/file"})
            workspace = backend.workspace(db, user, project)
        capabilities = app.state.production_actions.capabilities(load_config(app.state.store, user), user)
        if not creation["body"].strip():
            capabilities["metadata"].update(available=False, message="请先填写视频内容，再生成标题与简介。")
        return {"project_id": project, "creation": creation, "jobs": jobs, "assets": assets, "workspace": workspace, "capabilities": capabilities}

    @router.get("/workspaces/{identifier}")
    def read_workspace(identifier: str, auth=Depends(authenticated)):
        backend.initialize()
        with app.state.store.transaction() as db:
            return {"workspace": backend.public_workspace(_read(db, "publish_preparation_workspaces", identifier, uid(auth), error))}

    @router.get("/jobs")
    def list_jobs(auth=Depends(authenticated)):
        user = uid(auth); backend.initialize()
        with app.state.store.transaction() as db:
            return {"items": [backend.public(db, user, json.loads(row["value"])) for row in db.execute("SELECT value FROM publish_preparation_jobs WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (user,))]}

    @file_route(router, app, "/projects/{project}/legacy-covers/{identifier}")
    def legacy_cover(project: str, identifier: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            value = backend.record(db, uid(auth), project)
            cover = value.get("_legacy_covers", {}).get(identifier)
            if not cover:
                raise error(404, "not_found", "历史封面不存在")
            path = Path(cover["path"]).resolve()
            if not path.is_file() or path.stat().st_size > 10 * 1024 * 1024 or _sha256(path, threading.Event()) != cover["sha256"]:
                raise error(409, "asset_changed", "历史封面文件已变化，请重新选择")
        return FileResponse(path, media_type="image/png")

    @router.put("/projects/{project}/source-text")
    def source_text(project: str, body: PreparationText, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth)
        if not body.body.strip():
            raise error(400, "empty_text", "请填写视频正文或内容说明")
        with app.state.store.transaction() as db:
            value = backend.record(db, user, project)
            if value["version"] != body.expected_version:
                raise error(409, "version_conflict", "视频内容已有修改，请重新读取后保存")
            if body.body.strip() != value["source_text"]:
                value.update(source_text=body.body.strip(), version=value["version"] + 1, content_version=value["content_version"] + 1)
                value["workspace"].pop("_manual_titles", None)
                db.execute("UPDATE publish_preparation_workspaces SET value=? WHERE id=? AND user_id=?", (encoded(value), project, user))
            return {"workspace": backend.public_workspace(value)}

    @router.post("/jobs")
    def create(body: JobCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return backend.create(uid(auth), body.model_dump(), request.url.port or 33720)

    @router.get("/jobs/{identifier}")
    def get(identifier: str, auth=Depends(authenticated)):
        return backend.get(uid(auth), identifier)

    @router.post("/jobs/{identifier}/cancel")
    def cancel(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth)
        with app.state.store.transaction() as db:
            backend.read_job(db, user, identifier)
        if identifier in backend.stops:
            backend.stops[identifier].set()
        return backend.get(user, identifier)

    def check_agent(request, job, user):
        token = request.headers.get("x-superip-agent")
        record = app.state.local_agent_tokens.get(token)
        if (job["kind"] != "metadata" or job["status"] != "running" or not token or app.state.production.tokens.get(job["id"]) != token
                or not isinstance(record, dict) or record.get("stamp") != app.state.local_agent_session_stamp() or record.get("scope", {}).get("user_id") != user):
            raise error(403, "agent_scope_denied", "本次文案任务的访问凭据无效")

    @router.get("/jobs/{identifier}/context")
    def agent_context(identifier: str, request: Request, auth=Depends(authenticated)):
        user = uid(auth)
        with app.state.store.transaction() as db:
            job = backend.read_job(db, user, identifier); check_agent(request, job, user)
            app.state.production.context_seen.add(identifier)
            return {"job_id": identifier, "source": _redact(job["_runner_inputs"]), "result_schema": Metadata.model_json_schema()}

    @router.post("/jobs/{identifier}/result")
    def agent_result(identifier: str, body: Metadata, request: Request, auth=Depends(authenticated)):
        user = uid(auth)
        with app.state.store.transaction() as db:
            job = backend.read_job(db, user, identifier); check_agent(request, job, user)
            if identifier not in app.state.production.context_seen:
                raise error(409, "context_required", "请先读取这次视频的正文")
            from .text_script import TEXT_POLICY, publication
            generated = body.model_dump()
            if job["_runner_inputs"].get("_text_policy") == TEXT_POLICY:
                generated = publication(generated)
            if job.get("agent_result") and job["agent_result"] != generated:
                raise error(409, "result_conflict", "这次任务已经保存了其他文案")
            job["agent_result"] = generated
            db.execute("UPDATE publish_preparation_jobs SET value=? WHERE id=? AND user_id=?", (encoded(job), identifier, user))
        return {"accepted": True, "job_id": identifier}

    @file_route(router, app, "/jobs/{identifier}/file")
    def file(identifier: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            job = backend.read_job(db, uid(auth), identifier)
            if job["status"] != "succeeded" or job["kind"] != "cover":
                raise error(409, "result_not_ready", "封面尚未生成")
            backend.checked_cover(db, uid(auth), identifier)
        return FileResponse(job["_output_path"], media_type="image/png")

    @router.get("/projects/{project}/publish-input")
    def publish_input(project: str, auth=Depends(authenticated), *, unified_copy: bool = False):
        user = uid(auth)
        with app.state.store.transaction() as db:
            value = backend.record(db, user, project)
            projection = publish_projection(app, db, user, project, error, covers, unified_copy=unified_copy)
            state = covers.view(db, user, project)
            media = _read(db, "media_jobs", value["media_job_id"], user, error)
            from .manual_platform_copy import adopted_copy
            metadata = state["metadata"]
            creation = {"id": value["id"], "revision": value["content_version"]}
            source = {}
            if unified_copy and (saved := adopted_copy(value["workspace"], creation, value["media_job_id"],
                                                      metadata["title"], metadata["description"])):
                source["copy_source"] = {"kind": "preparation", "project_id": project, "job_id": saved["job_id"]}
            return {"media_job": public_job(media), "title": metadata["title"], "body": metadata["description"],
                    "tags": metadata["tags"], "source_key": f"{project}:{state['source_key']}:{state['version']}:{state['metadata_version']}", **projection, **source}

    backend.open_workspace = open_workspace_owned
    return router
