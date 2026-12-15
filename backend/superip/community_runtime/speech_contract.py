"""Measured source-clock speech results, shared by cloud execution adapters."""
import math
from .errors import CloudError

VERSION = "speech-analysis-v1"
OPERATIONS = frozenset({"speech_transcribe", "speech_align"})
MODELS = {"volc-bigasr-turbo": "speech_transcribe", "volc-subtitle-align": "speech_align"}

def spoken(text):
    return "".join(c for c in text if c.isalnum()).casefold()

def number(value):
    return type(value) in (int, float) and math.isfinite(value)

def normalize(body, duration, source_sha, *, supplied_text=None):
    result = body.get("result", body)
    if not isinstance(result, dict): raise CloudError("speech_result_invalid")
    rows = result.get("utterances")
    if not isinstance(rows, list) or not 0 < len(rows) <= 20000:
        raise CloudError("speech_result_invalid")
    segments, previous = [], 0.0
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            raise CloudError("speech_result_invalid")
        text = row["text"]
        if not text.strip(): continue
        a, b = row.get("start_time"), row.get("end_time")
        if not number(a) or not number(b) or not 0 <= a < b <= duration*1000+100:
            raise CloudError("speech_result_invalid")
        start, end = a/1000, min(b/1000, duration)
        if start < previous-.001: raise CloudError("speech_result_invalid")
        previous = end
        words, last = [], start
        raw = row.get("words", [])
        if not isinstance(raw, list) or len(raw) > 30000: raise CloudError("speech_result_invalid")
        for word in raw:
            if not isinstance(word, dict) or not isinstance(word.get("text"), str):
                raise CloudError("speech_result_invalid")
            value = word["text"].strip()
            if not spoken(value): continue
            left, right = word.get("start_time"), word.get("end_time")
            # Alignment runs on decoded audio. A final millisecond stamp can
            # extend a few milliseconds beyond the container sample clock.
            # Clamp only the terminal word, within its own measured sentence.
            if (i == len(rows)-1 and word is raw[-1] and number(right)
                    and duration*1000 < right <= min(b, duration*1000+5)):
                right = duration*1000
            if (not number(left) or not number(right) or left/1000 < last-.001
                    or not start-.001 <= left/1000 < right/1000 <= end+.001):
                raise CloudError("speech_result_invalid")
            last = right/1000
            words.append({"text":value,"start":left/1000,"end":right/1000,
                          "timing_source":"model_measured","short_interval":right-left<55})
        if words and spoken("".join(w["text"] for w in words)) != spoken(text):
            raise CloudError("speech_result_invalid")
        segments.append({"id":f"sentence-{i+1:04d}","text":text,"start":start,"end":end,"words":words})
    if not segments or sum(len(s["text"]) for s in segments)>150000:
        raise CloudError("speech_result_invalid")
    text = "".join(s["text"] for s in segments)
    if supplied_text is not None and spoken(text) != spoken(supplied_text):
        raise CloudError("speech_text_mismatch")
    return {"schema":VERSION,"source_sha256":source_sha,"duration_seconds":duration,
            "text":text,"segments":segments,"language":"zh","provider":"volcengine",
            "timing_source":"model_measured","supplied_text":supplied_text}
