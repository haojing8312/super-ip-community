"""Account-scoped local media assets and durable, serial digital-human jobs."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Literal
from urllib.parse import unquote
import uuid

from fastapi import APIRouter, Depends, Query, Request
from .business_number_store import assign_number
from .local_files import file_route

from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from pydantic import Field, field_validator, model_validator

from .ip_profile import StrictInput, encoded
from .media_runner import MediaFailure, probe_media, run_easegen, verify_video_decode
from .media_resources import media_execution_slot
from .dependency_source_policy import defaults as default_dependency_sources


IMPORT_LIMITS = {"avatar_image": 20 * 1024 * 1024, "voice": 50 * 1024 * 1024, "avatar": 500 * 1024 * 1024,
    "reference_video": 500 * 1024 * 1024, "reference_audio": 500 * 1024 * 1024}
LOCAL_SOURCE_EXTENSIONS = {".mp4", ".mov", ".webm", ".mp3", ".wav", ".m4a", ".flac"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".webm"}


def now():
    return datetime.now(timezone.utc).isoformat()


def register_managed_reference_video(db, user, path, info, *, name, source, kind="reference_video"):
    """Register a verified, application-managed download in the normal asset catalog.

    The caller owns the transaction and has already probed the file. Keeping this
    insert in that transaction also makes the VideoSource and asset appear together.
    """
    target = Path(path).resolve()
    if kind not in ("reference_video", "reference_audio"):
        raise MediaFailure("invalid_asset", "参考素材类型无效")
    if not target.is_file() or not info.get("has_audio" if kind == "reference_audio" else "has_video") or not info.get("duration", 0):
        raise MediaFailure("invalid_asset", "参考文件未通过音视频校验")
    stat = target.stat()
    if stat.st_size <= 0 or stat.st_size > IMPORT_LIMITS["reference_video"]:
        raise MediaFailure("invalid_asset", "下载文件大小不符合参考视频要求")
    value = {"id": str(uuid.uuid4()), "version": 1, "kind": kind,
        "name": (name or "抖音参考视频")[:200], "path": str(target), "notes": "",
        **info, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
        "source": source, "created_at": now(), "updated_at": now()}
    db.execute("INSERT INTO media_assets(id,user_id,value) VALUES(?,?,?)",
        (value["id"], user, encoded(value)))
    return value


def is_managed_download_asset(value):
    source = value.get("source")
    return isinstance(source, dict) and bool(source.get("download_job_id"))


class MediaConfig(StrictInput):
    execution: Literal["cloud", "local"] = "cloud"
    skill_root: str = ""
    python_executable: str = ""
    tts_root: str = ""
    tts_python: str = ""
    tts_model_dir: str = ""
    dh_engine_root: str = ""
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    render_browser: str = ""
    asr_python: str = ""
    asr_model_dir: str = ""
    align_python: str = ""
    align_model_dir: str = ""
    alignment_model: str = ""
    default_avatar_id: str = ""
    default_voice_id: str = ""
    dependency_sources: dict = Field(default_factory=default_dependency_sources)

    @field_validator('dependency_sources')
    @classmethod
    def dependency_policy(cls,value):
        from .dependency_source_policy import validate
        return validate(value)


class AssetInput(StrictInput):
    kind: Literal["avatar", "avatar_image", "voice", "reference_video", "reference_audio"]
    name: str = Field(min_length=1, max_length=200)
    path: str = Field(min_length=1)
    notes: str = ""

    @field_validator("name", "path")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value.strip()


class AssetUpdate(AssetInput):
    expected_version: int = Field(ge=1)


class MediaAvatarShot(StrictInput):
    avatar_id: str = Field(min_length=1, max_length=256)
    duration: float | None = Field(default=None, ge=.25, allow_inf_nan=False)

    @field_validator("avatar_id")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value


class MediaJobInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    avatar_id: str = Field(min_length=1)
    voice_id: str = Field(min_length=1)
    script: str = Field(min_length=1, max_length=12000)
    creation_id: str | None = None
    revision: int | None = Field(default=None, ge=1)
    parent_job_id: str | None = Field(default=None, min_length=1)
    shots: list[MediaAvatarShot] | None = Field(default=None, min_length=1, max_length=32)

    @field_validator("request_id", "avatar_id", "voice_id", "script")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value

    @model_validator(mode="after")
    def linked_revision(self):
        if (self.creation_id is None) != (self.revision is None):
            raise ValueError("creation and revision must be supplied together")
        if self.shots and self.shots[0].avatar_id != self.avatar_id:
            raise ValueError("主要形象需要与第一个镜头一致")
        return self


class MediaResultInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=200)
    output_path: str = Field(min_length=1)
    script: str = Field(default="", max_length=12000)
    source_skill: str = Field(default="external-video", min_length=1, max_length=200)
    avatar_id: str | None = Field(default=None, min_length=1)
    voice_id: str | None = Field(default=None, min_length=1)
    creation_id: str | None = Field(default=None, min_length=1)
    revision: int | None = Field(default=None, ge=1)
    parent_job_id: str | None = Field(default=None, min_length=1)
    handoff_id: str | None = Field(default=None, min_length=1)

    @field_validator("request_id", "title", "output_path", "source_skill")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value

    @model_validator(mode="after")
    def linked_revision(self):
        if (self.creation_id is None) != (self.revision is None):
            raise ValueError("creation and revision must be supplied together")
        return self


def load_config(store, user):
    row = store.one("SELECT value FROM media_config WHERE user_id=?", (user,))
    defaults = {key: os.environ.get("SUPERIP_MEDIA_" + key.upper(), field.get_default(call_default_factory=True))
        for key, field in MediaConfig.model_fields.items()}
    result = {**defaults, **(json.loads(row["value"]) if row else {})}
    service = getattr(store, "cloud_speech", None)
    if service is not None:
        result.update(service.config(user))
    return result


def public_job(value):
    result = {key: item for key, item in value.items() if not key.startswith("_") and key not in ("config", "output_path", "payload")}
    result.setdefault("origin", "workbench_runtime")
    result.setdefault("title", value.get("script", "").strip()[:40] or "数字人视频")
    result.setdefault("source_skill", None)
    result.setdefault("parent_job_id", None)
    result.setdefault("handoff_id", None)
    result["file_url"] = f"/api/media/jobs/{value['id']}/file" if value["status"] == "succeeded" else None
    return result


class MediaManager:
    def __init__(self, store, data_dir, runner=None, probe=None):
        self.store, self.root = store, (Path(data_dir) / "media").resolve()
        self.runner, self.probe = runner or run_easegen, probe or probe_media
        self.stop = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="superip-media")
        self.interrupt_unfinished("服务已重启，请创建新的生成任务")

    def interrupt_unfinished(self, message):
        with self.store.transaction() as db:
            for row in db.execute("SELECT id,value FROM media_jobs WHERE status IN ('queued','running')").fetchall():
                value = json.loads(row["value"])
                previous = dict(value)
                value.update(status="interrupted", stage="任务中断", updated_at=now(),
                    error={"code": "interrupted", "message": message})
                from .task_timing import record_transition
                record_transition(value, previous, value["updated_at"])
                db.execute("UPDATE media_jobs SET status='interrupted',value=? WHERE id=?", (encoded(value), row["id"]))

    def shutdown(self):
        self.stop.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.interrupt_unfinished("服务已退出，请创建新的生成任务")

    def update(self, jid, **changes):
        with self.store.transaction() as db:
            row = db.execute("SELECT value,status FROM media_jobs WHERE id=?", (jid,)).fetchone()
            if row is None or row["status"] not in ("queued", "running"):
                return
            value = json.loads(row["value"])
            previous = dict(value)
            value.update(**changes, updated_at=now())
            from .task_timing import record_transition
            record_transition(value, previous, value["updated_at"])
            db.execute("UPDATE media_jobs SET status=?,value=? WHERE id=?", (value["status"], encoded(value), jid))

    def submit(self, value):
        self.pool.submit(self.execute, value)

    def execute(self, value):
        jid = value["id"]
        if self.stop.is_set():
            return
        self.update(jid, status="running", stage="准备素材")
        jobdir = self.root / jid
        try:
            jobdir.mkdir(parents=True, exist_ok=False)
            def progress(number, stage):
                self.update(jid, progress=max(0, min(99, int(number))), stage=stage)
            with media_execution_slot(self.stop, on_wait=lambda: progress(0, "等待制作资源")):
                output = Path(self.runner(value["config"], value, jobdir, progress, self.stop)).resolve()
            if output != (jobdir / "final.mp4").resolve() or not output.is_file():
                raise MediaFailure("invalid_output", "运行器没有返回任务目录内的 final.mp4")
            info = self.probe(str(output), value["config"]["ffprobe"])
            if not info.get("has_audio") or not info.get("has_video"):
                raise MediaFailure("invalid_output", "成片缺少有效声音或画面")
            if self.stop.is_set():
                raise MediaFailure("interrupted", "服务已退出，任务中断")
            self.update(jid, status="succeeded", stage="已完成", progress=100,
                output_path=str(output), output_metadata=info, error=None,
                **({"shots": value["_resolved_shots"]} if value.get("_resolved_shots") else {}))
        except MediaFailure as exc:
            self.update(jid, status="interrupted" if exc.code in {"interrupted", "cancelled"} else "failed",
                stage="任务中断" if exc.code in {"interrupted", "cancelled"} else "生成失败", error={"code": exc.code, "message": exc.message})
        except Exception as exc:
            self.update(jid, status="failed", stage="生成失败", error={"code": "media_failed",
                "message": f"媒体处理失败（{type(exc).__name__}），请检查运行设置及任务日志"})


def create_media_router(app, authenticated, error):
    router = APIRouter(prefix="/api/media")

    def uid(auth):
        return str(auth["user"]["id"])

    def asset_by_id(asset_id, user, db=None):
        if db is None:
            row = app.state.store.one("SELECT value FROM media_assets WHERE id=? AND user_id=?", (asset_id, user))
        else:
            row = db.execute("SELECT value FROM media_assets WHERE id=? AND user_id=?", (asset_id, user)).fetchone()
        if row is None:
            raise error(404, "not_found", "素材不存在")
        return json.loads(row["value"])

    def inspect_asset(body, user, verify_audio_content=False):
        config = load_config(app.state.store, user)
        try:
            path = Path(body.path).expanduser()
            if not path.is_absolute() or not path.is_file():
                raise MediaFailure("invalid_asset", "请选择存在的本地音视频文件（绝对路径）")
            path = path.resolve()
            if body.kind == "avatar_image":
                from .photo_assets import inspect_portrait
                info = inspect_portrait(path)
            else:
                try:
                    info = None if verify_audio_content else app.state.media.probe(str(path), config["ffprobe"])
                except MediaFailure as exc:
                    if body.kind not in {"voice", "reference_audio"} or exc.code != "invalid_asset":
                        raise
                    info = None
                if info is None:
                    from .voice_sample_audio import inspect_audio_source
                    info = inspect_audio_source(path, config, app.state.media.root / "audio-inspection")
            expected = "has_audio" if body.kind in ("voice", "reference_audio") else "has_video"
            if body.kind != "avatar_image" and (not info.get(expected) or info.get("duration", 0) <= 0):
                raise MediaFailure("invalid_asset", "所选文件不包含该素材类型需要的有效音视频流")
            stat = path.stat()
            return {"kind": body.kind, "name": body.name, "path": str(path), "notes": body.notes,
                **info, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from None
        except OSError:
            raise error(400, "invalid_asset", "无法读取素材文件") from None

    @router.get("/config")
    def config_get(auth=Depends(authenticated)):
        from .production_avatar import supported_capabilities
        config = load_config(app.state.store, uid(auth))
        avatar = supported_capabilities(config)
        avatar["available"] = avatar["configured"]
        return {"config": {key: config[key] for key in MediaConfig.model_fields}, "capabilities": {"avatar": avatar}}

    @router.put("/config")
    def config_put(body: MediaConfig, auth=Depends(authenticated)):
        user = uid(auth)
        # Older clients only save runtime paths; preserve the saved generation mode.
        if "execution" not in body.model_fields_set:
            body.execution = load_config(app.state.store, user)["execution"]
        if 'dependency_sources' not in body.model_fields_set:
            body.dependency_sources=load_config(app.state.store,user)['dependency_sources']
        for key, kind in (("default_avatar_id", "avatar"), ("default_voice_id", "voice")):
            if getattr(body, key) and asset_by_id(getattr(body, key), user)["kind"] != kind:
                raise error(400, "invalid_asset", "默认素材类型不匹配")
        with app.state.store.transaction() as db:
            db.execute("INSERT INTO media_config VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value",
                (user, encoded(body.model_dump())))
        return {"config": body.model_dump()}

    @router.get("/assets")
    def assets_get(auth=Depends(authenticated)):
        from .production_asset_catalog import list_assets
        with app.state.store.transaction() as db:
            return {"items": list_assets(db, uid(auth), include_extra=False, include_path=True)}

    @router.post("/assets")
    def asset_create(body: AssetInput, auth=Depends(authenticated)):
        user = uid(auth)
        value = {**inspect_asset(body, user), "id": str(uuid.uuid4()), "version": 1, "created_at": now(), "updated_at": now()}
        with app.state.store.transaction() as db:
            db.execute("INSERT INTO media_assets VALUES(?,?,?)", (value["id"], user, encoded(value)))
        return {"asset": value}

    @router.post("/import")
    async def asset_import(request: Request, kind: Literal["avatar", "avatar_image", "voice", "reference_video", "reference_audio"],
            name: str = Query(min_length=1, max_length=200), notes: str = "",
            asset_id: str | None = None, expected_version: int | None = Query(default=None, ge=1),
            expected_user_id: str | None = None,
            auth=Depends(authenticated)):
        user = uid(auth)
        if expected_user_id is not None and expected_user_id != user:
            raise error(409, "session_changed", "登录状态已变化，请刷新后重试")
        if not name.strip():
            raise error(400, "invalid_asset", "请填写素材名称")
        if (asset_id is None) != (expected_version is None):
            raise error(400, "invalid_asset", "替换素材需同时提供素材编号和版本")
        if asset_id is not None:
            old = asset_by_id(asset_id, user)
            if is_managed_download_asset(old):
                raise error(409, "managed_video", "下载视频请在视频来源中清理本机文件")
            if old["version"] != expected_version:
                raise error(409, "version_conflict", "素材已更新，请刷新后重试")
        try:
            filename = unquote(request.headers.get("x-filename", ""), errors="strict")
        except UnicodeError:
            raise error(400, "invalid_asset", "文件名编码无效") from None
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
        suffix = Path(filename).suffix.lower()
        allowed = ({".jpg", ".jpeg", ".png", ".webp"} if kind == "avatar_image" else AUDIO_EXTENSIONS | VIDEO_EXTENSIONS if kind == "reference_audio"
                   else AUDIO_EXTENSIONS if kind == "voice" else VIDEO_EXTENSIONS)
        mime = request.headers.get("content-type", "application/octet-stream").split(";", 1)[0].strip().lower()
        accepted_mime = mime.startswith(("audio/", "video/")) if kind == "reference_audio" else mime.startswith("image/" if kind == "avatar_image" else "audio/" if kind == "voice" else "video/")
        audio_content_check = kind in {"voice", "reference_audio"} and (
            suffix not in allowed or not (mime == "application/octet-stream" or accepted_mime))
        if kind not in {"voice", "reference_audio"} and (suffix not in allowed or not (mime == "application/octet-stream" or accepted_mime)):
            raise error(400, "invalid_asset", "请选择支持的声音或视频文件")
        limit = IMPORT_LIMITS[kind]
        too_large = lambda: error(413, "file_too_large", f"文件超过 {limit // (1024 * 1024)} MB 大小限制")
        length = request.headers.get("content-length")
        if length is not None:
            try:
                declared_size = int(length)
                if declared_size < 0:
                    raise ValueError()
            except ValueError:
                raise error(400, "invalid_asset", "文件大小无效") from None
            if declared_size > limit:
                raise too_large()
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(filename).stem).strip(" .")[:100]
        directory = app.state.media.root / "imports" / str(uuid.uuid4())
        target = directory / ("upload-" + (stem or "media") + suffix)
        saved = False
        owned = False
        try:
            directory.mkdir(parents=True, exist_ok=False)
            owned = True
            size = 0
            with target.open("xb") as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise too_large()
                    output.write(chunk)
            if not size:
                raise error(400, "invalid_asset", "文件内容为空")
            body = AssetInput(kind=kind, name=name, path=str(target), notes=notes)
            inspected = await run_in_threadpool(inspect_asset, body, user, audio_content_check)
            # Recheck ownership and version after streaming/probing, within the write transaction.
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                if asset_id is not None:
                    old = asset_by_id(asset_id, user, db)
                    if is_managed_download_asset(old):
                        raise error(409, "managed_video", "下载视频请在视频来源中清理本机文件")
                    if old["version"] != expected_version:
                        raise error(409, "version_conflict", "素材已更新，请刷新后重试")
                    value = {**old, **inspected, "version": old["version"] + 1, "updated_at": now()}
                    db.execute("UPDATE media_assets SET value=? WHERE id=? AND user_id=?",
                        (encoded(value), asset_id, user))
                else:
                    value = {**inspected, "id": str(uuid.uuid4()), "version": 1,
                        "created_at": now(), "updated_at": now()}
                    db.execute("INSERT INTO media_assets VALUES(?,?,?)", (value["id"], user, encoded(value)))
            saved = True
            return {"asset": value}
        except ClientDisconnect:
            raise error(400, "upload_cancelled", "文件导入已取消") from None
        except OSError:
            raise error(400, "invalid_asset", "无法保存素材文件") from None
        finally:
            if owned and not saved:
                target.unlink(missing_ok=True)
                directory.rmdir()

    @router.put("/assets/{asset_id}")
    def asset_update(asset_id: str, body: AssetUpdate, auth=Depends(authenticated)):
        user = uid(auth)
        inspected = inspect_asset(body, user)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = asset_by_id(asset_id, user, db)
            if is_managed_download_asset(old):
                raise error(409, "managed_video", "下载视频请在视频来源中清理本机文件")
            if old["version"] != body.expected_version:
                raise error(409, "version_conflict", "素材已更新，请刷新后重试")
            value = {**old, **inspected, "version": old["version"] + 1, "updated_at": now()}
            db.execute("UPDATE media_assets SET value=? WHERE id=?", (encoded(value), asset_id))
        return {"asset": value}

    @router.delete("/assets/{asset_id}")
    def asset_delete(asset_id: str, auth=Depends(authenticated)):
        user = uid(auth)
        with app.state.store.transaction() as db:
            old = asset_by_id(asset_id, user, db)
            if is_managed_download_asset(old):
                raise error(409, "managed_video", "下载视频请在视频来源中清理本机文件")
            db.execute("DELETE FROM media_assets WHERE id=? AND user_id=?", (asset_id, user))
            row = db.execute("SELECT value FROM media_config WHERE user_id=?", (user,)).fetchone()
            if row:
                config = json.loads(row["value"])
                for key in ("default_avatar_id", "default_voice_id"):
                    if config.get(key) == asset_id:
                        config[key] = ""
                db.execute("UPDATE media_config SET value=? WHERE user_id=?", (encoded(config), user))
        if isinstance(old.get("source"), dict) and old["source"].get("kind") == "material_catalog":
            # The catalog owns only its uploaded source. This entry owns a separate
            # project-ready copy; its persisted cleanup debt survives a Windows
            # preview keeping the file open until the next attempt or restart.
            from .material_catalog import cleanup_catalog_files
            try:
                cleanup_catalog_files(app, recover_in_progress=False)
            except Exception:
                pass  # The ready-use row remains durable for startup recovery.
        return Response(status_code=204)

    @file_route(router, app, "/assets/{asset_id}/file")
    def asset_file(asset_id: str, auth=Depends(authenticated)):
        value = asset_by_id(asset_id, uid(auth))
        if not Path(value["path"]).is_file():
            raise error(404, "not_found", "素材文件已移动或删除")
        return FileResponse(value["path"])

    @router.get("/context")
    def context_get(creation_id: str | None = None, revision: int | None = Query(default=None, ge=1), auth=Depends(authenticated)):
        user = uid(auth)
        config = load_config(app.state.store, user)
        creation_context = None
        if (creation_id is None) != (revision is None):
            raise error(400, "invalid_request", "稿件与确认版本须同时提供")
        if creation_id:
            row = app.state.store.one("SELECT value FROM creations WHERE id=? AND user_id=?", (creation_id, user))
            if row is None:
                raise error(404, "not_found", "创作内容不存在")
            creation = json.loads(row["value"])
            if creation["format"] != "script" or creation["approved_revision"] != revision:
                raise error(409, "revision_not_approved", "请使用已确认的口播稿版本")
            row = app.state.store.one("SELECT value FROM creation_revisions WHERE creation_id=? AND number=?", (creation_id, revision))
            if row is None:
                raise error(404, "not_found", "确认稿版本不存在")
            draft = json.loads(row["value"])
            creation_context = {"id": creation_id, "title": draft.get("title", creation.get("title", "口播稿")),
                "revision": revision, "script": draft["body"]}
        return {"creation": creation_context, "assets": [json.loads(row["value"]) for row in app.state.store.all(
            "SELECT value FROM media_assets WHERE user_id=? ORDER BY rowid DESC", (user,))],
            "default_avatar_id": config["default_avatar_id"], "default_voice_id": config["default_voice_id"]}

    def validate_links(body, user, db):
        if body.parent_job_id and db.execute("SELECT id FROM media_jobs WHERE id=? AND user_id=?",
                (body.parent_job_id, user)).fetchone() is None:
            raise error(404, "not_found", "原作品不存在")
        if body.creation_id:
            row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (body.creation_id, user)).fetchone()
            if row is None:
                raise error(404, "not_found", "创作内容不存在")
            creation = json.loads(row["value"])
            if creation["format"] != "script" or creation["approved_revision"] != body.revision:
                raise error(409, "revision_not_approved", "请使用已确认的口播稿版本")
            row = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? AND number=?", (body.creation_id, body.revision)).fetchone()
            if row is None or json.loads(row["value"])["body"] != body.script:
                raise error(409, "revision_mismatch", "口播文字与已确认版本不一致，请重新读取")
            return json.loads(row["value"]).get("title") or creation.get("title")
        return None

    @router.post("/results")
    def result_import(body: MediaResultInput, auth=Depends(authenticated)):
        return result_import_owned(uid(auth), body)

    def result_import_owned(user, body, origin="workbuddy_skill"):
        if origin not in {"workbuddy_skill", "reference_adaptation"}:
            raise error(400, "invalid_origin", "成片来源不可用")
        excluded = {"request_id"} | ({"handoff_id"} if body.handoff_id is None else set())
        payload = encoded({"origin": origin, **body.model_dump(exclude=excluded)})
        jobdir = None
        committed = False

        def check_request(db):
            old = db.execute("SELECT value,payload FROM media_jobs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "该请求编号已用于另一条生成任务")
                return json.loads(old["value"]), None
            validate_links(body, user, db)
            if body.handoff_id:
                from .media_handoff import validate_result_against_handoff
                validate_result_against_handoff(db, user, body.handoff_id, body, error)
            snapshots = {"avatar": None, "voice": None}
            for kind in snapshots:
                asset_id = getattr(body, kind + "_id")
                if asset_id:
                    item = asset_by_id(asset_id, user, db)
                    if item["kind"] != kind:
                        raise error(400, "invalid_asset", "请选择匹配的形象与声音素材")
                    snapshots[kind] = item
            return None, snapshots

        try:
            with app.state.store.transaction() as db:
                old, _ = check_request(db)
                if old:
                    return {"job": public_job(old)}
            # Copy and full decode happen outside the shared database transaction/lock.
            config = load_config(app.state.store, user)
            source = Path(body.output_path).expanduser()
            if not source.is_absolute() or not source.is_file() or source.suffix.lower() != ".mp4":
                raise error(400, "invalid_output", "请选择本机已生成的 MP4 成片")
            jid = str(uuid.uuid4())
            candidate = app.state.media.root / jid
            candidate.mkdir(parents=True, exist_ok=False)
            jobdir = candidate  # Cleanup owns only directories successfully created by this request.
            target = jobdir / "final.mp4"
            shutil.copyfile(source, target)
            metadata = app.state.media.probe(str(target), config["ffprobe"])
            if not metadata.get("has_video") or not metadata.get("has_audio"):
                raise error(400, "invalid_output", "成片缺少有效声音或画面")
            verify_video_decode(target, config["ffmpeg"])
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                old, snapshots = check_request(db)
                if old:
                    return {"job": public_job(old)}
                value = {"id": jid, "request_id": body.request_id, **snapshots, "script": body.script,
                    "creation_id": body.creation_id, "revision": body.revision, "parent_job_id": body.parent_job_id,
                    "handoff_id": body.handoff_id,
                    "origin": origin, "title": body.title, "source_skill": body.source_skill,
                    "status": "succeeded", "progress": 100, "stage": "已完成", "error": None,
                    "created_at": now(), "updated_at": now(), "output_path": str(target), "output_metadata": metadata}
                if body.handoff_id:
                    from .media_handoff import handoff_value
                    handoff = handoff_value(db, user, body.handoff_id, error)
                    if handoff["snapshot"].get("shots"):
                        value["shots"] = [{"avatar_id": shot["avatar_id"]} for shot in handoff["snapshot"]["shots"]]
                assign_number(db, "media_jobs", user, value)
                db.execute("INSERT INTO media_jobs VALUES(?,?,?,?,?,?)", (jid, user, body.request_id, payload, "succeeded", encoded(value)))
                if body.handoff_id:
                    from .media_handoff import complete_handoff
                    complete_handoff(db, user, body.handoff_id, jid, error)
            committed = True
            return {"job": public_job(value)}
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from exc
        except OSError as exc:
            raise error(400, "import_failed", "无法读取或保存成片，请检查文件位置和磁盘空间") from exc
        finally:
            # Also remove a losing concurrent replay's private copy. Never touch its winning job or source.
            if jobdir is not None and not committed:
                shutil.rmtree(jobdir, ignore_errors=True)

    @router.get("/jobs")
    def jobs_get(auth=Depends(authenticated)):
        return {"items": [public_job(json.loads(row["value"])) for row in app.state.store.all(
            "SELECT value FROM media_jobs WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (uid(auth),))]}

    def job_by_id(job_id, user):
        row = app.state.store.one("SELECT value FROM media_jobs WHERE id=? AND user_id=?", (job_id, user))
        if row is None:
            raise error(404, "not_found", "生成任务不存在")
        return json.loads(row["value"])

    @router.get("/jobs/{job_id}")
    def job_get(job_id: str, auth=Depends(authenticated)):
        return {"job": public_job(job_by_id(job_id, uid(auth)))}

    @router.post("/jobs")
    def job_create(body: MediaJobInput, auth=Depends(authenticated)):
        user = uid(auth)
        payload = encoded(body.model_dump(exclude={"request_id"} | ({"parent_job_id"} if body.parent_job_id is None else set()) | ({"shots"} if body.shots is None else set())))
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT value,payload FROM media_jobs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "该请求编号已用于另一条生成任务")
                return {"job": public_job(json.loads(old["value"]))}
            raise error(410, "local_speech_retired", "旧版本机配音与视频生成已停止支持；历史结果仍可使用。请在云端制作中重新确认生成。")

    @file_route(router, app, "/jobs/{job_id}/file")
    def job_file(job_id: str, auth=Depends(authenticated)):
        value = job_by_id(job_id, uid(auth))
        if value["status"] != "succeeded":
            raise error(409, "not_ready", "成片尚未生成完成")
        from .media_files import media_output_path
        expected = media_output_path(app.state.media.root, value)
        if expected is None:
            raise error(404, "not_found", "成片文件不存在")
        return FileResponse(expected, media_type="video/mp4")

    app.state.media_result_import = lambda user, payload, origin="workbuddy_skill": result_import_owned(user, MediaResultInput.model_validate(payload), origin)
    return router
