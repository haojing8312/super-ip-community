"""Persist concise interview progress and plans; aggregate existing confirmed context."""
import json
import re
import uuid
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import Field, StringConstraints, field_validator, model_validator

from .ip_profile import StrictInput, encoded, public_profile


RequestId = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"\S")]
ContextTask = Literal["interview", "planning", "topic", "writing", "benchmark", "review"]


class InterviewStartInput(StrictInput):
    request_id: RequestId


class InterviewCheckpointInput(StrictInput):
    expected_version: int = Field(ge=1)
    status: Literal["active", "paused", "submitted"]
    summary: str
    facts: list[str]
    suggestions: list[str]
    unknowns: list[str]
    next_question: str
    linked_draft_id: str | None = None

    @model_validator(mode="after")
    def draft_link_matches_status(self):
        if self.status == "submitted":
            if self.linked_draft_id is None or not self.linked_draft_id.strip():
                raise ValueError("Submitted interview requires a draft ID")
        elif self.linked_draft_id is not None:
            raise ValueError("Only submitted interviews may link a draft")
        return self


class PlanFields(StrictInput):
    objective: str = ""
    success_signal: str = ""
    review_date: str = ""
    platforms: list[str] = Field(default_factory=list)
    formats: list[str] = Field(default_factory=list)
    weekly_hours: float | None = Field(None, ge=0, le=168, allow_inf_nan=False)
    weekly_output_target: int | None = Field(None, ge=0)
    on_camera: Literal["unknown", "yes", "no", "flexible"] = "unknown"
    available_materials: str = ""
    assumptions: str = ""
    open_questions: str = ""

    @field_validator("review_date")
    @classmethod
    def calendar_date(cls, value):
        if value:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
                raise ValueError("Use YYYY-MM-DD")
            date.fromisoformat(value)
        return value


class PlanDraftInput(StrictInput):
    request_id: RequestId
    base_version: int = Field(ge=0)
    profile_version: int = Field(ge=0)
    fields: PlanFields


class PlanConfirmInput(StrictInput):
    expected_version: int = Field(ge=0)
    fields: PlanFields


class PlanSaveInput(PlanConfirmInput):
    profile_version: int = Field(ge=0)


def current_profile(db, user):
    return public_profile(db.execute("SELECT * FROM ip_profiles WHERE user_id=?", (user,)).fetchone())


def profile_version(db, user):
    profile = current_profile(db, user)
    return profile["version"] if profile else 0


def current_plan(db, user):
    row = db.execute("SELECT * FROM creator_plans WHERE user_id=?", (user,)).fetchone()
    if row is None:
        return None
    return {"version": row["version"], "profile_version": row["profile_version"], "fields": json.loads(row["fields"]),
            "updated_at": row["updated_at"], "is_stale": profile_version(db, user) != row["profile_version"]}


def public_interview(db, user, row):
    if row is None:
        return None
    value = json.loads(row["value"])
    return {**value, "is_stale": profile_version(db, user) != value["base_profile_version"]}


def public_plan_draft(row):
    value = {key: row[key] for key in ("id", "base_version", "profile_version", "status", "created_at", "confirmed_version")}
    return {**value, "fields": json.loads(row["fields"])}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def build_context(db, user, error, task, workspace_id=None, report_ids=None):
    """Shared confirmed context builder; caller owns the consistent DB transaction."""
    ids = report_ids or []
    if len(ids) > 5 or any(not rid.strip() for rid in ids) or len(set(ids)) != len(ids):
        raise error(400, "invalid_request", "请指定最多 5 个不同的报告 ID")
    profile = current_profile(db, user)
    plan = current_plan(db, user)
    warnings, missing = [], []
    if plan and plan["is_stale"]:
        warnings.append("plan_stale")
        plan = None
    if profile is None:
        missing.append("profile")
    if plan is None:
        missing.append("plan")
    workspace = None
    if workspace_id is not None:
        row = db.execute("SELECT id,name,root_path,last_scan_job_id FROM workspaces WHERE id=? AND user_id=?", (workspace_id, user)).fetchone()
        if row is None:
            raise error(404, "not_found", "工作区不存在")
        workspace = dict(row)
    elif db.execute("SELECT COUNT(*) FROM workspaces WHERE user_id=?", (user,)).fetchone()[0] > 1:
        warnings.append("workspace_not_selected")
    reports = []
    for rid in ids:
        row = db.execute("SELECT value FROM benchmark_reports WHERE id=? AND user_id=?", (rid, user)).fetchone()
        if row is None:
            raise error(404, "not_found", "对标报告不存在")
        report = json.loads(row["value"])
        stale = report["profile_version"] != (profile["version"] if profile else 0)
        for ref in report["source_versions"]:
            source = db.execute("SELECT version FROM benchmark_sources WHERE id=? AND user_id=?", (ref["source_id"], user)).fetchone()
            stale = stale or source is None or source["version"] != ref["version"]
        if stale:
            warnings.append("report_stale:" + rid)
        else:
            reports.append({**report, "is_stale": False})
    interview = public_interview(db, user, db.execute("SELECT * FROM creator_interviews WHERE user_id=? ORDER BY json_extract(value,'$.updated_at') DESC,rowid DESC LIMIT 1", (user,)).fetchone()) if task == "interview" else None
    return {"task": task, "profile": profile, "plan": plan, "interview": interview,
            "workspace": workspace, "reports": reports,
            "versions": {"profile": profile["version"] if profile else 0, "plan": plan["version"] if plan else 0},
            "missing": missing, "warnings": warnings}


def create_creator_router(app, authenticated, error):
    router = APIRouter(prefix="/api/creator")

    def conflict(message="档案或计划已变化，请重新读取后核对"):
        return error(409, "version_conflict", message)

    def interview_row(db, user, interview_id=None):
        if interview_id is not None:
            row = db.execute("SELECT * FROM creator_interviews WHERE id=? AND user_id=?", (interview_id, user)).fetchone()
            if row is None:
                raise error(404, "not_found", "访谈进度不存在")
            return row
        return db.execute("SELECT * FROM creator_interviews WHERE user_id=? ORDER BY json_extract(value,'$.updated_at') DESC,rowid DESC LIMIT 1", (user,)).fetchone()

    def plan_version(db, user):
        row = db.execute("SELECT version FROM creator_plans WHERE user_id=?", (user,)).fetchone()
        return row["version"] if row else 0

    def validate_plan_fields(fields):
        if fields.model_fields_set != set(PlanFields.model_fields):
            raise error(400, "invalid_request", "请提供完整的运营计划字段")
        if not fields.objective.strip() or not fields.success_signal.strip():
            raise error(400, "invalid_request", "请填写阶段目标和判断进展的信号")

    def save_plan(db, user, expected_version, expected_profile, fields):
        current_profile_version = profile_version(db, user)
        if current_profile_version == 0:
            raise error(409, "profile_required", "请先确认 IP 档案再确认运营计划")
        if current_profile_version != expected_profile or plan_version(db, user) != expected_version:
            raise conflict()
        db.execute("""INSERT INTO creator_plans VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
            version=excluded.version,profile_version=excluded.profile_version,fields=excluded.fields,updated_at=excluded.updated_at""",
            (user, expected_version + 1, expected_profile, encoded(fields.model_dump()), timestamp()))
        return current_plan(db, user)

    @router.get("/interview")
    def get_interview(interview_id: str | None = None, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            return {"interview": public_interview(db, user, interview_row(db, user, interview_id))}

    @router.post("/interview/start")
    def start(body: InterviewStartInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM creator_interviews WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if existing:
                return {"interview": public_interview(db, user, existing)}
            value = {"id": str(uuid.uuid4()), "version": 1, "base_profile_version": profile_version(db, user),
                     "status": "active", "summary": "", "facts": [], "suggestions": [], "unknowns": [],
                     "next_question": "", "linked_draft_id": None, "updated_at": timestamp()}
            db.execute("INSERT INTO creator_interviews VALUES(?,?,?,?)", (value["id"], user, body.request_id, encoded(value)))
            return {"interview": {**value, "is_stale": False}}

    @router.put("/interview/{interview_id}")
    def checkpoint(interview_id: str, body: InterviewCheckpointInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = public_interview(db, user, interview_row(db, user, interview_id))
            if value["version"] != body.expected_version or value["status"] == "submitted":
                raise conflict("访谈进度已变化或已提交，请重新读取")
            if body.status == "submitted":
                draft = db.execute("SELECT * FROM ip_drafts WHERE id=? AND user_id=?", (body.linked_draft_id, user)).fetchone()
                if draft is None:
                    raise error(404, "not_found", "需要关联本人已保存的真实 IP 草稿")
                if draft["base_version"] != value["base_profile_version"]:
                    raise conflict("IP 草稿与本次访谈基于不同版本")
            else:
                if body.linked_draft_id is not None:
                    raise error(400, "invalid_request", "未提交的访谈不能关联 IP 草稿")
                if value["is_stale"]:
                    raise conflict("IP 档案已变化，请保留摘要并以最新档案开始新访谈")
            value.update(body.model_dump(exclude={"expected_version"}))
            value["version"] += 1
            value["updated_at"] = timestamp()
            value.pop("is_stale")
            db.execute("UPDATE creator_interviews SET value=? WHERE id=?", (encoded(value), interview_id))
            return {"interview": {**value, "is_stale": profile_version(db, user) != value["base_profile_version"]}}

    @router.get("/plan")
    def get_plan(auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            drafts = db.execute("SELECT * FROM creator_plan_drafts WHERE user_id=? ORDER BY rowid DESC LIMIT 20", (user,)).fetchall()
            return {"plan": current_plan(db, user), "drafts": [public_plan_draft(row) for row in drafts]}

    @router.post("/plan/drafts")
    def draft_plan(body: PlanDraftInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        payload = encoded(body.model_dump(exclude={"request_id"}))
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM creator_plan_drafts WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if existing:
                if existing["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他计划内容")
                return {"draft": public_plan_draft(existing)}
            if body.base_version != plan_version(db, user) or body.profile_version != profile_version(db, user):
                raise conflict()
            draft_id = str(uuid.uuid4())
            db.execute("""INSERT INTO creator_plan_drafts(id,user_id,request_id,payload,base_version,profile_version,fields,created_at)
                VALUES(?,?,?,?,?,?,?,?)""", (draft_id, user, body.request_id, payload, body.base_version, body.profile_version,
                    encoded(body.fields.model_dump()), timestamp()))
            return {"draft": public_plan_draft(db.execute("SELECT * FROM creator_plan_drafts WHERE id=?", (draft_id,)).fetchone())}

    @router.post("/plan/drafts/{draft_id}/confirm")
    def confirm(draft_id: str, body: PlanConfirmInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            draft = db.execute("SELECT * FROM creator_plan_drafts WHERE id=? AND user_id=?", (draft_id, user)).fetchone()
            if draft is None:
                raise error(404, "not_found", "计划草稿不存在")
            validate_plan_fields(body.fields)
            if draft["status"] != "pending" or body.expected_version != draft["base_version"]:
                raise conflict()
            plan = save_plan(db, user, body.expected_version, draft["profile_version"], body.fields)
            db.execute("UPDATE creator_plan_drafts SET status='confirmed',confirmed_version=? WHERE id=?", (plan["version"], draft_id))
            return {"plan": plan}

    @router.put("/plan")
    def edit(body: PlanSaveInput, auth=Depends(authenticated)):
        validate_plan_fields(body.fields)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            return {"plan": save_plan(db, str(auth["user"]["id"]), body.expected_version, body.profile_version, body.fields)}

    @router.get("/context")
    def context(task: ContextTask, workspace_id: str | None = None, report_ids: str | None = None, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            return build_context(db, user, error, task, workspace_id, report_ids.split(",") if report_ids else [])

    return router
