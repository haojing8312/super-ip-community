"""Check transcription only when an edit actually needs new speech timing."""
from .media_runner import MediaFailure
from .video_asr import runtime_available


def require_edit_transcription(config, *, timed_sentences=None, reuse=False):
    # Existing timing is validated by its owning renderer, including source,
    # version and cache hashes. Never replace it with a fresh transcription.
    if timed_sentences is not None or reuse or runtime_available(config):
        return
    error = MediaFailure("asr_unavailable", "云语音服务暂不可用，请重新登录或稍后重试；已有转写和剪辑结果会保留。")
    error.details = {"diagnostic_stage": "preflight", "backend": "volcengine_cloud"}
    raise error
