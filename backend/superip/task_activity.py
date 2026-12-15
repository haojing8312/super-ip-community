"""Read-only activity projection. No job resumption, provider call or private DTOs."""
import json
from fastapi import APIRouter, Depends, Query
from typing import Literal

SOURCES = {"content_prepare": "content_prepare_runs", "creation_writing": "creation_writing_runs", "learning": "learning_runs", "projects": "video_copy_projects", "production": "production_jobs", "preparation": "publish_preparation_jobs", "media": "media_jobs", "publishing": "publishing_batches", "editing": "ai_edit_projects", "handoffs": "media_handoffs"}
EDIT_JOBS = ("ai_edit_transcriptions", "ai_edit_alignment_jobs", "ai_edit_breath_jobs", "ai_edit_jobs", "ai_edit_effect_jobs")
EDIT_REFERENCES = (*EDIT_JOBS, "ai_edit_effect_batches")


def _text(value):
    return value[:240] if isinstance(value, str) else ""


def _summary(value):
    # A new field in an internal record is never implicitly exposed here.
    item = {key: _text(value.get(key)) for key in ("id", "business_number", "status", "kind", "project_id", "cloud_job_id", "media_job_id", "result_job_id", "created_at", "updated_at")}
    inputs = value.get("inputs") if isinstance(value.get("inputs"), dict) else {}
    snapshot = value.get("snapshot") if isinstance(value.get("snapshot"), dict) else {}
    item["title"] = _text(value.get("title") or value.get("source_title") or value.get("original_filename") or value.get("product") or inputs.get("product_name") or inputs.get("industry") or snapshot.get("title") or value.get("script") or snapshot.get("script"))
    item["product"] = _text(value.get("product"))
    item["inputs"] = {"title": _text(inputs.get("title")), "text": _text(inputs.get("text"))}
    output = value.get("output") if isinstance(value.get("output"), dict) else {}
    item["media_job_id"] = item["media_job_id"] or _text(output.get("media_job_id"))
    billing = value.get("cloud_billing") if isinstance(value.get("cloud_billing"), dict) else {}
    item["billing_status"] = _text(billing.get("status"))
    return item


def activity_snapshot(store, user):
    with store.transaction() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        def rows(table):
            if table not in tables:
                return []
            # Table names come only from the constants above, never from a request.
            return [json.loads(row[0]) for row in db.execute(
                f"SELECT value FROM {table} WHERE user_id=? ORDER BY "
                "CASE WHEN json_extract(value,'$.status') IN ('queued','running','uploading','submitting','processing') THEN 0 ELSE 1 END,rowid DESC LIMIT 200", (user,))]
        raw = {source: rows(table) for source, table in SOURCES.items()}
        runs = rows("video_copy_runs")
        editing_jobs = [job for table in EDIT_JOBS for job in rows(table)]
        result = {source: [_summary(value) for value in values] for source, values in raw.items()}
        if "publishing_targets" in tables:
            counts = {}
            for row in db.execute("SELECT batch_id,status,COUNT(*) FROM publishing_targets WHERE user_id=? GROUP BY batch_id,status", (user,)):
                counts.setdefault(row[0], {})[row[1]] = row[2]
            for item in result["publishing"]:
                states = counts.get(item["id"], {})
                total = sum(states.values())
                if total and states.get("published", 0) == total:
                    item["status"] = "published"
                elif states.get("needs_user_action"):
                    item["status"] = "needs_user_action"
                elif total and sum(states.get(key, 0) for key in ("published", "failed", "cancelled")) == total:
                    item["status"] = "partial" if states.get("published") else "failed" if states.get("failed") else "cancelled"
        for source, children in (("projects", runs), ("editing", editing_jobs)):
            for item in result[source]:
                related = [row for row in children if row.get("project_id") == item["id"]]
                related.sort(key=lambda row: (row.get("status") in ("queued", "running"), row.get("updated_at") or row.get("created_at") or ""), reverse=True)
                if related:
                    latest = related[0]
                    item["status"] = _text(latest.get("status"))
                    item["updated_at"] = _text(latest.get("updated_at") or latest.get("created_at"))
                elif not item["status"]:
                    item["status"] = "draft"
        return {"sources": result, "limit_per_source": 200}


def create_task_activity_router(app, authenticated):
    router = APIRouter(prefix="/api/task-activity")

    @router.get("/history")
    def history(limit: int = Query(default=40, ge=1, le=100), before: str | None = Query(default=None, max_length=1000),
                q: str = Query(default="", max_length=240), state: Literal["all", "running", "attention", "ended"] = "all",
                kind: str = Query(default="", max_length=40), model: str = Query(default="", max_length=100),
                since: str = Query(default="", max_length=64), until: str = Query(default="", max_length=64),
                auth=Depends(authenticated)):
        from .task_history import list_history
        return list_history(app.state.store, str(auth["user"]["id"]), limit=limit, before=before, query=q, filter_state=state, kind=kind, model=model, since=since, until=until)

    @router.get("/analytics")
    def analytics(q: str = Query(default="", max_length=240), kind: str = Query(default="", max_length=40),
                  model: str = Query(default="", max_length=100), since: str = Query(default="", max_length=64), until: str = Query(default="", max_length=64), auth=Depends(authenticated)):
        from .task_analytics import statistics
        return statistics(app.state.store, str(auth["user"]["id"]), query=q, kind=kind, model=model, since=since, until=until)

    @router.get("/export.csv")
    def export(q: str = Query(default="", max_length=240), kind: str = Query(default="", max_length=40),
               model: str = Query(default="", max_length=100), since: str = Query(default="", max_length=64), until: str = Query(default="", max_length=64), auth=Depends(authenticated)):
        from .task_analytics import csv_export
        from fastapi.responses import Response
        return Response(csv_export(app.state.store, str(auth["user"]["id"]), query=q, kind=kind, model=model, since=since, until=until),
                        media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="task-history.csv"', "Cache-Control": "no-store"})

    @router.get("/history/{source}/{identifier}")
    def detail(source: str, identifier: str, limit: int = Query(default=50, ge=1, le=100),
               offset: int = Query(default=0, ge=0), auth=Depends(authenticated)):
        from .task_history import history_detail
        return history_detail(app.state.store, str(auth["user"]["id"]), source, identifier, limit=limit, offset=offset)

    @router.get("")
    def listing(auth=Depends(authenticated)):
        return activity_snapshot(app.state.store, str(auth["user"]["id"]))

    return router
