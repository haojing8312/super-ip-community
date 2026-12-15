"""Cloud word timing and validation of retained historical transcripts."""
from __future__ import annotations
import math
from .video_asr import AsrFailure, validate_transcript

def validate_timed_transcript(result):
    segments, _ = validate_transcript(result)
    sentences, notes = [], []
    for index, segment in enumerate(segments):
        words = segment.get("words")
        valid = isinstance(words, list) and bool(words) and len(words) <= 20000
        previous_end = segment["start"]
        if valid:
            for word in words:
                if not isinstance(word, dict):
                    valid = False
                    break
                start, end = word.get("start"), word.get("end")
                if (not isinstance(word.get("text"), str) or not word["text"].strip()
                        or type(start) not in (int, float) or type(end) not in (int, float)
                        or not math.isfinite(start) or not math.isfinite(end)
                        or start < previous_end - 1e-6 or end <= start
                        or end > segment["end"] + 1e-6):
                    valid = False
                    break
                previous_end = end
            if valid and "".join(w["text"] for w in words).strip() != segment["text"].strip():
                valid = False
        sentence_id = f"sentence-{index + 1:04d}"
        sentences.append({"id": sentence_id, "text": segment["text"],
                          "start": segment["start"], "end": segment["end"],
                          "words": [{"text": w["text"], "start": w["start"], "end": w["end"]}
                                    for w in words] if valid else []})
        if not valid:
            notes.append({"sentence_id": sentence_id, "code": "sentence_anchor_only",
                          "message": "这句话缺少可靠的词语时间，仅按整句安排画面。"})
    return sentences, notes


def transcribe_timed(source, directory, stop, config=None, *, timeout=3600):
    """Return measured cloud sentence/word times without a local fallback."""
    if stop.is_set():
        raise AsrFailure("cancelled", "语音识别已中断")
    from .cloud_speech import binding
    service, user = binding(config)
    if service is not None:
        try:
            result = service.obtain(user, source, directory, stop, config or {})
            from .prepared_speech import validate_rows
            return validate_rows(result["segments"])
        except Exception as exc:
            raise AsrFailure(getattr(exc, "code", "cloud_speech_unavailable"),
                             getattr(exc, "message", "云语音暂时不可用，请查看原任务")) from None
    raise AsrFailure("local_speech_retired", "本机语音识别已停止支持；请复用历史结果，或新建云端转写并确认费用。",
                     details={"diagnostic_stage": "preflight"})
