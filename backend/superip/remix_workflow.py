"""Reference analysis, paid narration stages and local composition orchestration."""
from __future__ import annotations
from .task_concurrency import task_key

from datetime import datetime
from .ai_policies import job_scope as policy_job_scope
import json
from pathlib import Path
import shutil
import threading
import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import Field

from .business_number_store import assign_number
from .cloud_media import CloudMediaError
from .cloud_workbench import CloudQuoteInput
from .ip_profile import StrictInput, encoded
from .media import load_config, now
from .media_runner import MediaFailure, probe_media
from .remix import RemixVersion, archive_execution, execution_pending, public
from .remix_composition import compose_clips, digest, local_plan


class AnalysisStart(RemixVersion):
    request_id: str | None = Field(default=None, min_length=1, max_length=128)


class NarrationQuote(RemixVersion):
    request_id: str = Field(min_length=1, max_length=128)
    stage: Literal["audio", "avatar"]
    avatar_asset_id: str | None = None
    voice_asset_id: str | None = None
    model_code: str | None = None


class NarrationSubmit(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    quote_id: str = Field(min_length=1)
    accepted_points: str = Field(min_length=1, max_length=64)


class NarrationRecover(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)


class ComposeInput(RemixVersion):
    batch_id: str | None = None
    include_presenter: bool = True


class ScriptInput(RemixVersion):
    own_script: str = Field(min_length=1, max_length=12000)


def elapsed(start):
    return max(0, round((datetime.fromisoformat(now()) - datetime.fromisoformat(start)).total_seconds(), 3))


class RemixWorkflow:
    def __init__(self, app, error):
        self.app, self.error = app, error
        self.stop = threading.Event()
        self.threads = set()
        self.lock = threading.RLock()
        self._schema_store = None

    @property
    def store(self):
        store = self.app.state.store
        with self.lock:
            if self._schema_store is not store:
                with store.transaction() as db:
                    db.execute("CREATE TABLE IF NOT EXISTS remix_narrations(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,job_id TEXT NOT NULL,request_id TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))")
                self._schema_store = store
        return store

    @property
    def workbench(self):
        return self.app.state.cloud_workbench

    def get(self, user, jid):
        value = self.app.state.remix.get(user, jid)
        if not value:
            raise self.error(404, "not_found", "参考改编任务不存在")
        return value

    def job_lock(self, user, jid):
        return self.app.state.remix.job_lock(user, jid)

    def records(self, user, jid):
        return [json.loads(r["value"]) for r in self.store.all(
            "SELECT value FROM remix_narrations WHERE user_id=? AND job_id=? ORDER BY rowid DESC LIMIT 100", (user, jid))]

    def pending(self, user, jid):
        job = self.get(user, jid)
        return any((job.get(key) or {}).get("status") == "running" for key in ("analysis_run", "composition_run")) or any(
            r.get("confirmed_at") and r["status"] in {"submitting", "unknown", "queued", "running", "downloading", "reconciliation_required"} for r in self.records(user, jid))

    def guard(self, user, jid, version=None):
        job = self.get(user, jid)
        from . import hypit_retirement as retirement
        if retirement.read_only(job):
            raise self.error(409, retirement.CODE, retirement.MESSAGE)
        if (version is not None and job["version"] != version) or job["status"] == "running" or execution_pending(job) or self.pending(user, jid):
            raise self.error(409, "workflow_busy", "任务已变化或仍在制作，请先查看当前进度。")
        generation = getattr(self.app.state, "remix_generation", None)
        if generation and generation.pending(user, jid):
            raise self.error(409, "generation_pending", "镜头仍在生成，请先查看原任务进度。")
        return job

    def _save(self, user, record):
        record["updated_at"] = now()
        with self.store.transaction() as db:
            db.execute("UPDATE remix_narrations SET value=? WHERE id=? AND user_id=?", (encoded(record), record["id"], user))

    def _record(self, user, jid, request):
        row = self.store.one("SELECT value FROM remix_narrations WHERE user_id=? AND job_id=? AND request_id=?", (user, jid, request))
        if not row:
            raise self.error(404, "not_found", "口播任务不存在")
        return json.loads(row["value"])

    @staticmethod
    def _public(record):
        return {k: v for k, v in record.items() if not k.startswith("_")}

    def narration(self, user, jid):
        job = self.get(user, jid)
        records = self.records(user, jid)
        current = [r for r in records if r["_script"] == job["own_script"]]
        latest_audio = next((r for r in current if r["stage"] == "audio" and r.get("confirmed_at")), None)
        def cloud_record(stage):
            record = next((r for r in current if r["stage"] == stage and (stage != "avatar" or not latest_audio or r.get("source_audio_request_id") == latest_audio["request_id"])), None)
            if not record or not record.get("cloud_job"):
                return None
            return {**record["cloud_job"], "status": record["status"], "request_id": record["request_id"],
                    "local_record_id": record["id"], "business_number": record.get("business_number"), "error": record.get("error")}
        return {"job": public(job), "stage": current[0]["stage"] if current else None,
                "audio_job": cloud_record("audio"), "avatar_job": cloud_record("avatar"),
                "unresolved_request_id": next((r["request_id"] for r in current if r.get("confirmed_at") and r["status"] in {"unknown", "submitting", "reconciliation_required"}), None),
                "history": [self._public(r) for r in records]}

    def quote(self, user, jid, body):
        # Serialize quotes/consent against this job, including quote network I/O.
        with self.job_lock(user, jid):
            old = self.store.one("SELECT value FROM remix_narrations WHERE user_id=? AND request_id=?", (user, body.request_id))
            requested = body.model_dump(exclude={"expected_version"})
            if old:
                record = json.loads(old["value"])
                if record["_request"] != requested or record["job_id"] != jid or record["_script"] != self.get(user, jid)["own_script"]:
                    raise self.error(409, "idempotency_conflict", "此提交编号已用于其他口播内容。")
                if record.get("quote"):
                    if record["status"] == "cancelled":
                        raise self.error(409, "request_cancelled", "这次生成已取消，请重新点击生成。")
                    return {**self._public(record), "available_points": self.workbench.cloud.balance(user)["available"]}
            job = self.guard(user, jid, body.expected_version)
            if not job["own_script"].strip():
                raise self.error(400, "script_required", "请先完成并检查改编口播稿。")
            payload = {"request_id": body.request_id}
            if body.stage == "audio":
                if not body.voice_asset_id or body.avatar_asset_id:
                    raise self.error(400, "voice_required", "请选择声音。")
                payload.update(operation="tts", voice_asset_id=body.voice_asset_id, text=job["own_script"], model_code=body.model_code)
            else:
                if not body.avatar_asset_id or body.voice_asset_id or body.model_code:
                    raise self.error(400, "avatar_required", "请选择数字人形象。")
                audio = next((r for r in self.records(user, jid) if r["stage"] == "audio" and r["_script"] == job["own_script"] and r.get("confirmed_at")), None)
                if not audio or audio["status"] != "succeeded" or not audio.get("cloud_job_id"):
                    raise self.error(409, "audio_required", "请先为这份口播稿生成声音。")
                avatar = self.workbench._asset(user, body.avatar_asset_id, {"avatar", "avatar_image"})
                caps = self.workbench.cloud.capabilities(user)
                operations = caps.get("operations", {})
                economy = operations.get("economy_avatar", {})
                operation = "economy_avatar" if economy.get("enabled") and (avatar["kind"] == "avatar_image" or economy.get("acceptsVideoTemplate")) else "photo_avatar" if avatar["kind"] == "avatar_image" else "lip_sync"
                payload.update(operation=operation, avatar_asset_id=body.avatar_asset_id, audio_job_id=audio["cloud_job_id"])
            quote = self.workbench.prepare_quote(user, CloudQuoteInput.model_validate(payload))
            if self.get(user, jid)["version"] != job["version"]:
                raise self.error(409, "input_changed", "方案已变化，请按最新口播稿重新生成。")
            record = {"id": str(uuid.uuid4()), "job_id": jid, "request_id": body.request_id, "stage": body.stage,
                      "operation": payload["operation"], "quote": quote, "quote_id": quote["id"], "status": "quoted",
                      "cloud_job_id": None, "created_at": now(), "updated_at": now(), "error": None,
                      "_request": requested, "_script": job["own_script"]}
            if body.stage == "avatar":
                record["source_audio_request_id"] = audio["request_id"]
            with self.store.transaction() as db:
                if old:
                    record = json.loads(old["value"])
                else:
                    assign_number(db, "remix_narrations", user, record)
                    db.execute("INSERT INTO remix_narrations VALUES(?,?,?,?,?)", (record["id"], user, jid, body.request_id, encoded(record)))
            return {**self._public(record), "available_points": self.workbench.cloud.balance(user)["available"]}

    def submit(self, user, jid, body, *, recover=False):
        with self.job_lock(user, jid):
            record = self._record(user, jid, body.request_id)
            job = self.get(user, jid)
            if recover and not record.get("confirmed_at"):
                record.update(status="cancelled", finished_at=now())
                self._save(user, record)
                return {**self.narration(user, jid), "status": "cancelled", "request_id": body.request_id, "cloud_job": None}
            if record["status"] == "cancelled":
                raise self.error(409, "request_cancelled", "这次生成已取消，请重新点击生成。")
            if not record.get("confirmed_at"):
                self.guard(user, jid)
                if record["_script"] != job["own_script"] or body.quote_id != record["quote_id"]:
                    raise self.error(409, "input_changed", "口播稿或预计积分已变化，请重新生成。")
                if record["stage"] == "avatar":
                    selected_audio = next((r for r in self.records(user, jid) if r["stage"] == "audio" and r.get("confirmed_at") and r["_script"] == job["own_script"]), None)
                    if not selected_audio or selected_audio["status"] != "succeeded" or record.get("source_audio_request_id") != selected_audio["request_id"]:
                        raise self.error(409, "narration_changed", "配音已变化，请为当前声音重新生成数字人视频。")
                from .cloud_media import _points
                if _points(body.accepted_points) != _points(record["quote"]["points"]):
                    raise self.error(409, "points_changed", "预计积分已变化，请重新确认本次生成。")
                # Commit consent before creating the shared intent. A process
                # exit between these writes recovers this exact confirmed key;
                # never hold a SQLite write transaction across cloud writes.
                record.update(confirmed_at=now(), started_at=now(), accepted_points=body.accepted_points, status="submitting", error=None)
                self._save(user, record)
                if record["stage"] == "audio" and job.get("presenter_narration_request_id"):
                    self.app.state.remix.update(user, jid, presenter_narration_stale=True)
            elif not recover and (body.quote_id != record["quote_id"] or body.accepted_points != record["accepted_points"]):
                raise self.error(409, "idempotency_conflict", "原任务已确认，请继续查看原任务进度。")
            try:
                if not self.workbench.cloud.request_state(user, record["request_id"]):
                    self.workbench.cloud.reserve_submission_intent(user, record["quote_id"], record["accepted_points"], record["request_id"])
                if record.get("cloud_job_id"):
                    cloud_job = self.workbench.get_job(user, record["cloud_job_id"], archive=False)
                elif recover and self.workbench.cloud.request_state(user, record["request_id"]).get("submission_started", True):
                    cloud_job = self.workbench.recover_submission(user, record["request_id"])
                else:
                    cloud_job = self.workbench.submit(user, record["quote_id"], record["accepted_points"], record["request_id"])
                self._apply(user, record, cloud_job)
            except CloudMediaError as exc:
                state = self.workbench.cloud.request_state(user, record["request_id"])
                rejected = state and state.get("status") == "rejected"
                record.update(status="failed" if rejected else "unknown", error={"code": exc.code, "message": exc.message})
                self._save(user, record)
                raise
            return {**self.narration(user, jid), "request_id": body.request_id, "cloud_job": cloud_job}

    def _apply(self, user, record, remote):
        record.update(cloud_job_id=remote["id"], status=remote["status"], cloud_job=remote, error=remote.get("error"))
        record["archived"] = remote.get("archive_status") == "ready"
        if remote["status"] == "succeeded" and record["stage"] == "avatar" and not record["archived"]:
            record["status"] = "downloading"
        if remote["status"] in {"succeeded", "failed", "cancelled"} and not record.get("finished_at"):
            record.update(finished_at=now(), elapsed_seconds=elapsed(record["started_at"]))
        self._save(user, record)
        if not self.stop.is_set() and remote["status"] == "succeeded" and record["stage"] == "avatar" and remote.get("archive_status") == "ready":
            job = self.get(user, record["job_id"])
            selected_audio = next((r for r in self.records(user, job["id"]) if r["stage"] == "audio" and r.get("confirmed_at") and r["_script"] == job["own_script"]), None)
            audio_current = selected_audio and selected_audio["request_id"] == record.get("source_audio_request_id")
            if audio_current and job["own_script"] == record["_script"] and not record.get("bound") and job["status"] != "running" and not execution_pending(job):
                try:
                    path = Path(self.workbench.file(user, remote["id"]).path)
                    self.bind(user, job["id"], {"id": remote.get("media_job_id") or remote["id"], "script": record["_script"], "output_path": str(path)})
                    self.app.state.remix.update(user, job["id"], presenter_narration_request_id=record["request_id"], presenter_narration_stale=False)
                    record["bound"] = True
                    self._save(user, record)
                except Exception:
                    record.update(status="downloading", error={"code": "presenter_save_pending", "message": "数字人视频已生成，本机保存尚未完成，请继续查看原任务进度。"})
                    self._save(user, record)
                    raise

    def presenter(self, user, identifier):
        row = self.store.one("SELECT value FROM media_jobs WHERE id=? AND user_id=?", (identifier, user))
        if row:
            item = json.loads(row["value"])
            root = self.app.state.media.root.resolve()
            path = Path(item.get("output_path") or "").resolve()
            if item["status"] == "succeeded" and path == root / identifier / "final.mp4" and path.is_file():
                if not item.get("script") and item.get("cloud_job_id"):
                    # Recover the verified text relation for our new executions
                    # only; do not backfill historical jobs or ask the provider.
                    for record_row in self.store.all("SELECT value FROM remix_narrations WHERE user_id=?", (user,)):
                        record = json.loads(record_row["value"])
                        if record.get("cloud_job_id") == item["cloud_job_id"] and record.get("stage") == "avatar" and record.get("status") == "succeeded":
                            item = {**item, "script": record["_script"]}
                            break
                return item
        row = self.store.one("SELECT value FROM production_jobs WHERE id=? AND user_id=?", (identifier, user))
        if row:
            item = json.loads(row["value"])
            path = Path(item.get("_output_path") or "").resolve()
            root = (self.app.state.settings.data_dir / "production").resolve()
            if item["status"] == "succeeded" and item["kind"] in {"avatar", "edit"} and path.is_relative_to(root / identifier) and path.is_file():
                return {"id": identifier, "script": item.get("inputs", {}).get("text", ""), "output_path": str(path), "title": item.get("inputs", {}).get("title", "数字人视频")}
        raise self.error(400, "invalid_presenter", "请选择已完成且文件可用的数字人视频。")

    def bind(self, user, jid, presenter):
        with self.job_lock(user, jid):
            job = self.get(user, jid)
            if job["status"] == "running" or execution_pending(job):
                raise self.error(409, "workflow_busy", "视频仍在制作，请稍后再选择数字人。")
            if job["own_script"] and presenter["script"] != job["own_script"]:
                raise self.error(409, "presenter_script_mismatch", "数字人的配音与当前口播稿不同，请选择文案一致的视频，或为新稿重新生成。")
            target = self.app.state.remix.root / jid / "presenter.mp4"
            temp = target.with_suffix(".copy.mp4")
            shutil.copyfile(presenter["output_path"], temp)
            info = probe_media(temp, load_config(self.store, user)["ffprobe"])
            if not info["has_video"] or not info["has_audio"]:
                temp.unlink(missing_ok=True)
                raise self.error(400, "invalid_presenter", "请选择有画面和口播声音的数字人视频。")
            temp.replace(target)
            return self.app.state.remix.update(user, jid, presenter_path=str(target), presenter_job_id=presenter["id"],
                presenter_script=presenter["script"], composition=None, composition_run=None,
                status="ready", build_id=None, build_submission_pending=False, hypit_outcome=None, output_path=None)

    def presenters(self, user):
        completed = []
        for table in ("media_jobs", "production_jobs"):
            for row in self.store.all(f"SELECT id FROM {table} WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (user,)):
                try:
                    item = self.presenter(user, row["id"])
                    info = probe_media(item["output_path"], load_config(self.store, user)["ffprobe"])
                    completed.append({"id": item["id"], "name": item.get("title") or "数字人视频", "script": item["script"], "duration": info["duration"]})
                except Exception as exc:
                    # Invalid/missing historical media is simply unavailable for
                    # reuse. This read never queries old provider jobs.
                    if getattr(exc, "status", None) in {401, 403}:
                        raise
        assets = [json.loads(r["value"]) for r in self.store.all("SELECT value FROM media_assets WHERE user_id=?", (user,))]
        safe = lambda a: {k: a[k] for k in ("id", "kind", "name", "version", "duration", "width", "height") if k in a}
        return {"completed": completed, "avatars": [safe(a) for a in assets if a["kind"] in {"avatar", "avatar_image"}],
                "voices": [safe(a) for a in assets if a["kind"] == "voice"]}

    def _spawn(self, fn, *args):
        def work():
            try:
                fn(*args)
            finally:
                with self.lock:
                    self.threads.discard(threading.current_thread())
        thread = threading.Thread(target=work, daemon=True, name="superip-reference-workflow")
        with self.lock:
            self.threads.add(thread)
        thread.start()

    def script(self, user, jid, body):
        if not body.own_script.strip():
            raise self.error(400, "script_required", "请输入口播稿。")
        with self.job_lock(user, jid), self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self.guard(user, jid, body.expected_version)
            if job.get("presenter_job_id") and job.get("presenter_script") != body.own_script.strip():
                raise self.error(409, "presenter_script_mismatch", "请先取消当前数字人关联，再修改口播稿。")
            previous = {k: job.get(k) for k in ("version", "analysis", "own_script", "segments", "svml", "svs_files", "updated_at")}
            if job.get("svml"):
                db.execute("INSERT OR IGNORE INTO remix_plan_versions VALUES(?,?,?,?)", (user, jid, job["version"], encoded(previous)))
            archive_execution(job)
            job.update(own_script=body.own_script.strip(), composition=None, composition_run=None, version=job["version"]+1,
                       status="ready", stage="口播稿已保存", execution_id=None, started_at=None, finished_at=None, elapsed_seconds=None,
                       build_id=None, build_submission_pending=False, hypit_outcome=None, error=None, output_path=None, updated_at=now())
            db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?", (encoded(job), jid, user))
        return {"job": public(job)}

    def analyze(self, user, jid, body):
        with self.job_lock(user, jid), self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self.get(user, jid)
            old = job.get("analysis_run") or {}
            if body.request_id and old.get("request_id") == body.request_id:
                return {"job": public(job), "analysis_job_id": old["id"]}
            self.guard(user, jid, body.expected_version)
            config = self.app.state.local_agent_config(user)
            from .local_agent import cli_command
            try:
                cli_command(config.provider, config.executable)
                self.app.state.codebuddy_installer.reserve_agent(self.app.state.local_agent_busy, task_key(user, "remix_analysis", jid), "codebuddy")
            except (ValueError, RuntimeError) as exc:
                raise self.error(409, "codebuddy_unavailable", "AI 工具暂不可用，请先检查 CodeBuddy 安装、登录或正在运行的任务。") from exc
            from .ai_policies import capture
            run = {"_ai_policy_snapshot": capture(), "id": str(uuid.uuid4()), "request_id": body.request_id, "status": "running", "started_at": now(), "error": None}
            stamp = self.app.state.local_agent_session_stamp()
            value = self.app.state.remix.update(user, jid, analysis_run=run, stage="正在分析参考画面并改写口播稿")
        self._spawn(self._analyze, user, jid, job, run, config, stamp)
        return {"job": public(value), "analysis_job_id": run["id"]}

    @policy_job_scope(4)
    def _analyze(self, user, jid, source, run, config, stamp):
        from .remix_analysis import analyze_reference
        try:
            result, model = analyze_reference(source, config, self.app.state.remix.root / jid, self.stop,
                lambda: stamp == self.app.state.local_agent_session_stamp())
            with self.job_lock(user, jid), self.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                job = self.get(user, jid)
                if job["analysis_run"]["id"] != run["id"] or self.stop.is_set() or stamp != self.app.state.local_agent_session_stamp():
                    raise MediaFailure("interrupted", "分析已停止，原方案会保留。")
                if job.get("svml"):
                    previous = {k: job.get(k) for k in ("version", "analysis", "own_script", "segments", "svml", "svs_files", "updated_at")}
                    db.execute("INSERT OR IGNORE INTO remix_plan_versions VALUES(?,?,?,?)", (user, jid, job["version"], encoded(previous)))
                svml, svs = local_plan("presenter.mp4" if source.get("presenter_job_id") else "reference.mp4",
                                       source["reference"]["duration"], result["own_script"].split("\n")[0])
                run.update(status="succeeded", finished_at=now(), elapsed_seconds=elapsed(run["started_at"]), model=model)
                self.app.state.remix.update(user, jid, **result, svml=svml, svs_files=svs, analysis_run=run,
                    composition=None, composition_run=None, generation_batch_id=None, status="ready", stage="改编方案已保存，请检查口播稿和镜头", build_id=None,
                    build_submission_pending=False, hypit_outcome=None, output_path=None, error=None)
        except Exception as exc:
            run.update(status="interrupted" if self.stop.is_set() else "failed", finished_at=now(), elapsed_seconds=elapsed(run["started_at"]),
                       error={"code": getattr(exc, "code", "analysis_failed"), "message": getattr(exc, "message", "参考分析未完成，请检查 AI 工具登录和模型设置，原方案已保留。")})
            self.app.state.remix.update(user, jid, analysis_run=run)
        finally:
            self.app.state.codebuddy_installer.release_agent(self.app.state.local_agent_busy, task_key(user, "remix_analysis", jid))

    def compose(self, user, jid, body):
        from . import hypit_retirement as retirement
        if retirement.read_only(self.get(user, jid)):
            raise self.error(409, retirement.CODE, retirement.MESSAGE)
        # Verify the actual local runtime before preparing potentially large files.
        from .hypit_runtime import validate_runtime
        validate_runtime(self.app.state.remix.config(user))
        with self.job_lock(user, jid), self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self.guard(user, jid, body.expected_version)
            if body.include_presenter and not job.get("presenter_job_id"):
                raise self.error(400, "presenter_required", "请先选择或生成数字人口播视频。")
            if body.include_presenter and job.get("presenter_narration_stale"):
                raise self.error(409, "narration_changed", "声音已更换，请先生成匹配的数字人视频，或重新选择已有成片。")
            clips = self.app.state.remix_generation.completed_assets(user, jid, body.batch_id) if body.batch_id else []
            if not clips and not body.include_presenter:
                raise self.error(400, "clips_required", "请先生成镜头或选择数字人视频。")
            run = {"id": str(uuid.uuid4()), "status": "running", "started_at": now(), "batch_id": body.batch_id, "error": None}
            value = self.app.state.remix.update(user, jid, composition_run=run, status="running", stage="正在整理镜头和声音", progress=1, error=None)
        self._spawn(self._compose, user, jid, clips, body.include_presenter, run)
        return {"job": public(value)}

    def _compose(self, user, jid, clips, use_presenter, run):
        try:
            job = self.get(user, jid)
            info = compose_clips(self.app.state.remix.root / jid, clips, job.get("presenter_path") if use_presenter else None,
                load_config(self.store, user), self.stop, lambda: (self.get(user, jid).get("composition_run") or {}).get("id") == run["id"])
            svml, svs = local_plan("composition-source.mp4", info["duration"], job["own_script"].split("\n")[0], width=info["width"], height=info["height"])
            with self.job_lock(user, jid), self.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                current = self.get(user, jid)
                if current.get("composition_run", {}).get("id") != run["id"] or self.stop.is_set():
                    raise MediaFailure("interrupted", "视频合成已停止，已生成的素材会保留。")
                previous = {k: current.get(k) for k in ("version", "analysis", "own_script", "segments", "svml", "svs_files", "updated_at")}
                if previous.get("svml"):
                    db.execute("INSERT OR IGNORE INTO remix_plan_versions VALUES(?,?,?,?)", (user, jid, current["version"], encoded(previous)))
                run.update(status="succeeded", finished_at=now(), elapsed_seconds=elapsed(run["started_at"]))
                composition = {**info, "script": job["own_script"], "presenter_job_id": job.get("presenter_job_id"), "batch_id": run["batch_id"]}
                archive_execution(current)
                current.update(svml=svml, svs_files=svs, composition=composition, composition_run=run, version=current["version"]+1,
                    status="ready", build_id=None, build_submission_pending=False, hypit_outcome=None, error=None, output_path=None,
                    execution_id=None, started_at=None, finished_at=None, elapsed_seconds=None, updated_at=now())
                db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?", (encoded(current), jid, user))
            self.app.state.remix_render(user, jid, current["version"])
        except Exception as exc:
            run.update(status="interrupted" if self.stop.is_set() else "failed", finished_at=now(), elapsed_seconds=elapsed(run["started_at"]),
                       error={"code": getattr(exc, "code", "composition_failed"), "message": getattr(exc, "message", "视频合成未完成，已生成的镜头和数字人视频会保留。")})
            self.app.state.remix.update(user, jid, composition_run=run, status="interrupted" if self.stop.is_set() else "failed", error=run["error"])

    def start(self):
        self.stop.clear()
        for row in self.store.all("SELECT id,user_id,value FROM remix_jobs"):
            job = json.loads(row["value"])
            changed = {}
            for key in ("analysis_run", "composition_run"):
                run = job.get(key)
                if run and run.get("status") == "running":
                    changed[key] = {**run, "status": "interrupted", "error": {"code": "interrupted", "message": "工作台已重启，请重试此步骤，已保存的内容会保留。"}}
            if changed:
                if "composition_run" in changed and job["status"] == "running" and not execution_pending(job):
                    changed.update(status="interrupted", stage="镜头整理已中断，请重试合成")
                self.app.state.remix.update(row["user_id"], row["id"], **changed)
        self._spawn(self._monitor)

    def _monitor(self):
        while not self.stop.wait(2):
            session = self.store.get_session()
            user = str((session or {}).get("user", {}).get("id", ""))
            if not user:
                continue
            rows = self.store.all("SELECT value FROM remix_narrations WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (user,))
            for row in rows:
                if self.stop.is_set():
                    return
                current_session = self.store.get_session()
                if str((current_session or {}).get("user", {}).get("id", "")) != user:
                    break
                record = json.loads(row["value"])
                if self._needs_poll(user, record):
                    try:
                        with self.job_lock(user, record["job_id"]):
                            if self.stop.is_set() or str((self.store.get_session() or {}).get("user", {}).get("id", "")) != user:
                                break
                            record = self._record(user, record["job_id"], record["request_id"])
                            if not self._needs_poll(user, record):
                                continue
                            self._apply(user, record, self.workbench.get_job(user, record["cloud_job_id"]))
                    except Exception:
                        # Read/download failure never converts a paid submission
                        # into a new request. An explicit recover retains its key.
                        continue

    def _needs_poll(self, user, record):
        if not record.get("cloud_job_id") or record["status"] in {"failed", "cancelled"}:
            return False
        if record["status"] != "succeeded" or not record.get("archived"):
            return True
        billing = ((record.get("cloud_job") or {}).get("result") or {}).get("billing") or {}
        if billing.get("status") in {"awaiting_cost", "awaiting_funds"}:
            return True
        if record["stage"] == "avatar" and not record.get("bound"):
            job = self.get(user, record["job_id"])
            selected = next((r for r in self.records(user, job["id"]) if r["stage"] == "audio" and r.get("confirmed_at") and r["_script"] == job["own_script"]), None)
            return bool(selected and selected["request_id"] == record.get("source_audio_request_id"))
        return False

    def shutdown(self):
        self.stop.set()
        with self.lock:
            threads = list(self.threads)
        for thread in threads:
            thread.join(15)
        return not any(thread.is_alive() for thread in threads)


def create_remix_workflow_router(app, authenticated, error):
    router = APIRouter(prefix="/api/remix", tags=["reference-workflow"])
    service = app.state.remix_workflow = RemixWorkflow(app, error)

    def execute(fn):
        try:
            return fn()
        except (CloudMediaError, MediaFailure) as exc:
            raise error(getattr(exc, "status", 400), exc.code, exc.message) from None

    @router.get("/presenters")
    def presenters(auth=Depends(authenticated)):
        return execute(lambda: service.presenters(str(auth["user"]["id"])))

    @router.post("/jobs/{jid}/analyze")
    def analyze(jid: str, body: AnalysisStart, auth=Depends(authenticated)):
        return execute(lambda: service.analyze(str(auth["user"]["id"]), jid, body))

    @router.put("/jobs/{jid}/script")
    def script(jid: str, body: ScriptInput, auth=Depends(authenticated)):
        return execute(lambda: service.script(str(auth["user"]["id"]), jid, body))

    @router.get("/jobs/{jid}/narration")
    def narration(jid: str, auth=Depends(authenticated)):
        return execute(lambda: service.narration(str(auth["user"]["id"]), jid))

    @router.post("/jobs/{jid}/narration/quotes")
    def quote(jid: str, body: NarrationQuote, auth=Depends(authenticated)):
        return execute(lambda: service.quote(str(auth["user"]["id"]), jid, body))

    @router.post("/jobs/{jid}/narration/submit")
    def submit(jid: str, body: NarrationSubmit, auth=Depends(authenticated)):
        return execute(lambda: service.submit(str(auth["user"]["id"]), jid, body))

    @router.post("/jobs/{jid}/narration/recover")
    def recover(jid: str, body: NarrationRecover, auth=Depends(authenticated)):
        return execute(lambda: service.submit(str(auth["user"]["id"]), jid, body, recover=True))

    @router.post("/jobs/{jid}/compose")
    def compose(jid: str, body: ComposeInput, auth=Depends(authenticated)):
        return execute(lambda: service.compose(str(auth["user"]["id"]), jid, body))

    return router
