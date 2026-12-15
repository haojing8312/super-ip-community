"""Read-only, owner-filtered restart blockers; never resume or poll a task."""
import json
from pathlib import Path

from .update_jobs import JOB_STATES

ACTIVE = {"queued", "running", "processing", "submitting", "submitted", "uploading", "publishing",
          "accepted", "creating_flow", "cancelling", "cancel_requested", "stopping"}
NAMES = {
    "lead_runs": "智能获客",
    "connector_workflows": "连接器成片准备",
    "jobs": "资料扫描", "media_jobs": "视频生成", "media_handoffs": "视频制作",
    "video_download_jobs": "视频下载", "video_transcription_jobs": "视频转文字",
    "video_copy_runs": "文案改写", "creation_writing_runs": "正文生成", "learning_runs": "对标学习",
    "copy_review_runs": "文案检查", "production_jobs": "视频制作", "production_runs": "一键成片",
    "ai_edit_transcriptions": "剪辑转写", "ai_edit_jobs": "视频剪辑", "ai_edit_alignment_jobs": "字幕对齐",
    "ai_edit_breath_jobs": "气口剪辑", "ai_edit_talkcraft_runs": "智能口播剪辑",
    "ai_edit_effect_jobs": "效果剪辑", "ai_edit_effect_batches": "多版剪辑",
    "environment_setup_jobs": "创作工具准备", "source_platform_setup_jobs": "平台登录",
    "cs_reply_runs": "客服回复", "cs_import_runs": "客服资料导入", "cs_native_runs": "客服任务",
    "voice_synthesis_jobs": "声音生成", "avatar_scene_batches": "形象场景图",
    "publish_preparation_jobs": "标题封面", "production_cover_batches": "渠道封面",
    "preparation_speech_jobs": "视频内容识别", "content_prepare_runs": "发布信息准备",
    "publishing_batches": "作品发布", "publishing_targets": "作品上传发布",
    "remix_jobs": "参考视频改编", "remix_environment": "视频合成环境准备",
    "workflow_automation_runs": "一键成片",
    "cloud_media_remote_jobs": "云端生成",
}
KINDS = {"narration": "声音生成", "avatar": "数字人视频生成", "edit": "网感剪辑",
         "captions": "字幕生成", "cover": "封面生成", "metadata": "标题文案生成"}


def restart_tasks(db, data_dir, owner=None):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    items = []
    for table in dict.fromkeys((*JOB_STATES, *NAMES)):
        if table not in tables:
            continue
        columns = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
        states = ACTIVE | ({"checking", "preparing"} if table in {"remix_environment", "connector_workflows"} else set())
        placeholders = ",".join("?" for _ in states)
        predicate = "status" if "status" in columns else "json_extract(value,'$.status')"
        for row in db.execute(f"SELECT * FROM {table} WHERE {predicate} IN ({placeholders})", tuple(states)):
            record = dict(zip(columns, row))
            value = json.loads(record.get("value", "{}"))
            if table == "voice_synthesis_jobs" and value.get("execution") != "cloud":
                continue  # The current client cannot execute these retained legacy records.
            state = record.get("status", value.get("status"))
            if state not in states:
                continue
            user = record.get("user_id", record.get("user_key", record.get("owner", value.get("user_id"))))
            if table == "jobs" and "workspaces" in tables:
                workspace = db.execute("SELECT user_id FROM workspaces WHERE id=?", (record.get("workspace_id"),)).fetchone()
                user = workspace[0] if workspace else None
            label = KINDS.get(value.get("kind"), NAMES.get(table, "后台任务"))
            own = owner is not None and str(user) == str(owner)
            item = {"label": label if own or owner is None else "其他账号的" + label if user is not None else label,
                    "status": state}
            if own:
                item["id"] = str(record.get("id", record.get("remote_job_id", value.get("id", ""))))[:160]
                item["business_number"] = str(value.get("business_number") or "")[:80]
                title = value.get("title") or value.get("source_title")
                if isinstance(title, str) and title.strip():
                    item["title"] = title[:100]
                progress = value.get("progress")
                if type(progress) in (int, float):
                    item["progress"] = max(0, min(100, progress))
            items.append(item)
    from .speech_history import legacy_install_active
    if legacy_install_active(data_dir):
        items.append({"label": "旧版语音组件仍在使用", "status": "running"})
    for path, label in [(p, "制作组件准备") for p in (Path(data_dir) / "runtimes/bundled/jobs").glob("*.json")]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        if value.get("status") in ACTIVE:
            items.append({"label": label, "status": value["status"]})
    return items


def restart_status(app, owner=None):
    with app.state.store.lock:
        tasks = restart_tasks(app.state.store.db, app.state.settings.data_dir, owner)
    return {"can_restart": not tasks, "tasks": tasks}


def blocked_message(tasks):
    lines = ["以下任务正在进行，请等待完成，或在任务中取消后再重启："]
    for item in tasks:
        number = item.get("business_number") or item.get("id")
        lines.append(item["label"] + (f"（{number}）" if number else "")
                     + (f" · {item['progress']:g}%" if "progress" in item else ""))
    return "\n".join(lines)
