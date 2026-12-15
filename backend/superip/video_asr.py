"""Cloud speech execution; historical transcripts remain readable without local models."""
from __future__ import annotations
import math
from pathlib import Path

class AsrFailure(Exception):
    def __init__(self, code, message, *, details=None):
        self.code, self.message = code, message
        self.details = details or {}
        super().__init__(message)


def runtime_available(config=None):
    from .cloud_speech import binding
    return binding(config)[0] is not None


def readiness(config=None):
    available = runtime_available(config)
    return {"available": available, "backend": "volcengine_cloud", "configured": available,
            "missing": [] if available else ["cloud_speech"], "requires_fee_confirmation": True,
            "no_model_download": True,
            "message": "云语音按音频时长计费，处理前确认积分" if available else "云语音服务暂不可用，请重新登录或稍后重试；历史记录和结果仍可查看。"}


def transcribe(video_path: Path, output_dir: Path, stop, *, config=None, timeout=3600, progress=None):
    if stop.is_set():
        raise AsrFailure("cancelled", "语音识别已中断")
    from .cloud_speech import binding
    service, user = binding(config)
    if service is not None:
        try:
            return service.obtain(user, video_path, output_dir, stop, config or {}, progress=progress or (config or {}).get('_speech_progress'))
        except Exception as exc:
            if isinstance(exc, AsrFailure): raise
            from .cloud_media import CloudMediaError
            from .media_runner import MediaFailure
            from .edit_task_support import failure_evidence
            known = isinstance(exc, (CloudMediaError, MediaFailure))
            evidence = failure_evidence(getattr(exc, "details", {})) if known else {}
            evidence.setdefault("diagnostic_stage", "cloud_speech")
            raise AsrFailure(exc.code if known else "cloud_speech_unavailable",
                             exc.message if known else "云端语音处理未完成，请查看原任务或导出故障资料",
                             details={**evidence, "backend": "volcengine_cloud", "exception_type": type(exc).__name__}) from exc
    raise AsrFailure("local_speech_retired", "本机语音识别已停止支持；历史记录和结果仍可查看。需要重新识别时，请新建云端转写并确认费用。",
                     details={"diagnostic_stage": "preflight"})


def validate_transcript(result):
    """Reject malformed timing before it can break editing or produce false success."""
    if not isinstance(result, dict) or not isinstance(result.get("segments"), list):
        raise AsrFailure("asr_result_invalid", "语音识别结果结构无效，请重试转写")
    segments = result["segments"]
    from .speech_segments import MAX_TRANSCRIPT_ROWS,MAX_TRANSCRIPT_CHARS
    if len(segments) > MAX_TRANSCRIPT_ROWS:
        raise AsrFailure("transcript_too_large", "识别结果超过工作台上限")
    previous_start = -1.0
    for item in segments:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise AsrFailure("asr_result_invalid", "语音识别文本结构无效，请重试转写")
        start, end = item.get("start"), item.get("end")
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(end)
                or start < 0 or end <= start or start < previous_start):
            raise AsrFailure("asr_timestamps_invalid", "语音识别时间轴无效，请重试转写后再进入剪辑")
        previous_start = start
    text = "".join(item["text"] for item in segments).strip()
    if not text:
        raise AsrFailure("empty_transcript", "视频中没有识别到可用语音")
    if len(text) > MAX_TRANSCRIPT_CHARS:
        raise AsrFailure("transcript_too_large", "识别文本超过工作台上限")
    return segments, text
