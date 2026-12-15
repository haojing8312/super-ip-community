"""Quoted cloud synthesis and read-only access to historical local voice results."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from pathlib import Path
import threading
from typing import Literal
from uuid import uuid4
import wave

from fastapi import APIRouter, Depends
from .local_files import file_route

from fastapi.responses import FileResponse
from pydantic import Field, field_validator

from .ip_profile import StrictInput, encoded
from .cloud_media import CloudMediaError, _points
from .media import load_config
from .media_resources import media_execution_slot
from .media_runner import MediaFailure
from .production_audio import supported_capabilities
from .speech_controls import SPEECH_DEFAULTS, speech_profile, speech_values, validate_speech_controls


ACTIVE = {"queued", "running"}
EMOTIONS = {"neutral": "neutral", "normal": "neutral", "happy": "开心",
            "angry": "生气", "sad": "悲伤"}


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class SynthesisInput(StrictInput):
    request_id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=128)
    voice_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=12000)
    speed: float = Field(default=1, ge=0.5, le=2, strict=False)
    emotion: str = Field(default="neutral", max_length=24)
    model_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,100}$")
    pitch: float = Field(default=0, ge=-24, le=24, allow_inf_nan=False, strict=True)
    volume: float = Field(default=1, ge=0, le=10, allow_inf_nan=False, strict=True)
    emotion_audio_asset_id: str | None = Field(default=None, min_length=1, max_length=256)
    emotion_prompt: str | None = Field(default=None, min_length=1, max_length=2000)
    emotion_strength: float | None = Field(default=None, ge=0, le=10, allow_inf_nan=False, strict=True)
    dialect: str | None = Field(default=None, min_length=1, max_length=100)
    model_parameters: dict = Field(default_factory=dict)
    execution: Literal["local", "cloud"] | None = None
    quote_id: str | None = Field(default=None, min_length=1, max_length=256)
    accepted_points: int | float | str | None = None

    @field_validator("request_id", "quote_id")
    @classmethod
    def nonblank_identifier(cls, value):
        if value is not None and not value.strip():
            raise ValueError("identifier cannot be blank")
        return value

    @field_validator("accepted_points", mode="before")
    @classmethod
    def valid_points(cls, value):
        if value is not None:
            try:
                _points(value)
            except CloudMediaError:
                raise ValueError("points must be a nonnegative finite decimal") from None
        return value

    @field_validator("speed", mode="before")
    @classmethod
    def numeric_speed(cls, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("speed must be numeric")
        return value


def public_job(job: dict) -> dict:
    result = {key: job[key] for key in
              ("id", "business_number", "status", "stage", "progress", "error", "created_at", "updated_at", "output")
              if key in job}
    for key in ("request_id", "execution", "cloud_job_id", "remote_job_id", "points"):
        if key in job:
            result[key] = job[key]
    # Only the frozen model identity crosses this boundary, never runner inputs.
    inputs = job.get("_runner_inputs")
    model_code = inputs.get("model_code") if isinstance(inputs, dict) else None
    if isinstance(model_code, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,63}", model_code):
        result["model_code"] = model_code
    result["file_url"] = (f"/api/management/voice-synthesis/{job['id']}/file"
                          if job["status"] == "succeeded" else None)
    if job.get("execution") != "cloud":
        result.update(read_only=True, execution_supported=False)
        if job.get("status") in ACTIVE:
            result.update(original_status=job["status"], status="interrupted",
                          stage="本机配音已停止支持，原任务记录已保留")
    return result


class VoiceSynthesisManager:
    def __init__(self, app, error):
        self.app, self.error = app, error
        self.root = (app.state.settings.data_dir / "voice-synthesis").resolve()
        self.pool: ThreadPoolExecutor | None = None
        self.cloud_pool: ThreadPoolExecutor | None = None
        self.stops: dict[str, threading.Event] = {}
        self.submission_lock = threading.Lock()
        self.closing = False

    def recover(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with self.app.state.store.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS voice_synthesis_jobs (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    value TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS voice_synthesis_jobs_user ON voice_synthesis_jobs(user_id)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS voice_synthesis_requests (
                    user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                    payload TEXT NOT NULL, job_id TEXT NOT NULL,
                    PRIMARY KEY(user_id,request_id)
                )
            """)
            for row in db.execute("SELECT value FROM voice_synthesis_jobs WHERE status IN ('queued','running')").fetchall():
                job = json.loads(row["value"])
                if job.get("execution") == "cloud":
                    job.update(status="queued", stage="等待登录后恢复云端配音",
                               error={"code": "cloud_pending", "message": "云端任务已保留，登录后继续查询"})
                else:
                    continue  # Retired local records are immutable; public views explain retirement.
                self._save(db, job)
        self.closing = False
        self.cloud_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="superip-cloud-voice")

    def shutdown(self):
        self.closing = True
        with self.app.state.store.transaction() as db:
            for row in db.execute("SELECT value FROM voice_synthesis_jobs WHERE status IN ('queued','running')").fetchall():
                job = json.loads(row["value"])
                if job.get("execution") == "cloud":
                    job.update(status="queued", stage="等待恢复云端配音",
                               error={"code": "cloud_pending", "message": "云端任务已保留，下次登录后继续查询"})
                else:
                    continue
                self._save(db, job)
        for stop in list(self.stops.values()):
            stop.set()
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)
        if self.cloud_pool:
            self.cloud_pool.shutdown(wait=True, cancel_futures=True)
        self.stops.clear()

    @staticmethod
    def _save(db, job):
        job["updated_at"] = timestamp()
        db.execute("UPDATE voice_synthesis_jobs SET status=?,value=? WHERE id=?",
                   (job["status"], encoded(job), job["id"]))

    def read(self, identifier: str, user: str) -> dict:
        row = self.app.state.store.one(
            "SELECT value FROM voice_synthesis_jobs WHERE id=? AND user_id=?", (identifier, user))
        if not row:
            raise self.error(404, "not_found", "配音任务不存在")
        return json.loads(row["value"])

    def update(self, identifier: str, **changes):
        with self.app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM voice_synthesis_jobs WHERE id=?", (identifier,)).fetchone()
            if not row:
                return
            job = json.loads(row["value"])
            if job["status"] not in ACTIVE:
                return
            job.update(changes)
            self._save(db, job)

    def submit(self, job: dict, config: dict):
        if job.get("execution") != "cloud":
            raise self.error(410, "local_speech_retired", "本机配音已停止支持；历史音频仍可使用。")
        pool = self.cloud_pool
        with self.submission_lock:
            if pool is None or self.closing:
                raise self.error(503, "service_unavailable", "配音服务尚未启动")
            if job["id"] in self.stops:
                return
            stop = threading.Event()
            self.stops[job["id"]] = stop
        try:
            pool.submit(self.execute, job, config, stop)
        except RuntimeError as exc:
            with self.submission_lock:
                self.stops.pop(job["id"], None)
            cloud = job.get("execution") == "cloud"
            self.update(job["id"], status="queued" if cloud else "failed", stage="等待恢复云端配音" if cloud else "提交失败",
                        error={"code": "cloud_pending" if cloud else "start_failed", "message": "无法启动配音任务"})
            raise self.error(503, "start_failed", "无法启动配音任务") from exc

    def resume_cloud(self, user: str, identifier: str | None = None):
        if self.closing or self.cloud_pool is None:
            return
        rows = self.app.state.store.all(
            "SELECT value FROM voice_synthesis_jobs WHERE user_id=? AND status='queued'", (user,))
        for row in rows:
            job = json.loads(row["value"])
            if job.get("execution") == "cloud" and (identifier is None or identifier == job["id"]):
                self.submit(job, {})

    def execute(self, job: dict, config: dict, stop: threading.Event):
        identifier, user = job["id"], job["user_id"]
        directory = self.root / identifier
        cloud = job.get("execution") == "cloud"
        try:
            if stop.is_set():
                return
            current = self.read(identifier, user)
            if current["status"] != "queued":
                return
            try:
                request_state = self.app.state.cloud_media.request_state(user, identifier) if cloud else None
            except CloudMediaError as exc:
                raise MediaFailure("cloud_pending", exc.message) from None
            recovering = cloud and (job.get("cloud_job_id") or job.get("remote_job_id") or
                                    (request_state and request_state["status"] != "rejected"))
            if recovering:
                # Accepted cloud input is already frozen in the Admin quote.
                # Recover its result even if the original local sample changed.
                voice = (job.get("_runner_inputs") or {}).get("voice")
            else:
                with self.app.state.store.transaction() as db:
                    row = db.execute("SELECT value FROM media_assets WHERE id=? AND user_id=?",
                                     (job["voice_id"], user)).fetchone()
                    voice = json.loads(row["value"]) if row else None
                if not voice or voice.get("kind") != "voice":
                    raise MediaFailure("voice_missing", "声音样本已移除，请重新选择")
                snapshot = job["voice_snapshot"]
                if any(voice.get(key) != snapshot.get(key) for key in
                       ("id", "version", "path", "sha256", "size", "mtime_ns")):
                    raise MediaFailure("asset_changed", "声音样本已变化，请重新创建配音任务")
            directory.mkdir(parents=True, exist_ok=cloud)
            self.update(identifier, status="running", stage="准备云端配音" if cloud else "准备本机配音",
                        progress=1, error=None)

            def progress(message: str, percent: int):
                remote = {key: job[key] for key in ("cloud_job_id", "remote_job_id") if job.get(key)}
                self.update(identifier, stage=message, progress=min(99, max(0, int(percent))), **remote)

            if cloud:
                result = self.app.state.cloud_workbench.render_production(user, job, directory, stop, progress)
            else:
                raise MediaFailure("local_speech_retired", "本机配音已停止支持；历史音频仍可使用。")
            if stop.is_set():
                raise MediaFailure("cancelled", "配音任务已取消")
            source = Path(result.get("path") or "").resolve()
            extension = source.suffix.lower()
            allowed = {".wav", ".mp3", ".m4a", ".flac", ".ogg"} if cloud else {".wav"}
            if extension not in allowed or not source.is_file() or not source.is_relative_to(directory.resolve()):
                raise MediaFailure("invalid_output", "配音文件未能保存到本机，请检查工作目录后重试")
            final = directory / ("voice" + extension)
            if source != final:
                source.replace(final)
            if cloud:
                # CloudWorkbench already probed the decoded audio and verified
                # the supplier checksum; retain its original encoded format.
                duration = float(result.get("duration") or 0)
                if not math.isfinite(duration) or duration <= 0:
                    raise MediaFailure("invalid_output", "配音时长无效")
            else:
                with wave.open(str(final), "rb") as reader:
                    frames, rate, channels = reader.getnframes(), reader.getframerate(), reader.getnchannels()
                    if frames <= 0 or rate <= 0 or channels <= 0:
                        raise MediaFailure("invalid_output", "配音 WAV 内容无效")
                    duration = frames / rate
            hasher = hashlib.sha256()
            with final.open("rb") as reader:
                while chunk := reader.read(1024 * 1024):
                    if stop.is_set():
                        raise MediaFailure("cancelled", "配音任务已取消")
                    hasher.update(chunk)
            digest = hasher.hexdigest()
            if result.get("sha256") and digest != result["sha256"]:
                raise MediaFailure("invalid_output", "配音文件校验未通过")
            output = {"duration": duration, "size": final.stat().st_size, "sha256": digest,
                      "format": extension[1:], "engine": result.get("engine", "indextts2-cli")}
            if cloud:
                output.update(execution="cloud", points=result.get("points", job["accepted_points"]))
                for key in ("cloud_job_id", "remote_job_id"):
                    if result.get(key) or job.get(key):
                        output[key] = result.get(key) or job[key]
            with self.app.state.store.transaction() as db:
                row = db.execute("SELECT value FROM voice_synthesis_jobs WHERE id=? AND user_id=?",
                                 (identifier, user)).fetchone()
                current = json.loads(row["value"]) if row else None
                if not current or current["status"] not in ACTIVE or stop.is_set():
                    return
                current.update(status="succeeded", stage="已完成", progress=100,
                               error=None, output=output, output_path=str(final))
                if cloud:
                    current.update({key: output[key] for key in ("points", "cloud_job_id", "remote_job_id") if key in output})
                self._save(db, current)
        except MediaFailure as exc:
            remote = {key: job[key] for key in ("cloud_job_id", "remote_job_id") if job.get(key)}
            pending = cloud and (stop.is_set() or exc.code in {"cloud_pending", "cloud_archive_failed", "reconciliation_required"})
            status = "queued" if pending else "cancelled" if exc.code == "cancelled" or stop.is_set() else "failed"
            self.update(identifier, status=status,
                        stage="等待恢复云端配音" if pending else "已取消" if status == "cancelled" else "配音失败",
                        error={"code": "cloud_pending" if pending else exc.code, "message": exc.message}, **remote)
        except Exception as exc:
            remote = {key: job[key] for key in ("cloud_job_id", "remote_job_id") if job.get(key)}
            self.update(identifier, status="queued" if cloud else "failed", stage="等待恢复云端配音" if cloud else "配音失败",
                        error={"code": "synthesis_failed",
                               "message": "云端任务已保留，请稍后继续查询" if cloud else f"配音未完成（{type(exc).__name__}），请检查任务日志或本机设置"}, **remote)
        finally:
            with self.submission_lock:
                self.stops.pop(identifier, None)


def create_voice_management_router(app, authenticated, error):
    router = APIRouter(prefix="/api/management/voice-synthesis")
    manager = VoiceSynthesisManager(app, error)
    app.state.voice_synthesis = manager

    def user(auth) -> str:
        return str(auth["user"]["id"])

    @router.get("/capabilities")
    def capabilities(auth=Depends(authenticated)):
        result = supported_capabilities(load_config(app.state.store, user(auth)))
        result["available"] = result["configured"]
        result["emotions"] = ["neutral", "normal", "happy", "angry", "sad"] if result["emotion"]["supported"] else ["neutral"]
        result["reference_audio"] = {"supported": False}
        result["speech"] = speech_profile("local", result)
        return result

    @router.get("")
    def list_jobs(auth=Depends(authenticated)):
        manager.resume_cloud(user(auth))
        rows = app.state.store.all(
            "SELECT value FROM voice_synthesis_jobs WHERE user_id=? ORDER BY rowid DESC LIMIT 100",
            (user(auth),))
        return {"items": [public_job(json.loads(row["value"])) for row in rows]}

    @router.post("")
    def create(body: SynthesisInput, auth=Depends(authenticated)):
        uid = user(auth)
        if not body.text.strip() or not body.voice_id.strip():
            raise error(400, "invalid_input", "请选择声音并输入配音文本")
        if not math.isfinite(body.speed) or not 0.5 <= body.speed <= 2:
            raise error(400, "invalid_speed", "语速必须在 0.5 到 2 之间")
        fields = {**body.model_dump(exclude={"request_id"}), "text": body.text.strip()}
        for key, default in SPEECH_DEFAULTS.items():
            if key not in {"speed", "emotion"} and (fields.get(key) == default or fields.get(key) is None):
                fields.pop(key, None)
        payload = encoded(fields)

        def matches_original(saved_payload):
            if saved_payload == payload:
                return True
            # Before the shared setting, an omitted mode was serialized as local.
            if "execution" in body.model_fields_set:
                return False
            original, requested = json.loads(saved_payload), json.loads(payload)
            if original.get("execution") not in {"local", "cloud"}:
                return False
            requested["execution"] = original["execution"]
            return encoded(requested) == saved_payload

        existing = app.state.store.one(
            "SELECT payload,job_id FROM voice_synthesis_requests WHERE user_id=? AND request_id=?",
            (uid, body.request_id))
        if existing:
            if not matches_original(existing["payload"]):
                raise error(409, "idempotency_conflict", "该请求编号已用于不同的配音输入")
            job = manager.read(existing["job_id"], uid)
            manager.resume_cloud(uid, job["id"])
            return {"job": public_job(job)}
        saved_config = load_config(app.state.store, uid)
        execution = body.execution or "cloud"
        cloud = execution == "cloud"
        config = {} if cloud else saved_config
        if cloud:
            if body.model_code in {None, "provider-default"} and (body.speed != 1 or body.emotion not in {"neutral", "normal"}):
                raise error(400, "cloud_options_unsupported", "当前云端声音使用标准语速和自然情绪，请切换声音模型")
            if not body.quote_id or body.accepted_points is None:
                raise error(400, "quote_required", "请先获取并确认本次云端配音的积分报价")
            if getattr(app.state, "cloud_workbench", None) is None:
                raise error(503, "cloud_unavailable", "云端配音服务尚未就绪，请稍后重试")
        else:
            raise error(410, "local_speech_retired", "本机配音已停止支持；历史音频仍可使用。请新建云端配音并确认费用。")
        try:
            profile = app.state.cloud_workbench.resolve_speech_model(uid, body.model_code)
            values = speech_values(body.model_dump())
            validate_speech_controls(profile, text=body.text, **{key: value for key, value in values.items() if key != "model_code"})
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from None
        row = app.state.store.one("SELECT value FROM media_assets WHERE id=? AND user_id=?",
                                  (body.voice_id, uid))
        voice = json.loads(row["value"]) if row else None
        if not voice or voice.get("kind") != "voice":
            raise error(404, "voice_missing", "声音样本不存在，请刷新声音库")
        snapshot = {key: voice.get(key) for key in ("id", "version", "path", "sha256", "size", "mtime_ns")}
        identifier = str(uuid4())
        job = {"id": identifier, "user_id": uid, "request_id": body.request_id,
               "execution": execution, "status": "queued",
               "stage": "等待云端配音" if cloud else "等待本机配音", "progress": 0, "error": None,
               "voice_id": body.voice_id, "voice_snapshot": snapshot,
               "text": body.text.strip(), "speed": body.speed, "emotion": body.emotion,
               "output": None, "output_path": None,
               "created_at": timestamp(), "updated_at": timestamp()}
        if cloud:
            try:
                cloud_voice = app.state.cloud_workbench._snapshot(voice)
                job.update(kind="narration", quote_id=body.quote_id, accepted_points=body.accepted_points,
                           points=body.accepted_points, _runner_inputs={"text": job["text"], "voice": cloud_voice,
                                                                     **values})
                if body.emotion_audio_asset_id:
                    job["_runner_inputs"]["emotion_audio"] = app.state.cloud_workbench._snapshot(
                        app.state.cloud_workbench._asset(uid, body.emotion_audio_asset_id, {"voice", "reference_audio"}))
                app.state.cloud_workbench.validate_production_quote(uid, job)
            except CloudMediaError as exc:
                raise error(exc.status, exc.code, exc.message) from None
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT payload,job_id FROM voice_synthesis_requests WHERE user_id=? AND request_id=?",
                (uid, body.request_id)).fetchone()
            if existing:
                if not matches_original(existing["payload"]):
                    raise error(409, "idempotency_conflict", "该请求编号已用于不同的配音输入")
                return {"job": public_job(manager.read(existing["job_id"], uid))}
            row = db.execute("SELECT value FROM media_assets WHERE id=? AND user_id=?",
                             (body.voice_id, uid)).fetchone()
            fresh = json.loads(row["value"]) if row else None
            if not fresh or fresh.get("kind") != "voice" or any(fresh.get(key) != snapshot.get(key) for key in snapshot):
                raise error(409, "asset_changed", "声音样本已变化，请重新选择并确认报价")
            from .business_number_store import assign_number
            assign_number(db, "voice_synthesis_jobs", uid, job)
            db.execute("INSERT INTO voice_synthesis_jobs VALUES(?,?,?,?)",
                       (identifier, uid, job["status"], encoded(job)))
            db.execute("INSERT INTO voice_synthesis_requests VALUES(?,?,?,?)",
                       (uid, body.request_id, payload, identifier))
        manager.submit(job, config)
        return {"job": public_job(job)}

    @router.get("/{identifier}")
    def get_job(identifier: str, auth=Depends(authenticated)):
        job = manager.read(identifier, user(auth))
        manager.resume_cloud(user(auth), identifier)
        return {"job": public_job(job)}

    @router.post("/{identifier}/cancel")
    def cancel(identifier: str, auth=Depends(authenticated)):
        uid = user(auth)
        with app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM voice_synthesis_jobs WHERE id=? AND user_id=?",
                             (identifier, uid)).fetchone()
            if not row:
                raise error(404, "not_found", "配音任务不存在")
            job = json.loads(row["value"])
            if job.get("execution") == "cloud":
                raise error(409, "cloud_cancel_unsupported", "云端配音已提交，暂不支持取消；请等待结果")
            raise error(410, "local_speech_retired", "本机配音已停止支持，历史任务记录保持不变。")

    @file_route(router, app, "/{identifier}/file")
    def get_file(identifier: str, auth=Depends(authenticated)):
        job = manager.read(identifier, user(auth))
        if job["status"] != "succeeded":
            raise error(409, "not_ready", "配音音频尚未生成完成")
        extension = (job.get("output") or {}).get("format", "wav")
        if extension not in {"wav", "mp3", "m4a", "flac", "ogg"}:
            raise error(409, "invalid_output", "配音文件格式无效")
        target = (manager.root / identifier / ("voice." + extension)).resolve()
        if not target.is_relative_to((manager.root / identifier).resolve()) or target != Path(job.get("output_path") or "").resolve():
            raise error(409, "invalid_output", "配音文件路径无效")
        if not target.is_file() or target.stat().st_size != (job.get("output") or {}).get("size"):
            raise error(404, "missing_output", "本机配音文件不存在或已变化")
        mime = {"wav": "audio/wav", "mp3": "audio/mpeg", "m4a": "audio/mp4", "flac": "audio/flac", "ogg": "audio/ogg"}[extension]
        return FileResponse(target, media_type=mime, filename="配音-" + identifier[:8] + "." + extension,
                            content_disposition_type="inline")

    return router
