"""Stream local audio/video into the existing source and ASR lifecycle."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
from pathlib import Path
import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from .business_number_store import assign_number
from .ip_profile import encoded
from .media import LOCAL_SOURCE_EXTENSIONS, load_config, now, register_managed_reference_video
from .media_runner import MediaFailure
from .video_download import DownloadFailure


MAX_IMPORT_BYTES = 500 * 1024 * 1024


def create_video_import_router(app, authenticated, error):
    router = APIRouter(prefix="/api/media")

    @router.post("/video-imports")
    async def upload(request: Request, request_id: str = Query(min_length=1, max_length=128),
                     filename: str = Query(min_length=1, max_length=255), origin_project_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
                     allow_silent: bool = False, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        if not request_id.strip():
            raise error(400, "invalid_request", "导入请求编号不能为空")
        # The display filename never becomes a filesystem path.
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
        if not filename or any(ord(c) < 32 for c in filename):
            raise error(400, "invalid_filename", "文件名无效")
        suffix = Path(filename).suffix.lower()
        if suffix not in LOCAL_SOURCE_EXTENSIONS:
            raise error(400, "unsupported_media", "请选择 MP4、MOV、WebM、MP3、WAV、M4A 或 FLAC 文件")
        declared = request.headers.get("content-length")
        if declared is not None:
            try:
                declared = int(declared)
                if declared < 0:
                    raise ValueError()
            except ValueError:
                raise error(400, "invalid_size", "文件大小无效") from None
            if declared > MAX_IMPORT_BYTES:
                raise error(413, "file_too_large", "文件不能超过 500 MB")
        manager = app.state.video_downloads
        try:
            manager.verify_origin(user, origin_project_id)
        except DownloadFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None
        stamp = app.state.local_agent_session_stamp()
        payload = {"origin": "local", "filename": filename, "sha256": None}
        if allow_silent:
            payload["allow_silent"] = True
        if origin_project_id:
            payload["origin_project_id"] = origin_project_id
        replay = None
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT id,payload,status FROM video_download_jobs WHERE user_id=? AND request_id=?",
                               (user, request_id)).fetchone()
            if prior:
                old_payload = json.loads(prior["payload"])
                if old_payload.get("origin") != "local" or old_payload.get("filename") != filename or old_payload.get("origin_project_id") != origin_project_id or old_payload.get("allow_silent", False) != allow_silent:
                    raise error(409, "request_conflict", "此请求编号已用于另一份素材")
                if prior["status"] in ("queued", "running"):
                    raise error(409, "upload_in_progress", "该文件仍在导入，请等待或取消后使用新的请求编号")
                if not old_payload.get("sha256"):
                    raise error(409, "upload_restart_required", "上次导入未完成，请重新选择文件并使用新的请求编号")
                replay = {"job_id": prior["id"], "sha256": old_payload["sha256"]}
            else:
                outstanding = db.execute("SELECT COUNT(*) FROM video_download_jobs WHERE status IN ('queued','running')").fetchone()[0]
                if outstanding >= manager.MAX_OUTSTANDING_DOWNLOADS:
                    raise error(429, "download_queue_full", "导入与下载任务已满，请稍后重试")
                job_id, created = str(uuid.uuid4()), now()
                value = {"id": job_id, "status": "running", "stage": "正在导入本地文件", "platform": "local",
                         "source_url": "", "platform_video_id": None, "original_filename": filename,
                         "managed_filename": "source" + suffix, "downloaded_bytes": 0, "total_bytes": declared,
                         "asset_id": None, "video_source_id": None, "managed_file_path": None,
                         "post_caption": "", "author": "", "media_info": None, "error": None,
                         "created_at": created, "updated_at": created}
                if origin_project_id:
                    value["origin_project_id"] = origin_project_id
                assign_number(db, "video_download_jobs", user, value)
                db.execute("INSERT INTO video_download_jobs VALUES(?,?,?,?,?,?)",
                           (job_id, user, request_id, encoded(payload), "running", encoded(value)))
        job_id = replay["job_id"] if replay else job_id
        target = None
        part = None
        saved = False
        event = manager._event(job_id) if not replay else None

        def check_active():
            if manager.stop.is_set():
                raise error(409, "interrupted", "工作台正在停止，本次导入已中断")
            if event and event.is_set():
                raise error(409, "upload_cancelled", "文件导入已取消")
            if stamp != app.state.local_agent_session_stamp():
                raise error(409, "session_changed", "登录状态已变化，请重新导入文件")

        async def receive_chunk(stream):
            check_active()
            pending = asyncio.create_task(anext(stream))
            try:
                while True:
                    done, _ = await asyncio.wait((pending,), timeout=.25)
                    check_active()
                    if done:
                        return pending.result()
            finally:
                # A stalled sender must not keep its receive task or file open
                # after cancellation, shutdown, or a local session change.
                if not pending.done():
                    pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)

        async def check_session():
            current = await run_in_threadpool(authenticated, request)
            if str(current["user"]["id"]) != user or stamp != app.state.local_agent_session_stamp():
                raise error(409, "session_changed", "登录状态已变化，请重新导入文件")

        try:
            if not replay:
                target = manager.local_import_path(job_id, "source" + suffix)
                target.parent.mkdir(parents=True, exist_ok=False)
                part = target.with_name(target.name + ".part")
            digest, size, changed = hashlib.sha256(), 0, time.monotonic()
            output = part.open("xb") if part else None
            try:
                stream = request.stream().__aiter__()
                while True:
                    try:
                        chunk = await receive_chunk(stream)
                    except StopAsyncIteration:
                        break
                    size += len(chunk)
                    if size > MAX_IMPORT_BYTES:
                        raise error(413, "file_too_large", "文件不能超过 500 MB")
                    digest.update(chunk)
                    if output:
                        output.write(chunk)
                    if not replay and time.monotonic() - changed >= .25:
                        if not manager._change("video_download_jobs", job_id, downloaded_bytes=size):
                            raise error(409, "upload_cancelled", "文件导入已停止")
                        changed = time.monotonic()
            finally:
                if output:
                    output.close()
            if not size:
                raise error(400, "empty_file", "文件内容为空")
            if declared is not None and size != declared:
                raise error(400, "incomplete_file", "文件传输不完整，请重新导入")
            await check_session()
            if replay:
                if digest.hexdigest() != replay["sha256"]:
                    raise error(409, "request_conflict", "此请求编号对应的文件内容不同")
                return {"job": manager.get_download(user, job_id)}
            check_active()
            payload["sha256"] = digest.hexdigest()
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                if not manager._active(db, "video_download_jobs", job_id):
                    raise error(409, "upload_cancelled", "文件导入已停止")
                db.execute("UPDATE video_download_jobs SET payload=? WHERE id=?", (encoded(payload), job_id))
            manager._change("video_download_jobs", job_id, stage="验证音视频文件", downloaded_bytes=size, total_bytes=size)
            config = load_config(app.state.store, user)
            info = await run_in_threadpool(manager.probe, str(part), config["ffprobe"])
            duration = info.get("duration", 0)
            if (not info.get("has_audio") and not (allow_silent and info.get("has_video"))) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
                raise error(400, "audio_required", "文件中没有有效音频，无法提取口播文案")
            if info.get("has_video") and (not info.get("width") or not info.get("height")):
                raise error(400, "invalid_asset", "视频画面信息无效")
            # Audio formats may contain embedded cover art; they remain audio sources.
            media_type = "video" if info.get("has_video") and suffix in {".mp4", ".mov", ".webm"} else "audio"
            await check_session()
            check_active()
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                if not manager._active(db, "video_download_jobs", job_id) or event.is_set():
                    raise error(409, "upload_cancelled", "文件导入已停止")
                if stamp != app.state.local_agent_session_stamp():
                    raise error(409, "session_changed", "登录状态已变化，请重新导入文件")
                part.replace(target)
                provenance = {"platform": "local", "download_job_id": job_id, "original_filename": filename,
                              "sha256": digest.hexdigest(), "media_type": media_type}
                asset = register_managed_reference_video(db, user, target, info, name=filename, source=provenance,
                    kind="reference_video" if media_type == "video" else "reference_audio")
                source_id, created = str(uuid.uuid4()), now()
                source = {"id": source_id, "asset_id": asset["id"], "platform": "local", "platform_video_id": None,
                          "source_url": "", "post_caption": "", "author": "", "media_info": info,
                          "media_type": media_type, "original_filename": filename, "sha256": digest.hexdigest(),
                          "managed_file_path": str(target), "download_job_id": job_id,
                          "file_cleanup_status": "available", "file_cleanup_error": None,
                          "created_at": created, "updated_at": created}
                db.execute("INSERT INTO video_sources VALUES(?,?,?)", (source_id, user, encoded(source)))
                value.update(status="succeeded", stage="本地文件已保存", media_type=media_type, sha256=digest.hexdigest(),
                             asset_id=asset["id"], video_source_id=source_id, media_info=info,
                             managed_file_path=str(target), downloaded_bytes=size, total_bytes=size, updated_at=created)
                db.execute("UPDATE video_download_jobs SET status='succeeded',value=? WHERE id=?", (encoded(value), job_id))
            saved = True
            return {"job": value}
        except (ClientDisconnect, asyncio.CancelledError):
            if not replay:
                manager._finish_error("video_download_jobs", job_id, "cancelled", "文件导入已取消")
            raise error(400, "upload_cancelled", "文件导入已取消") from None
        except (MediaFailure, DownloadFailure) as exc:
            if not replay:
                manager._finish_error("video_download_jobs", job_id, exc.code, exc.message)
            raise error(getattr(exc, "status", 400), exc.code, exc.message) from None
        except error as exc:
            if not replay:
                manager._finish_error("video_download_jobs", job_id,
                    "cancelled" if exc.code == "upload_cancelled" else exc.code, exc.message)
            raise
        except OSError:
            if not replay:
                manager._finish_error("video_download_jobs", job_id, "import_failed", "无法保存导入文件，请检查本地存储空间")
            raise error(400, "import_failed", "无法保存导入文件，请检查本地存储空间") from None
        except Exception:
            if not replay:
                manager._finish_error("video_download_jobs", job_id, "import_failed", "文件导入未完成，请重新选择文件重试")
            raise error(400, "import_failed", "文件导入未完成，请重新选择文件重试") from None
        finally:
            if not replay:
                manager._release(job_id)
                if not saved and target:
                    try:
                        # Validate fixed owned paths again before cleanup.
                        target = manager.local_import_path(job_id, "source" + suffix)
                        target.with_name(target.name + ".part").unlink(missing_ok=True)
                        target.unlink(missing_ok=True)
                        target.parent.rmdir()
                    except (OSError, DownloadFailure):
                        pass

    return router
