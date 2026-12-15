"""Account-owned reusable production settings; instances and paid consent stay out."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import threading
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import Field, ValidationError, field_validator, model_validator

from .creator import RequestId, timestamp
from .ip_profile import StrictInput, encoded
from .media_runner import MediaFailure
from .production import CoverMask, FONTS, SubtitleStyle, _asset, _freeze_snapshot
from .video_copy import Identifier
from .speech_controls import SPEECH_DEFAULTS


def _color(value):
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError("颜色必须为 #RRGGBB")
    return value.upper()


def _font(value):
    return {"微软雅黑": "Microsoft YaHei", "黑体": "SimHei", "宋体": "SimSun"}.get(value, value)


class PresetNarration(StrictInput):
    voice_id: Identifier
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

    @field_validator("emotion")
    @classmethod
    def normalize_emotion(cls, value):
        return "neutral" if value == "normal" else value


class PresetShot(StrictInput):
    avatar_id: Identifier
    weight: float = Field(default=1, gt=0, allow_inf_nan=False)


class PresetAvatar(StrictInput):
    avatar_id: Identifier | None = None
    mode: Literal["presenter", "narration"] = "presenter"
    quality: Literal["economy", "advanced"] | None = None
    shots: list[PresetShot] | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="before")
    @classmethod
    def empty_avatar(cls, value):
        if isinstance(value, dict) and value.get("mode") == "narration" and value.get("avatar_id") == "":
            return {**value, "avatar_id": None}
        return value

    @model_validator(mode="after")
    def first_shot(self):
        if self.mode == "presenter" and not self.avatar_id:
            raise ValueError("请选择人物形象")
        if self.mode == "narration" and self.shots:
            raise ValueError("无数字人模式不接受人物镜头")
        if self.shots and self.shots[0].avatar_id != self.avatar_id:
            raise ValueError("主要形象需与第一个镜头一致")
        return self


class PresetSubtitleStyle(SubtitleStyle):
    font_size: float = Field(default=48, ge=8, le=300, allow_inf_nan=False)
    outline_color: str = "#000000"
    _colors = field_validator("color", "outline_color")(_color)
    _fonts = field_validator("font")(_font)


class PresetSubtitles(StrictInput):
    enabled: bool = True
    style: PresetSubtitleStyle = Field(default_factory=PresetSubtitleStyle)


class PresetEdit(StrictInput):
    template: Literal["none", "clean", "warm", "outline"] = "none"
    bgm_asset_id: Identifier | None = None
    voice_volume: float = Field(default=1, ge=0, le=5, allow_inf_nan=False)
    bgm_volume: float = Field(default=.3, ge=0, le=5, allow_inf_nan=False)
    remove_silence: bool = False


class PresetMask(CoverMask):
    _colors = field_validator("color")(_color)


class PresetCover(StrictInput):
    engine: Literal["local", "codebuddy"] = "local"
    instruction: str = Field(default="", max_length=6000)
    template: Literal["default", "dark", "yellow", "card"] = "default"
    width: int = Field(default=1080, ge=64, le=4096)
    height: int = Field(default=1920, ge=64, le=4096)
    font: FONTS = "Microsoft YaHei"
    font_size: float = Field(default=96, ge=8, le=500, allow_inf_nan=False)
    color: str = "#FFFFFF"
    mask: PresetMask = Field(default_factory=PresetMask)
    background_asset_id: Identifier | None = None
    _colors = field_validator("color")(_color)
    _fonts = field_validator("font")(_font)

    @model_validator(mode="after")
    def bounded_pixels(self):
        if self.width * self.height > 12_000_000:
            raise ValueError("封面尺寸最多 1200 万像素")
        return self


class PresetAiEdit(StrictInput):
    # A reusable choice, not a runnable template snapshot or paid authorization.
    effect_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")


def preset_video_aspect(options):
    if options.get("video_aspect"):
        return options["video_aspect"]
    cover = options.get("cover") or {}
    return "landscape" if cover.get("width", 1080) > cover.get("height", 1920) else "portrait"


class PresetOptions(StrictInput):
    video_aspect: Literal["portrait", "landscape"] | None = None
    narration: PresetNarration
    avatar: PresetAvatar
    subtitles: PresetSubtitles = Field(default_factory=PresetSubtitles)
    edit: PresetEdit = Field(default_factory=PresetEdit)
    cover: PresetCover = Field(default_factory=PresetCover)
    ai_edit: PresetAiEdit | None = None


class PresetCreate(StrictInput):
    request_id: RequestId
    name: str = Field(min_length=1, max_length=100)
    options: PresetOptions
    scope: Literal["task", "saved"] = "saved"


class PresetUpdate(StrictInput):
    expected_version: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=100)
    options: PresetOptions


class PresetArchive(StrictInput):
    expected_version: int = Field(ge=1)


ROLES = {"voice": {"voice"}, "avatar": {"avatar", "avatar_image"}, "bgm": {"bgm"}, "background": {"image"},
         "emotion_audio": {"voice", "reference_audio"}}
LABELS = {"voice": "声音", "avatar": "形象", "bgm": "背景音乐", "background": "封面背景", "emotion_audio": "情绪参考音频"}
PUBLIC_KEYS = ("id", "version", "name", "options", "asset_refs", "archived", "created_at", "updated_at")
PRIVATE_ASSET_KEYS = ("id", "version", "kind", "name", "path", "size", "mtime_ns", "sha256", "_table",
                      "duration", "width", "height", "has_audio", "has_video")


def _roles(options):
    roles = {key: value for key, value in {"voice": options["narration"]["voice_id"],
        "emotion_audio": options["narration"].get("emotion_audio_asset_id"),
        "avatar": options["avatar"].get("avatar_id") if options["avatar"].get("mode", "presenter") == "presenter" else None, "bgm": options["edit"]["bgm_asset_id"],
        "background": options["cover"]["background_asset_id"]}.items() if value is not None}
    roles.update({f"avatar_{index}": shot["avatar_id"] for index, shot in enumerate(options["avatar"].get("shots") or [])})
    return roles


def _role_kinds(role):
    return ROLES.get(role, {"avatar"})


def _role_name(role):
    return LABELS.get(role, "镜头形象")


def _signature(value):
    fields = ("id", "version", "name", "options", "asset_refs", "_owner", "_asset_snapshots")
    return hashlib.sha256(encoded({key: value[key] for key in fields}).encode("utf-8")).hexdigest()


class PresetService:
    def __init__(self, store, error):
        self.store, self.error = store, error
        with store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS production_presets (id TEXT PRIMARY KEY,user_id TEXT NOT NULL,"
                       "request_id TEXT NOT NULL,payload TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))")
            db.execute("CREATE INDEX IF NOT EXISTS production_presets_user ON production_presets(user_id)")

    def _read(self, db, user, identifier):
        row = db.execute("SELECT value FROM production_presets WHERE id=? AND user_id=?", (identifier, user)).fetchone()
        if row is None:
            raise self.error(404, "not_found", "制作预设不存在")
        return json.loads(row["value"])

    def _fields(self, name, options):
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
            raise self.error(400, "invalid_preset", "预设名称不能为空且最多 100 字")
        try:
            value = options if isinstance(options, PresetOptions) else PresetOptions.model_validate(options)
            # Validate the expanded object once more so omitted numeric defaults
            # and explicitly supplied equivalents have one canonical JSON form.
            options = PresetOptions.model_validate(value.model_dump()).model_dump()
            # Keep legacy payloads byte-compatible for idempotency and old snapshots.
            if options.get("video_aspect") is None:
                options.pop("video_aspect", None)
            if options.get("ai_edit") is None:
                options.pop("ai_edit", None)
            options["avatar"] = {key: item for key, item in options["avatar"].items() if item is not None}
            if options["avatar"].get("mode") == "presenter":
                options["avatar"].pop("mode", None)
            shots = options["avatar"].get("shots")
            if shots:
                total = sum(shot["weight"] for shot in shots)
                for shot in shots:
                    shot["weight"] = round(shot["weight"] / total, 6)
                shots[-1]["weight"] = round(1 - sum(shot["weight"] for shot in shots[:-1]), 6)
                if any(shot["weight"] <= 0 for shot in shots):
                    raise self.error(400, "invalid_preset", "镜头的时长分配过小，请调整后再保存")
            for key, default in SPEECH_DEFAULTS.items():
                if key not in {"speed", "emotion"} and (options["narration"].get(key) == default or options["narration"].get(key) is None):
                    options["narration"].pop(key, None)
            return name.strip(), options
        except ValidationError:
            raise self.error(400, "invalid_preset", "制作预设参数无效，不接受稿件、路径或费用授权等实例字段") from None

    def _resolve(self, db, user, options):
        assets = {role: {key: value for key, value in _asset(db, user, identifier, _role_kinds(role), self.error).items()
                       if key in PRIVATE_ASSET_KEYS}
                for role, identifier in _roles(options).items()}

        aspect = options.get("video_aspect")
        if aspect:
            for asset in assets.values():
                width, height = asset.get("width"), asset.get("height")
                if asset["kind"] in {"avatar", "avatar_image"} and width and height:
                    if not (width > height if aspect == "landscape" else height > width):
                        raise self.error(409, "avatar_aspect_mismatch", "形象与本条成片比例不一致，请重新选择形象或调整比例")
        return assets

    def _freeze(self, assets):
        try:
            _freeze_snapshot(assets, threading.Event())
        except (MediaFailure, OSError):
            raise self.error(409, "preset_asset_changed", "预设素材已变化或不可读取，请重新选择后保存") from None
        return assets

    def _recheck(self, db, user, options, assets):
        latest = self._resolve(db, user, options)
        if latest.keys() != assets.keys():
            raise self.error(409, "preset_asset_changed", "预设引用不一致")
        for role, old in assets.items():
            current = latest[role]
            if (any(current.get(key) != old.get(key) for key in ("id", "kind", "_table", "version", "path")) or
                    current.get("size") != old.get("size") or current.get("mtime_ns") != old.get("mtime_ns") or
                    current.get("sha256") and current["sha256"] != old["sha256"]):
                raise self.error(409, "preset_asset_changed", f"{_role_name(role)}版本已变化，请重新选择")

    @staticmethod
    def _refs(assets):
        return {role: {key: asset[key] for key in ("id", "version", "kind", "name", "size", "sha256")}
                for role, asset in assets.items()}

    def _public(self, db, user, value):
        issues = []
        if value["archived"]:
            issues.append({"code": "preset_archived", "field": "preset", "message": "此预设已归档"})
        for role, asset in value["_asset_snapshots"].items():
            try:
                current = _asset(db, user, asset["id"], _role_kinds(role), self.error)
                stat = Path(current["path"]).stat()
                valid = (current.get("version") == asset["version"] and current["path"] == asset["path"] and
                         stat.st_size == asset["size"] and stat.st_mtime_ns == asset["mtime_ns"] and
                         Path(current["path"]).is_file())
                if not valid:
                    raise ValueError()
            except Exception:
                issues.append({"code": "preset_asset_changed", "field": role,
                               "message": f"{_role_name(role)}已更新、缺失或不可读取，请重新选择后保存"})
        return deepcopy({key: value[key] for key in PUBLIC_KEYS} | {"available": not issues, "issues": issues})

    def list(self, user):
        with self.store.transaction() as db:
            return [self._public(db, user, json.loads(row["value"])) for row in db.execute(
                "SELECT value FROM production_presets WHERE user_id=? AND COALESCE(json_extract(value,'$.scope'),'saved')='saved' ORDER BY rowid DESC", (user,)).fetchall()]

    def get(self, user, identifier):
        with self.store.transaction() as db:
            return self._public(db, user, self._read(db, user, identifier))

    def create(self, user, request_id, name, options, *, scope="saved"):
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
            raise self.error(400, "invalid_preset", "预设请求编号无效")
        name, options = self._fields(name, options)
        if scope not in {"task", "saved"}:
            raise self.error(400, "invalid_preset_scope", "制作方案的保存方式无效")
        payload = encoded({"name": name, "options": options, **({"scope": scope} if scope != "saved" else {})})
        with self.store.transaction() as db:
            prior = db.execute("SELECT id,payload FROM production_presets WHERE user_id=? AND request_id=?", (user, request_id)).fetchone()
            if prior:
                if prior["payload"] != payload:
                    raise self.error(409, "idempotency_conflict", "请求编号已用于其他预设")
                return self._public(db, user, self._read(db, user, prior["id"]))
            assets = self._resolve(db, user, options)
        self._freeze(assets)
        with self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT id,payload FROM production_presets WHERE user_id=? AND request_id=?", (user, request_id)).fetchone()
            if prior:
                if prior["payload"] != payload:
                    raise self.error(409, "idempotency_conflict", "请求编号已用于其他预设")
                return self._public(db, user, self._read(db, user, prior["id"]))
            self._recheck(db, user, options, assets)
            when = timestamp()
            value = {"id": str(uuid4()), "version": 1, "name": name, "options": options,
                     "scope": scope,
                     "asset_refs": self._refs(assets), "_asset_snapshots": assets, "archived": False,
                     "created_at": when, "updated_at": when}
            db.execute("INSERT INTO production_presets VALUES(?,?,?,?,?)", (value["id"], user, request_id, payload, encoded(value)))
            return self._public(db, user, value)

    def update(self, user, identifier, expected_version, name, options):
        name, options = self._fields(name, options)
        with self.store.transaction() as db:
            value = self._read(db, user, identifier)
            self._editable(value, expected_version)
            assets = self._resolve(db, user, options)
        self._freeze(assets)
        with self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = self._read(db, user, identifier)
            self._editable(value, expected_version)
            self._recheck(db, user, options, assets)
            value.update(version=value["version"] + 1, name=name, options=options, asset_refs=self._refs(assets),
                         _asset_snapshots=assets, updated_at=timestamp())
            db.execute("UPDATE production_presets SET value=? WHERE id=? AND user_id=?", (encoded(value), identifier, user))
            return self._public(db, user, value)

    def _editable(self, value, expected_version):
        if type(expected_version) is not int or value["version"] != expected_version:
            raise self.error(409, "version_conflict", "制作预设已更新，请刷新后重试")
        if value["archived"]:
            raise self.error(409, "preset_archived", "已归档预设不能再次用于新制作")

    def archive(self, user, identifier, expected_version):
        with self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = self._read(db, user, identifier)
            self._editable(value, expected_version)
            value.update(version=value["version"] + 1, archived=True, updated_at=timestamp())
            db.execute("UPDATE production_presets SET value=? WHERE id=? AND user_id=?", (encoded(value), identifier, user))
            return self._public(db, user, value)

    def snapshot(self, user, identifier, expected_version):
        with self.store.transaction() as db:
            value = self._read(db, user, identifier)
            self._editable(value, expected_version)
        snapshot = deepcopy(value) | {"_owner": user}
        snapshot["_snapshot_hash"] = _signature(snapshot)
        self.validate_snapshot(user, snapshot)
        with self.store.transaction() as db:
            self._editable(self._read(db, user, identifier), expected_version)
        return snapshot | {"available": True, "issues": []}

    def validate_snapshot(self, user, snapshot):
        try:
            if snapshot.get("_owner") != user or snapshot.get("_snapshot_hash") != _signature(snapshot):
                raise ValueError()
            options = PresetOptions.model_validate(snapshot["options"]).model_dump()
            assets = deepcopy(snapshot["_asset_snapshots"])
            if _roles(options) != {role: asset["id"] for role, asset in assets.items()} or self._refs(assets) != snapshot["asset_refs"]:
                raise ValueError()
        except (KeyError, TypeError, ValueError, ValidationError):
            raise self.error(409, "invalid_preset", "制作预设不可用，请选择当前账号已保存的预设") from None
        with self.store.transaction() as db:
            self._recheck(db, user, options, assets)
        self._freeze(assets)
        with self.store.transaction() as db:
            self._recheck(db, user, options, assets)


_INITIALIZE = threading.RLock()


def get_production_presets(app, error):
    with _INITIALIZE:
        if not hasattr(app.state, "production_presets"):
            app.state.production_presets = PresetService(app.state.store, error)
        return app.state.production_presets


def create_production_presets_router(app, authenticated, error):
    router = APIRouter(prefix="/api/production/presets")
    def service(): return get_production_presets(app, error)
    def user(auth): return str(auth["user"]["id"])
    def foreground(request):
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户在工作台或 CLI 中保存制作预设")
    @router.get("")
    def listing(auth=Depends(authenticated)):
        return {"items": service().list(user(auth))}
    @router.post("")
    def create(body: PresetCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"preset": service().create(user(auth), body.request_id, body.name, body.options, scope=body.scope)}
    @router.get("/{identifier}")
    def get(identifier: str, auth=Depends(authenticated)):
        return {"preset": service().get(user(auth), identifier)}
    @router.put("/{identifier}")
    def update(identifier: str, body: PresetUpdate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"preset": service().update(user(auth), identifier, body.expected_version, body.name, body.options)}
    @router.post("/{identifier}/archive")
    def archive(identifier: str, body: PresetArchive, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"preset": service().archive(user(auth), identifier, body.expected_version)}
    return router
