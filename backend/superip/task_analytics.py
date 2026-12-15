"""Read-only statistics and CSV over canonical executions, with explicit coverage."""
import csv
import io
from decimal import Decimal
from .task_history import _catalog, NAMES, STATUS
from .task_filters import matches, searchable, validate, phase
from .task_timing import timing, public_execution, nonnegative

SUCCESS = {"succeeded", "completed", "published"}


def execution_rows(store, user, *, query="", kind="", model="", since="", until=""):
    validate(kind, since, until)
    with store.transaction() as db:
        records, children, references, aliases, hidden = _catalog(db, user)
    parents = {}
    for parent, keys in children.items():
        for child in keys:
            parents.setdefault(child, []).append(parent)
    for parent, keys in references.items():
        for child in keys:
            parents.setdefault(child, []).append(parent)
    rows = []
    for key, row in records.items():
        if key in aliases or row["source"] not in {"writing", "production", "learning", "cloud", "transcription", "media", "voices"} or timing(row)["imported"]:
            continue
        if query.casefold() not in " ".join([searchable(row), *(searchable(records[p]) for p in parents.get(key, []))]):
            continue
        if not matches(row, kind=kind, model=model, since=since, until=until):
            continue
        cloud = public_execution(row.get("cloud_execution") or row.get("execution"))
        basis = "cloud" if cloud or row["source"] == "cloud" else "local_tracking" if row.get("execution") == "cloud" or row.get("cloud_task_id") else "local"
        clock = timing(cloud or row)
        points = row.get("final_points") if row.get("billing_status") in {"captured", "settled"} and nonnegative(row.get("final_points")) is not None else None
        parent_ids = [records[p].get("business_number") or records[p]["id"] for p in parents.get(key, [])]
        rows.append({"id": row["id"], "business_number": row.get("business_number"), "workflow_ids": parent_ids, "cloud_job_id": cloud.get("businessNumber") or row.get("cloud_task_id") or (row["id"] if row["source"] == "cloud" else row.get("cloud_job_id")),
                     "kind": phase(row), "label": NAMES.get(row.get("kind") or row.get("operation") or row["source"], "其他任务"),
                     "title": row.get("title") or next((records[p].get("title") for p in parents.get(key, []) if records[p].get("title")), ""),
                     "model": row.get("model") or "", "status": row.get("status") or "draft", "timing_basis": basis,
                     "submitted_at": timing(row)["created_at"],
                     **clock, "provider_run_seconds": cloud.get("providerRunSeconds"), "duration_seconds": nonnegative(row.get("duration_seconds")),
                     "actual_points": str(points) if points is not None else None})
    return sorted(rows, key=lambda row: (row["created_at"] or "", row["id"]), reverse=True)


def _totals(rows):
    completed = [row for row in rows if row["status"] in SUCCESS]
    failed = sum(row["status"] == "failed" for row in rows)
    # Failed/cancelled tasks do not distort successful generation speed.
    times = [row["processing_seconds"] for row in completed if row["processing_seconds"] is not None]
    provider = [row["provider_run_seconds"] for row in completed if row["provider_run_seconds"] is not None]
    points = [Decimal(row["actual_points"]) for row in rows if row["actual_points"] is not None]
    return {"count": len(rows), "succeeded": len(completed), "failed": failed,
            "failure_rate": round(failed / (failed + len(completed)), 4) if failed + len(completed) else None,
            "timed_successes": len(times), "average_seconds": round(sum(times) / len(times), 3) if times else None,
            "provider_timed_successes": len(provider), "average_provider_seconds": round(sum(provider) / len(provider), 3) if provider else None,
            "settled_count": len(points), "actual_points": str(sum(points)) if points else None}


def statistics(store, user, **filters):
    rows = execution_rows(store, user, **filters)
    grouped = {}
    for row in rows:
        grouped.setdefault((row["label"], row["model"], row["timing_basis"]), []).append(row)
    # Overall latency is deliberately omitted: local tracking and cloud clocks
    # cannot be pooled into one meaningful mean.
    summary = _totals(rows)
    for key in ("average_seconds", "average_provider_seconds"):
        summary.pop(key)
    groups = [{"label": label, "model": model, "timing_basis": basis, **_totals(items)} for (label, model, basis), items in grouped.items()]
    return {"summary": summary, "groups": sorted(groups, key=lambda row: (-row["count"], row["label"], row["model"])), "filters": filters}


def csv_export(store, user, **filters):
    rows = execution_rows(store, user, **filters)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["主任务编号", "执行编号", "云端任务编号", "标题", "任务类型", "模型", "状态", "耗时口径", "任务提交时间", "开始时间", "结束时间", "处理秒数", "第三方运行秒数", "媒体时长秒数", "实际积分"])
    def safe(value):
        value = "" if value is None else str(value)
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value
    for row in rows:
        values = [";".join(row["workflow_ids"]), row.get("business_number") or row["id"], row["cloud_job_id"], row["title"], row["label"], row["model"], STATUS.get(row["status"], row["status"]),
                  {"cloud": "云端处理", "local": "本机处理", "local_tracking": "本机跟踪"}[row["timing_basis"]], row["submitted_at"], row["started_at"], row["finished_at"],
                  row["processing_seconds"], row["provider_run_seconds"], row["duration_seconds"], row["actual_points"]]
        writer.writerow([safe(value) for value in values])
    return "\ufeff" + stream.getvalue()
