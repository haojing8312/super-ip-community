"""Prevent fresh request IDs from bypassing an unresolved identical video."""
import json


def assert_no_duplicate(db, user_id, batch_id, value, targets):
    from .publishing import PublishingError, digest
    from .browser_publish_platforms import _normalized_text
    def fingerprint(batch, target):
        return digest({"title":_normalized_text(target.get("title", "")),
                       "body":_normalized_text(target.get("body", ""), rich=True),
                       "option":target.get("option") or {},
                       "cover":target.get("cover_sha256") or batch.get("cover_sha256")})
    rows = db.execute("SELECT b.id,b.value AS batch,t.value AS target FROM publishing_targets t "
        "JOIN publishing_batches b ON b.id=t.batch_id WHERE t.user_id=? AND b.user_id=? AND b.id<>? "
        "AND t.status IN ('queued','submitted','processing','unknown','published')", (user_id,user_id,batch_id)).fetchall()
    conflicts = []
    for row in rows:
        other_batch, other = json.loads(row["batch"]), json.loads(row["target"])
        if other_batch.get("video_sha256") != value.get("video_sha256"):
            continue
        for target in targets:
            if target["status"] not in {"draft","queued"} or (target["platform"],target["account_id"]) != (other["platform"],other["account_id"]):
                continue
            # A paused/cancelled batch can still have a genuinely submitted
            # unknown target; the target write boundary wins over batch labels.
            if other["status"] == "queued" and other_batch["status"] in {"paused","paused_auth","cancelled","failed"}:
                continue
            if other["status"] != "published" or fingerprint(other_batch,other) == fingerprint(value,target):
                conflicts.append({"batch_id": row["id"], "target_id": other["id"],
                    "platform": other["platform"], "account_name": other.get("account_name", ""),
                    "status": other["status"], "created_at": other_batch.get("created_at", "")})
    if conflicts:
        pending = any(item["status"] != "published" for item in conflicts)
        raise PublishingError("duplicate_video_pending" if pending else "duplicate_content_published",
            "以下账号已有相同视频的发布记录，请查看原记录并核对结果。" if pending else "以下账号已发布过相同视频和内容，请查看原作品。",
            409, {"conflicts": conflicts})
