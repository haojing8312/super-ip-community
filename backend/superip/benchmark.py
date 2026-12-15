"""Evidence-backed benchmark reports; never fetch remote links or change IP profiles."""
import json
import uuid
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from pydantic import Field, field_validator, model_validator

from .business_number_store import assign_number
from .ip_profile import StrictInput, encoded


class SourceInput(StrictInput):
    title: str
    kind: Literal["account", "work"]
    url: str = ""
    notes: str = ""
    evidence_text: str = ""

    @model_validator(mode="after")
    def valid_source(self):
        if not self.title.strip() or not (self.url.strip() or self.evidence_text.strip()):
            raise ValueError("Provide title and URL or evidence")
        if self.url:
            parts = urlsplit(self.url)
            if parts.scheme not in ("http", "https") or not parts.hostname or any(c.isspace() for c in self.url):
                raise ValueError("Only HTTP(S) URLs are supported")
        return self


class SourceUpdate(SourceInput):
    expected_version: int = Field(ge=1)
    url: str
    notes: str
    evidence_text: str
    access_status: Literal["pending", "provided", "retrieved", "unavailable"]

    @model_validator(mode="after")
    def valid_status(self):
        if self.access_status in ("provided", "retrieved") and not self.evidence_text.strip():
            raise ValueError("Evidence is required")
        if self.access_status == "unavailable" and not self.notes.strip():
            raise ValueError("Explain unavailable source")
        return self


def create_source(db, user, body, *, identifier=None, retrieved=False):
    """Shared source creation for UI and immutable browser evidence imports."""
    identifier = identifier or str(uuid.uuid4())
    row = db.execute('SELECT value FROM benchmark_sources WHERE id=? AND user_id=?',(identifier,str(user))).fetchone()
    if row:
        return json.loads(row['value'])
    timestamp = datetime.now(timezone.utc).isoformat()
    value = {**body.model_dump(), 'id':identifier, 'version':1,
             'access_status':'retrieved' if retrieved else 'provided' if body.evidence_text.strip() else 'pending',
             'created_at':timestamp,'updated_at':timestamp}
    db.execute('INSERT INTO benchmark_sources VALUES(?,?,?,?)',(identifier,str(user),1,encoded(value)))
    return value


class SourceVersion(StrictInput):
    source_id: str = Field(min_length=1)
    version: int = Field(ge=1)


class Finding(StrictInput):
    source_id: str = Field(min_length=1)
    excerpt: str
    observation: str

    @field_validator("excerpt", "observation")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Cannot be blank")
        return value


class ReportInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    profile_version: int = Field(ge=0)
    source_versions: list[SourceVersion] = Field(min_length=1)
    summary: str
    findings: list[Finding] = Field(min_length=1)
    recommendations: str = ""
    limitations: str = ""

    @field_validator("request_id", "summary")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Cannot be blank")
        return value


def create_benchmark_router(app, authenticated, error):
    router = APIRouter(prefix="/api/benchmarks")

    def profile_version(db, user):
        row = db.execute("SELECT version FROM ip_profiles WHERE user_id=?", (user,)).fetchone()
        return row["version"] if row else 0

    def source(db, user, sid):
        row = db.execute("SELECT value FROM benchmark_sources WHERE id=? AND user_id=?", (sid, user)).fetchone()
        if row is None:
            raise error(404, "not_found", "对标资料不存在")
        return json.loads(row["value"])

    def public_report(db, user, row):
        result = json.loads(row["value"])
        stale = profile_version(db, user) != result["profile_version"]
        for item in result["source_versions"]:
            current = db.execute("SELECT version FROM benchmark_sources WHERE id=? AND user_id=?", (item["source_id"], user)).fetchone()
            stale = stale or current is None or current["version"] != item["version"]
        return {**result, "is_stale": stale}

    @router.get("")
    def list_sources(auth=Depends(authenticated)):
        rows = app.state.store.all("SELECT value FROM benchmark_sources WHERE user_id=? ORDER BY rowid DESC", (str(auth["user"]["id"]),))
        values = [json.loads(row["value"]) for row in rows]
        return {"items": sorted(values, key=lambda value: value["updated_at"], reverse=True)}

    @router.post("")
    def add_source(body: SourceInput, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            value = create_source(db, auth['user']['id'], body)
        return {"source": value}

    @router.put("/{source_id}")
    def update_source(source_id: str, body: SourceUpdate, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            current = source(db, str(auth["user"]["id"]), source_id)
            if current["version"] != body.expected_version:
                raise error(409, "version_conflict", "对标资料已更新，请重新读取")
            value = {**current, **body.model_dump(exclude={"expected_version"}), "version": current["version"] + 1,
                     "updated_at": datetime.now(timezone.utc).isoformat()}
            db.execute("UPDATE benchmark_sources SET version=?,value=? WHERE id=?", (value["version"], encoded(value), source_id))
            return {"source": value}

    @router.get("/reports")
    def list_reports(auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            rows = db.execute("SELECT value FROM benchmark_reports WHERE user_id=? ORDER BY rowid DESC LIMIT 20", (user,)).fetchall()
            return {"items": [public_report(db, user, row) for row in rows]}

    @router.post("/reports")
    def submit_report(body: ReportInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        payload = encoded(body.model_dump(exclude={"request_id"}))
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT value,payload FROM benchmark_reports WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if existing:
                if existing["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他报告")
                return {"report": public_report(db, user, existing)}
            if profile_version(db, user) != body.profile_version:
                raise error(409, "version_conflict", "IP 档案已更新，请重新读取后分析")
            snapshots = {}
            for item in body.source_versions:
                if item.source_id in snapshots:
                    raise error(400, "invalid_request", "对标资料不能重复选择")
                current = source(db, user, item.source_id)
                if current["version"] != item.version:
                    raise error(409, "version_conflict", "对标资料已更新，请重新读取后分析")
                if not current["evidence_text"].strip():
                    raise error(400, "invalid_request", "请先补充可引用的对标原文")
                snapshots[item.source_id] = current
            cited = set()
            for finding in body.findings:
                if finding.source_id not in snapshots or finding.excerpt not in snapshots[finding.source_id]["evidence_text"]:
                    raise error(400, "invalid_request", "分析引用必须来自所选资料的原文")
                cited.add(finding.source_id)
            if cited != set(snapshots):
                raise error(400, "invalid_request", "每份对标资料至少需要一条分析引用")
            limitations = body.limitations
            if body.profile_version == 0:
                limitations = (limitations.rstrip() + "\n尚无已确认 IP 档案，本报告仅作一般分析，不能判断个人定位差异。").lstrip()
            value = {**body.model_dump(exclude={"request_id"}), "limitations": limitations,
                     "id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(),
                     "source_snapshots": list(snapshots.values())}
            assign_number(db, "benchmark_reports", user, value)
            db.execute("INSERT INTO benchmark_reports VALUES(?,?,?,?,?)", (value["id"], user, body.request_id, payload, encoded(value)))
            return {"report": {**value, "is_stale": False}}

    app.state.benchmark_report_submit = lambda user, payload: submit_report(ReportInput.model_validate(payload), {'user':{'id':user}})
    return router
