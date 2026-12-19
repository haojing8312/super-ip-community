"""Owner-scoped, read-only task history across existing local journals.

The catalog selects metadata, not prompts, logs or result bodies. Detail reads
use the same owner predicate. No remote polling, task recovery or file access.
"""
import base64
import json
import binascii
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import HTTPException
from .task_timing import timing, instant, seconds, nonnegative, public_execution
from .business_number_store import owned_numbers

TABLES = {
    "acquisition": ("lead_runs", "id", "owner"),
    "connector": ("connector_workflows", "id", "owner"),
    "replica": ("remix_jobs", "id", "user_id"),
    "preparation_speech": ("preparation_speech_jobs", "id", "user_id"),
    "content_prepare": ("content_prepare_runs", "id", "user_id"),
    "creation_writing": ("creation_writing_runs", "id", "user_id"),
    "preparation": ("publish_preparation_jobs", "id", "user_id"),
    "covers": ("production_cover_batches", "id", "user_id"),
    "projects": ("video_copy_projects", "id", "user_id"),
    "writing": ("video_copy_runs", "id", "user_id"),
    "production": ("production_jobs", "id", "user_id"),
    "learning": ("learning_runs", "id", "user_id"),
    "media": ("media_jobs", "id", "user_id"),
    "cloud": ("cloud_media_remote_jobs", "remote_job_id", "user_key"),
    "transcription": ("video_transcription_jobs", "id", "user_id"),
    "publishing": ("publishing_batches", "id", "user_id"),
    "manual_publishing": ("manual_publish_plans", "id", "owner_id"),
    "editing": ("ai_edit_projects", "id", "user_id"),
    "handoffs": ("media_handoffs", "id", "user_id"),
    "voices": ("voice_synthesis_jobs", "id", "user_id"),
    "scenes": ("avatar_scene_batches", "id", "user_id"),
    "orchestration": ("production_runs", "id", "user_id"),
    "downloads": ("video_download_jobs", "id", "user_id"),
    "reviews": ("copy_review_runs", "id", "user_id"),
}
NAMES = {"acquisition": "智能获客", "preparation_speech": "视频内容识别", "content_prepare": "视频发布信息", "creation_writing": "正文生成", "creations": "写稿", "preparation": "标题封面", "covers": "渠道封面", "voices": "配音", "scenes": "形象场景图", "orchestration": "一键成片", "downloads": "视频导入", "reviews": "文案检查",
         "projects": "创作流程", "writing": "口播稿", "scripts": "口播稿", "brain": "对标分析",
         "topics": "选题", "marketing": "营销文案", "narration": "配音", "tts": "配音", "audio_generate": "配音",
         "avatar": "数字人视频（未剪辑）", "lip_sync": "数字人视频（未剪辑）", "photo_avatar": "图片数字人视频",
         "economy_avatar": "数字人视频（未剪辑）", "captions": "字幕", "edit": "剪辑", "cover": "封面",
         "metadata": "标题文案", "media": "视频记录", "cloud": "云端生成", "learning": "对标与选题",
         "transcription": "提取参考文案", "publishing": "发布", "editing": "AI 剪辑", "handoffs": "外部协作",
         "voice_clone": "声音克隆", "image_generate": "生成图片", "video_generate": "生成视频"}
STATUS = {"stopping": "正在停止后续生成", "input_changed": "文案已修改，封面需核对", "queued": "等待开始", "running": "进行中", "processing": "进行中", "submitting": "正在提交",
          "uploading": "正在上传", "accepted": "已接收", "creating_flow": "正在准备发布",
          "succeeded": "已完成", "completed": "已完成", "failed": "未完成", "cancelled": "已取消",
          "interrupted": "已中断", "draft": "草稿", "reviewing": "待继续", "approved": "待制作",
          "reconciliation_required": "结果待核对", "paused": "已暂停", "published": "已发布",
          "submitted": "等待发布结果", "awaiting_workbuddy": "等待外部工具", "needs_user_action": "需要处理",
          "partial": "部分完成", "scheduled": "等待定时发布", "ready": "已有成片"}
RUNNING = {"stopping", "queued", "running", "processing", "submitting", "uploading", "accepted", "submitted", "scheduled", "creating_flow"}
ENDED = {"succeeded", "completed", "published", "cancelled", "ready"}
META_FIELDS = ("status", "kind", "operation", "project_id", "source_id", "creation_id", "revision", "current_creation_id",
               "source_job_id", "parent_run_id", "cloud_job_id", "media_job_id", "result_job_id", "requestId", "request_id", "stage",
               "created_at", "createdAt", "started_at", "finished_at", "startedAt", "finishedAt", "updated_at", "origin", "execution")


NAMES["replica"] = "视频复刻"
NAMES['connector'] = '连接器成片准备'
NAMES['manual_publishing'] = '人工发布清单'
META_FIELDS += ("replica_revision",)
STATUS.update(preparing="正在准备", quoted="等待确认", attention="需要处理")


def text(value, limit=240):
    return value[:limit] if isinstance(value, str) else ""


def obj(value):
    return value if isinstance(value, dict) else {}


def state(status):
    return "running" if status in RUNNING else "ended" if status in ENDED else "attention"


def key(source, identifier):
    return source + ":" + identifier


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _catalog(db, user):
    tables = _tables(db)
    numbers = owned_numbers(db, user)
    records = {}
    fields = ",".join("'createdAt',COALESCE(json_extract(value,'$.createdAt'),json_extract(value,'$.timing.createdAt'))" if name == "createdAt"
                      else "'%s',json_extract(value,'$.%s')" % (name, name) for name in META_FIELDS)
    for source, (table, identifier, owner) in TABLES.items():
        if table not in tables:
            continue
        # Fixed SQL field names; all request data is parameterized.
        sql = (f"SELECT {identifier},json_object({fields},'_ordinal',rowid,"
               "'title',substr(COALESCE(NULLIF(json_extract(value,'$.title'),''),NULLIF(json_extract(value,'$.product'),''),"
               "NULLIF(json_extract(value,'$.name'),''),json_extract(value,'$.inputs.title'),json_extract(value,'$.inputs.product_name'),"
               "json_extract(value,'$.inputs.industry'),json_extract(value,'$.original_filename'),json_extract(value,'$.snapshot.title'),''),1,240),"
               "'learning_run_id',json_extract(value,'$.generated_origin.run_id'),"
               "'output_media_id',json_extract(value,'$.output.media_job_id'),"
               "'billing_status',CASE WHEN json_extract(value,'$.execution.actualPoints') IS NOT NULL THEN 'settled' ELSE COALESCE(json_extract(value,'$.result.billing.status'),json_extract(value,'$.cloud_billing.status')) END,"
               "'final_points',COALESCE(json_extract(value,'$.execution.actualPoints'),json_extract(value,'$.result.billing.finalPoints'),json_extract(value,'$.cloud_billing.finalPoints')),"
               "'model',COALESCE(json_extract(value,'$.execution.modelCode'),json_extract(value,'$.model'),json_extract(value,'$.output.model'),json_extract(value,'$.inputs.options.model_code'),json_extract(value,'$._runner_inputs._agent_model')),"
               "'duration_seconds',COALESCE(json_extract(value,'$.output.duration'),json_extract(value,'$.output_metadata.duration'),json_extract(value,'$.result.durationSeconds'))) "
               f"FROM {table} WHERE {owner}=? ORDER BY rowid")
        if source == "replica":
            sql = sql.replace(" ORDER BY rowid", " AND json_extract(value,'$.replica.scenario') IN ('store_visit','commerce','walking','dance','omni_reference','viral') ORDER BY rowid")
        for row in db.execute(sql, (user,)):
            value = json.loads(row[1])
            if source == 'connector' and 'production_runs' in tables and db.execute(
                'SELECT 1 FROM production_runs WHERE user_id=? AND id=? AND request_id=?',
                (user,str(row[0]),value.get('request_id'))).fetchone():
                continue  # The original WFL becomes the ordinary workflow row.
            value.update(id=str(row[0]), source=source, key=key(source, str(row[0])))
            if source == 'connector':
                value['status'] = {'preparing':'running','blocked':'needs_user_action'}.get(value['status'],value['status'])
            if source == "replica":
                value.update(status="draft", kind="replica")
                batch_row = db.execute("SELECT value FROM remix_generation_batches WHERE user_id=? AND remix_job_id=? ORDER BY rowid DESC LIMIT 1", (user, str(row[0]))).fetchone() if "remix_generation_batches" in tables else None
                if batch_row:
                    batch = json.loads(batch_row[0])
                    if (batch.get("_scenario") or {}).get("revision") == value.get("replica_revision", 1):
                        value.update(status=batch["status"], model=batch["model_code"], cloud_job_id=next((s.get("job_id") for s in batch["shots"] if s.get("job_id")), None))
            value["business_number"] = numbers.get((table, str(row[0])))
            if source == 'connector':
                value['business_number'] = numbers.get(('production_runs',str(row[0])))
            if source == "cloud":
                execution = public_execution(value.get("execution"))
                value["business_number"] = execution.get("businessNumber")
                for name in ("createdAt", "startedAt", "finishedAt"):
                    if execution.get(name):
                        value[name] = execution[name]
                value["provider_run_seconds"] = execution.get("providerRunSeconds")
            records[value["key"]] = value
    children = {k: [] for k, value in records.items() if value["source"] == "projects"}
    hidden = set()
    for value in records.values():
        if value["source"] in {"writing", "production", "covers"}:
            parent = key("projects", value.get("project_id") or "")
            if parent in children:
                children[parent].append(value["key"])
                hidden.add(value["key"])
    # A cloud job and a saved media file are the same execution, not extra attempts.
    aliases = {}
    for value in records.values():
        if value["source"] == "production":
            for target in (key("cloud", value.get("cloud_job_id") or ""), key("media", value.get("output_media_id") or "")):
                if target in records:
                    aliases[target] = value["key"]
        if value["source"] == "cloud":
            target = key("production", value.get("requestId") or "")
            if target in records:
                aliases[value["key"]] = target
        if value["source"] in {"media", "voices"} and value.get("cloud_job_id"):
            target = key("cloud", value["cloud_job_id"])
            if target in records:
                aliases[value["key"]] = aliases.get(target, target)
        if value["source"] == "handoffs":
            target = key("media", value.get("result_job_id") or value.get("media_job_id") or "")
            if target in records:
                aliases[value["key"]] = target
    # Direct cloud actions can belong to a workflow without a production wrapper.
    if {"cloud_workbench_submissions", "cloud_workbench_quotes"} <= tables:
        for row in db.execute("SELECT s.job_id,json_extract(q.value,'$.project.project_id') FROM cloud_workbench_submissions s "
                              "JOIN cloud_workbench_quotes q ON q.user_id=s.user_id AND q.quote_id=s.quote_id WHERE s.user_id=?", (user,)):
            child, parent = key("cloud", row[0] or ""), key("projects", row[1] or "")
            if child in records and child not in aliases and parent in children:
                children[parent].append(child)
                hidden.add(child)
    hidden.update(aliases)
    for alias, target in aliases.items():
        if target in records:
            records[target].setdefault("related_ids", []).extend([records[alias]["id"], records[alias].get("requestId") or "", records[alias].get("business_number") or ""])
    # Save billing metadata on the canonical execution to avoid charging twice.
    for alias, target in aliases.items():
        if records[alias]["source"] == "cloud" and target in records:
            for field in ("billing_status", "final_points"):
                records[target][field] = records[alias].get(field)
            if records[alias].get("model"):
                records[target]["model"] = records[alias]["model"]
            records[target]["cloud_execution"] = public_execution(records[alias].get("execution"))
            records[target]["cloud_business_number"] = records[alias].get("business_number")
            records[target]["cloud_task_id"] = records[alias]["id"]
    if "production_workspaces" in tables:
        for row in db.execute("SELECT project_id,value FROM production_workspaces WHERE user_id=?", (user,)):
            parent = key("projects", row[0])
            if parent in records:
                records[parent]["selected"] = obj(json.loads(row[1]).get("selected"))
    # Preserve the existing status interpretation of publishing and editing.
    if "publishing_targets" in tables:
        for row in db.execute("SELECT id,batch_id FROM publishing_targets WHERE user_id=?", (user,)):
            parent = records.get(key("publishing", row[1]))
            if parent is not None:
                parent.setdefault("related_ids", []).extend([row[0], numbers.get(("publishing_targets", row[0]), "")])
        counts = {}
        for row in db.execute("SELECT batch_id,status,COUNT(*) FROM publishing_targets WHERE user_id=? GROUP BY batch_id,status", (user,)):
            counts.setdefault(key("publishing", row[0]), {})[row[1]] = row[2]
        for record_key, states in counts.items():
            if record_key not in records:
                continue
            total = sum(states.values())
            if states.get("published", 0) == total:
                records[record_key]["status"] = "published"
            elif states.get("needs_user_action"):
                records[record_key]["status"] = "needs_user_action"
            elif sum(states.get(s, 0) for s in ("published", "failed", "cancelled")) == total:
                records[record_key]["status"] = "partial" if states.get("published") else "failed" if states.get("failed") else "cancelled"
    if {'manual_publish_plans','publishing_targets'} <= tables:
        resolutions = {}
        for row in db.execute("SELECT value FROM manual_publish_plans WHERE owner_id=? AND json_extract(value,'$.legacy_batch_id') IS NOT NULL",(str(user),)):
            plan=json.loads(row[0])
            if plan['targets'][0]['state'] in {'confirmed_by_user','skipped_by_user'}:
                resolutions.setdefault(plan['legacy_batch_id'],set()).add(plan['legacy_target_id'])
        for batch_id, resolved in resolutions.items():
            old=db.execute('SELECT id,status FROM publishing_targets WHERE user_id=? AND batch_id=?',(str(user),batch_id)).fetchall()
            record=records.get(key('publishing',batch_id))
            if record and old and all(r['status'] in {'published','cancelled'} or r['id'] in resolved for r in old):
                record.update(status='completed',manual_resolution=True)
    from .task_activity import EDIT_JOBS, EDIT_REFERENCES
    editing = []
    for table in EDIT_REFERENCES:
        if table in tables:
            if table in EDIT_JOBS:
                editing.extend(dict(row) for row in db.execute(f"SELECT json_extract(value,'$.project_id') AS project_id,json_extract(value,'$.status') AS status,json_extract(value,'$.created_at') AS created_at FROM {table} WHERE user_id=?", (user,)))
            for row in db.execute(f"SELECT id,json_extract(value,'$.project_id') FROM {table} WHERE user_id=?", (user,)):
                parent = records.get(key("editing", row[1] or ""))
                if parent is not None:
                    parent.setdefault("related_ids", []).extend([row[0], numbers.get((table, row[0]), "")])
    for value in records.values():
        if value["source"] == "editing":
            latest = max((job for job in editing if job["project_id"] == value["id"]), key=lambda job: (job["status"] in RUNNING, job["created_at"] or ""), default=None)
            if latest:
                value["status"] = latest["status"]
    # Learning and source records are references, possibly shared by projects.
    references = {}
    for parent in children:
        project = records[parent]
        refs = []
        ancestor = key("learning", project.get("learning_run_id") or "")
        visited = set()
        while ancestor in records and ancestor not in visited:
            visited.add(ancestor)
            refs.append(ancestor)
            ancestor = key("learning", records[ancestor].get("parent_run_id") or "")
        if project.get("source_id"):
            refs.extend(k for k, v in records.items() if v["source"] == "transcription" and v.get("source_id") == project["source_id"])
        references[parent] = refs
        hidden.update(refs)
    return records, children, references, aliases, hidden


def _read(db, user, source, identifier):
    spec = TABLES.get(source)
    if not spec or spec[0] not in _tables(db):
        return None
    table, id_column, owner = spec
    row = db.execute(f"SELECT value FROM {table} WHERE {owner}=? AND {id_column}=?", (user, identifier)).fetchone()
    return json.loads(row[0]) if row else None


def _summary(value, related=(), *, include_codes=False):
    def chronology(row):
        return (row.get("created_at") or row.get("createdAt") or "", row.get("_ordinal", 0), row["key"])
    latest_by_step = {}
    for row in sorted(related, key=chronology):
        latest_by_step[NAMES.get(row.get("kind") or row.get("operation") or row["source"], "制作")] = row
    active = [row for row in related if row.get("status") in RUNNING]
    needing_action = [row for row in latest_by_step.values() if row.get("status") in {"failed", "interrupted", "reconciliation_required"}]
    selected = max(active or needing_action or related, key=chronology, default=value)
    raw_status = selected.get("status") or "draft"
    group = value["source"] == "projects"
    kind = "projects" if group else value.get("kind") or value.get("operation") or value["source"]
    label = STATUS.get(raw_status, "需要处理")
    if value.get('manual_resolution'): label = '已人工登记 · 原记录保留'
    if group and related:
        step = NAMES.get(selected.get("kind") or selected["source"], "制作")
        label = f"{step} · {label}"
        # Completing one step does not complete the workflow.
        if raw_status in {"succeeded", "completed"}:
            label, raw_status = f"{step}已完成 · 待继续", "partial"
        selected_ids = obj(value.get("selected"))
        final = next((row for row in related if row["id"] == selected_ids.get("edit") and row.get("status") == "succeeded"), None)
        if final and raw_status == "partial":
            label, raw_status = "已有成片", "ready"
    if any(row.get("billing_status") in {"awaiting_funds", "awaiting_confirmation"} for row in (related or [selected])):
        label += " · 积分待处理"
        raw_status = "attention"
    codes = {}
    if include_codes:
        codes = {"status_code": raw_status, "operation_code": selected.get("kind") or selected.get("operation") or selected["source"]}
    return {**codes, "key": value["key"], "task_number": value.get("business_number") or value["id"], "target": {"source": value["source"], "id": value["id"]},
            "title": value.get("title") or NAMES.get(kind, "生成任务"), "kind": NAMES.get(kind, "生成任务"),
            "status": label, "state": state(raw_status), "created_at": timing(value)["created_at"],
            "updated_at": selected.get("updated_at") or selected.get("finished_at") or selected.get("created_at"),
            "attempt_count": len(related) if group else 1, "is_workflow": group,
            "requires_attention": raw_status in {"failed", "interrupted", "reconciliation_required", "needs_user_action", "paused_auth", "waiting_confirmation", "attention"}}


def _sort_key(value):
    stamp = instant(value.get("created_at"))
    return (stamp.timestamp() if stamp else 0, value["key"])


def _history_snapshot(store, user, *, include_codes=False):
    """Apply the exact task-center grouping and workflow state for this owner."""
    with store.transaction() as db:
        records, children, refs, aliases, hidden = _catalog(db, user)
        items = [_summary(v, [records[k] for k in children.get(k, [])], include_codes=include_codes) for k, v in records.items() if k not in hidden]
        from .workflow_execution import current_execution, execution_summary, manual_selection
        for item in items:
            record = records[item["key"]]
            if record["source"] == "projects":
                execution = current_execution(db, user, record["id"], detail=False)
            elif record["source"] == "orchestration":
                saved = _read(db, user, "orchestration", record["id"])
                execution = execution_summary(saved, manual=manual_selection(db, user, saved))
            else:
                execution = None
            item["execution"] = execution
            if execution and execution.get("business_number"):
                item["task_number"] = execution["business_number"]
            if execution:
                item["state"] = state(execution["status"])
                item["requires_attention"] = execution["status"] in {"failed", "paused", "interrupted", "waiting_confirmation", "reconciliation_required", "needs_user_action", "stale"} and not execution.get("goal_completed")
                label = next((stage["label"] for stage in execution["stages"] if stage["id"] == execution["current_stage"]), "制作")
                item["status"] = f"{label} · {('等待定时开始' if execution.get('start_schedule') and execution['status']=='scheduled' else STATUS.get(execution['status'], '需要处理'))}"
            else:
                item["requires_attention"] = item.get("requires_attention", False)
    return records, children, refs, items


def _overview_records(items):
    # A project and its current production run may share an execution ID.
    # Collapse only this explicit relationship, never by title or account label.
    unique = {}
    for row in items:
        execution = row.get("execution") or {}
        run_id = execution.get("id")
        identity = ("run", run_id) if run_id else ("item", row["key"])
        if identity in unique and row["target"]["source"] != "projects":
            continue
        unique[identity] = {
            "key": row["key"], "number": row["task_number"], "source": row["target"]["source"],
            "operation": execution.get("current_stage") or row["operation_code"],
            "code": execution.get("status") or row["status_code"],
            "title": row["title"], "kind": row["kind"], "status": row["status"],
            "created": row.get("created_at"),
            "updated": execution.get("updated_at") or row.get("updated_at"),
        }
    return list(unique.values())


def task_overview(store, user):
    """One consistent snapshot, including inactive records beyond the first page."""
    _, _, _, items = _history_snapshot(store, user, include_codes=True)
    return {"items": _overview_records(items)}


def list_history(store, user, *, limit=40, before=None, query="", filter_state="all", kind="", model="", since="", until=""):
    from .task_filters import matches, searchable, validate
    validate(kind, since, until)
    records, children, refs, items = _history_snapshot(store, user)
    running_count = sum(row["state"] == "running" for row in items)
    attention_count = len({(row.get("execution") or {}).get("id") or row["key"] for row in items if row["requires_attention"]})
    attention_seen = set()
    if filter_state == "attention":
        unique = []
        for row in items:
            identity = (row.get("execution") or {}).get("id") or row["key"]
            if row["requires_attention"] and identity not in attention_seen:
                attention_seen.add(identity)
                unique.append(row)
        items = unique
    items = [row for row in items if (filter_state in {"all", "attention"} or row["state"] == filter_state)
             and (query.casefold() in (row["title"] + " " + row["kind"]).casefold() or any(query.casefold() in searchable(records[k]) for k in [row["key"], *children.get(row["key"], []), *refs.get(row["key"], [])]))
             and any(matches(records[k], kind=kind, model=model, since=since, until=until) for k in (children.get(row["key"]) or [row["key"]]))]
    items.sort(key=_sort_key, reverse=True)
    if before:
        try:
            cursor = json.loads(base64.urlsafe_b64decode(before.encode()).decode())
            if not isinstance(cursor, list) or len(cursor) != 2 or type(cursor[0]) not in (float, int) or not isinstance(cursor[1], str):
                raise ValueError()
            items = [row for row in items if _sort_key(row) < tuple(cursor)]
        except (ValueError, UnicodeError, TypeError, binascii.Error):
            raise HTTPException(400, "历史记录位置无效，请刷新重试") from None
    page = items[:limit]
    next_cursor = base64.urlsafe_b64encode(json.dumps(_sort_key(page[-1])).encode()).decode() if len(items) > limit else None
    return {"items": page, "next_cursor": next_cursor, "running_count": running_count, "attention_count": attention_count}


PARAMETERS = {"model_code", "speed", "emotion", "pitch", "volume", "emotion_prompt", "emotion_strength", "dialect",
              "target_seconds", "target_words", "style", "width", "height", "at", "template", "instruction", "remove_silence",
              "voice_volume", "bgm_volume", "prompt_template_id", "prompt_template_version", "language", "seed",
              "voice_modify", "similarity", "denoise", "normalize", "language_boost"}


def _parameters(value):
    # Only business input fields, never config/provider dictionaries.
    result = {}
    for name in PARAMETERS:
        item = value.get(name)
        if isinstance(item, (str, bool, int, float)) and (not isinstance(item, float) or nonnegative(abs(item)) is not None):
            result[name] = item[:6000] if isinstance(item, str) else item
    return result


def _points(remote):
    actual = public_execution(remote.get("execution")).get("actualPoints")
    if actual is not None:
        return actual
    billing = obj(obj(remote.get("result")).get("billing")) or obj(remote.get("cloud_billing"))
    if billing.get("status") != "captured":
        return None
    try:
        amount = Decimal(str(billing.get("finalPoints")))
        return str(amount) if amount.is_finite() and amount >= 0 else None
    except InvalidOperation:
        return None


def _attempt(db, user, meta, *, remote=None, selected=False, reference=False):
    source, identifier = meta["source"], meta["id"]
    value = _read(db, user, source, identifier) or {}
    if source in {"editing", "publishing"}:
        value = {**value, "status": meta.get("status")}
    kind = value.get("kind") or value.get("operation") or source
    inputs = obj(value.get("inputs"))
    options = obj(inputs.get("options"))
    runner = obj(value.get("_runner_inputs"))
    if source == "cloud" and {"cloud_workbench_submissions", "cloud_workbench_quotes"} <= _tables(db):
        prepared = db.execute("SELECT q.value FROM cloud_workbench_submissions s JOIN cloud_workbench_quotes q "
                              "ON q.user_id=s.user_id AND q.quote_id=s.quote_id WHERE s.user_id=? AND s.job_id=?", (user, identifier)).fetchone()
        prepared = obj(json.loads(prepared[0])) if prepared and prepared[0] else {}
        runner = obj(prepared.get("local"))
        options = obj(runner.get("speech_controls"))
        project = obj(prepared.get("project"))
        if project:
            value = {**value, "project_id": project.get("project_id"), "revision": project.get("revision"), "creation_id": project.get("creation_id")}
    result = obj(value.get("output")) or obj(value.get("output_metadata")) or obj(value.get("result"))
    remote = remote or (value if source == "cloud" else {})
    params = {**_parameters(inputs), **_parameters(options), **_parameters(obj(options.get("model_parameters")))}
    cloud_execution = public_execution(remote.get("execution"))
    model = text(cloud_execution.get("modelCode") or value.get("model") or result.get("model") or options.get("model_code") or runner.get("model_code") or runner.get("_agent_model"))
    if model == "provider-default":
        model = ""
    assets = []
    for name in ("voice", "audio", "avatar", "emotion_audio", "video"):
        asset = obj(runner.get(name)) or obj(value.get(name))
        if asset.get("id"):
            assets.append({"role": name, "id": text(asset.get("id")), "name": text(asset.get("name")), "version": asset.get("version") if type(asset.get("version")) is int else None})
    for shot in runner.get("shots", []) if isinstance(runner.get("shots"), list) else []:
        asset = obj(obj(shot).get("avatar"))
        if asset.get("id"):
            assets.append({"role": "avatar", "id": text(asset.get("id")), "name": text(asset.get("name")), "version": asset.get("version") if type(asset.get("version")) is int else None})
    body = text(inputs.get("text") or runner.get("text") or value.get("script"), 30000)
    output_text = ""
    if source == "transcription" and value.get("text_id") and "video_source_texts" in _tables(db):
        row = db.execute("SELECT value FROM video_source_texts WHERE user_id=? AND id=? AND source_id=?", (user, value["text_id"], value.get("source_id"))).fetchone()
        if row:
            transcript = json.loads(row[0])
            output_text = text(transcript.get("text"), 60000)
            model = model or text(transcript.get("model"))
    if source in {"writing", "creation_writing"} and value.get("creation_id") and type(value.get("revision")) is int:
        row = db.execute("SELECT r.value FROM creation_revisions r JOIN creations c ON c.id=r.creation_id WHERE c.user_id=? AND r.creation_id=? AND r.number=?",
                         (user, value["creation_id"], value["revision"])).fetchone() if {"creations", "creation_revisions"} <= _tables(db) else None
        if row:
            output_text = text(json.loads(row[0]).get("body"), 30000)
    if source in {"writing", "creation_writing"} and not output_text:
        output_text = text(obj(value.get("candidate")).get("body") or value.get("preview_body"), 30000)
    if kind == "metadata":
        output_text = "\n".join(text(result.get(k), 10000) for k in ("title", "description"))
    if source == "preparation_speech":
        output_text = text(result.get("text") or obj(value.get("partial_result")).get("text"), 60000)
    if source == "learning":
        candidates = result.get("candidates") or result.get("scripts") or []
        if isinstance(candidates, list):
            output_text = "\n\n".join(text(obj(item).get("title")) + "\n" + text(obj(item).get("body"), 30000) for item in candidates)[:60000]
    file_url = None
    if value.get("status") == "succeeded":
        route = {"production": "production", "media": "media", "cloud": "cloud-media", "preparation": "publish-preparation"}.get(source)
        readable_cloud = source != "cloud" or kind in {"tts", "lip_sync", "photo_avatar", "economy_avatar", "audio_generate"} and (result.get("assetId") or result.get("items"))
        if route and readable_cloud and (source not in {"production", "preparation"} or value.get("_output_path")):
            file_url = f"/api/{route}/jobs/{quote(identifier, safe='')}/file"
    stale = None
    if source == "production" and value.get("creation_id") and {"creations", "creation_revisions"} <= _tables(db):
        project = _read(db, user, "projects", value.get("project_id") or "")
        if project and project.get("current_creation_id"):
            draft = db.execute("SELECT MAX(r.number) FROM creation_revisions r JOIN creations c ON c.id=r.creation_id WHERE c.user_id=? AND c.id=?", (user, project["current_creation_id"])).fetchone()
            if draft and draft[0] is not None:
                stale = project["current_creation_id"] != value["creation_id"] or draft[0] != value.get("revision")
    for asset in assets:
        if "media_assets" in _tables(db):
            current = db.execute("SELECT value FROM media_assets WHERE id=? AND user_id=?", (asset["id"], user)).fetchone()
            if current:
                current = json.loads(current[0])
                if current.get("version") == asset.get("version") and current.get("kind") == "avatar_image":
                    asset["preview_url"] = f"/api/media/assets/{quote(asset['id'], safe='')}/file"
    is_remote = source == "cloud"
    clock = timing(cloud_execution or value) if is_remote else timing(value)
    return {"key": meta["key"], "id": identifier, "business_number": meta.get("business_number"),
            "cloud_business_number": cloud_execution.get("businessNumber"), "kind": kind, "label": NAMES.get(kind, "生成任务"),
            "identifiers": {"workflow_id": text(value.get("project_id")) or None, "execution_id": identifier,
                            "cloud_job_id": text(remote.get("id")) or None, "request_id": text(remote.get("requestId") or value.get("request_id")) or None},
            "status": STATUS.get(value.get("status"), "需要处理"), "state": state(value.get("status")),
            "selected": selected, "reference": reference, "timing": clock, "stale": stale,
            "timing_basis": "cloud" if is_remote else "local_tracking" if remote or value.get("execution") == "cloud" else "local",
            "cloud_timing": timing(cloud_execution or remote) if remote else None,
            "provider_run_seconds": cloud_execution.get("providerRunSeconds"),
            "execution": "cloud" if remote or value.get("execution") == "cloud" else "local",
            "model": model or None, "parameters": params, "input_text": body, "output_text": output_text,
            "assets": assets, "revision": value.get("revision") if type(value.get("revision")) is int else None,
            "revision_role": "output" if source in {"writing", "creation_writing"} else "input",
            "creation_id": text(value.get("creation_id")), "source_job_id": text(value.get("source_job_id")) or None,
            "actual_points": _points(remote or value), "billing_status": text(obj(obj(remote.get("result")).get("billing")).get("status")),
            "duration_seconds": nonnegative(result.get("duration", result.get("durationSeconds"))),
            "file_url": file_url, "error": text(obj(value.get("error")).get("message"), 2000) or None,
            "target": {"source": "projects" if source in {"writing", "production", "covers"} and value.get("project_id") else source,
                       "id": value.get("project_id") if source in {"writing", "production", "covers"} and value.get("project_id") else identifier}}


def history_detail(store, user, source, identifier, *, limit=50, offset=0):
    with store.transaction() as db:
        records, children, references, aliases, hidden = _catalog(db, user)
        from .business_numbers import normalize_number
        number = normalize_number(identifier)
        if number:
            identifier = next((v["id"] for v in records.values() if v["source"] == source and v.get("business_number") == number), identifier)
        root_key = key(source, identifier)
        if root_key not in records:
            raise HTTPException(404, "任务不存在或不属于当前账号")
        root = records[root_key]
        own = children.get(root_key, [root_key])
        refs = references.get(root_key, [])
        all_keys = sorted(set(own + refs), key=lambda k: (records[k].get("created_at") or records[k].get("createdAt") or "", records[k]["_ordinal"], k), reverse=True)
        selected = {}
        if source == "projects" and "production_workspaces" in _tables(db):
            row = db.execute("SELECT value FROM production_workspaces WHERE user_id=? AND project_id=?", (user, identifier)).fetchone()
            selected = obj(json.loads(row[0]).get("selected")) if row else {}
        cloud_by_job = {target: records[k] for k, target in aliases.items() if records[k]["source"] == "cloud"}
        attempts = []
        numbers, numbered = {}, {}
        for k in reversed(all_keys):
            meta = records[k]
            label = NAMES.get(meta.get("kind") or meta.get("operation") or meta["source"], "生成任务")
            numbers[label] = numbers.get(label, 0) + 1
            numbered[k] = numbers[label]
        for k in all_keys[offset:offset + limit]:
            meta = records[k]
            cloud = cloud_by_job.get(k)
            remote = _read(db, user, "cloud", cloud["id"]) if cloud else None
            attempt = _attempt(db, user, meta, remote=remote, selected=selected.get(meta.get("kind")) == meta["id"], reference=k in refs)
            parent = records.get(key("projects", attempt["identifiers"].get("workflow_id") or ""), {})
            attempt["workflow_number"] = parent.get("business_number")
            attempt["attempt_number"] = numbered[k]
            attempts.append(attempt)
        summary = _summary(root, [records[k] for k in own] if source == "projects" else [])
        intervals = [timing(records[k]) for k in own]
        known = [t["processing_seconds"] for t in intervals if t["processing_seconds"] is not None]
        created = [t["created_at"] for t in intervals if t["created_at"]]
        finished = [t["finished_at"] for t in intervals if t["finished_at"]]
        # Sum is explicitly processing totals, never parallel wall-clock latency.
        totals = {"processing_seconds_sum": round(sum(known), 3) if known else None,
                  "timed_attempts": len(known), "own_attempts": len(own), "references": len(refs),
                  "recorded_span_seconds": seconds(min(created, key=instant), max(finished, key=instant)) if created and finished else None}
        settled = [records[k] for k in own if records[k].get("billing_status") in {"captured", "settled"} and nonnegative(records[k].get("final_points")) is not None]
        totals["actual_points"] = str(sum((Decimal(str(v["final_points"])) for v in settled), Decimal(0))) if settled else None
        totals["settled_attempts"] = len(settled)
        totals["billing_pending"] = sum(records[k].get("billing_status") in {"awaiting_cost", "awaiting_funds", "awaiting_confirmation"} for k in own)
        # Revisions are saved documents, not additional paid generations.
        revisions = []
        if source == "projects" and {"creations", "creation_revisions"} <= _tables(db):
            project = _read(db, user, source, identifier)
            ids = {v for v in project.get("creation_ids", []) if isinstance(v, str)}
            if project.get("current_creation_id"):
                ids.add(project["current_creation_id"])
            if ids:
                placeholders = ",".join("?" for _ in ids)
                for row in db.execute(f"SELECT r.creation_id,r.number,r.value FROM creation_revisions r JOIN creations c ON c.id=r.creation_id WHERE c.user_id=? AND c.id IN ({placeholders}) ORDER BY r.rowid DESC", (user, *ids)):
                    saved = json.loads(row[2])
                    revisions.append({"creation_id": row[0], "number": row[1], "title": text(saved.get("title")), "body": text(saved.get("body"), 30000), "created_at": text(saved.get("created_at")), "actor": "user" if saved.get("actor") == "user" else "agent"})
        navigation = task_destination(db, user, source, identifier)
        from .workflow_execution import current_execution, execution_view
        execution = None
        if source == "projects":
            execution = current_execution(db, user, identifier)
        elif source == "orchestration":
            execution = execution_view(db, user, _read(db, user, source, identifier))
        if execution and execution.get("business_number"):
            summary["task_number"] = execution["business_number"]
        return {"task": summary, "attempts": attempts, "totals": totals, "total": len(all_keys), **navigation,
                "execution": execution, "revisions": revisions, "next_offset": offset + limit if offset + limit < len(all_keys) else None}


def task_destination(db, user, source, identifier):
    value = _read(db, user, source, identifier)
    if not value:
        return {"destination": None, "destination_message": "此任务所在的页面暂不可用，已有结果仍可在这里查看。"}
    if source in {"acquisition", "replica", "voices", "scenes", "learning", "media", "editing", "publishing", "manual_publishing", "cloud", "handoffs", "projects", "creations"}:
        return {"destination": {"source": source, "id": identifier}}
    if source == "creation_writing" and "creations" in _tables(db) and db.execute("SELECT 1 FROM creations WHERE id=? AND user_id=?", (value.get("creation_id"), user)).fetchone():
        return {"destination": {"source": "creations", "id": value["creation_id"]}}
    project_id = value.get("project_id")
    if source in {"production", "writing", "covers", "reviews", "orchestration", "preparation", "preparation_speech"} and project_id:
        if _read(db, user, "projects", project_id):
            return {"destination": {"source": "projects", "id": project_id}}
        if "publish_preparation_workspaces" in _tables(db) and db.execute("SELECT 1 FROM publish_preparation_workspaces WHERE id=? AND user_id=?", (project_id, user)).fetchone():
            return {"destination": {"source": "preparation", "id": project_id}}
    if source in {"downloads", "transcription"}:
        origin = value.get("origin_project_id")
        if origin and _read(db, user, "projects", origin):
            return {"destination": {"source": "projects", "id": origin}}
        source_id = value.get("video_source_id") or value.get("source_id")
        if source_id and "video_copy_projects" in _tables(db):
            rows = db.execute("SELECT id,value FROM video_copy_projects WHERE user_id=? AND json_extract(value,'$.source_id')=?", (user, source_id)).fetchall()
            if len(rows) == 1:
                return {"destination": {"source": "projects", "id": rows[0]["id"]}}
            if len(rows) > 1:
                return {"destination": None, "destinations": [{"target": {"source": "projects", "id": row["id"]}, "label": json.loads(row["value"]).get("product") or row["id"]} for row in rows]}
    return {"destination": None, "destination_message": "这条历史记录未保存所在项目，已有结果仍可在这里查看。"}
