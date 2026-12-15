"""Durable account-scoped public-video download and source-text service."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import threading
import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator

from .business_number_store import assign_number
from .ip_profile import StrictInput, encoded
from .media import LOCAL_SOURCE_EXTENSIONS, load_config, now, register_managed_reference_video
from .media_runner import MediaFailure, child_options, probe_media
from .task_speech_fees import mcp_task_start
from .video_asr import AsrFailure, runtime_available, readiness, transcribe
from .video_providers.douyin import ProviderFailure, download, extract_share_url, fetch_source
from .video_providers.network_diagnostics import MAX_EVENTS, project as network_details


class DownloadFailure(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


class DownloadInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    source_input: str = Field(min_length=1, max_length=10000)
    origin_project_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("request_id", "source_input")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value.strip()


class RetryInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)


class TranscriptionInput(RetryInput):
    origin_project_id: str | None = Field(default=None, min_length=1, max_length=128)


class TextInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=150000)
    base_text_id: str | None = None

    @field_validator("text")
    @classmethod
    def nonblank_text(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value.strip()


def _row_value(row):
    return json.loads(row["value"]) if row else None


def verify_mp4_codec(path, ffprobe):
    """Check the real container and first video codec, not the platform claim."""
    try:
        result = subprocess.run(
            [ffprobe or "ffprobe", "-v", "error", "-show_entries",
             "format=format_name:stream=codec_type,codec_name", "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30, check=False, shell=False, **child_options())
        if result.returncode:
            raise ValueError()
        data = json.loads(result.stdout)
        formats = (data.get("format") or {}).get("format_name", "").split(",")
        stream = next((item for item in data.get("streams", [])
                       if item.get("codec_type") == "video"), None)
        codec = (stream or {}).get("codec_name")
        if "mp4" not in formats or not codec or codec == "unknown":
            raise ValueError()
        return {"container": "mp4", "video_codec": codec}
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as exc:
        raise MediaFailure("invalid_asset", "下载文件不是可识别的 MP4 视频") from exc


class VideoDownloadManager:
    MAX_OUTSTANDING_DOWNLOADS = 8
    MAX_OUTSTANDING_ASR = 3

    def __init__(self, store, data_dir, probe=None, asr=None):
        self.store = store
        self.root = (Path(data_dir) / "media" / "downloads").resolve()
        self.probe = probe or probe_media
        self.asr = asr or transcribe
        self.proofreader_factory = None
        self.stop = threading.Event()
        self.events: dict[str, threading.Event] = {}
        self.event_lock = threading.RLock()
        self.download_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="superip-download")
        self.asr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="superip-asr")
        self.interrupt_unfinished("服务已重启，请重试任务")
        self.cleanup_incomplete_imports()
        self.cleanup_pending_files()

    def interrupt_unfinished(self, message):
        with self.store.transaction() as db:
            for table in ("video_download_jobs", "video_transcription_jobs"):
                rows = db.execute(f"SELECT id,value FROM {table} WHERE status IN ('queued','running')").fetchall()
                for row in rows:
                    value = _row_value(row)
                    value.update(status="interrupted", stage="任务中断", updated_at=now(),
                                 finished_at=now(), error={"code": "interrupted", "message": message})
                    db.execute(f"UPDATE {table} SET status='interrupted',value=? WHERE id=?",
                               (encoded(value), row["id"]))
                    if table == "video_download_jobs":
                        part = self.root / row["id"] / "video.mp4.part"
                        try:
                            part.unlink(missing_ok=True)
                        except OSError:
                            pass

    def shutdown(self):
        self.stop.set()
        with self.event_lock:
            for event in self.events.values():
                event.set()
        self.download_pool.shutdown(wait=False, cancel_futures=True)
        self.asr_pool.shutdown(wait=False, cancel_futures=True)
        self.interrupt_unfinished("服务已退出，请重试任务")

    def cleanup_incomplete_imports(self):
        """Only reclaim fixed filenames linked to our interrupted local jobs."""
        for row in self.store.all("SELECT id,status,value FROM video_download_jobs WHERE status != 'succeeded'"):
            value = _row_value(row)
            if value.get("platform") != "local":
                continue
            try:
                target = self.local_import_path(row["id"], value.get("managed_filename"))
                target.with_name(target.name + ".part").unlink(missing_ok=True)
                target.unlink(missing_ok=True)
                try:
                    target.parent.rmdir()
                except OSError:
                    pass
            except (OSError, DownloadFailure):
                pass

    def local_import_path(self, job_id, filename):
        try:
            if str(uuid.UUID(job_id)) != job_id or not isinstance(filename, str):
                raise ValueError()
            suffix = Path(filename).suffix.lower()
            if suffix not in LOCAL_SOURCE_EXTENSIONS or filename != "source" + suffix:
                raise ValueError()
            target = self.root / job_id / filename
            if (target.parent.is_symlink() or (hasattr(target.parent, "is_junction") and target.parent.is_junction())
                    or target.is_symlink() or not target.resolve().is_relative_to(self.root)):
                raise ValueError()
            part = target.with_name(target.name + ".part")
            if part.is_symlink():
                raise ValueError()
            return target
        except (TypeError, ValueError, OSError) as exc:
            raise DownloadFailure(409, "unmanaged_file", "无法确认导入文件属于工作台管理目录") from exc

    def _event(self, job_id):
        with self.event_lock:
            return self.events.setdefault(job_id, threading.Event())

    def _release(self, job_id):
        with self.event_lock:
            self.events.pop(job_id, None)

    def _active(self, db, table, job_id):
        row = db.execute(f"SELECT status FROM {table} WHERE id=?", (job_id,)).fetchone()
        return not self.stop.is_set() and row is not None and row["status"] in ("queued", "running")

    def _change(self, table, job_id, **changes):
        with self.store.transaction() as db:
            if not self._active(db, table, job_id):
                return False
            row = db.execute(f"SELECT value FROM {table} WHERE id=?", (job_id,)).fetchone()
            value = _row_value(row)
            previous = dict(value)
            value.update(changes, updated_at=now())
            from .task_timing import record_transition
            record_transition(value, previous, value["updated_at"])
            db.execute(f"UPDATE {table} SET status=?,value=? WHERE id=?",
                       (value["status"], encoded(value), job_id))
            return True

    def _finish_error(self, table, job_id, code, message, diagnostics=None, *, failure_stage=None):
        status = "cancelled" if code == "cancelled" else "interrupted" if code == "interrupted" else "failed"
        self._change(table, job_id, status=status, stage="已取消" if status == "cancelled" else "任务失败",
                     error={"code": code, "message": message},
                     **({"failure_stage": failure_stage} if failure_stage else {}),
                     **({"diagnostics": [network_details(row) for row in diagnostics[-MAX_EVENTS:]]} if diagnostics else {}))

    def _record_download_network(self, user_id, job_id, diagnostics):
        """Same-account support bundles retain destinations even after recovery."""
        log = getattr(self.store, 'diagnostics', None)
        if log is None:
            return
        from .diagnostics.context import owner_key, task_trace
        for entry in diagnostics[-MAX_EVENTS:]:
            row = network_details(entry)
            if not row:
                continue
            try:
                log.record('download_network', component='download', visibility='member',
                           table='video_download_jobs', task_id=job_id,
                           owner_key=owner_key(user_id),
                           trace_id=task_trace(user_id, 'video_download_jobs', job_id) if job_id else None,
                           severity='warning' if row.get('error_kind') else 'info', network=row)
            except Exception:
                pass  # Diagnostics must never turn a successful download into a failure.

    def _record_transcription_failure(self, job_id, user_id, phase, exc):
        """Keep technical locations and exception chains, never input/exception prose."""
        from .edit_task_support import record_task_failure, failure_code
        record_task_failure(self.root / "transcriptions" / job_id, exc)
        log = getattr(self.store, "diagnostics", None)
        if log is None:
            return
        try:
            import traceback
            from .diagnostics.context import owner_key, task_trace
            from .diagnostics.error_details import error_excerpt
            fields = {"component": "transcription", "table": "video_transcription_jobs", "task_id": job_id,
                      "owner_key": owner_key(user_id), "trace_id": task_trace(user_id, "video_transcription_jobs", job_id),
                      "stage": phase, "severity": "error"}
            seen = set()
            while exc is not None and id(exc) not in seen and len(seen) < 5:
                seen.add(id(exc))
                numbers = [f"{key}={getattr(exc, key)}" for key in ("errno", "winerror", "sqlite_errorcode")
                           if type(getattr(exc, key, None)) is int]
                # Only fixed schema keys may be named; arbitrary KeyError args
                # can contain manuscript text or credentials.
                if isinstance(exc, KeyError) and len(exc.args) == 1 and exc.args[0] in ("model", "text", "backend", "segments"):
                    numbers.append("missing_field=" + exc.args[0])
                log.record("transcription_exception", **fields, error_type=type(exc).__name__,
                           code=failure_code(getattr(exc, "code", None)), failure={
                               "error_type": type(exc).__name__,
                               "error": error_excerpt(type(exc).__name__ + ": " + " ".join(numbers))})
                for frame in traceback.extract_tb(exc.__traceback__)[-20:]:
                    log.record("exception_frame", **fields, error_type=type(exc).__name__,
                               resource=Path(frame.filename).name, function=frame.name, line=frame.lineno)
                exc = exc.__cause__ or exc.__context__
        except Exception:
            pass  # A failed diagnostics write must not replace the original error.

    def _managed_path(self, source, db):
        """Require two matching records and the exact app-owned filename."""
        job_id = source.get("download_job_id")
        try:
            job_uuid = uuid.UUID(job_id)
            if str(job_uuid) != job_id:
                raise ValueError()
            row = db.execute("SELECT value FROM video_download_jobs WHERE id=? AND user_id=?",
                             (job_id, source["user_id"])).fetchone()
            job = _row_value(row)
            expected = (self.local_import_path(job_id, job.get("managed_filename"))
                        if job and job.get("platform") == "local" else self.root / job_id / "video.mp4")
            original = Path(source["managed_file_path"])
            if (not job or job.get("video_source_id") != source["id"] or
                    job.get("managed_file_path") != source["managed_file_path"] or
                    not original.is_absolute() or original.resolve() != expected.resolve() or
                    not expected.resolve().is_relative_to(self.root) or
                    expected.parent.is_symlink() or
                    (hasattr(expected.parent, "is_junction") and expected.parent.is_junction()) or
                    expected.is_symlink()):
                raise ValueError()
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise DownloadFailure(409, "unmanaged_file", "无法确认下载文件属于工作台管理目录") from exc
        return expected

    def _finalize_cleanup(self, user_id, source_id):
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM video_sources WHERE id=? AND user_id=?",
                             (source_id, user_id)).fetchone()
            if row is None:
                raise DownloadFailure(404, "not_found", "视频来源不存在")
            source = _row_value(row)
            source["user_id"] = user_id
            if source.get("file_cleanup_status") == "removed":
                return self.get_source(user_id, source_id)
            target = self._managed_path(source, db)
        try:
            target.unlink(missing_ok=True)
            try:
                target.parent.rmdir()
            except OSError:
                pass
            status, cleanup_error = "removed", None
        except OSError:
            # Windows can hold an open media handle. Keep a durable pending
            # record; startup retries after the old WebView/player exits.
            status, cleanup_error = "pending", "视频文件仍被占用，将在下次启动时重试清理"
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM video_sources WHERE id=? AND user_id=?",
                             (source_id, user_id)).fetchone()
            if row is None:
                raise DownloadFailure(404, "not_found", "视频来源不存在")
            value = _row_value(row)
            value.update(file_cleanup_status=status, file_cleanup_error=cleanup_error,
                         file_deleted_at=now() if status == "removed" else None,
                         updated_at=now())
            db.execute("UPDATE video_sources SET value=? WHERE id=? AND user_id=?",
                       (encoded(value), source_id, user_id))
        return self.get_source(user_id, source_id)

    def cleanup_pending_files(self):
        rows = self.store.all("SELECT id,user_id,value FROM video_sources")
        for row in rows:
            if _row_value(row).get("file_cleanup_status") == "pending":
                try:
                    self._finalize_cleanup(row["user_id"], row["id"])
                except DownloadFailure:
                    # Never touch a path whose ownership no longer verifies.
                    pass

    def delete_source_file(self, user_id, source_id):
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM video_sources WHERE id=? AND user_id=?",
                             (source_id, user_id)).fetchone()
            if row is None:
                raise DownloadFailure(404, "not_found", "视频来源不存在")
            value = _row_value(row)
            if value.get("file_cleanup_status") == "removed":
                return self.get_source(user_id, source_id)
            value["user_id"] = user_id
            self._managed_path(value, db)
            active = db.execute("SELECT id FROM video_transcription_jobs WHERE source_id=? AND user_id=? "
                                "AND status IN ('queued','running') LIMIT 1",
                                (source_id, user_id)).fetchone()
            if active:
                raise DownloadFailure(409, "asr_busy", "请等待或取消语音转写后再清理视频")
            value.pop("user_id", None)
            value.update(file_cleanup_status="pending", file_cleanup_requested_at=now(),
                         file_cleanup_error=None, updated_at=now())
            db.execute("UPDATE video_sources SET value=? WHERE id=? AND user_id=?",
                       (encoded(value), source_id, user_id))
            db.execute("DELETE FROM media_assets WHERE id=? AND user_id=?",
                       (value["asset_id"], user_id))
        return self._finalize_cleanup(user_id, source_id)

    def get_download(self, user_id, job_id):
        row = self.store.one("SELECT value FROM video_download_jobs WHERE id=? AND user_id=?",
                             (job_id, user_id))
        if row is None:
            return None
        value = _row_value(row)
        asset_id = value.get("asset_id")
        if asset_id and not self.store.one("SELECT id FROM media_assets WHERE id=? AND user_id=?",
                                          (asset_id, user_id)):
            value["asset_id"] = None
            value["asset_removed"] = True
        path = value.get("managed_file_path")
        source_id = value.get("video_source_id")
        if source_id:
            source_row = self.store.one("SELECT value FROM video_sources WHERE id=? AND user_id=?",
                                        (source_id, user_id))
            if source_row:
                status = _row_value(source_row).get("file_cleanup_status", "available")
                value["file_cleanup_status"] = status
                if status in ("pending", "removed"):
                    value["asset_id"] = None
                    value["managed_file_path"] = None
                    return value
        if path and not Path(path).is_file():
            value["managed_file_path"] = None
        return value

    def list_downloads(self, user_id):
        rows = self.store.all("SELECT id FROM video_download_jobs WHERE user_id=? ORDER BY rowid DESC",
                              (user_id,))
        return [self.get_download(user_id, row["id"]) for row in rows]

    def verify_origin(self, user_id, origin_project_id):
        if origin_project_id and not self.store.one("SELECT id FROM video_copy_projects WHERE id=? AND user_id=?", (origin_project_id, user_id)):
            raise DownloadFailure(404, "not_found", "所在项目不存在，请重新打开项目后重试")

    def create_download(self, user_id, request_id, source_input, origin_project_id=None):
        self.verify_origin(user_id, origin_project_id)
        from urllib.parse import urlsplit
        from .browser_service import platform_url
        from .browser_extract import work_id
        platform='douyin'
        try:
            if urlsplit(source_input.strip()).hostname in {'xiaohongshu.com','www.xiaohongshu.com'}:
                url=platform_url('xiaohongshu',source_input.strip())
                if not work_id('xiaohongshu',url):raise ValueError('请使用小红书作品链接')
                platform='xiaohongshu'
            else:url = extract_share_url(source_input)
        except ProviderFailure as exc:
            self._record_download_network(user_id, None, exc.diagnostics)
            raise DownloadFailure(400, exc.code, exc.message) from None
        except ValueError as exc:raise DownloadFailure(400,'invalid_source',str(exc)) from None
        payload = {"source_input": source_input.strip(), "source_url": url}
        if origin_project_id:
            payload["origin_project_id"] = origin_project_id
        with self.store.transaction() as db:
            old = db.execute("SELECT id,payload FROM video_download_jobs WHERE user_id=? AND request_id=?",
                             (user_id, request_id)).fetchone()
            if old:
                if json.loads(old["payload"]) != payload:
                    raise DownloadFailure(409, "request_conflict", "此请求编号已用于另一条视频")
                return self.get_download(user_id, old["id"])
            outstanding = db.execute("SELECT COUNT(*) FROM video_download_jobs "
                                     "WHERE status IN ('queued','running')").fetchone()[0]
            if outstanding >= self.MAX_OUTSTANDING_DOWNLOADS:
                raise DownloadFailure(429, "download_queue_full", "下载任务已满，请稍后重试")
            stamp, job_id = now(), str(uuid.uuid4())
            value = {"id": job_id, "status": "queued", "stage": "等待解析链接",
                     "platform": platform, "source_url": url, "platform_video_id": None,
                     "downloaded_bytes": 0, "total_bytes": None, "asset_id": None,
                     "video_source_id": None, "managed_file_path": None,
                     "post_caption": "", "author": "", "media_info": None,
                     "error": None, "created_at": stamp, "updated_at": stamp}
            if origin_project_id:
                value["origin_project_id"] = origin_project_id
            assign_number(db, "video_download_jobs", user_id, value)
            db.execute("INSERT INTO video_download_jobs VALUES(?,?,?,?,?,?)",
                       (job_id, user_id, request_id, encoded(payload), "queued", encoded(value)))
        self.download_pool.submit(self._run_download, job_id, user_id, url)
        return value

    def cancel_download(self, user_id, job_id):
        with self.store.transaction() as db:
            row = db.execute("SELECT value,status FROM video_download_jobs WHERE id=? AND user_id=?",
                             (job_id, user_id)).fetchone()
            if row is None:
                raise DownloadFailure(404, "not_found", "下载任务不存在")
            if row["status"] in ("queued", "running"):
                value = _row_value(row)
                value.update(status="cancelled", stage="已取消", updated_at=now(),
                             finished_at=now(), error={"code": "cancelled", "message": "用户已取消下载"})
                db.execute("UPDATE video_download_jobs SET status='cancelled',value=? WHERE id=?",
                           (encoded(value), job_id))
                self._event(job_id).set()
        return self.get_download(user_id, job_id)

    def retry_download(self, user_id, job_id, request_id):
        job = self.get_download(user_id, job_id)
        if job is None:
            raise DownloadFailure(404, "not_found", "下载任务不存在")
        if job["status"] not in ("failed", "cancelled", "interrupted"):
            raise DownloadFailure(409, "invalid_state", "只有失败、取消或中断的任务可重试")
        if job.get("platform") == "local":
            raise DownloadFailure(409, "local_file_required", "请重新选择本地文件并使用新的请求编号导入")
        original = self.store.one("SELECT request_id FROM video_download_jobs WHERE id=? AND user_id=?",
                                  (job_id, user_id))
        if original["request_id"] == request_id:
            raise DownloadFailure(409, "request_conflict", "重试须使用新的请求编号")
        return self.create_download(user_id, request_id, job["source_url"], job.get("origin_project_id"))

    def open_source_browser(self, user_id, job_id):
        job = self.get_download(user_id, job_id)
        if not job:
            raise DownloadFailure(404, "not_found", "下载任务不存在")
        if job.get("platform") not in {"douyin","xiaohongshu"}:
            raise DownloadFailure(409, "invalid_source", "本地文件不需要平台浏览器验证")
        native = getattr(self, 'browser_service', None)
        if native and (native.available() or native.required):
            from .browser_service import BrowserRead
            result = native.start(user_id, BrowserRead(request_id='download-connect-'+uuid.uuid4().hex,
                platform=job['platform'], operation='connect'))
            return {'status':'awaiting_verification','job_id':result['id'],'message':'请在工作台的平台页面完成登录，然后继续提取。'}
        if job.get('platform')=='xiaohongshu':
            raise DownloadFailure(409,'browser_desktop_required','请在桌面工作台内连接小红书。')
        from .video_providers.fallbacks import open_verification_browser
        try:
            return open_verification_browser(self.root.parent.parent, user_id, job["source_url"])
        except ProviderFailure as exc:
            raise DownloadFailure(409, exc.code, exc.message) from exc
        except OSError as exc:
            raise DownloadFailure(409, "browser_launch_failed", "无法打开专用浏览器，请检查 Edge 后重试") from exc

    def _run_download(self, job_id, user_id, url):
        event = self._event(job_id)
        directory = self.root / job_id
        part, target = directory / "video.mp4.part", directory / "video.mp4"
        source = {}
        failure_trace = []
        try:
            if not self._change("video_download_jobs", job_id, status="running", stage="解析公开页面"):
                return
            from .learning_catalog import browser_profile
            profile = browser_profile(self.root.parent.parent, user_id)
            hint = {"source_url": url}
            native = getattr(self, 'browser_service', None)
            from urllib.parse import urlsplit
            xhs=urlsplit(url).hostname in {'xiaohongshu.com','www.xiaohongshu.com'}
            if not xhs and native and (native.available() or native.required):
                from .browser_service import BrowserRead
                def embedded_resolver(expected_id, source_url, stop):
                    target_url = f'https://www.douyin.com/video/{expected_id}' if expected_id else url
                    job = native.wait(user_id, BrowserRead(request_id='download-browser-'+job_id,
                        platform='douyin', operation='work', url=target_url,background=True), stop, 600)
                    media = native.media.pop(job['id'], None)
                    if not media:
                        raise ProviderFailure('platform_verification_required', job.get('message') or '请在平台页面完成验证后重试')
                    return media
                hint['_embedded_resolver'] = embedded_resolver
            if (profile.is_dir() and not profile.is_symlink()
                    and not getattr(profile, "is_junction", lambda: False)()
                    and profile.resolve() == profile and profile.resolve().is_relative_to(self.root.parent.parent)):
                hint["_browser_profile"] = str(profile)
            try:
                if xhs:
                    from .browser_service import BrowserRead
                    from .browser_extract import work_id
                    if native is None:raise ProviderFailure('browser_desktop_required','请在桌面工作台中打开平台页面。')
                    job=native.wait(user_id,BrowserRead(request_id='download-browser-'+job_id,platform='xiaohongshu',operation='work',url=url,background=True),event,600)
                    source=native.media.pop(job['id'],None)
                    if not source or source.get('platform_video_id')!=work_id('xiaohongshu',url):
                        raise ProviderFailure('source_required','尚未取得这条笔记的视频资源，请在平台页面确认视频可播放后重试。')
                else:source = dict(fetch_source(url, stop=event))
            except ProviderFailure as exc:
                if xhs:raise
                if exc.code not in {"platform_unavailable", "parse_failed", "invalid_page"}:
                    raise
                from .video_providers.douyin import _expected_work_id
                from .video_providers.fallbacks import iter_media_sources
                hint["platform_video_id"] = exc.work_id or _expected_work_id(url)
                diagnostics = list(exc.diagnostics)
                self._change("video_download_jobs", job_id, stage="使用备用方式解析作品")
                source = next(iter_media_sources(hint, event, diagnostics), None)
                if source is None:
                    if event.is_set():
                        raise ProviderFailure("cancelled", "下载已取消", diagnostics=diagnostics)
                    raise ProviderFailure(exc.code, exc.message, diagnostics=diagnostics) from exc
            source["diagnostics"] = list(source.get("diagnostics") or [])
            if '_embedded_resolver' in hint:
                source['_embedded_resolver'] = hint['_embedded_resolver']
            if "_browser_profile" in hint:
                source["_browser_profile"] = hint["_browser_profile"]
            if event.is_set() or self.stop.is_set():
                return
            self._change("video_download_jobs", job_id, stage="下载视频流",
                         source_url=source["source_url"], platform_video_id=source["platform_video_id"],
                         post_caption=source["post_caption"], author=source["author"], diagnostics=source.get("diagnostics", []))
            directory.mkdir(parents=True, exist_ok=True)

            def progress(count, total):
                self._change("video_download_jobs", job_id, downloaded_bytes=count,
                             total_bytes=total, stage="下载视频流")

            download(source, part, stop=event, progress=progress)
            if event.is_set() or self.stop.is_set():
                return
            self._change("video_download_jobs", job_id, stage="验证实际文件")
            config = load_config(self.store, user_id)
            info = self.probe(str(part), config["ffprobe"])
            if not info.get("has_video") or not info.get("duration", 0) or not info.get("width", 0) or not info.get("height", 0):
                raise MediaFailure("invalid_asset", "下载文件不包含有效视频画面")
            info = {**info, **verify_mp4_codec(part, config["ffprobe"])}
            if event.is_set() or self.stop.is_set():
                return
            part.replace(target)
            with self.store.transaction() as db:
                if not self._active(db, "video_download_jobs", job_id) or event.is_set():
                    return
                asset = register_managed_reference_video(
                    db, user_id, target, info,
                    name=(source["post_caption"] or f"平台视频 {source['platform_video_id']}")[:100],
                    source={"platform": source.get('platform','douyin'), "platform_video_id": source["platform_video_id"],
                            "source_url": source["source_url"], "download_job_id": job_id})
                source_id, stamp = str(uuid.uuid4()), now()
                source_value = {"id": source_id, "asset_id": asset["id"], "platform": source.get('platform','douyin'),
                                "platform_video_id": source["platform_video_id"],
                                "source_url": source["source_url"], "post_caption": source["post_caption"],
                                "author": source["author"], "media_info": info,
                                "managed_file_path": str(target), "download_job_id": job_id,
                                "file_cleanup_status": "available", "file_cleanup_error": None,
                                "created_at": stamp, "updated_at": stamp}
                db.execute("INSERT INTO video_sources VALUES(?,?,?)",
                           (source_id, user_id, encoded(source_value)))
                if source["post_caption"].strip():
                    self._insert_text(db, user_id, source_id, "post_caption",
                                      source["post_caption"], version=1)
                row = db.execute("SELECT value FROM video_download_jobs WHERE id=?", (job_id,)).fetchone()
                value = _row_value(row)
                value.update(status="succeeded", stage="已加入素材库", asset_id=asset["id"],
                             video_source_id=source_id, media_info=info,
                             managed_file_path=str(target), downloaded_bytes=target.stat().st_size,
                             diagnostics=[network_details(row) for row in source.get("diagnostics", [])[-MAX_EVENTS:]],
                             updated_at=now(), finished_at=now(), error=None)
                db.execute("UPDATE video_download_jobs SET status='succeeded',value=? WHERE id=?",
                           (encoded(value), job_id))
        except (ProviderFailure, MediaFailure) as exc:
            from .edit_task_support import record_task_failure
            record_task_failure(directory, exc)
            failure_trace = list(source.get('diagnostics') or [])
            for row in getattr(exc, 'diagnostics', []):
                if row not in failure_trace:
                    failure_trace.append(row)
            self._finish_error("video_download_jobs", job_id, exc.code, exc.message, failure_trace)
        except Exception as exc:
            from .edit_task_support import record_task_failure
            record_task_failure(directory, exc)
            failure_trace = list(source.get('diagnostics') or [])
            self._finish_error("video_download_jobs", job_id, "download_failed",
                               "视频下载失败，请检查网络或链接后重试", failure_trace)
        finally:
            self._record_download_network(user_id, job_id, failure_trace or source.get('diagnostics', []))
            try:
                part.unlink(missing_ok=True)
                row = self.store.one("SELECT status FROM video_download_jobs WHERE id=?", (job_id,))
                if row and row["status"] != "succeeded":
                    target.unlink(missing_ok=True)
            except OSError:
                pass
            self._release(job_id)

    def _insert_text(self, db, user_id, source_id, kind, text, *, version=None,
                     backend=None, model=None, segments=None, base_text_id=None):
        if version is None:
            row = db.execute("SELECT COALESCE(MAX(version),0)+1 AS next FROM video_source_texts WHERE source_id=?",
                             (source_id,)).fetchone()
            version = row["next"]
        value = {"id": str(uuid.uuid4()), "source_id": source_id, "kind": kind,
                 "text": text, "version": version, "created_at": now(),
                 "backend": backend, "model": model, "segments": segments,
                 "base_text_id": base_text_id}
        db.execute("INSERT INTO video_source_texts VALUES(?,?,?,?,?,?)",
                   (value["id"], source_id, user_id, kind, version, encoded(value)))
        return value

    def list_texts(self, user_id, source_id):
        rows = self.store.all("SELECT value FROM video_source_texts WHERE user_id=? AND source_id=? ORDER BY version",
                              (user_id, source_id))
        return [_row_value(row) for row in rows]

    def get_text(self, user_id, source_id, text_id):
        row = self.store.one("SELECT value FROM video_source_texts WHERE id=? AND user_id=? AND source_id=?",
                             (text_id, user_id, source_id))
        return _row_value(row)

    def get_source(self, user_id, source_id):
        row = self.store.one("SELECT value FROM video_sources WHERE id=? AND user_id=?",
                             (source_id, user_id))
        if row is None:
            return None
        value = _row_value(row)
        value.setdefault("file_cleanup_status", "available")
        value.setdefault("file_cleanup_error", None)
        texts = self.list_texts(user_id, source_id)
        value["texts"] = texts
        value["selected_text_id"] = next((item["id"] for item in reversed(texts)
                                           if item["kind"] in ("transcript", "user_correction")),
                                          texts[0]["id"] if texts else None)
        value["transcript"] = next((item["text"] for item in reversed(texts)
                                     if item["kind"] == "transcript"), "")
        latest = self.store.one("SELECT value FROM video_transcription_jobs WHERE source_id=? AND user_id=? ORDER BY rowid DESC LIMIT 1",
                                (source_id, user_id))
        value["transcription_job_id"] = _row_value(latest)["id"] if latest else None
        value["transcription_status"] = (_row_value(latest)["status"] if latest else
                                         "not_started" if runtime_available(load_config(self.store, user_id))
                                         else "unavailable")
        if (value["file_cleanup_status"] in ("pending", "removed") or
                not self.store.one("SELECT id FROM media_assets WHERE id=? AND user_id=?",
                                   (value["asset_id"], user_id))):
            value["asset_id"] = None
            value["asset_removed"] = True
        if value["file_cleanup_status"] in ("pending", "removed"):
            value["managed_file_path"] = None
        return value

    def add_correction(self, user_id, source_id, text, base_text_id=None, request_id=None):
        with self.store.transaction() as db:
            source = db.execute("SELECT id FROM video_sources WHERE id=? AND user_id=?",
                                (source_id, user_id)).fetchone()
            if source is None:
                raise DownloadFailure(404, "not_found", "视频来源不存在")
            payload = {"source_id": source_id, "text": text, "base_text_id": base_text_id}
            if request_id:
                prior = db.execute("SELECT payload,text_id FROM video_source_text_operations WHERE user_id=? AND request_id=?",
                                   (user_id, request_id)).fetchone()
                if prior:
                    if json.loads(prior["payload"]) != payload:
                        raise DownloadFailure(409, "request_conflict", "此请求编号已用于另一份原文修订")
                    return _row_value(db.execute("SELECT value FROM video_source_texts WHERE id=?",
                                                 (prior["text_id"],)).fetchone())
            if base_text_id and not db.execute(
                    "SELECT id FROM video_source_texts WHERE id=? AND source_id=? AND user_id=?",
                    (base_text_id, source_id, user_id)).fetchone():
                raise DownloadFailure(404, "not_found", "基础原文版本不存在")
            item = self._insert_text(db, user_id, source_id, "user_correction", text,
                                     base_text_id=base_text_id)
            if request_id:
                db.execute("INSERT INTO video_source_text_operations VALUES(?,?,?,?,?)",
                           (source_id, user_id, request_id, encoded(payload), item["id"]))
            return item

    def create_transcription(self, user_id, source_id, request_id, origin_project_id=None, *, prepare_only=False,
                             authorize_start=False):
        self.verify_origin(user_id, origin_project_id)
        source = self.get_source(user_id, source_id)
        if source is None:
            raise DownloadFailure(404, "not_found", "视频来源不存在")
        payload = {"source_id": source_id}
        if origin_project_id:
            payload["origin_project_id"] = origin_project_id
        if prepare_only:
            payload["prepare_only"] = True
        existing = self.store.one("SELECT id,payload FROM video_transcription_jobs WHERE user_id=? AND request_id=?",
                                  (user_id, request_id))
        if existing:
            if json.loads(existing["payload"]) != payload:
                raise DownloadFailure(409, "request_conflict", "此请求编号已用于另一条转写任务")
            return self.get_transcription(user_id, source_id, existing["id"])
        if not source.get("asset_id") or not Path(source["managed_file_path"]).is_file():
            raise DownloadFailure(409, "asset_missing", "视频文件已不可用")
        config = load_config(self.store, user_id)
        if not runtime_available(config):
            raise DownloadFailure(503, "asr_unavailable", "云语音服务暂不可用；可稍后重试或先手动补充口播原文")
        if not prepare_only and self.proofreader_factory is None:
            raise DownloadFailure(503, "proofreading_unavailable", "文案校对尚未准备好，请重新打开工作台后重试")
        # Estimate preparation skips language-model proofreading. Cloud speech
        # may prepare a separate quote, but never confirms or spends it itself.
        proofreader = None if prepare_only else self.proofreader_factory(user_id)
        from .task_speech_fees import bind
        from .prepared_speech import digest_file
        path = Path(source['managed_file_path'])
        config = bind(config, 'video', source_id, request_id, digest_file(path),
                      authorized_source=path if authorize_start else None)
        with self.store.transaction() as db:
            old = db.execute("SELECT id,payload FROM video_transcription_jobs WHERE user_id=? AND request_id=?",
                             (user_id, request_id)).fetchone()
            if old:
                if json.loads(old["payload"]) != payload:
                    raise DownloadFailure(409, "request_conflict", "此请求编号已用于另一条转写任务")
                return self.get_transcription(user_id, source_id, old["id"])
            active = db.execute("SELECT id FROM video_transcription_jobs WHERE source_id=? AND user_id=? "
                                "AND status IN ('queued','running') LIMIT 1",
                                (source_id, user_id)).fetchone()
            if active:
                raise DownloadFailure(409, "asr_busy", "这条视频已有正在进行的转写任务")
            source_row = db.execute("SELECT value FROM video_sources WHERE id=? AND user_id=?",
                                    (source_id, user_id)).fetchone()
            if (_row_value(source_row).get("file_cleanup_status") in ("pending", "removed") or
                    not db.execute("SELECT id FROM media_assets WHERE id=? AND user_id=?",
                                   (source["asset_id"], user_id)).fetchone()):
                raise DownloadFailure(409, "asset_missing", "视频文件已不可用")
            outstanding = db.execute("SELECT COUNT(*) FROM video_transcription_jobs "
                                     "WHERE status IN ('queued','running')").fetchone()[0]
            if outstanding >= self.MAX_OUTSTANDING_ASR:
                raise DownloadFailure(429, "asr_queue_full", "转写任务已满，请等待当前任务完成")
            stamp, job_id = now(), str(uuid.uuid4())
            from .text_script import TEXT_POLICY
            value = {"id": job_id, "text_policy": TEXT_POLICY, "source_id": source_id, "status": "queued",
                     "stage": "等待语音转写", "error": None, "text_id": None,
                     "created_at": stamp, "updated_at": stamp}
            if proofreader is not None:
                from .ai_policies import capture
                value["_ai_policy_snapshot"] = getattr(proofreader, "policy_snapshot", None) or capture("transcript-proofreading.")
            if origin_project_id:
                value["origin_project_id"] = origin_project_id
            assign_number(db, "video_transcription_jobs", user_id, value)
            db.execute("INSERT INTO video_transcription_jobs VALUES(?,?,?,?,?,?,?)",
                       (job_id, source_id, user_id, request_id, encoded(payload), "queued", encoded(value)))
        self.asr_pool.submit(self._run_transcription, job_id, user_id, source_id,
                             source["managed_file_path"], config, proofreader)
        return value

    def get_transcription(self, user_id, source_id, job_id):
        row = self.store.one("SELECT value FROM video_transcription_jobs WHERE id=? AND source_id=? AND user_id=?",
                             (job_id, source_id, user_id))
        return _row_value(row)

    def recover_prepared_transcription(self, user_id, source_id, job_id, request_id, source_sha):
        """Explicitly resume the same preparation journal and its original speech grant."""
        from .prepared_speech import digest_file
        from .task_speech_fees import bind
        source = self.get_source(user_id, source_id)
        if not source or not Path(source['managed_file_path']).is_file() or digest_file(Path(source['managed_file_path'])) != source_sha:
            raise DownloadFailure(409, 'source_changed', '原参考素材已变化，不能继续原提取任务')
        config = bind(load_config(self.store, user_id), 'video', source_id, request_id, source_sha)
        with self.store.transaction() as db, self.event_lock:
            row = db.execute('SELECT value,payload,status,request_id FROM video_transcription_jobs WHERE user_id=? AND source_id=? AND id=?',
                             (user_id,source_id,job_id)).fetchone()
            if not row or row['request_id'] != request_id or not json.loads(row['payload']).get('prepare_only'):
                raise DownloadFailure(409, 'transcription_scope_changed', '原文字提取任务与本次制作不一致')
            value = json.loads(row['value'])
            if row['status'] in {'queued','running','succeeded'}:
                return value
            if self.stop.is_set() or row['status'] not in {'failed','interrupted'}:
                raise DownloadFailure(409, 'transcription_not_recoverable', '此文字提取任务当前不能继续')
            if db.execute("SELECT 1 FROM video_transcription_jobs WHERE user_id=? AND source_id=? AND status IN ('queued','running')", (user_id,source_id)).fetchone():
                raise DownloadFailure(409, 'asr_busy', '原视频已有文字提取任务，请等待或查看原任务')
            if db.execute("SELECT COUNT(*) FROM video_transcription_jobs WHERE status IN ('queued','running')").fetchone()[0] >= self.MAX_OUTSTANDING_ASR:
                raise DownloadFailure(429,'asr_queue_full','文字提取任务较多，请稍后继续原任务')
            value.setdefault('recovery_history', []).append({'error':value.get('error'),'finished_at':value.get('finished_at')})
            value.update(status='queued',stage='正在核对原语音结果',error=None,finished_at=None,updated_at=now())
            self.events[job_id] = threading.Event()
            db.execute('UPDATE video_transcription_jobs SET status=?,value=? WHERE user_id=? AND id=?', ('queued',encoded(value),user_id,job_id))
        try:
            self.asr_pool.submit(self._run_transcription,job_id,user_id,source_id,source['managed_file_path'],config,None)
        except RuntimeError as exc:
            self._finish_error('video_transcription_jobs',job_id,'asr_start_failed','原提取任务暂时无法继续，已有结果保留')
            raise DownloadFailure(503,'asr_start_failed','原提取任务暂时无法继续，请稍后重试') from exc
        return value

    def cancel_transcription(self, user_id, source_id, job_id):
        with self.store.transaction() as db:
            row = db.execute("SELECT value,status FROM video_transcription_jobs "
                             "WHERE id=? AND source_id=? AND user_id=?",
                             (job_id, source_id, user_id)).fetchone()
            if row is None:
                raise DownloadFailure(404, "not_found", "转写任务不存在")
            if row["status"] in ("queued", "running"):
                value = _row_value(row)
                value.update(status="cancelled", stage="已取消", updated_at=now(),
                             finished_at=now(), error={"code": "cancelled", "message": "用户已取消转写"})
                db.execute("UPDATE video_transcription_jobs SET status='cancelled',value=? WHERE id=?",
                           (encoded(value), job_id))
                self._event(job_id).set()
        return self.get_transcription(user_id, source_id, job_id)

    def _run_transcription(self, job_id, user_id, source_id, file_path, config, proofreader):
        from .cloud_media import CloudMediaError
        event = self._event(job_id)
        phase = "transcription"
        try:
            if not self._change("video_transcription_jobs", job_id, status="running", stage='云端转写语音'):
                return
            if proofreader is not None:
                proofreader.check(event)
            if event.is_set():
                return
            def speech_progress(value):
                stage=value.get('stage') if isinstance(value,dict) else None
                if isinstance(stage,str) and 0<len(stage)<=200 and not event.is_set():
                    self._change('video_transcription_jobs',job_id,stage=stage)
            result = self.asr(Path(file_path), self.root / "transcriptions" / job_id,
                              event, config={**config,'_speech_progress':speech_progress})
            phase = "result_processing"
            if (not isinstance(result, dict) or not isinstance(result.get("text"), str)
                    or not isinstance(result.get("backend"), str)):
                raise AsrFailure("asr_result_invalid", "语音结果格式不完整，原任务已保留，请查看故障资料")
            if proofreader is not None:
                phase = "proofreading"
                proofreader.check(event)
                if not self._change("video_transcription_jobs", job_id, stage="正在校对错字与标点"):
                    return
                source = self.get_source(user_id, source_id)
                result = proofreader(result, source.get("post_caption", ""),
                                     self.root / "transcriptions" / job_id, event)
            else:
                result = {**result, "proofread": False}
            phase = "result_processing"
            from .text_script import TEXT_POLICY, transcript
            if self.get_transcription(user_id, source_id, job_id).get("text_policy") == TEXT_POLICY:
                result = transcript(result)
            phase = "result_save"
            if not self._change("video_transcription_jobs", job_id, stage="正在保存文字稿"):
                return
            with self.store.transaction() as db:
                if not self._active(db, "video_transcription_jobs", job_id) or event.is_set():
                    return
                if proofreader is not None:
                    proofreader.check(event)
                item = self._insert_text(db, user_id, source_id, "transcript", result["text"],
                                         backend=result["backend"], model=result.get("model"),
                                         segments=result.get("segments"))
                item.update(uncertain_terms=result.get("uncertain_terms", []),
                            analysis_id=result.get("analysis_id"),
                            proofread=result.get('proofread', True), proofreading_model=result.get("proofreading_model"),
                            proofreading_warning=result.get('proofreading_warning'),
                            proofreading_error_code=result.get('proofreading_error_code'))
                db.execute("UPDATE video_source_texts SET value=? WHERE id=? AND user_id=?",
                           (encoded(item), item["id"], user_id))
                value = _row_value(db.execute("SELECT value FROM video_transcription_jobs WHERE id=?",
                                                (job_id,)).fetchone())
                value.update(status="succeeded", stage="提取完成，已保留识别原稿" if result.get('proofreading_warning') else "提取完成", text_id=item["id"],
                             proofreading_warning=result.get('proofreading_warning'),
                             error=None, updated_at=now(), finished_at=now(), model=result.get("model"),
                             backend=result["backend"], analysis_id=result.get("analysis_id"))
                db.execute("UPDATE video_transcription_jobs SET status='succeeded',value=? WHERE id=?",
                           (encoded(value), job_id))
        except (AsrFailure, MediaFailure, CloudMediaError) as exc:
            self._record_transcription_failure(job_id, user_id, phase, exc)
            self._finish_error("video_transcription_jobs", job_id, exc.code, exc.message, failure_stage=phase)
        except Exception as exc:
            self._record_transcription_failure(job_id, user_id, phase, exc)
            errors = {
                "transcription": ("asr_failed", '云端语音转写未完成，请查看原任务或导出故障资料'),
                "proofreading": ("proofreading_failed", "文字稿校对未完成，原语音任务已保留，请查看故障资料"),
                "result_processing": ("transcription_result_failed", "文字稿结果处理失败，原语音任务已保留，请查看故障资料"),
                "result_save": ("transcription_save_failed", "文字稿保存失败，原语音任务已保留，请查看故障资料"),
            }
            code, message = errors[phase]
            self._finish_error("video_transcription_jobs", job_id, code, message, failure_stage=phase)
        finally:
            self._release(job_id)


def create_video_download_router(app, authenticated, error):
    router = APIRouter(prefix="/api/media")

    def user_id(auth):
        return str(auth["user"]["id"])

    def call(action):
        try:
            return action()
        except DownloadFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/video-downloads", status_code=202)
    def download_create(body: DownloadInput, auth=Depends(authenticated)):
        return {"job": call(lambda: app.state.video_downloads.create_download(
            user_id(auth), body.request_id, body.source_input, body.origin_project_id))}

    @router.get("/video-downloads")
    def downloads(auth=Depends(authenticated)):
        return {"items": app.state.video_downloads.list_downloads(user_id(auth))}

    @router.get("/video-downloads/{job_id}")
    def download_get(job_id: str, auth=Depends(authenticated)):
        job = app.state.video_downloads.get_download(user_id(auth), job_id)
        if job is None:
            raise error(404, "not_found", "下载任务不存在")
        return {"job": job}

    @router.post("/video-downloads/{job_id}/cancel")
    def download_cancel(job_id: str, auth=Depends(authenticated)):
        return {"job": call(lambda: app.state.video_downloads.cancel_download(user_id(auth), job_id))}

    @router.post("/video-downloads/{job_id}/retry", status_code=202)
    def download_retry(job_id: str, body: RetryInput, auth=Depends(authenticated)):
        return {"job": call(lambda: app.state.video_downloads.retry_download(
            user_id(auth), job_id, body.request_id))}

    @router.post("/video-downloads/{job_id}/browser")
    def download_browser(job_id: str, request: Request, auth=Depends(authenticated)):
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户在工作台中打开平台验证浏览器")
        return call(lambda: app.state.video_downloads.open_source_browser(user_id(auth), job_id))

    @router.get("/video-sources/{source_id}")
    def source_get(source_id: str, auth=Depends(authenticated)):
        source = app.state.video_downloads.get_source(user_id(auth), source_id)
        if source is None:
            raise error(404, "not_found", "视频来源不存在")
        return {"source": source}

    @router.delete("/video-sources/{source_id}/file")
    def source_file_delete(source_id: str, auth=Depends(authenticated)):
        return {"source": call(lambda: app.state.video_downloads.delete_source_file(
            user_id(auth), source_id))}

    @router.get("/video-asr/status")
    def asr_status(request: Request, auth=Depends(authenticated)):
        config = load_config(app.state.store, user_id(auth))
        status = readiness(config)
        if mcp_task_start(request) and status['available']:
            status.update(requires_fee_confirmation=False, message='云转写按用量计费，发起本次转写即授权。')
        return status

    @router.post("/video-sources/{source_id}/texts")
    def source_text(source_id: str, body: TextInput, auth=Depends(authenticated)):
        return {"text": call(lambda: app.state.video_downloads.add_correction(
            user_id(auth), source_id, body.text, body.base_text_id, body.request_id))}

    @router.get('/video-sources/{source_id}/texts/{text_id}/download')
    def source_text_download(source_id: str,text_id: str,auth=Depends(authenticated)):
        from fastapi.responses import PlainTextResponse
        from urllib.parse import quote
        text=app.state.video_downloads.get_text(user_id(auth),source_id,text_id)
        if text is None:
            raise error(404,'not_found','文字稿不存在或不属于当前账号')
        return PlainTextResponse(text['text'],headers={
            'Content-Disposition':"attachment; filename*=UTF-8''"+quote('完整文字稿.txt'),
            'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})

    @router.post("/video-sources/{source_id}/transcriptions", status_code=202)
    def source_transcribe(source_id: str, body: TranscriptionInput, request: Request, auth=Depends(authenticated)):
        return {"job": call(lambda: app.state.video_downloads.create_transcription(
            user_id(auth), source_id, body.request_id, body.origin_project_id, authorize_start=mcp_task_start(request)))}

    @router.get("/video-sources/{source_id}/transcriptions/{job_id}")
    def source_transcription_get(source_id: str, job_id: str, auth=Depends(authenticated)):
        job = app.state.video_downloads.get_transcription(user_id(auth), source_id, job_id)
        if job is None:
            raise error(404, "not_found", "转写任务不存在")
        return {"job": job}

    @router.post("/video-sources/{source_id}/transcriptions/{job_id}/cancel")
    def source_transcription_cancel(source_id: str, job_id: str, auth=Depends(authenticated)):
        return {"job": call(lambda: app.state.video_downloads.cancel_transcription(
            user_id(auth), source_id, job_id))}

    return router
