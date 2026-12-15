"""Explicit local recovery of completed AI images; never creates generation jobs."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import shutil
import threading
from uuid import uuid4

from .creator import timestamp
from .ip_profile import encoded
from .media_runner import MediaFailure
from .production import _current, _read, _redact, _save_workspace, _select, _sha256, _stale, _workspace
from .production_ai_cover import image_tool_output, validated_image
from .production_image_guard import guarded_image_parameters
from .production_images import MAX_IMAGE_BYTES, inspect_image, prepare_image
from .production_title_cover import channel_slots, effective_text, save_state, saved_state, source_key


def _error(status, code, message):
    exc = MediaFailure(code, message)
    exc.status = status
    return exc


def recover_batch(db, root, user, batch_id, workdir, *, apply=False):
    """Validate a named, finished batch and atomically restore its saved outputs.

    No scheduler, app lifespan, model runner, new task or billing API is used.
    Existing selections and generation timestamps are preserved; selection is
    restored only while the original source, text and selection still match.
    """
    root, workdir = Path(root).resolve(), Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    batch = _read(db, "production_cover_batches", batch_id, user, _error)
    if batch["status"] in {"queued", "running", "stopping"}:
        raise MediaFailure("recovery_busy", "封面仍在处理中，请等待任务结束")
    original_batch = deepcopy(batch)
    prepared = []
    for item in batch["items"]:
        if item["status"] != "failed" or (item.get("error") or {}).get("code") != "invalid_image":
            continue
        job = _read(db, "production_jobs", item["job_id"], user, _error)
        inputs = job.get("_runner_inputs", {})
        if (job["kind"] != "cover" or job["project_id"] != batch["project_id"] or
                job["status"] != "failed" or (job.get("error") or {}).get("code") != "invalid_image" or
                inputs.get("engine") != "codebuddy" or inputs.get("generate_metadata")):
            raise MediaFailure("recovery_mismatch", "这次封面的原任务信息不一致，请保留文件并联系管理员")
        folder = (root / job["id"]).resolve()
        if not folder.is_relative_to(root):
            raise MediaFailure("recovery_mismatch", "封面文件位置不符合原任务信息")
        parameters = guarded_image_parameters(folder)
        records = (folder / "agent-events.jsonl").read_bytes().splitlines(keepends=True)
        original_image = validated_image(image_tool_output(records), folder / "generated")
        checkdir = workdir / job["id"]
        config, stop = job["_config"], threading.Event()
        # Prefer the actual, already rendered final file. If it is absent or
        # too large, adapt the saved ImageGen output locally, once.
        final = folder / "cover.png"
        if not final.resolve().is_relative_to(folder):
            raise MediaFailure("recovery_mismatch", "封面文件位置不符合原任务信息")
        if final.is_file():
            info = inspect_image(final, checkdir, config, stop, max_pixels=64_000_000)
        else:
            info = {}
        if (not final.is_file() or final.stat().st_size > MAX_IMAGE_BYTES or
                info.get("width") != inputs["width"] or info.get("height") != inputs["height"] or
                info.get("mime_type") != "image/png"):
            final, info = prepare_image(original_image, checkdir, config, stop,
                                        size=(inputs["width"], inputs["height"]), png=True)
        digest = _sha256(final, stop)
        output = {"width": info["width"], "height": info["height"], "mime_type": info["mime_type"],
                  "engine": "codebuddy-imagegen", "prompt": parameters["prompt"][:16000],
                  "image_generation_calls": 1, "sha256": digest}
        if inputs.get("metadata", {}).get("title"):
            output["publish_metadata"] = inputs["metadata"]
        prepared.append((item, job, final, output))
    summary = {"batch_id": batch_id, "restored_jobs": [j["id"] for _, j, _, _ in prepared],
               "slots": [s for item, _, _, _ in prepared for s in item["slots"]],
               "files": [{"job_id": j["id"], "width": out["width"], "height": out["height"],
                          "sha256": out["sha256"]} for _, j, _, out in prepared],
               "new_ai_calls": 0, "applied": False}
    if not apply or not prepared:
        return summary
    db.execute("BEGIN IMMEDIATE")
    try:
        fresh = _read(db, "production_cover_batches", batch_id, user, _error)
        if fresh != original_batch:
            raise MediaFailure("recovery_changed", "封面任务已变化，请重新核对后恢复")
        for _, job, _, _ in prepared:
            if _read(db, "production_jobs", job["id"], user, _error) != job:
                raise MediaFailure("recovery_changed", "封面任务已变化，请重新核对后恢复")
        workspace = _workspace(db, user, batch["project_id"])
        state_row = db.execute("SELECT value FROM production_title_cover WHERE user_id=? AND project_id=? AND source_key=?",
                               (user, batch["project_id"], batch["source_key"])).fetchone()
        backup = {"batch": original_batch, "jobs": [job for _, job, _, _ in prepared],
                  "workspace": workspace, "title_cover": json.loads(state_row["value"]) if state_row else None}
        backup_path = workdir / f"before-{uuid4().hex}.json"
        with backup_path.open("x", encoding="utf-8") as stream:
            json.dump(backup, stream, ensure_ascii=False, indent=2)
        now = timestamp()
        for item, old, final, output in prepared:
            # Recheck file content at commit; never mutate the original result.
            if _sha256(final, threading.Event()) != output["sha256"]:
                raise MediaFailure("recovery_changed", "封面文件已变化，请重新核对后恢复")
            if not final.is_relative_to(root / old["id"]):
                target = root / old["id"] / f"recovered-{uuid4().hex}.png"
                shutil.copyfile(final, target)
                if _sha256(target, threading.Event()) != output["sha256"]:
                    raise MediaFailure("recovery_changed", "封面保存未完成，请重试")
                final = target
            job = deepcopy(old)
            job.update(status="succeeded", stage="已完成", progress=100, error=None,
                       output=_redact(output), _output_path=str(final), updated_at=now)
            job["_image_recovery"] = {"at": now, "previous_error": old["error"], "new_ai_calls": 0}
            db.execute("UPDATE production_jobs SET status=?,value=? WHERE id=? AND user_id=?",
                       (job["status"], encoded(job), job["id"], user))
            item.update(status="succeeded", error=None)
        # Historical output may be recovered without adopting it for a newer
        # script. Use the same staleness checks as normal generation/selection.
        creation = _current(db, user, batch["project_id"], _error)
        selected_slots = []
        if creation and source_key(creation) == batch["source_key"] and not batch.get("cancel_requested"):
            state = saved_state(db, user, batch["project_id"], creation)
            text = effective_text(db, user, batch["project_id"], creation, state)
            for item, old, _, _ in prepared:
                job = _read(db, "production_jobs", old["id"], user, _error)
                if _stale(db, user, job, _error):
                    continue
                for slot in item["slots"]:
                    channel = slot.split(":")[0]
                    inputs = job["_runner_inputs"]
                    matches = (channel in state["channels"] and
                               inputs.get("cover_text") == state.get("channel_texts", {}).get(channel, text) and
                               inputs.get("instruction", "") == state.get("channel_instructions", {}).get(channel, state["instruction"]))
                    if matches and state["selected"].get(slot) == batch["_selected"].get(slot):
                        previous = state["selected"].get(slot)
                        if previous:
                            state.setdefault("previous_selected", {})[slot] = previous
                        state["selected"][slot] = job["id"]
                        selected_slots.append(slot)
            if selected_slots:
                save_state(db, user, batch["project_id"], creation, state)
                first = next((state["selected"].get(s["key"]) for s in channel_slots({})
                              if s["channel"] in state["channels"] and state["selected"].get(s["key"])), None)
                snapshots = {j.get("_selected_snapshot", {}).get("cover") for _, j, _, _ in prepared}
                if first and workspace["selected"].get("cover") in snapshots:
                    _select(db, user, workspace, _read(db, "production_jobs", first, user, _error))
                    _save_workspace(db, user, workspace)
        batch["status"] = "succeeded" if all(i["status"] == "succeeded" for i in batch["items"]) else "partial"
        batch["updated_at"] = now
        batch["_image_recovery"] = {"at": now, "new_ai_calls": 0}
        db.execute("UPDATE production_cover_batches SET value=? WHERE id=? AND user_id=?", (encoded(batch), batch_id, user))
        db.commit()
        summary.update(applied=True, selected_slots=selected_slots, backup=str(backup_path))
        return summary
    except BaseException:
        db.rollback()
        raise
