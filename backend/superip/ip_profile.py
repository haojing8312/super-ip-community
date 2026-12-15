"""Account-scoped IP profiles: agent drafts require explicit user confirmation."""
import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProfileFields(StrictInput):
    display_name: str = ""
    background: str = ""
    business: str = ""
    goals: str = ""
    audience: str = ""
    positioning: str = ""
    columns: str = ""
    voice: str = ""
    boundaries: str = ""
    evidence: str = ""
    open_questions: str = ""


class DraftInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    base_version: int = Field(ge=0)
    fields: ProfileFields
    interview_summary: str = ""

    @field_validator("request_id")
    @classmethod
    def nonblank_request(cls, value):
        if not value.strip():
            raise ValueError("request_id cannot be blank")
        return value


class SaveInput(StrictInput):
    expected_version: int = Field(ge=0)
    fields: ProfileFields


class WorkingVersionInput(StrictInput):
    expected_version: int = Field(ge=0)


class WorkingResetInput(WorkingVersionInput):
    from_profile: bool = False


class WorkingSaveInput(SaveInput):
    expected_profile_version: int | None = Field(default=None, ge=0)
    facts: list[str]
    suggestions: list[str]
    unknowns: list[str]

    @field_validator("fields")
    @classmethod
    def complete_fields(cls, value):
        if value.model_fields_set != set(ProfileFields.model_fields):
            raise ValueError("All working profile fields are required")
        return value


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def public_profile(row):
    if row is None:
        return None
    return {"version": row["version"], "fields": json.loads(row["fields"]), "updated_at": row["updated_at"]}


def public_draft(row):
    result = {key: row[key] for key in ("id", "status", "base_version", "interview_summary", "created_at", "confirmed_version")}
    result["fields"] = json.loads(row["fields"])
    return result


def public_working(row, profile_version):
    if row is None:
        return None
    result = {key: row[key] for key in ("version", "base_version", "updated_at")}
    for key in ("fields", "facts", "suggestions", "unknowns"):
        result[key] = json.loads(row[key])
    result["confirmed"] = bool(row["confirmed"])
    result["is_stale"] = row["base_version"] != profile_version
    return result


def create_ip_router(app, authenticated, error):
    router = APIRouter(prefix="/api/ip")

    def version(db, user_id):
        row = db.execute("SELECT version FROM ip_profiles WHERE user_id=?", (user_id,)).fetchone()
        return row["version"] if row else 0

    def conflict():
        return error(409, "version_conflict", "IP 档案已更新，请重新读取后再保存")

    def validate_save(body):
        if body.fields.model_fields_set != set(ProfileFields.model_fields):
            raise error(400, "invalid_request", "请提供完整的 IP 档案字段")
        if not body.fields.display_name.strip() or not body.fields.positioning.strip():
            raise error(400, "invalid_request", "请填写称呼和定位后再确认保存")

    def save(db, user_id, body):
        current = version(db, user_id)
        if current != body.expected_version:
            raise conflict()
        updated_at = datetime.now(timezone.utc).isoformat()
        fields = body.fields.model_dump()
        db.execute("""INSERT INTO ip_profiles(user_id,version,fields,updated_at) VALUES(?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET version=excluded.version,fields=excluded.fields,updated_at=excluded.updated_at""",
            (user_id, current + 1, encoded(fields), updated_at))
        return {"version": current + 1, "fields": fields, "updated_at": updated_at}

    def working_row(db, user_id):
        return db.execute("SELECT * FROM ip_working WHERE user_id=?", (user_id,)).fetchone()

    def check_working(row, expected):
        if (row["version"] if row else 0) != expected:
            raise error(409, "version_conflict", "IP 档案草稿已更新，请重新读取后合并本次修改")

    def write_working(db, user_id, current, base, fields, facts, suggestions, unknowns, confirmed=False):
        db.execute("""INSERT INTO ip_working
            (user_id,version,base_version,fields,facts,suggestions,unknowns,confirmed,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET version=excluded.version,base_version=excluded.base_version,
            fields=excluded.fields,facts=excluded.facts,suggestions=excluded.suggestions,
            unknowns=excluded.unknowns,confirmed=excluded.confirmed,updated_at=excluded.updated_at""",
            (user_id, current + 1, base, encoded(fields), encoded(facts), encoded(suggestions),
             encoded(unknowns), int(confirmed), datetime.now(timezone.utc).isoformat()))
        return public_working(working_row(db, user_id), version(db, user_id))

    @router.get("/working")
    def get_working(auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            return {"working": public_working(working_row(db, user_id), version(db, user_id))}

    @router.put("/working")
    def put_working(body: WorkingSaveInput, auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = working_row(db, user_id)
            check_working(row, body.expected_version)
            base = version(db, user_id)
            if body.expected_profile_version is not None and body.expected_profile_version != base:
                raise conflict()
            if row and row["base_version"] != base:
                raise conflict()
            return {"working": write_working(db, user_id, body.expected_version, base,
                body.fields.model_dump(), body.facts, body.suggestions, body.unknowns)}

    @router.post("/working/reset")
    def reset_working(body: WorkingResetInput, auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            check_working(working_row(db, user_id), body.expected_version)
            fields = ProfileFields().model_dump()
            if body.from_profile:
                profile = db.execute("SELECT * FROM ip_profiles WHERE user_id=?", (user_id,)).fetchone()
                if profile is None:
                    raise error(409, "version_conflict", "正式 IP 档案不存在，未修改当前草稿")
                fields = json.loads(profile["fields"])
            return {"working": write_working(db, user_id, body.expected_version, version(db, user_id),
                fields, [], [], [])}

    @router.post("/working/confirm")
    def confirm_working(body: WorkingVersionInput, auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = working_row(db, user_id)
            check_working(row, body.expected_version)
            if row is None:
                raise error(404, "not_found", "请先完善 IP 档案草稿")
            if row["base_version"] != version(db, user_id):
                raise conflict()
            if row["confirmed"]:
                return {"profile": public_profile(db.execute("SELECT * FROM ip_profiles WHERE user_id=?", (user_id,)).fetchone()),
                    "working": public_working(row, version(db, user_id))}
            payload = SaveInput(expected_version=row["base_version"], fields=ProfileFields(**json.loads(row["fields"])))
            validate_save(payload)
            profile = save(db, user_id, payload)
            working = write_working(db, user_id, row["version"], profile["version"], payload.fields.model_dump(),
                json.loads(row["facts"]), json.loads(row["suggestions"]), json.loads(row["unknowns"]), True)
            return {"profile": profile, "working": working}

    @router.get("/profile")
    def get_profile(auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            profile = db.execute("SELECT * FROM ip_profiles WHERE user_id=?", (user_id,)).fetchone()
            drafts = db.execute("SELECT * FROM ip_drafts WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT 20", (user_id,)).fetchall()
            return {"profile": public_profile(profile), "drafts": [public_draft(row) for row in drafts]}

    @router.post("/drafts")
    def submit_draft(body: DraftInput, auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        payload = encoded(body.model_dump(exclude={"request_id"}))
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM ip_drafts WHERE user_id=? AND request_id=?", (user_id, body.request_id)).fetchone()
            # Replay remains valid after confirmation even though the profile version advanced.
            if existing:
                if existing["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他内容，请使用新的请求编号")
                return {"draft": public_draft(existing)}
            if version(db, user_id) != body.base_version:
                raise conflict()
            draft_id = str(uuid.uuid4())
            db.execute("""INSERT INTO ip_drafts(id,user_id,request_id,payload,base_version,fields,interview_summary,created_at)
                VALUES(?,?,?,?,?,?,?,?)""", (draft_id, user_id, body.request_id, payload, body.base_version,
                encoded(body.fields.model_dump()), body.interview_summary, datetime.now(timezone.utc).isoformat()))
            return {"draft": public_draft(db.execute("SELECT * FROM ip_drafts WHERE id=?", (draft_id,)).fetchone())}

    @router.post("/drafts/{draft_id}/confirm")
    def confirm_draft(draft_id: str, body: SaveInput, auth=Depends(authenticated)):
        user_id = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            draft = db.execute("SELECT * FROM ip_drafts WHERE id=? AND user_id=?", (draft_id, user_id)).fetchone()
            if draft is None:
                raise error(404, "not_found", "草稿不存在")
            validate_save(body)
            if draft["status"] != "pending" or draft["base_version"] != body.expected_version:
                raise conflict()
            profile = save(db, user_id, body)
            db.execute("UPDATE ip_drafts SET status='confirmed',confirmed_version=? WHERE id=?", (profile["version"], draft_id))
            return {"profile": profile, "draft_id": draft_id}

    @router.put("/profile")
    def edit_profile(body: SaveInput, auth=Depends(authenticated)):
        validate_save(body)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            return {"profile": save(db, str(auth["user"]["id"]), body)}

    return router
