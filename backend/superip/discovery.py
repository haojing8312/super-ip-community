"""Agent-executed discovery: persist evidence, never pretend to run a search."""
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Annotated, Literal
from urllib.parse import urlsplit, unquote

from fastapi import APIRouter, Depends
from pydantic import Field, StringConstraints, field_validator, model_validator

from .ip_profile import StrictInput, encoded, public_profile
from .creator import current_plan


Nonblank = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")]


def validate_url(value):
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or any(c.isspace() for c in value):
        raise ValueError("URL must be HTTP(S)")
    return value


def homepage_identity(url, platform):
    """Only explicit public profile paths identify an account; tracking is not identity."""
    try:
        parsed = urlsplit(url)
        hosts, prefix = ({"douyin.com", "www.douyin.com"}, "/user/") if platform == "douyin" else (
            {"xiaohongshu.com", "www.xiaohongshu.com"}, "/user/profile/")
        if (parsed.scheme not in ("http", "https") or parsed.hostname not in hosts
                or parsed.username or parsed.password or parsed.port not in (None, 80, 443)):
            return None
        match = re.fullmatch(re.escape(prefix) + r"([A-Za-z0-9_-]+)/?", unquote(parsed.path))
        return (platform, match.group(1)) if match else None
    except ValueError:
        return None


class DiscoveryInput(StrictInput):
    platform: Literal["douyin", "xiaohongshu"]
    requirements: str = ""


class DiscoveryEvidence(StrictInput):
    url: Nonblank
    title: Nonblank
    excerpt: Nonblank
    observed_at: Nonblank

    @field_validator("url")
    @classmethod
    def http_url(cls, value):
        return validate_url(value)

    @field_validator("observed_at")
    @classmethod
    def zoned_timestamp(cls, value):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("Evidence time requires timezone")
        return value


class DiscoveryCandidate(StrictInput):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: Nonblank
    account_url: str = ""
    category: Literal["similar", "stage", "expression"]
    verification: Literal["homepage_checked", "content_only"]
    recommendation: Nonblank
    learn_from: Nonblank
    avoid_copying: Nonblank
    evidence: list[DiscoveryEvidence] = Field(min_length=1)

    @model_validator(mode="after")
    def verified_homepage(self):
        if self.account_url:
            validate_url(self.account_url)
        if self.verification == "homepage_checked" and (
                not self.account_url or not any(item.url == self.account_url for item in self.evidence)):
            raise ValueError("Checked homepage requires matching evidence URL")
        return self


class DiscoveryResultInput(StrictInput):
    request_id: Nonblank = Field(max_length=128)
    status: Literal["completed", "blocked"]
    queries: list[Nonblank]
    provider: str
    coverage_notes: Nonblank
    candidates: list[DiscoveryCandidate] = Field(max_length=10)

    @model_validator(mode="after")
    def consistent_result(self):
        if self.status == "blocked" and self.candidates:
            raise ValueError("Blocked search cannot contain candidates")
        if self.status == "completed" and (not self.queries or not self.provider.strip() or not self.candidates):
            raise ValueError("Completed search requires queries, provider and candidates")
        ids = [item.id for item in self.candidates]
        urls = [item.account_url for item in self.candidates if item.account_url]
        if len(set(ids)) != len(ids) or len(set(urls)) != len(urls):
            raise ValueError("Candidate IDs and homepage URLs must be unique")
        return self


def create_discovery_router(app, authenticated, error):
    router = APIRouter(prefix="/api/benchmarks/discoveries")

    def profile(db, user):
        return public_profile(db.execute("SELECT * FROM ip_profiles WHERE user_id=?", (user,)).fetchone())

    def get_row(db, user, discovery_id):
        row = db.execute("SELECT * FROM benchmark_discoveries WHERE id=? AND user_id=?", (discovery_id, user)).fetchone()
        if row is None:
            raise error(404, "not_found", "寻找对标任务不存在")
        return row

    def public(db, user, row):
        value = json.loads(row["value"])
        current = profile(db, user)
        stale = current is None or current["version"] != value["profile_version"]
        if value.get("plan_snapshot") is not None:
            plan = current_plan(db, user)
            stale = stale or plan is None or plan["is_stale"] or plan["version"] != value.get("plan_version")
        return {**value, "is_stale": stale}

    def fresh(value):
        if value["is_stale"]:
            raise error(409, "version_conflict", "IP 档案或本次使用的计划已变化，请重新发起寻找对标")

    @router.post("")
    def create(body: DiscoveryInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            current = profile(db, user)
            if current is None:
                raise error(409, "profile_required", "请先确认保存我的 IP 档案")
            value = {"id": str(uuid.uuid4()), **body.model_dump(), "profile_version": current["version"],
                     "profile_snapshot": current, "status": "waiting_agent",
                     "created_at": datetime.now(timezone.utc).isoformat(), "result": None}
            plan = current_plan(db, user)
            if plan and plan["is_stale"]:
                plan = None
            value.update(plan_snapshot=plan, plan_version=plan["version"] if plan else None)
            db.execute("INSERT INTO benchmark_discoveries(id,user_id,value) VALUES(?,?,?)", (value["id"], user, encoded(value)))
            return {"discovery": {**value, "is_stale": False}}

    @router.get("")
    def listing(auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            rows = db.execute("SELECT * FROM benchmark_discoveries WHERE user_id=? ORDER BY rowid DESC LIMIT 20", (user,)).fetchall()
            return {"items": [public(db, user, row) for row in rows]}

    @router.get("/{discovery_id}")
    def get(discovery_id: str, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            return {"discovery": public(db, user, get_row(db, user, discovery_id))}

    @router.post("/{discovery_id}/result")
    def submit(discovery_id: str, body: DiscoveryResultInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        payload = encoded(body.model_dump(exclude={"request_id"}))
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = get_row(db, user, discovery_id)
            value = public(db, user, row)
            if row["request_id"] == body.request_id:
                if row["result_payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他搜索结果")
                return {"discovery": value}
            if value["result"] is not None:
                raise error(409, "result_exists", "此任务已提交结果，请重新发起寻找对标")
            fresh(value)
            identities = set()
            for item in body.candidates:
                identity = homepage_identity(item.account_url, value["platform"])
                if item.verification == "homepage_checked" and identity is None:
                    raise error(400, "invalid_request", "已核实主页必须属于任务平台的标准账号主页")
                if identity is not None:
                    if identity in identities:
                        raise error(400, "invalid_request", "同一账号主页不能重复推荐")
                    identities.add(identity)
            value["status"] = body.status
            value["result"] = {**body.model_dump(exclude={"request_id", "status", "candidates"}),
                               "candidates": [{**item.model_dump(), "accepted_source_id": None} for item in body.candidates]}
            value.pop("is_stale")
            db.execute("UPDATE benchmark_discoveries SET value=?,request_id=?,result_payload=? WHERE id=?",
                       (encoded(value), body.request_id, payload, discovery_id))
            return {"discovery": {**value, "is_stale": False}}

    @router.post("/{discovery_id}/candidates/{candidate_id}/accept")
    def accept(discovery_id: str, candidate_id: str, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = public(db, user, get_row(db, user, discovery_id))
            candidates = value["result"]["candidates"] if value["result"] else []
            candidate = next((item for item in candidates if item["id"] == candidate_id), None)
            if candidate is None:
                raise error(404, "not_found", "候选账号不存在")
            fresh(value)
            if candidate["verification"] != "homepage_checked":
                raise error(409, "candidate_unverified", "尚未核实账号主页，暂不能加入对标库")
            sources = [json.loads(row["value"]) for row in db.execute("SELECT value FROM benchmark_sources WHERE user_id=? ORDER BY rowid", (user,))]
            # Preserve previously accepted source even when its URL was subsequently edited.
            source = next((s for s in sources if s["id"] == candidate["accepted_source_id"]), None)
            if source is None:
                identity = homepage_identity(candidate["account_url"], value["platform"])
                source = next((s for s in sources if s["kind"] == "account" and
                               homepage_identity(s["url"], value["platform"]) == identity), None)
            if source is None:
                timestamp = datetime.now(timezone.utc).isoformat()
                evidence_text = "\n\n".join(f"标题：{item['title']}\nURL：{item['url']}\n采集时间：{item['observed_at']}\n摘录：{item['excerpt']}" for item in candidate["evidence"])
                notes = (f"推荐：{candidate['recommendation']}\n可学习：{candidate['learn_from']}\n不宜照搬：{candidate['avoid_copying']}"
                         f"\n分类：{candidate['category']}\n搜索覆盖与局限：{value['result']['coverage_notes']}")
                source = {"id": str(uuid.uuid4()), "version": 1, "title": candidate["name"], "kind": "account",
                          "url": candidate["account_url"], "notes": notes, "evidence_text": evidence_text,
                          "access_status": "provided", "created_at": timestamp, "updated_at": timestamp}
                db.execute("INSERT INTO benchmark_sources VALUES(?,?,?,?)", (source["id"], user, 1, encoded(source)))
            candidate["accepted_source_id"] = source["id"]
            value.pop("is_stale")
            db.execute("UPDATE benchmark_discoveries SET value=? WHERE id=?", (encoded(value), discovery_id))
            return {"source": source}

    return router
