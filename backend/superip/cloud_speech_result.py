"""Public projection of Admin speech details and compact list summaries."""
import math
import re
from .media_runner import MediaFailure
from .prepared_speech import validate_rows


def invalid():
    return MediaFailure("speech_result_invalid", "云语音结果格式无效，原任务已保留")


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def project(value, fields):
    if not isinstance(value, dict):
        raise invalid()
    return {key: value[key] for key in fields if key in value}


def public_result(value):
    result = project(value, ("schema", "source_sha256", "duration_seconds", "text", "language", "timing_source"))
    sha, duration = result.get("source_sha256"), result.get("duration_seconds")
    if (result.get("schema") != "speech-analysis-v1" or not isinstance(sha, str)
            or not re.fullmatch(r"[0-9a-f]{64}", sha) or not number(duration) or not 0 < duration <= 7200):
        raise invalid()
    if "text" in result and (not isinstance(result["text"], str) or len(result["text"]) > 150000):
        raise invalid()
    if "segments" in value:
        rows = validate_rows(value["segments"], duration + .1)
        result["segments"] = []
        for row in rows:
            clean = project(row, ("id", "text", "start", "end"))
            clean["words"] = [project(word, ("text", "start", "end", "timing_source", "short_interval")) for word in row.get("words", [])]
            result["segments"].append(clean)
    if "acoustics" in value:
        raw = value["acoustics"]
        acoustic = project(raw, ("schema", "source_sha256", "duration_seconds", "model_sha256", "vad_status"))
        seconds = acoustic.get("duration_seconds")
        if (acoustic.get("schema") != "speech-acoustics-v1" or acoustic.get("source_sha256") != sha
                or acoustic.get("vad_status") != "ready" or not number(seconds) or abs(seconds-duration) > .1):
            raise invalid()
        for field in ("quiet", "speech_windows"):
            rows = raw.get(field)
            if not isinstance(rows, list) or len(rows) > 100000:
                raise invalid()
            clean, previous = [], 0.
            for row in rows:
                if field == "quiet":
                    if not isinstance(row, list) or len(row) != 2: raise invalid()
                    a, b = row
                else:
                    item = project(row, ("start", "end")); a, b = item.get("start"), item.get("end")
                if not number(a) or not number(b) or not previous <= a < b <= duration + .1: raise invalid()
                clean.append([a, b] if field == "quiet" else {"start": a, "end": b}); previous = b
            acoustic[field] = clean
        waves = raw.get("waveform")
        if not isinstance(waves, list) or len(waves) > 2400: raise invalid()
        acoustic["waveform"] = []
        previous = 0.
        for point in waves:
            item = project(point, ("time", "level")); t, level = item.get("time"), item.get("level")
            if not number(t) or not number(level) or not previous <= t <= duration or not 0 <= level <= 1: raise invalid()
            acoustic["waveform"].append(item); previous = t
        result["acoustics"] = acoustic
    return result
