"""Post-submission moderation is separate from the immutable publish history."""
from datetime import datetime, timezone
import time

from .diagnostics.error_details import redact_error


def observation(labels, *, reason="", visibility=None, source="creator_page"):
    labels = [line.strip() for s in labels if isinstance(s, str) for line in s.splitlines() if line.strip()]
    restricted = {"不可被他人查看", "该篇笔记已不可被他人查看", "笔记违规", "作品违规", "已下架", "限制展示", "禁止展示"}
    rejected = {"审核不通过", "审核失败", "发布失败", "未通过审核", "未通过"}
    pending = {"审核中", "待审核", "审核处理中", "申诉中"}
    approved = {"已发布", "发布成功", "审核通过", "已发表"}
    private = {"仅自己可见", "仅本人可见", "私密"}
    deleted = {"已删除", "作品已删除", "笔记已删除"}
    if any(s in restricted for s in labels): state, visibility = "restricted", "restricted"
    elif any(s in rejected for s in labels): state, visibility = "rejected", "restricted"
    elif any(s in deleted for s in labels): state, visibility = "removed", "unavailable"
    elif any(s in pending for s in labels): state = "pending"
    elif any(s in private for s in labels): state, visibility = "approved", "private"
    elif any(s in approved for s in labels): state = "approved"
    else: return None
    return {"state": state, "visibility": visibility or "unknown",
            "reason": redact_error(reason or "；".join(labels))[:1000], "source": source,
            "checked_at": datetime.now(timezone.utc).isoformat(), "checked_at_epoch": time.time(),
            "last_attempt_at_epoch": time.time(), "read_error": None}


def read_failure(previous, message):
    return {**(previous or {}), "last_attempt_at_epoch": time.time(),
            "read_error": redact_error(message)[:500]}


def preserve_publication(target, updates):
    """A restricted existing work must never unlock publication retry."""
    result = dict(updates)
    if result.get("moderation") and target.get("work_id"):
        if result.get("status") == "failed":
            result["status"] = "published" if target["status"] == "published" else "processing"
            result["error"] = None
        if target["status"] == "published":
            result["status"] = "published"
    return result


def xhs_list_observation(value, work_id, account_uid):
    if not isinstance(value, dict) or not (value.get("success") is True or type(value.get("code")) is int and value["code"] == 0):
        return None
    data = value.get("data")
    if not isinstance(data, dict): return None
    rows = data.get("notes", data.get("list"))
    if not isinstance(rows, list): return None
    matches = [r for r in rows if isinstance(r, dict) and str(r.get("note_id", r.get("id", ""))) == str(work_id)]
    if len(matches) != 1: return None
    row = matches[0]
    owner = row.get("user_id", row.get("userId"))
    if owner is not None and str(owner) != str(account_uid): return None
    labels = [row.get(k) for k in ("status_desc", "statusDesc", "audit_status_desc", "status_text", "permission_desc")]
    # Verified against the current /api/galaxy/v2/creator/note/user/posted
    # response and the matching card's “未通过” label on 2026-10-24.
    # Other numeric states are deliberately not guessed.
    if type(row.get("tab_status")) is int and row["tab_status"] == 3:
        labels.append("未通过")
    for key in ("status", "audit", "permission_info"):
        if isinstance(row.get(key), dict):
            labels.extend(row[key].get(k) for k in ("desc", "text", "status_desc"))
    reason = row.get("punish_reason") or row.get("reason")
    return observation(labels, reason=reason if isinstance(reason, str) else "", source="creator_work_list")
