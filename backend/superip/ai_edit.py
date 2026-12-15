"""Account-scoped editing of one already-recorded talking-head video.

The media source and ASR transcript come from the existing video-source
catalog. This module owns only edit decisions, timeline mapping and durable
exports; it never treats a suggested cut as an applied cut.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import time
from typing import Literal
import uuid

from fastapi import APIRouter, Depends, Request
from .task_speech_fees import mcp_task_start
from .business_number_store import assign_number
from .local_files import file_route

from fastapi.responses import FileResponse
from pydantic import Field

from .ai_edit_alignment import (AlignmentFailure, align_segments,
                                readiness as alignment_readiness)
from .ai_edit_breaths import analyze as analyze_breaths
from .ip_profile import StrictInput, encoded
from .media import load_config, now
from .ffmpeg_filters import filter_graph_args
from .media_runner import MediaFailure, probe_media, run_command
from .production_edit import render_edit, validate_segments
from .video_asr import AsrFailure, runtime_available, transcribe


MIN_FREE_AFTER_WRITE = 1024 * 1024 * 1024
RENDER_PROFILE = "h264-fast-crf20-aac192k-shortfade-v2"


class AiEditFailure(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


class CreateProject(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    source_id: str = Field(min_length=1, max_length=128)


class CreateFromMedia(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    media_job_id: str = Field(min_length=1, max_length=128)


class Cut(StrictInput):
    start: float
    end: float
    reason: str = Field(default="用户选择删除", max_length=300)


class SaveVersion(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1)
    remove: list[Cut] = Field(min_length=1, max_length=100)


class VersionAction(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1)


class RestoreVersion(VersionAction):
    target_version: int = Field(ge=1)


class TranscriptEdit(VersionAction):
    segments: list[dict] = Field(min_length=1, max_length=1000)


class TokenRemoval(VersionAction):
    alignment_id: str = Field(min_length=1, max_length=128)
    token_ids: list[str] = Field(min_length=1, max_length=100)


class BreathAnalysisRequest(StrictInput):
    expected_version: int = Field(ge=1)


class BreathApply(VersionAction):
    candidate_ids: list[str] = Field(min_length=1, max_length=100)


class CaptionStyle(StrictInput):
    font: str | None = Field(default=None, max_length=260)
    font_size: float | None = Field(default=None, ge=8, le=300)
    color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_width: float | None = Field(default=None, ge=0, le=20)
    position: Literal["bottom", "middle", "top"] | None = None


class _CombinedStop:
    def __init__(self, local: threading.Event, service: threading.Event):
        self.local, self.service = local, service

    def is_set(self) -> bool:
        return self.local.is_set() or self.service.is_set()

    def wait(self, seconds: float) -> bool:
        until = time.monotonic() + seconds
        while not self.is_set():
            remaining = until - time.monotonic()
            if remaining <= 0:
                break
            self.local.wait(min(remaining, .05))
        return self.is_set()


class _CancelableStop:
    """Make a cancel signal and the final edit commit mutually exclusive."""

    def __init__(self):
        self.event = threading.Event()
        self.lock = threading.RLock()

    def set(self) -> None:
        with self.lock:
            self.event.set()

    def is_set(self) -> bool:
        return self.event.is_set()

    def wait(self, seconds: float) -> bool:
        return self.event.wait(seconds)

    @contextmanager
    def commit_guard(self):
        with self.lock:
            yield


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _edl_hash(intervals: list[list[float]]) -> str:
    return hashlib.sha256(json.dumps(intervals, separators=(",", ":")).encode()).hexdigest()


def _mapping(intervals: list[list[float]]) -> list[dict]:
    result, offset = [], 0.0
    for start, end in intervals:
        result.append({"source_start": round(start, 6), "source_end": round(end, 6),
                       "output_start": round(offset, 6), "output_end": round(offset + end - start, 6)})
        offset += end - start
    return result


def _filter_graph(intervals: list[list[float]]) -> str:
    graph, labels = [], []
    for index, (start, end) in enumerate(intervals):
        audio_length = end - start
        fade = min(.008, audio_length / 4)
        graph.append(f"[0:v:0]trim=start={start:.6f}:end={end:.6f},setpts=PTS-STARTPTS,"
                     f"scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1[v{index}]")
        graph.append(f"[0:a:0]atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:st=0:d={fade:.6f},"
                     f"afade=t=out:st={audio_length - fade:.6f}:d={fade:.6f}[a{index}]")
        labels.append(f"[v{index}][a{index}]")
    graph.append("".join(labels) + f"concat=n={len(intervals)}:v=1:a=1[vout][aout]")
    return ";\n".join(graph)


def _mapped_transcript(transcript: list[dict], intervals: list[list[float]]) -> tuple[list[dict], list[str]]:
    """Omit partially cut ASR rows: their unchanged words would be inaccurate."""
    captions, review = [], []
    for row in transcript:
        overlaps = [(max(a, row["start"]), min(b, row["end"])) for a, b in intervals]
        visible = sum(max(0.0, b - a) for a, b in overlaps)
        if visible < .01:
            continue
        full = next((item for item in _mapping(intervals)
                     if item["source_start"] <= row["start"] + .001
                     and row["end"] <= item["source_end"] + .001), None)
        if full is None:
            review.append(row["id"])
            continue
        captions.append({"id": row["id"], "source_start": row["start"], "source_end": row["end"],
                         "start": round(full["output_start"] + row["start"] - full["source_start"], 6),
                         "end": round(full["output_start"] + row["end"] - full["source_start"], 6),
                         "text": row["text"]})
    return captions, review


def _mapped_aligned_transcript(transcript: list[dict], intervals: list[list[float]],
                               alignment: dict | None) -> tuple[list[dict], list[str]]:
    """Map surviving speech units, never reuse words that were actually cut."""
    if not alignment or not alignment.get("tokens"):
        return _mapped_transcript(transcript, intervals)
    token_rows: dict[str, list[dict]] = {}
    for token in alignment["tokens"]:
        token_rows.setdefault(token["segment_id"], []).append(token)
    mapping = _mapping(intervals)
    captions, review = [], []
    for row in transcript:
        tokens = sorted(token_rows.get(row["id"], []), key=lambda token: token["index"])
        if not tokens:
            old, flagged = _mapped_transcript([row], intervals)
            captions.extend(old)
            review.extend(flagged)
            continue
        speech = [token for token in tokens if token["kind"] == "speech"]
        mapped_words = {}
        unsafe = False
        for token in speech:
            start, end = token.get("start"), token.get("end")
            if token.get("status") != "aligned" or start is None or end is None:
                unsafe = True
                break
            section = next((item for item in mapping if
                            item["source_start"] <= start + .001 and
                            end <= item["source_end"] + .001), None)
            if section is not None:
                mapped_words[token["index"]] = (
                    round(section["output_start"] + start - section["source_start"], 6),
                    round(section["output_start"] + end - section["source_start"], 6), token)
            elif any(min(end, item["source_end"]) - max(start, item["source_start"]) > .005
                     for item in mapping):
                unsafe = True
                break
        if unsafe:
            old, flagged = _mapped_transcript([row], intervals)
            if flagged:
                review.append(row["id"])
            else:
                captions.extend(old)
            continue
        if not mapped_words:
            continue
        kept_indices = set(mapped_words)
        display = []
        for position, token in enumerate(tokens):
            if token["kind"] == "speech":
                if token["index"] in kept_indices:
                    display.append(token["text"])
            else:
                previous = next((near for near in reversed(tokens[:position]) if near["kind"] == "speech"), None)
                following = next((near for near in tokens[position + 1:] if near["kind"] == "speech"), None)
                neighbor = previous if previous is not None else following
                if neighbor and neighbor["index"] in kept_indices:
                    display.append(token["text"])
        spoken_kept = [mapped_words[index] for index in sorted(kept_indices)]
        text = "".join(display).strip()
        if text:
            captions.append({"id": row["id"], "source_start": spoken_kept[0][2]["start"],
                             "source_end": spoken_kept[-1][2]["end"],
                             "start": spoken_kept[0][0], "end": spoken_kept[-1][1],
                             "text": text})
    return captions, review


def _subtract(intervals: list[list[float]], cuts: list[dict]) -> list[list[float]]:
    kept = intervals
    for cut in cuts:
        following = []
        for left, right in kept:
            if cut["end"] <= left or cut["start"] >= right:
                following.append([left, right])
                continue
            if cut["start"] > left:
                following.append([left, min(right, cut["start"])])
            if cut["end"] < right:
                following.append([max(left, cut["end"]), right])
        if len(following) == len(kept) and following == kept:
            raise AiEditFailure(409, "already_removed", "所选区间已被删除，请刷新时间轴")
        kept = following
    if not kept or sum(b - a for a, b in kept) < .5:
        raise AiEditFailure(400, "empty_edit", "剪辑后至少保留半秒音视频")
    if any(b - a < .15 for a, b in kept):
        raise AiEditFailure(400, "short_fragment", "剪切会留下不足 0.15 秒的碎片，请调整切点")
    if len(kept) > 101:
        raise AiEditFailure(400, "too_many_cuts", "单个版本最多保留 101 段")
    return [[round(a, 6), round(b, 6)] for a, b in kept]


class AiEditService:
    """Persistent project service. Every public method takes the account ID."""

    def __init__(self, store, media, video_downloads):
        self.store, self.media, self.video_downloads = store, media, video_downloads
        self.root = (media.root / "ai-edit").resolve()
        self.lock = threading.RLock()
        self.create_lock = threading.RLock()
        self.project_locks: dict[str, threading.RLock] = {}
        self.transcription_events: dict[str, threading.Event] = {}
        self.alignment_events: dict[str, threading.Event] = {}
        self.breath_events: dict[str, _CancelableStop] = {}
        with self.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS ai_edit_projects ("
                       "id TEXT PRIMARY KEY,user_id TEXT NOT NULL,source_id TEXT NOT NULL,"
                       "request_id TEXT NOT NULL,payload TEXT NOT NULL,value TEXT NOT NULL,"
                       "UNIQUE(user_id,request_id))")
            db.execute("CREATE INDEX IF NOT EXISTS ai_edit_projects_user "
                       "ON ai_edit_projects(user_id)")
            from .ai_edit_media_import import initialize as initialize_media_imports
            initialize_media_imports(db)
            db.execute("CREATE TABLE IF NOT EXISTS ai_edit_transcriptions ("
                       "id TEXT PRIMARY KEY,user_id TEXT NOT NULL,project_id TEXT NOT NULL,"
                       "request_id TEXT NOT NULL,expected_version INTEGER NOT NULL,"
                       "status TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))")
            db.execute("CREATE INDEX IF NOT EXISTS ai_edit_transcriptions_project "
                       "ON ai_edit_transcriptions(user_id,project_id)")
            db.execute("CREATE TABLE IF NOT EXISTS ai_edit_alignments ("
                       "id TEXT PRIMARY KEY,user_id TEXT NOT NULL,project_id TEXT NOT NULL,"
                       "value TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS ai_edit_alignments_project "
                       "ON ai_edit_alignments(user_id,project_id)")
            db.execute("CREATE TABLE IF NOT EXISTS ai_edit_alignment_jobs ("
                       "id TEXT PRIMARY KEY,user_id TEXT NOT NULL,project_id TEXT NOT NULL,"
                       "request_id TEXT NOT NULL,expected_version INTEGER NOT NULL,"
                       "status TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))")
            db.execute("CREATE INDEX IF NOT EXISTS ai_edit_alignment_jobs_project "
                       "ON ai_edit_alignment_jobs(user_id,project_id)")
            db.execute("CREATE TABLE IF NOT EXISTS ai_edit_breath_jobs ("
                       "id TEXT PRIMARY KEY,user_id TEXT NOT NULL,project_id TEXT NOT NULL,"
                       "request_id TEXT NOT NULL,expected_version INTEGER NOT NULL,"
                       "status TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))")
            db.execute("CREATE INDEX IF NOT EXISTS ai_edit_breath_jobs_project "
                       "ON ai_edit_breath_jobs(user_id,project_id)")
            for row in db.execute("SELECT id,value FROM ai_edit_transcriptions WHERE status IN ('queued','running')"):
                value = json.loads(row["value"])
                value.update(status="interrupted", stage="服务重启，转写已中断",
                             error={"code": "interrupted", "message": "服务重启后请重新发起转写"},
                             updated_at=now())
                db.execute("UPDATE ai_edit_transcriptions SET status='interrupted',value=? WHERE id=?",
                           (encoded(value), row["id"]))
            for row in db.execute("SELECT id,value FROM ai_edit_alignment_jobs WHERE status IN ('queued','running')"):
                value = json.loads(row["value"])
                value.update(status="interrupted", stage="服务重启，字级对齐已中断",
                             error={"code": "interrupted", "message": "请重新发起字级对齐"},
                             updated_at=now())
                db.execute("UPDATE ai_edit_alignment_jobs SET status='interrupted',value=? WHERE id=?",
                           (encoded(value), row["id"]))
            for row in db.execute("SELECT id,value FROM ai_edit_breath_jobs WHERE status IN ('queued','running')"):
                value = json.loads(row["value"])
                value.update(status="interrupted", stage="服务重启，自动初剪已中断",
                             error={"code": "interrupted", "message": "请重新发起自动初剪"},
                             updated_at=now())
                db.execute("UPDATE ai_edit_breath_jobs SET status='interrupted',value=? WHERE id=?",
                           (encoded(value), row["id"]))

    def _project_lock(self, project_id: str) -> threading.RLock:
        with self.lock:
            return self.project_locks.setdefault(project_id, threading.RLock())

    @staticmethod
    def _require_space(root: Path, required_bytes: int) -> None:
        """Reserve the expected copy/render footprint and a shared 1 GiB margin."""
        try:
            free = shutil.disk_usage(root).free
        except OSError as exc:
            raise AiEditFailure(503, "disk_unavailable", "无法检查剪辑工作目录的磁盘剩余空间") from exc
        if free < required_bytes + MIN_FREE_AFTER_WRITE:
            needed_gb = (required_bytes + MIN_FREE_AFTER_WRITE) / (1024 ** 3)
            raise AiEditFailure(409, "insufficient_disk",
                                f"磁盘空间不足，本次操作需预留约 {needed_gb:.1f} GiB；请释放空间后重试")

    @staticmethod
    def _check_stop(stop: threading.Event) -> None:
        if stop.is_set():
            raise AiEditFailure(409, "interrupted", "剪辑任务已中断，未交付新成片")

    @staticmethod
    def _commit_guard(stop):
        guard = getattr(stop, "commit_guard", None)
        return guard() if callable(guard) else nullcontext()

    @classmethod
    def _copy_with_stop(cls, source: Path, target: Path, stop: threading.Event) -> None:
        with source.open("rb") as reader, target.open("wb") as writer:
            while block := reader.read(1024 * 1024):
                cls._check_stop(stop)
                writer.write(block)
        cls._check_stop(stop)

    @classmethod
    def _decode_with_stop(cls, path: Path, ffmpeg: str, stop: threading.Event,
                          duration: float) -> None:
        cls._check_stop(stop)
        run_command([ffmpeg, "-v", "error", "-xerror", "-err_detect", "explode",
                     "-i", path, "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
                    cwd=path.parent, env=None, log=path.parent / "decode.log", stop=stop,
                    timeout=max(300, min(7200, duration * 4)))
        cls._check_stop(stop)

    @staticmethod
    def _estimated_output_size(source_size: int, duration: float, width: int, height: int) -> int:
        # Allow for a low-bitrate source expanding under quality-based H.264.
        pixels = max(1, width * height)
        bytes_per_second = max(250_000, int(1_000_000 * pixels / (1920 * 1080)))
        return max(source_size * 2, int(duration * bytes_per_second))

    def _verified_media_job(self, user_id: str, project: dict, version: int,
                            media_id: str | None, origin: str, *, base_id: str | None = None,
                            template: str | None = None, style: dict | None = None) -> dict | None:
        if not media_id:
            return None
        row = self.store.one("SELECT value,status FROM media_jobs WHERE id=? AND user_id=?",
                             (media_id, user_id))
        if row is None or row["status"] != "succeeded":
            return None
        value = json.loads(row["value"])
        metadata = value.get("output_metadata") or {}
        target = (self.media.root / media_id / "final.mp4").resolve()
        if (target.parent != self.media.root.resolve() / media_id or
                value.get("output_path") != str(target) or value.get("origin") != origin or
                metadata.get("ai_edit_project_id") != project["id"] or
                metadata.get("ai_edit_version") != version or
                metadata.get("source_sha256") != project["source_sha256"] or
                not target.is_file() or not metadata.get("sha256")):
            return None
        if base_id is not None and metadata.get("base_media_job_id") != base_id:
            return None
        if template is not None and metadata.get("template") != template:
            return None
        if style is not None and metadata.get("style") != style:
            return None
        if origin == "ai_edit" and metadata.get("render_profile") != RENDER_PROFILE:
            return None
        return value if _hash_file(target) == metadata["sha256"] else None

    def _read(self, user_id: str, project_id: str) -> dict:
        row = self.store.one("SELECT value FROM ai_edit_projects WHERE id=? AND user_id=?",
                             (project_id, user_id))
        if row is None:
            raise AiEditFailure(404, "not_found", "剪辑项目不存在")
        return json.loads(row["value"])

    def _alignment(self, project: dict, version: dict | None = None) -> dict | None:
        current = version or project["versions"][-1]
        alignment_id = current.get("alignment_id")
        if not alignment_id:
            return None
        row = self.store.one("SELECT value FROM ai_edit_alignments WHERE id=? AND user_id=? "
                             "AND project_id=?", (alignment_id, project["user_id"], project["id"]))
        return json.loads(row["value"]) if row else None

    @staticmethod
    def _display_alignment(alignment: dict, current: dict) -> dict:
        mapping = _mapping(current["kept"])
        tokens = []
        for token in alignment["tokens"]:
            item = dict(token)
            if item["kind"] == "speech" and item.get("start") is not None:
                item["deleted"] = not any(
                    interval["source_start"] <= item["start"] + .001 and
                    item["end"] <= interval["source_end"] + .001 for interval in mapping)
            else:
                item["deleted"] = False
            tokens.append(item)
        return {**alignment, "tokens": tokens,
                "status": alignment.get("status", "ready"),
                "applies_to_version": current["number"]}

    def alignment_status(self, user_id: str, project_id: str) -> dict:
        project = self._read(user_id, project_id)
        current = project["versions"][-1]
        aligned = self._alignment(project, current)
        if aligned:
            return self._display_alignment(aligned, current)
        config = load_config(self.store, user_id)
        configured = alignment_readiness(config)["available"]
        ready = alignment_readiness(config) if not configured else None
        return {"id": None, "status": "not_started" if configured else "unavailable",
                "source_version": current["number"], "applies_to_version": current["number"],
                "backend": 'volcengine_cloud', "tokens": [],
                "missing": ready["missing"] if ready else [],
                "message": ready["message"] if ready else '云端逐字分析将在需要时单独确认费用'}

    def _save(self, project: dict) -> None:
        project["updated_at"] = now()
        with self.store.transaction() as db:
            db.execute("UPDATE ai_edit_projects SET value=? WHERE id=? AND user_id=?",
                       (encoded(project), project["id"], project["user_id"]))

    def _source_file(self, project: dict) -> Path:
        directory = (self.root / project["id"]).resolve()
        if directory.parent != self.root:
            raise AiEditFailure(409, "invalid_source", "项目源文件位置无效")
        path = (directory / project["source_filename"]).resolve()
        if path.parent != directory or not path.is_file():
            raise AiEditFailure(409, "asset_missing", "原视频无法读取，请重新导入视频")
        if _hash_file(path) != project["source_sha256"]:
            raise AiEditFailure(409, "asset_changed", "原视频文件已变化，剪辑已暂停，请重新导入视频")
        return path

    def get_source_file(self, user_id: str, project_id: str) -> Path:
        return self._source_file(self._read(user_id, project_id))

    def _public(self, project: dict) -> dict:
        current = project["versions"][-1]
        alignment = self._alignment(project, current)
        mapped, review = _mapped_aligned_transcript(current["transcript"], current["kept"], alignment)
        if current.get("package_template") == "numbered-effect" and current.get("effect_final_transcript"):
            mapped, review = current["effect_final_transcript"], []
        public_alignment = (self._display_alignment(alignment, current)
                            if alignment else None)
        if public_alignment is None:
            config = load_config(self.store, project["user_id"])
            configured = alignment_readiness(config)["available"]
            ready = alignment_readiness(config) if not configured else None
            public_alignment = {"id": None, "status": "not_started" if configured else "unavailable",
                                "source_version": current["number"],
                                "applies_to_version": current["number"],
                                "backend": 'volcengine_cloud', "tokens": [],
                                "missing": ready["missing"] if ready else [],
                                "message": ready["message"] if ready else '云端逐字分析将在需要时单独确认费用'}
        breath_analysis = project.get("breath_analysis")
        applied = []
        seen = set()
        for version in reversed(project["versions"]):
            for cut in version.get("removed", []):
                cid = cut.get("candidate_id")
                if cid and cid not in seen:
                    seen.add(cid)
                    if not any(max(0.0, min(cut["end"], right) - max(cut["start"], left)) > .005
                               for left, right in current["kept"]):
                        applied.append({"id": cid, "start": cut["start"],
                                        "end": cut["end"], "reason": cut.get("reason", "已剪气口")})
        if not breath_analysis:
            breath_analysis = {"status": "not_started", "source_version": current["number"],
                               "candidates": [], "waveform": [], "applied_candidates": applied}
        elif breath_analysis.get("source_version") != current["number"]:
            breath_analysis = {"status": "stale", "source_version": current["number"],
                               "candidates": [], "waveform": breath_analysis.get("waveform", []),
                               "vad_status": breath_analysis.get("vad_status", "unavailable"),
                               "auto_applied": breath_analysis.get("auto_applied", False),
                               "applied_candidates": applied}
        else:
            breath_analysis = {**breath_analysis, "applied_candidates": applied}
        latest = self.store.one("SELECT value FROM ai_edit_transcriptions WHERE user_id=? "
                                "AND project_id=? ORDER BY rowid DESC LIMIT 1",
                                (project["user_id"], project["id"]))
        transcription_job = json.loads(latest["value"]) if latest else None
        latest_breath = self.store.one("SELECT value FROM ai_edit_breath_jobs WHERE user_id=? "
                                       "AND project_id=? ORDER BY rowid DESC LIMIT 1",
                                       (project["user_id"], project["id"]))
        breath_job = json.loads(latest_breath["value"]) if latest_breath else None
        return {key: value for key, value in project.items()
                if key not in {"user_id", "source_filename", "operations", "versions", "transcript",
                               "transcript_status", "unmapped_correction_text", "breath_analysis"}} | {
            "alignment": public_alignment,
            "breath_analysis": breath_analysis,
            "transcript": current["transcript"],
            "transcript_status": current["transcript_status"],
            "unmapped_correction_text": current.get("unmapped_correction_text"),
            "source_file_url": f"/api/ai-edit/projects/{project['id']}/source",
            "active_transcription_job_id": (transcription_job["id"] if transcription_job
                                            and transcription_job["status"] in ("queued", "running") else None),
            "transcription_status": transcription_job["status"] if transcription_job else "not_started",
            "active_breath_job_id": (breath_job["id"] if breath_job and
                                     breath_job["status"] in ("queued", "running") else None),
            "breath_status": breath_job["status"] if breath_job else "not_started",
            "current_version": current["number"],
            "edl_hash": current.get("edl_hash") or _edl_hash(current["kept"]),
            "versions": [{key: value for key, value in version.items()
                          if key not in {"kept", "transcript", "unmapped_correction_text"}}
                         for version in project["versions"]],
            "kept_intervals": _mapping(current["kept"]),
            "output_duration": round(sum(b - a for a, b in current["kept"]), 6),
            "final_transcript": mapped,
            "caption_review_ids": review,
            "media_job_id": current.get("media_job_id"),
            "base_media_job_id": current.get("base_media_job_id"),
            "base_file_url": (f"/api/media/jobs/{current['base_media_job_id']}/file"
                              if current.get("base_media_job_id") else None),
            "package_template": current.get("package_template"),
            "package_style": current.get("package_style"),
            "output_file_url": (f"/api/media/jobs/{current['media_job_id']}/file"
                                if current.get("media_job_id") else None),
        }

    def get_project(self, user_id: str, project_id: str) -> dict:
        return self._public(self._read(user_id, project_id))

    def list_projects(self, user_id: str) -> list[dict]:
        rows = self.store.all("SELECT value FROM ai_edit_projects WHERE user_id=? ORDER BY rowid DESC LIMIT 100",
                              (user_id,))
        return [self._public(json.loads(row["value"])) for row in rows]

    def _latest_transcript(self, user_id: str, source_id: str) -> tuple[list[dict], str | None]:
        rows = self.store.all("SELECT value FROM video_source_texts WHERE user_id=? AND source_id=? "
                              "AND kind='transcript' ORDER BY version DESC", (user_id, source_id))
        for row in rows:
            value = json.loads(row["value"])
            if isinstance(value.get("segments"), list) and value["segments"]:
                return value["segments"], value["id"]
        return [], None

    @staticmethod
    def _validate_timed_segments(segments: list[dict], duration: float) -> list[dict]:
        if len(segments) > 1000:
            raise AiEditFailure(400, "too_many_segments",
                                "分段转写超过 1000 段；请先把口播视频拆短再导入")
        return validate_segments(segments, duration)

    def _unmapped_correction(self, user_id: str, source_id: str,
                             transcript_text_id: str | None) -> str | None:
        """Preserve text-only corrections without pretending they have timecodes."""
        if not transcript_text_id:
            return None
        transcript = self.store.one("SELECT version FROM video_source_texts WHERE id=? "
                                    "AND user_id=? AND source_id=?",
                                    (transcript_text_id, user_id, source_id))
        latest = self.store.one("SELECT value,version FROM video_source_texts WHERE user_id=? "
                                "AND source_id=? AND kind='user_correction' ORDER BY version DESC LIMIT 1",
                                (user_id, source_id))
        if latest and transcript and latest["version"] > transcript["version"]:
            return json.loads(latest["value"]).get("text") or None
        return None

    def import_media(self, user_id: str, media_job_id: str, request_id: str) -> dict:
        from .ai_edit_media_import import import_media
        return import_media(self, user_id, media_job_id, request_id)

    def create_project(self, user_id: str, source_id: str, request_id: str) -> dict:
        with self.create_lock:
            prior = self.store.one("SELECT source_id,value FROM ai_edit_projects WHERE user_id=? AND request_id=?",
                                   (user_id, request_id))
            if prior:
                if prior["source_id"] != source_id:
                    raise AiEditFailure(409, "request_conflict", "请求编号已用于另一条原视频")
                return self._public(json.loads(prior["value"]))
            row = self.store.one("SELECT value FROM video_sources WHERE id=? AND user_id=?", (source_id, user_id))
            if row is None:
                raise AiEditFailure(404, "not_found", "原视频不存在")
            source = json.loads(row["value"])
            if source.get("media_type") != "video" or source.get("file_cleanup_status") in {"pending", "removed"}:
                raise AiEditFailure(409, "invalid_source", "请选择当前账号仍可用的视频原片")
            asset_id = source.get("asset_id")
            asset_row = self.store.one("SELECT value FROM media_assets WHERE id=? AND user_id=?",
                                       (asset_id, user_id))
            if asset_row is None:
                raise AiEditFailure(409, "asset_missing", "原视频素材已不可用")
            asset = json.loads(asset_row["value"])
            source_path = Path(source.get("managed_file_path") or "").resolve()
            if (asset.get("kind") != "reference_video" or
                    str(source_path) != str(Path(asset.get("path") or "").resolve()) or
                    not source_path.is_relative_to(self.video_downloads.root) or
                    not source_path.is_file()):
                raise AiEditFailure(409, "invalid_source", "原视频尚未保存到工作台，请先导入视频")
            before = source_path.stat()
            if (before.st_size <= 0 or before.st_size != asset.get("size") or
                    before.st_mtime_ns != asset.get("mtime_ns")):
                raise AiEditFailure(409, "asset_changed", "原视频与素材记录不一致")
            suffix = source_path.suffix.lower()
            if suffix not in {".mp4", ".mov", ".webm"}:
                raise AiEditFailure(400, "invalid_source", "暂支持 MP4、MOV 或 WebM 口播视频")
            project_id = str(uuid.uuid4())
            self.root.mkdir(parents=True, exist_ok=True)
            self._require_space(self.root, before.st_size)
            directory = self.root / project_id
            directory.mkdir(exist_ok=False)
            filename = "source" + suffix
            frozen = directory / filename
            try:
                shutil.copyfile(source_path, frozen)
                after = source_path.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise AiEditFailure(409, "asset_changed", "原视频在导入期间发生变化")
                digest = _hash_file(frozen)
                if source.get("sha256") and digest != source["sha256"]:
                    raise AiEditFailure(409, "asset_changed", "原视频与导入时的哈希不一致")
                info = probe_media(frozen, load_config(self.store, user_id)["ffprobe"])
                if not info["has_video"] or not info["has_audio"] or not info["width"] or not info["height"]:
                    raise AiEditFailure(400, "invalid_source", "AI 剪辑首版需要同时有画面和原声的口播视频")
                if info["duration"] > 1800:
                    raise AiEditFailure(400, "video_too_long", "首版单条口播最长支持 30 分钟，请先拆短再导入")
                raw_segments, text_id = self._latest_transcript(user_id, source_id)
                if not raw_segments and source.get('source_production_job_id') and source.get('transcript_snapshot'):
                    raw_segments = source['transcript_snapshot']
                transcript = self._validate_timed_segments(raw_segments, info["duration"] + .1) if raw_segments else []
                if transcript and transcript[-1]["end"] > info["duration"]:
                    transcript[-1]["end"] = info["duration"]
                transcript = self._validate_timed_segments(transcript, info["duration"])
                unmapped_correction = self._unmapped_correction(user_id, source_id, text_id)
                created = now()
                initial = {"number": 1, "action": "initial", "created_at": created,
                           "parent_version": None, "removed": [],
                           "kept": [[0.0, round(info["duration"], 6)]],
                           "edl_hash": _edl_hash([[0.0, round(info["duration"], 6)]]),
                           "transcript": transcript, "transcript_status": "ready" if transcript else "required",
                           "alignment_id": None,
                           "unmapped_correction_text": unmapped_correction,
                           "output_duration": round(info["duration"], 6),
                           "media_job_id": None, "base_media_job_id": None,
                           "package_template": None, "package_style": None}
                project = {"id": project_id, "user_id": user_id, "source_id": source_id,
                           "source_sha256": digest, "source_filename": filename,
                           "original_filename": source.get("original_filename") or source_path.name,
                           "source_media_job_id": source.get("source_media_job_id"),
                           "source_production_job_id": source.get("source_production_job_id"),
                           "source_title": source.get("source_title"),
                           "duration": info["duration"], "width": info["width"], "height": info["height"],
                           "transcript_text_id": text_id, "transcript_status": "ready" if transcript else "required",
                           "versions": [initial], "suggestions": [], "operations": {},
                           "created_at": created, "updated_at": created}
                with self.store.transaction() as db:
                    assign_number(db, "ai_edit_projects", user_id, project)
                    db.execute("INSERT INTO ai_edit_projects VALUES(?,?,?,?,?,?)",
                               (project_id, user_id, source_id, request_id,
                                encoded({"source_id": source_id}), encoded(project)))
                return self._public(project)
            except BaseException:
                self._remove_owned(directory, self.root)
                raise

    @staticmethod
    def _remove_owned(directory: Path, root: Path) -> None:
        if directory.resolve().parent == root.resolve():
            shutil.rmtree(directory, ignore_errors=True)

    def refresh_transcript(self, user_id: str, project_id: str) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            segments, text_id = self._latest_transcript(user_id, project["source_id"])
            if not segments:
                raise AiEditFailure(409, "transcript_required", "请先完成当前视频的语音转写")
            transcript = self._validate_timed_segments(segments, project["duration"] + .1)
            if transcript[-1]["end"] > project["duration"]:
                transcript[-1]["end"] = project["duration"]
            transcript = self._validate_timed_segments(transcript, project["duration"])
            if text_id == project.get("transcript_text_id"):
                return self._public(project)
            unmapped_correction = self._unmapped_correction(user_id, project["source_id"], text_id)
            self._new_version(project, "transcript_import", project["versions"][-1]["kept"],
                              transcript, [], project["versions"][-1]["number"], "ready",
                              unmapped_correction)
            project["transcript_text_id"] = text_id
            project["transcript_status"] = "ready"
            project["suggestions"] = []
            self._save(project)
            return self._public(project)

    def _transcription(self, user_id: str, project_id: str, job_id: str) -> dict:
        self._read(user_id, project_id)
        row = self.store.one("SELECT value FROM ai_edit_transcriptions WHERE id=? AND user_id=? "
                             "AND project_id=?", (job_id, user_id, project_id))
        if row is None:
            raise AiEditFailure(404, "not_found", "项目转写任务不存在")
        return json.loads(row["value"])

    def get_transcription(self, user_id: str, project_id: str, job_id: str) -> dict:
        return self._transcription(user_id, project_id, job_id)

    def create_transcription(self, user_id: str, project_id: str, request_id: str,
                             expected_version: int, *, authorize_start=False) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            prior = self.store.one("SELECT value,project_id,expected_version FROM ai_edit_transcriptions "
                                   "WHERE user_id=? AND request_id=?", (user_id, request_id))
            if prior:
                if prior["project_id"] != project_id or prior["expected_version"] != expected_version:
                    raise AiEditFailure(409, "request_conflict", "请求编号已用于另一条剪辑转写")
                return json.loads(prior["value"])
            self._expected(project, expected_version)
            config = load_config(self.store, user_id)
            if not runtime_available(config):
                raise AiEditFailure(503, "asr_unavailable", '云语音暂不可用，请稍后查看原任务')
            source = self._source_file(project)
            active = self.store.one("SELECT id FROM ai_edit_transcriptions WHERE user_id=? "
                                    "AND project_id=? AND status IN ('queued','running') LIMIT 1",
                                    (user_id, project_id))
            if active:
                raise AiEditFailure(409, "asr_busy", "当前剪辑项目已有正在运行的转写")
            job_id, created = str(uuid.uuid4()), now()
            value = {"id": job_id, "project_id": project_id, "request_id": request_id,
                     "expected_version": expected_version, "status": "queued",
                     "stage": '等待云语音转写', "error": None, "result_version": None,
                     "backend": 'volcengine_cloud',
                     "created_at": created, "updated_at": created}
            with self.store.transaction() as db:
                assign_number(db, "ai_edit_transcriptions", user_id, value)
                db.execute("INSERT INTO ai_edit_transcriptions VALUES(?,?,?,?,?,?,?)",
                           (job_id, user_id, project_id, request_id, expected_version,
                            "queued", encoded(value)))
            event = threading.Event()
            with self.lock:
                self.transcription_events[job_id] = event
            try:
                from .task_speech_fees import bind
                config = bind(config, 'ai-edit', project_id, request_id, project['source_sha256'],
                              authorized_source=source if authorize_start else None)
                self.video_downloads.asr_pool.submit(self._run_transcription, user_id, project_id,
                                                      job_id, expected_version, source, config, event)
            except RuntimeError as exc:
                self._finish_transcription(user_id, project_id, job_id, "interrupted",
                                           "asr_unavailable", "转写任务暂无法启动，请稍后重试")
                with self.lock:
                    self.transcription_events.pop(job_id, None)
                raise AiEditFailure(503, "asr_unavailable", "转写任务暂无法启动，请稍后重试") from exc
            return value

    def _finish_transcription(self, user_id: str, project_id: str, job_id: str,
                              status: str, code: str, message: str, *, details=None) -> None:
        with self.store.transaction() as db:
            row = db.execute("SELECT value,status FROM ai_edit_transcriptions WHERE id=? "
                             "AND user_id=? AND project_id=?", (job_id, user_id, project_id)).fetchone()
            if row is None or row["status"] not in ("queued", "running"):
                return
            value = json.loads(row["value"])
            value.update(status=status, stage=message, error={"code": code, "message": message},
                         updated_at=now())
            if details:
                value["error"]["details"] = details
            db.execute("UPDATE ai_edit_transcriptions SET status=?,value=? WHERE id=?",
                       (status, encoded(value), job_id))

    def _run_transcription(self, user_id: str, project_id: str, job_id: str,
                           expected_version: int, source: Path, config: dict,
                           event: threading.Event) -> None:
        stop = _CombinedStop(event, self.video_downloads.stop)
        try:
            with self.store.transaction() as db:
                row = db.execute("SELECT value,status FROM ai_edit_transcriptions WHERE id=?",
                                 (job_id,)).fetchone()
                if row is None or row["status"] != "queued" or stop.is_set():
                    return
                value = json.loads(row["value"])
                value.update(status="running", stage='正在用云语音识别项目原片', updated_at=now())
                db.execute("UPDATE ai_edit_transcriptions SET status='running',value=? WHERE id=?",
                           (encoded(value), job_id))
            result = transcribe(source, self.root / project_id / "asr" / job_id,
                                stop, config=config)
            with self._project_lock(project_id):
                project = self._read(user_id, project_id)
                self._expected(project, expected_version)
                if stop.is_set():
                    raise AiEditFailure(409, "cancelled", "项目转写已取消")
                raw = result.get("segments")
                if not isinstance(raw, list) or not raw:
                    raise AiEditFailure(409, "empty_transcript", "没有识别到可用的分段语音")
                transcript = self._validate_timed_segments(raw, project["duration"] + .1)
                if transcript[-1]["end"] > project["duration"]:
                    transcript[-1]["end"] = project["duration"]
                transcript = self._validate_timed_segments(transcript, project["duration"])
                previous = project["versions"][-1]
                self._new_version(project, "snapshot_asr", previous["kept"], transcript, [],
                                  expected_version, "ready", None)
                project["transcript_text_id"] = "project-asr:" + job_id
                project["transcript_status"] = "ready"
                project["suggestions"] = []
                project["updated_at"] = now()
                with self.store.transaction() as db:
                    current = db.execute("SELECT value,status FROM ai_edit_transcriptions WHERE id=? "
                                         "AND user_id=? AND project_id=?",
                                         (job_id, user_id, project_id)).fetchone()
                    if current is None or current["status"] not in ("queued", "running") or stop.is_set():
                        return
                    value = json.loads(current["value"])
                    value.update(status="succeeded", stage="转写完成", error=None,
                                 result_version=project["versions"][-1]["number"],
                                 backend=result.get("backend"), model=result.get("model"), updated_at=now())
                    db.execute("UPDATE ai_edit_projects SET value=? WHERE id=? AND user_id=?",
                               (encoded(project), project_id, user_id))
                    db.execute("UPDATE ai_edit_transcriptions SET status='succeeded',value=? WHERE id=?",
                               (encoded(value), job_id))
        except AsrFailure as exc:
            status = "cancelled" if exc.code == "cancelled" or stop.is_set() else "failed"
            self._finish_transcription(user_id, project_id, job_id, status, exc.code, exc.message, details=exc.details)
        except (AiEditFailure, MediaFailure) as exc:
            status = "cancelled" if stop.is_set() or exc.code == "cancelled" else "failed"
            self._finish_transcription(user_id, project_id, job_id, status, exc.code, exc.message, details=getattr(exc, "details", None))
        except Exception as exc:
            self._finish_transcription(user_id, project_id, job_id,
                                       "cancelled" if stop.is_set() else "failed", "cancelled" if stop.is_set() else "asr_failed",
                                       "项目转写已取消" if stop.is_set() else "项目原片转写未完成，原视频已保留，请查看故障资料",
                                       details={"stage": "transcription", "exception_type": type(exc).__name__,
                                                "backend": 'volcengine_cloud'})
        finally:
            with self.lock:
                self.transcription_events.pop(job_id, None)

    def cancel_transcription(self, user_id: str, project_id: str, job_id: str) -> dict:
        with self._project_lock(project_id):
            job = self._transcription(user_id, project_id, job_id)
            if job["status"] in ("queued", "running"):
                with self.lock:
                    event = self.transcription_events.get(job_id)
                if event is not None:
                    event.set()
                self._finish_transcription(user_id, project_id, job_id, "cancelled",
                                           "cancelled", "用户已取消转写")
            return self._transcription(user_id, project_id, job_id)

    def alignment_readiness(self, user_id: str, project_id: str) -> dict:
        self._read(user_id, project_id)
        return alignment_readiness(load_config(self.store, user_id))

    def _alignment_job(self, user_id: str, project_id: str, job_id: str) -> dict:
        self._read(user_id, project_id)
        row = self.store.one("SELECT value FROM ai_edit_alignment_jobs WHERE id=? AND user_id=? "
                             "AND project_id=?", (job_id, user_id, project_id))
        if row is None:
            raise AiEditFailure(404, "not_found", "字级对齐任务不存在")
        return json.loads(row["value"])

    def get_alignment_job(self, user_id: str, project_id: str, job_id: str) -> dict:
        return self._alignment_job(user_id, project_id, job_id)

    def create_alignment(self, user_id: str, project_id: str, request_id: str,
                         expected_version: int, *, authorize_start=False) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            prior = self.store.one("SELECT value,project_id,expected_version FROM ai_edit_alignment_jobs "
                                   "WHERE user_id=? AND request_id=?", (user_id, request_id))
            if prior:
                if prior["project_id"] != project_id or prior["expected_version"] != expected_version:
                    raise AiEditFailure(409, "request_conflict", "请求编号已用于另一项字级对齐")
                return json.loads(prior["value"])
            self._expected(project, expected_version)
            if not project["versions"][-1]["transcript"]:
                raise AiEditFailure(409, "transcript_required", "请先完成口播转写")
            current = project["versions"][-1]
            prior_alignment = self._alignment(project, current)
            if prior_alignment and prior_alignment.get("status") != "needs_review":
                raise AiEditFailure(409, "alignment_ready", "当前版本已经完成字级对齐")
            if (prior_alignment and current["kept"] != project["versions"][0]["kept"]):
                raise AiEditFailure(409, "alignment_has_edits",
                                    "当前版本已有剪辑，先恢复到未剪版本再重新对齐，避免旧切点偏移")
            config = load_config(self.store, user_id)
            if not alignment_readiness(config)["available"]:
                raise AiEditFailure(409, "alignment_unavailable", '云语音逐字对齐暂不可用，请稍后查看原任务')
            active = self.store.one("SELECT id FROM ai_edit_alignment_jobs WHERE user_id=? "
                                    "AND project_id=? AND status IN ('queued','running')",
                                    (user_id, project_id))
            if active:
                raise AiEditFailure(409, "alignment_running", "项目已有字级对齐任务正在执行")
            job_id = str(uuid.uuid4())
            stamp = now()
            job = {"id": job_id, "project_id": project_id, "expected_version": expected_version,
                   "status": "queued", "stage": '等待云语音逐字对齐', "error": None,
                   "backend": 'volcengine_cloud',
                   "created_at": stamp, "updated_at": stamp, "alignment_id": None}
            with self.store.transaction() as db:
                assign_number(db, "ai_edit_alignment_jobs", user_id, job)
                db.execute("INSERT INTO ai_edit_alignment_jobs VALUES(?,?,?,?,?,?,?)",
                           (job_id, user_id, project_id, request_id, expected_version,
                            "queued", encoded(job)))
            stop = threading.Event()
            with self.lock:
                self.alignment_events[job_id] = stop
            try:
                self.video_downloads.asr_pool.submit(self._run_alignment, user_id,
                                                     project_id, job_id, expected_version, stop, authorize_start)
            except RuntimeError as exc:
                self._finish_alignment(user_id, project_id, job_id, "interrupted",
                                       "runtime_unavailable", "字级对齐任务暂无法启动")
                with self.lock:
                    self.alignment_events.pop(job_id, None)
                raise AiEditFailure(503, "runtime_unavailable", "字级对齐任务暂无法启动") from exc
            return job

    def _finish_alignment(self, user_id: str, project_id: str, job_id: str,
                          status: str, code: str, message: str, *, details=None) -> None:
        with self.store.transaction() as db:
            row = db.execute("SELECT value,status FROM ai_edit_alignment_jobs WHERE id=? "
                             "AND user_id=? AND project_id=?", (job_id, user_id, project_id)).fetchone()
            if row is None or row["status"] not in ("queued", "running"):
                return
            value = json.loads(row["value"])
            value.update(status=status, stage=message, error={"code": code, "message": message},
                         updated_at=now())
            if details:
                value["error"]["details"] = details
            db.execute("UPDATE ai_edit_alignment_jobs SET status=?,value=? WHERE id=?",
                       (status, encoded(value), job_id))

    def _run_alignment(self, user_id: str, project_id: str, job_id: str,
                       expected_version: int, stop: threading.Event, authorize_start=False) -> None:
        config = {}
        try:
            with self._project_lock(project_id):
                project = self._read(user_id, project_id)
                self._expected(project, expected_version)
                source = self._source_file(project)
                segments = [dict(row) for row in project["versions"][-1]["transcript"]]
                config = load_config(self.store, user_id)
                with self.store.transaction() as db:
                    row = db.execute("SELECT value,status,request_id FROM ai_edit_alignment_jobs WHERE id=?",
                                     (job_id,)).fetchone()
                    if row is None or row["status"] != "queued" or stop.is_set():
                        return
                    from .task_speech_fees import bind
                    config = bind(config, 'ai-edit', project_id, row['request_id'], project['source_sha256'],
                                  authorized_source=source if authorize_start else None,
                                  operations=('speech_align', 'speech_transcribe'))
                    job = json.loads(row["value"])
                    job.update(status="running", stage='正在用云语音对齐每个字与原声', updated_at=now())
                    db.execute("UPDATE ai_edit_alignment_jobs SET status='running',value=? WHERE id=?",
                               (encoded(job), job_id))
            tokens = align_segments(source, segments, self.root / project_id / "alignment" / job_id,
                                    config["ffmpeg"], _CombinedStop(stop, self.video_downloads.stop),
                                    config=config)
            aligned_count = sum(t["status"] == "aligned" and t["kind"] == "speech" for t in tokens)
            locked_count = sum(t["status"] != "aligned" and t["kind"] == "speech" for t in tokens)
            if aligned_count == 0:
                raise AlignmentFailure("alignment_empty",
                                       "未获得可安全剪辑的逐字时间，原视频与文稿已保留，请查看故障资料")
            by_segment: dict[str, list[dict]] = {}
            for token in tokens:
                by_segment.setdefault(token["segment_id"], []).append(token)
            if any("".join(token["text"] for token in sorted(by_segment.get(row["id"], []),
                                                     key=lambda token: token["index"])) != row["text"]
                   for row in segments):
                raise AlignmentFailure("invalid_alignment", "逐字对齐没有覆盖全部转写文字")
            alignment_status = "needs_review" if locked_count else "ready"
            alignment_id = str(uuid.uuid4())
            for token in tokens:
                material = f"{alignment_id}:{token['segment_id']}:{token['index']}:{token['text']}"
                token["id"] = "t-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]
            alignment = {"id": alignment_id, "backend": 'volcengine_cloud',
                         "status": alignment_status,
                         "source_version": expected_version,
                         "source_sha256": project["source_sha256"],
                         "tokens": tokens, "created_at": now(), "missing": []}
            with self._project_lock(project_id):
                project = self._read(user_id, project_id)
                self._expected(project, expected_version)
                if stop.is_set() or self.video_downloads.stop.is_set():
                    raise AlignmentFailure("cancelled", "字级对齐已取消")
                with self.store.transaction() as db:
                    job_row = db.execute("SELECT value,status FROM ai_edit_alignment_jobs WHERE id=? "
                                         "AND user_id=? AND project_id=?",
                                         (job_id, user_id, project_id)).fetchone()
                    if job_row is None or job_row["status"] != "running":
                        return
                    project["versions"][-1]["alignment_id"] = alignment_id
                    project["breath_analysis"] = None
                    project["updated_at"] = now()
                    job = json.loads(job_row["value"])
                    job.update(status="needs_review" if locked_count else "succeeded",
                               stage=(f"字级对齐完成，{locked_count} 个字需复核" if locked_count else
                                      "字级对齐完成"), error=None,
                               alignment_id=alignment_id, result_version=expected_version,
                               token_count=len(tokens),
                               aligned_count=aligned_count, locked_count=locked_count,
                               updated_at=now())
                    db.execute("INSERT INTO ai_edit_alignments VALUES(?,?,?,?)",
                               (alignment_id, user_id, project_id, encoded(alignment)))
                    db.execute("UPDATE ai_edit_projects SET value=? WHERE id=? AND user_id=?",
                               (encoded(project), project_id, user_id))
                    db.execute("UPDATE ai_edit_alignment_jobs SET status=?,value=? WHERE id=?",
                               (job["status"], encoded(job), job_id))
        except AlignmentFailure as exc:
            self._finish_alignment(user_id, project_id, job_id,
                                   "cancelled" if exc.code == "cancelled" or stop.is_set() else "failed",
                                   exc.code, exc.message, details=getattr(exc, "details", None))
        except (AiEditFailure, MediaFailure) as exc:
            self._finish_alignment(user_id, project_id, job_id,
                                   "cancelled" if stop.is_set() or exc.code == "cancelled" else "failed", exc.code, exc.message,
                                   details=getattr(exc, "details", None))
        except Exception as exc:
            self._finish_alignment(user_id, project_id, job_id,
                                   "cancelled" if stop.is_set() else "failed", "cancelled" if stop.is_set() else "alignment_failed",
                                   "字级对齐已取消" if stop.is_set() else "逐字对齐未完成，原视频与文稿已保留，请查看故障资料",
                                   details={"stage": "alignment", "exception_type": type(exc).__name__,
                                            "backend": 'volcengine_cloud'})
        finally:
            with self.lock:
                self.alignment_events.pop(job_id, None)

    def cancel_alignment(self, user_id: str, project_id: str, job_id: str) -> dict:
        with self._project_lock(project_id):
            job = self._alignment_job(user_id, project_id, job_id)
            if job["status"] in ("queued", "running"):
                with self.lock:
                    stop = self.alignment_events.get(job_id)
                if stop is not None:
                    stop.set()
                self._finish_alignment(user_id, project_id, job_id, "cancelled",
                                       "cancelled", "用户已取消字级对齐")
            return self._alignment_job(user_id, project_id, job_id)

    def update_transcript(self, user_id: str, project_id: str, request_id: str,
                          expected_version: int, segments: list[dict]) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            payload = {"action": "transcript_edit", "expected_version": expected_version,
                       "segments": segments}
            if self._replay(project, request_id, payload):
                return self._public(project)
            self._expected(project, expected_version)
            previous = project["versions"][-1]
            if not previous["transcript"]:
                raise AiEditFailure(409, "transcript_required", "请先完成带时间戳的语音转写")
            validated = self._validate_timed_segments(segments, project["duration"])
            if [row["id"] for row in validated] != [row["id"] for row in previous["transcript"]] or any(
                    abs(row["start"] - old["start"]) > .001 or abs(row["end"] - old["end"]) > .001
                    for row, old in zip(validated, previous["transcript"])):
                raise AiEditFailure(400, "alignment_changed", "校对只能修改字幕文字；剪片请在时间轴选择区间")
            self._new_version(project, "transcript_edit", previous["kept"], validated, [],
                              expected_version, "corrected", None)
            project["transcript_status"] = "corrected"
            project["suggestions"] = []
            self._record(project, request_id, payload)
            self._save(project)
            return self._public(project)

    @staticmethod
    def _expected(project: dict, expected_version: int) -> None:
        if project["versions"][-1]["number"] != expected_version:
            raise AiEditFailure(409, "version_conflict", "剪辑版本已变化，请刷新后重试")

    @staticmethod
    def _replay(project: dict, request_id: str, payload: dict) -> bool:
        operation = project["operations"].get(request_id)
        if operation is None:
            return False
        if operation["payload"] != payload:
            raise AiEditFailure(409, "request_conflict", "请求编号已用于另一项剪辑操作")
        return True

    @staticmethod
    def _record(project: dict, request_id: str, payload: dict,
                media_job_id: str | None = None) -> None:
        operation = {"payload": payload, "version": project["versions"][-1]["number"]}
        if media_job_id is not None:
            operation["media_job_id"] = media_job_id
        project["operations"][request_id] = operation

    @staticmethod
    def _new_version(project: dict, action: str, kept: list[list[float]], transcript: list[dict],
                     removed: list[dict], parent_version: int, transcript_status: str,
                     unmapped_correction_text: str | None) -> None:
        if len(project["versions"]) >= 100:
            raise AiEditFailure(409, "version_limit", "单个项目最多保存 100 个剪辑版本")
        project["versions"].append({"number": project["versions"][-1]["number"] + 1,
                                     "action": action, "created_at": now(),
                                     "parent_version": parent_version, "removed": removed,
                                     "kept": kept, "transcript": transcript,
                                     "edl_hash": _edl_hash(kept),
                                     "alignment_id": None,
                                     "transcript_status": transcript_status,
                                     "unmapped_correction_text": unmapped_correction_text,
                                     "output_duration": round(sum(b - a for a, b in kept), 6),
                                     "media_job_id": None, "base_media_job_id": None,
                                     "package_template": None, "package_style": None})

    def suggestions(self, user_id: str, project_id: str) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            source = self._source_file(project)
            config = load_config(self.store, user_id)
            workdir = self.root / project_id
            log = workdir / "silence.log"
            log.unlink(missing_ok=True)
            try:
                run_command([config["ffmpeg"], "-hide_banner", "-nostdin", "-i", source,
                             "-vn", "-af", "silencedetect=noise=-35dB:d=1.2", "-f", "null", "-"],
                            cwd=workdir, env=None, log=log, stop=threading.Event(),
                            timeout=max(300, project["duration"] * 3))
            except MediaFailure as exc:
                raise AiEditFailure(503, exc.code, exc.message) from exc
            lines = log.read_text(encoding="utf-8", errors="replace")
            found, opened = [], None
            for match in re.finditer(r"silence_(start|end):\s*(-?\d+(?:\.\d+)?)", lines):
                point = min(project["duration"], max(0.0, float(match.group(2))))
                if match.group(1) == "start":
                    opened = point
                elif opened is not None:
                    found.append((opened, point))
                    opened = None
            if opened is not None:
                found.append((opened, project["duration"]))
            suggestions = []
            for start, end in found:
                # Keep room on both sides; even long silences are user-selected.
                if end - start >= 1.4:
                    left, right = round(start + .15, 3), round(end - .35, 3)
                    if right - left >= .5:
                        suggestions.append({"id": f"silence-{len(suggestions) + 1}",
                                            "kind": "long_silence", "start": left, "end": right,
                                            "reason": f"检测到 {end - start:.1f} 秒低音量区间，建议保留约半秒气口",
                                            "default_selected": False, "evidence": "ffmpeg_silencedetect"})
            transcript = project["versions"][-1]["transcript"]
            for previous, current in zip(transcript, transcript[1:]):
                first = re.sub(r"[\s，。！？、,.!?；;：:]", "", previous["text"])
                second = re.sub(r"[\s，。！？、,.!?；;：:]", "", current["text"])
                if (len(first) >= 6 and first == second and
                        current["start"] - previous["end"] < 3 and
                        current["end"] - current["start"] <= 30):
                    suggestions.append({"id": f"repeat-{len(suggestions) + 1}",
                                        "kind": "exact_repeat", "start": current["start"],
                                        "end": current["end"],
                                        "reason": "相邻转写段文字完全相同，可能是重录；请听原片确认",
                                        "default_selected": False, "evidence": "exact_transcript_match"})
            model_suggestions = [item for item in project["suggestions"]
                                 if item.get("kind") == "model_suggestion"
                                 and item.get("source_version") == project["versions"][-1]["number"]]
            project["suggestions"] = (suggestions + model_suggestions)[:100]
            self._save(project)
            return self._public(project)

    def add_review_suggestions(self, user_id: str, project_id: str, expected_version: int,
                               suggestions: list[dict], *, provider: str) -> dict:
        """Accept bounded model *suggestions* from a separately authorized service.

        A model never changes kept intervals through this method. Callers should
        label the evidence they actually supplied (for example, transcript-only).
        """
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            self._expected(project, expected_version)
            if (not isinstance(provider, str) or not 1 <= len(provider) <= 100 or
                    not isinstance(suggestions, list) or len(suggestions) > 50):
                raise AiEditFailure(400, "invalid_suggestion", "建议来源或数量无效")
            reviewed = []
            for index, item in enumerate(suggestions):
                if not isinstance(item, dict):
                    raise AiEditFailure(400, "invalid_suggestion", "建议格式无效")
                start, end, reason = item.get("start"), item.get("end"), item.get("reason")
                if (isinstance(start, bool) or isinstance(end, bool) or
                        not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or
                        not math.isfinite(start) or not math.isfinite(end) or
                        not 0 <= start < end <= project["duration"] + .001 or
                        not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300):
                    raise AiEditFailure(400, "invalid_suggestion", "建议需包含原片区间和具体理由")
                reviewed.append({"id": f"model-{provider}-{index + 1}", "kind": "model_suggestion",
                                 "start": round(float(start), 6),
                                 "end": round(min(float(end), project["duration"]), 6),
                                 "reason": reason.strip(), "default_selected": False,
                                 "evidence": provider, "source_version": expected_version})
            prior = [item for item in project["suggestions"] if item.get("evidence") != provider]
            project["suggestions"] = (prior + reviewed)[:100]
            self._save(project)
            return self._public(project)

    def analyze_breaths(self, user_id: str, project_id: str, expected_version: int,
                        *, stop: threading.Event | None = None) -> dict:
        active_stop = (_CombinedStop(stop, self.video_downloads.stop) if stop is not None
                       else self.video_downloads.stop)
        with self._project_lock(project_id):
            self._check_stop(active_stop)
            project = self._read(user_id, project_id)
            self._expected(project, expected_version)
            current = project["versions"][-1]
            alignment = self._alignment(project, current)
            if alignment is None:
                raise AiEditFailure(409, "alignment_required", "请先完成字级对齐，再自动分析短气口")
            existing = project.get("breath_analysis")
            if (existing and existing.get("source_version") == expected_version and
                    existing.get("alignment_id") == alignment["id"]):
                return existing
            source = self._source_file(project)
            config = load_config(self.store, user_id)
            mapping = _mapping(current["kept"])
            visible = [token for token in alignment["tokens"]
                       if token.get("start") is not None and token.get("end") is not None and
                       any(item["source_start"] <= token["start"] + .001 and
                           token["end"] <= item["source_end"] + .001 for item in mapping)]
            workdir = (self.root / project_id / "breaths" / str(uuid.uuid4())).resolve()
            try:
                result = analyze_breaths(source, visible, project["duration"],
                                         workdir,
                                         config["ffmpeg"], active_stop,
                                         config=config)
            except MediaFailure as exc:
                raise AiEditFailure(503, exc.code, "无法分析原片气口，请检查媒体运行环境") from exc
            except (OSError, ValueError) as exc:
                raise AiEditFailure(503, "breath_analysis_failed", "无法分析原片音频") from exc
            finally:
                self._remove_owned(workdir, workdir.parent)
            self._check_stop(active_stop)
            result["candidates"] = [item for item in result["candidates"]
                                    if any(interval["source_start"] <= item["start"] + .001 and
                                           item["end"] <= interval["source_end"] + .001
                                           for interval in mapping)]
            analysis = {**result, "status": "ready", "source_version": expected_version,
                        "alignment_id": alignment["id"], "created_at": now(),
                        "auto_applied": False}
            project["breath_analysis"] = analysis
            self._save(project)
            return analysis

    def apply_breaths(self, user_id: str, project_id: str, request_id: str,
                      expected_version: int, candidate_ids: list[str]) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            payload = {"action": "breath_apply", "expected_version": expected_version,
                       "candidate_ids": candidate_ids}
            if self._replay(project, request_id, payload):
                return self._public(project)
            self._expected(project, expected_version)
            analysis = project.get("breath_analysis")
            if not analysis or analysis.get("source_version") != expected_version:
                raise AiEditFailure(409, "analysis_stale", "气口分析已过期，请重新分析当前版本")
            current = project["versions"][-1]
            if analysis.get("alignment_id") != current.get("alignment_id"):
                raise AiEditFailure(409, "analysis_stale", "字级对齐已变化，请重新分析气口")
            by_id = {item["id"]: item for item in analysis["candidates"]}
            if len(candidate_ids) != len(set(candidate_ids)) or any(key not in by_id for key in candidate_ids):
                raise AiEditFailure(400, "invalid_candidate", "所选气口不存在或重复")
            cuts = [{"start": by_id[key]["start"], "end": by_id[key]["end"],
                     "reason": by_id[key]["reason"], "candidate_id": key,
                     "alignment_id": current["alignment_id"]} for key in candidate_ids]
            cuts.sort(key=lambda item: item["start"])
            if any(a["end"] > b["start"] for a, b in zip(cuts, cuts[1:])):
                raise AiEditFailure(400, "overlapping_cuts", "所选气口互相重叠")
            kept = _subtract(current["kept"], cuts)
            for cut in cuts:
                cut["edl_hash_before"] = current.get("edl_hash") or _edl_hash(current["kept"])
                cut["edl_hash_after"] = _edl_hash(kept)
            self._new_version(project, "breath_apply", kept, current["transcript"], cuts,
                              expected_version, current["transcript_status"],
                              current.get("unmapped_correction_text"))
            project["versions"][-1]["alignment_id"] = current["alignment_id"]
            analysis["auto_applied"] = True
            project["suggestions"] = []
            self._record(project, request_id, payload)
            self._save(project)
            return self._public(project)

    def auto_apply_breaths(self, user_id: str, project_id: str, request_id: str,
                           expected_version: int, *, stop: threading.Event | None = None) -> dict:
        """Finish analysis and its high-confidence draft in a resumable request."""
        active_stop = (_CombinedStop(stop, self.video_downloads.stop) if stop is not None
                       else self.video_downloads.stop)
        with self._project_lock(project_id):
            self._check_stop(active_stop)
            project = self._read(user_id, project_id)
            payload = {"action": "breath_auto_apply", "expected_version": expected_version}
            if self._replay(project, request_id, payload):
                return self._public(project)
            self._expected(project, expected_version)
            analysis = self.analyze_breaths(user_id, project_id, expected_version, stop=stop)
            self._check_stop(active_stop)
            project = self._read(user_id, project_id)
            analysis = project["breath_analysis"]
            if analysis.get("auto_applied"):
                # A previous manual application already took control of this
                # version. Recording this request prevents repeated auto work.
                self._record(project, request_id, payload)
                with self._commit_guard(stop):
                    self._check_stop(active_stop)
                    self._save(project)
                return self._public(project)
            current = project["versions"][-1]
            cuts = [{"start": item["start"], "end": item["end"],
                     "reason": item["reason"], "candidate_id": item["id"],
                     "alignment_id": current["alignment_id"]}
                    for item in analysis["candidates"] if item["default_selected"]]
            cuts.sort(key=lambda item: item["start"])
            if cuts:
                if len(cuts) > 100:
                    cuts = cuts[:100]
                if any(a["end"] > b["start"] for a, b in zip(cuts, cuts[1:])):
                    raise AiEditFailure(409, "overlapping_cuts", "自动气口切点互相重叠，请人工试听")
                kept = _subtract(current["kept"], cuts)
                for cut in cuts:
                    cut["edl_hash_before"] = current.get("edl_hash") or _edl_hash(current["kept"])
                    cut["edl_hash_after"] = _edl_hash(kept)
                self._new_version(project, "breath_auto_apply", kept, current["transcript"], cuts,
                                  expected_version, current["transcript_status"],
                                  current.get("unmapped_correction_text"))
                project["versions"][-1]["alignment_id"] = current["alignment_id"]
                project["suggestions"] = []
            analysis["auto_applied"] = True
            self._record(project, request_id, payload)
            with self._commit_guard(stop):
                self._check_stop(active_stop)
                self._save(project)
            return self._public(project)

    def _breath_job(self, user_id: str, project_id: str, job_id: str) -> dict:
        self._read(user_id, project_id)
        row = self.store.one("SELECT value FROM ai_edit_breath_jobs WHERE id=? AND user_id=? "
                             "AND project_id=?", (job_id, user_id, project_id))
        if row is None:
            raise AiEditFailure(404, "not_found", "自动初剪任务不存在")
        return json.loads(row["value"])

    def get_breath_job(self, user_id: str, project_id: str, job_id: str) -> dict:
        return self._breath_job(user_id, project_id, job_id)

    def create_breath_job(self, user_id: str, project_id: str, request_id: str,
                          expected_version: int) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            prior = self.store.one("SELECT value,project_id,expected_version FROM ai_edit_breath_jobs "
                                   "WHERE user_id=? AND request_id=?", (user_id, request_id))
            if prior:
                if prior["project_id"] != project_id or prior["expected_version"] != expected_version:
                    raise AiEditFailure(409, "request_conflict", "请求编号已用于另一项自动初剪")
                return json.loads(prior["value"])
            self._expected(project, expected_version)
            if self._alignment(project) is None:
                raise AiEditFailure(409, "alignment_required", "请先完成字级对齐再自动初剪")
            active = self.store.one("SELECT id FROM ai_edit_breath_jobs WHERE user_id=? AND "
                                    "project_id=? AND status IN ('queued','running')",
                                    (user_id, project_id))
            if active:
                raise AiEditFailure(409, "breath_job_running", "项目已有自动初剪任务正在执行")
            job_id = str(uuid.uuid4())
            stamp = now()
            job = {"id": job_id, "project_id": project_id, "expected_version": expected_version,
                   "status": "queued", "stage": "等待分析气口", "error": None,
                   "result_version": None, "created_at": stamp, "updated_at": stamp}
            with self.store.transaction() as db:
                assign_number(db, "ai_edit_breath_jobs", user_id, job)
                db.execute("INSERT INTO ai_edit_breath_jobs VALUES(?,?,?,?,?,?,?)",
                           (job_id, user_id, project_id, request_id, expected_version,
                            "queued", encoded(job)))
            stop = _CancelableStop()
            with self.lock:
                self.breath_events[job_id] = stop
            try:
                self.video_downloads.asr_pool.submit(self._run_breath_job, user_id,
                                                     project_id, job_id, expected_version, stop)
            except RuntimeError as exc:
                self._finish_breath_job(user_id, project_id, job_id, "interrupted",
                                        "runtime_unavailable", "自动初剪任务暂无法启动")
                with self.lock:
                    self.breath_events.pop(job_id, None)
                raise AiEditFailure(503, "runtime_unavailable", "自动初剪任务暂无法启动") from exc
            return job

    def _finish_breath_job(self, user_id: str, project_id: str, job_id: str,
                           status: str, code: str | None, message: str,
                           result_version: int | None = None) -> None:
        with self.store.transaction() as db:
            row = db.execute("SELECT value,status FROM ai_edit_breath_jobs WHERE id=? "
                             "AND user_id=? AND project_id=?", (job_id, user_id, project_id)).fetchone()
            if row is None or row["status"] not in ("queued", "running"):
                return
            job = json.loads(row["value"])
            job.update(status=status, stage=message,
                       error={"code": code, "message": message} if code else None,
                       result_version=result_version, updated_at=now())
            db.execute("UPDATE ai_edit_breath_jobs SET status=?,value=? WHERE id=?",
                       (status, encoded(job), job_id))

    def _run_breath_job(self, user_id: str, project_id: str, job_id: str,
                        expected_version: int, stop: _CancelableStop) -> None:
        try:
            with self.store.transaction() as db:
                row = db.execute("SELECT value,status FROM ai_edit_breath_jobs WHERE id=? "
                                 "AND user_id=? AND project_id=?",
                                 (job_id, user_id, project_id)).fetchone()
                if row is None or row["status"] != "queued" or stop.is_set():
                    return
                job = json.loads(row["value"])
                job.update(status="running", stage="正在识别短气口与可剪空隙", updated_at=now())
                db.execute("UPDATE ai_edit_breath_jobs SET status='running',value=? WHERE id=?",
                           (encoded(job), job_id))
            result = self.auto_apply_breaths(user_id, project_id, "breath-job:" + job_id,
                                             expected_version, stop=stop)
            self._finish_breath_job(user_id, project_id, job_id, "succeeded", None,
                                    "自动初剪草案已生成", result["current_version"])
        except (AiEditFailure, MediaFailure) as exc:
            self._finish_breath_job(user_id, project_id, job_id,
                                    "cancelled" if stop.is_set() else "failed",
                                    exc.code, exc.message)
        except Exception:
            self._finish_breath_job(user_id, project_id, job_id,
                                    "cancelled" if stop.is_set() else "failed",
                                    "breath_analysis_failed", "自动初剪分析失败，请重试")
        finally:
            with self.lock:
                self.breath_events.pop(job_id, None)

    def cancel_breath_job(self, user_id: str, project_id: str, job_id: str) -> dict:
        job = self._breath_job(user_id, project_id, job_id)
        if job["status"] not in ("queued", "running"):
            return job
        with self.lock:
            stop = self.breath_events.get(job_id)
        if stop is not None:
            with stop.commit_guard():
                project = self._read(user_id, project_id)
                if "breath-job:" + job_id in project["operations"]:
                    self._finish_breath_job(user_id, project_id, job_id, "succeeded", None,
                                            "自动初剪草案已生成", project["versions"][-1]["number"])
                else:
                    stop.set()
                    self._finish_breath_job(user_id, project_id, job_id, "cancelled",
                                            "cancelled", "用户已取消自动初剪")
        return self._breath_job(user_id, project_id, job_id)

    def remove_tokens(self, user_id: str, project_id: str, request_id: str,
                      expected_version: int, alignment_id: str, token_ids: list[str]) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            payload = {"action": "token_remove", "expected_version": expected_version,
                       "alignment_id": alignment_id, "token_ids": token_ids}
            if self._replay(project, request_id, payload):
                return self._public(project)
            self._expected(project, expected_version)
            current = project["versions"][-1]
            if current.get("alignment_id") != alignment_id:
                raise AiEditFailure(409, "alignment_stale", "逐字时间已变化，请刷新后重选")
            alignment = self._alignment(project, current)
            if alignment is None or alignment.get("source_sha256") != project["source_sha256"]:
                raise AiEditFailure(409, "alignment_stale", "当前字级对齐不可用")
            by_id = {item["id"]: item for item in alignment["tokens"]}
            if len(token_ids) != len(set(token_ids)) or any(key not in by_id for key in token_ids):
                raise AiEditFailure(400, "invalid_token", "所选文字不存在或重复")
            selected = [by_id[key] for key in token_ids]
            if any(item["kind"] != "speech" or item["status"] != "aligned" or
                   item["start"] is None or item["end"] is None for item in selected):
                raise AiEditFailure(409, "unsafe_token", "未对齐的文字或标点不能直接剪音画")
            selected.sort(key=lambda item: (item["start"], item["end"]))
            cuts = []
            for token in selected:
                if cuts and token["start"] - cuts[-1]["end"] <= .08:
                    cuts[-1]["end"] = max(cuts[-1]["end"], token["end"])
                    cuts[-1]["token_ids"].append(token["id"])
                else:
                    cuts.append({"start": token["start"], "end": token["end"],
                                 "reason": "按字删除", "token_ids": [token["id"]],
                                 "alignment_id": alignment_id})
            other = [item for item in alignment["tokens"] if item["kind"] == "speech" and
                     item["status"] == "aligned" and item["id"] not in token_ids]
            uncertain_rows = {item["segment_id"] for item in alignment["tokens"]
                              if item["kind"] == "speech" and item["status"] != "aligned"}
            known_rows = {item["segment_id"] for item in alignment["tokens"]}
            uncertain_rows.update(row["id"] for row in current["transcript"]
                                  if row["id"] not in known_rows)
            for cut in cuts:
                if any(row["id"] in uncertain_rows and
                       max(0.0, min(cut["end"], row["end"]) -
                           max(cut["start"], row["start"])) > .005
                       for row in current["transcript"]):
                    raise AiEditFailure(409, "unsafe_cut_boundary",
                                        "切点附近有未对齐口播，不能自动跨过未知文字")
                if any(max(0.0, min(cut["end"], item["end"]) -
                               max(cut["start"], item["start"])) > .005 for item in other):
                    raise AiEditFailure(409, "unsafe_cut_boundary", "字与相邻口播时间重叠，请试听后调整切点")
                if cut["end"] - cut["start"] < .05:
                    raise AiEditFailure(409, "unsafe_token", "字的发声时间太短，不能安全自动剪切")
            kept = _subtract(current["kept"], cuts)
            for cut in cuts:
                cut["edl_hash_before"] = current.get("edl_hash") or _edl_hash(current["kept"])
                cut["edl_hash_after"] = _edl_hash(kept)
            self._new_version(project, "token_remove", kept, current["transcript"], cuts,
                              expected_version, current["transcript_status"],
                              current.get("unmapped_correction_text"))
            project["versions"][-1]["alignment_id"] = alignment_id
            project["suggestions"] = []
            self._record(project, request_id, payload)
            self._save(project)
            return self._public(project)

    def remove(self, user_id: str, project_id: str, request_id: str,
               expected_version: int, remove: list[dict]) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            payload = {"action": "remove", "expected_version": expected_version, "remove": remove}
            if self._replay(project, request_id, payload):
                return self._public(project)
            self._expected(project, expected_version)
            cuts = []
            for item in remove:
                start, end = item.get("start"), item.get("end")
                if (isinstance(start, bool) or isinstance(end, bool) or
                        not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or
                        not math.isfinite(start) or not math.isfinite(end) or
                        start < 0 or end > project["duration"] + .001 or end - start < .05):
                    raise AiEditFailure(400, "invalid_cut", "删除区间必须位于原片内且至少 0.05 秒")
                cuts.append({"start": round(float(start), 6), "end": round(min(float(end), project["duration"]), 6),
                             "reason": item.get("reason") or "用户选择删除"})
            cuts.sort(key=lambda row: row["start"])
            if any(left["end"] > right["start"] for left, right in zip(cuts, cuts[1:])):
                raise AiEditFailure(400, "overlapping_cuts", "删除区间不能互相重叠")
            previous = project["versions"][-1]
            kept = _subtract(previous["kept"], cuts)
            self._new_version(project, "remove", kept, previous["transcript"], cuts,
                              expected_version, previous["transcript_status"],
                              previous.get("unmapped_correction_text"))
            project["versions"][-1]["alignment_id"] = previous.get("alignment_id")
            project["suggestions"] = []
            self._record(project, request_id, payload)
            self._save(project)
            return self._public(project)

    def restore(self, user_id: str, project_id: str, request_id: str,
                expected_version: int, target_version: int | None = None) -> dict:
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            action = "restore" if target_version is not None else "undo"
            payload = {"action": action, "expected_version": expected_version,
                       "target_version": target_version}
            if self._replay(project, request_id, payload):
                return self._public(project)
            self._expected(project, expected_version)
            if target_version is None:
                target_version = project["versions"][-1]["parent_version"]
            if target_version is None or target_version >= expected_version:
                raise AiEditFailure(400, "invalid_version", "没有可恢复的旧版本")
            target = next((v for v in project["versions"] if v["number"] == target_version), None)
            if target is None:
                raise AiEditFailure(404, "not_found", "目标版本不存在")
            self._new_version(project, action, target["kept"], target["transcript"], [],
                              expected_version, target["transcript_status"],
                              target.get("unmapped_correction_text"))
            project["versions"][-1]["alignment_id"] = target.get("alignment_id")
            project["suggestions"] = []
            self._record(project, request_id, payload)
            self._save(project)
            return self._public(project)

    def cut_preview(self, user_id: str, project_id: str, version: int,
                    source_time: float) -> Path:
        """Render a short proxy using the same EDL graph and cut boundaries."""
        with self._project_lock(project_id):
            project = self._read(user_id, project_id)
            self._expected(project, version)
            if not math.isfinite(source_time) or not 0 <= source_time <= project["duration"]:
                raise AiEditFailure(400, "invalid_time", "试听位置必须在原片时间范围内")
            source_time = round(source_time * 4) / 4
            current = project["versions"][-1]
            mapping = _mapping(current["kept"])
            output_time = 0.0
            for interval in mapping:
                if source_time < interval["source_start"]:
                    break
                if source_time <= interval["source_end"]:
                    output_time = interval["output_start"] + source_time - interval["source_start"]
                    break
                output_time = interval["output_end"]
            total = current["output_duration"]
            window_start = max(0.0, output_time - 1.25)
            window_end = min(total, max(window_start + .5, output_time + 1.25))
            if window_end - window_start < .5:
                window_start, window_end = max(0.0, total - .5), total
            parts = []
            for interval in mapping:
                left = max(window_start, interval["output_start"])
                right = min(window_end, interval["output_end"])
                if right - left > .001:
                    parts.append([round(interval["source_start"] + left - interval["output_start"], 6),
                                  round(interval["source_start"] + right - interval["output_start"], 6)])
            if not parts:
                raise AiEditFailure(409, "preview_unavailable", "当前切点无法生成试听片段")
            fingerprint = hashlib.sha256(encoded({"source": project["source_sha256"],
                                                   "version": version, "parts": parts}).encode()).hexdigest()[:24]
            directory = (self.root / project_id / "previews" / fingerprint).resolve()
            if directory.parent.parent != (self.root / project_id).resolve():
                raise AiEditFailure(409, "preview_unavailable", "试听缓存位置无效")
            final = directory / "preview.mp4"
            if final.is_file():
                return final
            previews_root = directory.parent
            if previews_root.parent != (self.root / project_id).resolve():
                raise AiEditFailure(409, "preview_unavailable", "试听缓存位置无效")
            if previews_root.is_dir():
                archives = sorted((item for item in previews_root.iterdir() if item.is_dir()),
                                  key=lambda item: item.stat().st_mtime)
                for expired in archives[:-79]:
                    self._remove_owned(expired, previews_root)
            directory.mkdir(parents=True, exist_ok=True)
            source = self._source_file(project)
            config = load_config(self.store, user_id)
            (directory / "filter.txt").write_text(_filter_graph(parts), encoding="utf-8")
            partial = directory / "previewing.mp4"
            try:
                run_command([config["ffmpeg"], "-y", "-hide_banner", "-nostdin", "-i", source,
                             *filter_graph_args(config["ffmpeg"], "filter.txt", _filter_graph(parts)), "-map", "[vout]", "-map", "[aout]",
                             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                             "-movflags", "+faststart", partial], cwd=directory, env=None,
                            log=directory / "preview.log", stop=self.video_downloads.stop,
                            timeout=max(120, (window_end - window_start) * 20))
                info = probe_media(partial, config["ffprobe"])
                if (not info["has_video"] or not info["has_audio"] or
                        abs(info["duration"] - (window_end - window_start)) > .35):
                    raise AiEditFailure(409, "preview_unavailable", "切点试听片段校验失败")
                self._decode_with_stop(partial, config["ffmpeg"], self.video_downloads.stop,
                                       window_end - window_start)
                partial.replace(final)
                return final
            except BaseException:
                self._remove_owned(directory, directory.parent)
                raise

    def render(self, user_id: str, project_id: str, request_id: str,
               expected_version: int, *, stop: threading.Event | None = None,
               progress=None, adopt: bool = True) -> dict:
        stop = stop if stop is not None else threading.Event()
        def report(stage, percent):
            if progress is not None:
                try:
                    progress(stage, percent)
                except Exception:
                    pass
        with self._project_lock(project_id):
            self._check_stop(stop)
            project = self._read(user_id, project_id)
            payload = {"action": "render", "expected_version": expected_version}
            if not adopt:
                payload["adopt"] = False
            if self._replay(project, request_id, payload):
                return self._public(project)
            self._expected(project, expected_version)
            source = self._source_file(project)
            current = project["versions"][-1]
            base_id = current.get("base_media_job_id") or (
                current.get("media_job_id") if current.get("package_template") is None else None)
            if self._verified_media_job(user_id, project, expected_version, base_id, "ai_edit"):
                self._check_stop(stop)
                current["base_media_job_id"] = base_id
                if adopt:
                    current["media_job_id"] = base_id
                    current["package_template"] = None
                    current["package_style"] = None
                self._record(project, request_id, payload, base_id)
                with self._commit_guard(stop):
                    self._check_stop(stop)
                    self._save(project)
                return self._public(project)
            config = load_config(self.store, user_id)
            self._require_space(self.media.root,
                self._estimated_output_size(source.stat().st_size, current["output_duration"],
                                            project["width"], project["height"]))
            media_id = str(uuid.uuid4())
            archive = (self.media.root / media_id).resolve()
            if archive.parent != self.media.root.resolve():
                raise AiEditFailure(409, "invalid_output", "成片归档位置无效")
            archive.mkdir(parents=True, exist_ok=False)
            final = archive / "final.mp4"
            partial = archive / "rendering.mp4"
            intervals = current["kept"]
            (archive / "filter.txt").write_text(_filter_graph(intervals), encoding="utf-8")
            try:
                self._check_stop(stop)
                report("正在剪切并合成音画", 20)
                run_command([config["ffmpeg"], "-y", "-hide_banner", "-nostdin", "-i", source,
                             *filter_graph_args(config["ffmpeg"], "filter.txt", _filter_graph(intervals)), "-map", "[vout]", "-map", "[aout]",
                             "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
                             "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", partial],
                            cwd=archive, env=None, log=archive / "render.log", stop=stop,
                            timeout=max(300, min(7200, project["duration"] * 15)))
                self._check_stop(stop)
                info = probe_media(partial, config["ffprobe"])
                expected_duration = sum(b - a for a, b in intervals)
                if not info["has_video"] or not info["has_audio"] or abs(info["duration"] - expected_duration) > .35:
                    raise AiEditFailure(409, "invalid_output", "剪辑成片音视频或时长校验失败")
                report("完整解码验证成片", 80)
                self._decode_with_stop(partial, config["ffmpeg"], stop, expected_duration)
                partial.replace(final)
                captions, review = _mapped_aligned_transcript(current["transcript"], intervals,
                                                              self._alignment(project, current))
                (archive / "captions.json").write_text(json.dumps(captions, ensure_ascii=False, indent=2), encoding="utf-8")
                output_hash = _hash_file(final)
                self._check_stop(stop)
                created = now()
                media_value = {"id": media_id, "request_id": "ai-edit:" + media_id,
                               "creation_id": None, "revision": None,
                               "script": "".join(row["text"] for row in captions),
                               "title": project["original_filename"], "status": "succeeded",
                               "progress": 100, "stage": "已完成", "error": None,
                               "avatar": None, "voice": None, "origin": "ai_edit",
                               "source_skill": "superid-ai-edit", "output_path": str(final),
                               "output_metadata": {**info, "sha256": output_hash,
                                                   "source_sha256": project["source_sha256"],
                                                   "ai_edit_project_id": project_id,
                                                   "ai_edit_version": expected_version,
                                                   "render_profile": RENDER_PROFILE,
                                                   "caption_review_ids": review},
                               "created_at": created, "updated_at": created}
                current["base_media_job_id"] = media_id
                if adopt:
                    current["media_job_id"] = media_id
                    current["package_template"] = None
                    current["package_style"] = None
                self._record(project, request_id, payload, media_id)
                project["updated_at"] = created
                report("归档剪辑成片", 95)
                with self._commit_guard(stop):
                    with self.store.transaction() as db:
                        self._check_stop(stop)
                        assign_number(db, "media_jobs", user_id, media_value)
                        db.execute("INSERT INTO media_jobs VALUES(?,?,?,?,?,?)",
                                   (media_id, user_id, media_value["request_id"],
                                    encoded({"ai_edit_project_id": project_id, "version": expected_version}),
                                    "succeeded", encoded(media_value)))
                        db.execute("UPDATE ai_edit_projects SET value=? WHERE id=? AND user_id=?",
                                   (encoded(project), project_id, user_id))
                report("剪辑成片已完成", 100)
                return self._public(project)
            except BaseException:
                self._remove_owned(archive, self.media.root)
                raise

    def package(self, user_id: str, project_id: str, request_id: str,
                expected_version: int, template: str, style: dict, *,
                stop: threading.Event | None = None, progress=None) -> dict:
        """Burn mapped captions with the existing local FFmpeg post-production engine."""
        stop = stop if stop is not None else threading.Event()
        def report(stage, percent):
            if progress is not None:
                try:
                    progress(stage, percent)
                except Exception:
                    pass
        with self._project_lock(project_id):
            self._check_stop(stop)
            project = self._read(user_id, project_id)
            payload = {"action": "package", "expected_version": expected_version,
                       "template": template, "style": style}
            if self._replay(project, request_id, payload):
                return self._public(project)
            self._expected(project, expected_version)
            current = project["versions"][-1]
            base_id = current.get("base_media_job_id") or current.get("media_job_id")
            if not base_id:
                raise AiEditFailure(409, "render_required", "请先导出基础剪辑成片")
            base = self._verified_media_job(user_id, project, expected_version, base_id, "ai_edit")
            base_path = (self.media.root / base_id / "final.mp4").resolve()
            if base is None:
                raise AiEditFailure(409, "render_required", "基础剪辑成片与当前版本不一致")
            captions, review = _mapped_aligned_transcript(current["transcript"], current["kept"],
                                                          self._alignment(project, current))
            if not captions:
                raise AiEditFailure(409, "transcript_required", "请先取得并校对成片的分段转写")
            if review:
                raise AiEditFailure(409, "caption_review_required",
                                    "有分段字幕被切点截断；请调整切点或恢复后再包装")
            candidates = [current.get("media_job_id")]
            for row in self.store.all("SELECT id,value FROM media_jobs WHERE user_id=? "
                                      "AND status='succeeded' ORDER BY rowid DESC", (user_id,)):
                value = json.loads(row["value"])
                meta = value.get("output_metadata") or {}
                if (value.get("origin") == "ai_edit_package" and
                        meta.get("ai_edit_project_id") == project_id and
                        meta.get("ai_edit_version") == expected_version and
                        meta.get("base_media_job_id") == base_id and
                        meta.get("template") == template and meta.get("style") == style):
                    candidates.append(row["id"])
            for candidate in dict.fromkeys(candidates):
                if self._verified_media_job(user_id, project, expected_version, candidate,
                                            "ai_edit_package", base_id=base_id,
                                            template=template, style=style):
                    self._check_stop(stop)
                    current["base_media_job_id"] = base_id
                    current["media_job_id"] = candidate
                    current["package_template"] = template
                    current["package_style"] = style
                    self._record(project, request_id, payload, candidate)
                    with self._commit_guard(stop):
                        self._check_stop(stop)
                        self._save(project)
                    return self._public(project)
            config = load_config(self.store, user_id)
            estimate = self._estimated_output_size(base_path.stat().st_size,
                current["output_duration"], project["width"], project["height"])
            self._require_space(self.media.root, base_path.stat().st_size + estimate * 2)
            media_id = str(uuid.uuid4())
            archive = (self.media.root / media_id).resolve()
            if archive.parent != self.media.root.resolve():
                raise AiEditFailure(409, "invalid_output", "包装成片归档位置无效")
            archive.mkdir(parents=True, exist_ok=False)
            try:
                self._check_stop(stop)
                report("准备字幕与模板", 10)
                result = render_edit({"edit": {"video": {"path": str(base_path),
                                                       "sha256": _hash_file(base_path)},
                                               "captions": [{"id": row["id"], "start": row["start"],
                                                             "end": row["end"], "text": row["text"]}
                                                            for row in captions],
                                               "template": template, "style": style,
                                               "remove_silence": False}},
                                     archive, config, stop,
                                     lambda stage, percent: report(stage, min(75, max(10, percent * .75))))
                final = archive / "final.mp4"
                self._copy_with_stop(Path(result["path"]), final, stop)
                report("完整解码验证包装成片", 82)
                self._decode_with_stop(final, config["ffmpeg"], stop, current["output_duration"])
                info = probe_media(final, config["ffprobe"])
                if (not info["has_video"] or not info["has_audio"] or
                        abs(info["duration"] - current["output_duration"]) > .35):
                    raise AiEditFailure(409, "invalid_output", "包装成片音视频或时长校验失败")
                output_hash = _hash_file(final)
                self._check_stop(stop)
                created = now()
                media_value = {"id": media_id, "request_id": "ai-edit-package:" + media_id,
                               "creation_id": None, "revision": None,
                               "script": "".join(row["text"] for row in captions),
                               "title": project["original_filename"], "status": "succeeded",
                               "progress": 100, "stage": "已完成", "error": None,
                               "avatar": None, "voice": None, "origin": "ai_edit_package",
                               "source_skill": "superid-ai-edit-visual", "output_path": str(final),
                               "output_metadata": {**info, "sha256": output_hash,
                                                   "source_sha256": project["source_sha256"],
                                                   "ai_edit_project_id": project_id,
                                                   "ai_edit_version": expected_version,
                                                   "base_media_job_id": base_id,
                                                   "template": template, "style": style,
                                                   "caption_review_ids": review},
                               "created_at": created, "updated_at": created}
                current["base_media_job_id"] = base_id
                current["media_job_id"] = media_id
                current["package_template"] = template
                current["package_style"] = style
                self._record(project, request_id, payload, media_id)
                project["updated_at"] = created
                report("归档包装成片", 95)
                with self._commit_guard(stop):
                    with self.store.transaction() as db:
                        self._check_stop(stop)
                        assign_number(db, "media_jobs", user_id, media_value)
                        db.execute("INSERT INTO media_jobs VALUES(?,?,?,?,?,?)",
                                   (media_id, user_id, media_value["request_id"],
                                    encoded({"ai_edit_project_id": project_id,
                                             "base_media_job_id": base_id, "version": expected_version}),
                                    "succeeded", encoded(media_value)))
                        db.execute("UPDATE ai_edit_projects SET value=? WHERE id=? AND user_id=?",
                                   (encoded(project), project_id, user_id))
                # The validated final and caption manifest are durable; these
                # two full video copies only served the packaging operation.
                for temporary in (archive / "source.mp4", Path(result["path"])):
                    if temporary.resolve().parent == archive and temporary != final:
                        try:
                            temporary.unlink(missing_ok=True)
                        except OSError:
                            pass
                report("包装成片已完成", 100)
                return self._public(project)
            except BaseException:
                self._remove_owned(archive, self.media.root)
                raise



_SERVICE_INITIALIZATION = threading.RLock()


def get_ai_edit_service(app) -> AiEditService:
    """Initialize after app lifespan creates Store, MediaManager and source catalog."""
    with _SERVICE_INITIALIZATION:
        if not hasattr(app.state, "ai_edit"):
            app.state.ai_edit = AiEditService(app.state.store, app.state.media,
                                              app.state.video_downloads)
        return app.state.ai_edit


def create_ai_edit_router(app, authenticated, error):
    """Lazy initialization matches the app lifespan's Store/MediaManager setup."""
    router = APIRouter(prefix="/api/ai-edit")

    def service() -> AiEditService:
        return get_ai_edit_service(app)

    def call(action):
        try:
            return {"project": action()}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from None
        except OSError as exc:
            raise error(500, "edit_failed", "剪辑文件处理失败，请检查磁盘空间或媒体运行环境") from exc

    def user(auth) -> str:
        return str(auth["user"]["id"])

    @router.post("/projects")
    def create(body: CreateProject, auth=Depends(authenticated)):
        return call(lambda: service().create_project(user(auth), body.source_id, body.request_id))

    @router.post("/projects/from-media")
    def from_media(body: CreateFromMedia, auth=Depends(authenticated)):
        return call(lambda: service().import_media(user(auth), body.media_job_id, body.request_id))

    @router.post('/projects/from-retired-edit')
    def from_retired_edit(body: CreateFromMedia, auth=Depends(authenticated)):
        def reuse():
            owner = user(auth)
            row = app.state.store.one('SELECT value FROM production_jobs WHERE id=? AND user_id=?', (body.media_job_id, owner))
            from .editing_retirement import retired_job
            job = json.loads(row['value']) if row else {}
            if not row or not retired_job(job) or job.get('kind') != 'edit':
                raise AiEditFailure(404, 'not_found', '原剪辑任务不存在')
            from .ai_edit_media_import import import_media
            return import_media(service(), owner, job.get('source_job_id', ''), body.request_id, production=True)
        return call(reuse)

    @router.get("/projects")
    def list_all(auth=Depends(authenticated)):
        return {"items": service().list_projects(user(auth))}

    @router.get("/projects/{project_id}")
    def detail(project_id: str, auth=Depends(authenticated)):
        return call(lambda: service().get_project(user(auth), project_id))

    @file_route(router, app, "/projects/{project_id}/source")
    def source(project_id: str, auth=Depends(authenticated)):
        try:
            path = service().get_source_file(user(auth), project_id)
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None
        media_type = {".mp4": "video/mp4", ".mov": "video/quicktime",
                      ".webm": "video/webm"}.get(path.suffix.lower(), "application/octet-stream")
        return FileResponse(path, media_type=media_type)

    @router.post("/projects/{project_id}/refresh-transcript")
    def refresh(project_id: str, auth=Depends(authenticated)):
        return call(lambda: service().refresh_transcript(user(auth), project_id))

    @router.post("/projects/{project_id}/transcriptions", status_code=202)
    def transcribe_project(project_id: str, body: VersionAction, request: Request, auth=Depends(authenticated)):
        try:
            return {"job": service().create_transcription(user(auth), project_id,
                                                           body.request_id, body.expected_version,
                                                           authorize_start=mcp_task_start(request))}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.get("/projects/{project_id}/transcriptions/{job_id}")
    def transcription_get(project_id: str, job_id: str, auth=Depends(authenticated)):
        try:
            return {"job": service().get_transcription(user(auth), project_id, job_id)}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/projects/{project_id}/transcriptions/{job_id}/cancel")
    def transcription_cancel(project_id: str, job_id: str, auth=Depends(authenticated)):
        try:
            return {"job": service().cancel_transcription(user(auth), project_id, job_id)}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.put("/projects/{project_id}/transcript")
    def transcript(project_id: str, body: TranscriptEdit, auth=Depends(authenticated)):
        return call(lambda: service().update_transcript(user(auth), project_id, body.request_id,
                                                        body.expected_version, body.segments))

    @router.get("/projects/{project_id}/alignment/readiness")
    def alignment_ready(project_id: str, request: Request, auth=Depends(authenticated)):
        try:
            status = service().alignment_readiness(user(auth), project_id)
            if mcp_task_start(request) and status['available']:
                status.update(requires_fee_confirmation=False, message='发起对齐即授权本次费用，已有字词时间可复用。')
            return status
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.get("/projects/{project_id}/alignment")
    def alignment_get(project_id: str, auth=Depends(authenticated)):
        try:
            return {"alignment": service().alignment_status(user(auth), project_id)}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/projects/{project_id}/alignment", status_code=202)
    def alignment_create(project_id: str, body: VersionAction, request: Request, auth=Depends(authenticated)):
        try:
            return {"job": service().create_alignment(user(auth), project_id,
                                                       body.request_id, body.expected_version,
                                                       authorize_start=mcp_task_start(request))}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.get("/projects/{project_id}/alignment/jobs/{job_id}")
    def alignment_job_get(project_id: str, job_id: str, auth=Depends(authenticated)):
        try:
            return {"job": service().get_alignment_job(user(auth), project_id, job_id)}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/projects/{project_id}/alignment/jobs/{job_id}/cancel")
    def alignment_job_cancel(project_id: str, job_id: str, auth=Depends(authenticated)):
        try:
            return {"job": service().cancel_alignment(user(auth), project_id, job_id)}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/projects/{project_id}/breaths/analyze")
    def breaths_analyze(project_id: str, body: BreathAnalysisRequest, auth=Depends(authenticated)):
        try:
            return {"analysis": service().analyze_breaths(user(auth), project_id,
                                                           body.expected_version)}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/projects/{project_id}/breaths/apply")
    def breaths_apply(project_id: str, body: BreathApply, auth=Depends(authenticated)):
        return call(lambda: service().apply_breaths(user(auth), project_id, body.request_id,
                                                    body.expected_version, body.candidate_ids))

    @router.post("/projects/{project_id}/breaths/auto-apply")
    def breaths_auto_apply(project_id: str, body: VersionAction, auth=Depends(authenticated)):
        return call(lambda: service().auto_apply_breaths(user(auth), project_id,
                                                         body.request_id, body.expected_version))

    @router.post("/projects/{project_id}/breaths/auto-apply/jobs", status_code=202)
    def breath_job_create(project_id: str, body: VersionAction, auth=Depends(authenticated)):
        try:
            return {"job": service().create_breath_job(user(auth), project_id,
                                                       body.request_id, body.expected_version)}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.get("/projects/{project_id}/breaths/auto-apply/jobs/{job_id}")
    def breath_job_get(project_id: str, job_id: str, auth=Depends(authenticated)):
        try:
            return {"job": service().get_breath_job(user(auth), project_id, job_id)}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/projects/{project_id}/breaths/auto-apply/jobs/{job_id}/cancel")
    def breath_job_cancel(project_id: str, job_id: str, auth=Depends(authenticated)):
        try:
            return {"job": service().cancel_breath_job(user(auth), project_id, job_id)}
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/projects/{project_id}/tokens/remove")
    def tokens_remove(project_id: str, body: TokenRemoval, auth=Depends(authenticated)):
        return call(lambda: service().remove_tokens(user(auth), project_id, body.request_id,
                                                    body.expected_version, body.alignment_id,
                                                    body.token_ids))

    @router.get("/projects/{project_id}/cuts/preview")
    def cuts_preview(project_id: str, version: int, source_time: float,
                     auth=Depends(authenticated)):
        try:
            path = service().cut_preview(user(auth), project_id, version, source_time)
            return FileResponse(path, media_type="video/mp4")
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None
        except MediaFailure as exc:
            raise error(503, exc.code, exc.message) from None

    @router.post("/projects/{project_id}/suggestions")
    def suggestions(project_id: str, auth=Depends(authenticated)):
        return call(lambda: service().suggestions(user(auth), project_id))

    @router.post("/projects/{project_id}/versions")
    def save_version(project_id: str, body: SaveVersion, auth=Depends(authenticated)):
        return call(lambda: service().remove(user(auth), project_id, body.request_id,
                                             body.expected_version,
                                             [item.model_dump() for item in body.remove]))

    @router.post("/projects/{project_id}/undo")
    def undo(project_id: str, body: VersionAction, auth=Depends(authenticated)):
        return call(lambda: service().restore(user(auth), project_id, body.request_id,
                                              body.expected_version))

    @router.post("/projects/{project_id}/versions/restore")
    def restore(project_id: str, body: RestoreVersion, auth=Depends(authenticated)):
        return call(lambda: service().restore(user(auth), project_id, body.request_id,
                                              body.expected_version, body.target_version))

    @file_route(router, app, "/projects/{project_id}/file")
    def file(project_id: str, auth=Depends(authenticated)):
        try:
            project = service().get_project(user(auth), project_id)
        except AiEditFailure as exc:
            raise error(exc.status, exc.code, exc.message) from None
        media_id = project.get("media_job_id")
        if not media_id:
            raise error(409, "not_ready", "当前版本尚未导出成片")
        row = app.state.store.one("SELECT value,status FROM media_jobs WHERE id=? AND user_id=?",
                                  (media_id, user(auth)))
        path = (app.state.media.root / media_id / "final.mp4").resolve()
        if (row is None or row["status"] != "succeeded" or
                path.parent != app.state.media.root.resolve() / media_id or
                json.loads(row["value"]).get("output_path") != str(path) or not path.is_file()):
            raise error(404, "not_found", "成片文件不存在")
        return FileResponse(path, media_type="video/mp4")

    return router
