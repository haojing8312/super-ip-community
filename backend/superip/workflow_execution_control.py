"""Control ownership for project mutations, independent of HTTP presentation."""
import json
from datetime import datetime, timezone


def optional_edit_jobs(db, user, run):
    primary = run.get("configuration", {}).get("editing", {}).get("primary_effect_id")
    batch_id = (run.get("_commands", {}).get("edit-batch") or {}).get("id")
    if not primary or not batch_id:
        return set()
    return {row[0] for row in db.execute("SELECT id FROM production_jobs WHERE user_id=? AND project_id=? "
        "AND json_extract(value,'$.edit_batch_id')=? AND json_extract(value,'$.kind')='edit' "
        "AND COALESCE(json_extract(value,'$.execution'),'local')<>'cloud' "
        "AND json_extract(value,'$.inputs.options.effect_id')<>?", (user, run["project_id"], batch_id, primary))}


def require_control(db, user, project_id, error, workflow_control=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_runs'").fetchone():
        if workflow_control is not None:
            raise error(409, "workflow_control_changed", "自动制作已停止，请重新查看任务")
        return
    if workflow_control is not None:
        row = db.execute("SELECT value FROM production_runs WHERE user_id=? AND project_id=? AND id=?",
                         (user, project_id, workflow_control.get("run_id"))).fetchone()
        run = json.loads(row[0]) if row else {}
        if (run.get("status") != "running" or run.get("control_mode", "automatic") != "automatic"
                or run.get("control_version", 1) != workflow_control.get("control_version")):
            raise error(409, "workflow_control_changed", "制作方式已变化，自动修改已停止")
        if run.get("schema_version") == 2:
            expires = run.get("configuration", {}).get("authorization", {}).get("expires_at")
            try:
                valid = expires and datetime.fromisoformat(expires.replace("Z", "+00:00")) > datetime.now(timezone.utc)
            except (ValueError, TypeError):
                valid = False
            if not valid:
                raise error(409, "authorization_expired", "本次制作授权已到期，请重新确认后继续")
        return
    active = db.execute("SELECT 1 FROM production_runs WHERE user_id=? AND project_id=? "
        "AND status IN ('running','paused','waiting_confirmation','interrupted','queued','scheduled') "
        "AND COALESCE(json_extract(value,'$.control_mode'),'automatic')<>'manual' LIMIT 1", (user, project_id)).fetchone()
    if active:
        raise error(409, "run_active", "请先转为逐步制作，再修改这项内容")


def stop_branches(db, user, run):
    identifiers = {attempt.get("job_id") for step in run.get("steps", []) for attempt in [step, *step.get("_attempt_history", [])] if attempt.get("job_id")}
    available = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "production_edit_batches" in available:
        for row in db.execute("SELECT id,value FROM production_edit_batches WHERE user_id=? AND project_id=?", (user, run["project_id"])).fetchall():
            batch = json.loads(row["value"])
            if batch.get("source_job_id") not in identifiers:
                continue
            batch.update(_submission_status="cancelled", _workflow_stop=True)
            identifiers.update(child["job_id"] for child in batch.get("children", []) if child.get("job_id"))
            db.execute("UPDATE production_edit_batches SET value=? WHERE id=? AND user_id=?", (json.dumps(batch, ensure_ascii=False), row["id"], user))
    if "production_cover_batches" in available:
        for row in db.execute("SELECT id,value FROM production_cover_batches WHERE user_id=? AND project_id=?", (user, run["project_id"])).fetchall():
            batch = json.loads(row["value"])
            if not any(item.get("_payload", {}).get("source_job_id") in identifiers for item in batch.get("items", [])):
                continue
            batch["cancel_requested"] = True
            identifiers.update(child["job_id"] for child in batch.get("items", []) if child.get("job_id"))
            db.execute("UPDATE production_cover_batches SET value=? WHERE id=? AND user_id=?", (json.dumps(batch, ensure_ascii=False), row["id"], user))
    if "production_jobs" in available:
        identifiers.update(row[0] for row in db.execute("SELECT id FROM production_jobs WHERE user_id=? AND json_extract(value,'$._workflow_control.run_id')=?", (user, run["id"])))
        for identifier in identifiers:
            row = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND id=?", (user, identifier)).fetchone()
            if row:
                job = json.loads(row[0])
                job["_workflow_detached"] = True
                db.execute("UPDATE production_jobs SET value=? WHERE user_id=? AND id=?", (json.dumps(job, ensure_ascii=False), user, identifier))
