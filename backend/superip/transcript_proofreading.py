"""One-pass optional correction; retain complete ASR text when AI is unavailable."""
from __future__ import annotations
from .ai_policies import render_policy, builtin_text, capture as capture_policy, scope as policy_scope

from collections import Counter
from difflib import SequenceMatcher
import json
import logging
import re
import subprocess

from .transcript_runner import run_proofreading
from .video_asr import AsrFailure
from .text_script import SIMPLIFIED_PROMPT, simplified, transcript


PROMPT = builtin_text('transcript-proofreading.system')


logger = logging.getLogger(__name__)

class CorrectionRejected(ValueError):
    def __init__(self, reason="content_changed"):
        self.reason = reason
        super().__init__(reason)


def _plain(text):
    return "".join(c.casefold() for c in text if c.isalnum())


def _numbers(text):
    # Digits in ASR's mixed English words (e.g. s6 -> skill) are not standalone
    # quantities. Still protect dates, decimals, percentages and 5kg-style units.
    return re.findall(r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?", text)


def validate_correction(original, result):
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        raise CorrectionRejected("invalid_response")
    text = simplified(result["text"].strip())
    before, after = _plain(simplified(original)), _plain(text)
    uncertain = result.get("uncertain_terms", [])
    if (not before or not after or len(text) > 30000 or "\ufffd" in text
            or not .85 <= len(after) / len(before) <= 1.2
            or SequenceMatcher(None, before, after, autojunk=False).ratio() < .72):
        raise CorrectionRejected("content_changed")
    if Counter(_numbers(original)) != Counter(_numbers(text)):
        raise CorrectionRejected("numbers_changed")
    if (not isinstance(uncertain, list) or len(uncertain) > 20
            or any(not isinstance(term, str) or not term.strip() or len(term) > 100
                   or term not in original for term in uncertain)):
        raise CorrectionRejected("invalid_uncertainty")
    return text, uncertain


def proofread(config, original, caption, directory, *, app=None, user=None, stop=None):
    payload = json.dumps({"transcript": original, "post_caption": caption[:4000]}, ensure_ascii=False)
    # One pass, no model self-review or second generation. Longer supported
    # transcripts get output time, but never an extended wait for the first text.
    from .ai_policies import model_for
    from copy import copy
    selected_model = model_for("transcript-proofreading.system", config.model)
    if selected_model != config.model:
        config = copy(config)
        config.model = selected_model
    text = run_proofreading(config, render_policy('transcript-proofreading.system', PROMPT), payload, directory, app=app, user=user,
                            stop=stop, timeout=min(45, max(30, len(original) / 500)), first_text_timeout=15)
    try:
        return validate_correction(original, {"text": text})
    except CorrectionRejected as exc:
        logger.warning("Proofreading rejected: reason=%s source_chars=%s", exc.reason, len(original))
        raise


class ExtractionProofreader:
    def __init__(self, app, user):
        self.app, self.user = app, user
        self.stamp = app.state.local_agent_session_stamp()
        self.config = app.state.local_agent_config(user)
        self.policy_snapshot = capture_policy("transcript-proofreading.")

    def check(self, stop):
        if stop.is_set():
            raise AsrFailure("cancelled", "文案提取已取消")
        if self.stamp != self.app.state.local_agent_session_stamp():
            raise AsrFailure("session_changed", "登录状态已变化，本次提取已停止，请重新登录后重试")

    def __call__(self, result, caption, directory, stop):
        with policy_scope(self.policy_snapshot):
            return self._proofread_with_policy(result, caption, directory, stop)

    def _proofread_with_policy(self, result, caption, directory, stop):
        self.check(stop)
        result = transcript(result)
        if not _plain(result.get('text', '')):
            raise AsrFailure('empty_transcript', '没有识别到可用的口播文字，请检查音视频声音后重试')
        owner = self
        class Guard:
            def is_set(self):
                owner.check(stop)
                return False
        def original_copy(code, message):
            self.check(stop)
            return {**result, 'proofread': False, 'uncertain_terms': [],
                    'proofreading_model': self.config.model, 'proofreading_error_code': code,
                    'proofreading_warning': '；'.join(v for v in (result.get('proofreading_warning'),message) if v)}
        if len(result['text'])>24000:
            return original_copy('proofreading_skipped_long_source','文字稿较长，已完整保存识别原稿；请按需分段校对和使用。')
        try:
            text, uncertain = proofread(self.config, result["text"], caption, directory,
                                       app=self.app, user=self.user, stop=Guard())
        except CorrectionRejected as exc:
            return original_copy('proofreading_rejected', '自动校对结果不够可靠，已保留完整的原始识别稿。请核对数字、名称和专业词后继续。')
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            logger.warning("Proofreading timed out: source_chars=%s", len(result["text"]))
            return original_copy('proofreading_timeout', '自动校对等待超时，已保留完整的原始识别稿。你可以核对后继续。')
        except (ValueError, RuntimeError, OSError) as exc:
            return original_copy('proofreading_failed', '自动校对暂时不可用，已保留完整的原始识别稿。你可以核对后继续。')
        self.check(stop)
        # A wording change cannot inherit raw timestamps. An identical response
        # keeps the real ASR timing instead of forcing another recognition pass.
        text = simplified(text)
        return {**result, "text": text, "segments": result.get('segments') if text == result['text'] else None, "uncertain_terms": uncertain,
                "proofread": True, "proofreading_model": self.config.model}
