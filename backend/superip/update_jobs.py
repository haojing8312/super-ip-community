"""One task-safety check shared by online upgrades and manual installation."""
import json

JOB_STATES = {
    "lead_runs": ("queued","running"),
    "cs_reply_runs": ("running",),
    "cs_import_runs": ("running",),
    "cs_native_runs": ("running",),
    "jobs": ("queued", "running"), "media_jobs": ("queued", "running"),
    "media_handoffs": ("accepted", "running"), "video_download_jobs": ("queued", "running"),
    "video_transcription_jobs": ("queued", "running"), "video_copy_runs": ("queued", "running"),
    "learning_runs": ("queued", "running"), "copy_review_runs": ("queued", "running"),
    "production_jobs": ("queued", "running"), "production_runs": ("running",),
    "ai_edit_transcriptions": ("queued", "running"), "ai_edit_jobs": ("queued", "running"),
    "ai_edit_alignment_jobs": ("queued", "running"), "ai_edit_breath_jobs": ("queued", "running"),
    "environment_setup_jobs": ("running",),
    "source_platform_setup_jobs": ("running",),
}


def active_install_jobs(db, data_dir):
    # Legacy databases may predate some modules; absence is not a running task.
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    count = 0
    for table, states in JOB_STATES.items():
        if table in tables:
            placeholders = ",".join("?" for _ in states)
            count += db.execute(f"SELECT count(*) FROM {table} WHERE status IN ({placeholders})", states).fetchone()[0]
    if "remix_jobs" in tables:
        count += sum(json.loads(row[0]).get("status") == "running" for row in db.execute("SELECT value FROM remix_jobs"))
    if "connector_workflows" in tables:
        count += sum(json.loads(row[0]).get("status") == "preparing" for row in db.execute("SELECT value FROM connector_workflows"))
    if "remix_environment" in tables:
        count += sum(json.loads(row[0]).get("status") in {"checking", "preparing"}
                     for row in db.execute("SELECT value FROM remix_environment"))
    from .speech_history import legacy_install_active
    count += legacy_install_active(data_dir)
    for job_path in (data_dir / "runtimes/bundled/jobs").glob("*.json"):
        try:
            count += json.loads(job_path.read_text(encoding="utf-8")).get("status") in ("queued", "running")
        except FileNotFoundError:
            pass
    return count
