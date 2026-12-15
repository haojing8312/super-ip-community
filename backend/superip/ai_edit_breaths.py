"""Conservative gap proposals using actual audio and aligned speech times.

Cloud acoustic evidence supplies quiet and speech windows. Historical proposals
remain readable; no local model or inference process can be started.
"""
from __future__ import annotations

from array import array
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import wave

from .media_runner import MediaFailure, run_command
def _waveform(audio: Path, *, max_points: int = 2400) -> list[dict]:
    with wave.open(str(audio), "rb") as reader:
        rate = reader.getframerate()
        total = reader.getnframes()
        if reader.getnchannels() != 1 or reader.getsampwidth() != 2 or rate != 16000:
            raise ValueError("expected 16 kHz mono PCM")
        frames_per_bin = max(int(rate * .05), math.ceil(total / max_points))
        points = []
        while reader.tell() < total:
            offset = reader.tell()
            samples = array("h")
            samples.frombytes(reader.readframes(frames_per_bin))
            if sys.byteorder != "little":
                samples.byteswap()
            if not samples:
                break
            rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
            points.append({"time": round(offset / rate, 3),
                           "level": round(min(1.0, rms / 11000), 4)})
        return points


def _silences(log: str, duration: float) -> list[tuple[float, float]]:
    result, opened = [], None
    for match in re.finditer(r"silence_(start|end):\s*(-?\d+(?:\.\d+)?)", log):
        point = min(duration, max(0.0, float(match.group(2))))
        if match.group(1) == "start":
            opened = point
        elif opened is not None:
            if point > opened:
                result.append((opened, point))
            opened = None
    if opened is not None and duration > opened:
        result.append((opened, duration))
    return result


def _inside(intervals: list[tuple[float, float]], start: float, end: float,
            tolerance: float = .025) -> bool:
    return any(left <= start + tolerance and end <= right + tolerance
               for left, right in intervals)


def _overlaps(intervals: list[tuple[float, float]], start: float, end: float) -> bool:
    return any(left < end and start < right for left, right in intervals)


def analyze(source: Path, tokens: list[dict], duration: float, workdir: Path,
            ffmpeg: str, stop: threading.Event, *, config: dict | None = None) -> dict:
    from .cloud_speech import binding
    service, user = binding(config)
    if service is not None:
        evidence = service.acoustics(user, source, workdir, stop, config or {})
        return _proposals(tokens, duration, [tuple(w) for w in evidence["quiet"]],
            [(w["start"], w["end"]) for w in evidence["speech_windows"]],
            evidence.get("waveform", []), evidence["vad_status"], conservative_intersection=True)
    raise MediaFailure("local_speech_retired", "本机语音分析已停止支持；请复用历史分析结果，或新建云端语音任务。")


def _proposals(tokens, duration, quiet, speech_windows, waveform, vad_status, *, conservative_intersection=False):
    aligned = [item for item in tokens if item.get("kind") == "speech" and
               item.get("status") == "aligned" and
               isinstance(item.get("start"), (int, float)) and
               isinstance(item.get("end"), (int, float))]
    aligned.sort(key=lambda item: (item["start"], item["end"]))
    strong_marks = {"。", "！", "？", "；", ".", "!", "?", ";"}
    punctuation = [item for item in tokens if item.get("kind") == "punctuation"
                   and item.get("text") in strong_marks]
    candidates = []
    for before, after in zip(aligned, aligned[1:]):
        gap_start, gap_end = before["end"], after["start"]
        gap = gap_end - gap_start
        if gap < .18 or gap > 8:
            continue
        kind = "short_breath" if gap < .5 else "medium_breath" if gap < 1.2 else "long_pause"
        # Preserve a natural pause. Punctuation/segment boundaries get more room.
        punctuation_break = any(item["segment_id"] == before["segment_id"] == after["segment_id"]
                                and before["index"] < item["index"] < after["index"]
                                for item in punctuation)
        sentence_break = before["segment_id"] != after["segment_id"] or punctuation_break
        strong_boundary = punctuation_break or any(item["segment_id"] == before["segment_id"]
            and item["index"] > before["index"] and (before["segment_id"] != after["segment_id"]
                or item["index"] < after["index"]) for item in punctuation)
        keep = (.26 if sentence_break else .18) if gap < 1.2 else (.48 if sentence_break else .35)
        if conservative_intersection and sentence_break:
            keep = max(keep, .32)
        start = gap_start + keep / 2
        end = gap_end - keep / 2
        if end - start < .06:
            continue
        if conservative_intersection and vad_status == "ready" and speech_windows:
            safe = [(max(start, a), min(end, b)) for a, b in quiet if max(start, a) < min(end, b)]
            for a, b in speech_windows:
                remaining = []
                for left, right in safe:
                    if right <= a - .035 or left >= b + .035:
                        remaining.append((left, right))
                    else:
                        if left < a - .035: remaining.append((left, min(right, a - .035)))
                        if b + .035 < right: remaining.append((max(left, b + .035), right))
                safe = remaining
            if safe:
                left, right = max(safe, key=lambda window: window[1]-window[0])
                if right-left >= .08:
                    start, end = left, right
        audio_quiet = _inside(quiet, start, end)
        vad_clear = vad_status == "ready" and not _overlaps(speech_windows, start - .035, end + .035)
        if conservative_intersection and not speech_windows:
            vad_clear = False
        # Long semantic pauses, low-level inhalation and any missing detector
        # always need a listener even if the amplitude happens to be low.
        uncertain = any(t.get("kind") == "speech" and t.get("status") != "aligned" and
            (t.get("start") is None or t.get("end") is None or
             t["start"] < end + .035 and start - .035 < t["end"]) for t in tokens)
        automatic = bool(not uncertain and audio_quiet and vad_clear and gap < 1.2 and
                         end - start >= .08 and (not strong_boundary if conservative_intersection else not sentence_break))
        fingerprint = f"{before['id']}:{after['id']}:{start:.3f}:{end:.3f}"
        candidate_id = "breath-" + hashlib.sha256(fingerprint.encode()).hexdigest()[:20]
        candidates.append({"id": candidate_id,
                           "kind": kind, "start": round(start, 6),
                           "end": round(end, 6), "gap_start": round(gap_start, 6),
                           "gap_end": round(gap_end, 6),
                           "left_token_id": before["id"], "right_token_id": after["id"],
                           "confidence": "high" if automatic else "review",
                           "default_selected": automatic,
                           "reason": ("两字之间的安静空隙，可保留自然停顿" if automatic else
                                      "句意停顿请试听后决定是否剪短" if sentence_break else
                                      "检测到字间空隙，请试听后决定是否剪短"),
                           "evidence": {"aligned_gap": True,
                                        "low_audio": audio_quiet, "vad_clear": vad_clear}})
    result = {"candidates": candidates[:500], "waveform": waveform,
              "vad_status": vad_status, "quiet_windows": len(quiet)}
    if conservative_intersection:
        result["policy_version"] = "cloud-safe-intersection-v1"
    return result
