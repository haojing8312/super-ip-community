"""Explicit adoption and restoration of source-bound rewrite candidates."""
import json



from .script_candidates import stage_candidate, apply_document_candidate


def apply_candidate(db, user, run_id, body, error):
    from .video_copy import _project, _run, _reference, _fingerprint, _save_project, _save_run
    run = _run(db, user, run_id, error)
    candidate = run.get("candidate")
    if run["status"] != "completed" or not candidate:
        raise error(409, "candidate_not_ready", "这次改写尚无可采用的完整文案")
    payload = body.model_dump(exclude={"request_id"})
    previous_action = run.get("candidate_actions", {}).get(body.request_id)
    if previous_action is not None:
        if previous_action != payload:
            raise error(409, "idempotency_conflict", "本次操作编号已用于其他文案，请刷新后重试")
        return run
    project = _project(db, user, run["project_id"], error)
    if body.action == "discard":
        if candidate["state"] != "ready":
            raise error(409, "candidate_changed", "这份候选的状态已变化，请刷新后查看")
        candidate["state"] = "discarded"
    else:
        expected_state = "ready" if body.action == "adopt" else "adopted"
        if candidate["state"] != expected_state:
            raise error(409, "candidate_changed", "这份候选的状态已变化，请刷新后查看")
        selected = _reference(db, user, project)
        if (project["version"] != body.expected_project_version
                or project["current_creation_id"] != run["creation_id"]
                or project["creation_fingerprint"] != run["fingerprint"]
                or not selected or _fingerprint(db, user, project, selected) != run["fingerprint"]
                or any(project.get(key) != value for key, value in run["inputs"].items())):
            raise error(409, "candidate_source_changed", "来源或改写要求已变化，请保留候选文字并重新生成")
        row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (run["creation_id"], user)).fetchone()
        if not row:
            raise error(404, "not_found", "稿件不存在")
        creation = json.loads(row["value"])
        apply_document_candidate(db, user, creation, candidate, run.get("_candidate_original"), body.action, body.expected_creation_version, error)
        if body.action == "adopt":
            run["revision"] = candidate["adopted_revision"]
        project["status"] = "editing"
        _save_project(db, project)
    run.setdefault("candidate_actions", {})[body.request_id] = payload
    _save_run(db, run)
    return run
