"""Durable, account-scoped WorkBuddy media handoffs."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
import uuid

from fastapi import APIRouter, Depends
from pydantic import Field, field_validator, model_validator

from .business_number_store import assign_number
from .ip_profile import StrictInput, encoded


def now():
    return datetime.now(timezone.utc).isoformat()


HandoffStatus = Literal["prepared", "accepted", "running", "needs_input", "failed", "succeeded"]
TERMINAL_HANDOFF_STATUSES = {"failed", "succeeded"}
HANDOFF_TRANSITIONS = {
    "prepared": {"accepted", "needs_input", "failed"},
    "accepted": {"accepted", "running", "needs_input", "failed"},
    "running": {"running", "needs_input", "failed"},
    "needs_input": {"accepted", "running", "needs_input", "failed"},
}


class HandoffShot(StrictInput):
    avatar_id: str = Field(min_length=1, max_length=256)
    expected_version: int | None = Field(default=None, ge=1)


class HandoffCreateInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=200)
    instruction: str = Field(min_length=1, max_length=12000)
    script: str = Field(default="", max_length=12000)
    avatar_id: str | None = Field(default=None, min_length=1)
    voice_id: str | None = Field(default=None, min_length=1)
    creation_id: str | None = Field(default=None, min_length=1)
    revision: int | None = Field(default=None, ge=1)
    parent_job_id: str | None = Field(default=None, min_length=1)
    shots: list[HandoffShot] | None = Field(default=None, min_length=1, max_length=32)

    @field_validator("request_id", "title", "instruction")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value.strip()

    @model_validator(mode="after")
    def linked_revision(self):
        if (self.creation_id is None) != (self.revision is None):
            raise ValueError("creation and revision must be supplied together")
        if self.shots and self.avatar_id != self.shots[0].avatar_id:
            raise ValueError("主要形象需要与第一个镜头一致")
        return self


class HandoffUpdateInput(StrictInput):
    expected_version: int = Field(ge=1)
    status: Literal["accepted", "running", "needs_input", "failed"]
    stage: str = Field(min_length=1, max_length=500)
    error: str | None = Field(default=None, max_length=2000)

    @field_validator("stage")
    @classmethod
    def stage_nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value.strip()

    @model_validator(mode="after")
    def failure_has_error(self):
        if self.status == "failed" and not (self.error and self.error.strip()):
            raise ValueError("failed status requires error")
        if self.status != "failed" and self.error is not None:
            raise ValueError("error is only valid for failed status")
        return self


def handoff_row(db, user: str, handoff_id: str):
    return db.execute("SELECT value,payload FROM media_handoffs WHERE id=? AND user_id=?", (handoff_id, user)).fetchone()


def handoff_value(db, user: str, handoff_id: str, error):
    row = handoff_row(db, user, handoff_id)
    if row is None:
        raise error(404, "not_found", "媒体交接单不存在")
    return json.loads(row["value"])


def validate_snapshot_assets(db, user: str, snapshot: dict, error):
    frozen_assets = [snapshot.get(key) for key in ("avatar", "voice")]
    frozen_assets.extend(shot.get("avatar") for shot in snapshot.get("shots") or [])
    for frozen in frozen_assets:
        if not frozen:
            continue
        row = db.execute("SELECT value FROM media_assets WHERE id=? AND user_id=?", (frozen["id"], user)).fetchone()
        if row is None:
            raise error(409, "handoff_source_changed", "交接单引用的素材已删除或不再属于当前账号")
        current = json.loads(row["value"])
        if current.get("version") != frozen.get("version"):
            raise error(409, "handoff_source_changed", "交接后素材版本已变化，请准备新的交接单")
        try:
            stat = Path(current["path"]).resolve().stat()
        except (KeyError, OSError):
            raise error(409, "handoff_source_changed", "交接单引用的素材文件已移动或无法读取") from None
        fingerprint = frozen.get("fingerprint") or {}
        if stat.st_size != fingerprint.get("size") or stat.st_mtime_ns != fingerprint.get("mtime_ns"):
            raise error(409, "handoff_source_changed", "交接后素材文件已变化，请准备新的交接单")


def validate_result_against_handoff(db, user: str, handoff_id: str, body, error):
    value = handoff_value(db, user, handoff_id, error)
    if value["status"] in TERMINAL_HANDOFF_STATUSES:
        raise error(409, "handoff_terminal", "本次任务已结束，请新建任务保存新的成片")
    if value["status"] != "running":
        raise error(409, "handoff_not_running", "任务还未开始制作，请先在 WorkBuddy 中开始处理")
    snapshot = value["snapshot"]
    validate_snapshot_assets(db, user, snapshot, error)
    comparisons = {
        "script": body.script,
        "avatar_id": body.avatar_id,
        "voice_id": body.voice_id,
        "creation_id": body.creation_id,
        "revision": body.revision,
        "parent_job_id": body.parent_job_id,
    }
    for key, actual in comparisons.items():
        expected = snapshot.get(key)
        if expected not in (None, "") and actual != expected:
            raise error(409, "handoff_snapshot_mismatch", "成片资料与交接单的固定输入不一致")
    return value


def complete_handoff(db, user: str, handoff_id: str, job_id: str, error):
    value = handoff_value(db, user, handoff_id, error)
    if value["status"] in TERMINAL_HANDOFF_STATUSES:
        raise error(409, "handoff_terminal", "本次任务已结束，请新建任务保存新的成片")
    if value["status"] != "running":
        raise error(409, "handoff_not_running", "任务还未开始制作，请先在 WorkBuddy 中开始处理")
    value.update(status="succeeded", stage="成片已保存，可在“我的作品”查看", result_job_id=job_id,
                 version=value["version"] + 1, error=None, updated_at=now())
    db.execute("UPDATE media_handoffs SET status=?,version=?,value=? WHERE id=? AND user_id=?",
               (value["status"], value["version"], encoded(value), handoff_id, user))
    return value


def create_media_handoff_router(app, authenticated, error):
    router = APIRouter(prefix="/api/media/handoffs")

    def uid(auth):
        return str(auth["user"]["id"])

    def snapshot_for(body: HandoffCreateInput, user: str, db):
        snapshot = body.model_dump(exclude={"request_id"} | ({"shots"} if body.shots is None else set()))
        for key, kind in (("avatar_id", "avatar"), ("voice_id", "voice")):
            asset_id = getattr(body, key)
            if not asset_id:
                snapshot[key.replace("_id", "")] = None
                continue
            row = db.execute("SELECT value FROM media_assets WHERE id=? AND user_id=?", (asset_id, user)).fetchone()
            if row is None:
                raise error(404, "not_found", "交接单引用的素材不存在")
            asset = json.loads(row["value"])
            if asset["kind"] != kind:
                raise error(400, "invalid_asset", "交接单素材类型不匹配")
            try:
                stat = Path(asset["path"]).resolve().stat()
            except (KeyError, OSError):
                raise error(409, "handoff_source_changed", "交接单引用的素材文件已移动或无法读取") from None
            snapshot[key.replace("_id", "")] = {**{name: asset.get(name) for name in ("id", "version", "name", "kind")},
                "fingerprint": {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}}
        if body.shots is not None:
            frozen_shots = []
            for shot in body.shots:
                row = db.execute("SELECT value FROM media_assets WHERE id=? AND user_id=?", (shot.avatar_id, user)).fetchone()
                if row is None:
                    raise error(404, "not_found", "镜头引用的形象不存在")
                asset = json.loads(row["value"])
                if asset["kind"] != "avatar" or shot.expected_version is not None and asset.get("version") != shot.expected_version:
                    raise error(409, "handoff_source_changed", "镜头形象已变化，请重新选择后继续")
                try:
                    stat = Path(asset["path"]).resolve().stat()
                except (KeyError, OSError):
                    raise error(409, "handoff_source_changed", "镜头形象文件已移动，请重新选择") from None
                frozen_shots.append({"avatar_id": asset["id"], "avatar": {**{name: asset.get(name) for name in ("id", "version", "name", "kind")}, "fingerprint": {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}}})
            snapshot["shots"] = frozen_shots
        if body.parent_job_id:
            row = db.execute("SELECT value FROM media_jobs WHERE id=? AND user_id=?", (body.parent_job_id, user)).fetchone()
            if row is None:
                raise error(404, "not_found", "交接单引用的原作品不存在")
            parent = json.loads(row["value"])
            if parent.get("status") in {"queued", "running"}:
                raise error(409, "parent_not_final", "原作品仍在制作，请等待结束后再准备交接单")
            if parent.get("status") not in {"succeeded", "failed", "interrupted"}:
                raise error(409, "parent_not_final", "原作品状态无法作为稳定版本来源")
            snapshot["parent_job"] = {name: parent.get(name) for name in ("id", "title", "script", "status")}
        else:
            snapshot["parent_job"] = None
        if body.creation_id:
            row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (body.creation_id, user)).fetchone()
            if row is None:
                raise error(404, "not_found", "交接单引用的创作内容不存在")
            creation = json.loads(row["value"])
            if creation.get("format") != "script" or creation.get("approved_revision") != body.revision:
                raise error(409, "revision_not_approved", "交接单只能引用已确认的口播稿")
            row = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? AND number=?", (body.creation_id, body.revision)).fetchone()
            if row is None:
                raise error(404, "not_found", "交接单引用的确认稿不存在")
            revision = json.loads(row["value"])
            if revision["body"] != body.script:
                raise error(409, "revision_mismatch", "交接单口播文字与确认稿不一致")
            snapshot["creation"] = {"id": body.creation_id, "revision": body.revision,
                                    "title": revision.get("title"), "script": revision["body"]}
        else:
            snapshot["creation"] = None
        return snapshot

    @router.post("")
    def create(body: HandoffCreateInput, auth=Depends(authenticated)):
        user = uid(auth)
        payload = encoded(body.model_dump(exclude={"request_id"} | ({"shots"} if body.shots is None else set())))
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value,payload FROM media_handoffs WHERE user_id=? AND request_id=?",
                             (user, body.request_id)).fetchone()
            if row:
                if row["payload"] != payload:
                    raise error(409, "idempotency_conflict", "该请求编号已用于另一份媒体交接单")
                return {"handoff": json.loads(row["value"])}
            created = now()
            value = {"id": str(uuid.uuid4()), "request_id": body.request_id, "version": 1,
                     "status": "prepared", "stage": "待发送给 WorkBuddy", "snapshot": snapshot_for(body, user, db),
                     "result_job_id": None, "error": None, "created_at": created, "updated_at": created}
            assign_number(db, "media_handoffs", user, value)
            db.execute("INSERT INTO media_handoffs VALUES(?,?,?,?,?,?,?)",
                       (value["id"], user, body.request_id, payload, value["version"], value["status"], encoded(value)))
        return {"handoff": value}

    @router.get("")
    def list_handoffs(auth=Depends(authenticated)):
        return {"items": [json.loads(row["value"]) for row in app.state.store.all(
            "SELECT value FROM media_handoffs WHERE user_id=? ORDER BY rowid DESC LIMIT 100", (uid(auth),))]}

    @router.get("/{handoff_id}")
    def get_handoff(handoff_id: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            return {"handoff": handoff_value(db, uid(auth), handoff_id, error)}

    @router.post("/{handoff_id}/status")
    def update_handoff(handoff_id: str, body: HandoffUpdateInput, auth=Depends(authenticated)):
        user = uid(auth)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = handoff_value(db, user, handoff_id, error)
            if value["version"] != body.expected_version:
                raise error(409, "version_conflict", "任务已更新，请刷新后再保存进度")
            if value["status"] in TERMINAL_HANDOFF_STATUSES:
                raise error(409, "handoff_terminal", "交接单已结束，不能继续更新")
            if body.status not in HANDOFF_TRANSITIONS.get(value["status"], set()):
                raise error(409, "invalid_transition", "交接单状态不能这样变更")
            if body.status in {"accepted", "running"}:
                validate_snapshot_assets(db, user, value["snapshot"], error)
            value.update(status=body.status, stage=body.stage, error=body.error.strip() if body.error else None,
                         version=value["version"] + 1, updated_at=now())
            db.execute("UPDATE media_handoffs SET status=?,version=?,value=? WHERE id=? AND user_id=?",
                       (value["status"], value["version"], encoded(value), handoff_id, user))
        return {"handoff": value}

    return router
