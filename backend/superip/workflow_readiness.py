"""Account-scoped workflow prerequisites and honest persisted-task observations."""
from collections import Counter
from datetime import datetime, timedelta, timezone

_TABLES = ("video_download_jobs", "video_transcription_jobs", "learning_runs", "video_copy_runs",
           "production_jobs", "production_runs", "publishing_batches", "publishing_targets")
_SUCCESS = {"succeeded", "completed", "published"}
_FAILURE = {"failed", "interrupted", "unknown", "reconciliation_required"}


def task_observations(store, owner, *, now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=30)
    known = {row["name"] for row in store.all("SELECT name FROM sqlite_master WHERE type='table'")}
    groups = {}
    truncated, malformed, undated = False, 0, 0
    for table in _TABLES:
        if table not in known:
            continue
        # Read only small scalar fields, never load scripts, tokens, or media.
        rows = store.all(f"SELECT status, CASE WHEN json_valid(value) THEN json_extract(value,'$.created_at') END AS stamp, "
                         "CASE WHEN json_valid(value) THEN json_extract(value,'$.kind') END AS kind, "
                         "CASE WHEN json_valid(value) THEN json_extract(value,'$.result.coverage.limited') END AS limited, "
                         "json_valid(value) AS valid FROM " + table + " WHERE user_id=? ORDER BY rowid DESC LIMIT 10001", (owner,))
        truncated |= len(rows) > 10000
        for row in rows[:10000]:
            if not row["valid"]:
                malformed += 1
                continue
            try:
                stamp = datetime.fromisoformat(row["stamp"].replace("Z", "+00:00"))
                if stamp.tzinfo is None: raise ValueError()
            except (ValueError, TypeError, AttributeError):
                undated += 1
                continue
            if not cutoff <= stamp <= now:
                continue
            name = table if table != "production_jobs" else f"production:{row['kind']}"
            counts = groups.setdefault(name, Counter())
            status = "incomplete" if row["status"] in _SUCCESS and row["limited"] else row["status"]
            counts[status] += 1
    results = []
    for name, counts in sorted(groups.items()):
        good = sum(counts[state] for state in _SUCCESS)
        failed = sum(counts[state] for state in _FAILURE)
        incomplete = counts["incomplete"]
        terminal = good + failed + incomplete
        results.append({"kind": name, "counts": dict(counts), "successful": good,
                        "failed": failed, "incomplete": incomplete, "terminal": terminal,
                        "observed_success_rate": good / terminal if terminal else None})
    return {"window_days": 30, "scope": "persisted_task_attempts", "items": results,
            "truncated": truncated, "malformed_records": malformed, "undated_records": undated,
            "end_to_end_slo_verified": False,
            "note": "这里只统计已保存的任务，重试会单独计数；部分完成表示只获得了部分结果。"}


def workflow_readiness(store, owner, items, *, execution="local", cloud=None, publisher=None, now=None):
    available = {item["id"]: item.get("status") == "ready" for item in items}
    cloud = cloud or {}
    operations = cloud.get("operations") or {}
    def cloud_ready(operation):
        return cloud.get("enabled") is True and (operations.get(operation) or {}).get("enabled") is True
    def step(number, key, title, ready, message, action, **extra):
        return {"step": number, "id": key, "title": title,
                "status": "prerequisites_ready" if ready else "needs_attention",
                "message": message, "action": action, "execution_verified": False, **extra}
    tools = next((item for item in items if item["id"] == "video-tools"), {})
    media = available.get("video-tools", False)
    inspect_media = (tools.get("capabilities") or {}).get("inspect", media)
    asr = available.get("speech-asr", False)
    agent = available.get("local-agent", False)
    narration = cloud_ready("tts") if execution == "cloud" else available.get("local-tts", False)
    avatar = cloud_ready("lip_sync") if execution == "cloud" else available.get("local-digitalhuman", False)
    publisher = publisher or {}
    connected = publisher.get("configured") is True and publisher.get("status") == "connected"
    channels = publisher.get("channels", [])
    plugin_channels = [item["name"] for item in channels if item.get("mode") == "plugin"]
    target_channels = {item.get("id"): item for item in channels}
    publish_ready = connected and all(target_channels.get(key, {}).get("api_ready") is True
                                     for key in ("douyin", "xhs", "wxSph"))
    publish_message = ("发布连接曾通过测试；仍须核对目标账号、平台能力与本次作品，并由用户确认发布。" if connected
                       else "发布服务尚未连接或测试未通过；可以先导出成片与发布包。")
    if connected and plugin_channels:
        publish_message = "、".join(plugin_channels) + "需要通过官方插件继续发布。请导出发布包后在插件中操作，并在平台查看发布结果。"
    elif connected and not publish_ready:
        publish_message = "发布服务已连接，但三平台账号与发布能力尚未全部核实；请检查账号授权，也可先导出发布包。"
    stages = [
        step(1, "extract", "学习与提取", inspect_media and asr,
             "平台链接可能需要在专用浏览器登录或验证。" if inspect_media and asr else "先准备基础语音转写与视频工具，再提取口播。", "components"),
        step(2, "writing", "改写文案", agent,
             "使用前请确认 AI 工具已登录，并选择可用模型。" if agent else "请在 AI 写作工具设置中检查程序、登录与模型。", "agent"),
        step(3, "narration", "声音生成", narration,
             ("云端配音可询价；只有确认本次费用后才生成。" if execution == "cloud" else "本机配音基础准备已检查，请选择声音样本后开始生成。") if narration
             else ("当前云端配音不可用，请重新检查服务状态。" if execution == "cloud" else "当前本机配音尚未就绪，请查看运行检查；可自行选择云端模式并确认报价。"),
             "media", execution=execution, paid_confirmation_required=execution == "cloud", cloud_alternative_available=cloud_ready("tts")),
        step(4, "avatar", "视频生成", avatar,
             ("云端数字人可询价；需有效形象和当前稿件的配音。" if execution == "cloud" else "本机数字人基础准备已检查，请选择形象和配音后开始生成。") if avatar
             else ("当前云端数字人不可用，请重新检查服务状态。" if execution == "cloud" else "本机数字人运行检查未通过，请查看具体失败项。"),
             "media", execution=execution, paid_confirmation_required=execution == "cloud", cloud_alternative_available=cloud_ready("lip_sync")),
        step(5, "editing", "字幕与剪辑", media and asr,
             "字幕与视频工具已检查，仍需有效视频及可用语音。" if media and asr else "请先安装语音转写和视频处理组件。", "components"),
        step(6, "metadata_cover", "标题与封面", media and agent,
             "标题和封面工具已检查，生成后请预览并选用结果。" if media and agent else "需要视频工具和 AI 写作工具；手工标题仍可编辑。", "components"),
        step(7, "publishing", "发布与交付", publish_ready, publish_message, "integrations", channels=channels),
    ]
    return {"checked_at": (now or datetime.now(timezone.utc)).isoformat(), "stages": stages,
            "attention_count": sum(item["status"] == "needs_attention" for item in stages),
            "all_prerequisites_ready": all(item["status"] == "prerequisites_ready" for item in stages),
            "availability_target": .99, "availability_verified": False,
            "observations": task_observations(store, owner, now=now),
            "message": "此检查用于确认使用前的准备情况，生成和发布结果请在各任务中查看。"}
