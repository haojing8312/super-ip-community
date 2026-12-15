"""Owned speech extraction; cloud analysis waits for separate fee consent."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
from uuid import uuid4

from pydantic import Field
from .ip_profile import StrictInput, encoded
from .business_number_store import assign_number
from .media import load_config
from .production import _freeze_snapshot, _read
from .video_asr import transcribe, readiness, AsrFailure, validate_transcript, runtime_available


def now():
    return datetime.now(timezone.utc).isoformat()


class SpeechStart(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1)


class PreparationSpeech:
    def __init__(self, app, backend, error):
        self.app, self.backend, self.error = app, backend, error
        self.events, self.futures, self.lock, self.initialized = {}, {}, threading.RLock(), False

    def initialize(self):
        with self.lock:
            if self.initialized:
                return
            with self.app.state.store.transaction() as db:
                db.execute("CREATE TABLE IF NOT EXISTS preparation_speech_jobs(id TEXT PRIMARY KEY,user_id TEXT,project_id TEXT,request_id TEXT,value TEXT,UNIQUE(user_id,request_id))")
                db.execute("CREATE INDEX IF NOT EXISTS preparation_speech_project ON preparation_speech_jobs(user_id,project_id)")
                db.execute("CREATE TABLE IF NOT EXISTS preparation_speech_cache(user_id TEXT,sha TEXT,config_key TEXT,value TEXT,PRIMARY KEY(user_id,sha,config_key))")
                for row in db.execute("SELECT id,value FROM preparation_speech_jobs WHERE json_extract(value,'$.status') IN ('queued','running')"):
                    value = json.loads(row["value"])
                    value.update(status="interrupted", stage="识别已中断，可继续识别", finished_at=now())
                    db.execute("UPDATE preparation_speech_jobs SET value=? WHERE id=?", (encoded(value), row["id"]))
                for table, column, index in [("content_prepare_runs", "source_sha256", "preparation_speech_legacy_sha"), ("video_sources", "sha256", "preparation_speech_video_sha")]:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                        db.execute(f"CREATE INDEX IF NOT EXISTS {index} ON {table}(user_id,json_extract(value,'$.{column}'))")
            self.initialized = True

    def config_key(self, config):
        if config.get("_speech_context"):
            return hashlib.sha256(encoded({"backend": "volcengine_cloud", "operation": "transcribe",
                                           "contract": "cloud-speech-v1"}).encode()).hexdigest()
        model = Path(config.get("asr_model_dir") or "")
        weight = model / "model.bin"
        stat = weight.stat() if weight.is_file() else None
        return hashlib.sha256(encoded({"python": config.get("asr_python"), "model": str(model),
            "weight": [stat.st_size, stat.st_mtime_ns] if stat else None,
            "device": "cpu", "compute": "int8", "beam": 5, "language": "zh", "vad": True}).encode()).hexdigest()

    def check_video(self, video, stop):
        stat = Path(video["path"]).stat()
        if video.get("size") != stat.st_size or video.get("mtime_ns") != stat.st_mtime_ns:
            raise self.error(409, "source_changed", "视频文件已变化，请重新打开当前视频")
        if not video.get("sha256"):
            _freeze_snapshot(video, stop)

    @staticmethod
    def public(value):
        result = {key: val for key, val in value.items() if not key.startswith("_")}
        if result.get("result"):
            result["result"] = {key: val for key, val in result["result"].items() if key != "segments"}
        if result.get("partial_result"):
            text = result["partial_result"].get("text", "")
            result["partial_result"] = {"text": text[:12000], "truncated": len(text) > 12000}
        return result

    def read(self, user, project):
        self.initialize()
        with self.app.state.store.transaction() as db:
            stale = False
            try:
                source = self.backend.record(db, user, project)
            except Exception as exc:
                if getattr(exc, "status", getattr(exc, "status_code", None)) != 409:
                    raise
                source = _read(db, "publish_preparation_workspaces", project, user, self.error)
                stale = True
            row = db.execute("SELECT value FROM preparation_speech_jobs WHERE user_id=? AND project_id=? ORDER BY rowid DESC LIMIT 1", (user, project)).fetchone()
            job = json.loads(row["value"]) if row else None
            if job and job["source_identity"] != source["source_identity"]:
                job = None
            if job:
                job["stale"] = stale
        # Do not start subprocesses or hash media when polling status.
        config = load_config(self.app.state.store, user)
        available = runtime_available(config)
        return {"job": self.public(job) if job else None, "available": available,
                "message": "" if available else ('云语音暂不可用，可稍后再试或直接填写视频内容')}

    def reuse(self, user, sha, config, key):
        with self.app.state.store.transaction() as db:
            cached = db.execute("SELECT value FROM preparation_speech_cache WHERE user_id=? AND sha=? AND config_key=?", (user, sha, key)).fetchone()
            if not cached and config.get("_speech_context"):
                # Older cloud runs used a local-model-based cache key. Reuse
                # their explicit cloud result without inspecting local models
                # or rewriting the original cache/evidence.
                cached = db.execute("SELECT value FROM preparation_speech_cache WHERE user_id=? AND sha=? "
                                    "AND CASE WHEN json_valid(value) THEN json_extract(value,'$.backend') END='volcengine_cloud' "
                                    "ORDER BY rowid DESC LIMIT 1",
                                    (user, sha)).fetchone()
            transcripts, legacy = [], []
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='video_source_texts'").fetchone():
                transcripts = db.execute("SELECT t.value FROM video_sources s JOIN video_source_texts t ON t.source_id=s.id AND t.user_id=s.user_id WHERE s.user_id=? AND json_extract(s.value,'$.sha256')=? ORDER BY t.rowid DESC LIMIT 20", (user, sha)).fetchall()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='content_prepare_runs'").fetchone():
                legacy = db.execute("SELECT value FROM content_prepare_runs WHERE user_id=? AND json_extract(value,'$.source_sha256')=? ORDER BY rowid DESC LIMIT 20", (user, sha)).fetchall()
        return self._reuse_records(cached, transcripts, legacy, sha, config)

    def _reuse_records(self, cached, transcripts, legacy, sha, config):
        if cached:
            try:
                result = json.loads(cached["value"])
                validate_transcript(result)
                return result
            except (ValueError, KeyError, TypeError, AsrFailure):
                pass
        if config.get("_speech_context"):
            return None
        weight = Path(config.get("asr_model_dir") or "") / "model.bin"
        weight_time = weight.stat().st_mtime_ns if weight.is_file() else None
        for row in transcripts:
            try:
                value = json.loads(row["value"])
                created = datetime.fromisoformat(value.get("created_at", "").replace("Z", "+00:00")).timestamp() * 1_000_000_000
                if (weight_time is not None and created >= weight_time and value.get("backend") == "faster_whisper_local"
                        and value.get("asr_config_key") == self.config_key(config)
                        and value.get("kind") == "transcript" and value.get("model") == Path(config.get("asr_model_dir") or "").name):
                    validate_transcript(value)
                    return {k: value[k] for k in ("text", "segments", "backend", "model") if k in value}
            except (ValueError, KeyError, TypeError, AsrFailure):
                continue
        identity = hashlib.sha256(json.dumps({"source": sha, "python": config.get("asr_python"), "model": config.get("asr_model_dir")}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        center = getattr(self.app.state, "content_center", None)
        allowed = (center.root / "_staging").resolve() if center is not None else (Path(self.app.state.media.root).parent / "content-center" / "_staging").resolve()
        for row in legacy:
            try:
                value = json.loads(row["value"])
                folder = Path(value.get("_directory") or "").resolve()
                target = folder / "speech.json"
                if (not folder.is_relative_to(allowed) or not target.is_file() or target.is_symlink()
                        or target.stat().st_size > 20 * 1024 * 1024 or weight_time is None or target.stat().st_mtime_ns < weight_time):
                    continue
                saved = json.loads(target.read_text(encoding="utf-8"))
                if saved.get("identity") == identity:
                    validate_transcript(saved["result"])
                    return saved["result"]
            except (OSError, ValueError, KeyError, TypeError, AsrFailure):
                continue
        return None

    def start(self, user, project, body):
        self.initialize()
        config = load_config(self.app.state.store, user)
        config.update(asr_python=config.get("asr_python") or os.environ.get("SUPERIP_ASR_PYTHON"), asr_model_dir=config.get("asr_model_dir") or os.environ.get("SUPERIP_ASR_MODEL_DIR"))
        key = self.config_key(config)
        with self.app.state.store.transaction() as db:
            source = self.backend.record(db, user, project)
            prior = db.execute("SELECT value FROM preparation_speech_jobs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if prior:
                value = json.loads(prior["value"])
                if value["project_id"] != project or value["source_identity"] != source["source_identity"] or value["expected_version"] != body.expected_version:
                    raise self.error(409, "request_conflict", "此请求编号已用于另一份视频内容")
                return {"job": self.public(value)}
            if source["version"] != body.expected_version:
                raise self.error(409, "version_conflict", "视频内容已修改，请重新读取后识别")
            active = db.execute("SELECT value FROM preparation_speech_jobs WHERE user_id=? AND project_id=? AND json_extract(value,'$.status') IN ('queued','running') ORDER BY rowid DESC LIMIT 1", (user, project)).fetchone()
            if active:
                return {"job": self.public(json.loads(active["value"]))}
            video = deepcopy(source["video"])
            media_row = db.execute("SELECT value FROM media_jobs WHERE id=? AND user_id=?", (source["media_job_id"], user)).fetchone()
            media = json.loads(media_row["value"]) if media_row else {}
            genuine_text = (source.get("source_text") or "").strip()
            genuine = bool(genuine_text and (source.get("source_kind") == "ai_edit" or
                media.get("origin") != "content_center_import" and genuine_text == (media.get("script") or "").strip()))
        # Freeze once at submission. Status reads use the frozen source identity.
        self.check_video(video, threading.Event())
        sha = video["sha256"]
        result = {"text": genuine_text, "segments": [], "backend": "saved_script"} if genuine else self.reuse(user, sha, config, key)
        if not result:
            ready = readiness(config)
            if not ready["available"]:
                raise self.error(409, "asr_unavailable", ready.get("message") or "语音转写暂不可用，可稍后再试或直接填写视频内容")
        with self.app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            fresh = self.backend.record(db, user, project)
            if fresh["source_identity"] != source["source_identity"] or fresh["version"] != body.expected_version:
                raise self.error(409, "source_changed", "视频或内容已修改，请重新读取后识别")
            prior = db.execute("SELECT value FROM preparation_speech_jobs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if prior:
                replay = json.loads(prior["value"])
                if replay["project_id"] != project or replay["source_identity"] != source["source_identity"] or replay["expected_version"] != body.expected_version:
                    raise self.error(409, "request_conflict", "此请求编号已用于另一份视频内容")
                return {"job": self.public(replay)}
            active = db.execute("SELECT value FROM preparation_speech_jobs WHERE user_id=? AND project_id=? AND json_extract(value,'$.status') IN ('queued','running') LIMIT 1", (user, project)).fetchone()
            if active:
                return {"job": self.public(json.loads(active["value"]))}
            if not result:
                outstanding = db.execute("SELECT COUNT(*) FROM preparation_speech_jobs WHERE json_extract(value,'$.status') IN ('queued','running')").fetchone()[0]
                for table in ("video_transcription_jobs", "ai_edit_transcriptions"):
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                        outstanding += db.execute(f"SELECT COUNT(*) FROM {table} WHERE status IN ('queued','running')").fetchone()[0]
                if outstanding >= getattr(self.app.state.video_downloads, "MAX_OUTSTANDING_ASR", 20):
                    raise self.error(429, "asr_queue_full", "语音识别队列已满，请等待当前任务完成或停止不再需要的识别")
            value = {"id": str(uuid4()), "project_id": project, "request_id": body.request_id,
                "title": source.get("source_title") or "视频内容识别",
                "source_identity": source["source_identity"], "media_job_id": source["media_job_id"], "expected_version": body.expected_version,
                "status": "succeeded" if result else "queued", "stage": "已复用视频原文" if result else "等待识别视频内容",
                "created_at": now(), "result": result, "error": None, "reused": bool(result),
                "progress": {"recognized_seconds": video.get("duration", 0) if result and not genuine else 0, "duration": video.get("duration")},
                "_video": video, "_config": config, "_config_key": key}
            if result:
                value["finished_at"] = now()
            assign_number(db, "preparation_speech_jobs", user, value)
            db.execute("INSERT INTO preparation_speech_jobs VALUES(?,?,?,?,?)", (value["id"], user, project, body.request_id, encoded(value)))
            event = self.events[value["id"]] = threading.Event()
        if not result:
            try:
                self.futures[value["id"]] = self.app.state.video_downloads.asr_pool.submit(self.run, user, value, event)
            except RuntimeError:
                self.update(user, value["id"], status="interrupted", stage="识别暂不可用，请重新识别", finished_at=now())
                self.events.pop(value["id"], None)
                raise self.error(409, "asr_unavailable", "识别暂不可用，请重新识别") from None
        else:
            self.events.pop(value["id"], None)
        return {"job": self.public(value)}

    def update(self, user, identifier, **changes):
        with self.app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM preparation_speech_jobs WHERE id=? AND user_id=?", (identifier, user)).fetchone()
            value = json.loads(row["value"])
            if value["status"] not in {"queued", "running"}:
                return
            value.update(changes, updated_at=now())
            db.execute("UPDATE preparation_speech_jobs SET value=? WHERE id=? AND user_id=?", (encoded(value), identifier, user))

    def cancel(self, user, project, identifier):
        self.initialize()
        with self.app.state.store.transaction() as db:
            _read(db, "publish_preparation_workspaces", project, user, self.error)
            row = db.execute("SELECT value FROM preparation_speech_jobs WHERE id=? AND user_id=? AND project_id=?", (identifier, user, project)).fetchone()
            if not row:
                raise self.error(404, "not_found", "识别任务不存在")
            value = json.loads(row["value"])
            if value["status"] in {"queued", "running"}:
                event = self.events.get(identifier)
                if event:
                    event.set()
                self.update(user, identifier, status="cancelled", stage="识别已停止，已识别内容已保留", finished_at=now())
        return self.read(user, project)

    def run(self, user, value, event):
        identifier = value["id"]
        def progress(data):
            if event.is_set():
                return
            labels = {"loading": "正在准备语音识别", "reading": "正在读取视频声音", "recognizing": "正在识别视频内容",
                      "awaiting_speech_confirmation": "等待确认语音处理积分"}
            self.update(user, identifier, stage=labels.get(data.get("stage"), "正在识别视频内容"),
                progress={"recognized_seconds": data.get("recognized_seconds", 0), "duration": value["_video"].get("duration")},
                partial_result={"segments": data.get("segments", []), "text": "".join(s.get("text", "") for s in data.get("segments", []))})
        result = None
        try:
            if event.is_set():
                return
            self.update(user, identifier, status="running", stage="正在准备语音识别", started_at=now())
            self.check_video(value["_video"], event)
            result = transcribe(Path(value["_video"]["path"]), self.backend.root / "speech" / identifier, event, config=value["_config"], timeout=600, progress=progress)
            validate_transcript(result)
            if event.is_set():
                return
            self.check_video(value["_video"], event)
            with self.app.state.store.transaction() as db:
                source = self.backend.record(db, user, value["project_id"])
                if source["source_identity"] != value["source_identity"]:
                    raise self.error(409, "source_changed", "视频来源已变化，识别结果已保留")
                db.execute("INSERT INTO preparation_speech_cache VALUES(?,?,?,?) ON CONFLICT(user_id,sha,config_key) DO UPDATE SET value=excluded.value", (user, value["_video"]["sha256"], value["_config_key"], encoded(result)))
                self.update(user, identifier, status="succeeded", stage="视频内容已识别", result=result, finished_at=now(), progress={"recognized_seconds": value["_video"].get("duration"), "duration": value["_video"].get("duration")})
        except Exception as exc:
            cancelled = event.is_set() or getattr(exc, "code", None) == "cancelled"
            error = {"code": getattr(exc, "code", "cancelled" if cancelled else "asr_failed"),
                     "message": getattr(exc, "message", "识别已停止" if cancelled else "语音识别未完成，现有文稿已保留，请查看故障资料"),
                     "details": getattr(exc, "details", None) or {"stage": "preparation_transcription", "exception_type": type(exc).__name__}}
            self.update(user, identifier, status="cancelled" if cancelled else "failed", stage="识别已停止" if cancelled else "识别未完成", finished_at=now(), error=error, **({"result": result} if result else {}))
        finally:
            self.events.pop(identifier, None)
            self.futures.pop(identifier, None)

    def shutdown(self):
        for event in list(self.events.values()):
            event.set()
        for future in list(self.futures.values()):
            future.cancel()
