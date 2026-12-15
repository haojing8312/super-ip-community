"""Durable, account-scoped background render/package jobs for recorded videos.

The existing AiEditService remains the single owner of FFmpeg output and
media_jobs archives. This adapter only schedules it and records task state.
"""
from __future__ import annotations
from .task_concurrency import TaskExecutor

from concurrent.futures import Future, wait
from contextlib import contextmanager
import json
import threading
from typing import Literal
import uuid

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator

from .business_number_store import assign_number
from .ai_edit import AiEditFailure, CaptionStyle, get_ai_edit_service
from .ip_profile import StrictInput, encoded
from .media import now
from .media_runner import MediaFailure


ACTIVE = {"queued", "running"}
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


class _StopToken:
    """Serialize a stop signal against the final media database commit."""

    def __init__(self):
        self._event = threading.Event()
        self._commit_lock = threading.RLock()

    def set(self) -> None:
        with self._commit_lock:
            self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, seconds: float) -> bool:
        return self._event.wait(seconds)

    @contextmanager
    def commit_guard(self):
        with self._commit_lock:
            yield


class CreateJobInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    kind: Literal["render", "package"]
    expected_version: int = Field(ge=1)
    template: Literal["none", "clean", "warm", "outline"] | None = None
    style: CaptionStyle | None = None

    @model_validator(mode="after")
    def relevant_options(self):
        if self.kind == "render" and (self.template is not None or self.style is not None):
            raise ValueError("render does not accept packaging options")
        return self

    def operation(self) -> dict:
        return ({"kind": "render", "expected_version": self.expected_version}
                if self.kind == "render" else
                {"kind": "package", "expected_version": self.expected_version,
                 "template": self.template or "clean",
                 "style": self.style.model_dump(exclude_none=True) if self.style else {}})


class AiEditJobManager:

    def __init__(self, store, service):
        self.store, self.service = store, service
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.events: dict[str, _StopToken] = {}
        self.futures: dict[str, Future] = {}
        self.pool = TaskExecutor(thread_name_prefix="superip-ai-edit")
        self.recovery_future: Future | None = None
        recovering = []
        with self.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS ai_edit_jobs ("
                       "id TEXT PRIMARY KEY,user_id TEXT NOT NULL,project_id TEXT NOT NULL,"
                       "request_id TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,"
                       "value TEXT NOT NULL,UNIQUE(user_id,request_id))")
            db.execute("CREATE INDEX IF NOT EXISTS ai_edit_jobs_project "
                       "ON ai_edit_jobs(user_id,project_id)")
            stale = [dict(row) for row in db.execute("SELECT id,user_id,project_id,request_id,payload,status,value "
                                                     "FROM ai_edit_jobs WHERE status IN ('queued','running')")]
            for row in stale:
                value = json.loads(row["value"])
                if row["status"] == "queued":
                    value.update(status="interrupted", stage="服务重启，排队任务已中断",
                                 error={"code": "interrupted", "message": "服务重启后请重新发起制作"},
                                 updated_at=now())
                    db.execute("UPDATE ai_edit_jobs SET status='interrupted',value=? WHERE id=?",
                               (encoded(value), row["id"]))
                else:
                    value.update(stage="重启后核验已有成片", updated_at=now())
                    db.execute("UPDATE ai_edit_jobs SET value=? WHERE id=?", (encoded(value), row["id"]))
                    recovering.append(row)
        if recovering:
            self.recovery_future = self.pool.submit(self._recover_stale_rows, recovering)

    def _recover_stale_rows(self, rows: list[dict]) -> None:
        for row in rows:
            if self.stopping.is_set():
                return
            media_id = self._recover_committed_media(row)
            # Shutdown and recovery use this same gate. Once stopping is set,
            # a slow hash can finish but cannot write a late status update.
            with self.lock:
                if self.stopping.is_set():
                    return
                with self.store.transaction() as db:
                    latest = db.execute("SELECT value,status FROM ai_edit_jobs WHERE id=? AND user_id=?",
                                        (row["id"], row["user_id"])).fetchone()
                    if latest is None or latest["status"] != "running":
                        continue
                    value = json.loads(latest["value"])
                    if media_id:
                        value.update(status="succeeded", stage="成片已完成（重启后校验通过）",
                                     progress=100, error=None, result_media_job_id=media_id,
                                     result_version=json.loads(row["payload"])["expected_version"],
                                     updated_at=now())
                    else:
                        value.update(status="interrupted", stage="服务重启，制作已中断",
                                     error={"code": "interrupted", "message": "服务重启后请重新发起制作"},
                                     updated_at=now())
                    db.execute("UPDATE ai_edit_jobs SET status=?,value=? WHERE id=? AND user_id=?",
                               (value["status"], encoded(value), row["id"], row["user_id"]))

    def _recover_committed_media(self, row: dict) -> str | None:
        """Promote only the exact committed operation and its owned, intact video."""
        try:
            payload = json.loads(row["payload"])
            if payload.get("project_id") != row["project_id"]:
                return None
            kind, version = payload.get("kind"), payload.get("expected_version")
            if kind not in ("render", "package") or type(version) is not int or version < 1:
                return None
            project = self.service._read(row["user_id"], row["project_id"])
            operation = project.get("operations", {}).get(row["request_id"])
            expected = {"action": kind, "expected_version": version}
            if kind == "package":
                expected.update(template=payload.get("template"), style=payload.get("style"))
            if (not isinstance(operation, dict) or operation.get("payload") != expected or
                    operation.get("version") != version):
                return None
            media_id = operation.get("media_job_id")
            if not isinstance(media_id, str) or not media_id:
                return None
            if not any(item.get("number") == version for item in project.get("versions", [])):
                return None
            if kind == "render":
                media = self.service._verified_media_job(row["user_id"], project, version,
                                                         media_id, "ai_edit")
            else:
                media = self.service._verified_media_job(row["user_id"], project, version,
                                                         media_id, "ai_edit_package",
                                                         template=payload["template"],
                                                         style=payload["style"])
                base_id = (media or {}).get("output_metadata", {}).get("base_media_job_id")
                if not self.service._verified_media_job(row["user_id"], project, version,
                                                        base_id, "ai_edit"):
                    return None
            return media_id if media else None
        except (AiEditFailure, KeyError, TypeError, ValueError, OSError):
            return None

    def _read(self, user_id: str, job_id: str) -> dict:
        row = self.store.one("SELECT value FROM ai_edit_jobs WHERE id=? AND user_id=?",
                             (job_id, user_id))
        if row is None:
            raise AiEditFailure(404, "not_found", "剪辑制作任务不存在")
        return json.loads(row["value"])

    def get_job(self, user_id: str, job_id: str) -> dict:
        return self._read(user_id, job_id)

    def list_jobs(self, user_id: str, project_id: str) -> list[dict]:
        self.service.get_project(user_id, project_id)
        rows = self.store.all("SELECT value FROM ai_edit_jobs WHERE user_id=? AND project_id=? "
                              "ORDER BY rowid DESC LIMIT 20", (user_id, project_id))
        return [json.loads(row["value"]) for row in rows]

    def create_job(self, user_id: str, project_id: str, request_id: str,
                   operation: dict) -> dict:
        payload = {"project_id": project_id, **operation}
        with self.lock:
            prior = self.store.one("SELECT payload,value FROM ai_edit_jobs WHERE user_id=? AND request_id=?",
                                   (user_id, request_id))
            if prior:
                if json.loads(prior["payload"]) != payload:
                    raise AiEditFailure(409, "request_conflict", "请求编号已用于另一项剪辑制作")
                return json.loads(prior["value"])
            if self.stopping.is_set():
                raise AiEditFailure(503, "service_stopping", "剪辑服务正在退出，请稍后重试")
            project = self.service.get_project(user_id, project_id)
            if project["current_version"] != operation["expected_version"]:
                raise AiEditFailure(409, "version_conflict", "剪辑版本已变化，请刷新后重试")
            if operation["kind"] == "package" and not project.get("base_media_job_id"):
                raise AiEditFailure(409, "render_required", "请先导出基础剪辑成片")
            active = self.store.one("SELECT id FROM ai_edit_jobs WHERE user_id=? AND project_id=? "
                                    "AND status IN ('queued','running') LIMIT 1", (user_id, project_id))
            if active:
                raise AiEditFailure(409, "edit_busy", "当前剪辑项目已有正在进行的制作任务")
            job_id, created = str(uuid.uuid4()), now()
            value = {"id": job_id, "request_id": request_id, "project_id": project_id,
                     "kind": operation["kind"], "expected_version": operation["expected_version"],
                     "template": operation.get("template"), "style": operation.get("style"),
                     "status": "queued", "stage": "等待媒体资源", "progress": 0,
                     "error": None, "result_media_job_id": None, "result_version": None,
                     "cancel_requested": False, "created_at": created, "updated_at": created}
            with self.store.transaction() as db:
                assign_number(db, "ai_edit_jobs", user_id, value)
                db.execute("INSERT INTO ai_edit_jobs VALUES(?,?,?,?,?,?,?)",
                           (job_id, user_id, project_id, request_id, encoded(payload),
                            "queued", encoded(value)))
            event = _StopToken()
            self.events[job_id] = event
            try:
                self.futures[job_id] = self.pool.submit(self._run, user_id, job_id,
                                                        request_id, operation, event)
            except RuntimeError as exc:
                self._finish(user_id, job_id, "failed", "queue_unavailable",
                             "剪辑任务队列不可用，请稍后重试")
                self.events.pop(job_id, None)
                raise AiEditFailure(503, "queue_unavailable", "剪辑任务队列不可用，请稍后重试") from exc
            return value

    def _update(self, user_id: str, job_id: str, **changes) -> dict | None:
        with self.store.transaction() as db:
            row = db.execute("SELECT value,status FROM ai_edit_jobs WHERE id=? AND user_id=?",
                             (job_id, user_id)).fetchone()
            if row is None or row["status"] not in ACTIVE:
                return None
            value = json.loads(row["value"])
            value.update(changes, updated_at=now())
            db.execute("UPDATE ai_edit_jobs SET status=?,value=? WHERE id=? AND user_id=?",
                       (value["status"], encoded(value), job_id, user_id))
            return value

    def _finish(self, user_id: str, job_id: str, status: str, code: str,
                message: str) -> None:
        self._update(user_id, job_id, status=status, stage=message,
                     error={"code": code, "message": message})

    def _run(self, user_id: str, job_id: str, request_id: str,
             operation: dict, event: _StopToken) -> None:
        try:
            project_id = self._read(user_id, job_id)["project_id"]
            if event.is_set() or self.stopping.is_set():
                if self.stopping.is_set():
                    self._finish(user_id, job_id, "interrupted", "interrupted", "服务退出，任务在启动前中断")
                else:
                    self._finish(user_id, job_id, "cancelled", "cancelled", "用户取消，任务在启动前停止")
                return
            if self._update(user_id, job_id, status="running", stage="准备剪辑媒体", progress=5) is None:
                return

            def progress(stage: str, percent: float):
                if not event.is_set():
                    self._update(user_id, job_id, stage=str(stage)[:160],
                                 progress=max(0, min(99, round(percent))))

            if operation["kind"] == "render":
                project = self.service.render(user_id, project_id, request_id,
                                              operation["expected_version"],
                                              stop=event, progress=progress)
            else:
                project = self.service.package(user_id, project_id, request_id,
                                               operation["expected_version"],
                                               operation["template"], operation["style"],
                                               stop=event, progress=progress)
            media_id = project.get("media_job_id")
            if not media_id or project.get("current_version") != operation["expected_version"]:
                raise AiEditFailure(409, "output_unavailable", "剪辑完成但未找到当前版本成片")
            # Once the business service returned a committed, validated media job,
            # a simultaneous shutdown must not turn success into a false failure.
            self._update(user_id, job_id, status="succeeded", stage="成片已完成",
                         progress=100, error=None, result_media_job_id=media_id,
                         result_version=project["current_version"])
        except (AiEditFailure, MediaFailure) as exc:
            if self.stopping.is_set():
                self._finish(user_id, job_id, "interrupted", "interrupted", "服务退出，制作已中断")
            elif event.is_set() or exc.code in ("cancelled", "interrupted"):
                self._finish(user_id, job_id, "cancelled", "cancelled", "用户已取消制作")
            else:
                self._finish(user_id, job_id, "failed", exc.code, exc.message)
        except Exception:
            self._finish(user_id, job_id, "interrupted" if self.stopping.is_set() else "failed",
                         "interrupted" if self.stopping.is_set() else "edit_failed",
                         "服务退出，制作已中断" if self.stopping.is_set() else "剪辑制作失败，请检查媒体运行环境")
        finally:
            with self.lock:
                self.events.pop(job_id, None)
                self.futures.pop(job_id, None)

    def get_result(self, user_id: str, job_id: str) -> dict:
        job = self._read(user_id, job_id)
        project = None
        if job["status"] == "succeeded":
            try:
                candidate = self.service.get_project(user_id, job["project_id"])
                if (candidate.get("media_job_id") == job.get("result_media_job_id") and
                        candidate.get("current_version") == job.get("result_version")):
                    project = candidate
            except AiEditFailure:
                pass
        return {"job": job, "project": project}

    def cancel_job(self, user_id: str, job_id: str) -> dict:
        with self.lock:
            job = self._read(user_id, job_id)
            if job["status"] not in ACTIVE:
                return job
            event = self.events.get(job_id)
            if event is not None:
                event.set()
            future = self.futures.get(job_id)
            if event is None and future is None and job.get("stage") == "重启后核验已有成片":
                self._finish(user_id, job_id, "cancelled", "cancelled", "用户已取消成片恢复核验")
            elif future is not None and future.cancel():
                self._finish(user_id, job_id, "cancelled", "cancelled", "用户已取消排队任务")
                self.events.pop(job_id, None)
                self.futures.pop(job_id, None)
            else:
                self._update(user_id, job_id, stage="正在停止制作", cancel_requested=True)
            return self._read(user_id, job_id)

    def shutdown(self, timeout: float = 45) -> bool:
        """Signal owned workers, wait boundedly, then mark only non-running jobs."""
        with self.lock:
            self.stopping.set()
            for event in self.events.values():
                event.set()
            futures = list(self.futures.items())
            recovery = self.recovery_future
            self.pool.shutdown(wait=False, cancel_futures=True)
        pending = [future for _, future in futures]
        if recovery is not None:
            pending.append(recovery)
        if pending:
            wait(pending, timeout=timeout)
        with self.lock:
            for job_id, future in futures:
                if future.done():
                    # A cancelled queued Future never entered _run.
                    if future.cancelled():
                        row = self.store.one("SELECT user_id FROM ai_edit_jobs WHERE id=?", (job_id,))
                        if row:
                            self._finish(row["user_id"], job_id, "interrupted", "interrupted",
                                         "服务退出，排队任务已中断")
                    self.events.pop(job_id, None)
                    self.futures.pop(job_id, None)
            return all(future.done() for future in pending)


_MANAGER_INIT = threading.RLock()


def get_ai_edit_job_manager(app) -> AiEditJobManager:
    with _MANAGER_INIT:
        if not hasattr(app.state, "ai_edit_jobs"):
            app.state.ai_edit_jobs = AiEditJobManager(app.state.store, get_ai_edit_service(app))
        return app.state.ai_edit_jobs


def create_ai_edit_jobs_router(app, authenticated, error):
    router = APIRouter(prefix="/api/ai-edit")

    def user(auth) -> str:
        return str(auth["user"]["id"])

    def call(action):
        try:
            return action()
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/projects/{project_id}/jobs", status_code=202)
    def create(project_id: str, body: CreateJobInput, auth=Depends(authenticated)):
        return {"job": call(lambda: get_ai_edit_job_manager(app).create_job(
            user(auth), project_id, body.request_id, body.operation()))}

    @router.get("/projects/{project_id}/jobs")
    def list_project(project_id: str, auth=Depends(authenticated)):
        return {"items": call(lambda: get_ai_edit_job_manager(app).list_jobs(user(auth), project_id))}

    @router.get("/jobs/{job_id}")
    def detail(job_id: str, auth=Depends(authenticated)):
        return call(lambda: get_ai_edit_job_manager(app).get_result(user(auth), job_id))

    @router.post("/jobs/{job_id}/cancel")
    def cancel(job_id: str, auth=Depends(authenticated)):
        return {"job": call(lambda: get_ai_edit_job_manager(app).cancel_job(user(auth), job_id))}

    return router
