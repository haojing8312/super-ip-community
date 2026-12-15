"""Audited member decisions for submissions without any platform receipt."""
import json

from fastapi import Depends
from pydantic import Field
from .ip_profile import StrictInput


class UnpublishedConfirmation(StrictInput):
    expected_version: int = Field(ge=1)
    snapshot_hash: str = Field(min_length=64, max_length=64)
    checked_platform: bool = Field(strict=True)
    confirm_not_published: bool = Field(strict=True)


def resolve_not_published(service, user_id, batch_id, target_id, body):
    from .publishing import PublishingError, ACTIVE_STATES, encoded, now
    from .browser_publish_platforms import REGION
    service._auth(user_id)
    if body.checked_platform is not True or body.confirm_not_published is not True:
        raise PublishingError("confirmation_required", "请先在平台核对发布、审核及定时作品，再确认没有这条视频。", 400)
    with service.outbound_lock, service.store.transaction() as db:
        row = db.execute("SELECT value FROM publishing_batches WHERE id=? AND user_id=?", (batch_id, user_id)).fetchone()
        target_row = db.execute("SELECT value FROM publishing_targets WHERE id=? AND batch_id=? AND user_id=?",
                                (target_id, batch_id, user_id)).fetchone()
        if not row or not target_row:
            raise PublishingError("not_found", "发布记录不存在", 404)
        batch, target = json.loads(row["value"]), json.loads(target_row["value"])
        if batch["version"] != body.expected_version or batch["snapshot_hash"] != body.snapshot_hash:
            raise PublishingError("version_conflict", "发布记录已变化，请刷新后重新核对。", 409)
        if batch.get("provider_region") != REGION or batch["status"] in ACTIVE_STATES | {"scheduled"}:
            raise PublishingError("resolution_unavailable", "这条记录仍可能继续提交，请先等待提交结束。", 409)
        if target["status"] != "unknown" or any(target.get(key) for key in ("work_id", "task_id", "record_id", "status_conflict")):
            raise PublishingError("resolution_unavailable", "这条记录已有明确结果或平台编号，请按原记录核对。", 409)
        stamp = now()
        target.update(status="failed", error={"code": "user_confirmed_not_published",
            "message": "你已确认平台没有这条视频，可以重新准备发布。"},
            message="已解除这条记录的重复拦截；重新准备后仍需确认提交。",
            manual_resolution={"decision": "not_published", "user_id": user_id, "created_at": stamp,
                               "previous_status": "unknown", "previous_error": json.loads(target_row["value"]).get("error")})
        db.execute("UPDATE publishing_targets SET status='failed',value=? WHERE id=?", (encoded(target), target_id))
        states = [r["status"] for r in db.execute("SELECT status FROM publishing_targets WHERE batch_id=?", (batch_id,))]
        batch.update(version=batch["version"] + 1, updated_at=stamp)
        if all(state in {"failed", "cancelled"} for state in states):
            batch["status"] = "failed"
        db.execute("UPDATE publishing_batches SET status=?,version=?,value=?,updated_at=? WHERE id=?",
                   (batch["status"], batch["version"], encoded(batch), stamp, batch_id))
        db.execute("INSERT INTO publishing_events(batch_id,target_id,kind,value,created_at) VALUES(?,?,?,?,?)",
                   (batch_id, target_id, "user_confirmed_not_published",
                    encoded({"status": "failed", "decision_source": "user", "user_id": user_id}), stamp))
    return service.get(user_id, batch_id)


def register_resolution(router, app, authenticated, invoke):
    @router.post("/batches/{batch_id}/targets/{target_id}/confirm-not-published")
    def confirm_not_published(batch_id: str, target_id: str, body: UnpublishedConfirmation, auth=Depends(authenticated)):
        return {"batch": invoke(lambda user_id: resolve_not_published(app.state.publishing, user_id, batch_id, target_id, body), auth)}
