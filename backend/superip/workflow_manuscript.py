"""Validate an optional prewritten workflow manuscript and retain its origin."""
from copy import deepcopy
import json


def resolve_manuscript(app, user, source, error):
    source = source.model_dump() if hasattr(source, "model_dump") else source
    ref = source.get("manuscript")
    if not ref:
        return None
    if "source_id" in ref:
        return resolve_extracted_manuscript(app, user, ref, error)
    detail = app.state.video_copy_actions.detail(user, ref["project_id"])
    project, creation = detail["project"], detail.get("creation")
    run = app.state.video_copy_actions.get_run(user, ref["run_id"])
    if (not creation or not run or project["version"] < ref["project_version"]
            or run["project_id"] != project["id"] or run["creation_id"] != creation["id"]
            or project["creation_fingerprint"] != run["fingerprint"]
            or creation["id"] != ref["creation_id"] or creation["version"] != ref["creation_version"]
            or run["id"] != ref["run_id"] or run["status"] != "completed"
            or project.get("is_input_stale") or not (run.get("candidate") or {}).get("body")):
        raise error(409, "manuscript_changed", "改写稿或来源已有变化，当前编辑已保留，请重新读取后继续。")
    candidate = run["candidate"]
    if candidate.get("state") not in {"ready", "adopted"}:
        raise error(409, "manuscript_changed", "这份改写稿已被撤回，请重新选择要使用的正文。")
    return {**ref, "source_id": run.get("source_id"), "text_id": run["text_id"],
            "text_version": run["text_version"], "rewrite_mode": run["rewrite_mode"],
            "rewrite_context": deepcopy(run.get("rewrite_context")),
            "materials": deepcopy(candidate.get("materials_snapshot") or []),
            "context_snapshot": deepcopy(candidate["context_snapshot"])}


def resolve_extracted_manuscript(app, user, ref, error):
    """An explicitly edited transcript needs no AI run to become usable copy.

    Text versions and completed rewrite snapshots are immutable origins; changing
    optional future rewrite settings must not invalidate the visible manuscript.
    Existing run-backed references retain their original validation above.
    """
    from .video_download import DownloadFailure
    try:
        source = app.state.video_downloads.get_source(user, ref["source_id"])
    except DownloadFailure as exc:
        raise error(exc.status, exc.code, exc.message) from None
    if not source:
        raise error(404, "not_found", "视频来源不存在或不属于当前账号。")
    selected = next((text for text in source["texts"] if text["id"] == ref["text_id"]), None)
    if (not selected or selected["version"] != ref["text_version"]
            or selected["kind"] not in {"transcript", "user_correction"} or not selected["text"].strip()):
        raise error(409, "manuscript_changed", "原文或来源已有变化，当前编辑已保留，请重新读取后继续。")
    material = {"id": "video-source:" + source["id"] + ":" + selected["id"],
                "title": "对标视频选定原文", "text": selected["text"], "url": source.get("source_url", ""),
                "created_at": selected.get("created_at", ""), "source_type": selected["kind"],
                "video_source_id": source["id"], "source_text_id": selected["id"],
                "source_text_version": selected["version"], "platform": source.get("platform", "")}
    origin = {**ref, "rewrite_mode": "original", "rewrite_context": None, "materials": [material],
              "context_snapshot": {"task": "writing", "profile": None, "plan": None, "interview": None,
                  "workspace": None, "reports": [], "versions": {"profile": 0, "plan": 0},
                  "missing": [], "warnings": [], "profile_independent": True}}
    if ref.get("rewrite_run_id"):
        run = app.state.video_copy_actions.get_run(user, ref["rewrite_run_id"])
        candidate = run.get("candidate") or {}
        source_matches = (run.get("source_id") == source["id"] and run.get("text_id") == selected["id"]
                          and run.get("text_version") == selected["version"])
        manual_source = run.get("source_id") is None and bool((run.get("script_source") or {}).get("text"))
        if (run["status"] != "completed" or not (source_matches or manual_source)
                or not candidate.get("body") or candidate.get("state") not in {"ready", "adopted"}):
            raise error(409, "manuscript_changed", "改写稿或来源已有变化，当前编辑已保留，请重新读取后继续。")
        origin.update(rewrite_mode=run["rewrite_mode"], rewrite_context=deepcopy(run.get("rewrite_context")),
                      materials=[material, *deepcopy(candidate.get("materials_snapshot") or [])],
                      context_snapshot=deepcopy(candidate["context_snapshot"]))
    return origin


def attach_manuscript(db, user, project, origin):
    """The final editable body is the new script; reference/run metadata stays attached."""
    row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (project["current_creation_id"], user)).fetchone()
    creation = json.loads(row["value"])
    creation["source_manuscript"] = deepcopy(origin)
    creation["context_snapshot"] = origin["context_snapshot"]
    existing = {item["id"] for item in creation["materials"]}
    creation["materials"].extend(item for item in origin["materials"] if item["id"] not in existing)
    revision_row = db.execute("SELECT number,value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1", (creation["id"],)).fetchone()
    revision = json.loads(revision_row["value"])
    revision.update(source_manuscript=deepcopy(origin), context_snapshot=origin["context_snapshot"],
                    materials_snapshot=creation["materials"])
    db.execute("UPDATE creations SET value=? WHERE id=? AND user_id=?", (json.dumps(creation, ensure_ascii=False), creation["id"], user))
    db.execute("UPDATE creation_revisions SET value=? WHERE creation_id=? AND number=?", (json.dumps(revision, ensure_ascii=False), creation["id"], revision_row["number"]))
