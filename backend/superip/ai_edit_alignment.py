"""Cloud word alignment and pure validation for retained historical timing."""
from __future__ import annotations
import math
from pathlib import Path
import re
import threading

class AlignmentFailure(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


def readiness(config: dict | None = None) -> dict:
    from .video_asr import readiness as speech_readiness
    state = speech_readiness(config)
    return {**state, "breath_available": state["available"],
            "breath_missing": state["missing"], "checked_paths": {},
            "message": "云端字词时间可复用；修改文稿需要重新确认对齐费用" if state["available"] else state["message"]}


def _units(text: str) -> list[dict]:
    """Retain display punctuation but send only pronounceable units to fa-zh."""
    result = []
    for match in re.finditer(r"[A-Za-z0-9]+(?:[’'-][A-Za-z0-9]+)*|.", text, re.S):
        value = match.group()
        kind = "speech" if any(char.isalnum() for char in value) else "punctuation"
        result.append({"text": value, "kind": kind})
    return result


def _script_text(text: str) -> str:
    """Preserve only spoken Latin-word spaces; omit written punctuation."""
    units = _units(text)
    output = []
    previous = None
    gap = False
    for unit in units:
        if unit["kind"] != "speech":
            gap = gap or unit["text"].isspace()
            continue
        if (gap and previous and previous["text"].isascii() and
                previous["text"].isalnum() and unit["text"].isascii() and
                unit["text"].isalnum()):
            output.append(" ")
        output.append(unit["text"])
        previous = unit
        gap = False
    return "".join(output)


def _locked_tokens(segment: dict, units: list[dict], reason: str) -> list[dict]:
    return [{"segment_id": segment["id"], "index": index, "text": unit["text"],
             "kind": unit["kind"], "start": None, "end": None,
             "status": "unaligned" if unit["kind"] == "speech" else "aligned",
             "confidence": None, "reason": reason if unit["kind"] == "speech" else None}
            for index, unit in enumerate(units)]


def validate_alignment(segments: list[dict], raw: list[dict]) -> list[dict]:
    """Fail closed per segment on tokenization mismatch, drift or tiny intervals."""
    if len(raw) != len(segments):
        raise AlignmentFailure("invalid_alignment", "字级对齐结果与转写段数不一致")
    tokens = []
    for segment, aligned in zip(segments, raw):
        units = _units(segment["text"])
        spoken = [unit for unit in units if unit["kind"] == "speech"]
        stamps = aligned.get("timestamps") if isinstance(aligned, dict) else None
        model_text = aligned.get("text") if isinstance(aligned, dict) else None
        if isinstance(model_text, str) and model_text.strip():
            expected_text = "".join(unit["text"] for unit in spoken)
            if re.sub(r"\s+", "", model_text).lower() != expected_text.lower():
                tokens.extend(_locked_tokens(segment, units, "对齐文字与实际稿件不一致"))
                continue
        if not isinstance(stamps, list) or len(stamps) != len(spoken):
            tokens.extend(_locked_tokens(segment, units, "对齐字数与口播不一致，请校对或重试"))
            continue
        valid = True
        previous_end = -math.inf
        measured = []
        for stamp, unit in zip(stamps, spoken):
            if (not isinstance(stamp, (list, tuple)) or len(stamp) != 2 or
                    any(isinstance(value, bool) or not isinstance(value, (int, float)) or
                        not math.isfinite(value) for value in stamp)):
                valid = False
                break
            start = segment["start"] + stamp[0] / 1000
            end = segment["start"] + stamp[1] / 1000
            maximum = 3.0 if len(unit["text"]) > 1 else 1.2
            if (start < segment["start"] - .03 or end > segment["end"] + .03 or
                    start < previous_end - .015 or end - start < .055 or end - start > maximum):
                valid = False
                break
            measured.append((round(max(segment["start"], start), 6),
                             round(min(segment["end"], end), 6)))
            previous_end = end
        if not valid:
            tokens.extend(_locked_tokens(segment, units, "字级时间异常，不能安全剪切"))
            continue
        spoken_index = 0
        for index, unit in enumerate(units):
            if unit["kind"] == "speech":
                start, end = measured[spoken_index]
                spoken_index += 1
                tokens.append({"segment_id": segment["id"], "index": index,
                               "text": unit["text"], "kind": "speech", "start": start,
                               "end": end, "status": "aligned", "confidence": None,
                               "reason": None})
            else:
                tokens.append({"segment_id": segment["id"], "index": index,
                               "text": unit["text"], "kind": "punctuation",
                               "start": None, "end": None, "status": "aligned",
                               "confidence": None, "reason": None})
    return tokens


def align_segments(source: Path, segments: list[dict], workdir: Path, ffmpeg: str,
                   stop: threading.Event, *, config: dict | None = None,
                   startup_timeout: float | None = None) -> list[dict]:
    if stop.is_set():
        raise AlignmentFailure("cancelled", "字级对齐已取消")
    from .cloud_speech import binding
    service, user = binding(config)
    if service is not None:
        try:
            return service.align(user, source, segments, workdir, stop, config or {})
        except Exception as exc:
            raise AlignmentFailure(getattr(exc, "code", "cloud_alignment_unavailable"),
                                   getattr(exc, "message", "云端对齐暂不可用，请查看原任务")) from None
    raise AlignmentFailure("local_speech_retired", "本机逐字对齐已停止支持；历史对齐结果仍可查看。需要重新对齐时，请新建云端任务并确认费用。")
