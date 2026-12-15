"""Read bounded, real learning samples through the existing media services.

This module does not discover account works, call a model, or infer authorship
from a nickname. Callers own persistence, user authentication and sample scope.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime, timezone
import threading
import time
from urllib.parse import urlsplit
import uuid

from .discovery import homepage_identity
from .video_download import DownloadFailure
from .video_providers import douyin


PAGE_TIMEOUT_SECONDS = 75
DOWNLOAD_TIMEOUT_SECONDS = 900
TRANSCRIPTION_TIMEOUT_SECONDS = 3600
POLL_INTERVAL_SECONDS = .5
MAX_SAMPLE_TEXT = 60000
PUBLIC_SAMPLE_PROVENANCE = frozenset({"douyin_public_page", "douyin_public_page+local_asr",
                                      "douyin_public_page+cloud_asr", "douyin_public_page+asr"})
_ACTIVE = {"queued", "running"}


class LearningSourceFailure(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


SAMPLE_BUDGET_MESSAGE = (
    "本轮补充作品的读取时间已用完，已保存的原文和证据仍保留。请停止补充样本，重新读取任务上下文；"
    "已有有效证据时，只据现有样本提交覆盖不足的有限报告；没有有效证据时如实说明缺少原文，不能虚构结果。")


def _check_budget(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise LearningSourceFailure("sample_budget_exhausted", SAMPLE_BUDGET_MESSAGE, 409)


def _poll_delay(stage_deadline, budget_deadline):
    deadline = min(stage_deadline, budget_deadline) if budget_deadline is not None else stage_deadline
    return max(0, min(POLL_INTERVAL_SECONDS, deadline - time.monotonic()))


class _ReadStop:
    """Combine caller cancellation with cancellation of this invocation."""
    def __init__(self, parent):
        self.parent = parent
        self.local = threading.Event()

    def is_set(self):
        return self.local.is_set() or bool(self.parent and self.parent.is_set())

    def set(self):
        self.local.set()


def _check_stop(stop):
    if stop.is_set():
        raise LearningSourceFailure("cancelled", "已停止读取学习样本", 409)


def _validate_input(url, mode, homepage_url):
    if mode not in {"shallow", "deep"}:
        raise LearningSourceFailure("invalid_mode", "学习模式必须为浅度或深度")
    if (not isinstance(url, str) or len(url) > 4096 or not url.strip()
            or any(char.isspace() for char in url.strip())):
        raise LearningSourceFailure("invalid_source", "请提供单个公开抖音作品链接")
    # extract_share_url also enforces HTTPS, allowlisted hosts and public DNS.
    url = url.strip()
    if not url.startswith("https://"):
        raise LearningSourceFailure("unsafe_url", "仅支持公开 HTTPS 抖音作品链接")
    if homepage_url:
        try:
            valid_homepage = (isinstance(homepage_url, str)
                              and urlsplit(homepage_url).scheme == "https"
                              and homepage_identity(homepage_url, "douyin") is not None)
        except ValueError:
            valid_homepage = False
        if not valid_homepage:
            raise LearningSourceFailure("invalid_homepage", "请提供有效的抖音账号主页")
    return url


def _read_metadata(url, stop):
    _check_stop(stop)
    canonical = douyin.extract_share_url(url)
    _check_stop(stop)
    result = douyin.fetch_source(canonical, stop=stop)
    _check_stop(stop)
    return result


async def _metadata(url, stop, *, budget_deadline=None):
    _check_budget(budget_deadline)
    task = asyncio.create_task(asyncio.to_thread(_read_metadata, url, stop))
    deadline = time.monotonic() + PAGE_TIMEOUT_SECONDS
    try:
        while not task.done():
            _check_stop(stop)
            _check_budget(budget_deadline)
            if time.monotonic() >= deadline:
                raise LearningSourceFailure("source_timeout", "读取公开作品超时，请稍后重试", 504)
            await asyncio.wait({task}, timeout=_poll_delay(deadline, budget_deadline))
        _check_stop(stop)
        _check_budget(budget_deadline)
        if time.monotonic() >= deadline:
            raise LearningSourceFailure("source_timeout", "读取公开作品超时，请稍后重试", 504)
        return task.result()
    finally:
        if task.done() and not task.cancelled():
            # Budget checks can win after the worker completed with an error;
            # always observe that error instead of leaking an unhandled task.
            task.exception()
        elif not task.done():
            stop.set()
            # HTTP reads have a finite socket timeout. Observe the eventual
            # exception without blocking cancellation on an in-flight request.
            task.add_done_callback(lambda completed: None if completed.cancelled() else completed.exception())


def _job_failure(job, default_code, default_message):
    error = job.get("error") or {}
    code = error.get("code") or default_code
    message = error.get("message") or default_message
    raise LearningSourceFailure(code, message, 409 if job.get("status") in {"cancelled", "interrupted"} else 502)


async def _wait_job(get_job, stop, timeout, stage, *, budget_deadline=None):
    deadline = time.monotonic() + timeout
    while True:
        _check_stop(stop)
        _check_budget(budget_deadline)
        job = get_job()
        _check_stop(stop)
        _check_budget(budget_deadline)
        if time.monotonic() >= deadline:
            raise LearningSourceFailure("source_timeout", f"学习样本{stage}超时，可稍后重试", 504)
        if job is None:
            raise LearningSourceFailure("source_job_missing", "学习样本处理任务不存在", 404)
        if job.get("status") == "succeeded":
            return job
        if job.get("status") not in _ACTIVE:
            _job_failure(job, "source_failed", f"学习样本{stage}失败")
        await asyncio.sleep(_poll_delay(deadline, budget_deadline))


def _bounded_text(text, limitations):
    if not isinstance(text, str) or not text.strip():
        raise LearningSourceFailure("evidence_unavailable", "此作品没有可读取的原文，无法作为学习样本", 422)
    text = text.strip()
    if len(text) > MAX_SAMPLE_TEXT:
        limitations.append(f"原文超过 {MAX_SAMPLE_TEXT} 字，本次仅学习前 {MAX_SAMPLE_TEXT} 字；完整转写仍保留在来源中。")
        return text[:MAX_SAMPLE_TEXT]
    return text


async def read_learning_sample(app, user_id, url, mode, homepage_url="", stop=None, *, timeout_budget=None):
    """Return an evidence record, or raise LearningSourceFailure.

    shallow reads the actual public post caption. deep creates its own download
    and ASR jobs and returns exactly the text created by that ASR job. It never
    substitutes a caption or a model-generated text when ASR is unavailable.
    Cancellation/timeout cancels only the jobs created by this invocation.
    timeout_budget is a shared remaining-time budget for the whole read, not
    a new allowance for every phase. None keeps the existing per-phase limits.
    """
    own_stop = _ReadStop(stop)
    download_job = transcription_job = source_id = None
    manager = None
    succeeded = False
    budget_deadline = None if timeout_budget is None else time.monotonic() + max(0, timeout_budget)
    try:
        url = _validate_input(url, mode, homepage_url)
        _check_stop(own_stop)
        _check_budget(budget_deadline)
        metadata = await _metadata(url, own_stop, budget_deadline=budget_deadline)
        _check_stop(own_stop)
        _check_budget(budget_deadline)
        caption = metadata.get("post_caption") or ""
        actual_account = metadata.get("account_url")
        actual_identity = homepage_identity(actual_account, "douyin") if actual_account else None
        expected_identity = homepage_identity(homepage_url, "douyin") if homepage_url else None
        account_match = (actual_identity == expected_identity
                         if actual_identity and expected_identity else None)
        limitations = []
        if expected_identity and actual_identity is None:
            limitations.append("平台未提供可核对的作者账号标识，尚不能确认该作品属于所填主页；作者昵称不能作为归属证明。")
        elif account_match is False:
            limitations.append("作品中明确的作者账号与所填主页不一致，不可将其作为该账号的自动采集样本。")
        sample_id = str(uuid.uuid4())
        result = {"id": sample_id, "source_url": metadata["source_url"],
                  "title": caption.splitlines()[0][:160] if caption.strip() else f"抖音作品 {metadata['platform_video_id']}",
                  "text": "", "text_kind": "post_caption", "source_id": None,
                  "text_id": None, "observed_at": datetime.now(timezone.utc).isoformat(),
                  "provenance": "douyin_public_page", "author": metadata.get("author") or "",
                  "account_url": actual_account if actual_identity else None,
                  "account_match": account_match, "limitations": limitations,
                  "download_job_id": None, "transcription_job_id": None}
        if mode == "shallow":
            limitations.append("本样本是平台发布文案，未读取视频口播全文；不能据此判断口播节奏或完整行文结构。")
            result["text"] = _bounded_text(caption, limitations)
        else:
            manager = app.state.video_downloads
            _check_stop(own_stop)
            _check_budget(budget_deadline)
            # Creation is synchronous so cancellation cannot lose a returned job
            # ID between the service accepting work and recording ownership.
            download_job = manager.create_download(user_id, f"learning-{sample_id}-download", metadata["source_url"])
            done = await _wait_job(lambda: manager.get_download(user_id, download_job["id"]), own_stop,
                                   DOWNLOAD_TIMEOUT_SECONDS, "下载", budget_deadline=budget_deadline)
            source_id = done.get("video_source_id")
            source = manager.get_source(user_id, source_id) if source_id else None
            _check_stop(own_stop)
            _check_budget(budget_deadline)
            if not source or source.get("platform_video_id") != metadata.get("platform_video_id"):
                raise LearningSourceFailure("source_mismatch", "下载结果与学习作品不一致", 409)
            _check_stop(own_stop)
            _check_budget(budget_deadline)
            transcription_job = manager.create_transcription(user_id, source_id, f"learning-{sample_id}-asr")
            transcribed = await _wait_job(lambda: manager.get_transcription(user_id, source_id, transcription_job["id"]),
                                          own_stop, TRANSCRIPTION_TIMEOUT_SECONDS, "转写", budget_deadline=budget_deadline)
            text_id = transcribed.get("text_id")
            text = manager.get_text(user_id, source_id, text_id) if text_id else None
            _check_stop(own_stop)
            _check_budget(budget_deadline)
            if not text or text.get("kind") != "transcript":
                raise LearningSourceFailure("transcript_missing", "转写任务未保存可核对的原文", 502)
            speech_backend = text.get("backend")
            if speech_backend == "volcengine_cloud":
                speech_label, provenance = "云语音识别", "douyin_public_page+cloud_asr"
            elif speech_backend == "faster_whisper_local":
                speech_label, provenance = "本地语音识别", "douyin_public_page+local_asr"
            else:
                speech_label, provenance = "语音识别", "douyin_public_page+asr"
            limitations.append(f"口播原文由{speech_label}生成，可能有识别误差；本次未进行画面或音色分析。")
            result.update(text=_bounded_text(text.get("text"), limitations), text_kind="transcript",
                          source_id=source_id, text_id=text_id, provenance=provenance, speech_backend=speech_backend,
                          observed_at=datetime.now(timezone.utc).isoformat(),
                          download_job_id=download_job["id"], transcription_job_id=transcription_job["id"])
        _check_stop(own_stop)
        _check_budget(budget_deadline)
        succeeded = True
        return result
    except douyin.ProviderFailure as exc:
        raise LearningSourceFailure(exc.code, exc.message, 502 if exc.code == "platform_unavailable" else 400) from None
    except DownloadFailure as exc:
        raise LearningSourceFailure(exc.code, exc.message, exc.status) from None
    finally:
        if not succeeded:
            own_stop.set()
            if manager is not None:
                # Never cancel an existing/shared task: IDs are scoped to this
                # helper's unique request ID and newly downloaded source.
                if transcription_job is not None:
                    with suppress(DownloadFailure):
                        manager.cancel_transcription(user_id, source_id, transcription_job["id"])
                if download_job is not None:
                    with suppress(DownloadFailure):
                        manager.cancel_download(user_id, download_job["id"])
