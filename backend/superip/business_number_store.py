"""Assign an immutable reference in the same transaction as a new local record."""
import sqlite3
from .business_numbers import business_type, new_number, normalize_number

TABLE_TYPES = {
    "browser_jobs": "JOB", "daily_topic_batches": "JOB",
    "preparation_speech_jobs": "ASR",
    "content_prepare_runs": "JOB",
    "creation_writing_runs": "WRT",
    "publish_preparation_jobs": "JOB",
    "publish_preparation_workspaces": "JOB",
    "production_cover_batches": "IMG",
    "production_edit_batches": "EDT",
    "ai_edit_effect_batches": "EDT", "ai_edit_effect_jobs": "EDT",
    "video_copy_projects": "WFL", "production_runs": "WFL", "video_copy_runs": "WRT",
    "production_jobs": "JOB", "media_jobs": "VID", "learning_runs": "LRN",
    "video_transcription_jobs": "ASR", "video_download_jobs": "DNL", "copy_review_runs": "REV",
    "publishing_batches": "PUB", "publishing_targets": "PUB", "ai_edit_projects": "EDT",
    "ai_edit_transcriptions": "ASR", "ai_edit_alignment_jobs": "CAP", "ai_edit_breath_jobs": "EDT",
    "ai_edit_jobs": "EDT", "ai_edit_talkcraft_runs": "EDT", "media_handoffs": "HOF",
    "creations": "DOC", "benchmark_reports": "REF",
    "voice_synthesis_jobs": "AUD", "avatar_scene_batches": "IMG",
    "remix_generation_batches": "VID", "remix_narrations": "VID", "remix_jobs": "REF",
}


def assign_number(db, table, owner, value):
    """Call only at creation, after idempotency checks. Mutates the returned DTO too.

    Registry survives JSON replacement and overrides copied numbers on a new retry.
    Existing records (including upserts/import refreshes) never acquire a new number.
    """
    if table not in TABLE_TYPES:
        raise ValueError("Unregistered business table")
    db.execute("CREATE TABLE IF NOT EXISTS business_numbers (source TEXT NOT NULL, owner TEXT NOT NULL, record_id TEXT NOT NULL, number TEXT NOT NULL UNIQUE, PRIMARY KEY(source,owner,record_id))")
    args = (table, str(owner), str(value["id"]))
    row = db.execute("SELECT number FROM business_numbers WHERE source=? AND owner=? AND record_id=?", args).fetchone()
    if row:
        value["business_number"] = row[0]
        return row[0]
    if db.execute(f"SELECT 1 FROM {table} WHERE id=?", (value["id"],)).fetchone():
        value.pop("business_number", None)
        return None
    kind = business_type(value.get("kind") or value.get("operation"), TABLE_TYPES[table])
    for _ in range(5):
        number = new_number(kind)
        try:
            db.execute("INSERT INTO business_numbers VALUES(?,?,?,?)", (*args, number))
        except sqlite3.IntegrityError:
            # A collision only retries number allocation, never a paid operation.
            if not db.execute("SELECT 1 FROM business_numbers WHERE number=?", (number,)).fetchone():
                raise
        else:
            value["business_number"] = number
            return number
    raise RuntimeError("Business reference allocation exhausted")


def owned_numbers(db, owner):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='business_numbers'").fetchone():
        return {}
    return {(r[0], r[1]): r[2] for r in db.execute("SELECT source,record_id,number FROM business_numbers WHERE owner=?", (str(owner),))}


def resolve_number(db, owner, number):
    number = normalize_number(number)
    if not number:
        return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='business_numbers'").fetchone():
        return None
    row = db.execute("SELECT source,record_id FROM business_numbers WHERE owner=? AND number=?", (str(owner), number)).fetchone()
    return {"table": row[0], "id": row[1], "business_number": number} if row else None
