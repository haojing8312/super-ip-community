"""Owner-scoped, read-only workflow projection shared by every entry point.

Stages are views over saved business objects, never synthetic execution records.
Reading this module does not poll providers, resume work or adopt results.
"""
from __future__ import annotations

import json

STAGES = (("learning", "学习对标"), ("writing", "改写文案"),
          ("narration", "声音生成"), ("avatar", "数字人视频"),
          ("edit", "网感剪辑"), ("cover", "标题封面"), ("publish", "发布"))
STEP = {kind: index + 1 for index, (kind, _) in enumerate(STAGES)}


def execution_stages(run):
    generation_only = run.get("schema_version") == 2 and run.get("configuration", {}).get("publishing", {}).get("mode", "generate_only") == "generate_only"
    publication = run.get("stage") == "publish" or run.get("_publishing_batch_id") or (run.get("_commands", {}).get("publishing") or {}).get("id")
    stages = STAGES[:-1] if generation_only and not publication else STAGES
    return tuple(part for part in stages if part[0] != "avatar") if run.get("preset_snapshot", {}).get("options", {}).get("avatar", {}).get("mode") == "narration" else stages


def completed_stage(run):
    if run.get("configuration", {}).get("publishing", {}).get("mode", "generate_only") != "generate_only":
        return "publish"
    return "cover" if run.get("schema_version") == 2 and run.get("control_mode") != "manual" else "edit"


def public_problem(error, status=None):
    """Map failure categories to public explanations; never echo raw errors."""
    code = error.get("code") if isinstance(error, dict) else None
    messages = {
        "not_found": ("所需素材或记录暂时不可用，已有结果仍保留。", "请打开原任务，核对并恢复所需素材或记录。"),
        "auth_required": ("登录状态需要更新。", "请重新登录后继续。"),
        "session_changed": ("登录账号已变化。", "请登录原账号后继续。"),
        "invalid_session": ("登录状态已失效。", "请重新登录后继续。"),
        "input_changed": ("口播稿或素材已有修改。", "请核对当前稿件与选用结果后继续。"),
        "estimate_scope_changed": ("本次素材或积分规则已变化。", "请重新查看预计积分并确认后继续。"),
        "estimate_range_changed": ("本次所需积分超出预计范围。", "请重新确认剩余费用，已有结果会保留。"),
        "submission_limit_exceeded": ("本次提交所需积分超过单条上限。", "后续付费提交已停止，请核对原任务，已有结果会保留。"),
        "source_not_current": ("选用的视频或声音已变化。", "请核对当前选用结果后继续。"),
        "asset_changed": ("使用的素材已变化。", "请重新选择素材后继续。"),
        "production_unavailable": ("本机制作组件尚未准备好。", "请在设置中完成准备后继续。"),
        "service_restart": ("上次制作因服务重启而中断。", "请继续原任务，已完成的结果会保留。"),
        "submission_unknown": ("暂时无法确认原任务是否提交成功。", "请查询原任务，避免重复生成或发布。"),
        "submission_uncertain": ("暂时无法确认原任务是否提交成功。", "请查询原任务，避免重复生成或发布。"),
        "cloud_result_pending": ("云端任务的结果尚未取回。", "请继续查询原任务。"),
        "reconciliation_required": ("原任务的结果需要核对。", "请继续查询原任务。"),
        "cloud_generation_failed": ("云端生成未完成，已有结果仍保留。", "请查看失败原因后重试这一步。"),
        "insufficient_points": ("可用积分不足。", "请补充积分后继续制作。"),
        "insufficient_balance": ("可用余额不足。", "请补充余额后继续制作。"),
        "invalid_output": ("生成的文件无法完整播放。", "请重新生成这一步。"),
        "edit_cache_changed": ("剪辑工程文件已变化。", "请重新选择视频后剪辑。"),
        "motion_output_save_failed": ("剪辑文件暂时无法保存，已有素材和规划已保留。", "请稍后继续原任务，无需重新生成已有素材。"),
        "motion_presenter_frames": ("人物画面准备未达到核对后的帧数。", "原视频和配音已保留，请查看具体原因后继续。"),
        "edit_video_coverage": ("人物视频没有覆盖完整口播时间。", "请核对已选视频，已有声音与结果保留。"),
        "edit_output_coverage": ("成片的画面或声音未覆盖完整时间轴。", "已有工程保留，请继续检查和导出。"),
        "edit_clock_unavailable": ("暂时无法核对素材的音视频时间。", "请检查素材与视频组件，已有结果保留。"),
        "adu_layout_unsupported": ("当前模板不支持已选视频画幅。", "请更换兼容模板，复用已有配音和人物视频继续。"),
        "template_input_mismatch": ("模板与当前人物方式或画幅不匹配。", "请更换剪辑模板后继续，已有素材保留。"),
        "waiting_confirmation": ("制作等待继续。", "可继续原任务，按本次配置完成后续步骤。"),
        "manual_takeover": ("已转为逐步制作。", "完成修改后可继续自动制作。"),
        "user_paused": ("自动制作已暂停。", "可逐步修改，或继续自动制作。"),
        "submission_budget_exceeded": ("本次后续提交预算不足。", "请重新确认剩余步骤的费用与预算后继续。"),
        "authorization_expired": ("本次制作授权已到期。", "请重新确认剩余制作与发布范围。"),
        "primary_edit_failed": ("主版本剪辑失败，自动制作已停止。", "请查看失败详情后继续原任务，已有配音、视频和备选版本保留。"),
        "studio_auth_required": ("WorkBuddy 登录已失效，AI 剪辑已停止。", "请到设置中心检查 AI 工具登录，完成后继续原任务；已有配音和视频保留。"),
        "studio_quota_required": ("AI 工具额度或余额不足。", "请补充额度后继续原任务，已完成片段保留。"),
        "studio_rate_limited": ("AI 工具请求过于频繁。", "请稍后继续原任务，已完成片段保留。"),
        "studio_agent_failed": ("AI 剪辑执行失败，后续步骤已停止。", "请查看故障资料并检查 AI 工具状态，再继续原任务；已有配音和视频保留。"),
        "studio_tools_unavailable": ("AI 剪辑工具连接失败，本次剪辑已停止。", "请检查 AI 工具连接后继续原任务，已有素材和生成结果保留。"),
        "studio_tools_timeout": ("等待 AI 剪辑工具连接超时，本次剪辑已停止。", "请检查 AI 工具状态后继续原任务，已有素材和生成结果保留。"),
        "studio_no_tool_execution": ("AI 未执行剪辑操作，尚未生成成片。", "请查看故障资料后继续原任务，已有配音和视频保留。"),
        "download_failed": ("参考视频未能读取。", "请更换链接或上传视频。"),
        "transcription_failed": ("参考视频的文字未提取完成。", "请检查视频声音，或补充参考原文。"),
        "rewrite_failed": ("口播稿未能完整生成。", "请打开正文，保留已有文字后修改或重新生成。"),
        "channel_cover_failed": ("部分渠道封面未完成。", "请打开标题封面，处理对应渠道后继续。"),
        "channel_copy_failed": ("发布标题与正文未能完整生成。", "请打开标题封面，保留已有内容后继续。"),
        "publication_source_changed": ("当前成片或发布资料已变化，原计划仍保留。", "请前往当前内容的发布准备，重新确认未提交的账号。"),
        "invalid_source": ("分享链接无法识别。", "请更换有效链接，或上传参考视频。"),
        "unsafe_url": ("该链接不是支持的公开作品地址。", "请更换作品分享链接，或上传参考视频。"),
        "parse_failed": ("参考视频的可用内容未能读取。", "请更换链接，或上传参考视频。"),
        "platform_unavailable": ("参考平台暂时无法访问。", "请稍后重试读取，或上传参考视频。"),
        "publication_needs_attention": ("部分发布账号需要处理。", "请打开原发布记录逐个查看账号，已发布的作品无需重发。"),
        "manual_publication_pending": ("发布清单已准备，等待你在官方页面完成。", "请打开人工发布清单，发布后登记结果；工作台不会自动发表。"),
        "manual_publishing_required": ("本次发布需要转入人工清单。", "请处理原任务后准备人工清单，原记录和素材会保留。"),
        "publication_review_required": ("成片与发布资料已保存，等待你查看。", "确认当前作品与账号后，可继续本次发布。"),
        "publication_time_missed": ("所选发布时间已经过去。", "请重新选择时间并确认发布安排。"),
        "model_authorization_required": ("所选声音模型不在本次授权范围内。", "请重新确认模型与预计费用。"),
        "default_model_authorization_required": ("本次生成方式需要确认后台默认配置。", "请查看生成方式并重新确认授权。"),
    }
    if not code and status not in {"failed", "interrupted", "reconciliation_required"}:
        return None
    message, action = messages.get(code, ("这一步暂时未能完成，已有结果仍保留。", "请打开原任务查看详情，处理后继续。"))
    return {"code": code if code in messages else status or "step_failed", "message": message, "next_action": action}


def tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def owned(db, available, table, user, identifier):
    if not identifier or table not in available:
        return None
    row = db.execute(f"SELECT value FROM {table} WHERE user_id=? AND id=?", (user, identifier)).fetchone()
    return json.loads(row[0]) if row else None


def manual_selection(db, user, run):
    """Observe the user's current valid chain without changing controller state."""
    if run.get("control_mode") != "manual":
        return None
    try:
        from .production import _current, _workspace, _stale
        failure = lambda status, code, message: ValueError(code)
        creation = _current(db, user, run["project_id"], failure, require=False)
        if not creation or not creation.get("approved"):
            return None
        workspace = _workspace(db, user, run["project_id"])
        available = tables(db)
        jobs = {}
        for kind, identifier in workspace["selected"].items():
            if kind not in {"narration", "avatar", "captions", "edit", "cover"}:
                continue
            job = owned(db, available, "production_jobs", user, identifier)
            if job and job["status"] == "succeeded" and job.get("project_id") == run["project_id"] and not _stale(db, user, job, failure):
                jobs[kind] = job
        goal = run.get("configuration", {}).get("publishing", {}).get("mode", "generate_only")
        completed = goal == "generate_only" and "edit" in jobs
        if goal != "generate_only":
            batch_id = (run.get("_commands", {}).get("publishing") or {}).get("id")
            if batch_id:
                from .workflow_execution_publish import publication_tree, publication_state
                batches, targets = publication_tree(db, user, batch_id)
                completed = bool(batches and jobs.get("edit") and batches[0].get("media_job_id") == jobs["edit"].get("output", {}).get("media_job_id") and publication_state(batches[0], targets) == "completed")
            if "workflow_publications" in available and jobs.get("edit"):
                media_id = jobs["edit"].get("output", {}).get("media_job_id")
                required = {(account["platform"], account["account_id"]) for account in run.get("configuration", {}).get("publishing", {}).get("accounts", [])}
                published = set()
                from .workflow_execution_publish import publication_tree
                for row in db.execute("SELECT b.id FROM workflow_publications w JOIN publishing_batches b ON b.id=w.batch_id AND b.user_id=w.user_id WHERE w.user_id=? AND w.run_id=? AND json_extract(b.value,'$.media_job_id')=?", (user, run["id"], media_id)):
                    _, targets = publication_tree(db, user, row[0])
                    published.update((target["platform"], target["account_id"]) for target in targets if target.get("status") == "published")
                completed = completed or bool(required and required <= published)
        return {"completed": completed, "jobs": jobs, "creation": creation}
    except (ValueError, KeyError, TypeError):
        return None


def execution_summary(run, *, manual=None):
    """Constant-size list projection; no jobs, files or publishing scans."""
    stage = run.get("stage", "narration")
    stage = "edit" if stage == "captions" else "publish" if stage == "completed" else stage
    mode = run.get("control_mode", "automatic")
    publication = run.get("_publication_summary")
    display_status = "scheduled" if publication and publication.get("status") == "scheduled" and run["status"] == "running" else run["status"]
    from .workflow_prerequisite_recovery import legacy_missing_prerequisite
    if legacy_missing_prerequisite(run):display_status = 'failed'
    automatic_quote = mode != "manual" and (run.get("configuration", {}).get("fee_policy") or run.get("fee_policy")) == "automatic" and run["status"] == "waiting_confirmation"
    if automatic_quote:
        display_status = "running"
    goal_completed = run["status"] == "completed" or bool(manual and manual["completed"])
    if goal_completed:
        display_status = "completed"
        stage = completed_stage(run)
    return {"id": run["id"], "project_id": run["project_id"], "version": run["version"],
        "schema_version": run.get("schema_version", 1), "video_aspect": run.get("preset_snapshot", {}).get("options", {}).get("video_aspect"), "presenter_mode": run.get("preset_snapshot", {}).get("options", {}).get("avatar", {}).get("mode", "presenter"),
        "control_version": run.get("control_version", 1), "control_mode": mode,
        "status": display_status, "current_stage": stage, "business_number": run.get("business_number"),
        "controller_status": run["status"], "goal_status": "completed" if goal_completed else "pending",
        "publication": publication, "start_schedule": run.get("configuration", {}).get("schedule"),
        "waiting_for": run.get("_waiting_for"),
        "goal": run.get("configuration", {}).get("publishing", {}).get("mode", "generate_only"), "goal_completed": goal_completed, "summary": True,
        "blocking_reason": public_problem({"code": "manual_takeover" if mode == "manual" else (run.get("error") or {}).get("code") or run.get("paused_reason") or run["status"]}, run["status"]) if not goal_completed and run["status"] not in {"running", "completed", "scheduled", "queued"} and not automatic_quote else None,
        "stages": [{"id": kind, "label": label} for kind, label in execution_stages(run)], "children": [], "allowed_actions": [],
        "resume_target": {"source": "projects", "id": run["project_id"], "project_id": run["project_id"], "run_id": run["id"], "stage": stage, "step": STEP.get(stage, 7)},
        "created_at": run.get("created_at"), "updated_at": run.get("updated_at")}


def asset_preparation(db, user, run):
    if run.get("status") != "waiting_confirmation":
        return None
    present = tables(db)
    if not {"cloud_upload_parents", "cloud_media_upload_sessions"} <= present:
        return None
    values = [json.loads(row[0]) for row in db.execute("SELECT s.value FROM cloud_media_upload_sessions s JOIN cloud_upload_parents p ON p.user_key=s.user_key AND p.request_id=s.request_id WHERE p.user_key=? AND p.parent_id=? LIMIT 32", (user, "workflow:" + run["id"]))]
    if not values or all(v.get("status") == "ready" for v in values):
        return None
    total = sum(int(v.get("size", 0)) for v in values)
    done = sum(int(v.get("size", 0)) if v.get("status") in {"completing", "validating", "ready"} else int(v.get("bytesDone", 0)) for v in values)
    return {"phase": "validating" if done >= total else "uploading", "bytes_done": min(done, total), "bytes_total": total}


def execution_view(db, user, run):
    available = tables(db)
    manual = manual_selection(db, user, run)
    goal_completed = run["status"] == "completed" or bool(manual and manual["completed"])
    project = owned(db, available, "video_copy_projects", user, run["project_id"]) or {}
    creation_id = (run.get("creation") or {}).get("id")
    creation = owned(db, available, "creations", user, creation_id)
    mode = run.get("control_mode", "automatic")
    children = []
    stage_labels = dict(STAGES)

    def child(stage, identifier, status, *, kind=None, job=None, attempt=None):
        job = job or {}
        # Only public business identifiers are projected. Paths, prompts and
        # provider payloads must never escape through the navigation object.
        target = {"source": "projects", "id": run["project_id"],
                  "project_id": run["project_id"], "run_id": run["id"],
                  "stage": stage, "step": STEP[stage], "child_id": identifier,
                  "job_id": job.get("id"), "kind": kind or stage}
        for name in ("template_id", "segment_id", "account_id"):
            if isinstance(job.get(name), str):
                target[name] = job[name]
        item = {"id": identifier, "stage": stage, "kind": kind or stage,
                "label": str(job.get("display_name") or job.get("effect_name") or job.get("account_name") or stage_labels[stage]),
                "status": status, "job_id": job.get("id"), "attempt": attempt,
                "required": kind not in {"template", "segment", "account"},
                "business_number": job.get("business_number"),
                "updated_at": job.get("updated_at"), "resume_target": target,
                "result_available": status in {"succeeded", "completed", "published"},
                "error": public_problem(job.get("error"), status)}
        children.append(item)
        return item

    source_id = project.get("source_id")
    source = owned(db, available, "video_sources", user, source_id)
    learning_id = (project.get("generated_origin") or {}).get("run_id")
    learning = owned(db, available, "learning_runs", user, learning_id)
    if learning:
        child("learning", learning_id, learning.get("status", "unknown"), job=learning)
    elif source:
        child("learning", source_id, "succeeded", kind="source", job=source)
    if creation:
        child("writing", creation_id, "succeeded" if (run.get("creation") or {}).get("revision") else "draft", job=creation)
    for name, table, stage, label in (("download", "video_download_jobs", "learning", "读取参考视频"),
            ("transcription", "video_transcription_jobs", "learning", "提取参考文案"), ("rewrite", "video_copy_runs", "writing", "生成口播稿"),
            ("metadata", "production_jobs", "cover", "生成发布文案")):
        identifier = (run.get("_commands", {}).get(name) or {}).get("id")
        job = owned(db, available, table, user, identifier)
        if job:
            node = child(stage, identifier, job.get("status", "pending"), kind=name, job=job)
            node["label"] = label
    for part in run.get("steps", []):
        stage = "edit" if part["kind"] == "captions" else part["kind"]
        if stage not in STEP:
            continue
        job = owned(db, available, "production_jobs", user, part.get("job_id"))
        node = child(stage, part.get("request_id") or f'{run["id"]}:{part["kind"]}',
              (job or {}).get("status", part["status"]), kind=part["kind"], job=job,
              attempt=part.get("attempt"))
        if not job and part.get("error"):
            node["error"] = public_problem(part["error"], part["status"])
    if manual:
        for kind, job in manual["jobs"].items():
            stage = "edit" if kind == "captions" else kind
            for existing in children:
                if existing["kind"] == kind and existing.get("job_id") != job["id"]:
                    existing["required"] = False
            existing = next((node for node in children if node.get("job_id") == job["id"]), None)
            if existing:
                existing["required"] = True
            else:
                child(stage, job.get("request_id") or job["id"], "succeeded", kind=kind, job=job)
    # Native variants belong only to the exact source video referenced by this
    # run, never all jobs that happen to share a project.
    job_ids = {part.get("job_id") for part in run.get("steps", [])}
    if "production_edit_batches" in available:
        for row in db.execute("SELECT value FROM production_edit_batches WHERE user_id=? AND project_id=? ORDER BY rowid", (user, run["project_id"])).fetchall():
            batch = json.loads(row[0])
            explicit_batch = (run.get("_commands", {}).get("edit-batch") or {}).get("id")
            if run.get("schema_version") == 2 and batch["id"] != explicit_batch:
                continue
            if batch.get("source_job_id") not in job_ids:
                continue
            group = child("edit", batch["id"], batch.get("_submission_status", "pending"), kind="edit_batch")
            group.update(label="剪辑版本", required=False)
            for variant in batch.get("children", []):
                job = owned(db, available, "production_jobs", user, variant.get("job_id"))
                details = dict(job or {})
                details["template_id"] = variant.get("effect_id")
                node = next((node for node in children if job and node.get("job_id") == job["id"]), None)
                if node is None:
                    node = child("edit", variant.get("request_id") or variant.get("job_id") or batch["id"], (job or {}).get("status", "failed" if variant.get("error") else "pending"), kind="template", job=details)
                node.update(kind="template")
                if variant.get("effect_id"):
                    node["resume_target"]["template_id"] = variant["effect_id"]
                node["parent_id"] = batch["id"]
                node["required"] = node.get("required", False) or (run.get("schema_version") == 2 and variant.get("effect_id") == run.get("configuration", {}).get("editing", {}).get("primary_effect_id"))
                from .editing_methods import NAMES
                # Catalog labels are product-facing; raw effect identifiers
                # remain diagnostic identifiers rather than display text.
                node["label"] = NAMES.get(variant.get("effect_id"), "剪辑版本")
                node["error"] = public_problem((job or {}).get("error") or variant.get("error"), node["status"])
                job_ids.add((job or {}).get("id"))
    # The empty controller step is not another editing job. Once the exact
    # primary variant is bound, its current state owns this stage, including
    # while a previously failed original job is being resumed. Keep the saved
    # controller history untouched; do not let it mask the actual task.
    primary = run.get("configuration", {}).get("editing", {}).get("primary_effect_id")
    if run.get("schema_version") == 2 and primary and any(
            node["kind"] == "template" and node.get("job_id") and node["required"]
            and node["resume_target"].get("template_id") == primary for node in children):
        children[:] = [node for node in children if not (node["kind"] == "edit" and not node.get("job_id"))]
    # Long-edit progress is already saved on the production job. Reading it
    # requires no filesystem access and does not re-open renderers.
    for identifier in list(job_ids):
        job = owned(db, available, "production_jobs", user, identifier)
        if not job:
            continue
        for segment in ((job.get("agent_edit") or {}).get("long_edit") or {}).get("segments", []):
            node = child("edit", f'{identifier}:{segment["id"]}', segment.get("status", "pending"), kind="segment",
                         job={"id": identifier, "segment_id": segment["id"], "error": segment.get("error")})
            parent = next((node for node in children if node.get("job_id") == identifier and node["kind"] != "segment"), None)
            node["parent_id"] = parent["id"] if parent else identifier
            node["index"] = segment.get("index")
            node["label"] = f'第 {int(segment.get("index", 0)) + 1} 段'
    channel_batch_id = (run.get("_commands", {}).get("channel-covers") or {}).get("id")
    channel_batch = owned(db, available, "production_cover_batches", user, channel_batch_id)
    if channel_batch:
        from .production_title_cover import NAMES as CHANNEL_NAMES
        group = child("cover", channel_batch_id, channel_batch.get("status", "pending"), kind="cover_batch")
        group.update(label="渠道封面", required=False)
        for part in channel_batch.get("items", []):
            job = owned(db, available, "production_jobs", user, part.get("job_id"))
            node = child("cover", part["request_id"], (job or {}).get("status", part["status"]), kind="channel_cover", job=job)
            names = list(dict.fromkeys(CHANNEL_NAMES.get(slot.split(":")[0], "渠道") for slot in part.get("slots", [])))
            node.update(parent_id=channel_batch_id, label=("、".join(names) or "渠道") + "封面", required=True)
    media_ids = set()
    for identifier in job_ids:
        job = owned(db, available, "production_jobs", user, identifier)
        if job:
            media_ids.add((job.get("output") or {}).get("media_job_id"))
    if {"publishing_batches", "publishing_targets"} <= available:
        effective_ids, batch_ids = set(), set()
        explicit = (run.get("_commands", {}).get("publishing") or {}).get("id")
        if run.get("schema_version") == 2 and explicit:
            from .workflow_execution_publish import publication_tree
            actual_batches, effective = publication_tree(db, user, explicit)
            effective_ids = {target["id"] for target in effective}
            batch_ids = {batch["id"] for batch in actual_batches}
        valid_media_ids = [identifier for identifier in media_ids if identifier]
        placeholders = ",".join("?" for _ in valid_media_ids) or "NULL"
        for row in db.execute(f"SELECT value FROM publishing_batches WHERE user_id=? AND json_extract(value,'$.media_job_id') IN ({placeholders}) ORDER BY rowid", (user, *valid_media_ids)).fetchall():
            batch = json.loads(row[0])
            if run.get("schema_version") == 2 and batch["id"] not in batch_ids:
                continue
            if not batch.get("media_job_id") or batch["media_job_id"] not in media_ids:
                continue
            group = child("publish", batch["id"], batch.get("status", "pending"), kind="publication_batch")
            group.update(label="发布账号", required=False)
            for target_row in db.execute("SELECT value FROM publishing_targets WHERE user_id=? AND batch_id=? ORDER BY rowid", (user, batch["id"])).fetchall():
                target_job = json.loads(target_row[0])
                node = child("publish", target_job["id"], target_job.get("status", "pending"), kind="account", job=target_job)
                node["parent_id"] = batch["id"]
                node["required"] = run.get("schema_version") == 2 and target_job["id"] in effective_ids
                node["resume_target"].update(source="publishing", id=batch["id"], publishing_batch_id=batch["id"],
                                             target_id=target_job["id"], platform=target_job.get("platform"))
    if 'manual_publish_plans' in available:
        from .workflow_execution_publish import workflow_source_fingerprint
        try: current_fingerprint=workflow_source_fingerprint(db,user,run)
        except (ValueError,KeyError,TypeError): current_fingerprint=None
        manual_plans=[json.loads(row[0]) for row in db.execute("SELECT value FROM manual_publish_plans WHERE owner_id=? AND json_extract(value,'$.workflow_run_id')=?", (str(user), run['id']))]
        manual_plans=[plan for plan in manual_plans if plan.get('media_job_id') in media_ids and current_fingerprint and plan.get('workflow_source_fingerprint')==current_fingerprint]
        effective={}
        for plan in manual_plans:
            for target in plan['targets']:
                account=(target['platform'],target.get('legacy_account_id') or target['account_id'])
                prior=effective.get(account)
                if not prior or prior['state'] not in {'confirmed_by_user','skipped_by_user'} or target['state'] in {'confirmed_by_user','skipped_by_user'}: effective[account]=target
        for plan in manual_plans:
            group = child('publish', plan['id'], 'pending', kind='publication_batch')
            group.update(label='人工发布清单', required=False)
            for target in plan['targets']:
                state = 'completed' if target['state'] in {'confirmed_by_user', 'skipped_by_user'} else 'needs_user_action'
                if state=='completed' and plan.get('legacy_target_id'):
                    for old in children:
                        location=old.get('resume_target') or {}
                        if location.get('publishing_batch_id')==plan.get('legacy_batch_id') and location.get('target_id')==plan['legacy_target_id']:
                            old.update(required=False,label=(old.get('label') or '发布')+' · 原发布记录')
                node = child('publish', target['id'], state, kind='account', job={**target, 'status': state})
                account=(target['platform'],target.get('legacy_account_id') or target['account_id'])
                node.update(parent_id=plan['id'], required=effective[account]['id']==target['id'], label=target['platform_name']+' · '+target['account_name'])
                node['resume_target'].update(source='publishing', id=plan['id'], publishing_batch_id=plan['id'], target_id=target['id'])
    stages = []
    stage_plan = STAGES if any(item["stage"] == "publish" for item in children) else execution_stages(run)
    for stage, label in stage_plan:
        parts = [item for item in children if item["stage"] == stage]
        states = [item["status"] for item in parts if item["required"]]
        status = "not_applicable" if not parts and stage == "learning" else "pending"
        goal = run.get("configuration", {}).get("publishing", {}).get("mode", "generate_only")
        if stage == "publish" and not parts and goal == "generate_only":
            status = "not_requested"
        if states:
            status = next((state for state in states if state in {"failed", "interrupted", "reconciliation_required"}), None) or next((state for state in states if state not in {"succeeded", "completed", "published"}), "succeeded")
        stages.append({"id": stage, "step": STEP[stage], "label": label, "status": status,
                       "children": parts, "blocking_reason": None, "allowed_actions": [],
                       "resume_target": parts[0]["resume_target"] if parts else None})
    stage = "publish" if run["status"] == "completed" else run.get("stage", "narration")
    if goal_completed:
        stage = completed_stage(run)
    if stage == "captions":
        stage = "edit"
    pending_children = [item for item in children if item["stage"] == stage and item["required"] and item["status"] not in {"succeeded", "completed", "published"}]
    # A controller placeholder can have no job_id while its actual primary
    # variant has failed. Navigate to that concrete task and keep its cause.
    current = next((item for item in pending_children if item.get("job_id") and item["status"] in {"failed", "interrupted"}), None) or next(iter(pending_children), None)
    if current and current["kind"] in {"edit", "template"}:
        segment = next((item for item in children if item.get("job_id") == current.get("job_id") and item["kind"] == "segment" and item["status"] in {"failed", "interrupted"}), None)
        current = segment or current
    target = current["resume_target"] if current else {"source": "projects", "id": run["project_id"], "project_id": run["project_id"], "run_id": run["id"], "stage": stage, "step": STEP.get(stage, 7)}
    publication_id = (run.get("_commands", {}).get("publishing") or {}).get("id")
    if stage == "publish" and not current and publication_id:
        target.update(source="publishing", id=publication_id, publishing_batch_id=publication_id)
    if (run.get("error") or {}).get("code") == "publication_source_changed":
        target = {"source": "projects", "id": run["project_id"], "project_id": run["project_id"], "run_id": run["id"], "stage": "publish", "step": 7}
    from .workflow_prerequisite_recovery import legacy_missing_prerequisite
    restored_prerequisite = legacy_missing_prerequisite(run)
    actions = []
    if mode != "manual" and run["status"] not in {"cancelled", "stale", "completed"}:
        actions.append("takeover")
    if run["status"] in {"paused", "interrupted"}:
        actions.append("resume")
    if run["status"] == "failed" or restored_prerequisite:
        actions.append("retry")
    automatic_quote = mode != "manual" and (run.get("configuration", {}).get("fee_policy") or run.get("fee_policy")) == "automatic" and run["status"] == "waiting_confirmation"
    if run["status"] == "waiting_confirmation" and not automatic_quote:
        actions.append("approve")
    if run["status"] in {"running", "waiting_confirmation"}:
        actions.append("pause")
    if run["status"] not in {"completed", "cancelled", "stale"}:
        actions.append("cancel")
    if current and current.get("job_id") and stage == "edit" and run["status"] in {"failed", "interrupted", "paused", "cancelled", "stale"}:
        original_edit = owned(db, available, "production_jobs", user, current["job_id"]) or {}
        plan = (original_edit.get("agent_edit") or {}).get("long_edit") or {}
        from .motiongit_session import is_motion_job
        if original_edit.get("kind") == "edit" and original_edit.get("execution") != "cloud" and (plan.get("resumable") is True or is_motion_job(original_edit)):
            actions.append("resume_edit")
    from .editing_retirement import retired_selection, MESSAGE
    retired_edit = stage == 'edit' and any(retired_selection(identifier) for identifier in run.get('configuration', {}).get('editing', {}).get('effect_ids', []))
    if retired_edit:
        actions = [action for action in actions if action not in {'resume_edit', 'retry', 'resume', 'approve'}]
        actions.append('choose_template')
    blocked = None
    if run["status"] not in {"running", "completed", "scheduled", "queued"} and not automatic_quote:
        blocked = public_problem({"code": "manual_takeover" if mode == "manual" else (run.get("error") or {}).get("code") or run.get("paused_reason") or run["status"]}, run["status"])
        if mode != "manual" and (run.get("error") or {}).get("code") == "primary_edit_failed" and current and current.get("error"):
            blocked = current["error"]
    elif run["status"] == "running" and current and current["status"] in {"failed", "interrupted"}:
        blocked = current.get("error") or public_problem(None, current["status"])
    if retired_edit:
        blocked = {'code': 'editing_engine_retired', 'message': MESSAGE, 'next_action': '使用原素材选择当前模板重新剪辑。'}
    if goal_completed:
        blocked = None
        actions = ["cancel"] if run["status"] not in {"completed", "cancelled", "stale"} else []
    if run.get("_start_plan") and not run.get("_schedule_started_at"):
        actions = []
    from .workflow_speech import waiting_request
    speech_wait = waiting_request(db, available, user, {
        item["job_id"] for item in children if item.get("job_id") and item["stage"] == stage
        and item["status"] in {"running", "queued", "interrupted", "failed"}
    }) if not goal_completed and run["status"] not in {"cancelled", "stale"} else None
    for item in stages:
        if item["id"] == stage:
            item.update(blocking_reason=blocked, allowed_actions=actions, resume_target=target)
            if restored_prerequisite and not goal_completed:item['status'] = 'failed'
    return {"id": run["id"], "project_id": run["project_id"], "version": run["version"],
            "schema_version": run.get("schema_version", 1), "video_aspect": run.get("preset_snapshot", {}).get("options", {}).get("video_aspect"), "presenter_mode": run.get("preset_snapshot", {}).get("options", {}).get("avatar", {}).get("mode", "presenter"), "automation": run.get("configuration") if run.get("schema_version") == 2 else None,
            "business_number": run.get("business_number"), "goal": run.get("configuration", {}).get("publishing", {}).get("mode", "generate_only"), "goal_completed": goal_completed,
            "controller_status": run["status"], "goal_status": "completed" if goal_completed else "pending",
            "next_action": {"label": "查看成片与封面" if stage == "cover" else "前往发布准备", "target": {"source": "projects", "id": run["project_id"], "project_id": run["project_id"], "run_id": run["id"], "stage": "cover" if stage == "cover" else "publish", "step": 6 if stage == "cover" else 7}} if goal_completed and run.get("configuration", {}).get("publishing", {}).get("mode", "generate_only") == "generate_only" else None,
            "control_version": run.get("control_version", 1), "control_mode": mode,
            "status": "completed" if goal_completed else "running" if automatic_quote else "scheduled" if (run.get("_publication_summary") or {}).get("status") == "scheduled" and run["status"] == "running" else "failed" if restored_prerequisite else run["status"],
            "publication": run.get("_publication_summary"), "current_stage": stage, "stages": stages, "children": children,
            "waiting_for": run.get("_waiting_for"),
            "speech_wait": speech_wait,
            "asset_preparation": asset_preparation(db, user, run),
            "blocking_reason": blocked, "allowed_actions": actions, "resume_target": target,
            "created_at": run.get("created_at"), "updated_at": run.get("updated_at")}


def project_executions(db, user, project_id):
    if "production_runs" not in tables(db):
        return []
    return [execution_view(db, user, json.loads(row[0])) for row in db.execute(
        "SELECT value FROM production_runs WHERE user_id=? AND project_id=? ORDER BY rowid DESC LIMIT 100",
        (user, project_id)).fetchall()]


def current_execution(db, user, project_id, *, detail=True):
    """Use explicit current identity; never infer it from a past failure."""
    available = tables(db)
    if "production_runs" not in available:
        return None
    if "workflow_current_runs" in available:
        row = db.execute("SELECT r.value FROM workflow_current_runs c JOIN production_runs r "
            "ON r.id=c.run_id AND r.user_id=c.user_id AND r.project_id=c.project_id "
            "WHERE c.user_id=? AND c.project_id=?", (user, project_id)).fetchone()
        if row:
            saved = json.loads(row[0])
            return execution_view(db, user, saved) if detail else execution_summary(saved, manual=manual_selection(db, user, saved))
    row = db.execute("SELECT value FROM production_runs WHERE user_id=? AND project_id=? "
        "AND status IN ('running','paused','waiting_confirmation','interrupted') ORDER BY rowid DESC LIMIT 1",
        (user, project_id)).fetchone()
    if not row:
        return None
    saved = json.loads(row[0])
    return execution_view(db, user, saved) if detail else execution_summary(saved, manual=manual_selection(db, user, saved))
