"""Account-scoped, immutable production jobs shared by GUI, CLI and MCP."""
from __future__ import annotations
from .task_concurrency import task_key, TaskExecutor

import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from contextlib import nullcontext
import hashlib
from .ai_policies import job_scope as policy_job_scope
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import sys
import threading
from types import SimpleNamespace
from typing import Literal
from urllib.parse import unquote
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, Query, Request
from .business_number_store import assign_number
from .local_files import file_route
from .long_edit import TargetTimeRange, MAX_SOURCE_SECONDS

from fastapi.responses import FileResponse
from pydantic import Field, ValidationError, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from .creator import RequestId, timestamp
from .cloud_media import CloudMediaError, _points
from .production_cloud_recovery import ContinueQuote, ContinueJob, request_binding, check_continuation
from .ip_profile import StrictInput, encoded
from .media import load_config, public_job as public_media_job
from .local_agent import cli_command
from .media_runner import MediaFailure
from .material_library import MaterialRef, freeze_materials
from .speech_controls import speech_profile, speech_values, validate_speech_controls
from .production_audio import (_cancel, _copy_asset, _decode, _execute, _media_environment,
                               _probe, _sha256, render_narration, supported_capabilities as audio_capabilities)
from .production_avatar import render_avatar, supported_capabilities as avatar_capabilities
from .production_audio_source import render_audio_source
from .production_cover import CAPABILITIES as COVER_CAPABILITIES, render_cover
from .production_edit import CAPABILITIES as EDIT_CAPABILITIES, generate_captions, render_edit, validate_segments
from .prompt_templates import resolve_template
from .video_asr import runtime_available
from .video_copy import Identifier, _fingerprint, _project, _reference
from .workbuddy_setup import WorkBuddySetup
from .text_script import TEXT_POLICY, publication as simplify_publication

KINDS = Literal["narration", "avatar", "captions", "edit", "metadata", "cover"]
ACTIVE = {"queued", "running"}
FONTS = Literal["Microsoft YaHei", "微软雅黑", "SimHei", "黑体", "SimSun", "宋体"]


class CloudExecutionOptions(StrictInput):
    execution: Literal["local", "cloud"] | None = None
    quote_id: str | None = Field(default=None, min_length=1, max_length=128)
    accepted_points: int | float | str | None = None

    @field_validator("accepted_points", mode="before")
    @classmethod
    def valid_points(cls, value):
        if value is not None:
            try:
                _points(value)
            except CloudMediaError:
                raise ValueError("points must be a nonnegative finite decimal") from None
        return value


class NarrationOptions(CloudExecutionOptions):
    voice_id: Identifier | None = None
    source_audio_asset_id: Identifier | None = None
    source_audio_version: int | None = Field(default=None, ge=1)
    audio_source_creation_id: Identifier | None = None
    audio_source_revision: int | None = Field(default=None, ge=1)
    confirmed_audio_content: bool = False
    speed: float = Field(default=1, ge=.5, le=2, allow_inf_nan=False)
    emotion: str = Field(default="neutral", max_length=200)
    model_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,100}$")
    pitch: float = Field(default=0, ge=-24, le=24, allow_inf_nan=False, strict=True)
    volume: float = Field(default=1, ge=0, le=10, allow_inf_nan=False, strict=True)
    emotion_audio_asset_id: str | None = Field(default=None, min_length=1, max_length=256)
    emotion_prompt: str | None = Field(default=None, min_length=1, max_length=2000)
    emotion_strength: float | None = Field(default=None, ge=0, le=10, allow_inf_nan=False, strict=True)
    dialect: str | None = Field(default=None, min_length=1, max_length=100)
    model_parameters: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_source(self):
        if self.source_audio_asset_id:
            if (not self.confirmed_audio_content or self.source_audio_version is None or not self.audio_source_creation_id or self.audio_source_revision is None
                    or self.execution != "local" or self.voice_id is not None or self.quote_id is not None
                    or self.accepted_points is not None or self.speed != 1 or self.emotion not in {"neutral", "normal"}
                    or self.model_code not in {None, "provider-default"} or self.pitch != 0 or self.volume != 1
                    or self.emotion_audio_asset_id or self.emotion_prompt or self.emotion_strength is not None
                    or self.dialect or self.model_parameters):
                raise ValueError("请核对配音来源和稿件版本，导入配音不需要合成参数或积分报价")
        elif not self.voice_id or self.confirmed_audio_content or self.source_audio_version is not None or self.audio_source_creation_id or self.audio_source_revision is not None:
            raise ValueError("请选择声音，或明确选用已有配音")
        return self


class ShotOptions(StrictInput):
    avatar_id: Identifier
    duration: float | None = Field(default=None, ge=.25, allow_inf_nan=False)


class AvatarOptions(CloudExecutionOptions):
    shots: list[ShotOptions] = Field(min_length=1, max_length=32)


class Caption(StrictInput):
    id: str | int
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)
    text: str = Field(min_length=1, max_length=4000)
    overlay_asset_id: str | None = None


class SubtitleStyle(StrictInput):
    font: FONTS = "Microsoft YaHei"
    font_size: float = Field(default=36, ge=8, le=300, allow_inf_nan=False)
    color: str = "#FFFFFF"
    outline_color: str = "#121212"
    outline_width: float = Field(default=2, ge=0, le=20, allow_inf_nan=False)
    position: Literal["bottom", "middle", "top"] = "bottom"


class EditOptions(StrictInput):
    presenter_mode: Literal["presenter", "narration"] = "presenter"
    engine: Literal["local", "talkcraft", "adu", "kinetic"] = "local"
    instruction: str = Field(default="", max_length=6000)
    materials: list["MaterialRef"] | None = Field(default=None, max_length=5000)
    required_article_images: list[Identifier] = Field(default_factory=list, max_length=300)
    effect_id: str | None = Field(default=None, min_length=1, max_length=80)
    effect_revision: str | None = Field(default=None, min_length=1, max_length=80)
    reference_edit_job_id: Identifier | None = None
    target_time_range: TargetTimeRange | None = None
    captions: list[Caption] = Field(default_factory=list, max_length=2000)
    style: SubtitleStyle = Field(default_factory=SubtitleStyle)
    title: str = Field(default="", max_length=4000)
    subtitle: str = Field(default="", max_length=4000)
    bgm_asset_id: str | None = None
    voice_volume: float = Field(default=1, ge=0, le=5, allow_inf_nan=False)
    bgm_volume: float = Field(default=.3, ge=0, le=5, allow_inf_nan=False)
    remove_silence: bool = False
    template: Literal["none", "clean", "warm", "outline"] = "none"

    @model_validator(mode="before")
    @classmethod
    def infer_method_engine(cls, values):
        if isinstance(values, dict) and values.get("effect_id") and "engine" not in values:
            from .editing_methods import engine_for
            try:
                return {**values, "engine": engine_for(values["effect_id"])}
            except MediaFailure as exc:
                raise ValueError(str(exc)) from None
        return values

    @model_validator(mode="after")
    def numbered_effect(self):
        if self.engine == "adu" and not self.effect_id:
            raise ValueError("Choose an ADu template before editing")
        if (self.effect_id or self.effect_revision or self.reference_edit_job_id) and self.engine not in {"talkcraft", "adu", "kinetic"}:
            raise ValueError("Effects require the AI editing engine")
        if self.effect_id:
            from .editing_methods import engine_for
            try:
                if engine_for(self.effect_id) != self.engine:
                    raise ValueError("Editing method and engine do not match")
            except MediaFailure as exc:
                raise ValueError(str(exc)) from None
        if (self.effect_revision or self.reference_edit_job_id) and not self.effect_id:
            raise ValueError("An effect number is required")
        if self.target_time_range and not self.reference_edit_job_id:
            raise ValueError("A completed edit reference is required for a time range")
        return self


class MetadataOptions(StrictInput):
    auto_apply: bool = True
    unified_copy: bool = False
    prompt_template_id: Identifier = "builtin-title"
    prompt_template_version: int | None = Field(default=None, ge=1)
    channels: list[str] | None = Field(default=None, min_length=1, max_length=5)
    channel_only: bool = False

    @model_validator(mode="after")
    def scoped_channel_copy(self):
        if self.unified_copy and (self.channels or self.channel_only):
            raise ValueError("统一文案不能同时指定单独渠道文案")
        if self.channel_only and (self.auto_apply or not self.channels or len(self.channels) != 1):
            raise ValueError("单渠道调整须选择一个渠道，并在预览后采用")
        return self


class CoverLayer(StrictInput):
    text: str = Field(min_length=1, max_length=4000)
    x: float = Field(ge=0, allow_inf_nan=False)
    y: float = Field(ge=0, allow_inf_nan=False)
    font_size: float = Field(default=96, ge=8, le=500, allow_inf_nan=False)
    color: str = "#FFFFFF"
    rotation: float = Field(default=0, ge=-360, le=360, allow_inf_nan=False)


class CoverMask(StrictInput):
    enabled: bool = False
    color: str = "#000000"
    opacity: float = Field(default=.45, ge=0, le=1, allow_inf_nan=False)
    roundness: float = Field(default=0, ge=0, allow_inf_nan=False)


class CoverOptions(StrictInput):
    person_mode: Literal["auto", "selected", "none"] = "auto"
    person_asset_id: Identifier | None = None
    auto_select: bool = True
    cover_text: str | None = Field(default=None, max_length=200)
    channel_slots: list[str] = Field(default_factory=list, max_length=5)
    cover_layouts: list[dict] = Field(default_factory=list, max_length=10)
    engine: Literal["local", "codebuddy"] = "local"
    instruction: str = Field(default="", max_length=6000)
    generate_metadata: bool = False
    reference_cover_job_id: Identifier | None = None
    prompt_template_id: Identifier = "builtin-title"
    prompt_template_version: int | None = Field(default=None, ge=1)
    at: float = Field(default=0, ge=0, allow_inf_nan=False)
    width: int = Field(default=1080, ge=64, le=4096)
    height: int = Field(default=1920, ge=64, le=4096)
    font: FONTS = "Microsoft YaHei"
    template: Literal["default", "dark", "yellow", "card"] = "default"
    layers: list[CoverLayer] = Field(default_factory=list, max_length=30)
    mask: CoverMask = Field(default_factory=CoverMask)
    background_asset_id: str | None = None
    background_fit: Literal["cover", "contain", "contain_blur"] = "cover"


OPTION_MODELS = {"narration": NarrationOptions, "avatar": AvatarOptions, "captions": StrictInput,
                 "edit": EditOptions, "metadata": MetadataOptions, "cover": CoverOptions}


class JobCreate(StrictInput):
    request_id: RequestId
    project_id: Identifier
    kind: KINDS
    source_job_id: Identifier | None = None
    options: dict = Field(default_factory=dict)


class ResumeEdit(StrictInput):
    original_inputs: bool = Field(default=False, strict=True)


class Selection(StrictInput):
    project_id: Identifier
    kind: KINDS
    job_id: Identifier


class Metadata(StrictInput):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)
    tags: list[str] = Field(default_factory=list, max_length=30)
    cover_lines: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("title")
    @classmethod
    def title_nonblank(cls, value):
        if not value.strip():
            raise ValueError("标题不能为空")
        return value.strip()

    @field_validator("tags", "cover_lines")
    @classmethod
    def short_strings(cls, value):
        if any(not item.strip() or len(item) > 200 for item in value):
            raise ValueError("标签或封面文案不能为空或过长")
        return [item.strip() for item in value]


class MetadataUpdate(Metadata):
    expected_version: int = Field(ge=1)


class VoiceSample(StrictInput):
    asset_id: Identifier
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=200)


def _hash(value):
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


def _read(db, table, identifier, user, error):
    # Table names are constants from this module, never request data.
    row = db.execute(f"SELECT value FROM {table} WHERE id=? AND user_id=?", (identifier, user)).fetchone()
    if row is None:
        raise error(404, "not_found", "任务或素材不存在")
    return json.loads(row["value"])


def _current(db, user, project_id, error, *, require=False):
    project = _project(db, user, project_id, error)
    row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?",
                     (project.get("current_creation_id"), user)).fetchone()
    creation = json.loads(row["value"]) if row else None
    row = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1",
                     (creation["id"],)).fetchone() if creation else None
    draft = json.loads(row["value"]) if row else None
    approved = bool(creation and draft and creation.get("format") == "script"
                    and creation.get("status") == "approved" and creation.get("approved_revision") == draft["number"])
    reference = _reference(db, user, project)
    if not reference or _fingerprint(db, user, project, reference) != project.get("creation_fingerprint"):
        approved = False
    result = ({"id": creation["id"], "version": creation["version"], "revision": draft["number"],
               "title": draft["title"], "body": draft["body"], "approved": approved,
               "source_hash": _hash({"title": draft["title"], "body": draft["body"]})}
              if creation and draft else None)
    if require and (not result or not result["approved"]):
        raise error(409, "revision_not_approved", "请先保存并确认当前最新口播稿")
    return result


def _workspace(db, user, project_id):
    row = db.execute("SELECT value FROM production_workspaces WHERE user_id=? AND project_id=?", (user, project_id)).fetchone()
    return json.loads(row["value"]) if row else {"project_id": project_id, "version": 1,
        "metadata_version": 1, "selected": {}, "metadata": {"title": "", "description": "", "tags": [], "cover_lines": []}}


def _metadata_stale(workspace, creation):
    return bool(any(workspace["metadata"].values()) and (
        not creation or workspace.get("metadata_source") != {
            "creation_id": creation["id"], "revision": creation["revision"]}))


def _current_metadata(workspace, creation):
    # Project IDs survive new scripts. Keep historical copy stored, but never
    # offer it as input for another script or revision.
    return ({"title": "", "description": "", "tags": [], "cover_lines": []}
            if _metadata_stale(workspace, creation) else workspace["metadata"])


def _save_workspace(db, user, value):
    value["version"] += 1
    value["updated_at"] = timestamp()
    db.execute("INSERT INTO production_workspaces VALUES(?,?,?) ON CONFLICT(user_id,project_id) DO UPDATE SET value=excluded.value",
               (user, value["project_id"], encoded(value)))


def _stale(db, user, job, error, seen=None, *, check_cover_metadata=True):
    seen = set(seen or ())
    if job["id"] in seen or len(seen) > 8:
        return True
    seen.add(job["id"])
    try:
        current = _current(db, user, job["project_id"], error)
    except Exception as exc:
        if getattr(exc, "status", None) == 404:
            return True
        raise
    if (not current or not current["approved"] or current["id"] != job["creation_id"]
            or current["revision"] != job["revision"] or current["source_hash"] != job["_source_hash"]):
        return True
    inputs = job.get("_runner_inputs", {})
    if check_cover_metadata and job["kind"] == "cover" and inputs.get("cover_text") is not None:
        from .production_title_cover import cover_matches
        if not cover_matches(db, user, job, current):
            return True
    if (check_cover_metadata and job["kind"] == "cover" and inputs.get("engine") == "codebuddy"
            and inputs.get("cover_text") is None and not inputs.get("generate_metadata") and any(inputs.get("metadata", {}).values())):
        workspace = _workspace(db, user, job["project_id"])
        if _metadata_stale(workspace, current) or inputs["metadata"] != workspace["metadata"]:
            return True
    if job.get("source_job_id"):
        row = db.execute("SELECT value FROM production_jobs WHERE id=? AND user_id=?", (job["source_job_id"], user)).fetchone()
        if not row:
            return True
        source = json.loads(row["value"])
        workspace = _workspace(db, user, job["project_id"])
        if (source["status"] != "succeeded" or source["project_id"] != job["project_id"]
                or workspace["selected"].get(source["kind"]) != source["id"] or _stale(db, user, source, error, seen)):
            return True
    return False


def _redact(value):
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()
                if not key.startswith("_") and key not in {"path", "font_path", "output_path", "config", "agent_result"}}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _public(db, user, job, error):
    from .editing_methods import describe_job
    result = _redact(job)
    if job.get("_cloud_continuation"):
        # A queued continuation has a different quote. Do not briefly display
        # the previous attempt's settled amount as its current frozen balance.
        result.pop("points", None)
        result.pop("billing_status", None)
    frozen_template = job.get("_runner_inputs", {}).get("template_metadata", {})
    if frozen_template and frozen_template.get("id") == job.get("effect_id"):
        result["template_name"] = frozen_template.get("name", "AI剪辑模板")
    result["can_retry_save"] = bool(job.get("_generated_text_ready") and job["status"] in {"failed", "interrupted"})
    from .cloud_progress import cached_production_progress
    progress = cached_production_progress(db, user, job)
    if progress: result["cloud_progress"] = progress
    if job.get("execution") == "cloud" and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_media_remote_jobs'").fetchone():
        row = db.execute("SELECT value FROM cloud_media_remote_jobs WHERE user_key=? AND request_id=?", (user, request_binding(job)[0])).fetchone()
        if row:
            remote = json.loads(row["value"])
            if job.get("_cloud_continuation"):
                result["points"] = request_binding(job)[2]
            parts = remote.get("result") or {}
            result["cloud_recovery"] = {"status": remote["status"], "job_id": remote["id"],
                "completed_parts": parts.get("completedParts"), "total_parts": parts.get("totalParts"),
                "can_continue": remote["status"] == "failed" and parts.get("canRetryGeneration") is True,
                "can_retry_assembly": parts.get("canRetryAssembly") is True}
            billing = (remote.get("result") or {}).get("billing")
            if billing:
                result["cloud_billing"] = billing
                result["cloud_job_id"] = remote["id"]
                if billing.get("status") == "captured": result["points"] = billing["finalPoints"]
    result["recovery_required"] = production_recovery_required(db, user, job)
    result["stale"] = _stale(db, user, job, error)
    from .edit_recovery import is_recoverable_local_edit, source_owned
    stopped_edit = job.get('kind') == 'edit' and job.get('status') in {'failed', 'interrupted', 'cancelled'}
    recoverable = stopped_edit and is_recoverable_local_edit(job)
    if stopped_edit and not recoverable:
        # The 2.22 client stored the executor only in its workspace. Read it
        # without migrating or mutating the original business row.
        database = next((row[2] for row in db.execute('PRAGMA database_list') if row[1] == 'main'), '')
        if database:
            recoverable = is_recoverable_local_edit(job, Path(database).parent / 'production' / job['id'])
    result['can_resume'] = bool(recoverable)
    result['can_resume_original'] = bool(recoverable and source_owned(db, user, job))
    result["file_url"] = f"/api/production/jobs/{job['id']}/file" if job["status"] == "succeeded" and job.get("_output_path") and job.get("original_file_available") is not False else None
    return describe_job(result)


def production_recovery_required(db, user, job):
    """The durable cloud journal is authoritative even before remote-ID backfill."""
    if job["status"] == "reconciliation_required":
        return True
    if (job["status"] != "failed" or job.get("execution") != "cloud"
            or (job.get("error") or {}).get("code") == "cloud_generation_failed"):
        return False
    if job.get("cloud_job_id") or job.get("remote_job_id"):
        return True
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_media_job_requests'").fetchone():
        state = db.execute("SELECT status,remote_job_id FROM cloud_media_job_requests WHERE user_key=? AND request_id=?",
                           (user, job["id"])).fetchone()
        return bool(state and (state["remote_job_id"] or state["status"] in {"submitting", "accepted", "unknown"}))
    return False


def production_project_busy(db, user, project_id, *, allowed_jobs=()):
    for row in db.execute("SELECT value,status FROM production_jobs WHERE user_id=? AND project_id=? "
                          "AND status IN ('queued','running','reconciliation_required','failed')", (user, project_id)):
        if json.loads(row["value"]).get("id") in allowed_jobs:
            continue
        if row["status"] in {"queued", "running", "reconciliation_required"} or production_recovery_required(db, user, json.loads(row["value"])):
            return True
    return False


def _select(db, user, workspace, job):
    selected = workspace["selected"]
    original_edit = selected.get("edit")
    if selected.get(job["kind"]) == job["id"]:
        return
    selected[job["kind"]] = job["id"]
    # Remove selections whose direct source no longer matches the selection;
    # repeat so an edit change also clears its cover and metadata descendants.
    changed = True
    while changed:
        changed = False
        for kind, identifier in list(selected.items()):
            row = db.execute("SELECT value FROM production_jobs WHERE id=? AND user_id=?", (identifier, user)).fetchone()
            current = json.loads(row["value"]) if row else None
            source = db.execute("SELECT value FROM production_jobs WHERE id=? AND user_id=?",
                (current["source_job_id"], user)).fetchone() if current and current.get("source_job_id") else None
            parent = json.loads(source["value"]) if source else None
            if current is None or (current.get("source_job_id") and (not parent or selected.get(parent["kind"]) != parent["id"])):
                del selected[kind]
                changed = True
    if selected.get("edit") != original_edit:
        workspace.pop("_manual_titles", None)


def _asset(db, user, identifier, kinds, error):
    row = db.execute("SELECT value FROM media_assets WHERE id=? AND user_id=?", (identifier, user)).fetchone()
    table = "media_assets"
    if not row:
        row = db.execute("SELECT value FROM production_assets WHERE id=? AND user_id=?", (identifier, user)).fetchone()
        table = "production_assets"
    if not row:
        raise error(404, "not_found", "素材不存在")
    result = json.loads(row["value"])
    if result["kind"] not in kinds:
        raise error(400, "invalid_asset", "素材类型不匹配")
    return {**result, "_table": table}


def _walk_assets(value):
    if isinstance(value, dict):
        if "path" in value:
            yield value
        else:
            for item in value.values():
                yield from _walk_assets(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_assets(item)


def _freeze_snapshot(inputs, stop):
    for asset in _walk_assets(inputs):
        path = Path(asset["path"]).resolve()
        if not path.is_file():
            raise MediaFailure("invalid_asset", "输入文件已不存在")
        before = path.stat()
        if asset.get("size") is not None and asset["size"] != before.st_size or (
                asset.get("mtime_ns") is not None and asset["mtime_ns"] != before.st_mtime_ns):
            raise MediaFailure("asset_changed", "素材已变化，请重新导入")
        actual = _sha256(path, stop)
        after = path.stat()
        if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns or (
                asset.get("sha256") and asset["sha256"] != actual):
            raise MediaFailure("asset_changed", "输入文件与已保存版本不一致")
        asset.update(path=str(path), size=after.st_size, mtime_ns=after.st_mtime_ns, sha256=actual)


def _inspect_image(path, directory, config, stop):
    from .production_images import inspect_image
    return inspect_image(path, directory, config, stop)


class ProductionManager:
    def __init__(self, app, error):
        self.app, self.error = app, error
        self.pool = None
        self.cloud_pool = None
        self.text_pool = None
        self.stops, self.tokens, self.context_seen = {}, {}, set()
        self.edit_reporters = {}
        self.pending_edit_states = {}
        self.resume_lock = threading.RLock()
        self.runners = {"narration": render_narration, "avatar": render_avatar,
                        "captions": generate_captions, "edit": render_edit, "cover": render_cover}

    def recover(self):
        self.root = (self.app.state.settings.data_dir / "production").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        if getattr(self.app.state, "title_cover", None):
            self.app.state.title_cover.initialize()
        if getattr(self.app.state, "production_studio", None):
            self.app.state.production_studio.stopping.clear()
        self.pool = TaskExecutor(thread_name_prefix="superip-production")
        self.cloud_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="superip-cloud-production")
        self.text_pool = TaskExecutor(thread_name_prefix="superip-production-text")
        with self.app.state.store.transaction() as db:
            for row in db.execute("SELECT value FROM production_jobs WHERE status IN ('queued','running')").fetchall():
                job = json.loads(row["value"])
                if job.get("execution") == "cloud":
                    job.update(status="queued", stage="等待恢复云端任务", error=None)
                    self.save(db, job)
                    continue
                job.update(status="interrupted", stage="任务中断", error={"code": "interrupted", "message": "服务已重启，请重新创建制作任务"})
                self.save(db, job)

    def shutdown(self):
        if getattr(self.app.state, "production_studio", None):
            self.app.state.production_studio.stopping.set()
        if getattr(self.app.state, "publish_preparation_covers", None):
            self.app.state.publish_preparation_covers.shutdown()
        if getattr(self.app.state, "publish_preparation", None):
            self.app.state.publish_preparation.shutdown()
        if getattr(self.app.state, "title_cover", None):
            self.app.state.title_cover.shutdown()
        with self.app.state.store.transaction() as db:
            for row in db.execute("SELECT value FROM production_jobs WHERE status IN ('queued','running')").fetchall():
                job = json.loads(row["value"])
                if job.get("execution") == "cloud":
                    job.update(status="queued", stage="云端任务继续，重新登录后恢复查询", error=None)
                    self.save(db, job)
                    continue
                job.update(status="interrupted", stage="任务中断", error={"code": "interrupted", "message": "服务已退出，制作任务已中断"})
                self.save(db, job)
        for stop in list(self.stops.values()):
            stop.set()
        for identifier in list(self.tokens):
            self.revoke(identifier)
        # Lifespan calls this in a worker thread. Wait until each runner has
        # reaped its process tree before the application closes shared state.
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)
        if self.cloud_pool:
            self.cloud_pool.shutdown(wait=True, cancel_futures=True)
        if self.text_pool:
            self.text_pool.shutdown(wait=True, cancel_futures=True)
        self.stops.clear()

    def resume_cloud(self, user):
        self.flush_edit_states(user)
        # Cover creation may submit while its outer Store transaction is held.
        # Never wait for that Store while holding resume_lock in the reverse
        # order. submit() still atomically reserves each individual job.
        rows = self.app.state.store.all("SELECT value FROM production_jobs WHERE user_id=? AND status='queued'", (user,))
        for row in rows:
            job = json.loads(row["value"])
            if job.get("execution") == "cloud":
                self.submit(user, job)

    def flush_edit_states(self, user):
        """Persist stopped local editors after contention, without running them."""
        from .editing_persistence import write_state, is_busy
        with self.resume_lock:
            for identifier, (owner, changes) in list(self.pending_edit_states.items()):
                if owner != user or identifier in self.stops:
                    continue
                try:
                    write_state(self.app.state.store, lambda db: self._change(db, identifier, changes), timeout=0)
                except sqlite3.OperationalError as exc:
                    if not is_busy(exc):
                        raise
                    raise self.error(503, "edit_database_busy", "本机任务记录暂时被占用，工程与成片已保留，进度暂未更新，请稍后重读") from exc
                self.pending_edit_states.pop(identifier, None)

    def save(self, db, job):
        job["updated_at"] = timestamp()
        from .task_timing import record_transition
        previous = db.execute("SELECT value FROM production_jobs WHERE id=?", (job["id"],)).fetchone()
        if previous:
            record_transition(job, json.loads(previous["value"]), job["updated_at"])
        db.execute("UPDATE production_jobs SET status=?,value=? WHERE id=?", (job["status"], encoded(job), job["id"]))

    def update(self, identifier, **changes):
        with self.app.state.store.transaction() as db:
            self._change(db, identifier, changes)

    def _change(self, db, identifier, changes):
        row = db.execute("SELECT value FROM production_jobs WHERE id=?", (identifier,)).fetchone()
        job = json.loads(row["value"]) if row else None
        if job and job["status"] in ACTIVE:
            job.update(changes)
            self.save(db, job)

    def edit_progress(self, user, identifier, stop):
        from .editing_persistence import EditProgress
        def diagnostic(event, **fields):
            from .diagnostics.context import owner_key
            self.app.state.support_diagnostics.record(event, component="editing", task_id=identifier,
                table="production_jobs", visibility="member", owner_key=owner_key(user), **fields)
        return EditProgress(self.app.state.store, lambda db, changes: self._change(db, identifier, changes),
                            stop=stop, diagnostic=diagnostic)

    def submit(self, user, job):
        with self.resume_lock:
            if job["id"] in self.stops:
                return
            self.stops[job["id"]] = threading.Event()
        try:
            pool = self.cloud_pool if job.get('execution') == 'cloud' else self.text_pool if job.get('kind') == 'metadata' else self.pool
            pool.submit(self.execute, user, job)
        except Exception:
            self.stops.pop(job["id"], None)
            self.update(job["id"], status="failed", error={"code": "start_failed", "message": "无法启动制作任务"})
            raise

    def revoke(self, identifier):
        token = self.tokens.pop(identifier, None)
        if token:
            self.app.state.local_agent_tokens.pop(token, None)
        self.context_seen.discard(identifier)

    def metadata(self, user, job, directory, stop, progress, *, task_table="production_jobs", api_prefix="/api/production"):
        if (task_table, api_prefix) not in {("production_jobs", "/api/production"), ("publish_preparation_jobs", "/api/publish-preparation"), ("publish_preparation_jobs", "/api/production")}:
            raise ValueError("Invalid internal metadata task source")
        from .production_metadata import render_metadata
        from .model_output import retain_output
        stamp = job.get("_session_stamp")
        if stamp != self.app.state.local_agent_session_stamp():
            raise MediaFailure("session_changed", "登录会话已变化，请重新生成发布文案")
        config = self.app.state.local_agent_config(user)
        executable = config.executable
        if job["_runner_inputs"].get("_save_only"):
            return render_metadata({**job["_runner_inputs"], "_job_id": job["id"]}, directory,
                {"provider": config.provider, "codebuddy_executable": executable, "model": config.model if config.provider == "codex" else job["_runner_inputs"].get("_agent_model") or "hy3"},
                stop, progress, read_result=lambda: None,
                is_valid=lambda: stamp == self.app.state.local_agent_session_stamp())
        installer = self.app.state.codebuddy_installer
        try:
            installer.reserve_agent(self.app.state.local_agent_busy, task_key(user, "production", job["id"]), config.provider)
        except (RuntimeError, ValueError) as exc:
            raise MediaFailure("codebuddy_unavailable", str(exc)) from exc
        try:
            env, mcp = {}, {}
            # Keep the existing scoped callback/recovery contract even when
            # this execution uses direct text instead of launching MCP.
            token = secrets.token_urlsafe(32)
            base = f"{api_prefix}/jobs/{job['id']}"
            self.app.state.local_agent_tokens[token] = {"stamp": stamp, "scope": {"user_id": user,
                "job_id": job["id"], "scene": "production_metadata", "allowed": [["GET", base + "/context"], ["POST", base + "/result"]]}}
            self.tokens[job["id"]] = token
            if 'text' not in job['_runner_inputs']:
                env = {"SUPERIP_AGENT_TOKEN": token, "SUPERIP_AGENT_SCENE": "production_metadata",
                       "SUPERIP_LOCAL_PORT": str(job["_port"])}
                if not getattr(sys, "frozen", False):
                    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
                bundle = WorkBuddySetup(self.app.state.settings.data_dir)
                mcp = {"mcpServers": {"superip": {"command": bundle.command, "args": bundle.args, "env": env}}}
            def read_result():
                row = self.app.state.store.one(f"SELECT value FROM {task_table} WHERE id=? AND user_id=?", (job["id"], user))
                return json.loads(row["value"]).get("agent_result") if row else None
            output = render_metadata({**job["_runner_inputs"], "_mcp_config": json.dumps(mcp),
                    "_agent_env": env, "_job_id": job["id"]}, directory,
                {**job["_config"], "provider": config.provider, "codebuddy_executable": executable,
                 "_text_runtime": getattr(self.app.state, 'text_prewarm', None),
                 "_text_runtime_scope": (user, stamp),
                 "_on_raw": lambda text: retain_output(self.app.state.store, task_table, user, job["id"], text),
                 "model": config.model if config.provider == "codex" else job["_runner_inputs"].get("_agent_model") or "hy3"}, stop, progress,
                read_result=read_result, is_valid=lambda: stamp == self.app.state.local_agent_session_stamp())
            if (directory / "metadata-generated.json").is_file():
                with self.app.state.store.transaction() as db:
                    row = db.execute(f"SELECT value FROM {task_table} WHERE id=? AND user_id=?", (job["id"], user)).fetchone()
                    current = json.loads(row["value"]) if row else None
                    if current and current["status"] in ACTIVE:
                        current["_generated_text_ready"] = True
                        db.execute(f"UPDATE {task_table} SET value=? WHERE id=? AND user_id=?", (encoded(current), job["id"], user))
            return output
        finally:
            self.revoke(job["id"])
            installer.release_agent(self.app.state.local_agent_busy, task_key(user, "production", job["id"]))

    def render_template(self, user, job, directory, stop, progress):
        from .editing_methods import render_method
        def source_current():
            with self.app.state.store.transaction() as db:
                current = _read(db, "production_jobs", job["id"], user, self.error)
                from .edit_recovery import original_resume_active
                return current["status"] in ACTIVE and (original_resume_active(db, user, current)
                    or not _stale(db, user, current, self.error))
        job = {**job, "_long_source_current": source_current}
        reporter = self.edit_reporters.get(job["id"]) or self.edit_progress(user, job["id"], stop)
        def update(identifier, **changes):
            if identifier != job["id"]:
                raise ValueError("Editing progress belongs to another task")
            reporter.update(**changes)
        output = render_method(self.app, user, job, directory, stop, progress, update=update)
        reporter.flush(force=True)
        return output

    def ai_cover(self, user, job, directory, stop, progress):
        from .production_ai_cover import render_ai_cover
        agent = self.app.state.local_agent_config(user)
        if agent.provider != "codebuddy":
            raise MediaFailure("image_tool_required", "当前渠道暂不支持 AI 封面，请使用本地封面或切换到 CodeBuddy。")
        installer = self.app.state.codebuddy_installer
        try:
            installer.reserve_agent(self.app.state.local_agent_busy, task_key(user, "production", job["id"]), agent.provider)
        except (RuntimeError, ValueError) as exc:
            raise MediaFailure("codebuddy_unavailable", str(exc)) from exc
        try:
            return render_ai_cover(job["_runner_inputs"], directory,
                {**job["_config"], "codebuddy_executable": agent.executable if agent.provider == "codebuddy" else "",
                 "model": agent.model if agent.provider == "codebuddy" else "hy3"}, stop, progress,
                is_valid=lambda: job["_session_stamp"] == self.app.state.local_agent_session_stamp())
        finally:
            installer.release_agent(self.app.state.local_agent_busy, task_key(user, "production", job["id"]))

    @policy_job_scope(2)
    def execute(self, user, job):
        identifier, stop = job["id"], self.stops[job["id"]]
        directory = self.root / identifier
        cloud_execution = job.get("execution") == "cloud"
        local_edit = job.get("kind") == "edit" and not cloud_execution
        reporter = self.edit_progress(user, identifier, stop) if local_edit else None
        if reporter:
            self.edit_reporters[identifier] = reporter
        def update_state(**changes):
            if local_edit:
                from .editing_persistence import write_state, is_busy
                try:
                    return write_state(self.app.state.store, lambda db: self._change(db, identifier, changes))
                except sqlite3.OperationalError as exc:
                    if not is_busy(exc) or changes.get("status") not in {"failed", "cancelled", "interrupted"}:
                        raise
                    # Failure evidence is already saved in the task directory.
                    # Read requests retry only this terminal record; restart's
                    # existing recovery also marks any remaining job interrupted.
                    with self.resume_lock:
                        self.pending_edit_states[identifier] = (user, deepcopy(changes))
                    reporter._record("edit_state_deferred", code=f"SQLITE_{exc.sqlite_errorcode}", severity="error")
                    return
            return self.update(identifier, **changes)
        try:
            from .editing_retirement import retired_job, require_supported
            if retired_job(job): require_supported(engine='talkcraft')
            _cancel(stop)
            with self.app.state.store.transaction() as db:
                current = _read(db, "production_jobs", identifier, user, self.error)
                if current["status"] != "queued":
                    return
                from .edit_recovery import original_resume_active
                if not cloud_execution and not original_resume_active(db, user, current) and _stale(db, user, current, self.error):
                    raise MediaFailure("stale_input", "稿件或使用的生成结果已变化，请重新创建任务")
            update_state(status="running", stage="准备制作", progress=1)
            directory.mkdir(parents=True, exist_ok=cloud_execution or bool(job["_runner_inputs"].get("_save_only")) or bool(job.get("_edit_episode_started_at")))
            def progress(message, percent):
                changes = {"stage": message, "progress": min(99, max(0, int(percent)))}
                if reporter:
                    reporter.update(**changes)
                else:
                    self.update(identifier, **changes)
            if not cloud_execution:
                _freeze_snapshot(job["_runner_inputs"], stop)
                job["_config"] = {**job["_config"], "_speech_production_job": identifier}
            if not cloud_execution and job["kind"] in ("narration", "avatar"):
                from .media_resources import media_execution_slot
                gate = media_execution_slot(stop, on_wait=lambda: progress("等待本机制作资源", 1))
            else:
                gate = nullcontext()
            with gate:
                _cancel(stop)
                output = (self.app.state.cloud_workbench.render_production(user, job, directory, stop, progress) if cloud_execution
                    else self.metadata(user, job, directory, stop, progress) if job["kind"] == "metadata"
                    else self.ai_cover(user, job, directory, stop, progress)
                        if job["kind"] == "cover" and job["_runner_inputs"].get("engine") == "codebuddy"
                    else self.render_template(user, job, directory, stop, progress)
                        if job["kind"] == "edit" and job["_runner_inputs"].get("engine") in {"talkcraft", "adu", "kinetic"}
                    else render_audio_source(job["_runner_inputs"], directory, job["_config"], stop, progress)
                        if job["kind"] == "narration" and job["_runner_inputs"].get("source_audio")
                    else self.runners[job["kind"]](job["_runner_inputs"], directory, job["_config"], stop, progress))
            _cancel(stop)
            if job["kind"] == "metadata":
                if job["_runner_inputs"].get("_text_policy") == TEXT_POLICY:
                    output = simplify_publication(output)
                metadata_fields = Metadata.model_validate({key: output[key] for key in Metadata.model_fields}).model_dump()
                from .publishing_rules import channel_output
                from .manual_platform_copy import generated_titles
                titles = generated_titles(output) if job["_runner_inputs"].get("_manual_title_prompt") else {}
                output = {**metadata_fields, **channel_output(output, job["_runner_inputs"]), **({"execution": output["execution"]} if "execution" in output else {}),
                          **({"manual_titles": titles} if titles else {}),
                          **({"warnings": output["warnings"]} if output.get("warnings") else {})}
                target = None
            else:
                target = Path(output.get("path", "")).resolve()
                if not target.is_file() or not target.is_relative_to(directory.resolve()):
                    raise MediaFailure("invalid_output", "生成结果无法读取，请重新生成")
                digest = _sha256(target, stop)
                if output.get("sha256") and output["sha256"] != digest:
                    raise MediaFailure("invalid_output", "生成文件已变化，请重新生成")
                output["sha256"] = digest
                if job["kind"] in ("narration", "avatar", "edit"):
                    info = _probe(target, job["_config"], directory, _media_environment(job["_config"]), stop)
                    if not info["has_audio"] or (job["kind"] != "narration" and not info["has_video"]):
                        raise MediaFailure("invalid_output", "生成文件无法播放，请重新生成")
                    output.update(info)
            media_value = None
            if job["kind"] == "edit":
                archive = self.app.state.media.root / identifier
                if archive.is_symlink() or not archive.resolve().is_relative_to(self.app.state.media.root.resolve()):
                    raise MediaFailure("edit_archive_changed", "视频保存位置已变化，请重新选择工作目录")
                archive.mkdir(parents=True, exist_ok=bool(job.get("_edit_episode_started_at")))
                final = archive / "final.mp4"
                if final.exists():
                    digest = _sha256(final, stop)
                    if final.is_symlink() or digest != output["sha256"]:
                        raise MediaFailure("edit_archive_changed", "已保存的视频校验未通过，请保留工程并重新剪辑")
                    copied = final
                else:
                    copied, digest = _copy_asset({"path": str(target), "sha256": output["sha256"]}, archive, "final", stop)
                if copied != final:
                    raise MediaFailure("invalid_output", "编辑输出必须为 MP4")
                _decode(final, job["_config"], directory, _media_environment(job["_config"]), stop, video=True)
                media_value = {"id": identifier, "request_id": "production:" + identifier, "creation_id": job["creation_id"],
                    "revision": job["revision"], "script": job["_runner_inputs"]["text"], "title": job["_runner_inputs"]["source_title"],
                    "status": "succeeded", "progress": 100, "stage": "已完成", "error": None,
                    "avatar": None, "voice": None, "origin": "production_edit", "source_skill": output.get("engine") if output.get("engine") in {"video-talkcraft", "adu-motion-video", "motiongit-kinetic", "motiongit-harness"} else "existing-ffmpeg",
                    "output_path": str(final), "output_metadata": _redact(output),
                    "created_at": timestamp(), "updated_at": timestamp()}
                output["media_job_id"] = identifier
            _cancel(stop)
            def finish(db):
                current = _read(db, "production_jobs", identifier, user, self.error)
                if current["status"] not in ACTIVE:
                    return
                _cancel(stop)
                # Session state shares the Store RLock. Recheck at commit,
                # after the metadata runner has reaped its CLI children.
                if job.get("_session_stamp") and job["_session_stamp"] != self.app.state.local_agent_session_stamp():
                    raise MediaFailure("session_changed", "登录状态已变化，无法确认本次生成是否完成，请重新登录后查看任务")
                if reporter:
                    current.update(deepcopy(reporter.pending))
                current.update(status="succeeded", stage="已完成", progress=100, error=None,
                               output=_redact(output), _output_path=str(target) if target else None)
                self.save(db, current)
                if media_value:
                    old = db.execute("SELECT value FROM media_jobs WHERE id=? AND user_id=?", (identifier, user)).fetchone()
                    if old:
                        saved = json.loads(old["value"])
                        if saved.get("origin") != "production_edit" or saved.get("output_metadata", {}).get("sha256") != output["sha256"]:
                            raise MediaFailure("edit_archive_changed", "已保存的视频记录不一致，请保留工程并重新剪辑")
                    else:
                        media_record = deepcopy(media_value)
                        assign_number(db, "media_jobs", user, media_record)
                        db.execute("INSERT INTO media_jobs VALUES(?,?,?,?,?,?)", (identifier, user, media_record["request_id"],
                                   encoded({"production_job_id": identifier}), "succeeded", encoded(media_record)))
                workspace = _workspace(db, user, job["project_id"])
                if not current.get("_workflow_detached") and not _stale(db, user, current, self.error):
                    selection_matches = (workspace["selected"] == job["_selection_guard"]
                                         if "_selection_guard" in job else
                                         workspace["selected"].get(job["kind"]) == job["_selected_snapshot"].get(job["kind"]))
                    if (selection_matches and job["_runner_inputs"].get("auto_select", True)
                            and job["_runner_inputs"].get("auto_apply", True)
                            and not (job["kind"] == "edit" and job["_runner_inputs"].get("effect_id"))):
                        _select(db, user, workspace, current)
                    cover_metadata = (job["kind"] == "cover" and job["_runner_inputs"].get("generate_metadata")
                                      and job["_runner_inputs"].get("engine") == "codebuddy")
                    if ((job["kind"] == "metadata" and job["_runner_inputs"].get("auto_apply", True) or cover_metadata)
                            and workspace["metadata_version"] == job["_metadata_version"]):
                        workspace["metadata"] = metadata_fields if job["kind"] == "metadata" else Metadata.model_validate(output["publish_metadata"]).model_dump()
                        workspace["metadata_version"] += 1
                        workspace["metadata_source"] = {"creation_id": job["creation_id"], "revision": job["revision"]}
                        from .manual_platform_copy import adopt_titles
                        adopt_titles(workspace, {"id": job["creation_id"], "revision": job["revision"]},
                                     job.get("source_job_id"), job["id"], output)
                        if job["kind"] == "metadata" and output.get("channel_metadata"):
                            from .publishing_rules import apply_generated
                            apply_generated(db, user, job["project_id"], {"id": job["creation_id"], "revision": job["revision"]}, output)
                    if not (job["kind"] == "edit" and job["_runner_inputs"].get("effect_id")):
                        _save_workspace(db, user, workspace)
                return True
            if local_edit:
                from .editing_persistence import write_state
                if write_state(self.app.state.store, finish, stop=stop):
                    reporter.committed()
            else:
                with self.app.state.store.transaction() as db:
                    finish(db)
        except MediaFailure as exc:
            if job.get("kind") == "edit" or cloud_execution:
                from .edit_task_support import record_task_failure
                record_task_failure(directory, exc)
            if cloud_execution and exc.code in {"cloud_pending", "interrupted", "cancelled"}:
                self.update(identifier, status="queued", stage="云端任务继续，等待恢复查询", error=None)
                return
            if cloud_execution and exc.code == "reconciliation_required":
                self.update(identifier, status="reconciliation_required", stage="任务待管理员核对", error={"code": exc.code, "message": exc.message})
                return
            if cloud_execution and job["kind"] == "narration" and exc.code == "cloud_generation_failed":
                self.update(identifier, status="failed", stage="配音未能完成", billing_status="released",
                            error={"code": exc.code, "message": "配音未能完成，积分已退回，请重新生成"})
                return
            status = "cancelled" if exc.code == "cancelled" else "interrupted" if exc.code == "interrupted" else "failed"
            update_state(status=status, stage="已取消" if status == "cancelled" else "制作失败",
                        error={"code": exc.code, "message": exc.message})
        except Exception as exc:
            if job.get("kind") == "edit" or cloud_execution:
                from .edit_task_support import record_task_failure
                record_task_failure(directory, exc)
            if cloud_execution and isinstance(exc, sqlite3.Error) and (job.get("cloud_job_id") or job.get("remote_job_id")):
                from .cloud_media import is_database_busy
                busy = is_database_busy(exc)
                try:
                    from .diagnostics.context import owner_key
                    code = getattr(exc, "sqlite_errorcode", None)
                    self.app.state.support_diagnostics.record("cloud_tracking_error", component="cloud",
                        task_id=identifier, visibility="member", owner_key=owner_key(user),
                        error_type=type(exc).__name__, code=f"SQLITE_{code}" if type(code) is int else "SQLITE_UNKNOWN")
                except Exception:
                    pass
                self.update(identifier, status="reconciliation_required", stage="云端任务保留，等待恢复结果",
                    error={"code": "cloud_tracking_busy" if busy else "cloud_local_state_failed",
                           "message": "本机暂时无法保存任务进度，云端任务保留，请稍后恢复原任务"
                                      if busy else "本机任务记录暂时无法读取，云端任务保留，请联系管理员并提供任务编号"})
                return
            from .editing_persistence import is_busy
            edit_busy = local_edit and is_busy(exc)
            from .local_text_runner import LocalTextError, LocalTextTimeout
            text_failure = isinstance(exc, (LocalTextError, LocalTextTimeout))
            update_state(status="failed", stage="任务记录待恢复" if edit_busy else "制作失败",
                error={"code": "edit_database_busy" if edit_busy else exc.category if text_failure else "production_failed",
                       "message": "本机数据库暂时被占用，已有工程与成片已保留，请稍后继续原剪辑任务"
                                  if edit_busy else str(exc) if text_failure else f"制作未完成（{type(exc).__name__}），请检查任务日志或运行设置"})
        finally:
            if self.edit_reporters.get(identifier) is reporter:
                self.edit_reporters.pop(identifier, None)
            if self.stops.get(identifier) is stop:
                self.stops.pop(identifier, None)


def create_production_router(app, authenticated, error):
    router = APIRouter(prefix="/api/production")
    manager = ProductionManager(app, error)
    app.state.production = manager
    from .production_external_edit import ExternalEditRefresh
    external_edits = ExternalEditRefresh(app, error)
    from .production_openfilm import ProductionStudio
    app.state.production_studio = ProductionStudio(app, authenticated, error)
    studio = app.state.production_studio.studio

    def user(auth):
        return str(auth["user"]["id"])

    def foreground(request):
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户在工作台或 CLI 中操作制作任务")

    from .edit_openfilm import register_studio_routes
    register_studio_routes(router, "/jobs/{identifier}/studio", studio, authenticated, foreground, error)

    def capabilities(config, uid):
        from .editing_methods import capability as editing_capability
        narration, digital = audio_capabilities(config), avatar_capabilities(config)
        narration.update(available=narration["configured"], emotions=["neutral", "normal", "happy", "angry", "sad"]
                         if narration["emotion"]["supported"] else ["neutral"])
        digital["available"] = digital["configured"]
        agent = app.state.local_agent_config(uid)
        try:
            cli_command(agent.provider, agent.executable)
            metadata_available = True
        except ValueError:
            metadata_available = False
        return {"narration": narration, "avatar": digital,
            "captions": {"available": runtime_available(config), "engine": 'volcengine_cloud'},
            "edit": {"available": shutil.which(config.get("ffmpeg") or "ffmpeg") is not None, **EDIT_CAPABILITIES,
                     "agent": editing_capability(app, uid)},
            "cover": {"available": shutil.which(config.get("ffmpeg") or "ffmpeg") is not None, **COVER_CAPABILITIES,
                      "ai_available": agent.provider=="codebuddy" and metadata_available and shutil.which(config.get("ffmpeg") or "ffmpeg") is not None},
            "metadata": {"available": metadata_available, "engine": agent.provider,
                         "model": agent.model or ("hy3" if agent.provider == "codebuddy" else "")}}

    def public_asset(value, extra=False):
        from .production_asset_catalog import public_asset as project_asset
        return project_asset(value, extra)

    @router.get("/context")
    def context(project_id: str, auth=Depends(authenticated)):
        uid = user(auth)
        manager.resume_cloud(uid)
        config = load_config(app.state.store, uid)
        with app.state.store.transaction() as db:
            creation = _current(db, uid, project_id, error)
            from .article_short import article_context
            article = article_context(db, uid, creation["id"]) if creation else None
            jobs = [_public(db, uid, json.loads(row["value"]), error) for row in db.execute(
                "SELECT value FROM production_jobs WHERE user_id=? AND project_id=? ORDER BY rowid DESC LIMIT 200", (uid, project_id))]
            unresolved = []
            for row in db.execute("SELECT value FROM production_jobs WHERE user_id=? AND project_id=? "
                                  "AND status IN ('failed','reconciliation_required') ORDER BY rowid", (uid, project_id)):
                old = json.loads(row["value"])
                if production_recovery_required(db, uid, old):
                    unresolved.append(_public(db, uid, old, error))
                    if len(unresolved) >= 100:
                        break
            from .production_asset_catalog import list_assets
            assets = list_assets(db, uid)
            workspace = _workspace(db, uid, project_id)
            workspace = {**workspace, "metadata": _current_metadata(workspace, creation)}
            if creation and creation["approved"] and getattr(app.state, "title_cover", None):
                managed = app.state.title_cover.view(db, uid, project_id)
                if managed["channels"]:
                    workspace["title_cover"] = {key: managed[key] for key in ("ready", "source_job_id", "channels", "version")}
        return {"project_id": project_id, "creation": creation, "workspace": workspace, "jobs": jobs,
                "assets": assets, "capabilities": capabilities(config, uid), "unresolved_cloud_jobs": unresolved,
                **({"article_short": article} if article else {})}

    @router.get("/jobs")
    def listing(project_id: str | None = None, auth=Depends(authenticated)):
        uid = user(auth)
        manager.resume_cloud(uid)
        with app.state.store.transaction() as db:
            if project_id:
                _project(db, uid, project_id, error)
            rows = db.execute("SELECT value FROM production_jobs WHERE user_id=?" + (" AND project_id=?" if project_id else "")
                              + " ORDER BY rowid DESC LIMIT 200", (uid, project_id) if project_id else (uid,)).fetchall()
            return {"items": [_public(db, uid, json.loads(row["value"]), error) for row in rows]}

    @router.get("/jobs/{identifier}")
    def retrieve(identifier: str, auth=Depends(authenticated)):
        uid = user(auth)
        manager.resume_cloud(uid)
        with app.state.store.transaction() as db:
            return {"job": _public(db, uid, _read(db, "production_jobs", identifier, uid, error), error)}

    @router.post("/jobs")
    def create(body: JobCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        from .task_speech_fees import mcp_task_start
        return create_owned(user(auth), body, port=request.url.port or 33720, authorize_start=mcp_task_start(request))

    def create_owned(uid, body, *, port=33720, expected_creation=None, expected_assets=None,
                     expected_selected=None, expected_session=None, edit_batch_id=None, workflow_control=None,
                     authorize_start=False):
        """One submission service for HTTP and authenticated, persisted production runs."""
        body = body if isinstance(body, JobCreate) else JobCreate.model_validate(body)
        payload = encoded(body.model_dump(exclude={"request_id"}))

        def check_creation(current):
            if expected_creation is not None and any(current.get(key) != expected_creation.get(key)
                                                    for key in ("id", "version", "revision", "source_hash")):
                raise error(409, "input_changed", "已确认稿件已变化，自动制作已停止，请核对后重新开始")

        def check_assets(inputs):
            if expected_assets is None:
                return
            frozen = {asset["id"]: asset for asset in expected_assets}
            for asset in _walk_assets(inputs):
                if not asset.get("_table"):
                    continue
                expected = frozen.get(asset["id"])
                if expected is None or any(asset.get(key) != expected.get(key)
                                           for key in ("version", "path", "size", "mtime_ns", "sha256")):
                    raise error(409, "asset_changed", "预设素材已变化，请核对预设后重新开始")

        def check_session():
            if expected_session is not None and expected_session != app.state.local_agent_session_stamp():
                raise error(409, "session_changed", "登录会话已变化，自动制作已暂停")
        try:
            options = OPTION_MODELS[body.kind].model_validate(body.options).model_dump()
        except ValidationError:
            raise error(400, "invalid_options", "制作选项无效，请检查当前步骤的参数") from None
        # A retry keeps its original execution even if settings have since changed.
        with app.state.store.transaction() as db:
            old = db.execute("SELECT payload,value FROM production_jobs WHERE user_id=? AND request_id=?", (uid, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "该请求编号已用于不同制作输入")
                return {"job": _public(db, uid, json.loads(old["value"]), error)}
        if body.kind == 'edit':
            if options.get("required_article_images") and options.get("engine") != "kinetic":
                from .article_short import UNSUPPORTED
                raise error(409, "article_pictures_unsupported", UNSUPPORTED)
            if not options.get("required_article_images"):
                options.pop("required_article_images", None)
            from .editing_retirement import require_supported
            try: require_supported(options.get('effect_id'), options.get('engine'))
            except MediaFailure as exc: raise error(410, exc.code, exc.message) from None
        config = load_config(app.state.store, uid)
        template_execution = body.kind == "edit" and options.get("engine") in {"talkcraft", "adu", "kinetic"}
        effect = None
        if template_execution:
            from .editing_methods import DEFAULT_INSTRUCTION
            from .editing_methods import method_capability
            readiness = method_capability(app, uid, options.get("effect_id") or "")
            if not readiness["available"]:
                raise error(409, "talkcraft_unavailable", readiness["message"])
            options["instruction"] = options["instruction"].strip() or DEFAULT_INSTRUCTION
            if options.get("reference_edit_job_id") or options.get("target_time_range"):
                raise error(409, "edit_project_unavailable", "请选择当前模板新建剪辑，已有成片会保留。")
            if options.get("effect_id"):
                from .editing_methods import resolve_harness_effect
                try:
                    effect = resolve_harness_effect(options["effect_id"], options.get("effect_revision"), app.state.settings.data_dir)
                except MediaFailure as exc:
                    raise error(409, exc.code, exc.message) from exc
                if effect.get("remote_template") and options.get("presenter_mode", "presenter") not in effect["modes"]:
                    raise error(409, "template_input_mismatch", "所选模板与人物模式不一致，请重新选择。")
                options["effect_revision"] = effect["revision"]
        if edit_batch_id and (body.kind != "edit" or not options.get("effect_id")):
            raise error(400, "invalid_edit_batch", "请选择批次中的剪辑效果")
        if body.kind in {"narration", "avatar"}:
            options["execution"] = options.get("execution") or ("cloud" if body.kind == "narration" and not options.get("source_audio_asset_id") else config["execution"])
        if body.kind == "narration" and not options.get("source_audio_asset_id") and options["execution"] != "cloud":
            raise error(410, "local_speech_retired", "本机配音已停止支持；历史音频仍可使用。请新建云端配音并确认费用。")
        cloud_execution = body.kind in {"narration", "avatar"} and options.get("execution") == "cloud"
        if cloud_execution:
            if not options.get("quote_id") or options.get("accepted_points") is None:
                raise error(400, "quote_required", "请先确认云端生成的积分报价")
            if body.kind == "avatar" and len(options["shots"]) != 1:
                raise error(400, "unsupported_options", "当前云端数字人只支持单形象")
        profile = None
        if body.kind == "narration" and not options.get("source_audio_asset_id"):
            # Catalog requests can wait on the network. Resolve them before
            # taking the shared Store lock, then recheck the project below.
            try:
                profile = app.state.cloud_workbench.resolve_speech_model(uid, options.get("model_code"))
            except CloudMediaError as exc:
                raise error(exc.status, exc.code, exc.message) from None
        with app.state.store.transaction() as db:
            old = db.execute("SELECT payload,value FROM production_jobs WHERE user_id=? AND request_id=?", (uid, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "该请求编号已用于不同制作输入")
                return {"job": _public(db, uid, json.loads(old["value"]), error)}
            creation = _current(db, uid, body.project_id, error, require=True)
            check_creation(creation)
            check_session()
            workspace = _workspace(db, uid, body.project_id)
            batch_parent = None
            if edit_batch_id:
                batch_parent = _read(db, "production_edit_batches", edit_batch_id, uid, error)
                if (batch_parent.get("project_id") != body.project_id
                        or batch_parent.get("source_job_id") != body.source_job_id
                        or options.get("effect_id") not in batch_parent.get("effect_ids", [])
                        or not any(child.get("effect_id") == options["effect_id"] and child.get("request_id") == body.request_id
                                   for child in batch_parent.get("children", []))):
                    raise error(409, "edit_batch_mismatch", "本次剪辑与所选视频不一致，请重新查看任务")
                if batch_parent.get("cancel_requested") or batch_parent.get("_submission_status") == "cancelled":
                    raise error(409, "edit_batch_cancelled", "这批视频已停止生成")
            if expected_selected is not None and workspace["selected"] != expected_selected:
                raise error(409, "input_changed", "制作选择已变化，自动制作已停止")
            inputs = {"text": creation["body"], "source_title": creation["title"]}
            if body.kind == "narration" and not options.get("source_audio_asset_id"):
                try:
                    if not cloud_execution and options.get("model_code") not in {None, "provider-default"}:
                        raise MediaFailure("unsupported_model", "当前声音模型需要使用云端生成")
                    validate_speech_controls(profile, text=creation["body"], **{key: value for key, value in speech_values(options).items() if key != "model_code"})
                except MediaFailure as exc:
                    raise error(400, exc.code, exc.message) from None
            source = None
            if body.kind != "narration":
                source = _read(db, "production_jobs", body.source_job_id, uid, error)
                allowed = {"avatar": {"narration"}, "captions": {"avatar", "edit"}, "edit": {"narration"} if options.get("presenter_mode") == "narration" else {"avatar"},
                           "cover": {"edit"}, "metadata": {"edit"}}[body.kind]
                if (source["project_id"] != body.project_id or source["kind"] not in allowed or source["status"] != "succeeded"
                        or _stale(db, uid, source, error) or workspace["selected"].get(source["kind"]) != source["id"]):
                    raise error(409, "source_not_current", "请选择使用当前稿件生成的可用配音或视频")
                inputs["audio" if body.kind == "avatar" else "video"] = {
                    **source["output"], "path": source["_output_path"], "id": source["id"]}
            elif body.source_job_id is not None:
                raise error(400, "invalid_source", "配音步骤不接受上游媒体任务")
            if body.kind == "narration" and options.get("source_audio_asset_id"):
                if creation["id"] != options["audio_source_creation_id"] or creation["revision"] != options["audio_source_revision"]:
                    raise error(409, "source_not_current", "当前稿件已变化，请重新核对要使用的配音")
                audio_asset = _asset(db, uid, options["source_audio_asset_id"], {"reference_audio"}, error)
                if audio_asset.get("version") != options["source_audio_version"]:
                    raise error(409, "asset_changed", "所选配音已变化，请重新试听后选择")
                inputs.update(source_audio=audio_asset,
                              auto_select=True, audio_source_confirmed=True)
            elif body.kind == "narration":
                controls = speech_values(options)
                inputs.update(**controls, voice=_asset(db, uid, options["voice_id"], {"voice"}, error))
                if options.get("emotion_audio_asset_id"):
                    inputs["emotion_audio"] = _asset(db, uid, options["emotion_audio_asset_id"], {"voice", "reference_audio"}, error)
            elif body.kind == "avatar":
                if not cloud_execution:
                    inputs["_generation_attempts"] = 3
                total = source["output"]["duration"]
                unset = sum(shot["duration"] is None for shot in options["shots"])
                remaining = total - sum(shot["duration"] or 0 for shot in options["shots"])
                inputs["shots"] = [{"avatar": _asset(db, uid, shot["avatar_id"], {"avatar", "avatar_image"} if cloud_execution else {"avatar"}, error),
                    "duration": shot["duration"] if shot["duration"] is not None else remaining / unset}
                    for shot in options["shots"]]
                if any(shot["duration"] < .25 for shot in inputs["shots"]) or abs(sum(s["duration"] for s in inputs["shots"]) - total) > .05:
                    raise error(400, "invalid_timeline", "镜头时长必须覆盖完整音频且每镜头至少 0.25 秒")
            elif body.kind == "edit":
                if effect and effect.get("remote_template"):
                    inputs["template_metadata"] = {k: effect[k] for k in ("id", "revision", "name", "profile")}
                    if effect["profile"] in {'motiongit-content-v1', 'motiongit-content-v2'}:
                        from .motiongit_template_inputs import snapshot
                        inputs['template_inputs']=deepcopy(batch_parent['_template_inputs'].get(effect['id'],[])) if batch_parent and '_template_inputs' in batch_parent else snapshot(app.state.settings.data_dir,uid,effect)
                        from .edit_harness import require_duration
                        try:
                            require_duration(effect, source["output"].get("duration", 0))
                        except MediaFailure as exc:
                            raise error(409, exc.code, exc.message) from None
                        if options.get("remove_silence") or options.get("bgm_asset_id") or options.get("voice_volume", 1) != 1:
                            raise error(409, "template_options_unsupported", "此模板按原声与模板音效制作，请先关闭额外配乐、气口处理和音量调整。")
                    if options.get("presenter_mode") == "narration":
                        limit = min(effect.get("limits", {}).get("max_seconds", 600), 600)
                        if source["output"].get("duration", 0) > limit:
                            raise error(409, "template_duration_unsupported", f"此模板当前支持{limit}秒以内的配音，请更换模板；原配音会保留。")
                if options.get("presenter_mode") == "narration":
                    from .edit_template_library import library
                    template = library(app.state.settings.data_dir).resolve(options.get("effect_id"), options.get("effect_revision"))
                    if "narration" not in template["modes"]:
                        raise error(409, "template_person_required", "此模板需要人物，请选择其他模板。")
                inputs.update({key: value for key, value in options.items() if key != "bgm_asset_id"})
                if edit_batch_id:
                    inputs["edit_batch_id"] = edit_batch_id
                if template_execution:
                    if source["output"].get("duration", 0) > MAX_SOURCE_SECONDS:
                        raise error(400, "video_too_long", "自动剪辑当前支持三十分钟以内的口播视频")
                    rows = [] if options.get("materials") is not None else db.execute("SELECT value FROM production_assets WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (uid,)).fetchall()
                    candidates = [json.loads(row["value"]) for row in rows]
                    inputs["music_candidates"] = [_asset(db, uid, a["id"], {"bgm"}, error) for a in candidates if a.get("kind") == "bgm"][:20]
                    for candidate in inputs['music_candidates']:
                        candidate['_path']=candidate.pop('path')
                    visuals = [a for a in candidates if a.get("kind") in {"image", "reference_video"}][:12]
                    inputs["visual_candidates"] = []
                    for asset in visuals:
                        value = _asset(db, uid, asset["id"], {"image", "reference_video"}, error)
                        value = {**value, "_path": value["path"]}
                        del value["path"]
                        inputs["visual_candidates"].append(value)
                    if options.get("materials") is not None:
                        try:
                            inputs["visual_candidates"] = deepcopy(batch_parent["_material_candidates"]) if batch_parent and "_material_candidates" in batch_parent else freeze_materials(app, db, uid, options["materials"], creation["body"] + " " + options.get("instruction", ""))
                        except MediaFailure as exc:
                            raise error(409, exc.code, exc.message) from None
                    from .article_short import LONG_AFTER_SECONDS, freeze_article
                    try:
                        article = ((batch_parent.get('_article_source'), batch_parent["_material_candidates"])
                                   if batch_parent and batch_parent.get('_article_source') else
                                   freeze_article(app, db, uid, creation, [effect or {}], options.get("materials"),
                                                  options.get("required_article_images", [])))
                    except MediaFailure as exc:
                        raise error(409, exc.code, exc.message) from None
                    if article:
                        inputs["article_source"], inputs["visual_candidates"] = deepcopy(article)
                        if options.get("presenter_mode") == "narration" and source["output"]["duration"] > LONG_AFTER_SECONDS:
                            inputs["article_long"] = True
                    from .creator import build_context
                    studio_context = build_context(db, uid, error, "writing")
                    inputs["studio_context"] = _redact({key: studio_context[key] for key in ("profile", "plan", "warnings")})
                for row in inputs["captions"]:
                    asset_id = row.pop("overlay_asset_id", None)
                    if asset_id:
                        row["overlay"] = _asset(db, uid, asset_id, {"image", "reference_video"}, error)
                        if row["overlay"]["kind"] == "reference_video":
                            row["overlay"]["kind"] = "video"
                if options["bgm_asset_id"]:
                    inputs["bgm"] = _asset(db, uid, options["bgm_asset_id"], {"bgm"}, error)
                try:
                    inputs["captions"] = validate_segments(inputs["captions"], source["output"]["duration"])
                except MediaFailure as exc:
                    raise error(400, exc.code, exc.message) from exc
                if options.get("engine") == "adu":
                    from .editing_preflight import require_edit_transcription
                    try:
                        require_edit_transcription(config, reuse=bool(inputs.get("studio_previous_job")))
                    except MediaFailure as exc:
                        raise error(409, exc.code, exc.message) from None
            elif body.kind == "cover":
                inputs["_generation_attempts"] = 3
                inputs.update({key: value for key, value in options.items() if key != "background_asset_id"})
                if options["person_mode"] == "selected":
                    if not options["person_asset_id"]:
                        raise error(400, "missing_person", "请选择人物照片")
                    person_kinds = {"image", "avatar_image"}
                    if workflow_control is not None and expected_assets is not None:
                        person_kinds.add("avatar")
                    inputs["person_reference"] = _asset(db, uid, options["person_asset_id"], person_kinds, error)
                if options["engine"] == "codebuddy" and not options["generate_metadata"] and _metadata_stale(workspace, creation):
                    raise error(409, "metadata_stale", "标题文案来自其他稿件，请先根据当前正文生成标题文案，再生成封面")
                inputs["metadata"] = _current_metadata(workspace, creation)
                if options["cover_text"] is not None:
                    inputs["metadata"] = {**inputs["metadata"], "cover_lines": [options["cover_text"]]}
                if options["engine"] == "codebuddy" and options["generate_metadata"]:
                    inputs["prompt_template_snapshot"] = resolve_template(db, uid, options["prompt_template_id"], options["prompt_template_version"], error, category="title")
                if options["reference_cover_job_id"]:
                    reference = _read(db, "production_jobs", options["reference_cover_job_id"], uid, error)
                    if (reference["kind"] != "cover" or reference["status"] != "succeeded"
                            or reference["project_id"] != body.project_id or reference["source_job_id"] != body.source_job_id
                            or _stale(db, uid, reference, error, check_cover_metadata=False)):
                        raise error(409, "invalid_cover_reference", "参考封面不属于当前稿件与成片，请重新选择")
                    inputs["reference_cover"] = {"path": reference["_output_path"], "sha256": reference["output"]["sha256"]}
                if options["background_asset_id"]:
                    inputs["background"] = _asset(db, uid, options["background_asset_id"], {"image"}, error)
                # Freeze the new behavior on new jobs. Replaying existing jobs
                # keeps their original runner inputs and policy snapshot.
                from .cover_composition import VERSION, composition
                new_cover = (not options.get('channel_slots') or options['channel_slots'] == ['general:final']
                             or any(layout.get('composition_version') == VERSION for layout in options.get('cover_layouts', [])))
                if new_cover:
                    inputs['_cover_asset_fit'] = 'same-ratio-v1'
                    if options['engine'] == 'codebuddy':
                        inputs['_cover_composition'] = composition({**inputs, '_text_policy': TEXT_POLICY})
                from .final_video_frames import require_final_frame
                require_final_frame(inputs, body.source_job_id, error)
            elif body.kind == "metadata":
                inputs = {"text": creation["body"], "title": creation["title"], "source_title": creation["title"],
                          "auto_apply": options["auto_apply"],
                          "prompt_template_snapshot": resolve_template(db, uid, options["prompt_template_id"], options["prompt_template_version"], error, category="title")}
                from .publishing_rules import freeze_channels
                from .production_title_cover import saved_state
                if options.get("unified_copy"):
                    from .manual_platform_copy import TITLE_PROMPT
                    inputs["_manual_title_prompt"] = TITLE_PROMPT
                try:
                    inputs["_publishing_channels"] = None if options.get("unified_copy") else freeze_channels(options.get("channels") or saved_state(db, uid, body.project_id, creation)["channels"])
                except ValueError as exc:
                    raise error(400, "invalid_channels", str(exc)) from None
                if options.get("channel_only"):
                    inputs["_base_metadata"] = deepcopy(_current_metadata(workspace, creation))
                    if not inputs["_base_metadata"]["title"]:
                        raise error(400, "metadata_required", "请先准备基础文案，再单独调整渠道")
                agent_config = app.state.local_agent_config(uid)
                inputs["_agent_model"] = (inputs["prompt_template_snapshot"].get("model")
                                          or (agent_config.model if agent_config.provider == "codebuddy" else "") or "hy3")
        try:
            _freeze_snapshot(inputs, threading.Event())
        except (MediaFailure, OSError) as exc:
            raise error(409, getattr(exc, "code", "invalid_asset"), getattr(exc, "message", "无法读取制作素材")) from exc
        if cloud_execution:
            app.state.cloud_workbench.validate_production_quote(uid, {
                "kind": body.kind, "execution": "cloud", "_quote_id": options["quote_id"],
                "_accepted_points": options["accepted_points"], "_runner_inputs": inputs,
                "project_id": body.project_id, "creation_id": creation["id"],
                "revision": creation["revision"], "_source_hash": creation["source_hash"],
            })
        check_assets(inputs)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload,value FROM production_jobs WHERE user_id=? AND request_id=?", (uid, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "该请求编号已用于不同制作输入")
                return {"job": _public(db, uid, json.loads(old["value"]), error)}
            latest = _current(db, uid, body.project_id, error, require=True)
            check_creation(latest)
            check_session()
            if latest != creation:
                raise error(409, "input_changed", "稿件已变化，请刷新后重试")
            if expected_selected is not None and _workspace(db, uid, body.project_id)["selected"] != expected_selected:
                raise error(409, "input_changed", "制作选择已变化，自动制作已停止")
            workflow_permitted = False
            workflow_titles = workflow_control is None
            if workflow_control is not None:
                from .workflow_execution_control import require_control
                require_control(db, uid, body.project_id, error, workflow_control)
                control = db.execute("SELECT value FROM production_runs WHERE id=? AND user_id=? AND project_id=?", (workflow_control["run_id"], uid, body.project_id)).fetchone()
                controller = json.loads(control[0]) if control else {}
                workflow_titles = controller.get("_organize_manual_copy", False)
                workflow_permitted = (controller.get("status") == "running" and controller.get("control_mode", "automatic") == "automatic"
                                      and controller.get("control_version", 1) == workflow_control["control_version"])
                if not workflow_permitted:
                    raise error(409, "workflow_control_changed", "制作方式已变化，自动提交已停止")
            if expected_selected is not None:
                from .workflow_execution_control import optional_edit_jobs
                allowed = optional_edit_jobs(db, uid, controller) if workflow_control is not None else set()
                if production_project_busy(db, uid, body.project_id, allowed_jobs=allowed):
                    raise error(409, "production_busy", "此内容还有制作步骤正在执行或待核对，请先处理原任务")
            if expected_selected is None:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_runs'").fetchone():
                    automatic = db.execute("SELECT 1 FROM production_runs WHERE user_id=? AND project_id=? "
                        "AND status IN ('running','paused','waiting_confirmation','interrupted') "
                        "AND COALESCE(json_extract(value,'$.control_mode'),'automatic')<>'manual' LIMIT 1", (uid, body.project_id)).fetchone()
                    if automatic and not workflow_permitted:
                        raise error(409, "run_active", "请先转为逐步制作，再修改这项内容")
                if body.kind in {"narration", "avatar"}:
                    active = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND project_id=? "
                                        "AND status IN ('queued','running')", (uid, body.project_id)).fetchall()
                    if any(json.loads(row["value"]).get("kind") == body.kind for row in active):
                        raise error(409, "production_busy", "此内容已有同类生成任务正在处理，请等待原任务完成")
                unresolved = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND project_id=? "
                                        "AND status IN ('failed','reconciliation_required')", (uid, body.project_id)).fetchall()
                if any(production_recovery_required(db, uid, json.loads(row["value"])) for row in unresolved):
                    raise error(409, "recovery_required", "此内容有云端任务需要核对或取回，请先恢复原任务")
            if source:
                fresh = _read(db, "production_jobs", source["id"], uid, error)
                if _stale(db, uid, fresh, error) or _workspace(db, uid, body.project_id)["selected"].get(source["kind"]) != source["id"]:
                    raise error(409, "input_changed", "上游选择已变化，请刷新后重试")
            if edit_batch_id:
                latest_batch = _read(db, "production_edit_batches", edit_batch_id, uid, error)
                if latest_batch.get("cancel_requested") or latest_batch.get("_submission_status") == "cancelled":
                    raise error(409, "edit_batch_cancelled", "这批视频已停止生成")
            for asset in _walk_assets(inputs):
                if asset.get("_table"):
                    fresh = _read(db, asset["_table"], asset["id"], uid, error)
                    if fresh.get("version") != asset.get("version") or fresh["path"] != asset["path"]:
                        raise error(409, "asset_changed", "素材版本已变化，请重新选择")
            inputs["_text_policy"] = TEXT_POLICY
            if (body.kind == "cover" and workflow_titles
                    and options["engine"] == "codebuddy" and options.get("generate_metadata")):
                from .manual_platform_copy import TITLE_PROMPT
                inputs["_manual_title_prompt"] = TITLE_PROMPT
            identifier = str(uuid4())
            if body.kind in {'edit', 'captions'} and not workflow_control:
                from .task_speech_fees import bind
                fee_request = latest_batch['request_id'] if edit_batch_id else body.request_id
                authorized = latest_batch.get('_mcp_media_start') if edit_batch_id else authorize_start
                operations = ('speech_transcribe',) if body.kind == 'captions' else ('speech_align', 'speech_transcribe')
                config = bind(config, 'production', body.source_job_id, fee_request, inputs['video']['sha256'],
                              transformed=True, authorized_source=inputs['video']['path'] if authorized else None,
                              operations=operations)
            from .ai_policies import capture
            job = {"_ai_policy_snapshot": capture(), "id": identifier, "project_id": body.project_id, "request_id": body.request_id, "kind": body.kind,
                   "creation_id": creation["id"], "revision": creation["revision"], "source_job_id": body.source_job_id,
                   "status": "queued", "progress": 0, "stage": "等待制作", "error": None, "output": None,
                   "inputs": {"options": body.options, "title": creation["title"], "text": creation["body"]},
                   "created_at": timestamp(), "updated_at": timestamp(), "_source_hash": creation["source_hash"],
                   "_runner_inputs": inputs, "_config": config, "_output_path": None, "_port": port,
                   "_selected_snapshot": workspace["selected"], "_metadata_version": workspace["metadata_version"],
                   "_session_stamp": app.state.local_agent_session_stamp() if body.kind == "metadata" or template_execution or body.kind == "cover" and options.get("engine") == "codebuddy" else None}
            if body.kind == "edit" and options.get("effect_id"):
                versions = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND project_id=?", (uid, body.project_id)).fetchall()
                effect_version = 1 + sum(1 for row in versions
                    if (candidate := json.loads(row["value"])).get("source_job_id") == body.source_job_id
                    and candidate.get("kind") == "edit" and candidate.get("_runner_inputs", {}).get("effect_id") == options["effect_id"])
                job.update(_edit_executor="harness-v1", _edit_report_aspect=effect.get("aspect"), effect_id=options["effect_id"], effect_revision=options["effect_revision"],
                           effect_version=effect_version)
                job["inputs"]["options"] = {**body.options, "engine": options["engine"], "effect_id": options["effect_id"], "effect_revision": options["effect_revision"]}
                job["_edit_method_snapshot"] = {key: effect[key] for key in ("id", "revision", "schema", "files", "sample", "provenance", "engine", "native_pack_ref", "native_pack_refs", "native_style_id", "native_bundle_digest") if key in effect}
                if edit_batch_id:
                    job.update(edit_batch_id=edit_batch_id, parent_task_id=edit_batch_id,
                               parent_business_number=batch_parent.get("business_number"))
            if expected_selected is not None:
                job["_selection_guard"] = dict(expected_selected)
            if workflow_control is not None:
                job["_workflow_control"] = dict(workflow_control)
            if cloud_execution:
                job.update(execution="cloud", points=options["accepted_points"], _quote_id=options["quote_id"],
                           _accepted_points=options["accepted_points"])
            assign_number(db, "production_jobs", uid, job)
            db.execute("INSERT INTO production_jobs VALUES(?,?,?,?,?,?,?)", (identifier, uid, body.project_id, body.request_id, payload, "queued", encoded(job)))
            result = _public(db, uid, job, error)
        manager.submit(uid, job)
        return {"job": result}

    @router.post("/jobs/{identifier}/cancel")
    def cancel(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        return cancel_owned(uid, identifier)

    @router.post("/jobs/{identifier}/retry-save")
    def retry_metadata_save(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            job, table = metadata_task(db, uid, identifier)
            if job["kind"] != "metadata" or job["status"] not in {"failed", "interrupted"}:
                raise error(409, "invalid_task", "这条任务当前不需要恢复保存")
            root = manager.root if table == "production_jobs" else app.state.publish_preparation.root
            stale = _stale(db, uid, job, error) if table == "production_jobs" else app.state.publish_preparation.stale(db, uid, job)
            if stale or not (root / identifier / "metadata-generated.json").is_file():
                raise error(409, "result_missing", "没有可保存的当前版本文案，请重新生成")
            job["_runner_inputs"]["_save_only"] = True
            job.update(status="queued", stage="正在恢复保存文案", error=None,
                       _session_stamp=app.state.local_agent_session_stamp(), updated_at=timestamp())
            db.execute(f"UPDATE {table} SET status='queued',value=? WHERE id=? AND user_id=?", (encoded(job), identifier, uid))
        if table == "production_jobs":
            manager.stops.pop(identifier, None)
            manager.submit(uid, job)
        else:
            preparation = app.state.publish_preparation
            preparation.stops.pop(identifier, None)
            stop = preparation.stops[identifier] = threading.Event()
            preparation.text_pool.submit(preparation.execute, uid, job, stop)
        return {"accepted": True, "job_id": identifier}

    def cancel_owned(uid, identifier):
        with app.state.store.transaction() as db:
            job = _read(db, "production_jobs", identifier, uid, error)
            if job.get("execution") == "cloud" and job["status"] in ACTIVE:
                raise error(409, "cloud_cancel_unsupported", "云端任务已提交，将继续生成；关闭工作台后仍可恢复查询")
            if job["status"] in ACTIVE:
                if identifier in manager.stops:
                    manager.stops[identifier].set()
                job.update(status="cancelled", stage="已取消", error={"code": "cancelled", "message": "用户已取消制作"})
                manager.save(db, job)
            result = _public(db, uid, job, error)
        manager.revoke(identifier)
        return {"job": result}

    @router.post("/jobs/{identifier}/resume-edit")
    def resume_edit(identifier: str, request: Request, body: ResumeEdit = Body(default=ResumeEdit()), auth=Depends(authenticated)):
        foreground(request)
        return resume_edit_owned(user(auth), identifier, original_inputs=body.original_inputs, user_initiated=True)

    def resume_edit_owned(uid, identifier, *, original_inputs=False, workflow_control=None, user_initiated=False):
        from .edit_recovery import fingerprint, source_owned, validate_original_resume
        manager.flush_edit_states(uid)
        with manager.resume_lock:
            stamp = authorize_run(uid)
            with app.state.store.transaction() as db:
                job = _read(db, "production_jobs", identifier, uid, error)
                from .editing_retirement import retired_job, MESSAGE
                if retired_job(job): raise error(410, 'editing_engine_retired', MESSAGE)
                if job["kind"] != "edit" or job.get("execution") == "cloud":
                    raise error(409, "edit_resume_unavailable", "请选择需要继续的本机剪辑任务")
                if job["status"] == "succeeded" or job["status"] in ACTIVE:
                    return {"job": _public(db, uid, job, error)}
                if identifier in manager.stops:
                    raise error(409, "edit_stopping", "剪辑正在停止，请稍后继续")
                if _stale(db, uid, job, error) and not original_inputs:
                    raise error(409, "input_changed", "当前稿件或选用视频已变化，请确认按原输入继续剪辑。")
                source = _read(db, "production_jobs", job.get("source_job_id"), uid, error) if original_inputs else None
                if original_inputs and not source_owned(db, uid, job):
                    raise error(409, "edit_source_unavailable", "原任务的视频来源已不可用，请核对原素材。")
            from .edit_recovery import is_recoverable_local_edit
            if not is_recoverable_local_edit(job, manager.root / identifier):
                raise error(409, "edit_resume_unavailable", "原剪辑方式已停止使用，请选择当前模板新建剪辑。")
            # Hash potentially large media outside the database transaction.
            if original_inputs:
                try:
                    validate_original_resume(source, uid, job, manager.root)
                except (MediaFailure, OSError, ValueError, KeyError, TypeError) as exc:
                    raise error(409, getattr(exc, "code", "edit_cache_changed"),
                                getattr(exc, "message", "原工程校验未通过，已有片段保留，请查看故障资料。")) from None
            from .editing_methods import resume_method_capability
            ready = resume_method_capability(app, uid, job["_runner_inputs"].get("effect_id") or "",
                revision=job.get('effect_revision') or job['_runner_inputs'].get('effect_revision') or (job.get('_edit_method_snapshot') or {}).get('revision'))
            if not ready["available"]:
                raise error(409, "edit_method_unavailable", ready["message"])
            with app.state.store.transaction() as db:
                fresh = _read(db, "production_jobs", identifier, uid, error)
                if fresh["status"] != job["status"] or fingerprint(fresh) != fingerprint(job) or stamp != app.state.local_agent_session_stamp():
                    raise error(409, "version_conflict", "原任务或登录状态已变化，请刷新后继续。")
                from .workflow_execution_control import require_control
                require_control(db, uid, job["project_id"], error, workflow_control)
                previous_control=fresh.get('_workflow_control') or {}
                continuation_changed=workflow_control is not None and (
                    workflow_control.get('run_id'),workflow_control.get('control_version'))!=(
                    previous_control.get('run_id'),previous_control.get('control_version'))
                if workflow_control is not None:
                    if fresh.get("_workflow_control", {}).get("run_id") not in {None, workflow_control["run_id"]}:
                        raise error(409, "workflow_control_changed", "此剪辑任务不属于当前制作流程。")
                    fresh["_workflow_control"] = dict(workflow_control)
                    fresh["_workflow_detached"] = False
                    fresh.pop("_resume_original_fingerprint", None)
                if original_inputs:
                    if not source_owned(db, uid, fresh):
                        raise error(409, "edit_source_unavailable", "原任务的视频来源已不可用。")
                    has_runs = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_runs'").fetchone()
                    active_run = db.execute("SELECT id FROM production_runs WHERE user_id=? AND project_id=? AND status IN ('running','waiting_confirmation')",
                                            (uid, job["project_id"])).fetchone() if has_runs else None
                    if active_run or production_project_busy(db, uid, job["project_id"], allowed_jobs=(identifier,)):
                        raise error(409, "production_busy", "此内容还有任务正在处理，请完成后再继续原剪辑。")
                    fresh.update(_resume_original_fingerprint=fingerprint(fresh), _workflow_detached=True)
                elif _stale(db, uid, fresh, error):
                    raise error(409, "input_changed", "当前稿件或选用视频已变化，请重新确认。")
                fresh.update(status="queued", stage="等待继续剪辑", error=None, cancel_requested=False,
                             _edit_executor="harness-v1", _edit_episode_started_at=timestamp(), _session_stamp=stamp)
                from .edit_recovery import authorize_execution_continuation
                if user_initiated or continuation_changed:
                    authorize_execution_continuation(fresh, user_initiated=user_initiated)
                manager.save(db, fresh)
                result = _public(db, uid, fresh, error)
            manager.submit(uid, fresh)
            return {"job": result}

    @file_route(router, app, "/jobs/{identifier}/file")
    def file(identifier: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            job = _read(db, "production_jobs", identifier, user(auth), error)
        if job.get("original_file_available") is False:
            raise error(404, "not_found", "原版本文件已被覆盖，请使用其他已保存的视频版本")
        if job["status"] != "succeeded" or not job.get("_output_path"):
            raise error(409, "not_ready", "制作文件尚不可用")
        path = Path(job["_output_path"]).resolve()
        if not path.is_relative_to(manager.root / identifier) or not path.is_file():
            raise error(404, "not_found", "制作文件已不存在")
        return FileResponse(path)

    @file_route(router, app, "/jobs/{identifier}/artifacts/{name}")
    def artifact(identifier: str, name: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            job = _read(db, "production_jobs", identifier, user(auth), error)
        allowed = {"SHOTBOOK.md": "out/SHOTBOOK.md", "QA.md": "out/QA.md",
                   "brief.json": "brief.json", "adu-result.json": "adu-result.json",
                   "agent-result.json": "agent-result.json", "cuts.json": "cuts.json", "preview.mp4": "out/preview.mp4",
                   "caption-corrections.json": "caption-corrections.json"}
        if job["status"] != "succeeded" or job.get("output", {}).get("engine") not in {"video-talkcraft", "adu-motion-video", "motiongit-kinetic", "motiongit-content", "motiongit-harness"} or name not in allowed:
            raise error(404, "not_found", "这份剪辑结果无法使用，请重新生成")
        from .edit_delivery_reports import saved_report
        fallback = saved_report(job["output"], name)
        if fallback is not None:
            return fallback
        path = (manager.root / identifier / allowed[name]).resolve()
        if not path.is_relative_to(manager.root / identifier) or not path.is_file():
            raise error(404, "not_found", "剪辑结果不存在，请重新生成")
        return FileResponse(path, media_type="video/mp4" if name.endswith(".mp4") else "text/plain; charset=utf-8", headers={"Cache-Control": "private, no-store"})

    @router.post("/select")
    def select(body: Selection, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return select_owned(user(auth), body.project_id, body.kind, body.job_id)

    def select_owned(uid, project_id, kind, job_id, *, workflow_control=None):
        body = Selection(project_id=project_id, kind=kind, job_id=job_id)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            from .workflow_execution_control import require_control
            require_control(db, uid, project_id, error, workflow_control)
            job = _read(db, "production_jobs", body.job_id, uid, error)
            if (job["project_id"] != body.project_id or job["kind"] != body.kind
                    or job["status"] != "succeeded" or _stale(db, uid, job, error)):
                raise error(409, "stale_input", "请选择使用当前稿件生成且已完成的结果")
            workspace = _workspace(db, uid, body.project_id)
            _select(db, uid, workspace, job)
            _save_workspace(db, uid, workspace)
            return {"workspace": workspace}

    @router.put("/projects/{project_id}/metadata")
    def update_metadata(project_id: str, body: MetadataUpdate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        with app.state.store.transaction() as db:
            from .workflow_execution_control import require_control
            require_control(db, uid, project_id, error)
            db.execute("BEGIN IMMEDIATE")
            current = _current(db, uid, project_id, error, require=True)
            workspace = _workspace(db, uid, project_id)
            if workspace["version"] != body.expected_version:
                raise error(409, "version_conflict", "发布文案已变化，请刷新并保留当前修改")
            metadata = body.model_dump(exclude={"expected_version"})
            from .manual_platform_copy import invalidate_titles
            invalidate_titles(workspace, _current_metadata(workspace, current), metadata)
            workspace["metadata"] = metadata
            workspace["metadata_version"] += 1
            workspace["metadata_source"] = {"creation_id": current["id"], "revision": current["revision"]}
            _save_workspace(db, uid, workspace)
            return {"workspace": workspace}

    @router.post("/projects/{project_id}/refresh-video")
    def refresh_video(project_id: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return external_edits.refresh(user(auth), project_id)

    @router.get("/projects/{project_id}/publish-input")
    def publish_input(project_id: str, auth=Depends(authenticated), *, unified_copy: bool = False):
        uid = user(auth)
        with app.state.store.transaction() as db:
            creation = _current(db, uid, project_id, error, require=True)
            workspace = _workspace(db, uid, project_id)
            selected = workspace["selected"]
            if not selected.get("edit") or not selected.get("cover"):
                raise error(409, "production_incomplete", "请先完成并选择剪辑成片和封面")
            edit = _read(db, "production_jobs", selected["edit"], uid, error)
            cover = _read(db, "production_jobs", selected["cover"], uid, error)
            if (edit["status"] != "succeeded" or cover["status"] != "succeeded" or cover["source_job_id"] != edit["id"]
                    or _stale(db, uid, edit, error) or _stale(db, uid, cover, error)):
                raise error(409, "stale_input", "成片或封面已不对应当前制作版本")
            media = _read(db, "media_jobs", edit["output"]["media_job_id"], uid, error)
        cover_path = Path(cover["_output_path"]).resolve()
        if not cover_path.is_relative_to(manager.root / cover["id"]) or not cover_path.is_file() or cover_path.stat().st_size > 10 * 1024 * 1024:
            raise error(409, "invalid_cover", "封面文件不可用或过大")
        if _sha256(cover_path, threading.Event()) != cover["output"]["sha256"]:
            raise error(409, "asset_changed", "封面文件已变化，请重新生成")
        from .media_files import media_output_path
        video_path = media_output_path(app.state.media.root, media)
        if (video_path is None
                or _sha256(video_path, threading.Event()) != edit["output"]["sha256"]):
            raise error(409, "asset_changed", "成片已被修改，请点击重新读取以使用修改后的视频")
        metadata = workspace["metadata"]
        if metadata["title"] and workspace.get("metadata_source") != {"creation_id": creation["id"], "revision": creation["revision"]}:
            raise error(409, "metadata_stale", "发布文案属于其他稿件版本，请更新后继续")
        with app.state.store.transaction() as db:
            from .production_title_cover import publish_projection
            channel_input = publish_projection(app, db, uid, project_id, error, unified_copy=unified_copy)
            from .manual_platform_copy import adopted_copy
            if unified_copy and (saved := adopted_copy(workspace, creation, edit["id"], metadata["title"], metadata["description"])):
                channel_input["copy_source"] = {"kind": "production", "project_id": project_id, "job_id": saved["job_id"]}
        return {"media_job": public_media_job(media), "cover_data_url": "data:image/png;base64," + base64.b64encode(cover_path.read_bytes()).decode("ascii"),
                "title": metadata["title"] or creation["title"], "body": metadata["description"], "tags": metadata["tags"], **channel_input}

    def check_agent(request, job, uid):
        token = request.headers.get("x-superip-agent")
        record = app.state.local_agent_tokens.get(token)
        if (job["kind"] != "metadata" or not token or manager.tokens.get(job["id"]) != token or not isinstance(record, dict)
                or record.get("stamp") != app.state.local_agent_session_stamp() or record.get("scope", {}).get("user_id") != uid):
            raise error(403, "agent_scope_denied", "发布文案任务令牌无效")
        if job["status"] != "running":
            raise error(409, "job_not_active", "发布文案任务已结束")

    def metadata_task(db, uid, identifier):
        row = db.execute("SELECT value FROM production_jobs WHERE id=? AND user_id=?", (identifier, uid)).fetchone()
        if row:
            return json.loads(row["value"]), "production_jobs"
        if getattr(app.state, "publish_preparation", None):
            app.state.publish_preparation.initialize()
            return app.state.publish_preparation.read_job(db, uid, identifier), "publish_preparation_jobs"
        return _read(db, "production_jobs", identifier, uid, error), "production_jobs"

    @router.get("/jobs/{identifier}/context")
    def metadata_context(identifier: str, request: Request, auth=Depends(authenticated)):
        uid = user(auth)
        with app.state.store.transaction() as db:
            job, _ = metadata_task(db, uid, identifier)
            check_agent(request, job, uid)
            manager.context_seen.add(identifier)
            return {"job_id": identifier, "source": _redact(job["_runner_inputs"]), "result_schema": Metadata.model_json_schema()}

    @router.post("/jobs/{identifier}/result")
    def metadata_result(identifier: str, body: Metadata, request: Request, auth=Depends(authenticated)):
        uid = user(auth)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            job, task_table = metadata_task(db, uid, identifier)
            check_agent(request, job, uid)
            if identifier not in manager.context_seen:
                raise error(409, "context_required", "请先读取本次任务的冻结文案")
            generated = body.model_dump()
            if job["_runner_inputs"].get("_text_policy") == TEXT_POLICY:
                generated = simplify_publication(generated)
            if job.get("agent_result") and job["agent_result"] != generated:
                raise error(409, "result_conflict", "本次任务已提交不同结果")
            job["agent_result"] = generated
            if task_table == "production_jobs":
                manager.save(db, job)
            else:
                db.execute("UPDATE publish_preparation_jobs SET value=? WHERE id=? AND user_id=?", (encoded(job), identifier, uid))
            return {"accepted": True, "job_id": identifier}

    @router.get("/assets")
    def asset_list(auth=Depends(authenticated)):
        from .production_asset_catalog import list_assets
        with app.state.store.transaction() as db:
            return {"items": list_assets(db, user(auth))}

    @file_route(router, app, "/assets/{identifier}/file")
    def asset_file(identifier: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            asset = _read(db, "production_assets", identifier, user(auth), error)
        path = Path(asset["path"]).resolve()
        if not path.is_relative_to(manager.root / "assets" / identifier) or not path.is_file():
            raise error(404, "not_found", "素材文件已不存在")
        return FileResponse(path, media_type=asset.get("mime_type"))

    @router.post("/assets/import")
    async def asset_import(request: Request, kind: Literal["image", "bgm"],
                           name: str = Query(min_length=1, max_length=200), auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        if not name.strip():
            raise error(400, "invalid_asset", "请填写素材名称")
        try:
            filename = unquote(request.headers.get("x-filename", ""), errors="strict").replace("\\", "/").rsplit("/", 1)[-1]
        except UnicodeError:
            raise error(400, "invalid_asset", "文件名编码无效") from None
        suffix = Path(filename).suffix.lower()
        allowed = {".png", ".jpg", ".jpeg", ".webp"} if kind == "image" else {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
        if suffix not in allowed:
            raise error(400, "invalid_asset", "文件类型不受支持")
        from .production_images import MAX_SOURCE_BYTES, prepare_image
        limit = MAX_SOURCE_BYTES if kind == "image" else 50 * 1024 * 1024
        try:
            declared = int(request.headers.get("content-length", "0"))
            if declared < 0:
                raise ValueError()
        except ValueError:
            raise error(400, "invalid_asset", "文件大小无效") from None
        if declared > limit:
            raise error(413, "file_too_large", "素材文件超过大小限制")
        identifier = str(uuid4())
        directory = manager.root / "assets" / identifier
        directory.mkdir(parents=True, exist_ok=False)
        target = directory / ("asset" + suffix)
        committed = False
        try:
            size = 0
            with target.open("xb") as writer:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise error(413, "file_too_large", "素材文件超过大小限制")
                    writer.write(chunk)
            if not size:
                raise error(400, "invalid_asset", "素材文件不能为空")
            config = load_config(app.state.store, uid)
            stop = threading.Event()
            def inspect():
                nonlocal target
                if kind == "image":
                    target, info = prepare_image(target, directory, config, stop)
                    return info
                info = _probe(target, config, directory, _media_environment(config), stop)
                if not info["has_audio"] or info["has_video"]:
                    raise MediaFailure("invalid_asset", "背景音乐必须是纯音频")
                _decode(target, config, directory, _media_environment(config), stop)
                return info
            info = await run_in_threadpool(inspect)
            stat = target.stat()
            asset = {"id": identifier, "version": 1, "kind": kind, "name": name.strip(), "path": str(target),
                     "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": _sha256(target, stop), **info,
                     "created_at": timestamp(), "updated_at": timestamp()}
            with app.state.store.transaction() as db:
                db.execute("INSERT INTO production_assets VALUES(?,?,?)", (identifier, uid, encoded(asset)))
            committed = True
            return {"asset": public_asset(asset, True)}
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from exc
        except OSError as exc:
            raise error(400, "asset_import_failed", "无法保存或检查素材，请检查磁盘空间") from exc
        finally:
            if not committed:
                target.unlink(missing_ok=True)

    @router.post("/voice-sample")
    def voice_sample(body: VoiceSample, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        if not body.name.strip() or body.end <= body.start or body.end - body.start > 30:
            raise error(400, "invalid_trim", "声音样本需填写名称，时长大于零且不超过 30 秒")
        with app.state.store.transaction() as db:
            source = _asset(db, uid, body.asset_id, {"voice", "reference_video", "avatar", "reference_audio"}, error)
        config, stop = load_config(app.state.store, uid), threading.Event()
        identifier = str(uuid4())
        directory = manager.root / "assets" / identifier
        directory.mkdir(parents=True, exist_ok=False)
        copied = None
        try:
            _freeze_snapshot(source, stop)
            copied, original_hash = _copy_asset(source, directory, "source", stop)
            from .voice_sample_audio import render_voice_sample
            target = directory / "voice.wav"
            output, effective_end = render_voice_sample(copied, target, body.start, body.end, config, stop)
            if _sha256(Path(source["path"]), stop) != original_hash:
                raise MediaFailure("asset_changed", "裁剪期间原素材已变化，请重新选择")
            stat = target.stat()
            value = {"id": identifier, "version": 1, "kind": "voice", "name": body.name.strip(), "path": str(target),
                     "notes": "", **output, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": _sha256(target, stop),
                     "source": {"asset_id": source["id"], "version": source["version"], "sha256": original_hash,
                                "start": body.start, "end": body.end, "effective_end": effective_end},
                     "created_at": timestamp(), "updated_at": timestamp()}
            with app.state.store.transaction() as db:
                fresh = _read(db, source["_table"], source["id"], uid, error)
                if fresh["version"] != source["version"] or fresh["path"] != source["path"]:
                    raise error(409, "asset_changed", "原素材版本已变化，请重新裁剪")
                db.execute("INSERT INTO media_assets VALUES(?,?,?)", (identifier, uid, encoded(value)))
            return {"asset": public_asset(value)}
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from exc
        except OSError as exc:
            raise error(400, "voice_sample_failed", "无法读取或保存声音样本") from exc
        finally:
            if copied is not None and copied.resolve().is_relative_to(directory.resolve()):
                copied.unlink(missing_ok=True)

    @router.get("/projects/{project_id}/delivery")
    def delivery(project_id: str, auth=Depends(authenticated)):
        from .production_delivery import build_delivery
        return build_delivery(app, user(auth), project_id, error)

    @router.post("/jobs/{identifier}/recover")
    def recover_file(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return recover_owned(user(auth), identifier)

    def authorize_run(uid):
        current = authenticated()
        if user(current) != str(uid):
            raise error(409, "session_changed", "请登录此制作任务所属账号后继续")
        return app.state.local_agent_session_stamp()

    def recover_owned(uid, jid):
        """Recheck an existing remote job after administrator reconciliation."""
        authorize_run(uid)
        with manager.resume_lock:
            with app.state.store.transaction() as db:
                job = _read(db, "production_jobs", jid, uid, error)
            remote_id = job.get("cloud_job_id") or job.get("remote_job_id")
            request_id, quote_id, accepted_points = request_binding(job)
            if job["status"] in {"reconciliation_required", "failed"} and job.get("execution") == "cloud":
                from .cloud_media import CloudMediaError, _points
                try:
                    state = app.state.cloud_media.request_state(uid, request_id)
                    if state and (state["quote_id"] != quote_id or
                                  _points(state["points"]) != _points(accepted_points)):
                        raise error(409, "quote_input_mismatch", "原提交记录与制作报价不一致，请联系管理员核对")
                    if state and state["status"] == "rejected" and job.get("_cloud_continuation"):
                        with app.state.store.transaction() as db:
                            current = _read(db, "production_jobs", jid, uid, error)
                            if current.get("_cloud_continuation") == job["_cloud_continuation"]:
                                prior = current["_cloud_attempts"][-1]
                                rejected = list(current.get("_rejected_continuations", []))
                                rejected.append(current["_cloud_continuation"])
                                current.update(_cloud_continuation=prior.get("continuation"),
                                    _rejected_continuations=rejected, cloud_job_id=prior["cloud_job_id"], remote_job_id=prior["cloud_job_id"],
                                    status="failed", stage="续作未受理，原任务保留",
                                    error={"code": "cloud_generation_failed", "message": "本次续作未受理，请重新确认费用后继续，已有结果保留"})
                                manager.save(db, current)
                        return retrieve(jid, {"user": {"id": uid}})
                    remote_id = remote_id or (state or {}).get("remote_job_id")
                    if remote_id:
                        remote = app.state.cloud_workbench.get_job(uid, remote_id, archive=False, sync_production=False)
                    elif state and state["status"] != "rejected":
                        remote = app.state.cloud_workbench.recover_submission(uid, request_id)
                        remote_id = remote["id"]
                    else:
                        return retrieve(jid, {"user": {"id": uid}})
                except CloudMediaError as exc:
                    raise error(exc.status, exc.code, exc.message) from None
                if remote.get("requestId", remote.get("request_id")) != request_id:
                    raise error(409, "quote_input_mismatch", "云端记录与原制作任务不一致，请联系管理员核对")
                with app.state.store.transaction() as db:
                    current = _read(db, "production_jobs", jid, uid, error)
                    if current["status"] in {"reconciliation_required", "failed"}:
                        current.update(cloud_job_id=remote_id, remote_job_id=remote_id)
                        if remote["status"] == "failed":
                            current.update(status="failed", stage="原云端任务已确认失败",
                                           error={"code": "cloud_generation_failed", "message": "原视频未完成，已有稿件、配音和成功片段保留，可确认费用后继续未完成部分" if job["kind"] == "avatar" else "原配音未完成，稿件和声音设置保留，可确认费用后重新生成"})
                        elif remote["status"] == "reconciliation_required":
                            current.update(status="reconciliation_required", stage="原云端任务仍待管理员核对",
                                           error={"code": "reconciliation_required", "message": "原云端任务仍待管理员核对，保留原任务和积分记录"})
                        elif remote["status"] in {"queued", "submitting", "running", "succeeded"}:
                            current.update(status="queued", stage="原云端任务已核对，继续恢复结果", error=None)
                        else:
                            raise error(409, "cloud_result_pending", "云端任务状态尚未确认，请保留原任务稍后核对")
                        manager.save(db, current)
                        job = current
                if job["status"] == "queued":
                    manager.submit(uid, job)
        return retrieve(jid, {"user": {"id": uid}})

    def continuation_source(uid, jid):
        authorize_run(uid)
        with app.state.store.transaction() as db:
            job = _read(db, "production_jobs", jid, uid, error)
            from .workflow_execution_control import require_control
            require_control(db, uid, job["project_id"], error)
            if job.get("execution") != "cloud" or job["kind"] != "avatar" or job["status"] not in {"failed", "reconciliation_required"} or job.get("cancel_requested"):
                raise error(409, "continuation_unavailable", "请先核对原视频任务，正在执行的任务不能重复生成")
            if _stale(db, uid, job, error):
                raise error(409, "source_not_current", "原任务的稿件或配音已变化，请返回原版本后继续")
            if production_project_busy(db, uid, job["project_id"], allowed_jobs=(jid,)):
                raise error(409, "production_busy", "当前内容还有任务正在执行或待核对，请完成后继续")
        remote_id = job.get("cloud_job_id") or job.get("remote_job_id")
        if not remote_id:
            raise error(409, "recovery_required", "请先核对原云端任务")
        remote = app.state.cloud_workbench.get_job(uid, remote_id, archive=False, sync_production=False)
        if remote.get("requestId") != request_binding(job)[0]:
            raise error(409, "quote_input_mismatch", "云端记录与原制作任务不一致")
        if remote["status"] != "failed" or (remote.get("result") or {}).get("canRetryGeneration") is not True:
            raise error(409, "continuation_unavailable", "原任务尚不能继续生成，请先核对最新结果和费用")
        return job, remote

    @router.post("/jobs/{identifier}/continue-quote")
    def continue_quote(identifier: str, body: ContinueQuote, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        try:
            job, remote = continuation_source(uid, identifier)
            quote = app.state.cloud_workbench.prepare_photo_retry(uid, remote["id"], body.request_id)
            return {"quote": quote, "source_job_id": remote["id"]}
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.post("/jobs/{identifier}/continue")
    def continue_job(identifier: str, body: ContinueJob, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        authorize_run(uid)
        try:
            # One durable attempt is reserved before any paid submission. A lost
            # HTTP response/restart always resumes this same request and quote.
            with manager.resume_lock:
                with app.state.store.transaction() as db:
                    original = _read(db, "production_jobs", identifier, uid, error)
                previous = original.get("_cloud_continuation") or {}
                expected = {"request_id": body.request_id, "quote_id": body.quote_id,
                            "source_job_id": body.source_job_id, "accepted_points": _points(body.accepted_points)}
                if previous.get("request_id") == body.request_id:
                    if previous != expected:
                        raise error(409, "idempotency_conflict", "该续作请求已绑定其他报价")
                    return retrieve(identifier, {"user": {"id": uid}})
                job, remote = continuation_source(uid, identifier)
                if identifier in manager.stops or body.source_job_id != remote["id"]:
                    raise error(409, "continuation_changed", "原任务已继续或状态已变化，请刷新任务")
                check_continuation(app.state.cloud_workbench, uid, {"_cloud_continuation": expected})
                authorize_run(uid)
                with app.state.store.transaction() as db:
                    current = _read(db, "production_jobs", identifier, uid, error)
                    from .workflow_execution_control import require_control
                    require_control(db, uid, current["project_id"], error)
                    if current != job or _stale(db, uid, current, error) or production_project_busy(db, uid, current["project_id"], allowed_jobs=(identifier,)):
                        raise error(409, "continuation_changed", "原任务已变化，请重新核对")
                    history = list(current.get("_cloud_attempts", []))
                    history.append({"request_id": request_binding(current)[0], "cloud_job_id": remote["id"],
                                    "continuation": current.get("_cloud_continuation"),
                                    "billing": (remote.get("result") or {}).get("billing")})
                    current.update(_cloud_attempts=history, _cloud_continuation=expected,
                                   cloud_job_id=None, remote_job_id=None, status="queued", progress=0,
                                   stage="沿用原配音，继续未完成的视频片段", error=None)
                    manager.save(db, current)
                manager.submit(uid, current)
            return retrieve(identifier, {"user": {"id": uid}})
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None

    def find_owned(uid, request_id):
        with app.state.store.transaction() as db:
            row = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND request_id=?",
                             (uid, request_id)).fetchone()
            return {"job": _public(db, uid, json.loads(row["value"]), error) if row else None}

    def validate_edit_source(uid, project_id, source_job_id, *, presenter_mode="presenter"):
        """Freeze the same owned, selected input for every child in a local batch."""
        with app.state.store.transaction() as db:
            creation = _current(db, uid, project_id, error, require=True)
            workspace = _workspace(db, uid, project_id)
            source = _read(db, "production_jobs", source_job_id, uid, error)
            if (source.get("kind") != ("narration" if presenter_mode == "narration" else "avatar") or source.get("project_id") != project_id
                    or source.get("status") != "succeeded" or workspace["selected"].get("narration" if presenter_mode == "narration" else "avatar") != source_job_id
                    or _stale(db, uid, source, error)):
                raise error(409, "source_not_current", "请先选用当前稿件对应的视频")
            duration = source.get("output", {}).get("duration", 0)
            if not 0.8 <= duration <= MAX_SOURCE_SECONDS:
                raise error(400, "video_too_long", "请选择包含人声且不超过三十分钟的视频")
            if not source.get("_output_path") or not Path(source["_output_path"]).is_file():
                raise error(409, "source_unavailable", "原视频文件已移动或删除，请重新选择")
            for row in db.execute("SELECT value FROM production_jobs WHERE user_id=? AND project_id=? AND status IN ('failed','reconciliation_required')", (uid, project_id)):
                if production_recovery_required(db, uid, json.loads(row["value"])):
                    raise error(409, "recovery_required", "此内容有云端任务需要核对或取回，请先恢复原任务")
            return {"creation": creation, "selected": dict(workspace["selected"]), "source": _public(db, uid, source, error)}

    def validate_edit_method(uid, identifier):
        from .editing_methods import method_capability
        ready = method_capability(app, uid, identifier)
        if not ready["available"]:
            raise error(409, "edit_method_unavailable", ready["message"])

    app.state.production_actions = SimpleNamespace(
        capabilities=capabilities,
        context=lambda uid, pid: context(pid, {"user": {"id": uid}}),
        create=create_owned,
        validate_edit_source=validate_edit_source,
        validate_edit_method=validate_edit_method,
        cancel=cancel_owned,
        get=lambda uid, jid: retrieve(jid, {"user": {"id": uid}}),
        recover=recover_owned,
        resume_edit=resume_edit_owned,
        find=find_owned,
        select=select_owned,
        publish_input=lambda uid, pid, **options: publish_input(pid, {"user": {"id": uid}}, **options),
        refresh_video=external_edits.refresh,
        authorize=authorize_run,
        session_stamp=lambda: app.state.local_agent_session_stamp(),
    )
    from .production_title_cover import register as register_title_cover
    register_title_cover(router, app, authenticated, error)
    return router
