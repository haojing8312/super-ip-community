"""Shared history/analytics filters over owned metadata, never user-supplied SQL."""
from fastapi import HTTPException
from .task_timing import instant

PHASES = {"scripts": "writing", "writing": "writing", "narration": "narration", "tts": "narration", "audio_generate": "narration",
          "avatar": "avatar", "lip_sync": "avatar", "photo_avatar": "avatar", "economy_avatar": "avatar", "captions": "captions",
          "edit": "edit", "cover": "cover", "metadata": "metadata", "brain": "learning", "topics": "learning", "marketing": "learning", "transcription": "transcription"}


def phase(row):
    return PHASES.get(row.get("kind") or row.get("operation") or row.get("source"), "narration" if row.get("source") == "voices" else "other")


def validate(kind="", since="", until=""):
    if kind and kind not in set(PHASES.values()) | {"other"}:
        raise HTTPException(422, "任务类型无效")
    start, end = instant(since) if since else None, instant(until) if until else None
    if (since and start is None) or (until and end is None) or start and end and start >= end:
        raise HTTPException(422, "请选择有效的时间范围")


def matches(row, *, kind="", model="", since="", until=""):
    if kind and phase(row) != kind:
        return False
    if model and model.casefold() not in str(row.get("model") or "").casefold():
        return False
    date = instant(row.get("created_at") or row.get("createdAt"))
    if since and (date is None or date < instant(since)):
        return False
    if until and (date is None or date >= instant(until)):
        return False
    return True


def searchable(row):
    fields = (row.get("business_number"), row.get("cloud_business_number"), row.get("id"), row.get("title"), row.get("kind"), row.get("operation"), row.get("request_id"), row.get("requestId"), row.get("cloud_job_id"), *row.get("related_ids", []))
    return " ".join(str(v) for v in fields if v).casefold()
