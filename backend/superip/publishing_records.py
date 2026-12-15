"""Search frozen account records and export receipts without private material."""
import csv
import io
import json

STATES = {"draft", "scheduled", "paused", "paused_auth", "queued", "uploading", "creating_flow",
          "submitted", "processing", "needs_user_action", "published", "unknown", "failed", "cancelled"}
LABELS = {"draft": "待确认", "scheduled": "等待定时提交", "paused": "已暂停", "paused_auth": "等待重新确认",
          "queued": "等待提交", "uploading": "上传素材中", "creating_flow": "正在提交", "submitted": "已提交",
          "processing": "平台处理中", "needs_user_action": "需完成操作", "published": "已发布",
          "unknown": "结果待核对", "failed": "失败", "cancelled": "已取消"}


def record_filter(user_id, status="", query="", platform=""):
    from .publishing import PublishingError
    if status and status not in STATES:
        raise PublishingError("invalid_status", "请选择有效的发布状态", 400)
    if len(query) > 100 or len(platform) > 100:
        raise PublishingError("invalid_filter", "搜索条件过长，请缩短后重试", 400)
    where, args = ["b.user_id=?"], [user_id]
    if status:
        where.append("(b.status=? OR EXISTS(SELECT 1 FROM publishing_targets t WHERE t.batch_id=b.id AND t.status=?))")
        args.extend([status, status])
    if platform:
        where.append("EXISTS(SELECT 1 FROM publishing_targets t WHERE t.batch_id=b.id AND json_extract(t.value,'$.platform')=?)")
        args.append(platform)
    if query.strip():
        literal = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("(json_extract(b.value,'$.title') LIKE ? ESCAPE '\\' OR EXISTS(SELECT 1 FROM publishing_targets t "
                     "WHERE t.batch_id=b.id AND json_extract(t.value,'$.account_name') LIKE ? ESCAPE '\\'))")
        args.extend(["%" + literal + "%"] * 2)
    return " AND ".join(where), args


def csv_cell(value):
    value = "" if value is None else str(value)
    # Quoting CSV alone does not prevent spreadsheet formula interpretation.
    if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        value = "'" + value
    return value


def export_receipts(service, user_id, status="", query="", platform=""):
    from .publishing import PublishingError
    service._auth(user_id)
    where, args = record_filter(user_id, status, query, platform)
    rows = service.store.all("SELECT b.value AS batch,t.value AS target FROM publishing_batches b "
        "JOIN publishing_targets t ON t.batch_id=b.id WHERE " + where + " ORDER BY b.created_at DESC,b.id,t.id LIMIT 10001", tuple(args))
    if len(rows) > 10000:
        raise PublishingError("export_limit", "匹配记录超过一万条，请筛选平台或状态后再导出", 409)
    stream = io.StringIO(newline="")
    stream.write("\ufeff")
    writer = csv.writer(stream)
    writer.writerow(["标题", "平台", "账号", "状态", "创建时间", "定时提交时间", "作品编号", "作品链接", "说明"])
    for row in rows:
        batch, target = json.loads(row["batch"]), json.loads(row["target"])
        if platform and target["platform"] != platform:
            continue
        if status and batch["status"] != status and target["status"] != status:
            continue
        error = target.get("error") or ""
        if isinstance(error, dict):
            error = error.get("message", "")
        writer.writerow([csv_cell(item) for item in (target.get("title"), target.get("platform_name") or target["platform"],
            target.get("account_name"), LABELS.get(target["status"], target["status"]), batch.get("created_at"),
            batch.get("publish_at"), target.get("work_id"), service._safe_url(target.get("work_url")), error)])
    return stream.getvalue()
