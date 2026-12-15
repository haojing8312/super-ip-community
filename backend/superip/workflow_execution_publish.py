"""Publishing payload resolution shared by automated submission and previews."""
from .publishing import PublishTargetInput
import json
import hashlib

CHANNEL = {"xhs": "xiaohongshu", "wxSph": "wechat_channels", "KWAI": "kuaishou"}


def workflow_source_fingerprint(db, user, run):
    from .production import _current, _workspace
    from .production_title_cover import saved_state
    creation = _current(db, user, run["project_id"], lambda status, code, message: ValueError(code), require=True)
    workspace = _workspace(db, user, run["project_id"])
    state = saved_state(db, user, run["project_id"], creation)
    value = {"creation": {key: creation[key] for key in ("id", "revision", "source_hash")},
             "selected": workspace["selected"], "metadata": workspace["metadata"],
             "metadata_source": workspace.get("metadata_source"),
             "channels": {key: state.get(key) for key in ("channels", "selected", "channel_metadata", "channel_texts", "follow_title", "cover_text", "instruction", "person_mode", "person_asset_id")}}
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def channel_for(platform):
    return CHANNEL.get(platform, platform)


def publication_targets(accounts, projection):
    result = []
    for account in accounts:
        channel = channel_for(account.platform)
        metadata = (projection.get("channel_metadata") or {}).get(channel)
        uses_short_title = channel == "wechat_channels"
        title = (metadata.get("title", "") if metadata is not None else projection.get("title", "")).strip()
        body = (metadata.get("description", "") if metadata is not None else projection.get("body", "")).strip()
        option = {"short_title": metadata.get("short_title", "")} if uses_short_title and metadata is not None else {}
        cover = (projection.get("channel_covers") or {}).get(channel) or projection.get("cover_data_url")
        result.append(PublishTargetInput(platform=account.platform, account_id=account.account_id,
            title="" if uses_short_title else title, body=body, option=option, cover_data_url=cover))
    return result


def publication_tree(db, user, batch_id):
    """Follow explicit retry links; do not infer retries from media or account."""
    if batch_id.startswith('manual-'):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='manual_publish_plans'").fetchone(): return [], []
        row = db.execute('SELECT value FROM manual_publish_plans WHERE owner_id=? AND id=?', (str(user), batch_id)).fetchone()
        if not row: return [], []
        plan = json.loads(row[0])
        targets = [{**t, 'status': 'completed' if t['state'] in {'confirmed_by_user', 'skipped_by_user'} else 'needs_user_action',
                    'publishing_batch_id': batch_id, 'root_target_id': t['id'], 'completion_source': 'user_confirmation'}
                   for t in plan['targets']]
        return [{**plan, 'mode': 'manual_official_v1'}], targets
    row = db.execute("SELECT value FROM publishing_batches WHERE user_id=? AND id=?", (user, batch_id)).fetchone()
    if not row:
        return [], []
    batches, queue, seen = [], [json.loads(row[0])], set()
    effective, origin = {}, {}
    while queue:
        batch = queue.pop(0)
        if batch["id"] in seen:
            continue
        seen.add(batch["id"])
        batches.append(batch)
        targets = [json.loads(row[0]) for row in db.execute("SELECT value FROM publishing_targets WHERE user_id=? AND batch_id=? ORDER BY rowid", (user, batch["id"]))]
        for target in targets:
            parent = target.get("retry_of_target_id")
            root = origin.get(parent) if parent else target["id"] if batch["id"] == batch_id else None
            if root is None:
                continue
            origin[target["id"]] = root
            if (effective.get(root) or {}).get("status") != "published":
                effective[root] = {**target, "publishing_batch_id": batch["id"], "root_target_id": root}
        queue.extend(json.loads(row[0]) for row in db.execute("SELECT value FROM publishing_batches WHERE user_id=? AND json_extract(value,'$.parent_batch_id')=? ORDER BY rowid", (user, batch["id"])))
    return batches, list(effective.values())


def publication_state(batch, targets):
    states = [target.get("status") for target in targets]
    if batch.get('mode') == 'manual_official_v1':
        return 'completed' if states and all(s == 'completed' for s in states) else 'needs_attention'
    if states and all(state == "published" for state in states):
        return "completed"
    if batch.get("status") == "scheduled":
        return "scheduled"
    if any(state in {"failed", "needs_user_action", "unknown", "cancelled"} for state in states) or batch.get("status") in {"paused", "paused_auth", "failed", "cancelled"}:
        return "needs_attention"
    return "submitted" if any(state in {"submitted", "processing", "published", "unknown"} for state in states) else batch.get("status", "queued")


def current_publication_matches(db, user, run, batch, targets, *, compare_copy=True):
    """Compare a manual confirmation with current, owned business selections."""
    from .production import _current, _workspace, _current_metadata, _stale
    from .production_title_cover import saved_state
    failure = lambda status, code, message: ValueError(code)
    try:
        creation = _current(db, user, run["project_id"], failure, require=True)
        workspace = _workspace(db, user, run["project_id"])
        row = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND id=?", (user, workspace["selected"].get("edit"))).fetchone()
        edit = json.loads(row[0]) if row else None
        if not edit or _stale(db, user, edit, failure) or edit.get("output", {}).get("media_job_id") != batch["media_job_id"]:
            return False
        if not compare_copy:
            return True
        metadata = _current_metadata(workspace, creation)
        state = saved_state(db, user, run["project_id"], creation)
        for target in targets:
            channel = channel_for(target["platform"])
            copy = state.get("channel_metadata", {}).get(channel)
            title = copy.get("title", "") if copy is not None else metadata.get("title") or creation["title"]
            body = copy.get("description", "") if copy is not None else metadata.get("description", "")
            if copy is not None and body:
                missing = ["#" + tag.lstrip("#") for tag in metadata.get("tags", []) if "#" + tag.lstrip("#") not in body]
                if missing:
                    body += "\n\n" + " ".join(missing)
            if target["title"] != ("" if channel == "wechat_channels" else title.strip()) or target["body"] != body.strip():
                return False
            if channel == "wechat_channels" and target.get("option", {}).get("short_title") != (copy or {}).get("short_title", ""):
                return False
            cover_id = state.get("selected", {}).get(channel + ":main") or workspace["selected"].get("cover")
            row = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND id=?", (user, cover_id)).fetchone()
            cover = json.loads(row[0]) if row else None
            if not cover or cover.get("output", {}).get("sha256") != target.get("cover_sha256", batch.get("cover_sha256")):
                return False
        return True
    except (KeyError, TypeError, ValueError):
        return False
