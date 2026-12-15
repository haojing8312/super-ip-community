"""Shared manuscript candidate, adoption and undo rules for writing entry points."""
from copy import deepcopy
import json
from .creator import timestamp
from .ip_profile import encoded

_UNSET = object()


def stage_candidate(db, run, creation, revision, original_revision=_UNSET):
    if original_revision is _UNSET:
        previous = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1", (creation["id"],)).fetchone()
        original_revision = json.loads(previous["value"]) if previous else None
    run["candidate"] = {key: deepcopy(value) for key, value in revision.items() if key != "number"}
    run["candidate"].update(state="ready", base_creation_version=creation["version"], base_revision=original_revision["number"] if original_revision else None)
    run["_candidate_original"] = deepcopy(original_revision)
    run["candidate_actions"] = {}


def apply_document_candidate(db, user, creation, candidate, original, action, expected_version, error):
    expected = candidate["base_creation_version"] if action == "adopt" else candidate["adopted_creation_version"]
    if creation["version"] != expected_version or creation["version"] != expected:
        raise error(409, "version_conflict", "正文已有新的修改，当前稿件已保留，请核对后再处理候选")
    for table in ("video_copy_runs", "creation_writing_runs"):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        rows = db.execute(f"SELECT value FROM {table} WHERE user_id=? AND status IN ('queued','running')", (user,)).fetchall()
        if any(json.loads(row["value"]).get("creation_id") == creation["id"] for row in rows):
            raise error(409, "rewrite_running", "正在生成正文，请等待完成或停止后再修改")
    revision = deepcopy(candidate if action == "adopt" else original)
    if not revision:
        raise error(409, "original_not_available", "没有可恢复的原稿，请从版本历史中查看")
    for key in ("state", "base_creation_version", "base_revision", "adopted_creation_version", "adopted_revision", "restored_revision"):
        revision.pop(key, None)
    number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM creation_revisions WHERE creation_id=?", (creation["id"],)).fetchone()[0]
    revision.update(number=number, actor="user", created_at=timestamp())
    db.execute("INSERT INTO creation_revisions VALUES(?,?,?)", (creation["id"], number, encoded(revision)))
    creation.update(version=creation["version"] + 1, status="draft", approved_revision=None, updated_at=timestamp())
    db.execute("UPDATE creations SET value=? WHERE id=? AND user_id=?", (encoded(creation), creation["id"], user))
    if action == "adopt":
        candidate.update(state="adopted", adopted_revision=number, adopted_creation_version=creation["version"])
    else:
        candidate.update(state="restored", restored_revision=number)
