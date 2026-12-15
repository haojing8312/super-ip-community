"""Edits only local, unconfirmed drafts. No upload or publishing calls."""
from copy import deepcopy
import json


def update_draft(service, user_id, batch_id, body):
    from .publishing import PublishingError, encoded, digest, now
    service._auth(user_id)
    with service.prepare_lock:
        value, targets, _ = service._read_batch(user_id, batch_id)
        def editable(current):
            if current["status"] != "draft":
                raise PublishingError("draft_not_editable", "这条任务已经确认，内容不能再修改；请查看各账号结果", 409)
            if current["version"] != body.expected_version or current["snapshot_hash"] != body.snapshot_hash:
                raise PublishingError("version_conflict", "草稿已发生变化，请重新打开后修改；你的输入仍保留", 409)
        editable(value)
        publish_at = value.get("publish_at")
        if "publish_at" in body.model_fields_set:
            from .publishing_queue import validate_publication_time
            publish_at = validate_publication_time(body.publish_at)
        selected = {item.id: item for item in body.targets}
        if len(selected) != len(body.targets) or set(selected) != {target["id"] for target in targets}:
            raise PublishingError("draft_target_mismatch", "请完整保留这份草稿的账号清单；更换账号需重新准备", 409)
        service._verify_frozen(user_id, value, targets)
        candidate = deepcopy(targets)
        from .publishing_official_page import new_options
        for target in candidate:
            requested = selected[target["id"]]
            target.update(title=requested.title, body=requested.body,
                          option=new_options(target["platform"], target["account_id"], requested.option, title=requested.title, body=requested.body))
            from .publishing_native.bilibili_defaults import with_tags
            target["option"] = with_tags(target["platform"], target["account_id"], target["option"], target["body"])
        client, credentials = service._client(user_id, value.get("provider_region"))
        try:
            if credentials["generation"] != value["provider_generation"] or credentials["base_url"] != value["provider_region"]:
                raise PublishingError("integration_changed", "发布连接已变化，请重新准备这条视频", 409)
            # Read account/schema metadata only; never upload from an edit.
            checks = service._remote_checks(client, candidate, value["video_metadata"], value["video_size"], value.get("cover_metadata") or {})
        finally:
            service._close_client(client)
        service._auth(user_id)
        with service.outbound_lock, service.store.transaction() as db:
            current = db.execute("SELECT value FROM publishing_batches WHERE id=? AND user_id=?", (batch_id, user_id)).fetchone()
            if current is None:
                raise PublishingError("not_found", "发布草稿不存在", 404)
            current = json.loads(current["value"])
            editable(current)
            if db.execute("SELECT id FROM publishing_attempts WHERE batch_id=? LIMIT 1", (batch_id,)).fetchone():
                raise PublishingError("draft_not_editable", "这条任务已有提交尝试，请先核对平台结果", 409)
            service._verify_frozen(user_id, current, targets)
            stamp = now()
            current.update(version=current["version"] + 1, updated_at=stamp, checks=checks, error=None,
                publish_at=publish_at,
                snapshot_hash=digest({"previous": current["snapshot_hash"], "version": current["version"] + 1,
                    "publish_at": publish_at,
                    "targets": [{**{key: target[key] for key in ("id", "platform", "account_id", "title", "body", "option")},
                                 "cover_sha256":target.get("cover_sha256") or current["cover_sha256"]} for target in candidate]}))
            db.execute("UPDATE publishing_batches SET value=?,version=?,updated_at=? WHERE id=?", (encoded(current), current["version"], stamp, batch_id))
            for target in candidate:
                db.execute("UPDATE publishing_targets SET value=? WHERE id=? AND batch_id=?", (encoded(target), target["id"], batch_id))
            db.execute("INSERT INTO publishing_events(batch_id,kind,value,created_at) VALUES(?,?,?,?)",
                       (batch_id, "draft_edited", encoded({"version":current["version"],"checks":checks}), stamp))
    return service.get(user_id, batch_id)
