"""Durable, account-owned portrait scenes using the shared paid cloud service.

Quotes never start generation. A confirmed batch retains each original quote
and request key across restarts. Unknown submissions are queried automatically;
only explicit recovery may replay an original idempotent Admin request.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import threading
from typing import Literal
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import Field, field_validator, model_validator
from PIL import Image, ImageOps

from .cloud_media import CloudMediaError, CloudUnavailableError, _points
from .cloud_workbench import CloudWorkbench, _digest
from .ip_profile import StrictInput, encoded
from .local_files import file_route
from .media import now
from .media_runner import MediaFailure
from .photo_assets import inspect_portrait


# Compatibility for persisted batches created before server-owned routing only.
MODEL_CODE = "rh-gpt-image-2-edit"
_PENDING = {"queued", "submitting", "running", "unknown"}
_RATIOS = ("9:16", "16:9", "3:4", "4:3", "1:1", "2:3", "3:2")


def _fail(code: str, message: str, status: int = 400) -> CloudMediaError:
    return CloudMediaError(code, message, status)


class SceneInput(StrictInput):
    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=150)
    prompt: str = Field(default="", max_length=20000)
    outfit_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    outfit_revision: int | None = Field(default=None, ge=1)
    scene_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    scene_revision: int | None = Field(default=None, ge=1)
    personal_scene_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    personal_scene_revision: int | None = Field(default=None, ge=1)
    personal_outfit_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    personal_outfit_revision: int | None = Field(default=None, ge=1)

    @field_validator("name")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("cannot be blank")
        return value.strip()

    @field_validator("prompt")
    @classmethod
    def strip_prompt(cls, value: str) -> str:
        return value.strip()


class SceneQuoteInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    source_asset_id: str = Field(min_length=1, max_length=256)
    scenes: list[SceneInput] = Field(min_length=1, max_length=6)
    aspect_ratio: Literal["9:16", "16:9", "3:4", "4:3", "1:1", "2:3", "3:2"] = "9:16"
    catalog_revision: int | None = Field(default=None, ge=1)
    gender: Literal["preserve", "male", "female"] | None = None
    source_pose: Literal["seated", "standing", "identity"] | None = None
    target_pose: Literal["seated", "standing"] | None = None
    pose_mode: Literal["preserve", "recompose"] | None = None

    @field_validator("request_id", "source_asset_id")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("cannot be blank")
        return value

    @model_validator(mode="after")
    def unique_scenes(self):
        if self.gender is not None and self.catalog_revision is None:
            raise ValueError("gender requires a catalog")
        pose_fields = (self.source_pose, self.target_pose, self.pose_mode)
        if any(value is not None for value in pose_fields):
            if not all(value is not None for value in pose_fields) or self.catalog_revision is None or self.aspect_ratio not in {"16:9", "9:16"}:
                raise ValueError("portrait pose fields must be complete and use a catalog")
            if self.pose_mode == "preserve" and self.source_pose != self.target_pose:
                raise ValueError("preserved source pose must match target; explicitly choose recomposition otherwise")
        if len({scene.id for scene in self.scenes}) != len(self.scenes):
            raise ValueError("scene IDs must be unique")
        for scene in self.scenes:
            if (scene.personal_outfit_id is None) != (scene.personal_outfit_revision is None) or scene.personal_outfit_id and scene.outfit_id:
                raise ValueError("personal outfit needs a version and excludes a catalog outfit")
            if scene.personal_outfit_id and self.catalog_revision is None:
                raise ValueError("personal outfit requires a catalog")
            if self.catalog_revision is None:
                if not scene.prompt.strip() or any(getattr(scene, field) is not None for field in
                                                 ("outfit_id", "outfit_revision", "scene_id", "scene_revision", "personal_scene_id", "personal_scene_revision")):
                    raise ValueError("legacy scenes require prompt; catalog selections require catalog_revision")
            elif (scene.outfit_id is None) != (scene.outfit_revision is None) or (scene.scene_id is None) != (scene.scene_revision is None):
                raise ValueError("catalog selection and revision must be supplied together")
            elif (scene.personal_scene_id is None) != (scene.personal_scene_revision is None) or scene.personal_scene_id and scene.scene_id:
                raise ValueError("personal background needs its version and excludes a catalog scene")
            elif scene.personal_scene_id and not all(value is not None for value in pose_fields):
                raise ValueError("personal background quotes require an explicit portrait pose policy")
            elif scene.outfit_id is None and scene.personal_outfit_id is None and scene.scene_id is None and scene.personal_scene_id is None and not scene.prompt.strip() and self.pose_mode != "recompose":
                raise ValueError("unchanged portrait does not need generation")
            if self.catalog_revision is not None and len(scene.prompt) > 2000:
                raise ValueError("catalog supplementary instructions cannot exceed 2000 characters")
        return self


class SceneSubmitInput(StrictInput):
    accepted_points: str | int | float

    @field_validator("accepted_points")
    @classmethod
    def valid_points(cls, value):
        try:
            return _points(value)
        except CloudMediaError:
            raise ValueError("points must be a finite nonnegative decimal") from None


class SceneSaveItem(StrictInput):
    scene_id: str = Field(min_length=1, max_length=80)
    index: int = Field(ge=0, le=99)
    name: str | None = Field(default=None, min_length=1, max_length=150)

    @field_validator("name")
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("cannot be blank")
        return value.strip() if value else value


class SceneSaveInput(StrictInput):
    items: list[SceneSaveItem] = Field(min_length=1, max_length=100)


class SceneCancelInput(StrictInput):
    only_unconfirmed: bool = False


class AvatarScenes:
    """One persistent batch scheduler; cloud jobs own paid task execution."""

    def __init__(self, app, *, poll_interval: float = 5):
        self.app = app
        self.poll_interval = poll_interval
        self._schema_store = None
        self._guard = threading.RLock()
        self._locks: dict[tuple[str, str], threading.RLock] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.workbench = getattr(app.state, "cloud_workbench", None) or CloudWorkbench(app)

    @property
    def store(self):
        store = self.app.state.store
        with self._guard:
            if self._schema_store is not store:
                with store.transaction() as db:
                    db.execute("""CREATE TABLE IF NOT EXISTS avatar_scene_batches (
                        id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,
                        payload TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL,
                        UNIQUE(user_id,request_id))""")
                self._schema_store = store
        return store

    @property
    def cloud(self):
        return self.workbench.cloud

    def _lock(self, user: str, batch_id: str):
        with self._guard:
            return self._locks.setdefault((user, batch_id), threading.RLock())

    def _load(self, user: str, batch_id: str) -> dict:
        row = self.store.one("SELECT value FROM avatar_scene_batches WHERE id=? AND user_id=?", (batch_id, user))
        if not row:
            raise _fail("not_found", "这组形象不存在或不属于当前账号", 404)
        return json.loads(row["value"])

    def _write(self, user: str, batch: dict) -> None:
        batch["updated_at"] = now()
        with self.store.transaction() as db:
            db.execute("UPDATE avatar_scene_batches SET status=?,value=? WHERE id=? AND user_id=?",
                       (batch["status"], encoded(batch), batch["id"], user))

    @staticmethod
    def _public(batch: dict) -> dict:
        value = {key: val for key, val in batch.items() if not key.startswith("_")}
        value["scenes"] = []
        for scene in batch["scenes"]:
            visible = {key: val for key, val in scene.items() if not key.startswith("_")}
            visible["results"] = [{key: val for key, val in result.items() if not key.startswith("_")}
                                  for result in scene.get("results", [])]
            value["scenes"].append(visible)
        return value

    def capabilities(self, user: str) -> dict:
        return self.cloud.avatar_scene_capabilities(user)

    def _source(self, user: str, asset_id: str) -> dict:
        asset = self.workbench._asset(user, asset_id, {"avatar_image"})
        snapshot = self.workbench._snapshot(asset)
        try:
            inspect_portrait(Path(snapshot["path"]))
        except MediaFailure as exc:
            raise _fail(exc.code, exc.message) from None
        return snapshot

    def _verify_source(self, user: str, batch: dict) -> None:
        source = self._source(user, batch["source_asset_id"])
        expected = batch["_source"]
        if any(source.get(key) != expected.get(key) for key in ("id", "version", "sha256", "size")):
            raise _fail("asset_changed", "参考照片已变化，请重新选择照片并确认积分", 409)

    def reference_file(self, user: str, batch_id: str) -> Path:
        batch = self._load(user, batch_id)
        self._verify_source(user, batch)
        return Path(batch["_source"]["path"])

    def _upload_reference(self, user: str, batch: dict) -> dict:
        source = batch["_source"]
        path = Path(source["path"])
        info = inspect_portrait(path)
        local_id = source["id"]
        expected_sha = source["sha256"]
        expected_size = source["size"]
        if info["mime"] == "image/webp":
            # The model accepts JPG/PNG. Keep the user's original untouched and
            # prepare an account-owned PNG for this confirmed source version.
            directory = self.app.state.settings.data_dir / "avatar-scenes" / hashlib.sha256(user.encode()).hexdigest()[:24] / batch["id"]
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / "reference.png"
            with Image.open(path) as picture:
                ImageOps.exif_transpose(picture).convert("RGB").save(target, format="PNG")
            inspect_portrait(target)
            path = target
            local_id = "scene-ref-" + source["sha256"]
            expected_sha, expected_size = _digest(path), path.stat().st_size
        if expected_size > batch.get("_max_reference_bytes", 20 * 1024 * 1024):
            raise _fail("reference_too_large", "人物照片转换后超过当前生成服务支持的大小，请缩小图片后重试")
        uploaded = self.cloud.register_asset(user, local_id, path, "image", source["name"])
        self._verify_source(user, batch)
        if uploaded.get("sha256") != expected_sha or uploaded.get("size") != expected_size:
            raise _fail("asset_changed", "参考照片在上传时发生变化，请重新选择照片", 409)
        return uploaded

    def prepare_quote(self, user: str, body: SceneQuoteInput | dict) -> dict:
        body = SceneQuoteInput.model_validate(body) if isinstance(body, dict) else body
        # Keep byte-for-byte payload compatibility with persisted legacy quotes.
        wire = body.model_dump()
        for key in ("source_pose", "target_pose", "pose_mode", "gender"):
            if wire[key] is None:
                wire.pop(key)
        for scene in wire["scenes"]:
            for key in ("personal_scene_id", "personal_scene_revision", "personal_outfit_id", "personal_outfit_revision"):
                if scene[key] is None:
                    scene.pop(key)
        if body.catalog_revision is None:
            wire.pop("catalog_revision")
            for scene in wire["scenes"]:
                for key in ("outfit_id", "outfit_revision", "scene_id", "scene_revision"):
                    scene.pop(key)
        payload = encoded(wire)
        with self._lock(user, "quote:" + body.request_id):
            prior = self.store.one("SELECT payload,value FROM avatar_scene_batches WHERE user_id=? AND request_id=?",
                                   (user, body.request_id))
            if prior:
                if prior["payload"] != payload:
                    raise _fail("idempotency_conflict", "内容已变化，请重新确认本次生成", 409)
                batch = json.loads(prior["value"])
                if batch["status"] != "preparing":
                    if not batch.get("confirmed_at"):
                        for scene in batch["scenes"]:
                            self._require_total_estimate(scene.get("quote", {}))
                    return self._public(batch)
            else:
                resolved_scenes = []
                for scene in body.scenes:
                    resolved = scene.model_dump()
                    if body.catalog_revision is not None:
                        helper = getattr(self.app.state, "avatar_style_catalog", None)
                        if helper is None:
                            raise _fail("catalog_unavailable", "衣服和场景暂不可用，请刷新后重试", 503)
                        selected = helper.resolve(user, body.catalog_revision,
                                                  outfit_id=scene.outfit_id, outfit_revision=scene.outfit_revision,
                                                  scene_id=scene.scene_id, scene_revision=scene.scene_revision,
                                                  aspect_ratio=body.aspect_ratio, target_pose=body.target_pose)
                        resolved["_style"] = {"catalogRevision": body.catalog_revision,
                                              "outfitId": scene.outfit_id, "outfitRevision": scene.outfit_revision,
                                              "sceneId": scene.scene_id, "sceneRevision": scene.scene_revision,
                                              "instructions": scene.prompt.strip()}
                        if body.gender is not None:
                            resolved["_style"]["gender"] = body.gender
                        if scene.personal_outfit_id:
                            outfits = getattr(self.app.state, "avatar_outfits", None)
                            if outfits is None:
                                raise _fail("outfit_unavailable", "我的服装暂不可用，请刷新后重试", 503)
                            selected["outfits"] = outfits.selected(user, scene.personal_outfit_id, scene.personal_outfit_revision, body.aspect_ratio)
                            resolved["_style"].update(personalOutfitId=scene.personal_outfit_id, personalOutfitRevision=scene.personal_outfit_revision)
                        if body.target_pose:
                            resolved["_style"].update(targetPose=body.target_pose, sourcePose=body.source_pose, poseMode=body.pose_mode)
                        if scene.personal_scene_id:
                            personal = getattr(self.app.state, "avatar_backgrounds", None)
                            if personal is None:
                                raise _fail("background_unavailable", "我的背景暂不可用，请刷新后重试", 503)
                            selected["scenes"] = personal.selected(user, scene.personal_scene_id, scene.personal_scene_revision,
                                                                    body.aspect_ratio, body.target_pose)
                            resolved["_style"].update(personalSceneId=scene.personal_scene_id, personalSceneRevision=scene.personal_scene_revision)
                        resolved["style_snapshot"] = {"catalog_revision": body.catalog_revision,
                                                       "outfit": selected["outfits"], "scene": selected["scenes"]}
                    resolved_scenes.append(resolved)
                capability = self.capabilities(user)
                if (body.gender is not None or any(item.personal_outfit_id for item in body.scenes)) and capability.get("photo_studio_version", 0) < 1:
                    raise _fail("avatar_photo_upgrade_required", "服务端尚未支持性别设置和私人服装，请更新服务后重试", 409)
                if not capability["enabled"]:
                    raise _fail("model_unavailable", capability["unavailable_reason"], 409)
                if body.aspect_ratio not in capability["aspect_ratios"]:
                    raise _fail("invalid_request", "当前模型不支持所选画幅，请重新选择")
                source = self._source(user, body.source_asset_id)
                if source["size"] > capability["max_reference_bytes"]:
                    raise _fail("reference_too_large", "人物照片超过当前生成服务支持的大小，请缩小图片后重试")
                batch_id = str(uuid.uuid4())
                batch = {"id": batch_id, "request_id": body.request_id, "source_asset_id": body.source_asset_id,
                         "source_name": source["name"], "aspect_ratio": body.aspect_ratio,
                         "_generation_route": "avatar-scene-v1", "_max_reference_bytes": capability["max_reference_bytes"],
                         "status": "preparing", "created_at": now(), "updated_at": now(), "_source": source,
                         "scenes": [{**scene, "status": "quoted", "results": [],
                                     "_request_id": "scene-" + batch_id + "-" + str(index)}
                                    for index, scene in enumerate(resolved_scenes)]}
                if body.gender is not None:
                    batch["gender"] = body.gender
                if body.catalog_revision is not None:
                    batch["catalog_revision"] = body.catalog_revision
                if body.target_pose:
                    batch.update(source_pose=body.source_pose, target_pose=body.target_pose, pose_mode=body.pose_mode)
                with self.store.transaction() as db:
                    from .business_number_store import assign_number
                    assign_number(db, "avatar_scene_batches", user, batch)
                    db.execute("INSERT INTO avatar_scene_batches VALUES(?,?,?,?,?,?)",
                               (batch_id, user, body.request_id, payload, batch["status"], encoded(batch)))
            self._verify_source(user, batch)
            if not batch.get("_remote_source"):
                batch["_remote_source"] = self._upload_reference(user, batch)
                self._write(user, batch)
            for scene in batch["scenes"]:
                if "quote" in scene:
                    self._require_total_estimate(scene["quote"])
                    continue
                if batch.get("_generation_route") == "avatar-scene-v1":
                    quoted = self.cloud.avatar_scene_quote(
                        user, batch["_remote_source"]["id"], scene["prompt"], batch["aspect_ratio"],
                        scene["_request_id"] + "-quote", style=scene.get("_style"))
                else:
                    # Resume only the original protocol for pre-upgrade batches.
                    parameters = {"prompt": scene["prompt"], "aspectRatio": batch["aspect_ratio"],
                                  **batch.get("_parameter_defaults", {"resolution": "1k"})}
                    if scene.get("_style"):
                        parameters["avatarStyle"] = scene["_style"]
                    quoted = self.cloud.generation_quote(
                        user, batch.get("model_code", MODEL_CODE), parameters,
                        [{"slot": "imageUrls", "assetId": batch["_remote_source"]["id"]}],
                        scene["_request_id"] + "-quote")
                if quoted.get("operation") != "image_edit":
                    raise _fail("invalid_quote", "当前生成服务与所选模型不一致，请联系管理员", 502)
                self._require_total_estimate(quoted)
                scene["quote"] = quoted
                self._write(user, batch)
            points = sum((Decimal(_points(scene["quote"]["points"])) for scene in batch["scenes"]), Decimal(0))
            expires = min((scene["quote"]["expiresAt"] for scene in batch["scenes"]),
                          key=lambda value: datetime.fromisoformat(value.replace("Z", "+00:00")))
            batch["quote"] = {"id": batch["id"], "operation": "image_edit", "points": _points(str(points)),
                              "expiresAt": expires, "billing": {"mode": "actual_cost_v1"},
                              "workbuddy": any((s.get("quote") or {}).get("workbuddy") for s in batch["scenes"])}
            batch["status"] = "quoted"
            self._write(user, batch)
            return self._public(batch)

    @staticmethod
    def _require_total_estimate(quote: dict) -> None:
        # Scene images have no authorization for the unrelated video models'
        # one-point initial-hold exception. Never label that hold as an estimate.
        if (quote.get("billing") or {}).get("reservationMode") == "initial_hold_v1":
            raise _fail("avatar_style_pricing_unconfigured",
                        "场景生图尚未配置预计总费用，请联系管理员配置后重新确认；本次未开始生成或冻结积分", 409)

    @staticmethod
    def _unexpired(batch: dict) -> None:
        for scene in batch["scenes"]:
            try:
                due = datetime.fromisoformat(scene["quote"]["expiresAt"].replace("Z", "+00:00"))
                if due.tzinfo is None or due <= datetime.now(timezone.utc):
                    raise ValueError()
            except (ValueError, TypeError, KeyError):
                raise _fail("quote_expired", "预计积分已过期，请重新确认本次生成", 409) from None

    def submit(self, user: str, batch_id: str, accepted_points) -> dict:
        with self._lock(user, batch_id):
            batch = self._load(user, batch_id)
            if _points(accepted_points) != _points((batch.get("quote") or {}).get("points")):
                raise _fail("quote_amount_mismatch", "确认的积分与预计积分不一致，请重新确认", 409)
            if batch.get("confirmed_at"):
                return self._public(batch)
            for scene in batch["scenes"]:
                self._require_total_estimate(scene.get("quote", {}))
            if batch["status"] != "quoted":
                raise _fail("invalid_state", "这组形象当前无法提交，请重新确认", 409)
            self._unexpired(batch)
            self._verify_source(user, batch)
            self.cloud._headers(user)
            batch.update(confirmed_at=now(), accepted_points=_points(accepted_points), status="queued")
            for scene in batch["scenes"]:
                scene["status"] = "queued"
            self._write(user, batch)
        self._wake.set()
        return self._public(batch)

    def get(self, user: str, batch_id: str) -> dict:
        return self._public(self._load(user, batch_id))

    def list_batches(self, user: str) -> list[dict]:
        rows = self.store.all("SELECT value FROM avatar_scene_batches WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (user,))
        return [self._public(json.loads(row["value"])) for row in rows]

    def cancel(self, user: str, batch_id: str, *, only_unconfirmed: bool = False) -> dict:
        with self._lock(user, batch_id):
            batch = self._load(user, batch_id)
            if only_unconfirmed and batch.get("confirmed_at"):
                return self._public(batch)
            for scene in batch["scenes"]:
                if scene["status"] in {"quoted", "queued"}:
                    scene["status"] = "cancelled"
            batch["cancelled_at"] = now()
            self._status(batch)
            self._write(user, batch)
            return self._public(batch)

    @staticmethod
    def _status(batch: dict) -> None:
        batch["_needs_refresh"] = any(
            ((scene.get("job", {}).get("result") or {}).get("billing") or {}).get("status")
            in {"awaiting_cost", "awaiting_confirmation", "awaiting_funds"}
            for scene in batch["scenes"])
        states = [scene["status"] for scene in batch["scenes"]]
        if "unknown" in states:
            batch["status"] = "attention"
        elif any(state in _PENDING for state in states):
            batch["status"] = "running"
        elif all(state == "succeeded" for state in states):
            batch["status"] = "succeeded"
        elif "succeeded" in states:
            batch["status"] = "partial"
        elif all(state == "cancelled" for state in states):
            batch["status"] = "cancelled"
        else:
            batch["status"] = "failed"

    def _archive(self, user: str, batch: dict, scene: dict, job: dict) -> None:
        items = (job.get("result") or {}).get("items") or []
        if not isinstance(items, list) or len(items) > 100:
            raise _fail("invalid_result", "生成图片信息异常，请稍后重新查询", 502)
        for item in items:
            if not isinstance(item, dict) or item.get("kind") != "image":
                raise _fail("invalid_result", "生成结果不是可用图片，请联系管理员", 502)
            index = item.get("index")
            if type(index) is not int or not 0 <= index <= 99:
                raise _fail("invalid_result", "生成图片编号异常，请稍后重新查询", 502)
            previous = next((value for value in scene["results"] if value["index"] == index), None)
            if previous and any(previous.get(key) != item.get(key) for key in ("sha256", "size", "mime")):
                raise _fail("result_changed", "生成图片信息已变化，请联系管理员", 409)
            if previous:
                cached_path = Path(previous["_path"])
                if cached_path.is_file() and cached_path.stat().st_size == previous["size"] and _digest(cached_path) == previous["sha256"]:
                    continue
            suffix = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(item.get("mime"))
            if not suffix:
                raise _fail("invalid_result", "生成图片格式暂不支持，请联系管理员", 502)
            directory = self.app.state.settings.data_dir / "avatar-scenes" / hashlib.sha256(user.encode()).hexdigest()[:24] / batch["id"] / scene["id"]
            destination = directory / (str(index) + suffix)

            def validate(path):
                try:
                    info = inspect_portrait(path)
                except MediaFailure as exc:
                    raise _fail("invalid_result", exc.message, 502) from None
                if info["mime"] != item["mime"] or any(
                        key in item and info[key] != item[key] for key in ("width", "height")):
                    raise _fail("invalid_result", "生成图片尺寸或格式与记录不一致，请重新查询", 502)
                return info

            path = self.cloud.download_result(user, item["assetId"], destination,
                                              expected_sha256=item["sha256"], expected_size=item["size"],
                                              expected_mime=item["mime"], validate_media=validate,
                                              cancel_event=self._stop)
            info = validate(path)
            value = {key: item[key] for key in ("index", "mime", "size", "sha256")}
            value.update(width=info["width"], height=info["height"], _path=str(path), _asset_id=item["assetId"])
            if batch.get("target_pose"):
                expected_width, expected_height = map(int, batch["aspect_ratio"].split(":"))
                expected_ratio = expected_width / expected_height
                value["aspect_ratio_matches"] = abs(info["width"] / info["height"] - expected_ratio) / expected_ratio <= .01
            if previous:
                previous.update(value)
            else:
                scene["results"].append(value)
            self._write(user, batch)

    def _apply_job(self, user: str, batch: dict, scene: dict, job: dict) -> None:
        if (job.get("requestId") != scene["_request_id"] or job.get("operation") != "image_edit"
                or _points(job.get("points")) != _points(scene["quote"]["points"])):
            raise _fail("result_mismatch", "生成记录与本次内容不一致，请联系管理员", 502)
        scene["job"] = job
        scene.pop("error", None)
        self._archive(user, batch, scene, job)
        if any(result.get("aspect_ratio_matches") is False for result in scene["results"]):
            scene["error"] = {"code": "image_aspect_mismatch", "message": "供应商结果画幅与所选比例不一致，原图和费用记录已保留，本次不会自动重做。"}
        if scene["results"] and job["status"] in {"succeeded", "reconciliation_required"}:
            scene["status"] = "succeeded"
        elif job["status"] == "failed":
            scene["status"] = "failed"
            scene["error"] = job.get("error") or {"code": "generation_failed", "message": "图片未生成，请调整描述后重试"}
        elif job["status"] == "succeeded":
            raise _fail("result_missing", "图片正在保存，请稍后重新查询", 502)
        else:
            scene["status"] = "unknown" if job["status"] == "reconciliation_required" else "running"

    def process_batch(self, user: str, batch_id: str, *, recover: bool = False,
                      max_new_submissions: int | None = None) -> dict:
        """Run one durable pass; useful for startup recovery and deterministic tests."""
        with self._lock(user, batch_id):
            batch = self._load(user, batch_id)
            if not batch.get("confirmed_at"):
                return self._public(batch)
            self.cloud._headers(user)
            blocked = False
            new_submissions = 0
            for scene in batch["scenes"]:
                if self._stop.is_set():
                    break
                if scene["status"] not in _PENDING:
                    # Refresh unsettled billing without withholding finished images.
                    billing = (scene.get("job", {}).get("result") or {}).get("billing") or {}
                    if scene["status"] != "succeeded" or billing.get("status") not in {"awaiting_cost", "awaiting_confirmation", "awaiting_funds"}:
                        continue
                if blocked and scene["status"] == "queued":
                    continue
                if scene["status"] == "queued" and max_new_submissions is not None and new_submissions >= max_new_submissions:
                    continue
                try:
                    if scene.get("job"):
                        job = self.cloud.get_job(user, scene["job"]["id"])
                    elif scene["status"] in {"submitting", "unknown"}:
                        if recover:
                            state = self.cloud.request_state(user, scene["_request_id"])
                            if state and not state["input_validated"] and not state["submission_started"]:
                                self._verify_source(user, batch)
                                self.cloud.mark_intent_validated(user, scene["_request_id"])
                            job = self.cloud.recover_submission(user, scene["_request_id"])
                        else:
                            job = next((item for item in self.cloud.list_jobs(user)
                                        if item["requestId"] == scene["_request_id"]), None)
                            if job is None:
                                scene["status"] = "unknown"
                                blocked = True
                                continue
                    else:
                        # Persist intent before a network write. A crash from here
                        # can only re-query the original request automatically.
                        self._verify_source(user, batch)
                        state = self.cloud.reserve_submission_intent(user, scene["quote"]["id"],
                                                                    scene["quote"]["points"], scene["_request_id"])
                        scene["status"] = "submitting"
                        self._write(user, batch)
                        if not state["input_validated"]:
                            self.cloud.mark_intent_validated(user, scene["_request_id"])
                        new_submissions += 1
                        job = self.cloud.submit_job(user, scene["quote"]["id"], scene["quote"]["points"], scene["_request_id"])
                    self._apply_job(user, batch, scene, job)
                except CloudMediaError as exc:
                    scene["error"] = {"code": exc.code, "message": exc.message}
                    if scene.get("job") or exc.uncertain or isinstance(exc, CloudUnavailableError):
                        state = self.cloud.request_state(user, scene["_request_id"])
                        # An unrelated unresolved task can block reservation.
                        # Without our own intent there was no attempted write.
                        scene["status"] = "unknown" if scene.get("job") or state else "queued"
                        blocked = True
                    elif scene["status"] in {"submitting", "unknown"}:
                        state = self.cloud.request_state(user, scene["_request_id"])
                        scene["status"] = "failed" if state and state["status"] == "rejected" else "unknown"
                        blocked = scene["status"] == "unknown"
                    else:
                        scene["status"] = "failed"
                self._status(batch)
                self._write(user, batch)
            self._status(batch)
            self._write(user, batch)
            return self._public(batch)

    def recover(self, user: str, batch_id: str) -> dict:
        batch = self._load(user, batch_id)
        if not batch.get("confirmed_at"):
            raise _fail("confirmation_required", "请先确认本次预计积分再生成图片", 409)
        result = self.process_batch(user, batch_id, recover=True, max_new_submissions=1)
        self._wake.set()
        return result

    def _result(self, batch: dict, scene_id: str, index: int) -> tuple[dict, dict]:
        scene = next((item for item in batch["scenes"] if item["id"] == scene_id), None)
        result = next((item for item in (scene or {}).get("results", []) if item["index"] == index), None)
        if scene is None or result is None:
            raise _fail("not_found", "图片不存在或尚未生成", 404)
        path = Path(result["_path"])
        if not path.is_file() or path.stat().st_size != result["size"] or _digest(path) != result["sha256"]:
            raise _fail("result_unavailable", "图片文件不完整，请重新查询生成结果", 409)
        return scene, result

    def file(self, user: str, batch_id: str, scene_id: str, index: int) -> Path:
        _, result = self._result(self._load(user, batch_id), scene_id, index)
        return Path(result["_path"])

    def save(self, user: str, batch_id: str, body: SceneSaveInput | dict) -> dict:
        body = SceneSaveInput.model_validate(body) if isinstance(body, dict) else body
        with self._lock(user, batch_id):
            batch = self._load(user, batch_id)
            selected = [(item, *self._result(batch, item.scene_id, item.index)) for item in body.items]
            if any(result.get("aspect_ratio_matches") is False for _, _, result in selected):
                raise _fail("image_aspect_mismatch", "这张结果的画幅与目标不符，原图和费用记录已保留，请先查看结果", 409)
            assets = []
            with self.store.transaction() as db:
                for choice, scene, result in selected:
                    identifier = str(uuid.uuid5(uuid.NAMESPACE_URL,
                                               "superip/avatar-scene/" + user + "/" + batch_id + "/" + scene["id"] + "/" + str(result["index"])))
                    row = db.execute("SELECT value FROM media_assets WHERE id=? AND user_id=?", (identifier, user)).fetchone()
                    if row:
                        asset = json.loads(row["value"])
                    else:
                        path = Path(result["_path"])
                        info = inspect_portrait(path)
                        asset = {"id": identifier, "kind": "avatar_image", "name": choice.name or scene["name"],
                                 "path": str(path), "notes": "", "version": 1, "created_at": now(), "updated_at": now(),
                                 "size": result["size"], "mtime_ns": path.stat().st_mtime_ns, "sha256": result["sha256"], **info,
                                 "source": {"kind": "avatar_scene", "batch_id": batch_id, "scene_id": scene["id"],
                                            "source_asset_id": batch["source_asset_id"], "source_sha256": batch["_source"]["sha256"],
                                            "prompt": scene["prompt"], "cloud_job_id": scene["job"]["id"],
                                            "result_index": result["index"], "model_code": (scene.get("job", {}).get("result") or {}).get("modelCode") or batch.get("model_code") or (None if batch.get("_generation_route") else MODEL_CODE),
                                            **({"style_snapshot": scene["style_snapshot"]} if scene.get("style_snapshot") else {})}}
                        db.execute("INSERT INTO media_assets VALUES(?,?,?)", (identifier, user, encoded(asset)))
                    result["saved_asset_id"] = identifier
                    if all(existing["id"] != identifier for existing in assets):
                        assets.append(asset)
                batch["updated_at"] = now()
                db.execute("UPDATE avatar_scene_batches SET value=? WHERE id=? AND user_id=?", (encoded(batch), batch_id, user))
            return {"assets": assets, "batch": self._public(batch)}

    def start(self) -> None:
        with self._guard:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="avatar-scenes", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                rows = self.store.all("SELECT id,user_id,value,status FROM avatar_scene_batches WHERE status IN ('queued','running','attention','succeeded','partial')")
                for row in rows:
                    if self._stop.is_set():
                        break
                    try:
                        if row["status"] in {"succeeded", "partial"} and not json.loads(row["value"]).get("_needs_refresh"):
                            continue
                        self.process_batch(row["user_id"], row["id"], max_new_submissions=1)
                    except Exception:
                        # Durable per-scene state survives logout, shutdown and
                        # unexpected transport errors; never create a new key.
                        continue
            except Exception:
                pass
            self._wake.wait(self.poll_interval)

    def shutdown(self, timeout: float = 40) -> bool:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread:
            thread.join(timeout)
        return thread is None or not thread.is_alive()


def create_avatar_scene_router(app, authenticated, error):
    router = APIRouter(prefix="/api/avatar-scenes")
    helper = AvatarScenes(app)
    app.state.avatar_scenes = helper

    def user(auth):
        return str(auth["user"]["id"])

    def run(action):
        try:
            return action()
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from None

    @router.get("/capabilities")
    def capabilities(auth=Depends(authenticated)):
        return run(lambda: helper.capabilities(user(auth)))

    @router.post("/quotes")
    def quote(body: SceneQuoteInput, auth=Depends(authenticated)):
        return run(lambda: {"batch": helper.prepare_quote(user(auth), body)})

    @router.get("/batches")
    def batches(auth=Depends(authenticated)):
        return {"items": helper.list_batches(user(auth))}

    @router.get("/batches/{batch_id}")
    def batch(batch_id: str, auth=Depends(authenticated)):
        return run(lambda: {"batch": helper.get(user(auth), batch_id)})

    @file_route(router, app, "/batches/{batch_id}/reference/file")
    def reference_file(batch_id: str, auth=Depends(authenticated)):
        path = run(lambda: helper.reference_file(user(auth), batch_id))
        return FileResponse(path, headers={"Cache-Control": "private, no-store"})

    @router.post("/batches/{batch_id}/submit")
    def submit(batch_id: str, body: SceneSubmitInput, auth=Depends(authenticated)):
        return run(lambda: {"batch": helper.submit(user(auth), batch_id, body.accepted_points)})

    @router.post("/batches/{batch_id}/recover")
    def recover(batch_id: str, auth=Depends(authenticated)):
        return run(lambda: {"batch": helper.recover(user(auth), batch_id)})

    @router.post("/batches/{batch_id}/cancel")
    def cancel(batch_id: str, body: SceneCancelInput | None = None, auth=Depends(authenticated)):
        return run(lambda: {"batch": helper.cancel(user(auth), batch_id, only_unconfirmed=bool(body and body.only_unconfirmed))})

    @router.post("/batches/{batch_id}/save")
    def save(batch_id: str, body: SceneSaveInput, auth=Depends(authenticated)):
        return run(lambda: helper.save(user(auth), batch_id, body))

    @file_route(router, app, "/batches/{batch_id}/scenes/{scene_id}/results/{index}/file")
    def file(batch_id: str, scene_id: str, index: int, auth=Depends(authenticated)):
        path = run(lambda: helper.file(user(auth), batch_id, scene_id, index))
        return FileResponse(path, headers={"Cache-Control": "private, no-store"})

    return router
