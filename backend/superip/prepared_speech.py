"""Validate prepared speech before invoking a third-party editing skill.

The adapter consumes measured source-clock intervals. It never downloads a
model, repairs timestamps by interpolation, or changes the upstream skill.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re

from .media_runner import MediaFailure
from .speech_segments import MAX_TRANSCRIPT_ROWS

SCHEMA = "prepared-speech-v1"


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _spoken(value):
    return "".join(c for c in value if c.isalnum()).casefold()


def digest_file(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def rows_digest(rows):
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_rows(rows, duration=None):
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_TRANSCRIPT_ROWS:
        raise MediaFailure("speech_input_invalid", "计时稿为空或格式无效，请重新准备语音资料")
    if duration is not None and (not _number(duration) or duration <= 0):
        raise MediaFailure("speech_input_invalid", "计时稿时长无效")
    previous = -1.0
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str) or not row["text"].strip():
            raise MediaFailure("speech_input_invalid", "计时稿文字无效")
        a, b = row.get("start"), row.get("end")
        if (not _number(a) or not _number(b) or not 0 <= a < b or a < previous - .001
                or duration is not None and b > duration + .001):
            raise MediaFailure("speech_input_invalid", "计时稿与当前视频时间不一致")
        previous = b
        words, last = row.get("words", []), a
        if not isinstance(words, list) or len(words) > 30000:
            raise MediaFailure("speech_input_invalid", "计时稿词语格式无效")
        for word in words:
            if not isinstance(word, dict) or not isinstance(word.get("text"), str) or not word["text"].strip():
                raise MediaFailure("speech_input_invalid", "计时稿词语格式无效")
            left, right = word.get("start"), word.get("end")
            if (not _number(left) or not _number(right) or not a - .001 <= left < right <= b + .001
                    or left < last - .001):
                raise MediaFailure("speech_input_invalid", "词语时间重叠或超出原片范围，请核对计时稿")
            last = right
        if words and _spoken("".join(w["text"] for w in words)) != _spoken(row["text"]):
            raise MediaFailure("speech_input_invalid", "计时稿文字与词语时间不对应，请重新对齐")
        result.append(deepcopy(row))
    return result


def manifest(rows, source_sha256, duration, *, analysis_id, adapter_version=SCHEMA):
    """Create nonsecret provenance for an already prepared, owned source."""
    checked = validate_rows(rows, duration)
    if not isinstance(source_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise MediaFailure("speech_input_invalid", "原片校验值无效")
    if not isinstance(analysis_id, str) or not 0 < len(analysis_id) <= 160:
        raise MediaFailure("speech_input_invalid", "语音分析编号无效")
    return {"schema": SCHEMA, "adapter_version": adapter_version, "source_sha256": source_sha256,
            "duration_seconds": duration, "analysis_id": analysis_id, "rows_sha256": rows_digest(checked)}


def prepared_timing(inputs, *, source=None, duration=None):
    """Old frozen timing remains readable; explicit cloud mode never falls back."""
    rows = inputs.get("timed_sentences")
    proof = inputs.get("prepared_speech")
    if rows is None:
        if proof is not None or inputs.get("speech_mode") == "cloud":
            raise MediaFailure("speech_preparation_required", "请先确认语音处理费用并完成转写，再继续剪辑")
        return None
    if proof is not None:
        if not isinstance(proof, dict) or proof.get("schema") != SCHEMA:
            raise MediaFailure("speech_input_version", "计时稿版本不兼容，请重新准备语音资料")
        if (proof.get("adapter_version") != SCHEMA
                or not isinstance(proof.get("analysis_id"), str)
                or not 0 < len(proof["analysis_id"]) <= 160
                or not _number(proof.get("duration_seconds")) or proof["duration_seconds"] <= 0):
            raise MediaFailure("speech_input_invalid", "语音分析来源记录不完整")
        if duration is None:
            duration = proof.get("duration_seconds")
        elif not _number(proof.get("duration_seconds")) or abs(proof["duration_seconds"]-duration) > .1:
            raise MediaFailure("speech_source_changed", "语音分析属于另一份视频，请重新准备")
        if not isinstance(proof.get("source_sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", proof["source_sha256"]):
            raise MediaFailure("speech_source_changed", "语音分析缺少有效原片校验值")
        if source is not None and digest_file(source) != proof["source_sha256"]:
            raise MediaFailure("speech_source_changed", "原片已变化，不能使用另一份视频的计时稿")
    elif inputs.get("speech_mode") == "cloud":
        raise MediaFailure("speech_preparation_required", "云语音计时稿缺少来源记录，请重新准备")
    checked = validate_rows(rows, duration)
    if proof is not None:
        try:
            actual = rows_digest(checked)
        except (ValueError, TypeError):
            raise MediaFailure("speech_input_invalid", "语音分析含有无效字段") from None
        if actual != proof.get("rows_sha256"):
            raise MediaFailure("speech_input_changed", "计时稿已变化，请确认修改稿并重新对齐")
    return checked


def map_words_after_cuts(rows, cuts):
    """Map retained measured intervals; refuse a cut through any spoken word."""
    checked = validate_rows(rows)
    last = 0.0
    for cut in cuts:
        a, b = cut.get("start"), cut.get("end")
        if not _number(a) or not _number(b) or not last <= a < b:
            raise MediaFailure("speech_cut_invalid", "剪辑切点无效")
        last = b
        if any(w["start"] < b and a < w["end"] for row in checked for w in row.get("words", [])):
            raise MediaFailure("speech_cut_invalid", "停顿切点与发声时间重叠，已停止自动剪切")
    def mapped(t):
        return round(t - sum(max(0, min(t, c["end"])-c["start"]) for c in cuts), 6)
    for row in checked:
        row["start"], row["end"] = mapped(row["start"]), mapped(row["end"])
        for word in row.get("words", []):
            word["start"], word["end"] = mapped(word["start"]), mapped(word["end"])
    return validate_rows(checked)
