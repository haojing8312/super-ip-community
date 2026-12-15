"""Owned resumable video preparation; completed stages live with the original run."""
from .ai_policies import capture as capture_policy, job_scope as policy_job_scope, model_for
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from threading import Event
import uuid

from .business_number_store import assign_number
from .content_center import ContentCenterError
from .content_center_inputs import PrepareVideoInput
from .content_video_prepare import prepare_video
from .local_agent import AgentConfig


def now():
    return datetime.now(timezone.utc).isoformat()


class PrepareRuns:
    def __init__(self, app):
        self.app = app
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="content-prepare")
        self.stops = {}
        self.shutdown = Event()
        with app.state.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS content_prepare_runs(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))")
            for row in db.execute("SELECT id,value FROM content_prepare_runs"):
                value = json.loads(row["value"])
                if value["status"] in {"queued", "running"}:
                    value.update(status="interrupted", stage="任务已停止，可继续处理", updated_at=now())
                    db.execute("UPDATE content_prepare_runs SET value=? WHERE id=?", (json.dumps(value, ensure_ascii=False), row["id"]))

    def close(self):
        self.shutdown.set()
        self.pool.shutdown(wait=True, cancel_futures=True)

    def read(self, user, identifier, *, public=True):
        row = self.app.state.store.one("SELECT value FROM content_prepare_runs WHERE id=? AND user_id=?", (identifier, user))
        if not row:
            raise ContentCenterError(404, "not_found", "生成任务不存在")
        value = json.loads(row["value"])
        return {k: v for k, v in value.items() if not k.startswith("_")} if public else value

    def update(self, user, identifier, **changes):
        with self.app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM content_prepare_runs WHERE id=? AND user_id=?", (identifier, user)).fetchone()
            if not row:
                return
            value = json.loads(row["value"])
            previous = dict(value)
            event = self.stops.get(identifier)
            if changes.get("status") == "succeeded" and event and event.is_set():
                changes = {"status": "cancelled", "stage": "处理已停止", "finished_at": now(),
                           "error": {"code": "cancelled", "message": "处理已停止，已完成的内容会保留"}}
            value.update(**changes, updated_at=now())
            from .task_timing import record_transition
            record_transition(value, previous, value["updated_at"])
            if changes.get("status") in {"succeeded", "cancelled", "failed", "interrupted"}:
                self.stops.pop(identifier, None)
            db.execute("UPDATE content_prepare_runs SET value=? WHERE id=? AND user_id=?", (json.dumps(value, ensure_ascii=False), identifier, user))

    def start(self, user, request_id, path, fields, directory):
        with Path(path).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        identity = {"source_sha256": digest, "options": fields.model_dump()}
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT id,value FROM content_prepare_runs WHERE user_id=? AND request_id=?", (user, request_id)).fetchone()
            if prior:
                value = json.loads(prior["value"])
                if value["_identity"] != identity:
                    raise ContentCenterError(409, "request_conflict", "此请求编号已用于其他视频或生成设置")
                return self.read(user, prior["id"]), False
            active = [json.loads(row["value"]) for row in db.execute("SELECT value FROM content_prepare_runs WHERE user_id=?", (user,))]
            if any(v["status"] in {"queued", "running"} for v in active):
                raise ContentCenterError(409, "generation_running", "已有视频正在生成发布信息，请等待完成后重试")
            agent = self.app.state.local_agent_config(user)
            agent = agent.model_copy(update={"model": model_for("content-video-prepare.prepare-video.1", agent.model)})
            value = {"_ai_policy_snapshot": capture_policy("content-video-prepare.", "transcript-proofreading."), "id": str(uuid.uuid4()), "status": "queued", "stage": "等待处理视频", "result": None,
                     "error": None, "created_at": now(), "title": Path(path).name.removeprefix("file-"), "original_filename": Path(path).name.removeprefix("file-"), "source_sha256": digest,
                     "_identity": identity, "_path": str(path), "_directory": str(directory),
                     "model": agent.model, "_agent": agent.model_dump()}
            assign_number(db, "content_prepare_runs", user, value)
            db.execute("INSERT INTO content_prepare_runs VALUES(?,?,?,?)", (value["id"], user, request_id, json.dumps(value, ensure_ascii=False)))
        self.resume(user, value["id"])
        return self.read(user, value["id"]), True

    def resume(self, user, identifier):
        value = self.read(user, identifier, public=False)
        with self.app.state.store.transaction() as db:
            latest = json.loads(db.execute("SELECT value FROM content_prepare_runs WHERE id=? AND user_id=?", (identifier, user)).fetchone()["value"])
            if latest["status"] == "succeeded" or identifier in self.stops:
                return self.read(user, identifier)
            if any(json.loads(row["value"])["status"] in {"queued", "running"}
                   for row in db.execute("SELECT value FROM content_prepare_runs WHERE user_id=? AND id<>?", (user, identifier))):
                raise ContentCenterError(409, "generation_running", "请先完成或停止正在处理的视频")
            stop = Event()
            self.stops[identifier] = stop
            latest.pop("finished_at", None)
            latest.update(status="queued", error=None, cancel_requested=False, updated_at=now())
            db.execute("UPDATE content_prepare_runs SET value=? WHERE id=? AND user_id=?", (json.dumps(latest, ensure_ascii=False), identifier, user))
        stamp = self.app.state.local_agent_session_stamp()
        self.pool.submit(self.run, user, value, stop, stamp)
        return self.read(user, identifier)

    def cancel(self, user, identifier):
        with self.app.state.store.transaction():
            value = self.read(user, identifier)
            if value["status"] in {"queued", "running"}:
                event = self.stops.get(identifier)
                if event:
                    event.set()
                self.update(user, identifier, stage="正在停止处理")
        return self.read(user, identifier)

    @policy_job_scope(2)
    def run(self, user, value, stop, stamp):
        identifier = value["id"]
        def guard():
            if stop.is_set() or self.shutdown.is_set():
                raise ContentCenterError(409, "cancelled", "处理已停止，已完成的内容会保留")
            if stamp != self.app.state.local_agent_session_stamp():
                raise ContentCenterError(401, "session_changed", "账号会话已变化，处理已停止")
        try:
            guard()
            with Path(value["_path"]).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != value["source_sha256"]:
                    raise ContentCenterError(409, "source_changed", "视频文件已变化，请重新选择视频")
            self.update(user, identifier, status="running", started_at=value.get("started_at") or now())
            result = prepare_video(self.app, user, Path(value["_path"]), PrepareVideoInput(**value["_identity"]["options"]),
                Path(value["_directory"]), guard, progress=lambda stage: self.update(user, identifier, stage=stage),
                partial=lambda result: self.update(user, identifier, result=result),
                agent_config=AgentConfig(**value["_agent"]))
            guard()
            self.update(user, identifier, status="succeeded", stage="发布信息已生成", result=result, finished_at=now())
        except Exception as exc:
            code = getattr(exc, "code", "generation_failed")
            self.update(user, identifier, status="cancelled" if code == "cancelled" else "failed",
                        stage="处理未完成", error={"code": code, "message": getattr(exc, "message", "发布信息未完整生成，已完成的内容会保留，请重试")}, finished_at=now())
        finally:
            if self.stops.get(identifier) is stop:
                self.stops.pop(identifier, None)
