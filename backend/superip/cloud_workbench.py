"""Owned local assets, quotes and archival around the shared Admin adapter.

Integration: include ``create_cloud_media_router(app, authenticated, ApiError)``;
the app lifespan supplies ``state.store``, ``state.media`` and ``state.cloud_media``.
The existing production worker can call ``state.cloud_workbench.render_production``
with its immutable job, task directory, stop event and ``progress(message, percent)``.
There are no GPU imports, vendor credentials or additional worker executors here.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import threading
from typing import Literal
import uuid

from fastapi import APIRouter, Depends
from .business_number_store import assign_number
from .local_files import file_route

from fastapi.responses import FileResponse
from pydantic import Field, field_validator

from .cloud_media import (CloudAuthenticationError, CloudMediaError, CloudSubmissionUncertainError,
                          CloudTrackingCancelled, CloudUnavailableError, _points, _LEGACY_OPERATIONS)
from .ip_profile import StrictInput, encoded
from .media import load_config, now
from .media_runner import MediaFailure
from .speech_controls import ORDINARY_SPEECH_MODEL, ordinary_speech_profile
from .speech_controls import (CONTROL_REVISION, MODEL_PARAMETERS, SPEECH_DEFAULTS, generation_speech_profile,
                              speech_profile, speech_values, validate_speech_controls)


class CloudQuoteInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    operation: Literal["voice_clone", "tts", "lip_sync", "photo_avatar", "economy_avatar"]
    voice_asset_id: str | None = Field(default=None, min_length=1, max_length=256)
    avatar_asset_id: str | None = Field(default=None, min_length=1, max_length=256)
    audio_job_id: str | None = Field(default=None, min_length=1, max_length=256)
    audio_asset_id: str | None = Field(default=None, min_length=1, max_length=256)
    project_id: str | None = Field(default=None, min_length=1, max_length=256)
    source_job_id: str | None = Field(default=None, min_length=1, max_length=256)
    text: str | None = Field(default=None, min_length=1, max_length=12000)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    speed: float = Field(default=1, ge=.01, le=10, allow_inf_nan=False, strict=True)
    emotion: str = Field(default="neutral", max_length=200)
    model_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,100}$")
    pitch: float = Field(default=0, ge=-24, le=24, allow_inf_nan=False, strict=True)
    volume: float = Field(default=1, ge=0, le=10, allow_inf_nan=False, strict=True)
    emotion_audio_asset_id: str | None = Field(default=None, min_length=1, max_length=256)
    emotion_prompt: str | None = Field(default=None, min_length=1, max_length=2000)
    emotion_strength: float | None = Field(default=None, ge=0, le=10, allow_inf_nan=False, strict=True)
    dialect: str | None = Field(default=None, min_length=1, max_length=100)
    model_parameters: dict = Field(default_factory=dict)

    @field_validator("request_id", "voice_asset_id", "avatar_asset_id", "audio_job_id", "audio_asset_id", "project_id", "source_job_id", "text", "name")
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("cannot be blank")
        return value


class CloudJobInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    quote_id: str = Field(min_length=1, max_length=256)
    accepted_points: int | float | str

    @field_validator("accepted_points")
    @classmethod
    def valid_points(cls, value):
        try:
            _points(value)
        except CloudMediaError:
            raise ValueError("points must be a nonnegative finite decimal") from None
        return value


class CloudPhotoRetryInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)


class CloudBillingInput(StrictInput):
    accepted_points: int | float | str

    @field_validator("accepted_points")
    @classmethod
    def valid_points(cls, value):
        return CloudJobInput.valid_points(value)


class CloudAssetRegistrationInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    asset_id: str = Field(min_length=1, max_length=256)
    kind: Literal["avatar_video", "avatar_image", "voice_sample", "audio"]


class CloudTemplateInput(StrictInput):
    name: str = Field(default="我的视频数字人", min_length=1, max_length=150)


def _failure(status, code, message):
    return CloudMediaError(code, message, status)


def _digest(path: Path, stop: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            while data := stream.read(64 * 1024):
                if stop is not None and stop.is_set():
                    raise CloudTrackingCancelled("local_tracking_stopped", "已停止本地跟踪，云端任务和结果保留", 409)
                digest.update(data)
    except OSError:
        raise _failure(409, "asset_changed", "素材文件不存在或无法读取，请重新导入") from None
    return digest.hexdigest()


def _public_archive(value):
    return {key: value[key] for key in ("local_asset_id", "media_job_id", "sha256", "mime", "duration") if key in value}


_SPEECH_SOURCE_CONTROLS = ("speed", "emotion", "pitch", "volume", "emotion_audio_asset_id",
                           "emotion_prompt", "emotion_strength", "dialect", "model_parameters")


def _public_speech_asset(value):
    if not isinstance(value, dict):
        return None
    identifier, version, sha = value.get("id"), value.get("version"), value.get("sha256")
    if (not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 256
            or type(version) is not int or version < 1 or not isinstance(sha, str)
            or len(sha) != 64 or any(char not in "0123456789abcdef" for char in sha)):
        return None
    return {"id": identifier, "version": version, "sha256": sha}


def _public_speech_input(prepared):
    """Project only complete, frozen inputs; never infer missing historical fields."""
    if not isinstance(prepared, dict) or prepared.get("operation") not in {"tts", "audio_generate"}:
        return None
    local = prepared.get("local")
    if not isinstance(local, dict):
        return None
    saved = local.get("speech_controls")
    voice = _public_speech_asset(local.get("voice"))
    if (not voice or not isinstance(saved, dict) or not isinstance(saved.get("model_code"), str)
            or not saved["model_code"] or any(key not in saved for key in _SPEECH_SOURCE_CONTROLS)):
        return None
    parameters = saved["model_parameters"]
    if not isinstance(parameters, dict):
        return None
    public_parameters = {key: value for key, value in parameters.items() if key in MODEL_PARAMETERS}
    if any(type(value) not in {str, int, float, bool}
           or type(value) is float and not math.isfinite(value) for value in public_parameters.values()):
        return None
    # Validate scalar types without looking up today's model or source assets.
    try:
        validated = CloudQuoteInput.model_validate({
            "request_id": "speech-input", "operation": "tts", "voice_asset_id": voice["id"],
            "text": local.get("text"), "model_code": saved["model_code"],
            **{key: saved[key] for key in _SPEECH_SOURCE_CONTROLS if key != "model_parameters"},
            "model_parameters": public_parameters,
        })
    except (ValueError, TypeError):
        return None
    if validated.text is None:
        return None
    controls = speech_values(validated.model_dump())
    model_code = controls.pop("model_code")
    result = {"text": validated.text, "voice": voice, "model_code": model_code,
              "controls": {key: controls[key] for key in _SPEECH_SOURCE_CONTROLS}}
    if controls["emotion_audio_asset_id"]:
        emotion_audio = _public_speech_asset(local.get("emotion_audio"))
        if not emotion_audio or emotion_audio["id"] != controls["emotion_audio_asset_id"]:
            return None
        result["emotion_audio"] = emotion_audio
    return result


class CloudWorkbench:
    def __init__(self, app):
        self.app = app
        self._schema_lock = threading.RLock()
        self._schema_store = None
        self._locks_guard = threading.Lock()
        self._locks = {}
        self._active_archives = set()

    @property
    def store(self):
        store = self.app.state.store
        with self._schema_lock:
            if self._schema_store is not store:
                with store.transaction() as db:
                    db.executescript("""
                        CREATE TABLE IF NOT EXISTS cloud_workbench_quotes (
                            user_id TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,
                            quote_id TEXT,value TEXT,PRIMARY KEY(user_id,request_id),UNIQUE(user_id,quote_id));
                        CREATE TABLE IF NOT EXISTS cloud_workbench_submissions (
                            user_id TEXT NOT NULL,request_id TEXT NOT NULL,quote_id TEXT NOT NULL,
                            job_id TEXT,PRIMARY KEY(user_id,request_id));
                        CREATE TABLE IF NOT EXISTS cloud_workbench_voices (
                            user_id TEXT NOT NULL,local_asset_id TEXT NOT NULL,sample_sha256 TEXT NOT NULL,
                            value TEXT NOT NULL,PRIMARY KEY(user_id,local_asset_id,sample_sha256));
                        CREATE TABLE IF NOT EXISTS cloud_workbench_archives (
                            user_id TEXT NOT NULL,job_id TEXT NOT NULL,value TEXT NOT NULL,
                            PRIMARY KEY(user_id,job_id));
                        CREATE TABLE IF NOT EXISTS cloud_workbench_archive_errors (
                            user_id TEXT NOT NULL,job_id TEXT NOT NULL,value TEXT NOT NULL,
                            PRIMARY KEY(user_id,job_id));
                        CREATE TABLE IF NOT EXISTS cloud_workbench_archive_progress (
                            user_id TEXT NOT NULL,job_id TEXT NOT NULL,value TEXT NOT NULL,
                            PRIMARY KEY(user_id,job_id));
                        CREATE TABLE IF NOT EXISTS cloud_workbench_registered_assets (
                            user_id TEXT NOT NULL,asset_id TEXT NOT NULL,kind TEXT NOT NULL,
                            sha256 TEXT NOT NULL,value TEXT NOT NULL,
                            PRIMARY KEY(user_id,asset_id,kind,sha256));
                    """)
                self._schema_store = store
        return store

    @property
    def cloud(self):
        service = getattr(self.app.state, "cloud_media", None)
        if service is None:
            raise CloudUnavailableError("cloud_unavailable", "云端生成服务尚未就绪，请稍后重试", 503)
        return service

    def _lock(self, user, category, identifier):
        with self._locks_guard:
            return self._locks.setdefault((user, category, identifier), threading.RLock())

    def archive_progress(self, user, job_id):
        row = self.store.one("SELECT value FROM cloud_workbench_archive_progress WHERE user_id=? AND job_id=?", (user, job_id))
        if not row:
            return None
        value = json.loads(row["value"])
        result = {key: value[key] for key in ("phase", "bytes_done", "bytes_total", "updated_at")}
        with self._locks_guard:
            active = (user, job_id) in self._active_archives
        if not active and result["phase"] in {"transferring", "verifying"}:
            result["phase"] = "paused"
        return result

    def _archive_progress(self, user, job_id, event):
        value = {key: event[key] for key in ("phase", "bytes_done", "bytes_total")}
        value["updated_at"] = now()
        with self.store.transaction() as db:
            db.execute("INSERT INTO cloud_workbench_archive_progress VALUES(?,?,?) ON CONFLICT(user_id,job_id) DO UPDATE SET value=excluded.value", (user, job_id, encoded(value)))

    def _asset(self, user, identifier, kinds):
        if not identifier:
            raise _failure(400, "invalid_asset", "请选择所需的本地素材")
        for table in ("media_assets", "production_assets"):
            row = self.store.one(f"SELECT value FROM {table} WHERE id=? AND user_id=?", (identifier, user))
            if row:
                asset = json.loads(row["value"])
                if asset.get("kind") not in kinds:
                    raise _failure(400, "invalid_asset", "所选素材类型不匹配")
                return {**asset, "_table": table}
        raise _failure(404, "not_found", "素材不存在或不属于当前账号")

    def _snapshot(self, asset):
        try:
            path = Path(asset["path"]).resolve()
            before = path.stat()
            if not path.is_file() or before.st_size < 1 or before.st_size > 1024 ** 3:
                raise _failure(400, "invalid_asset", "素材文件大小不符合云端要求")
            if (asset.get("size") is not None and asset["size"] != before.st_size) or (asset.get("mtime_ns") is not None and asset["mtime_ns"] != before.st_mtime_ns):
                raise _failure(409, "asset_changed", "素材已变化，请重新导入")
            sha = _digest(path)
            after = path.stat()
            if after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns or (asset.get("sha256") and asset["sha256"] != sha):
                raise _failure(409, "asset_changed", "素材与已保存版本不一致，请重新导入")
            duration = float(asset.get("duration", 0))
            if not math.isfinite(duration) or (duration != 0 if asset["kind"] == "avatar_image" else duration <= 0):
                raise _failure(400, "invalid_asset", "素材缺少有效的音视频时长")
            return {key: value for key, value in {"id": asset["id"], "kind": asset["kind"], "name": asset.get("name", "素材"), "_table": asset.get("_table"), "version": asset.get("version", 1), "path": str(path), "size": after.st_size, "mtime_ns": after.st_mtime_ns, "sha256": sha, "duration": duration}.items() if value is not None}
        except (OSError, KeyError, TypeError, ValueError):
            raise _failure(409, "invalid_asset", "无法读取素材的有效文件信息，请重新导入") from None

    def _project(self, user, project_id):
        from .production import _current
        with self.store.transaction() as db:
            creation = _current(db, user, project_id, _failure, require=True)
        return {"project_id": project_id, "creation_id": creation["id"], "revision": creation["revision"], "source_hash": creation["source_hash"], "title": creation["title"], "text": creation["body"]}

    def _source_audio(self, user, source_id, project=None):
        row = self.store.one("SELECT value FROM production_jobs WHERE id=? AND user_id=?", (source_id, user))
        if not row:
            raise _failure(404, "not_found", "配音任务不存在或不属于当前账号")
        job = json.loads(row["value"])
        if job.get("kind") != "narration" or job.get("status") != "succeeded" or not job.get("_output_path"):
            raise _failure(409, "source_not_current", "请选择成功生成的配音任务")
        if project:
            from .production import _stale, _workspace
            with self.store.transaction() as db:
                if job.get("project_id") != project["project_id"] or _stale(db, user, job, _failure) or _workspace(db, user, job["project_id"])["selected"].get("narration") != source_id:
                    raise _failure(409, "source_not_current", "请选择当前已确认稿件对应的配音任务")
        output = job.get("output") or {}
        if not output.get("sha256"):
            raise _failure(409, "source_not_current", "无法确认这份配音是否完整，请重新生成配音")
        return self._snapshot({**output, "id": source_id, "kind": "reference_audio", "name": "已生成配音", "path": job["_output_path"]})

    def lookup_voice(self, user, local_voice_id):
        voice = self._snapshot(self._asset(user, local_voice_id, {"voice"}))
        row = self.store.one("SELECT value FROM cloud_workbench_voices WHERE user_id=? AND local_asset_id=? AND sample_sha256=?", (user, local_voice_id, voice["sha256"]))
        return json.loads(row["value"]) if row else None

    def _register(self, user, snapshot, kind, request_id=None):
        cached = self.store.one("SELECT value FROM cloud_workbench_registered_assets WHERE user_id=? AND asset_id=? AND kind=? AND sha256=?", (user, snapshot["id"], kind, snapshot["sha256"]))
        if cached and snapshot["id"].startswith("template-"):
            return json.loads(cached["value"])
        value = self.cloud.register_asset(user, snapshot["id"], Path(snapshot["path"]), kind, snapshot["name"], request_id)
        with self.store.transaction() as db:
            db.execute("INSERT INTO cloud_workbench_registered_assets VALUES(?,?,?,?,?) ON CONFLICT(user_id,asset_id,kind,sha256) DO UPDATE SET value=excluded.value", (user, snapshot["id"], kind, snapshot["sha256"], encoded(value)))
        return value

    def register_asset(self, user, asset_id, kind, request_id):
        kinds = {"avatar_image": {"avatar_image"}, "avatar_video": {"avatar"}, "voice_sample": {"voice"}, "audio": {"reference_audio"}}
        if kind not in kinds:
            raise _failure(400, "invalid_asset", "云端素材类型无效")
        snapshot = self._snapshot(self._asset(user, asset_id, kinds[kind]))
        if kind == "voice_sample" and not 10 <= snapshot["duration"] <= 30:
            raise _failure(400, "invalid_duration", "声音克隆样本需要为 10–30 秒")
        return self._register(user, snapshot, kind, request_id)

    def save_template(self, user, job_id, name):
        job = self.cloud.get_job(user, job_id)
        template_id = (job.get("result") or {}).get("templateAssetId") if job["operation"] == "economy_avatar" else None
        if template_id:
            remote = next((asset for asset in self.cloud.list_assets(user, "avatar_video") if asset["id"] == template_id), None)
            if remote is None:
                raise _failure(404, "asset_not_found", "云端模板暂不可用，请稍后重试")
        else:
            remote = self.cloud.save_avatar_template(user, job_id, name)
        identifier = "template-" + str(uuid.uuid5(uuid.NAMESPACE_URL, user + ":" + remote["id"]))
        with self._lock(user, "template", identifier):
            previous = self.store.one("SELECT value FROM media_assets WHERE id=? AND user_id=?", (identifier, user))
            if previous:
                asset = json.loads(previous["value"])
                if Path(asset["path"]).is_file() and _digest(Path(asset["path"])) == remote["sha256"]:
                    return {"id": identifier, "name": asset["name"], "kind": "avatar"}
            owner = hashlib.sha256(user.encode()).hexdigest()[:24]
            path = self.app.state.settings.data_dir / "cloud-media" / owner / identifier / "template.mp4"
            info = {}
            config = load_config(self.store, user)
            def validate(target):
                checked = self.app.state.media.probe(str(target), config["ffprobe"])
                duration = float(checked.get("duration") or 0)
                if not checked.get("has_video") or not math.isfinite(duration) or duration <= 0 or abs(duration - float(remote["durationSeconds"])) > max(.25, duration * .01):
                    raise MediaFailure("invalid_media", "视频模板校验失败")
                info.update(checked)
                return checked
            self.cloud.download_result(user, remote["id"], path, remote["sha256"], expected_size=remote["size"], expected_mime=remote["mime"], validate_media=validate)
            stat = path.stat()
            asset = {"id": identifier, "version": 1, "kind": "avatar", "name": name.strip() or remote["name"], "notes": "", "path": str(path.resolve()), "sha256": remote["sha256"], "mime": remote["mime"], "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, **info, "source": {"cloud_asset_id": remote["id"], "cloud_job_id": job_id}, "created_at": now(), "updated_at": now()}
            with self.store.transaction() as db:
                db.execute("INSERT INTO media_assets VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value", (identifier, user, encoded(asset)))
                db.execute("INSERT INTO cloud_workbench_registered_assets VALUES(?,?,?,?,?) ON CONFLICT(user_id,asset_id,kind,sha256) DO UPDATE SET value=excluded.value", (user, identifier, "avatar_video", remote["sha256"], encoded(remote)))
            return {"id": identifier, "name": asset["name"], "kind": "avatar"}

    def prepared_quote(self, user, quote_id):
        row = self.store.one("SELECT value FROM cloud_workbench_quotes WHERE user_id=? AND quote_id=?", (user, quote_id))
        if not row or not row["value"]:
            raise _failure(404, "quote_not_found", "报价不存在或不属于当前账号，请重新获取报价")
        return json.loads(row["value"])

    def speech_models(self, user):
        models = self.cloud.generation_models(user)["models"]
        result = []
        for model in models:
            profile = generation_speech_profile(model)
            if profile:
                result.append({"model_code": model["modelCode"], "label": profile["label"],
                               "enabled": model["enabled"], "requires_voice_clone": False,
                               "speech": profile,
                               **({"unavailable_reason": model.get("unavailableReason", "当前声音模型尚未开放，请联系管理员")}
                                  if not model["enabled"] else {})})
        return result

    def resolve_speech_model(self, user, model_code=None):
        if not model_code or model_code == "provider-default":
            return speech_profile("cloud")
        if model_code == ORDINARY_SPEECH_MODEL:
            capabilities = self.cloud.capabilities(user)
            if not capabilities.get("enabled") or capabilities.get("operations", {}).get("tts", {}).get("ordinaryEnabled") is not True:
                raise _failure(409, "model_unavailable", "普通版配音暂未开放，请稍后重试")
            return ordinary_speech_profile()
        for model in self.speech_models(user):
            if model["model_code"] == model_code:
                if not model["enabled"]:
                    raise _failure(409, "model_unavailable", "当前声音模型尚未开放，请联系管理员")
                return model["speech"]
        raise _failure(400, "unsupported_model", "所选声音模型不可用，请重新选择")

    @staticmethod
    def _audio_result(job):
        result = job.get("result") or {}
        if job.get("operation") != "audio_generate":
            return result
        items = [item for item in result.get("items", []) if item.get("kind") == "audio"]
        if not items:
            raise _failure(502, "invalid_media", "声音生成结果不完整，请稍后重试")
        # IndexTTS2 can return lossless and compressed versions of one recording.
        rank = {"audio/wav": 0, "audio/flac": 1}
        primary = min(items, key=lambda item: rank.get(item.get("mime"), 2))
        return {**result, **primary}

    @staticmethod
    def _public_quote(prepared):
        quote = dict(prepared["quote"])
        if prepared["operation"] == "audio_generate" or (prepared["operation"] == "tts" and prepared.get("local", {}).get("speech_controls", {}).get("model_code") == ORDINARY_SPEECH_MODEL):
            quote.update(operation="tts", model_code=prepared["local"]["speech_controls"]["model_code"])
        return quote

    def _is_speech_job(self, user, job):
        if job["operation"] != "audio_generate":
            return False
        prepared = self._prepared_for_job(user, job)
        return bool(prepared and prepared["operation"] == "audio_generate")

    def prepare_quote_nonblocking(self, user, body):
        from .cloud_uploads import NONBLOCKING
        from .cloud_quote_preparations import PARENT
        token = NONBLOCKING.set(True)
        parent = PARENT.set("workflow:" + body["request_id"].split(":")[1] if body.get("request_id", "").startswith("workflow:") else body.get("request_id"))
        try:
            return self.prepare_quote(user, body)
        finally:
            PARENT.reset(parent)
            NONBLOCKING.reset(token)

    def prepare_quote(self, user, body: CloudQuoteInput | dict):
        body = body if isinstance(body, CloudQuoteInput) else CloudQuoteInput.model_validate(body)
        fields = body.model_dump(exclude={"request_id"})
        # Preserve the serialized identity of quotes created by older clients.
        if body.speed == 1: fields.pop("speed")
        if body.emotion == "neutral": fields.pop("emotion")
        for key, default in SPEECH_DEFAULTS.items():
            if key not in {"speed", "emotion"} and (fields.get(key) == default or fields.get(key) is None):
                fields.pop(key, None)
        payload = encoded(fields)
        values = speech_values(body.model_dump())
        profile = None
        if body.operation == "tts":
            profile = self.resolve_speech_model(user, body.model_code)
            try:
                validate_speech_controls(profile, text=body.text or "", **{key: value for key, value in values.items() if key != "model_code"})
            except MediaFailure as exc:
                raise _failure(400, exc.code, exc.message) from None
        elif values != SPEECH_DEFAULTS:
            raise _failure(400, "invalid_request", "声音控制参数仅适用于配音任务")
        with self._lock(user, "quote", body.request_id):
            row = self.store.one("SELECT payload,value FROM cloud_workbench_quotes WHERE user_id=? AND request_id=?", (user, body.request_id))
            if row:
                if row["payload"] != payload:
                    raise _failure(409, "idempotency_conflict", "该请求编号已用于不同的云端输入")
                if row["value"]:
                    return self._public_quote(json.loads(row["value"]))
            else:
                with self.store.transaction() as db:
                    db.execute("INSERT INTO cloud_workbench_quotes VALUES(?,?,?,NULL,NULL)", (user, body.request_id, payload))
            prepared = {"operation": body.operation, "local": {}, "project": self._project(user, body.project_id) if body.project_id else None}
            remote = {"requestId": body.request_id}
            if body.operation == "voice_clone":
                if any((body.avatar_asset_id, body.audio_asset_id, body.audio_job_id, body.source_job_id, body.text)):
                    raise _failure(400, "invalid_request", "声音克隆只接受声音样本")
                voice = self._snapshot(self._asset(user, body.voice_asset_id, {"voice"}))
                if not 10 <= voice["duration"] <= 30:
                    raise _failure(400, "invalid_duration", "声音克隆样本需要为 10–30 秒")
                uploaded = self.cloud.register_asset(user, voice["id"], Path(voice["path"]), "voice_sample", body.name or voice["name"])
                remote.update(sampleAssetId=uploaded["id"], name=body.name or voice["name"])
                prepared["local"]["voice"] = voice
            elif body.operation == "tts":
                if any((body.avatar_asset_id, body.audio_asset_id, body.audio_job_id, body.source_job_id)):
                    raise _failure(400, "invalid_request", "配音生成只接受声音和文本")
                voice = self._snapshot(self._asset(user, body.voice_asset_id, {"voice"}))
                text = prepared["project"]["text"] if prepared["project"] else body.text
                if not text or not text.strip():
                    raise _failure(400, "invalid_request", "请提供配音文本或已确认的口播稿")
                if prepared["project"] and body.text is not None and body.text != text:
                    raise _failure(409, "input_changed", "报价文本与当前已确认口播稿不一致")
                try:
                    validate_speech_controls(profile, text=text, **{key: value for key, value in values.items() if key != "model_code"})
                except MediaFailure as exc:
                    raise _failure(400, exc.code, exc.message) from None
                prepared["local"]["speech_controls"] = {**values, "capability_revision": profile["revision"]}
                prepared["local"].update(voice=voice, text=text)
                if values["model_code"] not in {"provider-default", ORDINARY_SPEECH_MODEL} or (
                        values["model_code"]=="provider-default" and getattr(self.cloud,"connections",None) is not None):
                    emotion_audio = (self._snapshot(self._asset(user, body.emotion_audio_asset_id, {"voice", "reference_audio"}))
                                     if body.emotion_audio_asset_id else None)
                    # Check every owned input before uploading any reference.
                    uploaded = self._register(user, voice, "audio")
                    assets = [{"slot": "audio", "assetId": uploaded["id"]}]
                    if emotion_audio:
                        uploaded_emotion = self._register(user, emotion_audio, "audio")
                        assets.append({"slot": "emotionAudio", "assetId": uploaded_emotion["id"]})
                        prepared["local"]["emotion_audio"] = emotion_audio
                    parameters = {"text": text, **body.model_parameters}
                    for key, rule in profile["controls"].items():
                        if key == "parameters":
                            continue
                        if rule.get("supported") and rule.get("parameter") and values.get(key) is not None:
                            parameters[rule["parameter"]] = values[key]
                    remote.update(model_code="rh-indextts2" if values["model_code"]=="provider-default" else values["model_code"], parameters=parameters, assets=assets)
                    prepared["operation"] = "audio_generate"
                else:
                    binding = self.lookup_voice(user, voice["id"])
                    if binding is None:
                        raise _failure(409, "voice_not_cloned", "请先为所选声音完成云端克隆")
                    if not any(item["id"] == binding["cloud_voice_id"] and item["status"] == "ready" for item in self.cloud.list_voices(user)):
                        raise _failure(409, "voice_not_cloned", "所选云端声音尚不可用，请重新克隆")
                    remote.update(voiceId=binding["cloud_voice_id"], text=text)
                    if values["model_code"] == ORDINARY_SPEECH_MODEL:
                        remote["speechModel"] = ORDINARY_SPEECH_MODEL
                    prepared["local"]["cloud_voice_id"] = binding["cloud_voice_id"]
            else:
                if body.voice_asset_id or body.text or sum(bool(item) for item in (body.audio_job_id, body.audio_asset_id, body.source_job_id)) != 1:
                    raise _failure(400, "invalid_request", "数字人生成需要一个形象和一份配音")
                kinds = {"avatar_image", "avatar"} if body.operation == "economy_avatar" else {"avatar_image"} if body.operation == "photo_avatar" else {"avatar"}
                avatar = self._snapshot(self._asset(user, body.avatar_asset_id, kinds))
                photo = avatar["kind"] == "avatar_image"
                uploaded = self._register(user, avatar, "avatar_image" if photo else "avatar_video")
                remote["imageAssetId" if photo else "videoAssetId"] = uploaded["id"]
                prepared["local"]["avatar"] = avatar
                if body.audio_job_id:
                    source = self.cloud.get_job(user, body.audio_job_id)
                    result = self._audio_result(source) if source["status"] == "succeeded" else {}
                    if source["operation"] not in {"tts", "audio_generate"} or source["status"] != "succeeded" or not result.get("assetId") or not result.get("sha256"):
                        raise _failure(409, "source_not_current", "请选择成功生成的云端配音任务")
                    audio = {"id": body.audio_job_id, "kind": "cloud_audio", "sha256": result["sha256"], "duration": result.get("durationSeconds"), "remote_asset_id": result["assetId"]}
                    remote["audioAssetId"] = result["assetId"]
                else:
                    audio = self._source_audio(user, body.source_job_id, prepared["project"]) if body.source_job_id else self._snapshot(self._asset(user, body.audio_asset_id, {"reference_audio"}))
                    uploaded = self.cloud.register_asset(user, audio["id"], Path(audio["path"]), "audio", audio["name"])
                    remote["audioAssetId"] = uploaded["id"]
                if body.operation == "photo_avatar":
                    duration = float(audio.get("duration") or 0)
                    limit = 100.0
                    if duration > limit:
                        rule = self.cloud.capabilities(user).get("operations", {}).get("photo_avatar", {})
                        maximum = rule.get("maxDurationSeconds")
                        if (rule.get("segmentedGeneration") is True and type(maximum) in {int, float}
                                and math.isfinite(maximum) and 100 < maximum <= 3600):
                            limit = float(maximum)
                    if not math.isfinite(duration) or not 0 < duration <= limit:
                        raise _failure(400, "invalid_duration", f"当前图片数字人高级版最长支持 {limit:g} 秒配音，请缩短配音或选择其他方式")
                prepared["local"]["audio"] = audio
            prepared["remote"] = remote
            prepared["quote"] = (self.cloud.generation_quote(user, remote["model_code"], remote["parameters"], remote["assets"], body.request_id)
                                 if prepared["operation"] == "audio_generate" else self.cloud.quote(user, body.operation, **remote))
            with self.store.transaction() as db:
                db.execute("UPDATE cloud_workbench_quotes SET quote_id=?,value=? WHERE user_id=? AND request_id=?", (prepared["quote"]["id"], encoded(prepared), user, body.request_id))
            return self._public_quote(prepared)

    def _prepared_for_job(self, user, job):
        row = self.store.one("SELECT quote_id FROM cloud_workbench_submissions WHERE user_id=? AND request_id=?", (user, job["requestId"]))
        if not row:
            return None
        with self.store.transaction() as db:
            db.execute("UPDATE cloud_workbench_submissions SET job_id=? WHERE user_id=? AND request_id=?", (job["id"], user, job["requestId"]))
        return self.prepared_quote(user, row["quote_id"])

    def prepare_photo_retry(self, user, job_id, request_id):
        payload = encoded({"photo_retry_job_id": job_id})
        with self._lock(user, "quote", request_id):
            row = self.store.one("SELECT payload,value FROM cloud_workbench_quotes WHERE user_id=? AND request_id=?", (user, request_id))
            if row:
                if row["payload"] != payload:
                    raise _failure(409, "idempotency_conflict", "该请求编号已用于其他生成")
                if row["value"]:
                    return self._public_quote(json.loads(row["value"]))
            else:
                with self.store.transaction() as db:
                    db.execute("INSERT INTO cloud_workbench_quotes VALUES(?,?,?,NULL,NULL)", (user, request_id, payload))
            # Resume the immutable cloud inputs; edited local projects are not overwritten.
            quote = self.cloud.retry_photo_quote(user, job_id, request_id)
            prepared = {"operation": quote["operation"], "local": {}, "project": None,
                        "remote": {"requestId": request_id, "sourceJobId": job_id}, "quote": quote}
            with self.store.transaction() as db:
                db.execute("UPDATE cloud_workbench_quotes SET quote_id=?,value=? WHERE user_id=? AND request_id=?",
                           (quote["id"], encoded(prepared), user, request_id))
            return self._public_quote(prepared)

    def _verify_prepared_files(self, user, prepared):
        if prepared.get("project") and self._project(user, prepared["project"]["project_id"]) != prepared["project"]:
            raise _failure(409, "input_changed", "报价对应的已确认稿件已变化，请重新获取报价")
        for snapshot in prepared["local"].values():
            if not isinstance(snapshot, dict) or not snapshot.get("path"):
                continue
            if snapshot.get("_table"):
                current = self._snapshot(self._asset(user, snapshot["id"], {snapshot["kind"]}))
            elif snapshot["kind"] == "reference_audio":
                current = self._source_audio(user, snapshot["id"], prepared.get("project"))
            else:
                raise _failure(409, "invalid_asset", "报价素材缺少归属信息，请重新获取报价")
            if (current["sha256"] != snapshot["sha256"] or current["path"] != snapshot["path"]
                    or current.get("version", 1) != snapshot.get("version", 1)):
                raise _failure(409, "asset_changed", "报价素材已变化，请重新导入并获取报价")

    def submit(self, user, quote_id, accepted_points, request_id, *, verify_files=True):
        prepared = self.prepared_quote(user, quote_id)
        with self._lock(user, "member-submit", ""):
            state = self.cloud.reserve_submission_intent(user, quote_id, accepted_points, request_id)
            with self.store.transaction() as db:
                row = db.execute("SELECT quote_id FROM cloud_workbench_submissions WHERE user_id=? AND request_id=?", (user, request_id)).fetchone()
                if row and row["quote_id"] != quote_id:
                    raise _failure(409, "idempotency_conflict", "该请求编号已用于其他报价")
                if not row:
                    db.execute("INSERT INTO cloud_workbench_submissions VALUES(?,?,?,NULL)", (user, request_id, quote_id))
            if not state["input_validated"] and state["status"] != "rejected":
                try:
                    # Persisted intent alone never grants permission to bill.
                    # Interrupted validation must run again, even on recovery.
                    self._verify_prepared_files(user, prepared)
                except CloudMediaError as exc:
                    self.cloud.reject_unvalidated_intent(user, request_id, exc)
                    raise
                self.cloud.mark_intent_validated(user, request_id)
            job = self.cloud.submit_job(user, quote_id, accepted_points, request_id)
            self._prepared_for_job(user, job)
            # Submission acknowledges the accepted job promptly. Its subsequent
            # GET performs verified archival if the remote result is ready.
            return self._decorate(user, job, archive=False)

    def recover_submission(self, user, request_id):
        with self._lock(user, "member-submit", ""):
            state = self.cloud.request_state(user, request_id)
            if state is None:
                raise _failure(404, "submission_not_found", "待恢复的提交不存在或不属于当前账号")
            prepared = self.prepared_quote(user, state["quote_id"])
            with self.store.transaction() as db:
                existing = db.execute("SELECT quote_id FROM cloud_workbench_submissions WHERE user_id=? AND request_id=?", (user, request_id)).fetchone()
                if existing and existing["quote_id"] != state["quote_id"]:
                    raise _failure(409, "idempotency_conflict", "该请求编号已用于其他报价")
                if not existing:
                    db.execute("INSERT INTO cloud_workbench_submissions VALUES(?,?,?,NULL)", (user, request_id, state["quote_id"]))
            if not state["input_validated"] and state["status"] != "rejected":
                try:
                    self._verify_prepared_files(user, prepared)
                except CloudMediaError as exc:
                    self.cloud.reject_unvalidated_intent(user, request_id, exc)
                    raise
                self.cloud.mark_intent_validated(user, request_id)
            job = self.cloud.recover_submission(user, request_id)
            self._prepared_for_job(user, job)
            return self._decorate(user, job)

    def _bind_voice(self, user, job, prepared):
        result = job.get("result") or {}
        if not result.get("voiceId"):
            raise CloudUnavailableError("cloud_response_invalid", "声音克隆结果暂时无法使用，请联系管理员核对", 502)
        if not prepared or not prepared["local"].get("voice"):
            return None
        voice = prepared["local"]["voice"]
        binding = {"voice_asset_id": voice["id"], "cloud_voice_id": result["voiceId"], "sample_sha256": voice["sha256"], "name": prepared["remote"].get("name", voice["name"]), "status": "ready", "cloud_job_id": job["id"]}
        with self.store.transaction() as db:
            existing = db.execute("SELECT value FROM cloud_workbench_voices WHERE user_id=? AND local_asset_id=? AND sample_sha256=?", (user, voice["id"], voice["sha256"])).fetchone()
            if existing:
                previous = json.loads(existing["value"])
                order = db.execute("SELECT rowid FROM cloud_workbench_submissions WHERE user_id=? AND job_id=?", (user, job["id"])).fetchone()
                prior_order = db.execute("SELECT rowid FROM cloud_workbench_submissions WHERE user_id=? AND job_id=?", (user, previous.get("cloud_job_id"))).fetchone()
                if order and prior_order and order[0] < prior_order[0]:
                    return previous
            db.execute("INSERT INTO cloud_workbench_voices VALUES(?,?,?,?) ON CONFLICT(user_id,local_asset_id,sample_sha256) DO UPDATE SET value=excluded.value", (user, voice["id"], voice["sha256"], encoded(binding)))
        return binding

    def _cached_archive(self, user, job, *, verify_changed=False, stop=None):
        """Read only a previously verified local result; never download here."""
        row = self.store.one("SELECT value FROM cloud_workbench_archives WHERE user_id=? AND job_id=?", (user, job["id"]))
        if not row:
            return None
        try:
            value = json.loads(row["value"])
            if value["sha256"] != self._audio_result(job).get("sha256"):
                return None
            path = Path(value["path"]).resolve()
            roots = (Path(self.app.state.media.root).resolve(), (self.app.state.settings.data_dir / "cloud-media").resolve())
            if not any(path.is_relative_to(root) for root in roots) or not path.is_file():
                return None
            stat = path.stat()
            if stat.st_size != value["size"]:
                return None
            if stat.st_mtime_ns == value["mtime_ns"]:
                return value
            if verify_changed and _digest(path, stop) == value["sha256"]:
                value["mtime_ns"] = stat.st_mtime_ns
                with self.store.transaction() as db:
                    db.execute("UPDATE cloud_workbench_archives SET value=? WHERE user_id=? AND job_id=?", (encoded(value), user, job["id"]))
                return value
        except (OSError, KeyError, TypeError, ValueError):
            pass
        return None

    def _archive(self, user, job, prepared=None, stop=None):
        with self._lock(user, "archive", job["id"]):
            previous = self._cached_archive(user, job, verify_changed=True, stop=stop)
            if previous:
                return previous
            result = self._audio_result(job)
            if not result.get("assetId") or not result.get("sha256"):
                raise CloudUnavailableError("cloud_response_invalid", "云端结果缺少校验信息，请稍后重试", 502)
            local_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "superip-cloud:" + user + ":" + job["id"]))
            is_video = job["operation"] in {"lip_sync", "photo_avatar", "economy_avatar"}
            mime = result.get("mime") or ("video/mp4" if is_video else "audio/wav")
            extensions = {"audio/wav": ".wav", "audio/x-wav": ".wav", "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/flac": ".flac", "audio/ogg": ".ogg", "video/mp4": ".mp4"}
            if mime not in extensions or (is_video and mime != "video/mp4") or (not is_video and not mime.startswith("audio/")):
                raise _failure(502, "invalid_media", "云端结果媒体格式不受支持")
            if is_video:
                path = Path(self.app.state.media.root) / local_id / "final.mp4"
            else:
                owner = hashlib.sha256(user.encode()).hexdigest()[:24]
                path = self.app.state.settings.data_dir / "cloud-media" / owner / local_id / ("narration" + extensions[mime])
            config = load_config(self.store, user)
            info = {}
            def validate(target):
                checked = self.app.state.media.probe(str(target), config["ffprobe"])
                if not checked.get("has_audio") or bool(checked.get("has_video")) != is_video or not checked.get("duration"):
                    raise MediaFailure("invalid_media", "云端结果缺少有效音视频")
                expected_duration = result.get("durationSeconds")
                duration = float(checked["duration"])
                if not math.isfinite(duration) or duration <= 0 or (expected_duration is not None and abs(duration - float(expected_duration)) > max(.25, duration * .01)):
                    raise MediaFailure("invalid_media", "云端结果时长校验失败")
                input_duration = (prepared or {}).get("local", {}).get("audio", {}).get("duration")
                if is_video and input_duration is not None and abs(duration - float(input_duration)) > max(.25, duration * .01):
                    raise MediaFailure("invalid_media", "云端数字人结果未覆盖报价中的完整配音")
                info.update(checked)
                return checked
            with self._locks_guard:
                self._active_archives.add((user, job["id"]))
            try:
                self.cloud.download_result(user, result["assetId"], path, result["sha256"], expected_size=result.get("size"), expected_mime=mime, validate_media=validate, cancel_event=stop,
                                           on_progress=lambda event: self._archive_progress(user, job["id"], event))
            finally:
                with self._locks_guard:
                    self._active_archives.discard((user, job["id"]))
            stat = path.stat()
            value = {"path": str(path.resolve()), "sha256": result["sha256"], "mime": mime, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, **info}
            local = prepared["local"] if prepared else {}
            project = prepared.get("project") if prepared else None
            with self.store.transaction() as db:
                if is_video:
                    value["media_job_id"] = local_id
                    media = {"id": local_id, "request_id": "cloud:" + job["id"], "status": "succeeded", "stage": "已完成", "progress": 100, "error": None, "origin": "cloud_media", "source_skill": "cloud-media", "avatar": local.get("avatar"), "voice": None, "script": project["text"] if project else "", "title": project["title"] if project else "云端数字人视频", "creation_id": project["creation_id"] if project else None, "revision": project["revision"] if project else None, "output_path": str(path.resolve()), "output_metadata": info, "cloud_job_id": job["id"], "points": (job.get("result") or {}).get("billing", {}).get("finalPoints", job["points"]), "created_at": now(), "updated_at": now()}
                    # public_job does not redact nested paths. Keep only the
                    # safe avatar identity on this historical material record.
                    media["avatar"] = {key: media["avatar"][key] for key in ("id", "name")} if media["avatar"] else None
                    assign_number(db, "media_jobs", user, media)
                    db.execute("INSERT INTO media_jobs VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,value=excluded.value", (local_id, user, media["request_id"], encoded({"cloud_job_id": job["id"]}), "succeeded", encoded(media)))
                else:
                    value["local_asset_id"] = local_id
                    asset = {"id": local_id, "version": 1, "kind": "reference_audio", "name": "云端配音", "notes": "", **value, "source": {"cloud_job_id": job["id"], "cloud_asset_id": result["assetId"]}, "created_at": now(), "updated_at": now()}
                    db.execute("INSERT INTO media_assets VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value", (local_id, user, encoded(asset)))
                db.execute("INSERT INTO cloud_workbench_archives VALUES(?,?,?) ON CONFLICT(user_id,job_id) DO UPDATE SET value=excluded.value", (user, job["id"], encoded(value)))
                db.execute("DELETE FROM cloud_workbench_archive_errors WHERE user_id=? AND job_id=?", (user, job["id"]))
            return value

    def _decorate(self, user, job, *, archive=True):
        result = dict(job)
        if job["operation"] == "economy_avatar":
            result["stage"] = {"creating_template": "正在创建形象模板", "generating_video": "形象模板已保存，正在生成完整视频", "assembling_video": "片段已完成，正在合成完整视频", "assembly_failed": "片段已保存，可免费重试合成", "template_saved": "视频未完成，形象模板可继续使用", "completed": "完整视频已保存"}.get((job.get("result") or {}).get("stage"), "正在准备生成")
        prepared = self._prepared_for_job(user, job)
        if prepared and (prepared["operation"] == "audio_generate" or (prepared["operation"] == "tts" and prepared.get("local", {}).get("speech_controls", {}).get("model_code") == ORDINARY_SPEECH_MODEL)):
            result["operation"] = "tts"
            local = prepared.get("local")
            saved_controls = local.get("speech_controls") if isinstance(local, dict) else None
            if isinstance(saved_controls, dict) and isinstance(saved_controls.get("model_code"), str) and saved_controls["model_code"]:
                result["model_code"] = saved_controls["model_code"]
            if (job.get("result") or {}).get("items"):
                # Existing speech consumers read duration and media metadata
                # directly from result; keep the original items and billing too.
                result["result"] = self._audio_result(job)
        if result["operation"] == "tts":
            speech_input = _public_speech_input(prepared)
            if speech_input is not None:
                result["speech_input"] = speech_input
            if job["status"] == "failed" and job.get("requestId"):
                self._sync_failed_speech(user, job)
        if job["status"] == "failed" and job["operation"] in {"lip_sync", "economy_avatar"}:
            self._sync_failed_avatar(user, job)
        if job["status"] == "succeeded":
            if job["operation"] == "voice_clone":
                binding = self._bind_voice(user, job, prepared)
                result["cloud_voice_id"] = (job.get("result") or {}).get("voiceId")
                if binding:
                    result["voice_asset_id"] = binding["voice_asset_id"]
            else:
                if archive:
                    # Keep explicit downloads compatible with production/voice
                    # callers. A failed local copy never changes the paid job.
                    with self._lock(user, "archive", job["id"]):
                        try:
                            local = self._archive(user, job, prepared)
                        except (CloudAuthenticationError, CloudTrackingCancelled):
                            raise
                        except (CloudMediaError, MediaFailure, OSError) as exc:
                            failure = exc if isinstance(exc, CloudMediaError) else _failure(
                                409, "cloud_archive_failed", "结果尚未保存到本机，请检查磁盘空间或媒体环境后重试；云端成片保留，不会重复生成或扣费")
                            with self.store.transaction() as db:
                                db.execute("INSERT INTO cloud_workbench_archive_errors VALUES(?,?,?) ON CONFLICT(user_id,job_id) DO UPDATE SET value=excluded.value", (user, job["id"], encoded({"code": failure.code, "message": failure.message})))
                            raise failure from None
                        with self.store.transaction() as db:
                            db.execute("DELETE FROM cloud_workbench_archive_errors WHERE user_id=? AND job_id=?", (user, job["id"]))
                else:
                    local = self._cached_archive(user, job)
                if local:
                    result.update(_public_archive(local))
                    result.update(archive_status="ready", file_url=f"/api/cloud-media/jobs/{job['id']}/file")
                else:
                    failure = self.store.one("SELECT value FROM cloud_workbench_archive_errors WHERE user_id=? AND job_id=?", (user, job["id"]))
                    result["archive_status"] = "failed" if failure else "pending"
                    if failure:
                        result["archive_error"] = json.loads(failure["value"])
        return result

    def _sync_failed_speech(self, user, remote):
        """A confirmed failed remote task releases the local retry guard too."""
        if not self.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_jobs'"):
            return
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM production_jobs WHERE id=? AND user_id=?",
                             (remote["requestId"], user)).fetchone()
            if not row:
                return
            job = json.loads(row["value"])
            if (job.get("kind") != "narration" or job.get("execution") != "cloud"
                    or job.get("status") == "succeeded"
                    or (job.get("cloud_job_id") or job.get("remote_job_id")) not in {None, remote["id"]}):
                return
            job.update(status="failed", stage="配音未能完成", billing_status="released",
                       error={"code": "cloud_generation_failed", "message": "配音未能完成，积分已退回，请重新生成"})
            db.execute("UPDATE production_jobs SET status='failed',value=? WHERE id=? AND user_id=?",
                       (encoded(job), job["id"], user))

    def _sync_failed_avatar(self, user, remote):
        """Finish the original paused consumer when its bounded retries end."""
        failure = remote.get("error") or {}
        result = remote.get("result") or {}
        if (remote.get("status") != "failed" or remote.get("operation") not in {"lip_sync", "photo_avatar", "economy_avatar"}
                or failure.get("code") not in {"video_retry_exhausted", "video_result_unavailable", "delivery_timeout_refunded"} or not remote.get("requestId")
                or result.get("assetId") or not isinstance(failure.get("message"), str)):
            return
        if not self.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_jobs'"):
            return
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM production_jobs WHERE id=? AND user_id=?",
                             (remote["requestId"], user)).fetchone()
            if not row:
                return
            previous = json.loads(row["value"])
            from .production_cloud_recovery import request_binding
            if (previous.get("kind") != "avatar" or previous.get("execution") != "cloud"
                    or request_binding(previous)[0] != remote["requestId"]
                    or previous.get("status") not in {"queued", "running", "reconciliation_required", "failed"}
                    or any(previous.get(key) not in (None, remote["id"]) for key in ("cloud_job_id", "remote_job_id"))):
                return
            billing_status = (result.get("billing") or {}).get("status")
            changes = {"status": "failed", "stage": "视频生成失败", "cloud_job_id": remote["id"],
                       "remote_job_id": remote["id"], "error": {"code": "cloud_generation_failed", "message": failure["message"]}}
            if billing_status in {"reserved", "captured", "awaiting_cost", "awaiting_funds", "awaiting_confirmation"}:
                changes["billing_status"] = billing_status
            if all(previous.get(key) == value for key, value in changes.items()):
                return
            value = {**previous, **changes, "updated_at": now()}
            from .task_timing import record_transition
            record_transition(value, previous, value["updated_at"])
            db.execute("UPDATE production_jobs SET status='failed',value=? WHERE id=? AND user_id=?",
                       (encoded(value), value["id"], user))

    def _resume_completed_production(self, user, remote):
        """Restore a paused local consumer when its original cloud result arrives."""
        if (remote["status"] != "succeeded" or not remote.get("requestId")
                or not (remote.get("result") or {}).get("assetId")
                or not getattr(self.app.state, "production_actions", None)):
            return
        row = self.store.one("SELECT value FROM production_jobs WHERE user_id=? AND status IN ('reconciliation_required','failed') "
                             "AND (id=? OR json_extract(value,'$._cloud_continuation.request_id')=?)",
                             (user, remote["requestId"], remote["requestId"]))
        if not row:
            return
        original = json.loads(row["value"])
        failure = original.get("error") or {}
        # Older clients dropped the SQLite code/trace and mislabeled a tracking
        # failure as a failed generation. Recover only a proven original result.
        legacy_database_failure = (original.get("status") == "failed"
            and failure.get("code") == "production_failed"
            and failure.get("message") == "制作未完成（OperationalError），请检查任务日志或运行设置")
        if (original.get("execution") == "cloud"
                and original.get("kind") in {"narration", "avatar"}
                and not original.get("cancel_requested")
                and (original.get("cloud_job_id") or original.get("remote_job_id")) == remote["id"]
                and all(original.get(key) in {None, remote["id"]} for key in ("cloud_job_id", "remote_job_id"))
                and (legacy_database_failure or failure.get("code") in {
                    "billing_confirmation_required", "billing_cost_pending", "reconciliation_required", "cloud_tracking_busy"})):
            self.app.state.production_actions.recover(user, original["id"])

    def get_job(self, user, job_id, archive=True, *, sync_production=True):
        remote = self.cloud.get_job(user, job_id)
        if remote["operation"] not in _LEGACY_OPERATIONS and not self._is_speech_job(user, remote):
            raise _failure(409, "generation_entry_required", "请在多场景形象中查看这项生成结果")
        result = self._decorate(user, remote, archive=archive)
        if sync_production:
            self._resume_completed_production(user, result)
        return result

    def list_jobs(self, user):
        result = []
        for job in self.cloud.list_jobs(user):
            if job["operation"] in _LEGACY_OPERATIONS or self._is_speech_job(user, job):
                decorated = self._decorate(user, job, archive=False)
                result.append(decorated)
                self._resume_completed_production(user, decorated)
        return result

    def context(self, user):
        speech_models=self.speech_models(user)
        points, capabilities = self.cloud.balance(user), self.cloud.capabilities(user)
        capabilities = {**capabilities, "speech": speech_profile("cloud", provider=capabilities.get("provider", ""))}
        tts = capabilities.get("operations", {}).get("tts", {})
        default_label = "IndexTTS2（默认）" if tts.get("defaultModel") == "rh-indextts2" else "云端声音模型"
        capabilities["speech_models"] = [{"model_code": "provider-default", "label": default_label,
                                            "enabled": capabilities.get("enabled", False) and capabilities.get("operations", {}).get("tts", {}).get("enabled", False),
                                            "requires_voice_clone": True, "speech": capabilities["speech"]},
                                           *speech_models]
        if "ordinaryEnabled" in tts:
            capabilities["speech_models"].insert(1, {"model_code": ORDINARY_SPEECH_MODEL, "label": "普通版",
                "enabled": capabilities.get("enabled", False) and tts["ordinaryEnabled"] is True,
                "requires_voice_clone": True, "speech": ordinary_speech_profile()})
        if capabilities.get("community"):
            capabilities["speech_models"][0]["requires_voice_clone"] = False
            if tts.get("indexAvailable") is False:
                capabilities["speech_models"][0].update(enabled=False,unavailable_reason="当前密钥未开通 IndexTTS2，请选择普通版或其他可用配音。")
            capabilities["speech_models"] = [m for m in capabilities["speech_models"] if m["model_code"]!="rh-indextts2"]
        jobs = self.list_jobs(user)
        remote = {voice["id"]: voice for voice in self.cloud.list_voices(user)}
        voices = []
        for row in self.store.all("SELECT value FROM cloud_workbench_voices WHERE user_id=?", (user,)):
            binding = json.loads(row["value"])
            try:
                current = self.lookup_voice(user, binding["voice_asset_id"])
            except CloudMediaError:
                continue
            if current == binding and binding["cloud_voice_id"] in remote and remote[binding["cloud_voice_id"]]["status"] == "ready":
                voices.append(binding)
        avatars = []
        for row in self.store.all("SELECT asset_id,sha256,value FROM cloud_workbench_registered_assets WHERE user_id=? AND kind IN ('avatar_video','avatar_image')", (user,)):
            try:
                snapshot = self._snapshot(self._asset(user, row["asset_id"], {"avatar", "avatar_image"}))
            except CloudMediaError:
                continue
            if snapshot["sha256"] == row["sha256"]:
                remote_asset = json.loads(row["value"])
                avatars.append({"avatar_asset_id": snapshot["id"], "cloud_asset_id": remote_asset["id"], "name": remote_asset["name"], "status": remote_asset["status"]})
        unresolved = []
        for item in self.cloud.unresolved_submissions(user):
            if item.get("operation") in _LEGACY_OPERATIONS:
                unresolved.append(item)
            elif item.get("operation") == "audio_generate":
                row = self.store.one("SELECT value FROM cloud_workbench_quotes WHERE user_id=? AND quote_id=?", (user, item.get("quote_id")))
                if row and row["value"]:
                    prepared = json.loads(row["value"])
                    if prepared["operation"] == "audio_generate":
                        unresolved.append({**item, "operation": "tts", "model_code": prepared["local"]["speech_controls"]["model_code"]})
        return {"user_id": user, "points": points, "capabilities": capabilities, "voices": voices, "avatars": avatars, "jobs": jobs,
                "unresolved_submissions": unresolved}

    def validate_production_quote(self, user, job, *, verify_files=True):
        quote_id = job.get("_quote_id") or job.get("quote_id")
        prepared = self.prepared_quote(user, quote_id)
        kind, inputs = job.get("kind"), job.get("_runner_inputs") or {}
        operation = {"narration": "tts", "avatar": "lip_sync"}.get(kind)
        if kind == "narration" and speech_values(inputs)["model_code"] not in {"provider-default", ORDINARY_SPEECH_MODEL}:
            operation = "audio_generate"
        shots = inputs.get("shots") or []
        if kind == "avatar" and len(shots) == 1:
            if prepared["operation"] == "economy_avatar":
                operation = "economy_avatar"
            elif shots[0].get("avatar", {}).get("kind") == "avatar_image":
                operation = "photo_avatar"
        if operation=="tts" and prepared["operation"]=="audio_generate" and getattr(self.cloud,"connections",None) is not None:
            operation="audio_generate"
        if prepared["operation"] != operation or _points(job.get("accepted_points", job.get("_accepted_points"))) != _points(prepared["quote"]["points"]):
            raise _failure(409, "quote_input_mismatch", "制作类型或确认积分与报价不一致，请重新获取报价")
        project = prepared.get("project")
        if (job.get("project_id") or job.get("creation_id")) and not project:
            raise _failure(409, "quote_input_mismatch", "稿件与本次费用预估不一致，请在当前项目重新获取预计积分")
        if project and (job.get("project_id") != project["project_id"] or job.get("creation_id") != project["creation_id"] or job.get("revision") != project["revision"] or (job.get("_source_hash") and job["_source_hash"] != project["source_hash"]) or inputs.get("text") != project["text"]):
            raise _failure(409, "quote_input_mismatch", "当前稿件与云端报价不一致，请重新获取报价")
        def same(actual, expected):
            if (not isinstance(actual, dict) or actual.get("id") != expected["id"] or actual.get("sha256") != expected["sha256"]
                    or actual.get("version", 1) != expected.get("version", 1)):
                raise _failure(409, "quote_input_mismatch", "制作素材与云端报价不一致，请重新获取报价")
            if expected.get("path") and os.path.normcase(os.path.normpath(actual.get("path", ""))) != os.path.normcase(os.path.normpath(expected["path"])):
                raise _failure(409, "quote_input_mismatch", "制作素材文件与云端报价不一致")
            if verify_files and expected.get("path") and _digest(Path(expected["path"])) != expected["sha256"]:
                raise _failure(409, "asset_changed", "报价素材已变化，请重新导入并获取报价")
        if kind == "narration":
            same(inputs.get("voice"), prepared["local"]["voice"])
            if inputs.get("text") != prepared["local"]["text"]:
                raise _failure(409, "quote_input_mismatch", "配音文本与云端报价不一致")
            expected = speech_values(prepared["local"].get("speech_controls", {}))
            if speech_values(inputs) != expected:
                raise _failure(409, "quote_input_mismatch", "声音模型或声音设置与本次费用预估不一致，请重新确认")
            emotion_audio = prepared["local"].get("emotion_audio")
            if emotion_audio:
                same(inputs.get("emotion_audio"), emotion_audio)
        else:
            shots = inputs.get("shots")
            if not isinstance(shots, list) or len(shots) != 1:
                raise _failure(400, "cloud_options_unsupported", "云端数字人暂时支持单形象完整配音")
            same(shots[0].get("avatar"), prepared["local"]["avatar"])
            same(inputs.get("audio"), prepared["local"]["audio"])
            duration = prepared["local"]["audio"].get("duration")
            if duration is None or abs(float(shots[0].get("duration", 0)) - float(duration)) > .05:
                raise _failure(409, "quote_input_mismatch", "镜头时长与报价的完整配音不一致")
        return prepared

    def _save_production_remote_id(self, user, local_job_id, remote_job_id):
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM production_jobs WHERE id=? AND user_id=?", (local_job_id, user)).fetchone()
            if row:
                current = json.loads(row["value"])
                current.update(cloud_job_id=remote_job_id, remote_job_id=remote_job_id)
                db.execute("UPDATE production_jobs SET value=? WHERE id=? AND user_id=?", (encoded(current), local_job_id, user))

    def render_production(self, user, job, directory: Path, stop, progress):
        try:
            from .production_cloud_recovery import request_binding, check_continuation
            request_id, quote_id, accepted_points = request_binding(job)
            state = self.cloud.request_state(user, request_id)
            recovering = bool(job.get("cloud_job_id") or job.get("remote_job_id") or (state and state["status"] != "rejected" and state["input_validated"]))
            # Compare immutable job/quote snapshots here. First-use filesystem
            # validation runs inside submit's durable member gate, before billing.
            prepared = self.validate_production_quote(user, job, verify_files=False)
            if stop.is_set():
                raise CloudTrackingCancelled("local_tracking_stopped", "本地已停止跟踪，云端任务保留", 409)
            if job.get("_cloud_continuation"):
                check_continuation(self, user, job)
                remote = self.submit(user, quote_id, accepted_points, request_id)
                if remote.get("requestId") != request_id:
                    raise _failure(409, "quote_input_mismatch", "续作结果与原请求不一致")
            elif state is None and (job.get("cloud_job_id") or job.get("remote_job_id")):
                remote = self.cloud.get_job(user, job.get("cloud_job_id") or job["remote_job_id"])
                if remote["requestId"] != job["id"] or _points(remote["points"]) != _points(prepared["quote"]["points"]):
                    raise _failure(409, "quote_input_mismatch", "已提交任务与当前制作内容不一致，请先核对原任务")
                with self.store.transaction() as db:
                    db.execute("INSERT INTO cloud_workbench_submissions VALUES(?,?,?,?) ON CONFLICT(user_id,request_id) DO UPDATE SET job_id=excluded.job_id", (user, job["id"], prepared["quote"]["id"], remote["id"]))
            else:
                remote = self.submit(user, prepared["quote"]["id"], job.get("accepted_points", job.get("_accepted_points")), job["id"], verify_files=not recovering)
            self._save_production_remote_id(user, job["id"], remote["id"])
            job.update(cloud_job_id=remote["id"], remote_job_id=remote["id"])
            def tracking(value):
                timing = value.get("timing") or {}
                parts = value.get("result") or {}
                if value["status"] in {"queued", "submitting", "running"} and parts.get("totalParts"):
                    completed, total = parts["completedParts"], parts["totalParts"]
                    message = f"已完成 {completed}/{total} 个片段"
                    message += "，正在查询等待较久的片段" if parts.get("slowParts") else "，正在准备完整视频" if completed == total else "，其余片段正在处理"
                    progress(message, 10 + 70 * completed // total)
                    return
                if timing.get("slow") and value["status"] in {"queued", "submitting", "running"}:
                    progress(f"云端等待已超过 {timing['warningMinutes']} 分钟，仍在查询原任务，请勿重复提交", 50)
                    return
                progress({"queued": "云端排队中", "submitting": "云端正在提交", "running": "云端处理中（含排队）", "succeeded": "云端生成完成，正在校验结果", "failed": "云端生成失败", "reconciliation_required": "云端任务待核对"}[value["status"]], {"queued": 5, "submitting": 10, "running": 50, "succeeded": 85}.get(value["status"], 50))
            remote = self.cloud.wait_job(user, remote["id"], tracking, stop)
            if remote["status"] == "reconciliation_required":
                raise MediaFailure("reconciliation_required", (remote.get("error") or {}).get("message") or "任务结果待确认，积分暂时冻结，请联系管理员核对")
            if remote["status"] != "succeeded":
                failure = remote.get("error") or {}
                if remote["status"] == "failed":
                    raise MediaFailure("cloud_generation_failed", failure.get("message", "云端生成未能完成，积分已退回，请重新生成"))
                raise _failure(400, failure.get("code", "cloud_generation_failed"), failure.get("message", "云端生成失败"))
            if job.get("_cloud_continuation") and (remote.get("result") or {}).get("sourceJobId") != job["_cloud_continuation"]["source_job_id"]:
                raise _failure(409, "quote_input_mismatch", "续作视频与原任务不一致，已保留原记录，请核对后继续")
            archive = self._archive(user, remote, prepared, stop)
            directory = Path(directory)
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / ("avatar.mp4" if job["kind"] == "avatar" else "narration" + Path(archive["path"]).suffix)
            temporary = directory / ("." + target.name + "." + uuid.uuid4().hex + ".part")
            try:
                with Path(archive["path"]).open("rb") as source, temporary.open("xb") as output:
                    while data := source.read(64 * 1024):
                        if stop.is_set():
                            raise CloudTrackingCancelled("local_tracking_stopped", "本地已停止跟踪，云端结果保留", 409)
                        output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
                if _digest(temporary, stop) != archive["sha256"]:
                    raise _failure(502, "invalid_output", "云端结果本地复制校验失败")
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
            progress("云端结果已验证并保存", 95)
            return {key: value for key, value in {**archive, "path": str(target.resolve()), "engine": "cloud", "execution": "cloud", "points": (remote.get("result") or {}).get("billing", {}).get("finalPoints", remote["points"]), "billing": (remote.get("result") or {}).get("billing"), "cloud_job_id": remote["id"], "remote_job_id": remote["id"]}.items() if key not in {"mtime_ns", "local_asset_id", "media_job_id"}}
        except (CloudAuthenticationError, CloudUnavailableError, CloudSubmissionUncertainError, CloudTrackingCancelled) as exc:
            raise MediaFailure("cloud_pending", exc.message) from None
        except CloudMediaError as exc:
            raise MediaFailure("cloud_pending" if exc.code == "cloud_tracking_timeout" else exc.code, exc.message) from None
        except OSError:
            raise MediaFailure("cloud_archive_failed", "无法保存云端结果，请检查工作目录磁盘空间；云端任务保留") from None

    def file(self, user, job_id):
        self.get_job(user, job_id)
        row = self.store.one("SELECT value FROM cloud_workbench_archives WHERE user_id=? AND job_id=?", (user, job_id))
        if not row:
            raise _failure(409, "result_not_ready", "云端结果尚未生成或不含可下载媒体")
        value = json.loads(row["value"])
        path = Path(value["path"]).resolve()
        roots = (Path(self.app.state.media.root).resolve(), (self.app.state.settings.data_dir / "cloud-media").resolve())
        if not any(path.is_relative_to(root) for root in roots) or not path.is_file():
            raise _failure(404, "not_found", "云端结果本地文件不存在")
        return FileResponse(path, media_type=value["mime"], filename=path.name)


def create_cloud_media_router(app, authenticated, error):
    router = APIRouter(prefix="/api/cloud-media")
    helper = CloudWorkbench(app)
    app.state.cloud_workbench = helper
    def user(auth):
        return str(auth["user"]["id"])
    def run(action):
        try:
            return action()
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None
    @router.get("/balance")
    def balance(auth=Depends(authenticated)):
        return run(lambda: helper.cloud.balance(user(auth)))
    @router.get("/context")
    def context(auth=Depends(authenticated)):
        return run(lambda: helper.context(user(auth)))
    from .cloud_quote_preparations import QuotePreparations
    preparations = QuotePreparations(helper, error)
    app.state.cloud_quote_preparations = preparations
    @router.post("/quotes/preparations")
    def quote_preparation(body: CloudQuoteInput, auth=Depends(authenticated)):
        return {"preparation": preparations.start(user(auth), body)}
    @router.get("/quotes/preparations/{identifier}")
    def quote_preparation_get(identifier: str, auth=Depends(authenticated)):
        return {"preparation": preparations.read(user(auth), identifier)}
    @router.post("/asset-preparations")
    def asset_preparation(body: CloudAssetRegistrationInput, auth=Depends(authenticated)):
        return {"preparation": preparations.start(user(auth), body, asset=True)}
    @router.get("/asset-preparations/{identifier}")
    def asset_preparation_get(identifier: str, auth=Depends(authenticated)):
        return {"preparation": preparations.read(user(auth), identifier)}
    @router.post("/asset-preparations/{identifier}/{action}")
    @router.post("/quotes/preparations/{identifier}/{action}")
    def preparation_control(identifier: str, action: str, auth=Depends(authenticated)):
        if action not in {"pause", "resume", "cancel"}:
            raise error(400, "invalid_request", "素材准备操作无效")
        return run(lambda: {"preparation": preparations.control(user(auth), identifier, action)})
    @router.post("/quotes")
    def quote(body: CloudQuoteInput, auth=Depends(authenticated)):
        return run(lambda: {"quote": helper.prepare_quote(user(auth), body)})
    @router.post("/assets/register")
    def register(body: CloudAssetRegistrationInput, auth=Depends(authenticated)):
        return run(lambda: {"asset": helper.register_asset(user(auth), body.asset_id, body.kind, body.request_id)})
    @router.post("/jobs")
    def submit(body: CloudJobInput, auth=Depends(authenticated)):
        return run(lambda: {"job": helper.submit(user(auth), body.quote_id, body.accepted_points, body.request_id)})
    @router.get("/jobs")
    def jobs(auth=Depends(authenticated)):
        return run(lambda: {"items": helper.list_jobs(user(auth))})
    @router.get("/jobs/{job_id}/download-progress")
    def download_progress(job_id: str, auth=Depends(authenticated)):
        return run(lambda: {"progress": helper.archive_progress(user(auth), job_id)})
    @router.post("/submissions/{request_id}/recover")
    def recover(request_id: str, auth=Depends(authenticated)):
        return run(lambda: {"job": helper.recover_submission(user(auth), request_id)})
    @router.post("/jobs/{job_id}/confirm-billing")
    def confirm_billing(job_id: str, body: CloudBillingInput, auth=Depends(authenticated)):
        uid = user(auth)
        result = run(lambda: helper.cloud.confirm_billing(uid, job_id, body.accepted_points))
        request = result.get("requestId")
        if request and app.state.store.one("SELECT id FROM production_jobs WHERE user_id=? AND id=?", (uid, request)):
            app.state.production_actions.recover(uid, request)
        return {"job": result}
    @router.get("/jobs/{job_id}")
    def job(job_id: str, auth=Depends(authenticated)):
        return run(lambda: {"job": helper.get_job(user(auth), job_id)})
    @router.post("/jobs/{job_id}/avatar-template")
    def save_template(job_id: str, body: CloudTemplateInput, auth=Depends(authenticated)):
        return run(lambda: {"asset": helper.save_template(user(auth), job_id, body.name)})
    @router.post("/jobs/{job_id}/retry-assembly")
    def retry_assembly(job_id: str, auth=Depends(authenticated)):
        uid = user(auth)
        result = run(lambda: helper.cloud.retry_assembly(uid, job_id))
        request = result.get("requestId")
        if request and app.state.store.one("SELECT id FROM production_jobs WHERE user_id=? AND id=?", (uid, request)):
            app.state.production_actions.recover(uid, request)
        return {"job": helper._decorate(uid, result, archive=False)}
    @router.post("/jobs/{job_id}/retry-photo-quote")
    def retry_photo_quote(job_id: str, body: CloudPhotoRetryInput, auth=Depends(authenticated)):
        return run(lambda: {"quote": helper.prepare_photo_retry(user(auth), job_id, body.request_id)})
    @file_route(router, app, "/jobs/{job_id}/file")
    def file(job_id: str, auth=Depends(authenticated)):
        return run(lambda: helper.file(user(auth), job_id))
    return router
