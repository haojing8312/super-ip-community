"""One source, one transcription quote, at a rate explicitly accepted by its owner."""
from decimal import Decimal, ROUND_CEILING
import json
import time
from pathlib import Path

from .cloud_media import _points
from .media_runner import MediaFailure
from .prepared_speech import digest_file


def initialize(store):
    with store.transaction() as db:
        db.execute("CREATE TABLE IF NOT EXISTS speech_source_consents(owner TEXT,request_id TEXT,value TEXT NOT NULL,PRIMARY KEY(owner,request_id))")


def pricing(service, user):
    caps = service.cloud.capabilities(str(user))
    spec = caps.get("operations", {}).get("speech_transcribe", {})
    if not caps.get("enabled") or not spec.get("enabled") or spec.get("pointsPerMinute") is None:
        raise MediaFailure("speech_price_unavailable", "转写单价暂不可用，请稍后重试")
    return {"points_per_minute": _points(spec["pointsPerMinute"]), "operation": "speech_transcribe",
            "rounding": "ceil_0.01_points", "max_duration_seconds": min(7200, spec.get("maxDurationSeconds") or 7200)}


def authorize(service, user, source, request_id, accepted_rate):
    rate = _points(accepted_rate)
    if not Path(source).is_file():
        raise MediaFailure("speech_source_missing", "原视频已不可用，请重新解析")
    source_sha = digest_file(source)
    card = pricing(service, user)
    if rate != card["points_per_minute"]:
        raise MediaFailure("speech_price_changed", "转写单价已变化，请重新确认")
    value = {"source_sha256": source_sha, "rate": rate, "expires_at": time.time() + 900,
             "max_duration_seconds": card["max_duration_seconds"], "consumed_quote": None}
    with service.store.transaction() as db:
        old = db.execute("SELECT value FROM speech_source_consents WHERE owner=? AND request_id=?", (str(user), request_id)).fetchone()
        if old:
            previous = json.loads(old["value"])
            if previous["source_sha256"] != source_sha or previous["rate"] != rate:
                raise MediaFailure("speech_consent_conflict", "此确认已用于其他素材或价格")
            return {"accepted": True, "expires_at": previous["expires_at"]}
        db.execute("INSERT INTO speech_source_consents VALUES(?,?,?)", (str(user), request_id, json.dumps(value)))
    return {"accepted": True, "expires_at": value["expires_at"]}


def claim(service, user, value):
    """Consume consent durably before the existing idempotent confirmation path."""
    if value["status"] != "quoted" or value["operation"] != "speech_transcribe" or value.get("error"):
        return False
    billing = value["quote"].get("billing") or {}
    if (billing.get("mode") != "duration_v1" or billing.get("rounding") != "ceil_0.01_points"
            or billing.get("pointsPerMinute") is None or billing.get("durationSeconds") is None):
        return False
    with service.store.transaction() as db:
        rows = db.execute("SELECT request_id,value FROM speech_source_consents WHERE owner=?", (str(user),)).fetchall()
        for row in rows:
            grant = json.loads(row["value"])
            if (grant["source_sha256"] != value["source_sha256"] or grant["consumed_quote"] is not None
                    or grant["expires_at"] < time.time() or value["duration_seconds"] > grant["max_duration_seconds"]):
                continue
            rate = Decimal(grant["rate"])
            seconds = Decimal(str(value["duration_seconds"]))
            expected = (seconds * rate / 60).quantize(Decimal(".01"), rounding=ROUND_CEILING)
            if (Decimal(_points(billing.get("pointsPerMinute"))) != rate
                    or Decimal(str(billing.get("durationSeconds", 0))) != seconds
                    or Decimal(_points(value["quote"].get("points"))) != expected):
                continue
            grant["consumed_quote"] = {"analysis_id": value["id"], "quote_id": value["quote"]["id"]}
            db.execute("UPDATE speech_source_consents SET value=? WHERE owner=? AND request_id=?",
                       (json.dumps(grant), str(user), row["request_id"]))
            return True
    return False
