"""Attach a local editor export to its original production project."""
import json
import shutil
import threading
from copy import deepcopy
from uuid import uuid4

from .business_number_store import assign_number
from .creator import timestamp
from .edit_openfilm import EditStudio
from .ip_profile import encoded
from .media import load_config
from .media_runner import MediaFailure
from .production_audio import _copy_asset, _decode, _media_environment, _probe
from .production_external_edit import ExternalEditRefresh


class ProductionStudio:
    def __init__(self, app, authenticated, error):
        self.app, self.authenticated, self.error = app, authenticated, error
        self.service = app.state
        self.stopping = threading.Event()
        self.studio = EditStudio(self)

    @property
    def root(self):
        return self.app.state.production.root

    def session_stamp(self):
        return self.app.state.local_agent_session_stamp()

    def authorize(self, user):
        if str(self.authenticated()["user"]["id"]) != user:
            raise self.error(409, "session_changed", "请重新打开当前账号的剪辑工程。")
        return self.session_stamp()

    def _read(self, user, identifier):
        from .production import _read
        with self.app.state.store.transaction() as db:
            job = _read(db, "production_jobs", identifier, user, self.error)
        if job["kind"] != "edit" or job.get("original_file_available") is False:
            raise self.error(409, "invalid_output", "请选择已保存的剪辑成片。")
        if not job.get("_config"):
            job["_config"] = load_config(self.app.state.store, user)
        return job

    def register_studio_export(self, user, parent, export_id, path, receipt, stamp):
        from .production import _current, _stale
        from .workflow_execution_control import require_control
        project = parent["project_id"]
        request = "openfilm:" + parent["id"] + ":" + export_id
        store = self.app.state.store
        with store.transaction() as db:
            row = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND request_id=?", (user, request)).fetchone()
            if row:
                prior = json.loads(row["value"])
                if prior.get("parent_edit_id") != parent["id"] or prior.get("studio_export_id") != export_id:
                    raise self.error(409, "idempotency_conflict", "导出记录与已有任务不一致。")
                return {"job_id": prior["id"]}
            require_control(db, user, project, self.error)
            creation = _current(db, user, project, self.error, require=True)
            if _stale(db, user, parent, self.error):
                raise self.error(409, "stale_input", "当前稿件或素材已变化，已导出的视频保留在剪辑工程中。")
        new_id = str(uuid4())
        directory = self.root / new_id
        archive = self.app.state.media.root.resolve() / new_id
        stop, config = threading.Event(), parent["_config"]
        env = _media_environment(config)
        allocated = []
        try:
            directory.mkdir()
            allocated.append(directory)
            archive.mkdir()
            allocated.append(archive)
            target, digest = _copy_asset({"path": str(path), "sha256": receipt["sha256"]}, directory, "final", stop)
            metadata = _probe(target, config, directory, env, stop)
            if not metadata["has_audio"] or not metadata["has_video"] or not receipt.get("seconds") or abs(metadata["duration"] - receipt["seconds"]) > .35:
                raise MediaFailure("invalid_output", "导出的视频与剪辑时间线不一致。")
            _decode(target, config, directory, env, stop, video=True, audio=True)
            inputs = parent.get("_runner_inputs") or {}
            final, _ = _copy_asset({"path": str(target), "sha256": digest}, archive, "final", stop)
            output = {**metadata, "engine": "openfilm", "sha256": digest, "media_job_id": new_id}
            at = timestamp()
            bindings = {k: deepcopy(inputs[k]) for k in ("required_article_images", "visual_candidates", "effect_id") if k in inputs}
            job = ExternalEditRefresh._record(new_id, parent, creation, at, "edit", parent.get("source_job_id"),
                                              target, output, bindings)
            job.update(request_id=request, parent_edit_id=parent["id"], studio_export_id=export_id, studio_revision=receipt.get("revision"),
                       effect_id=parent.get("effect_id"), effect_revision=parent.get("effect_revision"))
            media = {"id": new_id, "request_id": request, "creation_id": creation["id"], "revision": creation["revision"],
                     "script": creation["body"], "title": creation["title"], "status": "succeeded", "stage": "已完成",
                     "progress": 100, "error": None, "origin": "external_edit", "source_skill": "openfilm",
                     "parent_job_id": parent["output"]["media_job_id"], "output_path": str(final), "output_metadata": output,
                     "created_at": at, "updated_at": at}
            with store.transaction() as db:
                require_control(db, user, project, self.error)
                if stamp != self.session_stamp() or _stale(db, user, parent, self.error):
                    raise self.error(409, "stale_input", "账号或稿件已变化，请重新核对后保存。")
                versions = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND project_id=?", (user, project))
                siblings = (json.loads(row["value"]) for row in versions)
                job["effect_version"] = 1 + max((v.get("effect_version") or 0 for v in siblings
                                                if v.get("source_job_id") == parent.get("source_job_id")
                                                and v.get("effect_id") == job.get("effect_id")), default=0)
                ExternalEditRefresh._insert(db, user, job)
                assign_number(db, "media_jobs", user, media)
                db.execute("INSERT INTO media_jobs VALUES(?,?,?,?,?,?)",
                           (new_id, user, request, encoded({"parent_edit_id": parent["id"]}), "succeeded", encoded(media)))
            allocated.clear()
            return {"job_id": new_id}
        finally:
            for item in allocated:
                if item.resolve() == item and item.parent in (self.root.resolve(), self.app.state.media.root.resolve()):
                    shutil.rmtree(item, ignore_errors=True)
