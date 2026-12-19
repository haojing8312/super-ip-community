"""Account-owned, confirmed shot generation feeding editable Hypit projects.

The shared cloud service owns paid execution. This scheduler keeps immutable
inputs and original request keys; its automatic passes only query uncertain
submissions. Explicit recovery may replay the original idempotent submission.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import shutil
import threading
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from pydantic import Field, field_validator, model_validator

from .cloud_generation import public_billing
from .cloud_media import CloudMediaError, CloudUnavailableError, _points
from .cloud_workbench import CloudWorkbench, _digest
from .ip_profile import StrictInput, encoded
from .local_files import file_route
from .media import load_config, now
from .media_runner import MediaFailure, probe_media
from .remix import execution_pending
from .remix_replacement_contract import EDIT_MODELS, edit_parameters
from .replica_contract import MODEL_CODES as SCENARIO_MODELS, parameters as scenario_parameters


MODEL_CODES = frozenset({"rh-seedance2-t2v", "rh-seedance2-i2v", "rh-seedance2-multimodal",
                         "rh-minimax-h3-t2v", "rh-minimax-h3-multimodal",
                         "rh-minimax-t2v", "rh-minimax-i2v"}) | EDIT_MODELS | SCENARIO_MODELS
_PENDING = {"queued", "submitting", "unknown", "running"}
_KINDS = {"image": {"avatar_image", "image"}, "video": {"avatar", "reference_video", "video"},
          "audio": {"voice", "reference_audio", "audio"}}


def _fail(code, message, status=400):
    return CloudMediaError(code, message, status)


def _stamp(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo is not None else None
    except (ValueError, TypeError, AttributeError):
        return None


def _plan_digest(job):
    # Presenter binding and generated assembly markup are downstream choices;
    # neither changes the semantic inputs that the member paid to generate.
    fields = ("brief", "analysis", "own_script", "segments")
    value = {key: job.get(key) for key in fields}
    if job.get("replica"):
        value["replica"] = {key: job["replica"][key] for key in ("schema_version", "scenario", "draft")}
    return hashlib.sha256(encoded(value).encode()).hexdigest()


class ShotAssetInput(StrictInput):
    slot: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    asset_id: str = Field(min_length=1, max_length=256)


class GenerationShotInput(StrictInput):
    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    prompt: str = Field(min_length=1, max_length=20480)
    duration_seconds: float = Field(gt=0, le=300, allow_inf_nan=False)
    parameters: dict = Field(default_factory=dict)
    assets: list[ShotAssetInput] = Field(default_factory=list, max_length=20)

    @field_validator("prompt")
    @classmethod
    def prompt_nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value.strip()


class GenerationQuoteInput(StrictInput):
    expected_version: int = Field(ge=1)
    request_id: str = Field(min_length=1, max_length=128)
    model_code: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    shots: list[GenerationShotInput] = Field(min_length=1, max_length=20)

    @field_validator("request_id")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value

    @model_validator(mode="after")
    def unique_shots(self):
        if len({shot.id for shot in self.shots}) != len(self.shots):
            raise ValueError("shot IDs must be unique")
        return self


class GenerationSubmitInput(StrictInput):
    batch_id: str = Field(min_length=1, max_length=128)
    accepted_points: str | int | float

    @field_validator("accepted_points", mode="before")
    @classmethod
    def valid_points(cls, value):
        try:
            return _points(value)
        except CloudMediaError:
            raise ValueError("points must be finite and nonnegative") from None


class GenerationRecoverInput(StrictInput):
    batch_id: str = Field(min_length=1, max_length=128)


def _parameters(model, shot):
    if model.get("modelCode") in SCENARIO_MODELS:
        return scenario_parameters(model, shot)
    if model.get("operation") == "video_transform" and model.get("modelCode") in EDIT_MODELS:
        return edit_parameters(model, shot)
    schema = deepcopy(model.get("parameterSchema"))
    if not isinstance(schema, dict) or schema.get("type", "object") != "object":
        raise _fail("model_unavailable", "当前模型参数尚未准备好，请联系管理员", 409)

    def refs(value):
        if isinstance(value, dict):
            if "$ref" in value and (not isinstance(value["$ref"], str) or not value["$ref"].startswith("#")):
                raise _fail("model_unavailable", "当前模型参数尚未准备好，请联系管理员", 409)
            for item in value.values():
                refs(item)
        elif isinstance(value, list):
            for item in value:
                refs(item)

    refs(schema)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise _fail("model_unavailable", "当前模型参数尚未准备好，请联系管理员", 409) from None
    properties = schema.get("properties")
    if not isinstance(properties, dict) or "prompt" not in properties:
        raise _fail("model_unavailable", "当前模型缺少视频描述参数，请联系管理员", 409)
    duration_key = next((key for key in ("durationSeconds", "duration") if key in properties), None)
    if duration_key is None:
        raise _fail("model_unavailable", "当前模型尚未提供镜头时长选项，请联系管理员", 409)
    values = deepcopy(shot.parameters)
    if values.keys() - properties.keys():
        raise _fail("invalid_parameters", "包含当前模型不支持的设置，请重新选择")
    if "prompt" in values and values["prompt"] != shot.prompt:
        raise _fail("invalid_parameters", "镜头描述与生成设置不一致，请重新确认")
    values["prompt"] = shot.prompt
    spec = properties[duration_key]
    duration = shot.duration_seconds
    if duration_key in values:
        try:
            if isinstance(values[duration_key], bool) or Decimal(str(values[duration_key])) != Decimal(str(duration)):
                raise ValueError()
        except (ValueError, ArithmeticError):
            raise _fail("invalid_parameters", "镜头时长与生成设置不一致，请重新确认") from None
    if "enum" in spec:
        choices = [value for value in spec["enum"] if type(value) in {str, float, int}
                   and str(value).replace(".", "", 1).isdigit() and Decimal(str(value)) == Decimal(str(duration))]
        if not choices:
            raise _fail("invalid_duration", "所选模型不支持这个镜头时长，请重新选择")
        normalized = choices[0]
    elif spec.get("type") == "string":
        normalized = str(int(duration)) if duration.is_integer() else str(duration)
    else:
        normalized = int(duration) if duration.is_integer() else duration
    values[duration_key] = normalized
    for key, definition in properties.items():
        if key not in values and isinstance(definition, dict) and "default" in definition:
            values[key] = deepcopy(definition["default"])
    try:
        Draft202012Validator(schema).validate(values)
        if len(encoded(values).encode()) > 256 * 1024:
            raise ValueError()
    except SchemaError:
        raise _fail("model_unavailable", "当前模型参数尚未准备好，请联系管理员", 409) from None
    except (ValidationError, ValueError, TypeError):
        raise _fail("invalid_parameters", "视频设置不符合所选模型要求，请调整后重试") from None
    return values


class RemixGeneration:
    def __init__(self, app, *, poll_interval=5):
        self.app = app
        self.poll_interval = poll_interval
        self.workbench = getattr(app.state, "cloud_workbench", None) or CloudWorkbench(app)
        self._guard = threading.RLock()
        self._locks = {}
        self._schema_store = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None

    @property
    def store(self):
        store = self.app.state.store
        with self._guard:
            if self._schema_store is not store:
                with store.transaction() as db:
                    db.execute("""CREATE TABLE IF NOT EXISTS remix_generation_batches (
                        id TEXT PRIMARY KEY,user_id TEXT NOT NULL,remix_job_id TEXT NOT NULL,
                        request_id TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL,
                        UNIQUE(user_id,request_id))""")
                self._schema_store = store
        return store

    @property
    def cloud(self):
        return self.workbench.cloud

    @property
    def remix(self):
        return self.app.state.remix

    def _lock(self, user, jid):
        if hasattr(self.remix, "job_lock"):
            return self.remix.job_lock(user, jid)
        with self._guard:
            return self._locks.setdefault((user, jid), threading.RLock())

    def _owned(self, user, jid):
        job = self.remix.get(user, jid)
        if not job:
            raise _fail("not_found", "改编任务不存在或不属于当前账号", 404)
        return job

    @staticmethod
    def _editable(job):
        if job.get("status") == "running" or execution_pending(job):
            raise _fail("remix_busy", "视频正在制作，请等待原任务完成后再调整镜头", 409)

    def _workflow_guard(self, user, jid):
        workflow = getattr(self.app.state, "remix_workflow", None)
        if workflow is not None and workflow.pending(user, jid):
            raise _fail("workflow_busy", "分析、口播或视频制作仍在进行，请先查看当前进度", 409)

    def models(self, user):
        value = self.cloud.generation_models(user)
        return {"models": [item for item in value.get("models", [])
                           if item.get("modelCode") in MODEL_CODES and item.get("operation") in {"video_generate", "video_transform"}
                           and "video" in item.get("outputKinds", [])]}

    def _load(self, user, jid, batch_id):
        self._owned(user, jid)
        row = self.store.one("SELECT value FROM remix_generation_batches WHERE id=? AND user_id=? AND remix_job_id=?",
                             (batch_id, user, jid))
        if not row:
            raise _fail("not_found", "这组镜头不存在或不属于当前账号", 404)
        return json.loads(row["value"])

    def _write(self, user, batch):
        batch["updated_at"] = now()
        with self.store.transaction() as db:
            db.execute("UPDATE remix_generation_batches SET status=?,value=? WHERE id=? AND user_id=?",
                       (batch["status"], encoded(batch), batch["id"], user))

    def _public(self, batch, job):
        value = {key: batch[key] for key in ("id", "business_number", "request_id", "job_id", "model_code", "model_name",
                 "input_version", "status", "created_at", "updated_at", "confirmed_at", "started_at", "finished_at",
                 "elapsed_seconds", "quote", "accepted_points") if key in batch}
        value["plan_current"] = batch["_plan_digest"] == _plan_digest(job)
        if batch.get("_scenario"):
            value["scenario"] = {key: batch["_scenario"][key] for key in ("scenario", "recipe")}
        if batch.get("_replacement"):
            context = batch["_replacement"]
            assembly = context.get("assembly", {})
            value["replacement"] = {"mode": context["mode"], "part_count": len(context["windows"]),
                "source_duration": context["source"]["duration"], "selection": context["selection"],
                "assembly": {k: assembly[k] for k in ("status", "error", "started_at", "finished_at", "elapsed_seconds") if k in assembly}}
        value["shots"] = []
        for shot in batch["shots"]:
            item = {key: shot[key] for key in ("id", "model_code", "prompt", "duration_seconds", "parameters", "status",
                    "points", "request_id", "job_id", "created_at", "submitted_at", "started_at", "finished_at",
                    "elapsed_seconds", "error", "local_asset_id") if key in shot}
            billing = ((shot.get("_job") or {}).get("result") or {}).get("billing")
            if billing:
                item["billing"] = public_billing(billing)
            execution = (shot.get("_job") or {}).get("execution")
            if execution:
                from .task_timing import public_execution
                item["execution"] = public_execution(execution)
            if shot.get("_result"):
                result = shot["_result"]
                item["result"] = {key: result[key] for key in ("mime", "size", "sha256", "duration", "width", "height")}
                item["file_url"] = f"/api/remix/jobs/{batch['job_id']}/generation/batches/{batch['id']}/shots/{shot['id']}/file"
            value["shots"].append(item)
        return value

    def get(self, user, jid):
        job = self._owned(user, jid)
        rows = self.store.all("SELECT value FROM remix_generation_batches WHERE user_id=? AND remix_job_id=? ORDER BY rowid DESC LIMIT 100",
                              (user, jid))
        history = [self._public(json.loads(row["value"]), job) for row in rows]
        current = next((batch for batch in history if batch["id"] == job.get("generation_batch_id")), None)
        try:
            available = self.cloud.balance(user)["available"]
        except CloudMediaError:
            available = None
        return {"batch": current, "history": history, "available_points": available, "job_version": job["version"]}

    def pending(self, user, jid):
        self._owned(user, jid)
        return bool(self.store.one("SELECT 1 FROM remix_generation_batches WHERE user_id=? AND remix_job_id=? AND status IN ('queued','running','attention')",
                                   (user, jid)))

    def _directory(self, jid, batch_id):
        # Job and batch identifiers originate from owned database rows, never paths supplied by the client.
        root = self.remix.root.resolve()
        directory = (root / jid / "generated" / batch_id).resolve()
        if not directory.is_relative_to(root):
            raise _fail("invalid_asset", "无法保存镜头文件，请重新创建任务", 409)
        return directory

    def _probe(self, user, path):
        config = load_config(self.store, user)
        probe = getattr(getattr(self.app.state, "media", None), "probe", probe_media)
        return probe(str(path), config["ffprobe"])

    def _snapshot(self, user, asset_id, slot):
        row = self.store.one("SELECT value FROM media_assets WHERE id=? AND user_id=?", (asset_id, user))
        if not row and slot.get("kind") == "image" and self.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_assets'"):
            row = self.store.one("SELECT value FROM production_assets WHERE id=? AND user_id=?", (asset_id, user))
        if not row and self.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='remix_replacement_inputs'"):
            row = self.store.one("SELECT value FROM remix_replacement_inputs WHERE id=? AND user_id=?", (asset_id, user))
        if not row:
            raise _fail("not_found", "参考素材不存在或不属于当前账号", 404)
        asset = json.loads(row["value"])
        kind = slot.get("kind")
        if kind not in _KINDS or asset.get("kind") not in _KINDS[kind]:
            raise _fail("invalid_asset", "参考素材类型与所选位置不匹配")
        try:
            path = Path(asset["path"]).resolve(strict=True)
            stat = path.stat()
            limit = slot.get("max_size", 20 * 1024**2 if kind == "image" else 200 * 1024**2)
            if type(limit) is not int or limit <= 0 or not path.is_file() or not 0 < stat.st_size <= limit:
                raise _fail("invalid_asset", "参考素材大小不符合所选模型要求")
            if ((asset.get("size") is not None and asset["size"] != stat.st_size)
                    or (asset.get("mtime_ns") is not None and asset["mtime_ns"] != stat.st_mtime_ns)):
                raise _fail("asset_changed", "参考素材已变化，请重新导入", 409)
            sha = _digest(path)
            after = path.stat()
            if after.st_size != stat.st_size or after.st_mtime_ns != stat.st_mtime_ns or asset.get("sha256", sha) != sha:
                raise _fail("asset_changed", "参考素材已变化，请重新导入", 409)
            duration = 0
            if kind == "image":
                from .photo_assets import inspect_portrait
                info = inspect_portrait(path)
                mime = info["mime"]
            else:
                info = self._probe(user, path)
                duration = info.get("duration", 0)
                if not info.get("has_video" if kind == "video" else "has_audio") or not math.isfinite(duration) or duration <= 0:
                    raise _fail("invalid_asset", "参考素材无法完整读取，请重新导入")
                if duration < slot.get("min_duration_seconds", 0) or duration > slot.get("max_duration_seconds", float("inf")):
                    raise _fail("invalid_duration", "参考素材时长不符合所选模型要求，请先裁选片段")
                mime = "video/mp4" if kind == "video" else "audio/mpeg"
            return {"id": asset_id, "version": asset.get("version", 1), "path": str(path), "sha256": sha,
                    "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "name": asset.get("name", "参考素材"),
                    "kind": kind, "mime": mime, "duration": duration, "_slot_schema": slot}
        except (OSError, KeyError, ValueError, TypeError):
            raise _fail("invalid_asset", "无法读取参考素材，请重新导入", 409) from None

    def _assets(self, user, model, shot):
        slots = {}
        for slot in model.get("assetSlots", []):
            if (not isinstance(slot, dict) or not isinstance(slot.get("slot"), str) or slot.get("kind") not in _KINDS
                    or slot["slot"] in slots or type(slot.get("min_count", 0)) is not int
                    or type(slot.get("max_count", 1)) is not int or not 0 <= slot.get("min_count", 0) <= slot.get("max_count", 1) <= 20
                    or ("max_size" in slot and (type(slot["max_size"]) is not int or slot["max_size"] <= 0))):
                raise _fail("model_unavailable", "当前模型参考素材设置不完整，请联系管理员", 409)
            for key in ("min_duration_seconds", "max_duration_seconds", "max_total_duration_seconds"):
                if key in slot and (type(slot[key]) not in {int, float} or not math.isfinite(slot[key]) or slot[key] < 0):
                    raise _fail("model_unavailable", "当前模型参考素材设置不完整，请联系管理员", 409)
            slots[slot["slot"]] = slot
        counts = {}
        result = []
        for asset in shot.assets:
            slot = slots.get(asset.slot)
            if slot is None:
                raise _fail("invalid_asset", "所选模型不支持这个参考素材位置")
            counts[asset.slot] = counts.get(asset.slot, 0) + 1
            source = self._snapshot(user, asset.asset_id, slot)
            result.append({"slot": asset.slot, "asset_id": asset.asset_id, "_source": source})
        for name, slot in slots.items():
            if not slot.get("min_count", 0) <= counts.get(name, 0) <= slot.get("max_count", 1):
                raise _fail("invalid_asset", "参考素材数量不符合所选模型要求")
            total = sum(item["_source"]["duration"] for item in result if item["slot"] == name)
            if total > slot.get("max_total_duration_seconds", float("inf")):
                raise _fail("invalid_duration", "参考素材合计时长超过模型限制，请减少或裁选片段")
        constraints = model["parameterSchema"].get("x-asset-constraints", {})
        minimum = constraints.get("min_total", 1 if "multimodal" in model["modelCode"] else 0)
        if len(result) < minimum:
            raise _fail("invalid_asset", "请选择至少一份参考素材")
        if constraints.get("visual_required_for_audio") and any(item["_source"]["kind"] == "audio" for item in result) and not any(
                item["_source"]["kind"] in {"image", "video"} for item in result):
            raise _fail("invalid_asset", "参考声音需要搭配参考图片或视频")
        return result

    def _verify_inputs(self, user, batch, *, require_current=True):
        job = self._owned(user, batch["job_id"])
        self._editable(job)
        self._workflow_guard(user, batch["job_id"])
        if batch["_plan_digest"] != _plan_digest(job) or (require_current and job.get("generation_batch_id") != batch["id"]):
            raise _fail("plan_changed", "改编方案已变化，请重新确认需要生成的镜头", 409)
        if batch.get("_scenario"):
            self.app.state.replica.verify(user, batch["_scenario"])
        if batch.get("_replacement"):
            from .remix_replacement_media import owned_asset
            context = batch["_replacement"]
            if _digest(self.remix.root / batch["job_id"] / "reference.mp4") != context["source"]["sha256"]:
                raise _fail("reference_changed", "参考视频已变化，请重新选择", 409)
            for expected in context["selected_sources"]:
                actual = owned_asset(self.store, user, expected["id"], product=expected["product"])
                if any(actual.get(k) != expected[k] for k in ("id", "version", "sha256")):
                    raise _fail("asset_changed", "所选形象或商品已变化，请重新确认", 409)
        for shot in batch["shots"]:
            for asset in shot["_assets"]:
                source = asset["_source"]
                current = self._snapshot(user, source["id"], source["_slot_schema"])
                if any(current.get(key) != source.get(key) for key in ("version", "sha256", "size")):
                    raise _fail("asset_changed", "参考素材已变化，请重新确认镜头生成", 409)
                frozen = asset.get("_frozen_path")
                if frozen and (not Path(frozen).is_file() or Path(frozen).stat().st_size != source["size"] or _digest(Path(frozen)) != source["sha256"]):
                    raise _fail("asset_changed", "保存的参考素材不完整，请重新准备镜头", 409)

    def _quote_state(self, user, jid, expected):
        # get() follows the job's current pointer. Never answer a retry of A with B's quote.
        state = self.get(user, jid)
        current = state["batch"]
        if (not current or current["id"] != expected["id"]
                or current.get("request_id") != expected["request_id"] or not current["plan_current"]):
            raise _fail("plan_changed", "当前方案或报价已变化，请刷新并核对原任务", 409)
        return state

    def prepare_quote(self, user, jid, body, *, replacement=None, scenario=None):
        body = GenerationQuoteInput.model_validate(body) if isinstance(body, dict) else body
        payload = encoded(body.model_dump())
        if len(payload.encode()) > 512 * 1024:
            raise _fail("invalid_request", "镜头内容过长，请减少镜头或缩短描述")
        with self._lock(user, jid):
            job = self._owned(user, jid)
            self._editable(job)
            self._workflow_guard(user, jid)
            prior = self.store.one("SELECT remix_job_id,payload,value FROM remix_generation_batches WHERE user_id=? AND request_id=?",
                                   (user, body.request_id))
            if prior:
                if prior["remix_job_id"] != jid or prior["payload"] != payload:
                    raise _fail("idempotency_conflict", "内容已变化，请重新确认本次生成", 409)
                batch = json.loads(prior["value"])
                if batch["status"] != "preparing":
                    return self._quote_state(user, jid, batch)
            else:
                from . import hypit_retirement as retirement
                if retirement.read_only(job):
                    raise _fail(retirement.CODE, retirement.MESSAGE, 409)
                if job["version"] != body.expected_version:
                    raise _fail("version_conflict", "任务已变化，请重新读取后确认", 409)
                if self.pending(user, jid):
                    raise _fail("generation_pending", "已有镜头正在生成或等待核对，请先查看原任务", 409)
                if replacement is None and scenario is None and (not job.get("own_script") or not job.get("svml")):
                    raise _fail("plan_required", "请先保存改编方案，再生成所需镜头", 409)
                model = next((item for item in self.models(user)["models"] if item["modelCode"] == body.model_code), None)
                if not model or not model.get("enabled"):
                    raise _fail("model_unavailable", "所选视频模型尚未开放，请联系管理员", 409)
                bid = str(uuid.uuid4())
                batch = {"id": bid, "job_id": jid, "request_id": body.request_id, "model_code": body.model_code,
                         "operation": model.get("operation", "video_generate"),
                         "model_name": model.get("name", body.model_code), "input_version": body.expected_version,
                         "_plan_digest": _plan_digest(job), "status": "preparing", "created_at": now(), "updated_at": now(),
                         "shots": [{"id": shot.id, "model_code": body.model_code, "prompt": shot.prompt,
                                    "duration_seconds": shot.duration_seconds, "parameters": _parameters(model, shot),
                                    "_assets": self._assets(user, model, shot), "status": "quoted", "created_at": now(),
                                    "request_id": "remix-" + bid + "-" + str(index)} for index, shot in enumerate(body.shots)]}
                if replacement is not None:
                    if model.get("operation") != "video_transform" or body.model_code not in EDIT_MODELS:
                        raise _fail("invalid_request", "请选择可用的视频替换方式")
                    batch["_replacement"] = deepcopy(replacement)
                    for shot in batch["shots"]:
                        sources = [a["_source"] for a in shot["_assets"] if a["_source"]["kind"] == "video"]
                        if len(sources) != 1 or abs(sources[0]["duration"] - shot["duration_seconds"]) > .05:
                            raise _fail("invalid_duration", "参考片段时长已变化，请重新准备")
                if scenario is not None:
                    if not job.get("replica") or body.model_code not in SCENARIO_MODELS:
                        raise _fail("invalid_request", "请选择当前场景支持的制作方式")
                    batch["_scenario"] = deepcopy(scenario)
                with self.store.transaction() as db:
                    latest = db.execute("SELECT value FROM remix_jobs WHERE id=? AND user_id=?", (jid, user)).fetchone()
                    latest = json.loads(latest["value"]) if latest else None
                    if latest is None or latest["version"] != body.expected_version or _plan_digest(latest) != batch["_plan_digest"]:
                        raise _fail("version_conflict", "任务已变化，请重新读取后确认", 409)
                    self._editable(latest)
                    from .business_number_store import assign_number
                    assign_number(db, "remix_generation_batches", user, batch)
                    db.execute("INSERT INTO remix_generation_batches VALUES(?,?,?,?,?,?,?)",
                               (bid, user, jid, body.request_id, payload, batch["status"], encoded(batch)))
                    latest.update(generation_batch_id=bid, version=latest["version"] + 1, updated_at=now())
                    db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?", (encoded(latest), jid, user))
            self._verify_inputs(user, batch)
            directory = self._directory(jid, batch["id"])
            for shot in batch["shots"]:
                remote_assets = []
                for index, asset in enumerate(shot["_assets"]):
                    source = asset["_source"]
                    if not asset.get("_frozen_path"):
                        suffix = Path(source["path"]).suffix.lower()
                        target = directory / "references" / (shot["id"] + "-" + str(index) + suffix)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        temp = target.with_suffix(target.suffix + ".partial")
                        shutil.copyfile(source["path"], temp)
                        if temp.stat().st_size != source["size"] or _digest(temp) != source["sha256"]:
                            raise _fail("asset_changed", "参考素材在准备时发生变化，请重新导入", 409)
                        temp.replace(target)
                        asset["_frozen_path"] = str(target)
                        self._write(user, batch)
                    if not asset.get("_remote"):
                        asset["_remote"] = self.cloud.register_asset(user, "remix-ref-" + source["sha256"], Path(asset["_frozen_path"]),
                                                                       source["kind"], source["name"])
                        if asset["_remote"].get("sha256") != source["sha256"] or asset["_remote"].get("size") != source["size"]:
                            raise _fail("asset_changed", "上传的参考素材不完整，请重新准备镜头", 409)
                        self._write(user, batch)
                    remote_assets.append({"slot": asset["slot"], "assetId": asset["_remote"]["id"]})
                if "_quote" not in shot:
                    self._verify_inputs(user, batch)
                    quote = self.cloud.generation_quote(user, batch["model_code"], shot["parameters"], remote_assets, shot["request_id"] + "-quote")
                    if quote.get("operation") != batch.get("operation", "video_generate"):
                        raise _fail("invalid_quote", "生成服务与所选视频模型不一致，请联系管理员", 502)
                    shot["_quote"] = quote
                    shot["points"] = _points(quote["points"])
                    self._write(user, batch)
            total = sum((Decimal(shot["points"]) for shot in batch["shots"]), Decimal(0))
            expires = min((shot["_quote"]["expiresAt"] for shot in batch["shots"]), key=lambda value: _stamp(value) or datetime.min.replace(tzinfo=timezone.utc))
            batch["quote"] = {"id": batch["id"], "operation": batch.get("operation", "video_generate"), "points": _points(str(total)),
                              "expiresAt": expires, "billing": {"mode": "actual_cost_v1"},
                              "workbuddy": any(shot["_quote"].get("workbuddy") for shot in batch["shots"])}
            if any(shot["_quote"].get("billing", {}).get("reservationMode") == "initial_hold_v1" for shot in batch["shots"]):
                batch["quote"]["billing"]["reservationMode"] = "initial_hold_v1"
            batch["status"] = "quoted"
            self._write(user, batch)
            return self._quote_state(user, jid, batch)

    def submit(self, user, jid, batch_id, accepted_points):
        with self._lock(user, jid):
            batch = self._load(user, jid, batch_id)
            self._workflow_guard(user, jid)
            if _points(accepted_points) != _points((batch.get("quote") or {}).get("points")):
                raise _fail("quote_amount_mismatch", "确认积分与预计积分不一致，请重新确认", 409)
            if batch.get("confirmed_at"):
                return self.get(user, jid)
            from . import hypit_retirement as retirement
            if retirement.read_only(self._owned(user, jid)):
                raise _fail(retirement.CODE, retirement.MESSAGE, 409)
            if batch["status"] != "quoted":
                raise _fail("invalid_state", "这组镜头尚未准备好，请重新确认", 409)
            for shot in batch["shots"]:
                expires = _stamp(shot["_quote"].get("expiresAt"))
                if not expires or expires <= datetime.now(timezone.utc):
                    raise _fail("quote_expired", "预计积分已过期，请重新确认镜头生成", 409)
            self._verify_inputs(user, batch)
            self.cloud._headers(user)
            batch.update(status="queued", confirmed_at=now(), accepted_points=_points(accepted_points))
            for shot in batch["shots"]:
                shot["status"] = "queued"
            self._write(user, batch)
        self._wake.set()
        return self.get(user, jid)

    def _status(self, batch):
        states = [shot["status"] for shot in batch["shots"]]
        if "unknown" in states:
            batch["status"] = "attention"
        elif any(status in _PENDING for status in states):
            batch["status"] = "running"
        elif all(status == "succeeded" for status in states):
            batch["status"] = "succeeded"
        elif "succeeded" in states:
            batch["status"] = "partial"
        elif all(status == "cancelled" for status in states):
            batch["status"] = "cancelled"
        else:
            batch["status"] = "failed"
        if batch["status"] in {"succeeded", "partial", "failed", "cancelled"}:
            batch.setdefault("finished_at", now())
            started = _stamp(batch.get("started_at") or batch.get("confirmed_at"))
            if started:
                batch["elapsed_seconds"] = max(0, round((_stamp(batch["finished_at"]) - started).total_seconds(), 3))
        batch["_needs_refresh"] = any((((shot.get("_job") or {}).get("result") or {}).get("billing") or {}).get("status")
                                     in {"awaiting_cost", "awaiting_funds"} for shot in batch["shots"])
        if batch.get("_replacement") and batch["status"] == "succeeded":
            batch["_needs_refresh"] |= batch["_replacement"].get("assembly", {}).get("status", "queued") in {"queued", "running", "publishing"}

    def _result_file(self, user, batch, shot):
        result = shot.get("_result")
        target = self._directory(batch["job_id"], batch["id"]) / (shot["id"] + ".mp4")
        if not result or str(target) != result.get("_path") or not target.is_file() or target.stat().st_size != result["size"] or _digest(target) != result["sha256"]:
            raise _fail("result_unavailable", "镜头文件不完整，请重新查询原生成任务", 409)
        return target

    def _archive(self, user, batch, shot, job):
        items = (job.get("result") or {}).get("items") or []
        videos = [item for item in items if item.get("kind") == "video"]
        if not videos:
            return
        item = min(videos, key=lambda value: value["index"])
        if item.get("mime") != "video/mp4":
            raise _fail("invalid_result", "模型返回的视频格式暂不支持，请联系管理员", 502)
        previous = shot.get("_result")
        if previous and any(previous.get(key) != item.get(key) for key in ("sha256", "size", "mime")):
            raise _fail("result_changed", "原镜头内容发生变化，请联系管理员核对", 409)
        if previous:
            try:
                self._result_file(user, batch, shot)
                return
            except CloudMediaError:
                pass
        target = self._directory(batch["job_id"], batch["id"]) / (shot["id"] + ".mp4")

        def validate(path):
            info = self._probe(user, path)
            if (not info.get("has_video") or info.get("duration", 0) <= 0 or info.get("width", 0) <= 0 or info.get("height", 0) <= 0
                    or any(key in item and item[key] != info.get(key) for key in ("width", "height"))):
                raise _fail("invalid_result", "生成镜头无法完整读取，请重新查询原任务", 502)
            if "durationSeconds" in item and abs(float(item["durationSeconds"]) - info["duration"]) > max(.1, info["duration"] * .02):
                raise _fail("invalid_result", "生成镜头时长与记录不一致，请联系管理员核对", 502)
            return info

        path = self.cloud.download_result(user, item["assetId"], target, expected_sha256=item["sha256"],
                                          expected_size=item["size"], expected_mime=item["mime"], validate_media=validate,
                                          cancel_event=self._stop)
        info = validate(path)
        result = {key: item[key] for key in ("mime", "size", "sha256")}
        result.update(duration=info["duration"], width=info["width"], height=info["height"],
                      has_audio=info.get("has_audio", False), _path=str(path), _asset_id=item["assetId"])
        local_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "remix-shot/" + user + "/" + batch["id"] + "/" + shot["id"]))
        asset = {"id": local_id, "version": 1, "kind": "reference_video", "name": "生成镜头 " + shot["id"],
                 "path": str(path), "size": result["size"], "sha256": result["sha256"], "mtime_ns": path.stat().st_mtime_ns,
                 "duration": info["duration"], "width": info["width"], "height": info["height"], "has_video": True,
                 "has_audio": info.get("has_audio", False), "created_at": now(), "updated_at": now(),
                 "source": {"kind": "remix_generation", "job_id": batch["job_id"], "batch_id": batch["id"],
                            "shot_id": shot["id"], "cloud_job_id": job["id"], "model_code": batch["model_code"]}}
        with self.store.transaction() as db:
            existing = db.execute("SELECT user_id,value FROM media_assets WHERE id=?", (local_id,)).fetchone()
            if existing and existing["user_id"] != user:
                raise _fail("result_mismatch", "镜头保存位置需要核对，请联系管理员", 409)
            if existing:
                asset["created_at"] = json.loads(existing["value"])["created_at"]
            db.execute("INSERT INTO media_assets VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                       (local_id, user, encoded(asset)))
        shot.update(_result=result, local_asset_id=local_id)
        self._write(user, batch)

    def _apply_job(self, user, batch, shot, job):
        if job.get("requestId") != shot["request_id"] or job.get("operation") != batch.get("operation", "video_generate") or _points(job.get("points")) != shot["points"]:
            raise _fail("result_mismatch", "生成记录与本次镜头不一致，请联系管理员核对", 502)
        if shot.get("job_id") and shot["job_id"] != job.get("id"):
            raise _fail("result_mismatch", "原镜头对应的任务发生变化，请联系管理员核对", 502)
        model = (job.get("result") or {}).get("modelCode")
        if model is not None and model != batch["model_code"]:
            raise _fail("result_mismatch", "生成记录中的模型发生变化，请联系管理员核对", 502)
        shot.update(_job=job, job_id=job["id"])
        shot.pop("error", None)
        self._archive(user, batch, shot, job)
        if shot.get("_result") and job["status"] in {"succeeded", "reconciliation_required"}:
            shot["status"] = "succeeded"
        elif job["status"] == "failed":
            shot.update(status="failed", error=job.get("error") or {"code": "generation_failed", "message": "镜头未生成，请调整描述后重试"})
        elif job["status"] == "succeeded":
            raise _fail("result_missing", "镜头正在保存，请稍后查询原任务", 502)
        else:
            shot["status"] = "unknown" if job["status"] == "reconciliation_required" else "running"
        if shot["status"] in {"succeeded", "failed"}:
            shot.setdefault("finished_at", now())
            if shot.get("started_at"):
                shot["elapsed_seconds"] = max(0, round((_stamp(shot["finished_at"]) - _stamp(shot["started_at"])).total_seconds(), 3))

    def process_batch(self, user, jid, batch_id, *, recover=False, max_new_submissions=1):
        retry_assembly = recover
        with self._lock(user, jid):
            batch = self._load(user, jid, batch_id)
            if not batch.get("confirmed_at"):
                return self._public(batch, self._owned(user, jid))
            self.cloud._headers(user)
            blocked = False
            submitted = 0
            for shot in batch["shots"]:
                if self._stop.is_set():
                    break
                billing = ((shot.get("_job") or {}).get("result") or {}).get("billing") or {}
                if shot["status"] not in _PENDING and not (shot["status"] == "succeeded" and billing.get("status") in {"awaiting_cost", "awaiting_funds"}):
                    continue
                if shot["status"] == "queued" and (blocked or submitted >= max_new_submissions):
                    continue
                try:
                    if shot.get("job_id"):
                        job = self.cloud.get_job(user, shot["job_id"])
                    elif shot["status"] in {"submitting", "unknown"}:
                        if recover:
                            state = self.cloud.request_state(user, shot["request_id"])
                            if state and not state["input_validated"] and not state["submission_started"]:
                                self._verify_inputs(user, batch)
                                self.cloud.mark_intent_validated(user, shot["request_id"])
                            job = self.cloud.recover_submission(user, shot["request_id"])
                            recover = False
                        else:
                            job = next((item for item in self.cloud.list_jobs(user) if item["requestId"] == shot["request_id"]), None)
                            if job is None:
                                shot["status"] = "unknown"
                                blocked = True
                                continue
                    else:
                        self._verify_inputs(user, batch)
                        state = self.cloud.reserve_submission_intent(user, shot["_quote"]["id"], shot["points"], shot["request_id"])
                        shot.update(status="submitting", submitted_at=shot.get("submitted_at") or now(), started_at=shot.get("started_at") or now())
                        batch.setdefault("started_at", now())
                        self._write(user, batch)
                        if not state["input_validated"]:
                            self.cloud.mark_intent_validated(user, shot["request_id"])
                        submitted += 1
                        job = self.cloud.submit_job(user, shot["_quote"]["id"], shot["points"], shot["request_id"])
                    self._apply_job(user, batch, shot, job)
                except (CloudMediaError, MediaFailure, OSError) as exc:
                    if not isinstance(exc, (CloudMediaError, MediaFailure)):
                        exc = _fail("result_unavailable", "镜头尚未保存到本机，请检查磁盘后查询原任务", 409)
                    shot["error"] = {"code": exc.code, "message": exc.message}
                    state = self.cloud.request_state(user, shot["request_id"])
                    if shot.get("job_id") or getattr(exc, "uncertain", False) or isinstance(exc, CloudUnavailableError):
                        shot["status"] = "unknown" if shot.get("job_id") or state else "queued"
                        blocked = True
                    elif shot["status"] in {"submitting", "unknown"}:
                        shot["status"] = "failed" if state and state["status"] == "rejected" else "unknown"
                        blocked = shot["status"] == "unknown"
                    else:
                        shot["status"] = "cancelled" if exc.code in {"plan_changed", "asset_changed", "remix_busy"} else "failed"
                self._status(batch)
                self._write(user, batch)
            self._status(batch)
            self._write(user, batch)
            if batch.get("_replacement") and batch["status"] == "succeeded":
                from .remix_replacement_assembly import assemble
                assemble(self, user, batch, retry=retry_assembly)
            return self._public(batch, self._owned(user, jid))

    def recover(self, user, jid, batch_id):
        with self._lock(user, jid):
            batch = self._load(user, jid, batch_id)
            self._editable(self._owned(user, jid))
            self._workflow_guard(user, jid)
            if not batch.get("confirmed_at"):
                if batch["status"] == "quoted":
                    # Holding the exact same lock as submit makes this a durable
                    # cancellation, including a delayed request still in flight.
                    # A read of a quoted batch alone cannot prove non-submission.
                    batch["status"] = "cancelled"
                    for shot in batch["shots"]:
                        shot["status"] = "cancelled"
                    self._status(batch)
                    self._write(user, batch)
                    return self.get(user, jid)
                if batch["status"] == "cancelled":
                    return self.get(user, jid)
                raise _fail("confirmation_required", "请先确认本次预计积分再生成镜头", 409)
        self.process_batch(user, jid, batch_id, recover=True)
        self._wake.set()
        return self.get(user, jid)

    def completed_assets(self, user, jid, batch_id):
        batch = self._load(user, jid, batch_id)
        if batch["_plan_digest"] != _plan_digest(self._owned(user, jid)):
            raise _fail("plan_changed", "改编方案已变化，请为当前方案重新选择生成镜头", 409)
        assets = []
        for shot in batch["shots"]:
            if shot["status"] != "succeeded":
                continue
            path = self._result_file(user, batch, shot)
            result = shot["_result"]
            assets.append({"id": shot["local_asset_id"], "shot_id": shot["id"], "path": str(path),
                           **{key: result[key] for key in ("sha256", "size", "mime", "duration", "width", "height", "has_audio")},
                           "cloud_job_id": shot["job_id"], "model_code": batch["model_code"]})
        return assets

    def file(self, user, jid, batch_id, shot_id):
        batch = self._load(user, jid, batch_id)
        shot = next((item for item in batch["shots"] if item["id"] == shot_id), None)
        if shot is None:
            raise _fail("not_found", "这个镜头不存在或尚未生成", 404)
        return self._result_file(user, batch, shot)

    def start(self):
        with self._guard:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="remix-generation", daemon=True)
            self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                rows = self.store.all("SELECT id,user_id,remix_job_id,status,value FROM remix_generation_batches WHERE status IN ('queued','running','attention','succeeded','partial')")
                for row in rows:
                    if self._stop.is_set():
                        break
                    if row["status"] in {"succeeded", "partial"} and not json.loads(row["value"]).get("_needs_refresh"):
                        continue
                    try:
                        self.process_batch(row["user_id"], row["remix_job_id"], row["id"])
                    except Exception:
                        # Persistent original keys survive sign-out and transient errors.
                        continue
            except Exception:
                pass
            self._wake.wait(self.poll_interval)

    def shutdown(self, timeout=40):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
        return self._thread is None or not self._thread.is_alive()


def create_remix_generation_router(app, authenticated, error):
    router = APIRouter(prefix="/api/remix")
    helper = RemixGeneration(app)
    app.state.remix_generation = helper

    def user(auth):
        return str(auth["user"]["id"])

    def run(action):
        try:
            return action()
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from None

    @router.get("/generation/models")
    def models(auth=Depends(authenticated)):
        return run(lambda: helper.models(user(auth)))

    @router.get("/jobs/{jid}/generation")
    def get(jid: str, auth=Depends(authenticated)):
        return run(lambda: helper.get(user(auth), jid))

    @router.post("/jobs/{jid}/generation/quotes")
    def quote(jid: str, body: GenerationQuoteInput, auth=Depends(authenticated)):
        return run(lambda: helper.prepare_quote(user(auth), jid, body))

    @router.post("/jobs/{jid}/generation/submit")
    def submit(jid: str, body: GenerationSubmitInput, auth=Depends(authenticated)):
        return run(lambda: helper.submit(user(auth), jid, body.batch_id, body.accepted_points))

    @router.post("/jobs/{jid}/generation/recover")
    def recover(jid: str, body: GenerationRecoverInput, auth=Depends(authenticated)):
        return run(lambda: helper.recover(user(auth), jid, body.batch_id))

    @file_route(router, app, "/jobs/{jid}/generation/batches/{batch_id}/shots/{shot_id}/file")
    def file(jid: str, batch_id: str, shot_id: str, auth=Depends(authenticated)):
        path = run(lambda: helper.file(user(auth), jid, batch_id, shot_id))
        return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, no-store"})

    return router
