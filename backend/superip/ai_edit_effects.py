"""Recorded-video editing using the same batch submission and Studio engines."""
from __future__ import annotations
from .task_concurrency import TaskExecutor

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import threading
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import Field, field_validator

from .ai_edit import AiEditFailure, get_ai_edit_service, _hash_file, _mapped_aligned_transcript, _mapping
from .ai_edit_jobs import _StopToken
from .business_number_store import assign_number
from .creator import RequestId, timestamp
from .ip_profile import StrictInput, encoded
from .local_files import file_route
from .long_edit import TargetTimeRange, MAX_SOURCE_SECONDS
from .media import load_config
from .media_runner import MediaFailure, probe_media
from .production_edit_batches import ProductionEditBatchManager, EditBatchCreate
from .material_library import MaterialRef, freeze_materials

ACTIVE = {"queued", "running"}
ARTIFACTS = {"SHOTBOOK.md": "out/SHOTBOOK.md", "QA.md": "out/QA.md",
             "brief.json": "brief.json", "adu-result.json": "adu-result.json",
             "preview.mp4": "out/preview.mp4", "cuts.json": "cuts.json",
             "caption-corrections.json": "caption-corrections.json", "agent-result.json": "agent-result.json"}


class EffectBatchCreate(StrictInput):
    request_id: RequestId
    expected_version: int = Field(ge=1)
    effect_ids: list[str] = Field(min_length=1, max_length=8)
    instruction: str = Field(default="", max_length=6000)
    materials: list[MaterialRef] | None = Field(default=None, max_length=5000)

    @field_validator("effect_ids")
    @classmethod
    def effects(cls, values):
        return EditBatchCreate.effects(values)


class EffectJobCreate(StrictInput):
    request_id: RequestId
    expected_version: int = Field(ge=1)
    effect_id: str = Field(min_length=1, max_length=80)
    effect_revision: str | None = Field(default=None, min_length=1, max_length=128)
    instruction: str = Field(default="", max_length=6000)
    materials: list[MaterialRef] | None = Field(default=None, max_length=5000)
    reference_edit_job_id: str | None = Field(default=None, min_length=1, max_length=128)
    target_time_range: TargetTimeRange | None = None

    @field_validator("effect_id")
    @classmethod
    def known_method(cls, value):
        from .editing_methods import engine_for
        try:
            engine_for(value)
        except MediaFailure:
            raise ValueError("请选择有效的剪辑方式") from None
        return value


class EffectSelection(StrictInput):
    request_id: RequestId
    expected_version: int = Field(ge=1)
    job_id: str = Field(min_length=1, max_length=128)


def source_guard(project):
    current = project["versions"][-1]
    data = {"source_sha256": project["source_sha256"], "source_version": current["number"],
            "kept": current["kept"], "transcript": current["transcript"],
            "alignment_id": current.get("alignment_id"),
            "unmapped_correction_text": current.get("unmapped_correction_text")}
    return {"project_id": project["id"], "source_version": current["number"],
            "source_sha256": project["source_sha256"],
            "edit_hash": hashlib.sha256(encoded(data).encode()).hexdigest()}


def mapped_timing(snapshot, alignment):
    """Carry corrected surviving words onto the already-cut video timeline."""
    captions, review = _mapped_aligned_transcript(snapshot["transcript"], snapshot["kept"], alignment)
    if review:
        raise MediaFailure("caption_review_required", "有文字被切点截断，请校对切点附近的文字后重新剪辑")
    if not captions:
        raise MediaFailure("transcript_required", "当前保留片段没有可用口播文字，请调整剪辑内容")
    timed, notes = [], []
    timeline = _mapping(snapshot["kept"])
    for index, caption in enumerate(captions):
        words = []
        tokens = sorted([t for t in (alignment or {}).get("tokens", [])
                         if t["segment_id"] == caption["id"] and t["kind"] == "speech"], key=lambda t: t["index"])
        valid = bool(tokens) and all(t.get("status") == "aligned" and t.get("start") is not None
                                     and t.get("end") is not None for t in tokens)
        for token in tokens if valid else []:
            section = next((part for part in timeline if part["source_start"] <= token["start"] + .001
                            and token["end"] <= part["source_end"] + .001), None)
            if section:
                words.append({"text": token["text"],
                              "start": round(section["output_start"] + token["start"] - section["source_start"], 6),
                              "end": round(section["output_start"] + token["end"] - section["source_start"], 6)})
        timed.append({"i": index, "text": caption["text"], "start": caption["start"], "end": caption["end"],
                      "words": words, "alignment": "word" if words else "sentence", "ok": bool(words)})
        if not words:
            notes.append({"code": "sentence_caption", "start": caption["start"], "end": caption["end"],
                          "message": "此处使用整句字幕，请预览确认字幕时间。"})
    return timed, notes


class AiEditEffectBatchManager(ProductionEditBatchManager):
    def __init__(self, app, error, actions, **kwargs):
        super().__init__(app, error, actions=actions, table="ai_edit_effect_batches", **kwargs)

    def _freeze_context(self, context):
        return {"_source_guard": context["guard"], "source_version": context["guard"]["source_version"]}

    def _context(self, user, batch):
        context = self.actions.validate_edit_source(user, batch["project_id"], batch["source_job_id"])
        if context["guard"] != batch["_source_guard"]:
            raise self.error(409, "input_changed", "原视频或剪辑内容已变化，请重新开始")

    def _create_child(self, user, batch, child, effect, stamp):
        return self.actions.create(user, batch["project_id"], EffectJobCreate(
            request_id=child["request_id"], expected_version=batch["source_version"],
            effect_id=effect["id"], effect_revision=effect["revision"], instruction=batch["instruction"], materials=batch.get("materials")),
            expected_source=batch["_source_guard"], expected_session=stamp, batch_id=batch["id"])

    @staticmethod
    def _matches_child(batch, child, job):
        effect = next((e for e in batch["_effects"] if e["id"] == child["effect_id"]), None)
        return bool(effect and job.get("request_id") == child["request_id"]
                    and job.get("project_id") == batch["project_id"] and job.get("kind") == "edit"
                    and job.get("source_version") == batch["source_version"]
                    and job.get("source_guard") == batch["_source_guard"]
                    and job.get("effect_id") == effect["id"] and job.get("effect_revision") == effect["revision"]
                    and job.get("inputs", {}).get("options", {}).get("instruction", "") == batch["instruction"]
                    and job.get("inputs", {}).get("options", {}).get("materials") == batch.get("materials")
                    and job.get("edit_batch_id") == batch["id"] and job.get("parent_task_id") == batch["id"])


class AiEditEffects:
    def __init__(self, app, error, *, authorize=None, renderer=None):
        self.app, self.error = app, error
        self.authorizer, self.renderer = authorize, renderer
        self.lock = threading.RLock()
        self.pool = TaskExecutor(thread_name_prefix="ai-edit-effects")
        self.stops = {}
        self.futures = {}
        self.stopping = threading.Event()
        self.schema_store = None
        from .edit_openfilm import EditStudio
        self.studio = EditStudio(self)

    @property
    def service(self): return get_ai_edit_service(self.app)

    @property
    def root(self): return self.service.root / "effects"

    @property
    def store(self):
        store = self.app.state.store
        if self.schema_store is store:
            return store
        with self.lock:
            if self.schema_store is not store:
                with store.transaction() as db:
                    db.execute("""CREATE TABLE IF NOT EXISTS ai_edit_effect_jobs (
                        id TEXT PRIMARY KEY,user_id TEXT NOT NULL,project_id TEXT NOT NULL,
                        request_id TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL,
                        UNIQUE(user_id,request_id))""")
                self.schema_store = store
        return store

    def authorize(self, user):
        return (self.authorizer or self.app.state.production_actions.authorize)(user)

    def session_stamp(self): return self.app.state.local_agent_session_stamp()

    def capability(self, user):
        from .editing_methods import capability
        return capability(self.app, user)

    def validate_edit_method(self, user, identifier, *, resuming=False, revision=None):
        from .editing_methods import method_capability, resume_method_capability
        ready = (resume_method_capability(self.app, user, identifier, revision=revision) if resuming
                 else method_capability(self.app, user, identifier))
        if not ready['available']:
            raise self.error(409, 'edit_method_unavailable', ready['message'])

    def validate_edit_source(self, user, project_id, source_version):
        with self.service._project_lock(project_id):
            project = self.service._read(user, project_id)
            self.service._expected(project, int(source_version))
            current = project["versions"][-1]
            if not .8 <= current["output_duration"] <= MAX_SOURCE_SECONDS:
                raise self.error(409, "video_too_long", "请选择包含人声且不超过三十分钟的视频")
            source_path = self.service._source_file(project)
            return {"guard": source_guard(project), "source_path": source_path, "duration": current["output_duration"],
                    "text": " ".join(str(r.get("text", "")) for r in current.get("transcript", []))}

    def _read(self, user, identifier):
        row = self.store.one("SELECT value FROM ai_edit_effect_jobs WHERE id=? AND user_id=?", (identifier, user))
        if not row:
            raise self.error(404, "not_found", "剪辑任务不存在或不属于当前账号")
        return json.loads(row["value"])

    def _public(self, user, job):
        from .editing_methods import describe_job
        public = {k: deepcopy(v) for k, v in job.items() if not k.startswith("_")}
        from .edit_recovery import is_recoverable_local_edit
        public['can_resume'] = bool(is_recoverable_local_edit(job, self.root / job['id']) and job.get('status') in {'failed', 'interrupted', 'cancelled'})
        try:
            public["stale"] = source_guard(self.service._read(user, job["project_id"])) != job["source_guard"]
        except AiEditFailure:
            public["stale"] = True
        public["file_url"] = f"/api/ai-edit/effect-jobs/{job['id']}/file" if job["status"] == "succeeded" else None
        return describe_job(public)

    def get(self, user, identifier): return {"job": self._public(user, self._read(user, identifier))}

    def find(self, user, request_id):
        row = self.store.one("SELECT value FROM ai_edit_effect_jobs WHERE user_id=? AND request_id=?", (user, request_id))
        return {"job": self._public(user, json.loads(row["value"])) if row else None}

    def listing(self, user, project_id):
        self.service._read(user, project_id)
        return [self._public(user, json.loads(row["value"])) for row in self.store.all(
            "SELECT value FROM ai_edit_effect_jobs WHERE user_id=? AND project_id=? ORDER BY rowid DESC", (user, project_id))]

    def _update(self, user, identifier, **changes):
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM ai_edit_effect_jobs WHERE id=? AND user_id=?", (identifier, user)).fetchone()
            if not row: return
            value = json.loads(row["value"])
            if value["status"] not in ACTIVE: return
            value.update(changes, updated_at=timestamp())
            if value["status"] not in ACTIVE:
                value["finished_at"] = timestamp()
            db.execute("UPDATE ai_edit_effect_jobs SET status=?,value=? WHERE id=? AND user_id=?",
                       (value["status"], encoded(value), identifier, user))

    def create(self, user, project_id, body, *, expected_source=None, expected_session=None, batch_id=None,
               authorize_start=False):
        body = body if isinstance(body, EffectJobCreate) else EffectJobCreate.model_validate(body)
        payload = {"project_id": project_id, **body.model_dump()}
        if body.materials is None:
            payload.pop("materials", None)
        if body.target_time_range is None:
            payload.pop("target_time_range", None)
        with self.lock:
            stamp = self.authorize(user)
            prior = self.store.one("SELECT payload,value FROM ai_edit_effect_jobs WHERE user_id=? AND request_id=?", (user, body.request_id))
            if prior:
                if json.loads(prior["payload"]) != payload:
                    raise self.error(409, "idempotency_conflict", "此提交编号已用于其他剪辑，请重新提交")
                return {"job": self._public(user, json.loads(prior["value"]))}
            from .editing_retirement import require_supported
            try: require_supported(body.effect_id)
            except MediaFailure as exc: raise self.error(410, exc.code, exc.message) from None
            if self.stopping.is_set(): raise self.error(503, "service_stopping", "应用正在退出，请稍后重试")
            context = self.validate_edit_source(user, project_id, body.expected_version)
            guard = context["guard"]
            if expected_source is not None and guard != expected_source:
                raise self.error(409, "input_changed", "原视频或剪辑内容已变化，请重新开始")
            if expected_session is not None and stamp != expected_session:
                raise self.error(409, "session_changed", "登录状态已变化，请重新登录后继续")
            if body.reference_edit_job_id or body.target_time_range:
                raise self.error(409, 'edit_project_unavailable', '请选择当前模板新建剪辑，已有成片会保留。')
            from .editing_methods import resolve_harness_effect, engine_for
            self.validate_edit_method(user, body.effect_id)
            try:
                effect = resolve_harness_effect(body.effect_id, body.effect_revision, self.app.state.settings.data_dir)
                from .edit_harness import require_duration
                require_duration(effect, context['duration'])
            except MediaFailure as exc:
                raise self.error(409, exc.code, exc.message) from None
            if 'presenter' not in effect['modes']:
                raise self.error(409, 'template_input_mismatch', '所选模板不支持人物剪辑。')
            with self.service._project_lock(project_id), self.store.transaction() as db:
                project = self.service._read(user, project_id)
                if source_guard(project) != guard:
                    raise self.error(409, "input_changed", "原视频或剪辑内容已变化，请重新开始")
                if stamp != self.session_stamp():
                    raise self.error(409, "session_changed", "登录状态已变化，请重新登录后继续")
                parent = None
                if batch_id:
                    parent = self.app.state.ai_edit_effect_batches._read(user, batch_id, db)
                    if (parent.get("cancel_requested") or parent["_submission_status"] == "cancelled"
                            or parent["_source_guard"] != guard
                            or not any(c["request_id"] == body.request_id and c["effect_id"] == body.effect_id for c in parent["children"])):
                        raise self.error(409, "edit_batch_cancelled", "本次剪辑批次已停止或内容已变化")
                versions = [json.loads(r["value"]) for r in db.execute(
                    "SELECT value FROM ai_edit_effect_jobs WHERE user_id=? AND project_id=?", (user, project_id))]
                identifier, now = str(uuid4()), timestamp()
                options = {"engine": engine_for(body.effect_id), "presenter_mode": "presenter", "effect_id": body.effect_id, "effect_revision": effect["revision"],
                           "instruction": body.instruction}
                if body.materials is not None:
                    options["materials"] = [ref.model_dump() for ref in body.materials]
                current = deepcopy(project["versions"][-1])
                config = load_config(self.store, user)
                from .task_speech_fees import bind
                authorized = parent.get('_mcp_media_start') if parent else authorize_start
                config = bind(config, 'ai-edit', project_id, parent['request_id'] if parent else body.request_id,
                              project['source_sha256'], transformed=True,
                              authorized_source=context['source_path'] if authorized else None,
                              operations=('speech_align', 'speech_transcribe'))
                from .production import _asset, _redact
                rows = [] if body.materials is not None else db.execute("SELECT value FROM production_assets WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (user,)).fetchall()
                assets = [json.loads(row["value"]) for row in rows]
                candidates = {"music_candidates": [], "visual_candidates": []}
                for key, kinds, limit in (("music_candidates", {"bgm"}, 20), ("visual_candidates", {"image", "reference_video"}, 12)):
                    for asset in [a for a in assets if a.get("kind") in kinds][:limit]:
                        item = _asset(db, user, asset["id"], kinds, self.error)
                        item["_path"] = item.pop("path")
                        candidates[key].append(item)
                if body.materials is not None:
                    try:
                        candidates["visual_candidates"] = deepcopy(parent["_material_candidates"]) if parent and "_material_candidates" in parent else freeze_materials(self.app, db, user, options["materials"],
                            " ".join(str(r.get("text", "")) for r in current.get("transcript", [])) + " " + body.instruction)
                    except MediaFailure as exc:
                        raise self.error(409, exc.code, exc.message) from None
                from .creator import build_context
                if effect.get('profile') in {'motiongit-content-v1', 'motiongit-content-v2'}:
                    from .motiongit_template_inputs import snapshot as template_input_snapshot
                    candidates['template_inputs']=deepcopy(parent['_template_inputs'].get(effect['id'],[])) if parent and '_template_inputs' in parent else template_input_snapshot(self.app.state.settings.data_dir,user,effect)
                studio_context = build_context(db, user, self.error, "writing")
                value = {"id": identifier, "request_id": body.request_id, "project_id": project_id, "kind": "edit",
                         "source_version": body.expected_version, "source_job_id": str(body.expected_version), "source_guard": guard,
                         "_edit_executor": "harness-v1", "_edit_report_aspect": effect.get("aspect"), "effect_id": body.effect_id, "effect_revision": effect["revision"],
                         "effect_version": 1 + sum(j["effect_id"] == body.effect_id and j["source_guard"] == guard for j in versions),
                         "status": "queued", "stage": "等待剪辑", "progress": 0, "error": None, "output": None,
                         "inputs": {"options": options}, "created_at": now, "updated_at": now,
                         "started_at": None, "finished_at": None, "cancel_requested": False,
                         "_snapshot": current, "_alignment": deepcopy(self.service._alignment(project, current)),
                         "_effect": {key: deepcopy(effect[key]) for key in ("id", "revision", "schema", "files", "sample", "provenance", "engine", "native_pack_ref", "native_pack_refs", "native_style_id", "native_bundle_digest") if key in effect},
                         "_candidates": candidates,
                         "_studio_context": _redact({key: studio_context[key] for key in ("profile", "plan", "warnings")}),
                         "_title": project.get("source_title") or project["original_filename"],
                         "_session_stamp": stamp, "_config": config, "_output_path": None}
                if parent:
                    value.update(edit_batch_id=batch_id, parent_task_id=batch_id, parent_business_number=parent.get("business_number"))
                assign_number(db, "ai_edit_effect_jobs", user, value)
                db.execute("INSERT INTO ai_edit_effect_jobs VALUES(?,?,?,?,?,?,?)",
                           (identifier, user, project_id, body.request_id, encoded(payload), "queued", encoded(value)))
            stop = _StopToken()
            self.stops[identifier] = stop
            try:
                self.futures[identifier] = self.pool.submit(self._run, user, identifier, stop)
            except RuntimeError:
                self.stops.pop(identifier, None)
                self._update(user, identifier, status="interrupted", stage="剪辑未开始",
                             error={"code": "queue_unavailable", "message": "暂时无法开始剪辑，请稍后重试"})
                return self.get(user, identifier)
            return {"job": self._public(user, value)}

    def _prepare(self, user, job, directory, stop, progress):
        guard, snapshot = job["source_guard"], job["_snapshot"]
        project_id = job["project_id"]
        from .motiongit_session import save as save_motion_state
        from .edit_recovery import is_recoverable_local_edit
        frozen_path = directory / 'motion-runner-inputs.json'
        frozen = None
        if is_recoverable_local_edit(job, directory) and frozen_path.is_file():
            frozen = json.loads(frozen_path.read_text(encoding='utf-8'))
            if (frozen_path.is_symlink() or frozen.get('owner') != str(user) or frozen.get('job_id') != job['id']
                    or frozen.get('source_guard') != guard or frozen.get('effect_revision') != job['effect_revision']):
                raise MediaFailure('motion_checkpoint_changed', '原模板输入记录已变化，请保留故障资料后重新剪辑。')
        with self.service._project_lock(project_id):
            project = self.service._read(user, project_id)
            if source_guard(project) != guard:
                raise MediaFailure("input_changed", "原视频或剪辑内容已变化，请重新剪辑")
            original = self.service._source_file(project)
            base_id = project["versions"][-1].get("base_media_job_id")
            if frozen:
                base_id = frozen['base_id']
            base = self.service._verified_media_job(user, project, job["source_version"], base_id, "ai_edit")
            if not base:
                rendered = self.service.render(user, project_id, f"effect-base:{job['id']}",
                                               job["source_version"], stop=stop, progress=progress, adopt=False)
                base_id = rendered["base_media_job_id"]
                base = self.service._verified_media_job(user, project, job["source_version"], base_id, "ai_edit")
            if not base: raise MediaFailure("base_unavailable", "原视频准备未完成，请重新剪辑")
        if frozen:
            from .production import _freeze_snapshot
            inputs = deepcopy(frozen['inputs'])
            if (inputs.get('video', {}).get('path') != base['output_path']
                    or inputs.get('video', {}).get('sha256') != base['output_metadata']['sha256']):
                raise MediaFailure('edit_source_changed', '原视频校验未通过，请核对原素材。')
            _freeze_snapshot(deepcopy(inputs), stop)
            return {**job, '_runner_inputs': inputs}, base_id
        options = job["inputs"]["options"]
        inputs = {**options, "video": {"path": base["output_path"], "sha256": base["output_metadata"]["sha256"]},
                  "source_title": job["_title"], "text": "", "edit_batch_id": job.get("edit_batch_id"),
                  "source_guard": guard, **job.get("_candidates", {}), "studio_context": job.get("_studio_context", {})}
        if snapshot.get("unmapped_correction_text"):
            raise MediaFailure("transcript_review", "已有校对文字尚未对应到视频时间，请先校对分段文字")
        if snapshot["transcript"]:
            alignment = job.get("_alignment")
            _, review = _mapped_aligned_transcript(snapshot["transcript"], snapshot["kept"], alignment)
            if review:
                from .ai_edit_alignment import align_segments, AlignmentFailure
                progress("正在对齐已校对的口播文字", 8)
                try:
                    alignment = {"tokens": align_segments(original, snapshot["transcript"], directory / "source-alignment",
                                                           job["_config"]["ffmpeg"], stop, config=job["_config"])}
                except AlignmentFailure as exc:
                    raise MediaFailure(exc.code, "切点附近的文字暂时无法对齐，请校对文字或调整切点后重新剪辑") from None
            timed, notes = mapped_timing(snapshot, alignment)
            inputs.update(timed_sentences=timed, caption_review_notes=notes,
                          text="".join(row["text"] for row in timed))
        runtime = {**job, "_runner_inputs": inputs}
        if is_recoverable_local_edit(job):
            save_motion_state(frozen_path, {'owner': str(user), 'job_id': job['id'], 'source_guard': guard,
                                           'effect_revision': job['effect_revision'], 'base_id': base_id, 'inputs': inputs})
        def source_current():
            with self.service._project_lock(project_id):
                return source_guard(self.service._read(user, project_id)) == guard
        runtime["_long_source_current"] = source_current
        return runtime, base_id

    def _run(self, user, identifier, stop):
        directory = self.root / identifier
        try:
            job = self._read(user, identifier)
            if stop.is_set() or self.stopping.is_set(): raise MediaFailure("cancelled", "剪辑已停止")
            if job["_session_stamp"] != self.session_stamp() or self.authorize(user) != job["_session_stamp"]:
                raise MediaFailure("session_changed", "登录状态已变化，请重新登录后继续")
            from .editing_methods import resolve_effect
            effect = resolve_effect(job["effect_id"], job["effect_revision"], getattr(self.app.state.settings, "data_dir", None))
            if {key: effect[key] for key in job["_effect"]} != job["_effect"]:
                raise MediaFailure("effect_changed", "所选剪辑方式已变化，请重新选择")
            self._update(user, identifier, status="running", stage="准备原视频", started_at=job.get("started_at") or timestamp())
            directory.mkdir(parents=True, exist_ok=bool(job.get("_edit_episode_started_at")))
            def progress(message, percent):
                if stop.is_set() or job["_session_stamp"] != self.session_stamp():
                    raise MediaFailure("cancelled", "剪辑已停止，已保留原视频")
                self._update(user, identifier, stage=message, progress=min(99, int(percent)))
            runtime, base_id = self._prepare(user, job, directory, stop,
                lambda message, percent: progress("正在准备当前剪辑", min(9, max(0, int(percent * .09)))))
            from .editing_methods import render_method
            output = (self.renderer or render_method)(self.app, user, runtime, directory, stop,
                        lambda message, percent: progress(message, 10 + min(85, max(0, int(percent * .85)))),
                        update=lambda jid, **changes: self._update(user, jid, **changes))
            target = Path(output["path"]).resolve()
            if not target.is_file() or not target.is_relative_to(directory.resolve()):
                raise MediaFailure("invalid_output", "剪辑结果无法读取，请重新剪辑")
            context_file = directory / "project/context.json"
            sentences = (json.loads(context_file.read_text(encoding="utf-8")).get("sentences", [])
                         if context_file.is_file() else runtime["_runner_inputs"].get("timed_sentences", []))
            if not output.get("final_transcript"):
                output["final_transcript"] = [{"id": str(index), "start": row["start"], "end": row["end"], "text": row["text"]}
                                              for index, row in enumerate(sentences)]
            media_id, public_output = self._archive(user, job, target, output, base_id, stop)
            self._update(user, identifier, status="succeeded", stage="剪辑完成", progress=100, error=None,
                         output={**public_output, "media_job_id": media_id}, _output_path=str(target))
        except (AiEditFailure, MediaFailure) as exc:
            from .edit_task_support import record_task_failure
            record_task_failure(directory, exc)
            state = "cancelled" if stop.is_set() or exc.code == "cancelled" else "interrupted" if exc.code in {"session_changed", "interrupted"} else "failed"
            self._update(user, identifier, status=state, stage="剪辑已停止" if state == "cancelled" else "剪辑未完成",
                         error={"code": exc.code, "message": exc.message})
        except Exception as exc:
            from .local_text_runner import LocalTextError, LocalTextTimeout
            from .edit_task_support import record_task_failure
            record_task_failure(directory, exc)
            import logging
            logging.getLogger(__name__).exception("Recorded-video edit failed: %s", identifier)
            self._update(user, identifier, status="interrupted" if self.stopping.is_set() else "failed", stage="剪辑未完成",
                         error={"code": exc.category if isinstance(exc, (LocalTextError, LocalTextTimeout)) else "edit_failed",
                                "message": str(exc) if isinstance(exc, (LocalTextError, LocalTextTimeout)) else "剪辑未完成，原视频和已有结果已保留，请重试"})
        finally:
            with self.lock:
                self.stops.pop(identifier, None)
                self.futures.pop(identifier, None)

    def register_studio_export(self, user, parent, export_id, path, receipt, stamp):
        request = "openfilm:" + parent["id"] + ":" + export_id
        with self.lock:
            prior = self.find(user, request)
            if prior["job"] is not None:
                if prior["job"].get("parent_edit_id") != parent["id"] or prior["job"].get("studio_export_id") != export_id:
                    raise self.error(409, "idempotency_conflict", "导出记录与已有任务不一致。")
                return prior
            now = timestamp()
            child = {key: deepcopy(parent[key]) for key in (
                "project_id", "kind", "source_version", "source_job_id", "source_guard",
                "effect_id", "effect_revision", "_config", "_title", "_snapshot")}
            child.update(id=str(uuid4()), request_id=request, created_at=now, updated_at=now, finished_at=now,
                         status="succeeded", progress=100, stage="微调完成", error=None, inputs={"options": {}},
                         _session_stamp=stamp, parent_edit_id=parent["id"], studio_export_id=export_id, studio_revision=receipt.get("revision"))
            def commit(db, public):
                rows = db.execute("SELECT value FROM ai_edit_effect_jobs WHERE user_id=? AND project_id=?",
                                  (user, parent["project_id"]))
                versions = (json.loads(row["value"]) for row in rows)
                child["effect_version"] = 1 + max((v.get("effect_version") or 0 for v in versions
                                                   if v.get("effect_id") == child["effect_id"] and
                                                   v.get("source_guard") == parent["source_guard"]), default=0)
                child["output"] = {**public, "media_job_id": child["id"]}
                assign_number(db, "ai_edit_effect_jobs", user, child)
                db.execute("INSERT INTO ai_edit_effect_jobs VALUES(?,?,?,?,?,?,?)",
                           (child["id"], user, child["project_id"], request, encoded({"parent": parent["id"], "export": export_id}),
                            "succeeded", encoded(child)))
            output = {"engine": "openfilm", "parent_edit_id": parent["id"], "final_transcript": []}
            media = self.store.one("SELECT value FROM media_jobs WHERE id=? AND user_id=?", (parent["output"]["media_job_id"], user))
            if not media:
                raise self.error(409, "invalid_output", "原版视频记录不存在。")
            base_id = json.loads(media["value"])["output_metadata"].get("base_media_job_id")
            self._archive(user, child, path, output, base_id, _StopToken(),
                          studio_receipt=receipt, commit=commit)
            return self.get(user, child["id"])

    def _archive(self, user, job, target, output, base_id, stop, *, studio_receipt=None, commit=None):
        from .production import _redact
        digest = _hash_file(target)
        info = probe_media(target, job["_config"]["ffprobe"])
        expected = job["_snapshot"]["output_duration"]
        if studio_receipt is not None:
            expected = studio_receipt.get("seconds")
            if digest != studio_receipt.get("sha256") or not expected or not 0 < expected <= MAX_SOURCE_SECONDS:
                raise MediaFailure("invalid_output", "导出文件或时间线时长无法核对，请重新导出。")
        if not info["has_video"] or not info["has_audio"] or abs(info["duration"] - expected) > .35:
            raise MediaFailure("invalid_output", "剪辑结果的声音、画面或时长无效，请重新剪辑")
        self.service._decode_with_stop(target, job["_config"]["ffmpeg"], stop, info["duration"])
        media_id = job["id"]
        archive = self.service.media.root.resolve() / media_id
        if archive.is_symlink() or not archive.resolve().is_relative_to(self.service.media.root.resolve()):
            raise MediaFailure("edit_archive_changed", "视频保存位置已变化，请重新选择工作目录")
        created_archive = not archive.exists()
        archive.mkdir(parents=True, exist_ok=bool(job.get("_edit_episode_started_at")))
        final = archive / "final.mp4"
        try:
            if final.exists():
                if final.is_symlink() or _hash_file(final) != digest:
                    raise MediaFailure("edit_archive_changed", "已保存的视频校验未通过，请保留工程并重新剪辑")
            else:
                self.service._copy_with_stop(target, final, stop)
            if _hash_file(final) != digest: raise MediaFailure("invalid_output", "视频复制时发生变化，请重新剪辑")
            now = timestamp()
            public = _redact({**output, **info, "sha256": digest})
            value = {"id": media_id, "request_id": "ai-edit-effect:" + job["id"], "creation_id": None, "revision": None,
                     "script": "".join(row["text"] for row in public.get("final_transcript", [])), "title": job["_title"], "status": "succeeded", "progress": 100, "stage": "已完成",
                     "error": None, "avatar": None, "voice": None, "origin": "ai_edit_effect", "source_skill": output.get("engine", "native-template"),
                     "output_path": str(final), "output_metadata": {**public, "ai_edit_project_id": job["project_id"],
                         "ai_edit_version": job["source_version"], "source_sha256": job["source_guard"]["source_sha256"],
                         "edit_hash": job["source_guard"]["edit_hash"], "base_media_job_id": base_id,
                         "effect_job_id": job["id"], "effect_id": job["effect_id"], "effect_revision": job["effect_revision"]},
                     "created_at": now, "updated_at": now}
            with stop.commit_guard(), self.store.transaction() as db:
                if stop.is_set() or job["_session_stamp"] != self.session_stamp():
                    raise MediaFailure("cancelled", "剪辑已停止，原结果已保留")
                old = db.execute("SELECT value FROM media_jobs WHERE id=? AND user_id=?", (media_id, user)).fetchone()
                if old:
                    saved = json.loads(old["value"])
                    metadata = saved.get("output_metadata", {})
                    if (saved.get("origin") != "ai_edit_effect" or metadata.get("sha256") != digest
                            or metadata.get("effect_job_id") != job["id"] or metadata.get("edit_hash") != job["source_guard"]["edit_hash"]):
                        raise MediaFailure("edit_archive_changed", "已保存的视频记录不一致，请保留工程并重新剪辑")
                else:
                    assign_number(db, "media_jobs", user, value)
                    db.execute("INSERT INTO media_jobs VALUES(?,?,?,?,?,?)",
                               (media_id, user, value["request_id"], encoded({"effect_job_id": job["id"]}), "succeeded", encoded(value)))
                if commit:
                    commit(db, public)
            return media_id, public
        except BaseException:
            if created_archive:
                self.service._remove_owned(archive, self.service.media.root)
            raise

    def select(self, user, project_id, body):
        body = body if isinstance(body, EffectSelection) else EffectSelection.model_validate(body)
        stamp = self.authorize(user)
        with self.lock, self.service._project_lock(project_id):
            project = self.service._read(user, project_id)
            payload = {"action": "adopt_effect", "expected_version": body.expected_version, "job_id": body.job_id}
            if self.service._replay(project, body.request_id, payload):
                return {"project": self.service._public(project), "selected_job_id": project["versions"][-1].get("effect_job_id")}
            self.service._expected(project, body.expected_version)
            job = self._read(user, body.job_id)
            if job["status"] != "succeeded" or job["project_id"] != project_id or job["source_guard"] != source_guard(project):
                raise self.error(409, "stale_input", "请选择当前视频已完成的剪辑版本")
            media_id = job["output"]["media_job_id"]
            media = self.service._verified_media_job(user, project, body.expected_version, media_id, "ai_edit_effect")
            if not media or media["output_metadata"].get("effect_job_id") != job["id"]:
                raise self.error(409, "invalid_output", "所选视频已变化或无法读取，请重新剪辑")
            current = project["versions"][-1]
            current.update(media_job_id=media_id, effect_job_id=job["id"], package_template="numbered-effect",
                           package_style={"effect_id": job["effect_id"], "effect_revision": job["effect_revision"]},
                           effect_final_transcript=deepcopy(media["output_metadata"].get("final_transcript", [])))
            self.service._record(project, body.request_id, payload, media_id)
            with self.store.transaction():
                if stamp != self.session_stamp(): raise self.error(409, "session_changed", "登录状态已变化，请重新登录后继续")
                self.service._save(project)
            return {"project": self.service._public(project), "selected_job_id": job["id"]}

    def cancel(self, user, identifier):
        self.authorize(user)
        with self.lock:
            job = self._read(user, identifier)
            if job["status"] in ACTIVE:
                if identifier in self.stops: self.stops[identifier].set()
                self._update(user, identifier, cancel_requested=True)
                if job["status"] == "queued": self._update(user, identifier, status="cancelled", stage="剪辑已停止")
        return self.get(user, identifier)

    def resume(self, user, identifier):
        """Explicit continuation of an owned long edit with unchanged input."""
        with self.lock:
            stamp = self.authorize(user)
            job = self._read(user, identifier)
            from .editing_retirement import retired_job, MESSAGE
            if retired_job(job): raise self.error(410, 'editing_engine_retired', MESSAGE)
            if job["status"] == "succeeded" or job["status"] in ACTIVE:
                return self.get(user, identifier)
            if identifier in self.stops:
                raise self.error(409, "edit_stopping", "剪辑正在停止，请稍后继续")
            if self.stopping.is_set():
                raise self.error(503, "service_stopping", "应用正在退出，请稍后继续")
            from .edit_recovery import is_recoverable_local_edit
            if not is_recoverable_local_edit(job, self.root / identifier):
                raise self.error(409, "edit_resume_unavailable", "原剪辑方式已停止使用，请选择当前模板新建剪辑。")
            context = self.validate_edit_source(user, job["project_id"], job["source_version"])
            if context["guard"] != job["source_guard"]:
                raise self.error(409, "input_changed", "原视频或剪辑内容已变化，请重新剪辑")
            self.validate_edit_method(user, job["effect_id"], resuming=True, revision=job.get('effect_revision'))
            job.update(status="queued", stage="等待继续剪辑", error=None, cancel_requested=False,
                       _edit_executor="harness-v1", _edit_episode_started_at=timestamp(), _session_stamp=stamp, finished_at=None, updated_at=timestamp())
            from .edit_recovery import authorize_execution_continuation
            authorize_execution_continuation(job, user_initiated=True)
            with self.store.transaction() as db:
                db.execute("UPDATE ai_edit_effect_jobs SET status=?,value=? WHERE id=? AND user_id=?",
                           (job["status"], encoded(job), identifier, user))
            stop = _StopToken()
            self.stops[identifier] = stop
            try:
                self.futures[identifier] = self.pool.submit(self._run, user, identifier, stop)
            except RuntimeError:
                self.stops.pop(identifier, None)
                self._update(user, identifier, status="interrupted", stage="剪辑未开始",
                             error={"code": "queue_unavailable", "message": "暂时无法继续剪辑，请稍后重试"})
            return self.get(user, identifier)

    def context(self, user, project_id):
        project = self.service._read(user, project_id)
        current = project["versions"][-1]
        selected = current.get("effect_job_id") if current.get("package_template") == "numbered-effect" else None
        return {"project_id": project_id, "source_version": current["number"], "source_id": str(current["number"]),
                "video_source_id": project["source_id"], "source_sha256": project["source_sha256"],
                "selected_job_id": selected, "jobs": self.listing(user, project_id),
                "batches": self.app.state.ai_edit_effect_batches.listing(user, project_id), "capability": self.capability(user)}

    def recover(self):
        for row in self.store.all("SELECT user_id,id FROM ai_edit_effect_jobs WHERE status IN ('queued','running')"):
            # Recovery observes archived media; it never invokes an agent.
            job = self._read(row["user_id"], row["id"])
            media = self.store.one("SELECT value FROM media_jobs WHERE id=? AND user_id=? AND status='succeeded'", (job["id"], row["user_id"]))
            value = json.loads(media["value"]) if media else None
            valid = bool(value and value.get("origin") == "ai_edit_effect"
                         and value.get("output_metadata", {}).get("effect_job_id") == job["id"]
                         and value["output_metadata"].get("edit_hash") == job["source_guard"]["edit_hash"])
            path = self.service.media.root / job["id"] / "final.mp4"
            if valid and path.is_file() and _hash_file(path) == value["output_metadata"].get("sha256"):
                self._update(row["user_id"], job["id"], status="succeeded", progress=100, stage="剪辑完成", error=None,
                             output={**value["output_metadata"], "media_job_id": job["id"]})
            else:
                self._update(row["user_id"], job["id"], status="interrupted", stage="剪辑已中断",
                             error={"code": "service_restart", "message": "应用已重新启动，已有视频和工程已保留，请重新剪辑"})

    def shutdown(self, timeout=360):
        from concurrent.futures import wait
        self.stopping.set()
        with self.lock:
            for stop in list(self.stops.values()): stop.set()
            futures = list(self.futures.values())
        _, pending = wait(futures, timeout=timeout) if futures else (set(), set())
        if pending: return False
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.recover()
        return True


def create_ai_edit_effects_router(app, authenticated, error):
    from .task_speech_fees import mcp_task_start
    router = APIRouter(prefix="/api/ai-edit")
    def authorize(user):
        auth = authenticated()
        if str(auth["user"]["id"]) != str(user):
            raise error(409, "session_changed", "请登录此剪辑任务所属账号后继续")
        return app.state.local_agent_session_stamp()
    manager = AiEditEffects(app, error, authorize=authorize)
    batches = AiEditEffectBatchManager(app, error, manager)
    app.state.ai_edit_effects, app.state.ai_edit_effect_batches = manager, batches
    def user(auth): return str(auth["user"]["id"])
    def foreground(request):
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户选择效果并开始剪辑")
    def call(action):
        try: return action()
        except (AiEditFailure, MediaFailure) as exc:
            raise error(getattr(exc, "status", 409), exc.code, exc.message) from None

    @router.get("/projects/{project_id}/effects/context")
    def context(project_id: str, auth=Depends(authenticated)):
        return call(lambda: manager.context(user(auth), project_id))

    @router.get("/projects/{project_id}/effects/batches")
    def listing(project_id: str, auth=Depends(authenticated)):
        return call(lambda: {"items": batches.listing(user(auth), project_id)})

    @router.post("/projects/{project_id}/effects/batches")
    def create_batch(project_id: str, body: EffectBatchCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return call(lambda: {"batch": batches.create(user(auth), EditBatchCreate(request_id=body.request_id,
            project_id=project_id, source_job_id=str(body.expected_version), effect_ids=body.effect_ids, instruction=body.instruction, materials=body.materials),
            authorize_start=mcp_task_start(request))})

    @router.get("/effect-batches/{identifier}")
    def batch(identifier: str, auth=Depends(authenticated)):
        return call(lambda: {"batch": batches.get(user(auth), identifier)})

    @router.post("/effect-batches/{identifier}/cancel")
    def cancel_batch(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return call(lambda: {"batch": batches.cancel(user(auth), identifier)})

    @router.post("/projects/{project_id}/effects/jobs")
    def create_job(project_id: str, body: EffectJobCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return call(lambda: manager.create(user(auth), project_id, body, authorize_start=mcp_task_start(request)))

    @router.get("/effect-jobs/{identifier}")
    def job(identifier: str, auth=Depends(authenticated)):
        return call(lambda: manager.get(user(auth), identifier))

    from .edit_openfilm import register_studio_routes
    register_studio_routes(router, "/effect-jobs/{identifier}/studio", manager.studio, authenticated, foreground, error)

    @router.post("/effect-jobs/{identifier}/cancel")
    def cancel_job(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return call(lambda: manager.cancel(user(auth), identifier))

    @router.post("/effect-jobs/{identifier}/resume")
    def resume_job(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return call(lambda: manager.resume(user(auth), identifier))

    @router.post("/projects/{project_id}/effects/select")
    def select(project_id: str, body: EffectSelection, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return call(lambda: manager.select(user(auth), project_id, body))

    @file_route(router, app, "/effect-jobs/{identifier}/file")
    def file(identifier: str, auth=Depends(authenticated)):
        job = manager._read(user(auth), identifier)
        if job["status"] != "succeeded": raise error(409, "not_ready", "剪辑结果尚未完成")
        path = (manager.service.media.root / job["output"]["media_job_id"] / "final.mp4").resolve()
        if not path.is_relative_to(manager.service.media.root.resolve()) or not path.is_file():
            raise error(404, "not_found", "视频文件无法读取")
        return FileResponse(path, media_type="video/mp4")

    @file_route(router, app, "/effect-jobs/{identifier}/artifacts/{name}")
    def artifact(identifier: str, name: str, auth=Depends(authenticated)):
        job = manager._read(user(auth), identifier)
        if job["status"] != "succeeded" or name not in ARTIFACTS:
            raise error(404, "not_found", "这份剪辑结果无法读取")
        from .edit_delivery_reports import saved_report
        fallback = saved_report(job.get("output") or {}, name)
        if fallback is not None:
            return fallback
        directory = (manager.root / identifier).resolve()
        path = (directory / ARTIFACTS[name]).resolve()
        if not path.is_relative_to(directory) or not path.is_file(): raise error(404, "not_found", "这份剪辑结果无法读取")
        return FileResponse(path, media_type="video/mp4" if name.endswith(".mp4") else "text/plain; charset=utf-8", headers={"Cache-Control": "private, no-store"})
    return router
