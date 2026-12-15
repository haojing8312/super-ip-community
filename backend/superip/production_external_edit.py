"""Adopt a validated same-path external edit without changing generation history."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import shutil
import threading
from uuid import uuid4

from .business_number_store import assign_number
from .creator import timestamp
from .ip_profile import encoded
from .media import load_config
from .media_runner import MediaFailure
from .production_audio import _copy_asset, _decode, _media_environment, _probe, _sha256


def _stamp(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino


class ExternalEditRefresh:
    def __init__(self, app, error):
        self.app, self.error = app, error
        self.guard = threading.Lock()
        self.locks = {}

    def refresh(self, user, project):
        with self.guard:
            lock = self.locks.setdefault((user, project), threading.Lock())
        with lock:
            try:
                return self._refresh(user, project)
            except (OSError, MediaFailure) as exc:
                if getattr(exc, "code", "") == "runtime_unavailable":
                    raise self.error(409, "media_tools_unavailable", "视频读取组件暂不可用，请先在环境中心完成准备") from exc
                raise self.error(409, "external_video_unavailable",
                    "暂时无法读取修改后的视频，请等剪辑软件导出完成后重新读取") from exc

    def _refresh(self, user, project):
        from .production import _current, _read, _stale, _workspace, _save_workspace, _select, production_project_busy
        from .production_title_cover import saved_state, save_state, channel_slots
        from .workflow_execution_control import require_control
        app, error, stop = self.app, self.error, threading.Event()
        started_at = timestamp()
        session = app.state.local_agent_session_stamp()
        with app.state.store.transaction() as db:
            require_control(db, user, project, error)
            creation = _current(db, user, project, error, require=True)
            workspace = _workspace(db, user, project)
            identifier = workspace["selected"].get("edit")
            if not identifier:
                return {"changed": False}
            selected = _read(db, "production_jobs", identifier, user, error)
            if (selected["kind"] != "edit" or selected["project_id"] != project
                    or selected["status"] != "succeeded" or _stale(db, user, selected, error)):
                raise error(409, "stale_input", "请先选用当前稿件的有效成片")
            root_id = selected.get("_external_edit_root_id", selected["id"])
            root = _read(db, "production_jobs", root_id, user, error)
            if root["kind"] != "edit" or root["project_id"] != project:
                raise error(409, "stale_input", "请先选用当前项目的有效成片")
            media = _read(db, "media_jobs", root["output"]["media_job_id"], user, error)
            watches = [(root, media)]
            if selected["id"] != root["id"]:
                watches.append((selected, _read(db, "media_jobs", selected["output"]["media_job_id"], user, error)))
            state = saved_state(db, user, project, creation)
            config = load_config(app.state.store, user)
        media_root = app.state.media.root.resolve()
        for candidate, candidate_media in watches:
            watched = media_root / candidate["id"] / "final.mp4"
            if watched.resolve() != watched or not watched.is_file():
                raise error(409, "external_video_unavailable", "成片文件已移动，请放回原文件夹并保持原文件名后重新读取")
            before = _stamp(watched)
            digest = _sha256(watched, stop)
            if _stamp(watched) != before:
                raise MediaFailure("asset_changed", "文件正在变化")
            if digest != candidate.get("_external_edit_observed_sha256", candidate["output"]["sha256"]):
                root, media, root_id = candidate, candidate_media, candidate["id"]
                break
        else:
            return {"changed": False}
        with app.state.store.transaction() as db:
            if production_project_busy(db, user, project):
                raise error(409, "job_running", "当前项目仍在制作，请完成后重新读取")

        new_id = str(uuid4())
        directory = app.state.production.root / new_id
        archive = media_root / new_id
        # Unique, owned directories are removed on failure; never touch the user's export.
        allocated = []
        committed = False
        try:
            directory.mkdir(parents=True, exist_ok=False)
            allocated.append(directory)
            archive.mkdir(parents=True, exist_ok=False)
            allocated.append(archive)
            target, copied_digest = _copy_asset({"path": str(watched), "size": before[0],
                "mtime_ns": before[1], "sha256": digest}, directory, "final", stop)
            if copied_digest != digest or _stamp(watched) != before:
                raise MediaFailure("asset_changed", "文件正在变化")
            metadata = _probe(target, config, directory, _media_environment(config), stop)
            if not metadata["has_video"] or min(metadata["width"], metadata["height"]) <= 0:
                raise MediaFailure("invalid_output", "文件没有可播放的视频画面")
            _decode(target, config, directory, _media_environment(config), stop,
                    video=True, audio=metadata["has_audio"])
            picture_inputs = selected.get("_runner_inputs", {})
            required = picture_inputs.get("required_article_images")
            final, _ = _copy_asset({"path": str(target), "sha256": digest}, archive, "final", stop)
            old_media_path = self._preserve_original(root, media, media_root, stop)
            at = timestamp()
            output = {**metadata, "sha256": digest, "media_job_id": new_id, "engine": "external_edit"}
            job = self._record(new_id, selected, creation, at, "edit", selected.get("source_job_id"),
                target, output, {"engine": "external_edit"}, started_at=started_at)
            job.update(origin="external_edit", _external_edit_root_id=root_id,
                       _external_previous_job_id=selected["id"])
            if required:
                job["_runner_inputs"] = {"required_article_images": deepcopy(required),
                                         "visual_candidates": deepcopy(picture_inputs.get("visual_candidates", []))}
            value = {"id": new_id, "request_id": "external-edit:" + new_id,
                "creation_id": creation["id"], "revision": creation["revision"],
                "script": creation["body"], "title": creation["title"],
                "status": "succeeded", "progress": 100, "stage": "已完成", "error": None,
                "origin": "external_edit", "source_skill": None, "parent_job_id": selected["output"]["media_job_id"],
                "output_path": str(final), "output_metadata": output, "created_at": at, "updated_at": at}
            value.update({key: job[key] for key in ("started_at", "finished_at", "elapsed_seconds")})
            copies = {}
            cover_ids = set(state["selected"].values()) | {workspace["selected"].get("cover")}
            for cover_id in cover_ids - {None}:
                clone = self._reuse_cover(user, cover_id, selected, job, creation, allocated)
                if clone:
                    copies[cover_id] = clone
            if _stamp(watched) != before or _sha256(watched, stop) != digest:
                raise MediaFailure("asset_changed", "文件正在变化")
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                require_control(db, user, project, error)
                fresh_creation = _current(db, user, project, error, require=True)
                fresh = _workspace(db, user, project)
                fresh_state = saved_state(db, user, project, fresh_creation)
                if (session != app.state.local_agent_session_stamp()
                        or any(fresh_creation[key] != creation[key] for key in ("id", "revision", "source_hash"))
                        or fresh["version"] != workspace["version"] or fresh_state != state
                        or _stale(db, user, selected, error) or production_project_busy(db, user, project)):
                    raise error(409, "source_changed", "当前制作内容已变化，请重新读取")
                self._insert(db, user, job)
                assign_number(db, "media_jobs", user, value)
                db.execute("INSERT INTO media_jobs VALUES(?,?,?,?,?,?)", (new_id, user, value["request_id"],
                    encoded({"origin": "external_edit"}), "succeeded", encoded(value)))
                root["_external_edit_observed_sha256"] = digest
                app.state.production.save(db, root)
                if old_media_path:
                    media.update(output_path=str(old_media_path), _archived_sha256=root["output"]["sha256"])
                elif not media.get("_archived_sha256"):
                    # If the original bytes were overwritten everywhere, retain its record,
                    # but never serve the changed alias as the old version.
                    media.update(output_path=str(media_root / root_id / "history" / (root["output"]["sha256"] + ".mp4")),
                                 _archived_sha256=root["output"]["sha256"])
                    root["original_file_available"] = False
                    app.state.production.save(db, root)
                db.execute("UPDATE media_jobs SET value=? WHERE id=? AND user_id=?", (encoded(media), media["id"], user))
                _select(db, user, fresh, job)
                for clone in copies.values():
                    self._insert(db, user, clone)
                sizes = {s["key"]: (s["width"], s["height"]) for s in channel_slots(job)}
                state["selected"] = {key: copies[old]["id"] for key, old in state["selected"].items()
                    if old in copies and (copies[old]["output"]["width"], copies[old]["output"]["height"]) == sizes.get(key)}
                main = copies.get(workspace["selected"].get("cover"))
                if state["channels"]:
                    main = next((clone for clone in copies.values() if clone["id"] in state["selected"].values()), None)
                if main:
                    fresh["selected"]["cover"] = main["id"]
                save_state(db, user, project, creation, state)
                _save_workspace(db, user, fresh)
                committed = True
            return {"changed": True, "job_id": new_id}
        finally:
            if not committed:
                # All paths here were allocated from fresh UUIDs by this operation.
                for path in allocated:
                    if path.parent in {app.state.production.root, media_root} and path.resolve() == path:
                        shutil.rmtree(path, ignore_errors=True)

    def _preserve_original(self, root, media, media_root, stop):
        if media.get("_archived_sha256"):
            return None
        digest = root["output"]["sha256"]
        original = Path(root["_output_path"])
        expected_root = self.app.state.production.root / root["id"]
        if not original.resolve().is_relative_to(expected_root) or not original.is_file() or _sha256(original, stop) != digest:
            return None
        history = media_root / root["id"] / "history"
        if history.resolve() != history:
            raise MediaFailure("invalid_output", "文件夹不可用")
        history.mkdir(exist_ok=True)
        preserved = history / (digest + ".mp4")
        if preserved.is_file() and _sha256(preserved, stop) == digest:
            return preserved
        if preserved.exists():
            raise MediaFailure("asset_changed", "历史文件不可用")
        return _copy_asset({"path": str(original), "sha256": digest}, history, digest, stop)[0]

    @staticmethod
    def _record(identifier, source, creation, at, kind, parent, path, output, inputs, *, started_at=None):
        started_at = started_at or at
        finished_at = timestamp()
        return {"id": identifier, "project_id": source["project_id"], "request_id": "external-edit:" + identifier,
            "kind": kind, "creation_id": creation["id"], "revision": creation["revision"],
            "source_job_id": parent, "status": "succeeded", "progress": 100, "stage": "已完成", "error": None,
            "inputs": {"options": {}, "title": creation["title"], "text": creation["body"]},
            "output": output, "created_at": at, "updated_at": at, "_source_hash": creation["source_hash"],
            "started_at": started_at, "finished_at": finished_at,
            "elapsed_seconds": (datetime.fromisoformat(finished_at) - datetime.fromisoformat(started_at)).total_seconds(),
            "_runner_inputs": inputs, "_output_path": str(path)}

    @staticmethod
    def _insert(db, user, job):
        assign_number(db, "production_jobs", user, job)
        db.execute("INSERT INTO production_jobs VALUES(?,?,?,?,?,?,?)", (job["id"], user, job["project_id"],
            job["request_id"], encoded({"origin": "external_edit"}), job["status"], encoded(job)))

    def _reuse_cover(self, user, identifier, old_edit, new_edit, creation, allocated):
        from .production import _read, _stale
        started_at = timestamp()
        with self.app.state.store.transaction() as db:
            old = _read(db, "production_jobs", identifier, user, self.error)
            if old["status"] != "succeeded" or old.get("source_job_id") != old_edit["id"] or _stale(db, user, old, self.error):
                return None
            try:
                data = self.app.state.title_cover.backend.checked_cover(db, user, identifier)
            except Exception as exc:
                if getattr(exc, "code", "") in {"invalid_cover", "asset_changed"}:
                    return None
                raise
        clone_id = str(uuid4())
        directory = self.app.state.production.root / clone_id
        directory.mkdir(exist_ok=False)
        allocated.append(directory)
        target = directory / "cover.png"
        target.write_bytes(data)
        keys = ("cover_text", "instruction", "person_mode", "person_reference", "channel_slots", "metadata")
        inputs = {key: deepcopy(old["_runner_inputs"][key]) for key in keys if key in old["_runner_inputs"]}
        inputs["engine"] = "reuse"
        output = {key: deepcopy(old["output"][key]) for key in ("sha256", "width", "height", "mime_type", "publish_metadata") if key in old["output"]}
        clone = self._record(clone_id, old, creation, timestamp(), "cover", new_edit["id"], target, output, inputs, started_at=started_at)
        clone["inputs"]["options"] = deepcopy(old["inputs"].get("options", {}))
        clone.update(origin="reused_cover", _reused_from_job_id=identifier)
        return clone
