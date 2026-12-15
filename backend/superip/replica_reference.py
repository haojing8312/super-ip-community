"""Bind an owned scene reference to the existing source/transcription service."""
import json
import uuid
from pathlib import Path

from .ip_profile import encoded
from .media import now, register_managed_reference_video
from .remix_replacement_media import copy_checked, sha
from .replica_contract import fail


def prepare_source(service, user, jid):
    generation = service.generation
    with generation._lock(user, jid):
        job = service.owned(user, jid)
        if not job.get("reference", {}).get("id"):
            raise fail("reference_required", "请先选择参考视频")
        manager = service.app.state.video_downloads
        source_path = generation.remix.root / jid / "reference.mp4"
        fingerprint = sha(source_path)
        for row in generation.store.all("SELECT value FROM video_sources WHERE user_id=?", (user,)):
            value = json.loads(row["value"])
            if value.get("asset_id") == job["reference"]["id"] and value.get("sha256") == fingerprint and value.get("file_cleanup_status", "available") == "available":
                return manager.get_source(user, value["id"])
        source_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "replica-asr/" + user + "/" + jid + "/" + fingerprint))
        previous = manager.get_source(user, source_id)
        if previous and previous.get("asset_id"):
            if previous.get("sha256") != fingerprint:
                raise fail("source_changed", "原文来源已变化，请重新导入参考视频")
            return previous
        info = generation._probe(user, source_path)
        if not info.get("has_audio"):
            raise fail("audio_required", "参考视频没有声音，可以直接填写自己的文案")
        download_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "replica-source/" + source_id))
        target = manager.local_import_path(download_id, "source.mp4")
        target.parent.mkdir(parents=True, exist_ok=True)
        copy_checked(source_path, target, fingerprint)
        with generation.store.transaction() as db:
            old = db.execute("SELECT value FROM video_sources WHERE id=? AND user_id=?", (source_id, user)).fetchone()
            if old:
                return manager.get_source(user, source_id)
            asset = register_managed_reference_video(db, user, target, info, name="复刻参考视频原文", source={"replica_job_id": jid, "sha256": fingerprint})
            stamp = now()
            value = {"id": source_id, "asset_id": asset["id"], "platform": "local", "platform_video_id": None,
                     "source_url": "", "post_caption": "", "author": "", "media_info": info, "media_type": "video",
                     "original_filename": job["reference"].get("name", "参考视频"), "sha256": fingerprint,
                     "managed_file_path": str(target), "download_job_id": download_id,
                     "file_cleanup_status": "available", "file_cleanup_error": None, "created_at": stamp, "updated_at": stamp}
            db.execute("INSERT INTO video_sources VALUES(?,?,?)", (source_id, user, encoded(value)))
        return manager.get_source(user, source_id)
