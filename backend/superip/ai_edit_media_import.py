"""Import an owned completed work through the existing video-source snapshot path."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import uuid

from .business_number_store import assign_number
from .ip_profile import encoded
from .media import load_config, now, register_managed_reference_video
from .media_runner import probe_media, verify_video_decode
from .video_import import MAX_IMPORT_BYTES


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS ai_edit_media_imports ("
               "user_id TEXT NOT NULL,request_id TEXT NOT NULL,media_job_id TEXT NOT NULL,"
               "source_id TEXT NOT NULL,PRIMARY KEY(user_id,request_id))")
    db.execute("CREATE INDEX IF NOT EXISTS ai_edit_media_imports_source "
               "ON ai_edit_media_imports(user_id,media_job_id)")


def _stamp(path):
    value = path.stat()
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns


def _hash_existing(path, expected_size, failure):
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            size += len(block)
            if size > expected_size:
                raise failure(409, "asset_changed", "作品文件在导入期间发生变化")
            digest.update(block)
    if size != expected_size:
        raise failure(409, "asset_changed", "作品文件在导入期间发生变化")
    return digest.hexdigest()


def _path(service, job, media_id, failure, *, production=False):
    if production:
        root = service.media.root.parent.resolve() / "production" / media_id
        if root.resolve() != root:
            raise failure(409, "invalid_source", "原任务视频位置已变化")
        path = Path(job.get("output_path") or "").absolute()
        if not path.resolve().is_relative_to(root) or not path.is_file() or any(p.is_symlink() or getattr(p, "is_junction", lambda: False)() for p in [path, *path.parents] if p.is_relative_to(root)):
            raise failure(409, "invalid_source", "原任务视频无法读取")
        return path
    root = service.media.root.resolve()
    expected = root / media_id / "final.mp4"
    if (expected.resolve() != expected or not expected.is_file() or
            not job.get("output_path") or Path(job["output_path"]).resolve() != expected):
        raise failure(409, "invalid_source", "作品视频无法读取，请重新导入")
    return expected


def _bind(service, user, request, media_id, source_id):
    with service.store.transaction() as db:
        db.execute("INSERT OR IGNORE INTO ai_edit_media_imports VALUES(?,?,?,?)",
                   (user, request, media_id, source_id))


def import_media(service, user_id, media_job_id, request_id, *, production=False):
    # Import lazily to avoid a cycle with the service's small adapter method.
    from .ai_edit import AiEditFailure
    failure = AiEditFailure
    if (not request_id.strip() or len(request_id) > 128 or
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", media_job_id)):
        raise failure(400, "invalid_request", "作品编号或导入请求编号无效")
    table = "production_jobs" if production else "media_jobs"
    link_id = "production-" + media_job_id if production else media_job_id
    with service.create_lock:
        prior = service.store.one("SELECT media_job_id,source_id FROM ai_edit_media_imports "
                                  "WHERE user_id=? AND request_id=?", (user_id, request_id))
        if prior and prior["media_job_id"] != link_id:
            raise failure(409, "request_conflict", "请求编号已用于另一件作品")
        row = service.store.one(f"SELECT value,status FROM {table} WHERE id=? AND user_id=?",
                                (media_job_id, user_id))
        if not row:
            raise failure(404, "not_found", "作品不存在或不属于当前账号")
        job = json.loads(row["value"])
        if production:
            if job.get('kind') != 'avatar' or not (job.get('output') or {}).get('sha256'):
                raise failure(409, 'invalid_source', '请选择已完成且可核验的原人物视频')
            job = {**job, 'output_path': job.get('_output_path'), 'output_metadata': job.get('output'),
                   'script': (job.get('_runner_inputs') or {}).get('text', '')}
        if row["status"] != "succeeded" or job.get("status") != "succeeded" or job.get("id") != media_job_id:
            raise failure(409, "media_not_ready", "只能继续剪辑已完成的作品")

        # Re-entering the same work continues its existing project, regardless
        # of a new button-click token. Public request IDs still bind separately.
        project_request = "from-media:" + hashlib.sha256(encoded([user_id, link_id]).encode()).hexdigest()
        existing = service.store.one("SELECT id,source_id,value FROM ai_edit_projects "
                                     "WHERE user_id=? AND request_id=?", (user_id, project_request))
        if existing:
            project = json.loads(existing["value"])
            if (project.get("source_production_job_id") != media_job_id if production else project.get("source_media_job_id") != media_job_id):
                raise failure(409, "request_conflict", "这件作品的剪辑来源记录不一致")
            service.get_source_file(user_id, existing["id"])
            _bind(service, user_id, request_id, link_id, existing["source_id"])
            return service._public(project)

        mapped = prior or service.store.one("SELECT source_id FROM ai_edit_media_imports "
                                           "WHERE user_id=? AND media_job_id=? LIMIT 1", (user_id, link_id))
        if mapped:
            source_id = mapped["source_id"]
        else:
            source = _path(service, job, media_job_id, failure, production=production)
            before = _stamp(source)
            size = before[2]
            if not 0 < size <= MAX_IMPORT_BYTES:
                raise failure(413, "file_too_large", "作品文件为空或超过 500 MB 导入上限")
            config = load_config(service.store, user_id)
            downloads = service.video_downloads.root.resolve()
            downloads.mkdir(parents=True, exist_ok=True)
            service._require_space(downloads, size * 2)
            download_id, source_id = str(uuid.uuid4()), str(uuid.uuid4())
            directory = downloads / download_id
            directory.mkdir(exist_ok=False)
            frozen = directory / "source.mp4"
            committed = False
            try:
                digest, copied = hashlib.sha256(), 0
                with source.open("rb") as reader, frozen.open("xb") as writer:
                    opened = os.fstat(reader.fileno())
                    if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != before:
                        raise failure(409, "asset_changed", "作品文件在导入前发生变化，请重新核对")
                    while block := reader.read(1024 * 1024):
                        copied += len(block)
                        if copied > size:
                            raise failure(409, "asset_changed", "作品文件在导入期间发生变化")
                        writer.write(block)
                        digest.update(block)
                    writer.flush()
                    os.fsync(writer.fileno())
                checksum = digest.hexdigest()
                expected_hash = (job.get("output_metadata") or {}).get("sha256")
                if (copied != size or _stamp(source) != before or
                        _path(service, job, media_job_id, failure, production=production) != source or
                        _hash_existing(source, size, failure) != checksum or
                        expected_hash is not None and expected_hash != checksum):
                    raise failure(409, "asset_changed", "作品文件与已完成记录不一致，请重新核对")
                info = probe_media(frozen, config["ffprobe"])
                if not info.get("has_video") or not info.get("has_audio"):
                    raise failure(400, "invalid_source", "AI 剪辑需要同时包含画面和声音的作品")
                if info.get("duration", 0) > 1800:
                    raise failure(400, "video_too_long", "首版单条口播最长支持 30 分钟")
                verify_video_decode(frozen, config["ffmpeg"])
                if (_stamp(source) != before or _path(service, job, media_job_id, failure, production=production) != source or
                        _hash_existing(source, size, failure) != checksum):
                    raise failure(409, "asset_changed", "作品文件在验证期间发生变化")
                title = str(job.get("title") or job.get("script", "")[:60] or "我的作品").strip()[:180]
                filename = title if title.lower().endswith(".mp4") else title + ".mp4"
                created = now()
                with service.store.transaction() as db:
                    # Freeze first, then publish all source/mapping rows together.
                    current = db.execute(f"SELECT value,status FROM {table} WHERE id=? AND user_id=?",
                                         (media_job_id, user_id)).fetchone()
                    if not current or current["status"] != "succeeded" or current["value"] != row["value"]:
                        raise failure(409, "asset_changed", "作品记录在导入期间发生变化")
                    asset = register_managed_reference_video(db, user_id, frozen, info, name=title,
                        source={"platform": "local", "download_job_id": download_id,
                                "sha256": checksum, "media_type": "video", "media_job_id": media_job_id})
                    value = {"id": source_id, "asset_id": asset["id"], "platform": "local",
                             "platform_video_id": None, "source_url": "", "post_caption": "", "author": "",
                             "media_info": info, "media_type": "video", "original_filename": filename,
                             "sha256": checksum, "managed_file_path": str(frozen), "download_job_id": download_id,
                             "source_media_job_id": None if production else media_job_id, "source_title": title,
                             "file_cleanup_status": "available", "file_cleanup_error": None,
                             "created_at": created, "updated_at": created}
                    if production:
                        value['source_production_job_id'] = media_job_id
                        for caption in db.execute("SELECT value FROM production_jobs WHERE user_id=? AND json_extract(value,'$.kind')='captions' AND json_extract(value,'$.source_job_id')=? AND status='succeeded' ORDER BY rowid DESC", (user_id, media_job_id)):
                            measured = json.loads(caption[0]).get('output') or {}
                            if measured.get('source_sha256') == checksum and measured.get('segments'):
                                value['transcript_snapshot'] = service._validate_timed_segments(measured['segments'], info['duration'])
                                break
                    download = {"id": download_id, "status": "succeeded", "stage": "作品已复制到剪辑素材",
                                "platform": "local", "source_url": "", "platform_video_id": None,
                                "original_filename": filename, "managed_filename": "source.mp4", "media_type": "video",
                                "downloaded_bytes": size, "total_bytes": size, "sha256": checksum,
                                "asset_id": asset["id"], "video_source_id": source_id, "media_info": info,
                                "managed_file_path": str(frozen), "error": None,
                                "created_at": created, "updated_at": created}
                    db.execute("INSERT INTO video_sources VALUES(?,?,?)", (source_id, user_id, encoded(value)))
                    assign_number(db, "video_download_jobs", user_id, download)
                    db.execute("INSERT INTO video_download_jobs VALUES(?,?,?,?,?,?)", (download_id, user_id,
                        "ai-edit-work:" + download_id, encoded({"origin": "workbench", "media_job_id": media_job_id,
                        "sha256": checksum}), "succeeded", encoded(download)))
                    db.execute("INSERT INTO ai_edit_media_imports VALUES(?,?,?,?)", (user_id, request_id, link_id, source_id))
                committed = True
            finally:
                if not committed:
                    service._remove_owned(directory, downloads)

        project = service.create_project(user_id, source_id, project_request)
        _bind(service, user_id, request_id, link_id, source_id)
        return project
