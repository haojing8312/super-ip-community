"""Compact public references; legacy long references remain queryable."""
import base64
from datetime import datetime, timezone
import re
import secrets

TYPES = frozenset("WFL WRT AUD AVT IMG VID CLN CAP EDT PUB ASR DNL REV REF LRN TOP MKT DOC AST HOF SUB QRY UPL JOB".split())
OPERATIONS = {
    "scripts": "WRT", "writing": "WRT", "narration": "AUD", "tts": "AUD", "audio_generate": "AUD",
    "avatar": "AVT", "lip_sync": "AVT", "photo_avatar": "AVT", "economy_avatar": "AVT",
    "voice_clone": "CLN", "image_generate": "IMG", "video_generate": "VID",
    "captions": "CAP", "edit": "EDT", "cover": "IMG", "metadata": "MKT",
    "brain": "LRN", "topics": "TOP", "marketing": "MKT", "transcription": "ASR",
    "submit": "SUB", "query": "QRY", "upload": "UPL",
}
PATTERN = re.compile(r"SI1-([LCX])-([A-Z]{3})-(\d{8}T\d{6}Z)-([A-Z2-7]{16})\Z")
SHORT_PATTERN = re.compile(r"([A-Z]{3})-(\d{6})-([A-Z2-7]{12})\Z")


def business_type(operation, fallback="JOB"):
    return OPERATIONS.get(operation, fallback)


def new_number(kind, *, origin="L", at=None):
    if kind not in TYPES or origin not in {"L", "C", "X"}:
        raise ValueError("Unregistered business number category")
    at = at or datetime.now(timezone.utc)
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("Business reference timestamps require a timezone")
    at = at.astimezone(timezone.utc)
    if not 2000 <= at.year <= 2099:
        raise ValueError("Short reference dates cover 2000 through 2099")
    timestamp = at.strftime("%y%m%d")
    # Twelve Base32 characters retain 60 random bits. Unique constraints remain
    # authoritative; callers must never retry paid execution on allocation error.
    token = base64.b32encode(secrets.token_bytes(8)).decode("ascii")[:12]
    return f"{kind}-{timestamp}-{token}"


def normalize_number(value):
    if not isinstance(value, str):
        return None
    value = value.strip().upper()
    short = SHORT_PATTERN.fullmatch(value)
    if short:
        if short[1] not in TYPES:
            return None
        try:
            datetime.strptime("20" + short[2], "%Y%m%d")
        except ValueError:
            return None
        return value
    match = PATTERN.fullmatch(value)
    if not match or match[2] not in TYPES:
        return None
    try:
        datetime.strptime(match[3], "%Y%m%dT%H%M%SZ")
    except ValueError:
        return None
    return value
