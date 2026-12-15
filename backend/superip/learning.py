"""Account-scoped learning workspaces, frozen model runs and explicit adoption."""
from __future__ import annotations
from .ai_policies import render_policy, capture
from .task_concurrency import task_key

import asyncio
import hashlib
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
import re
import secrets
import sys
import threading
import uuid
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator

from .business_number_store import assign_number
from .creator import RequestId, build_context, timestamp
from .discovery import homepage_identity, validate_url
from .ip_profile import StrictInput, encoded
from .learning_runner import (ACTIVE, LEARNING_RUN_TIMEOUT_SECONDS, RESULT_SAVE_RESERVE_SECONDS,
                              LearningManager, append_run_event)
from .learning_profile import fetch_learning_profile
from .learning_research import research_packet, resolve_findings, merge_limitations
from .local_agent import cli_command, stop_process_before_release
from .text_length import count_text
from .text_script import TEXT_POLICY, SIMPLIFIED_PROMPT, learning as simplify_learning
from .rewrite_policy import rewrite_length_policy
from .workbuddy_setup import WorkBuddySetup


STREAM_AUTH_RECHECK_SECONDS = 20
LEARNING_SKILLS = {
    "topics": "superip-viral-topics",
    "marketing": "superip-marketing-script",
    "brain": "superip-ip-brain-research",
    "scripts": "superip-topic-script",
}
# Account authentication may already consume ~15 seconds; leave headroom for
# WorkBuddy's 30-second single-tool guidance after a pending response.
WORKBUDDY_SAMPLE_WAIT_SECONDS = 10
MAX_WORKBUDDY_SAMPLE_JOBS = 8
PROFILE_LOOKUP_WAIT_SECONDS = 6
_PROFILE_LOOKUP_SLOTS = threading.BoundedSemaphore(2)


def _validate_sample_link(url):
    """Check supported work forms without doing network I/O in input parsing.

    The provider still verifies public DNS and each redirect before fetching.
    """
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443) or parsed.fragment
                or any(char.isspace() for char in url)):
            raise ValueError()
        path = parsed.path.rstrip("/")
        valid = False
        if host in {"douyin.com", "www.douyin.com"}:
            valid = bool(re.fullmatch(r"/(?:share/)?video/[0-9]{10,25}", path))
            if path == "/jingxuan":
                ids = parse_qs(parsed.query, keep_blank_values=True).get("modal_id", [])
                valid = len(ids) == 1 and bool(re.fullmatch(r"[0-9]{10,25}", ids[0]))
        elif host in {"iesdouyin.com", "www.iesdouyin.com"}:
            valid = bool(re.fullmatch(r"/share/video/[0-9]{10,25}", path))
        elif host == "jingxuan.douyin.com":
            valid = not parsed.query and bool(re.fullmatch(r"/m/video/[0-9]{10,25}", path))
        elif host == "v.douyin.com":
            valid = bool(re.fullmatch(r"/[A-Za-z0-9_-]+", path))
        if not valid:
            raise ValueError()
    except ValueError:
        raise ValueError("学习链接需为公开 HTTPS 抖音单个作品地址；主页、列表及其他平台请改用真实原文或已提取的文案") from None


def _source_read_budget(run):
    if run.get("execution_mode") == "workbuddy":
        return None
    started = datetime.fromisoformat(run["started_at"])
    elapsed = max(0, (datetime.now(timezone.utc) - started).total_seconds())
    return max(0, LEARNING_RUN_TIMEOUT_SECONDS - RESULT_SAVE_RESERVE_SECONDS - elapsed)


class LearningSampleInput(StrictInput):
    kind: Literal["link", "video_text", "user_text"]
    title: str = Field(default="", max_length=300)
    url: str = Field(default="", max_length=2000)
    text: str = Field(default="", max_length=60000)
    spoken_complete: bool = Field(default=False, strict=True)
    source_id: str | None = None
    text_id: str | None = None

    @model_validator(mode="after")
    def valid(self):
        if self.url:
            validate_url(self.url)
        if self.kind == "link" and not self.url.strip():
            raise ValueError("链接样本必须填写作品链接")
        if self.kind == "link":
            _validate_sample_link(self.url)
        if self.kind == "video_text" and (not self.source_id or not self.text_id):
            raise ValueError("请选择视频及其原文版本")
        if self.kind == "user_text" and not self.text.strip():
            raise ValueError("文字样本不能为空")
        if self.kind != "user_text" and self.spoken_complete:
            raise ValueError("只有手动原文可以声明为完整口播")
        return self


class BrainFields(StrictInput):
    name: str = Field(default="", max_length=100)
    homepage_url: str = Field(default="", max_length=2000)
    mode: Literal["shallow", "deep"] = "shallow"
    samples: list[LearningSampleInput] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid(self):
        self.name = self.name.strip()
        self.homepage_url = self.homepage_url.strip()
        if not self.name and not self.homepage_url:
            raise ValueError("仅使用样本时，请填写账号名称；也可提供主页自动识别")
        if not self.homepage_url.strip() and not self.samples:
            raise ValueError("请提供账号主页或学习样本")
        if self.homepage_url:
            parsed = urlparse(self.homepage_url)
            if parsed.scheme != "https" or not homepage_identity(self.homepage_url, "douyin"):
                raise ValueError("账号主页需为标准公开抖音 HTTPS /user/ 链接")
        identities = [(s.kind, s.url.strip() if s.kind == "link" else s.source_id if s.kind == "video_text" else s.text.strip())
                      for s in self.samples]
        if len(set(identities)) != len(identities):
            raise ValueError("同一作品或重复文字不能作为多个学习样本")
        return self


class BrainCreate(BrainFields):
    request_id: RequestId


class BrainUpdate(BrainFields):
    expected_version: int = Field(ge=1)


def _brain_name_fields(fields, previous=None):
    """Resolve display names outside SQLite transactions; identity stays the URL."""
    name, homepage = fields["name"], fields["homepage_url"]
    same_account = previous and homepage_identity(homepage, "douyin") == homepage_identity(previous["homepage_url"], "douyin")
    if name:
        if same_account and name == previous["name"]:
            return {"name": name, "name_source": previous.get("name_source", "manual"),
                    "name_notice": previous.get("name_notice", "")}
        return {"name": name, "name_source": "manual", "name_notice": ""}
    from .video_providers.douyin import ProviderFailure
    try:
        profile = fetch_learning_profile(homepage)
        nickname = profile.get("name")
        if (isinstance(nickname, str) and nickname.strip()
                and homepage_identity(profile.get("account_url", ""), "douyin") == homepage_identity(homepage, "douyin")):
            return {"name": nickname.strip()[:100], "name_source": "profile", "name_notice": ""}
    except ProviderFailure:
        pass
    return _pending_brain_name(fields)


def _pending_brain_name(fields):
    account_id = homepage_identity(fields["homepage_url"], "douyin")[1]
    return {"name": f"抖音账号 · {account_id[-8:]}", "name_source": "pending",
            "name_notice": "暂时未能读取账号名称，已按主页建立档案；读取归属匹配的作品后会自动补齐，也可手动填写。"}


async def _resolve_brain_name(fields, previous=None):
    if fields["name"]:
        return _brain_name_fields(fields, previous)

    def read():
        if not _PROFILE_LOOKUP_SLOTS.acquire(blocking=False):
            return _pending_brain_name(fields)
        try:
            return _brain_name_fields(fields, previous)
        finally:
            # A timed-out await does not stop urllib; hold the slot until it exits.
            _PROFILE_LOOKUP_SLOTS.release()

    try:
        return await asyncio.wait_for(asyncio.to_thread(read), timeout=PROFILE_LOOKUP_WAIT_SECONDS)
    except TimeoutError:
        return _pending_brain_name(fields)


def _name_from_matched_sample(db, user, run, sample):
    """Fill a pending display name without changing a run's frozen inputs."""
    from .learning_sources import PUBLIC_SAMPLE_PROVENANCE
    author = sample.get("author")
    if (sample.get("account_match") is not True or not isinstance(author, str) or not author.strip()
            or sample.get("provenance") not in PUBLIC_SAMPLE_PROVENANCE):
        return
    row = db.execute("SELECT value FROM learning_brains WHERE id=? AND user_id=?", (run["brain_id"], user)).fetchone()
    if not row:
        return
    brain = json.loads(row["value"])
    expected = homepage_identity(brain["homepage_url"], "douyin")
    if (brain.get("name_source") != "pending" or brain.get("archived")
            or brain["version"] != run["brain_version"] or expected is None
            or homepage_identity(sample.get("account_url", ""), "douyin") != expected):
        return
    brain.update(name=author.strip()[:100], name_source="sample", name_notice="", updated_at=timestamp())
    db.execute("UPDATE learning_brains SET value=? WHERE id=?", (encoded(brain), brain["id"]))


class VersionInput(StrictInput):
    expected_version: int = Field(ge=1)


class LearningInputs(StrictInput):
    industry: str = Field(default="", max_length=500)
    persona_direction: str = Field(default="", max_length=1000)
    persona: str = Field(default="", max_length=500)
    audience: str = Field(default="", max_length=1000)
    product_name: str = Field(default="", max_length=500)
    selling_points: str = Field(default="", max_length=5000)
    offer: str = Field(default="", max_length=3000)
    template_id: Literal["", "general", "problem_solution", "story"] = "general"
    target_words: Literal[200, 300, 500, 800] = 300


class RunCreate(StrictInput):
    execution_strategy: Literal["direct", "agent"] | None = None
    request_id: RequestId
    kind: Literal["topics", "marketing", "brain", "scripts"]
    inputs: LearningInputs = Field(default_factory=LearningInputs)
    brain_id: str | None = None
    brain_version: int | None = Field(default=None, ge=1)
    parent_run_id: str | None = None
    topic_id: str | None = None


class WorkBuddyHandoff(StrictInput):
    request_id: RequestId


class LearningTopic(StrictInput):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    title: str = Field(min_length=1, max_length=300)
    hook: str = Field(min_length=1, max_length=2000)
    angle: str = Field(min_length=1, max_length=3000)
    source_refs: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="before")
    @classmethod
    def single_reference_compatibility(cls, value):
        if isinstance(value, dict) and "sample_id" in value:
            value = dict(value)
            reference = value.pop("sample_id")
            if not isinstance(reference, str) or not reference:
                raise ValueError("选题引用须为样本编号字符串")
            if "source_refs" in value and value["source_refs"] != [reference]:
                raise ValueError("选题的 sample_id 与 source_refs 冲突，请只保留 source_refs 数组")
            value["source_refs"] = [reference]
        return value


class LearningCandidate(StrictInput):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    title: str = Field(min_length=1, max_length=300)
    body: str = Field(max_length=30000)
    notes: str = Field(default="", max_length=5000)


class LearningFinding(StrictInput):
    sample_id: str = Field(default="", max_length=128)
    excerpt: str = Field(default="", max_length=5000)
    quote_id: str | None = Field(default=None, pattern=r"^q_[a-f0-9]{20}$")
    observation: str = Field(min_length=1, max_length=5000)

    @model_validator(mode="after")
    def has_evidence(self):
        if not self.quote_id and (not self.sample_id or not self.excerpt.strip()):
            raise ValueError("请用 context.evidence_bank 的 quote_id，或填写 sample_id 与连续原文 excerpt")
        return self


class AccountInsight(StrictInput):
    conclusion: str = Field(min_length=1, max_length=3000)
    certainty: Literal["observed", "inferred", "unknown"]
    source_refs: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def nonblank(self):
        if not self.conclusion.strip():
            raise ValueError("账号分析结论不能为空白；无法判断时说明缺少的证据")
        return self


class AccountProfile(StrictInput):
    industry: AccountInsight
    audience: AccountInsight
    offering: AccountInsight
    persona: AccountInsight


class LearningResult(StrictInput):
    opportunity: str = Field(default="", max_length=20000)
    style_analysis: str = Field(default="", max_length=20000)
    limitations: list[str] = Field(default_factory=list, max_length=30)
    topics: list[LearningTopic] = Field(default_factory=list, max_length=5)
    candidates: list[LearningCandidate] = Field(default_factory=list, max_length=3)
    findings: list[LearningFinding] = Field(default_factory=list, max_length=50)
    account_profile: AccountProfile | None = None


class ResultInput(StrictInput):
    expected_version: int = Field(ge=1)
    result: LearningResult


class SampleRead(StrictInput):
    url: str = Field(min_length=1, max_length=2000)


class BrowserOpen(StrictInput):
    homepage_url: str = Field(min_length=1, max_length=2000)


class AdoptInput(StrictInput):
    request_id: RequestId
    candidate_id: str = Field(min_length=1, max_length=64)


def _get(db, table, user, identifier, error):
    # table is a module constant supplied only by handlers, never request input.
    row = db.execute(f"SELECT value FROM {table} WHERE id=? AND user_id=?", (identifier, user)).fetchone()
    if row is None:
        raise error(404, "not_found", "学习记录不存在")
    return json.loads(row["value"])


def _same_brain_payload(saved, current):
    if saved == current:
        return True
    try:
        previous, incoming = json.loads(saved), json.loads(current)
        for sample in previous.get("samples", []):
            if not isinstance(sample, dict):
                return False
            sample.setdefault("spoken_complete", False)
        return previous == incoming
    except (TypeError, ValueError, AttributeError):
        return False


def _save_run(db, run):
    run["updated_at"] = timestamp()
    db.execute("UPDATE learning_runs SET status=?,value=? WHERE id=?", (run["status"], encoded(run), run["id"]))


def _samples(db, user, brain, error):
    result = []
    for index, item in enumerate(brain["samples"]):
        if item["kind"] == "link":
            continue
        record = {"id": f"sample-{index + 1}", "title": item["title"], "source_url": item["url"],
                  "observed_at": timestamp(), "account_match": None, "author": "", "account_url": None,
                  "limitations": ["用户提供的样本，未自动核验账号归属"], "source_id": None, "text_id": None}
        if item["kind"] == "user_text":
            complete = item.get("spoken_complete") is True
            record.update(text=item["text"], text_kind="user_text", provenance="user_provided",
                          spoken_complete=complete, spoken_evidence=complete)
            if complete:
                record["limitations"].append("完整口播由用户声明，尚未通过作品音视频自动核实")
            else:
                record["limitations"].append("未声明为完整口播；不计入深度学习的口播样本")
        else:
            row = db.execute("SELECT value FROM video_source_texts WHERE id=? AND source_id=? AND user_id=?",
                             (item["text_id"], item["source_id"], user)).fetchone()
            src = db.execute("SELECT value FROM video_sources WHERE id=? AND user_id=?", (item["source_id"], user)).fetchone()
            if not row or not src:
                raise error(404, "sample_not_found", "所选视频或文字版本不存在")
            text, source = json.loads(row["value"]), json.loads(src["value"])
            record.update(text=text["text"], text_kind=text["kind"], source_id=item["source_id"],
                          text_id=text["id"], text_version=text["version"], source_url=source.get("source_url", ""),
                          author=source.get("author", ""), provenance="saved_video_text")
            basis, visited = text, set()
            while basis.get("kind") == "user_correction" and basis.get("base_text_id") and basis["id"] not in visited:
                visited.add(basis["id"])
                base_row = db.execute("SELECT value FROM video_source_texts WHERE id=? AND source_id=? AND user_id=?",
                                      (basis["base_text_id"], item["source_id"], user)).fetchone()
                if not base_row:
                    break
                basis = json.loads(base_row["value"])
            record["spoken_evidence"] = basis.get("kind") == "transcript"
            if not record["spoken_evidence"]:
                record["limitations"].append("此版本来自发布文案，不能作为已提取的口播全文")
        if len(record["text"].strip()) < 20:
            raise error(400, "sample_too_short", "每份文字样本至少需要 20 字实际内容")
        if len(record["text"]) > 60000:
            raise error(400, "sample_too_large", "单份学习样本不能超过 60000 字")
        result.append(record)
    return result


def _is_spoken_sample(db, user, sample):
    """Do not trust old spoken_evidence flags without a transcript basis."""
    kind = sample.get("text_kind")
    if kind == "user_text":
        return sample.get("spoken_complete") is True
    if kind == "transcript":
        return True
    if kind != "user_correction" or not sample.get("source_id") or not sample.get("text_id"):
        return False
    text_id, visited = sample["text_id"], set()
    while text_id and text_id not in visited:
        visited.add(text_id)
        row = db.execute("SELECT value FROM video_source_texts WHERE id=? AND source_id=? AND user_id=?",
                         (text_id, sample["source_id"], user)).fetchone()
        if not row:
            return False
        version = json.loads(row["value"])
        if version.get("kind") == "transcript":
            return True
        if version.get("kind") != "user_correction":
            return False
        text_id = version.get("base_text_id")
    return False


def _sample_keys(sample):
    """Deduplicate frozen evidence without performing a new remote request."""
    from .video_providers.douyin import ProviderFailure, _expected_work_id
    keys = set()
    if sample.get("id"):
        keys.add(("id", sample["id"]))
    if sample.get("source_id") and sample.get("text_id"):
        keys.add(("video_text", sample["source_id"], sample["text_id"]))
    for field in ("source_url", "requested_url"):
        url = sample.get(field)
        if url:
            try:
                work_id = _expected_work_id(url)
            except (ValueError, ProviderFailure):
                work_id = None
            keys.add(("douyin_work", work_id) if work_id else ("url", url))
    return keys


def _retained_samples(db, user, brain, current_samples):
    """Reuse actual prior reads only within this owned brain's exact version.

    Failed/cancelled model runs may already have completed expensive source
    reads. Their immutable evidence remains usable; no timestamp is refreshed.
    Explicit current text takes precedence over an older read of the same work.
    """
    from .learning_sources import PUBLIC_SAMPLE_PROVENANCE
    result = list(current_samples)
    if brain.get("archived") or len(result) >= 20:
        return result
    known = set().union(*(_sample_keys(item) for item in result)) if result else set()
    rows = db.execute("SELECT value FROM learning_runs WHERE user_id=? "
                      "AND status IN ('completed','incomplete','failed','cancelled','interrupted') "
                      "AND json_extract(value,'$.kind')='brain' "
                      "AND json_extract(value,'$.brain_id')=? "
                      "AND json_extract(value,'$.brain_version')=? ORDER BY rowid DESC",
                      (user, brain["id"], brain["version"]))
    for row in rows:
        previous = json.loads(row["value"])
        for sample in previous.get("samples", []):
            if (sample.get("provenance") not in PUBLIC_SAMPLE_PROVENANCE
                    or sample.get("text_kind") not in {"post_caption", "transcript"}
                    or sample.get("account_match") is False
                    or not isinstance(sample.get("text"), str) or not sample["text"].strip()
                    or len(sample["text"]) > 60000 or not sample.get("id")
                    or not sample.get("source_url") or not sample.get("observed_at")):
                continue
            keys = _sample_keys(sample)
            if known.intersection(keys):
                continue
            # Copy this record. The previous run and its evidence stay untouched.
            retained = {**sample, "cached_from_run_id": sample.get("cached_from_run_id") or previous["id"]}
            result.append(retained)
            known.update(keys)
            if len(result) == 20:
                return result
    return result


def _public_run(run):
    # The handoff capability is only delivered in the explicit copy prompt.
    public = {key: value for key, value in run.items() if key != "handoff_code" and not key.startswith("_")}
    public["can_retry_save"] = bool(run.get("_direct_result_ready") and run["status"] in {"failed", "interrupted"})
    # Correct the presentation of legacy partial reports without rewriting them.
    if (run["kind"] == "brain" and run["status"] == "completed"
            and (run.get("result") or {}).get("coverage", {}).get("limited")):
        public.update(status="incomplete", stage="incomplete")
        public["events"] = [{**event, "code": "incomplete"} if event.get("code") == "completed" else event
                            for event in run.get("events", [])]
    return public


def _workbuddy_prompt(run):
    run_id = run["id"]
    handoff_code = run["handoff_code"]
    skill_name = run.get("recommended_skill_name") or LEARNING_SKILLS[run["kind"]]
    return (render_policy('learning.-workbuddy-prompt.1', None, {'v0': f'{skill_name}', 'v1': f"{run['recovery_of_run_id']}", 'v2': f'{run_id}', 'v3': f'{run_id}', 'v4': f'{handoff_code}', 'v5': f'{run_id}', 'v6': f'{handoff_code}', 'v7': f'{run_id}', 'v8': f'{handoff_code}', 'v9': f'{run_id}', 'v10': handoff_code}))


def create_learning_router(app, authenticated, error):
    router = APIRouter(prefix="/api/learning")
    manager = LearningManager(app, error)
    app.state.learning = manager
    sample_jobs = {}
    discovery_gate = asyncio.Lock()

    def discovery_response(run):
        catalog = run["source_catalog"]
        response = {"catalog": catalog, "version": run["version"], "research": research_packet(run)}
        if catalog["status"] == "blocked":
            response["error"] = {"code": catalog.get("code") or "account_works_unavailable",
                                 "message": catalog.get("message") or "未取得可核验的账号作品。"}
        return response

    @router.post("/browser/open")
    def browser_open(body: BrowserOpen, auth=Depends(authenticated)):
        native = getattr(app.state, 'browser_service', None)
        if native and (native.available() or native.required):
            from .browser_service import BrowserRead
            job = native.start(str(auth['user']['id']), BrowserRead(request_id='learning-connect-'+uuid.uuid4().hex,
                platform='douyin', operation='connect'))
            return {'status': 'waiting_login', 'job_id': job['id'], 'message': '请在工作台的平台页面完成登录。'}
        from .learning_catalog import open_account_browser
        from .video_providers.douyin import ProviderFailure
        try:
            return open_account_browser(app.state.settings.data_dir, str(auth["user"]["id"]), body.homepage_url)
        except (ValueError, ProviderFailure) as exc:
            raise error(400, "browser_unavailable", str(exc)) from None

    def check_callback(request, run):
        if run.get("execution_mode") == "workbuddy":
            if request.headers.get("x-superip-agent"):
                raise error(403, "agent_scope_denied", "WorkBuddy 手动任务只能由当前登录账号操作")
            supplied = request.headers.get("x-superip-handoff-code", "")
            if not supplied or not secrets.compare_digest(supplied, run.get("handoff_code", "")):
                raise error(403, "handoff_code_required", "请使用本次继续处理指令中的授权码")
            if getattr(request.state, "auth_session_stamp", None) != app.state.local_agent_session_stamp():
                raise error(409, "session_changed", "登录状态已变化，请重新读取")
            if run["status"] != "awaiting_workbuddy":
                raise error(409, "run_not_active", "本次学习任务已结束或取消")
            return
        manager.check_token(request, run)

    @router.get("/templates")
    def templates(auth=Depends(authenticated)):
        return {"items": [
            {"id": "general", "name": "通用口播", "description": "围绕真实产品价值，写成自然直接的口播文案"},
            {"id": "problem_solution", "name": "问题与解决", "description": "从具体问题切入，解释原因并给出可执行方法"},
            {"id": "story", "name": "场景故事", "description": "用明确标注的示例场景表达价值，不编造亲历或客户案例"},
        ]}

    @router.get("/brains")
    def brains(auth=Depends(authenticated)):
        rows = app.state.store.all("SELECT value FROM learning_brains WHERE user_id=? ORDER BY rowid DESC", (str(auth["user"]["id"]),))
        return {"items": [b for r in rows if not (b := json.loads(r["value"])).get("archived")]}

    @router.post("/brains")
    async def create_brain(body: BrainCreate, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        fields = body.model_dump(exclude={"request_id"})
        payload = encoded(fields)
        with app.state.store.transaction() as db:
            old = db.execute("SELECT payload,value FROM learning_brains WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if not _same_brain_payload(old["payload"], payload):
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他 IP 大脑")
                return {"brain": json.loads(old["value"])}
            _samples(db, user, fields, error)
        resolved_fields = {**fields, **await _resolve_brain_name(fields)}
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            # A concurrent retry may finish during the public profile read.
            old = db.execute("SELECT payload,value FROM learning_brains WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if not _same_brain_payload(old["payload"], payload):
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他 IP 大脑")
                return {"brain": json.loads(old["value"])}
            _samples(db, user, fields, error)
            value = {"id": str(uuid.uuid4()), "version": 1, **resolved_fields, "archived": False,
                     "latest_run_id": None, "created_at": timestamp(), "updated_at": timestamp()}
            db.execute("INSERT INTO learning_brains VALUES(?,?,?,?,?)", (value["id"], user, body.request_id, payload, encoded(value)))
            return {"brain": value}

    @router.get("/brains/{brain_id}")
    def get_brain(brain_id: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            return {"brain": _get(db, "learning_brains", str(auth["user"]["id"]), brain_id, error)}

    @router.put("/brains/{brain_id}")
    async def update_brain(brain_id: str, body: BrainUpdate, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        fields = body.model_dump(exclude={"expected_version"})
        with app.state.store.transaction() as db:
            previous = _get(db, "learning_brains", user, brain_id, error)
            if previous["version"] != body.expected_version or previous["archived"]:
                raise error(409, "version_conflict", "IP 大脑已更新或移除，请重新读取")
            _samples(db, user, fields, error)
        resolved_fields = {**fields, **await _resolve_brain_name(fields, previous)}
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            brain = _get(db, "learning_brains", user, brain_id, error)
            if brain["version"] != body.expected_version or brain["archived"]:
                raise error(409, "version_conflict", "IP 大脑已更新或移除，请重新读取")
            _samples(db, user, fields, error)
            # Source metadata may improve the name without changing the user's
            # editable version while the profile lookup is in flight.
            if (previous.get("name_source") in {"pending", "profile", "sample"}
                    and (not fields["name"] or fields["name"] == previous["name"])
                    and homepage_identity(fields["homepage_url"], "douyin") == homepage_identity(brain["homepage_url"], "douyin")
                    and brain["name"] != previous["name"]):
                resolved_fields.update({key: brain.get(key, "") for key in ("name", "name_source", "name_notice")})
            brain.update(resolved_fields, version=brain["version"] + 1, latest_run_id=None, updated_at=timestamp())
            db.execute("UPDATE learning_brains SET value=? WHERE id=?", (encoded(brain), brain_id))
            return {"brain": brain}

    @router.delete("/brains/{brain_id}")
    def delete_brain(brain_id: str, body: VersionInput, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            brain = _get(db, "learning_brains", str(auth["user"]["id"]), brain_id, error)
            if brain["archived"]:
                return {"brain": brain}
            if brain["version"] != body.expected_version:
                raise error(409, "version_conflict", "IP 大脑已更新，请重新读取")
            brain.update(archived=True, version=brain["version"] + 1, updated_at=timestamp())
            db.execute("UPDATE learning_brains SET value=? WHERE id=?", (encoded(brain), brain_id))
            return {"brain": brain}

    @router.get("/runs")
    def runs(kind: Literal["topics", "marketing", "brain", "scripts"] | None = None, brain_id: str | None = None,
             limit: int = Query(default=100, ge=1, le=100), before: int | None = Query(default=None, ge=1, le=9223372036854775807),
             auth=Depends(authenticated)):
        clauses, values = ["user_id=?"], [str(auth["user"]["id"])]
        if kind is not None:
            clauses.append("json_extract(value,'$.kind')=?")
            values.append(kind)
        if brain_id is not None:
            clauses.append("json_extract(value,'$.brain_id')=?")
            values.append(brain_id)
        if before is not None:
            clauses.append("rowid<?")
            values.append(before)
        # Filter before bounding the page. A rowid cursor stays stable when a
        # newer task is inserted or an existing task updates its status.
        rows = app.state.store.all(
            "SELECT rowid AS cursor,value FROM learning_runs WHERE " + " AND ".join(clauses)
            + " ORDER BY rowid DESC LIMIT ?", (*values, limit + 1))
        page = rows[:limit]
        return {"items": [_public_run(json.loads(row["value"])) for row in page],
                "next_cursor": page[-1]["cursor"] if len(rows) > limit else None}

    @router.get("/runs/{run_id}")
    def run_get(run_id: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            return {"run": _public_run(_get(db, "learning_runs", str(auth["user"]["id"]), run_id, error))}

    @router.get("/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request, after: int = Query(default=0, ge=0), auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        stamp = getattr(request.state, "auth_session_stamp", None)

        def same_session():
            session = app.state.store.get_session()
            return (isinstance(stamp, str) and isinstance(session, dict)
                    and str(session.get("user", {}).get("id")) == user
                    and hashlib.sha256(json.dumps(session, sort_keys=True).encode()).hexdigest() == stamp)

        if not same_session():
            raise error(409, "session_changed", "登录状态已变化，请重新读取")
        # Check ownership before opening the response. Each stream read below is
        # an independent short query, so writers never wait on a long transaction.
        row = app.state.store.one("SELECT 1 FROM learning_runs WHERE id=? AND user_id=?", (run_id, user))
        if not row:
            raise error(404, "not_found", "学习记录不存在")
        if not same_session():
            raise error(409, "session_changed", "登录状态已变化，请重新读取")

        async def stream():
            cursor = after
            loop = asyncio.get_running_loop()
            last_auth_check = loop.time()
            while same_session():
                if loop.time() - last_auth_check >= STREAM_AUTH_RECHECK_SECONDS:
                    try:
                        refreshed = await asyncio.to_thread(authenticated, request)
                    except Exception:
                        break
                    if str(refreshed["user"]["id"]) != user or not same_session():
                        break
                    last_auth_check = loop.time()
                row = app.state.store.one(
                    "SELECT status,COALESCE(json_extract(value,'$.event_seq'),0) AS event_seq "
                    "FROM learning_runs WHERE id=? AND user_id=?", (run_id, user))
                if not row:
                    break
                if row["event_seq"] > cursor:
                    events_row = app.state.store.one(
                        "SELECT json_extract(value,'$.events') AS events "
                        "FROM learning_runs WHERE id=? AND user_id=?", (run_id, user))
                    if not events_row:
                        break
                    for item in json.loads(events_row["events"] or "[]"):
                        if not same_session():
                            return
                        if item["seq"] > cursor:
                            cursor = item["seq"]
                            yield json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
                if row["status"] not in ACTIVE or await request.is_disconnected():
                    break
                await asyncio.sleep(.2)

        return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    @router.post("/runs")
    async def run_create(body: RunCreate, request: Request, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        payload_fields = body.model_dump(exclude={"request_id", "execution_strategy"})
        if body.execution_strategy is not None:
            payload_fields["execution_strategy"] = body.execution_strategy
        payload = encoded(payload_fields)
        if body.kind == "brain" and body.execution_strategy == "direct":
            raise error(400, "research_required", "账号分析需要完整的资料研究流程")
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload,value FROM learning_runs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他生成输入")
                return {"run": _public_run(json.loads(old["value"]))}
            brain, parent, topic = None, None, None
            samples = []
            inputs = body.inputs.model_dump()
            if body.kind == "brain":
                if body.parent_run_id or body.topic_id:
                    raise error(400, "invalid_request", "账号学习任务不接受其他选题引用")
                if not body.brain_id or body.brain_version is None:
                    raise error(400, "brain_required", "请选择 IP 大脑及版本")
                brain = _get(db, "learning_brains", user, body.brain_id, error)
                if brain["version"] != body.brain_version or brain["archived"]:
                    raise error(409, "brain_changed", "IP 大脑已变化，请刷新后重新学习")
                samples = _retained_samples(db, user, brain, _samples(db, user, brain, error))
            elif body.kind == "scripts":
                if not body.parent_run_id or not body.topic_id:
                    raise error(400, "topic_required", "请先选择已生成的选题")
                parent = _get(db, "learning_runs", user, body.parent_run_id, error)
                if _public_run(parent)["status"] != "completed" or parent["kind"] not in ("topics", "brain"):
                    raise error(409, "parent_not_ready", "选题任务尚未完成")
                topic = next((t for t in parent["result"]["topics"] if t["id"] == body.topic_id), None)
                if not topic:
                    raise error(404, "topic_not_found", "选定题目不存在")
                brain, samples = parent["brain_snapshot"], parent["samples"]
                if body.brain_id is not None and (not brain or body.brain_id != brain["id"]):
                    raise error(409, "brain_changed", "所选账号与选题来源不一致")
                if body.brain_version is not None and (not brain or body.brain_version != brain["version"]):
                    raise error(409, "brain_changed", "账号版本与选题来源不一致，请重新核对")
                # Parent values are inherited unless the user explicitly overrides them.
                inputs = {**parent["inputs"], **body.inputs.model_dump(exclude_unset=True)}
            elif body.brain_id or body.brain_version or body.parent_run_id or body.topic_id:
                raise error(400, "invalid_request", "当前生成类型不接受其他任务引用")
            if body.kind == "topics" and not inputs["industry"].strip():
                raise error(400, "industry_required", "请填写行业领域")
            if body.kind == "marketing" and not inputs["product_name"].strip():
                raise error(400, "product_required", "请填写产品或服务名称")
            strategy = body.execution_strategy or ("agent" if body.kind == "brain" else "direct")
            if strategy == "direct" and any(not str(sample.get("text") or "").strip() for sample in samples):
                if body.execution_strategy == "direct":
                    raise error(409, "samples_required", "请先完成样本读取后再生成")
                strategy = "agent"
            config = app.state.local_agent_config(user)
            run_id = str(uuid.uuid4())
            try:
                command = cli_command(config.provider, config.executable)
                app.state.codebuddy_installer.reserve_agent(app.state.local_agent_busy, task_key(user, "learning_runs", run_id), config.provider)
            except (ValueError, RuntimeError) as exc:
                raise error(409, "codebuddy_unavailable", str(exc)) from None
            from .ai_policies import model_for
            from copy import copy
            config = copy(config)
            config.model = model_for("direct-text-tasks.instruction.1" if strategy == "direct" else "learning.run-create.1", config.model)
            try:
                token = secrets.token_urlsafe(32)
                run = {"_ai_policy_snapshot": capture("learning.", "direct-text", "copy-review.", "integrations/workbuddy/skills/"), "id": run_id, "text_policy": TEXT_POLICY, "version": 1, "kind": body.kind, "inputs": inputs,
                       "_execution_strategy": strategy,
                       "_requested_model": config.model,
                       "length_policy": rewrite_length_policy(inputs["target_words"]),
                       "brain_id": brain["id"] if brain else None, "brain_version": brain["version"] if brain else None,
                       "brain_snapshot": brain, "parent_run_id": body.parent_run_id, "topic_id": body.topic_id, "parent_kind": parent["kind"] if parent else None,
                       "selected_topic": topic, "parent_result": parent["result"] if parent else None,
                       "context_snapshot": build_context(db, user, error, "writing"), "samples": samples,
                       "cached_sample_count": sum(bool(s.get("cached_from_run_id")) for s in samples),
                       "source_failures": [], "result": None, "status": "queued", "stage": "queued", "error": None,
                       "created_at": timestamp(), "updated_at": timestamp(), "started_at": None, "finished_at": None}
                append_run_event(run, "queued")
                assign_number(db, "learning_runs", user, run)
                db.execute("INSERT INTO learning_runs VALUES(?,?,?,?,?,?)", (run_id, user, body.request_id, payload, "queued", encoded(run)))
            except BaseException:
                app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, task_key(user, "learning_runs", run_id))
                raise
        task = None
        try:
            bundle = WorkBuddySetup(app.state.settings.data_dir)
            skill_name = LEARNING_SKILLS[body.kind]
            skill = bundle.bundle / "skills" / skill_name / "SKILL.md"
            if not skill.is_file():
                raise error(503, "skill_missing", f"缺少{skill_name}技能文件")
            skill_bytes = skill.read_bytes()
            from .ai_policies import skill_text as managed_skill
            skill_text = managed_skill("integrations/workbuddy/skills/" + skill_name + "/SKILL.md", skill_bytes.decode("utf-8"))
            skill_bytes = skill_text.encode("utf-8")
            run.update(skill_name=skill_name, skill_sha256=hashlib.sha256(skill_bytes).hexdigest())
            if body.kind == "brain":
                reference = skill.parent / "references" / "research-method.md"
                if reference.is_file():
                    reference_bytes = managed_skill("integrations/workbuddy/skills/" + skill_name + "/references/research-method.md", reference.read_text(encoding="utf-8")).encode("utf-8")
                    skill_text += "\n\n" + reference_bytes.decode("utf-8")
                    run["skill_references"] = [{"path": "references/research-method.md",
                                                "sha256": hashlib.sha256(reference_bytes).hexdigest()}]
            run["skill_prompt_sha256"] = hashlib.sha256(skill_text.encode("utf-8")).hexdigest()
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE learning_runs SET value=? WHERE id=?", (encoded(run), run_id))
            prompt = (render_policy('learning.run-create.1', None, {'v0': skill_text, 'v1': f'{run_id}', 'v2': SIMPLIFIED_PROMPT}))
            env = dict(os.environ)
            env.update(SUPERIP_AGENT_TOKEN=token, SUPERIP_AGENT_SCENE="learning", SUPERIP_LOCAL_PORT=str(request.url.port or 33720))
            if not getattr(sys, "frozen", False):
                env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
            mcp = {"command": bundle.command, "args": bundle.args, "env": {key: env[key] for key in
                   ("SUPERIP_AGENT_TOKEN", "SUPERIP_AGENT_SCENE", "SUPERIP_LOCAL_PORT", "PYTHONPATH") if key in env}}
            env["_SUPERIP_MCP_CONFIG"] = json.dumps({"mcpServers": {"superip": mcp}})
            workdir = app.state.settings.data_dir / "agent-workspaces" / "learning" / run_id
            workdir.mkdir(parents=True, exist_ok=True)
            (workdir / "frozen-skill.md").write_bytes(skill_text.encode("utf-8"))
            stamp = app.state.local_agent_session_stamp()
            manager.register_token(run_id, user, token, stamp)
            task = asyncio.create_task(manager.execute(run_id, user, command, prompt, env, workdir,
                 config.model if config.provider=="codex" else (getattr(prompt, "policy_model", "") or config.model), stamp, allow_web=body.kind == "brain", skill_text=skill_text))
            manager.tasks[run_id] = task
            return {"run": _public_run(run)}
        except Exception as exc:
            manager.revoke(run_id)
            manager.set_stage(run_id, "failed", "failed", str(exc))
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, task_key(user, "learning_runs", run_id))
            if isinstance(exc, error):
                raise
            raise error(503, "learning_start_failed", "学习任务启动失败，请检查本地组件") from exc

    @router.get("/runs/{run_id}/workbuddy-handoff")
    def get_workbuddy_handoff(run_id: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            run = _get(db, "learning_runs", str(auth["user"]["id"]), run_id, error)
            if run.get("execution_mode") != "workbuddy":
                raise error(404, "not_found", "WorkBuddy 手动任务不存在")
            return {"run": _public_run(run), "prompt": _workbuddy_prompt(run)}

    @router.post("/runs/{run_id}/workbuddy-handoff")
    def workbuddy_handoff(run_id: str, body: WorkBuddyHandoff, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        payload = encoded({"recovery_of_run_id": run_id, "execution_mode": "workbuddy"})
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload,value FROM learning_runs WHERE user_id=? AND request_id=?",
                             (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他学习任务")
                resumed = json.loads(old["value"])
                return {"run": _public_run(resumed), "prompt": _workbuddy_prompt(resumed)}
            source = _get(db, "learning_runs", user, run_id, error)
            if source["status"] not in {"failed", "interrupted"} and not (
                    source["status"] == "cancelled" and source.get("execution_mode") == "workbuddy"):
                raise error(409, "run_not_failed", "只有失败、中断或已取消的 WorkBuddy 手动任务可以交由 WorkBuddy 继续")
            existing = db.execute(
                "SELECT value FROM learning_runs WHERE user_id=? AND "
                "json_extract(value,'$.recovery_of_run_id')=? AND status IN ('completed','incomplete','awaiting_workbuddy') "
                "ORDER BY CASE status WHEN 'completed' THEN 0 ELSE 1 END, rowid DESC LIMIT 1",
                (user, run_id),
            ).fetchone()
            if existing:
                resumed = json.loads(existing["value"])
                return {"run": _public_run(resumed), "prompt": _workbuddy_prompt(resumed)}
            frozen = ("version", "kind", "inputs", "length_policy", "brain_id", "brain_version",
                      "brain_snapshot", "parent_run_id", "topic_id", "parent_kind", "selected_topic",
                      "parent_result", "context_snapshot", "samples", "cached_sample_count")
            resumed = deepcopy({key: source[key] for key in frozen if key in source})
            resumed.update(id=str(uuid.uuid4()), execution_mode="workbuddy", recovery_of_run_id=run_id,
                           recommended_skill_name=LEARNING_SKILLS[source["kind"]],
                           handoff_code=secrets.token_urlsafe(32),
                           prior_source_failures=deepcopy(source.get("source_failures", [])), source_failures=[],
                           result=None, status="awaiting_workbuddy", stage="awaiting_workbuddy", error=None,
                           created_at=timestamp(), updated_at=timestamp(), started_at=None, finished_at=None)
            assign_number(db, "learning_runs", user, resumed)
            db.execute("INSERT INTO learning_runs VALUES(?,?,?,?,?,?)",
                       (resumed["id"], user, body.request_id, payload, resumed["status"], encoded(resumed)))
            return {"run": _public_run(resumed), "prompt": _workbuddy_prompt(resumed)}

    @router.post("/runs/{run_id}/retry-save")
    async def retry_save(run_id: str, request: Request, auth=Depends(authenticated)):
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户恢复保存文案")
        user = str(auth["user"]["id"])
        workdir = app.state.settings.data_dir / "agent-workspaces" / "learning" / run_id
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            run = _get(db, "learning_runs", user, run_id, error)
            if not _public_run(run)["can_retry_save"] or not (workdir / "direct-generated.json").is_file():
                raise error(409, "result_missing", "没有可恢复的完整文案，请重新生成")
            if run_id in manager.tasks and not manager.tasks[run_id].done():
                raise error(409, "task_finishing", "任务正在结束，请稍后恢复保存")
            skill_text = (workdir / "frozen-skill.md").read_bytes().decode("utf-8")
            if hashlib.sha256(skill_text.encode()).hexdigest() != run["skill_prompt_sha256"]:
                raise error(409, "source_changed", "本次写作依据已变化，请重新生成")
            run.update(status="queued", stage="queued", error=None, _save_only=True)
            run.pop("finished_at", None)
            _save_run(db, run)
        stamp = app.state.local_agent_session_stamp()
        manager.register_token(run_id, user, secrets.token_urlsafe(32), stamp)
        manager.tasks[run_id] = asyncio.create_task(manager.execute(run_id, user, [], "", {}, workdir,
            run.get("_requested_model", ""), stamp, skill_text=skill_text, manage_gate=False))
        return {"run": _public_run(run)}

    @router.post("/runs/{run_id}/cancel")
    async def cancel(run_id: str, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            run = _get(db, "learning_runs", str(auth["user"]["id"]), run_id, error)
            if run["status"] in ACTIVE or run["status"] == "awaiting_workbuddy":
                run.update(status="cancelled", stage="cancelled", finished_at=timestamp(),
                           error={"code": "cancelled", "message": "用户已取消生成"})
                append_run_event(run, "cancelled")
                _save_run(db, run)
        stop = manager.stops.get(run_id)
        if stop:
            stop.set()
        if run.get("execution_mode") == "workbuddy":
            job = sample_jobs.get(run_id)
            if job and not job["task"].done():
                job["task"].cancel()
            manager.stops.pop(run_id, None)
        manager.revoke(run_id)
        process = manager.processes.get(run_id)
        if process:
            await stop_process_before_release(process)
        task = manager.tasks.get(run_id)
        if task:
            await asyncio.gather(task, return_exceptions=True)
        return {"run": _public_run(run)}

    def requirements(run):
        return {"topic_count": 5 if run["kind"] in ("topics", "brain") else 0,
                "candidate_count": 3 if run["kind"] == "marketing" or (run["kind"] == "scripts" and run["parent_kind"] == "brain") else 2 if run["kind"] == "scripts" else 0,
                "target_words": run["inputs"]["target_words"],
                **({"length_policy": rewrite_length_policy(run["length_policy"]["target"])} if "length_policy" in run else {}),
                "target_sample_count": (5 if run["brain_snapshot"]["mode"] == "deep" else 3) if run["brain_snapshot"] else 0,
                "findings_required": run["kind"] == "brain", "source_refs": [s["id"] for s in run["samples"]],
                **({"source_reading": {"platforms": ["douyin"], "search_site": "douyin.com",
                    "work_url_examples": ["https://www.douyin.com/video/作品编号",
                                          "https://v.douyin.com/分享码/"],
                    "homepage_is_sample": False, "other_platforms_are_samples": False}}
                   if run["kind"] == "brain" else {}),
                "result_fields": ["opportunity", "style_analysis", "limitations", "topics", "candidates", "findings"]
                                 + (["account_profile"] if run["kind"] == "brain" else []),
                **({"account_profile_required": True,
                    "account_profile_fields": ["industry", "audience", "offering", "persona"],
                    "account_insight_fields": {"conclusion": "对标账号的分析结论；无证据时明确尚无法判断",
                        "certainty": "observed / inferred / unknown", "source_refs": "支撑该结论的样本ID数组；unknown允许空数组"},
                    "completion": "深度5份/浅度3份实际分析样本达标才completed；不足保存incomplete，不得称已完成。",
                    "subject": "分析brain_snapshot指定的对标账号，不需要用户自己的行业、人群、产品或人设。"}
                   if run["kind"] == "brain" else {}),
                "topic_fields": ["id", "title", "hook", "angle", "source_refs"],
                "finding_fields": ["sample_id", "excerpt", "observation", "quote_id"],
                "preferred_finding_format": {"quote_id": "context.research.evidence_bank 中的真实编号", "observation": "该原文支持的观察与限制"}}

    @router.get("/runs/{run_id}/context")
    def context(run_id: str, request: Request, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            run = _get(db, "learning_runs", str(auth["user"]["id"]), run_id, error)
            check_callback(request, run)
            append_run_event(run, "reading_context" if run.get("_execution_strategy") == "direct" else "mcp_ready")
            if run["stage"] != "generating":
                append_run_event(run, "generating")
            run["stage"] = "generating"
            _save_run(db, run)
            return {"run": _public_run(run), "result_requirements": requirements(run),
                    **({"research": research_packet(run)} if run["kind"] == "brain" else {})}

    @router.post("/runs/{run_id}/sources/discover")
    async def sources_discover(run_id: str, request: Request, auth=Depends(authenticated)):
        from .learning_catalog import browser_profile, discover_account_works
        user = str(auth["user"]["id"])
        # Cache once per frozen run. Duplicate model calls neither reopen the
        # browser nor advance the version, including blocked platform responses.
        async with discovery_gate:
            with app.state.store.transaction() as db:
                run = _get(db, "learning_runs", user, run_id, error)
                check_callback(request, run)
                if run["kind"] != "brain":
                    raise error(403, "agent_scope_denied", "只有账号学习可以发现作品")
                if run.get("source_catalog"):
                    return discovery_response(run)
                homepage = run["brain_snapshot"]["homepage_url"]
                if not homepage:
                    raise error(400, "homepage_required", "仅提供原文时直接分析现有样本，无需发现账号作品")
            budget = _source_read_budget(run)
            native = getattr(app.state, 'browser_service', None)
            if native and (native.available() or native.required):
                from .browser_service import BrowserRead
                result = await asyncio.to_thread(native.wait, user,
                    BrowserRead(request_id='learning-catalog-'+run_id, platform='douyin', operation='account', url=homepage),
                    manager.stops.get(run_id), min(120, budget) if budget is not None else 120)
                data = result.get('result') or {}
                catalog = {'status': 'succeeded' if data.get('items') else 'blocked', 'items': data.get('items', []),
                           'account_url': homepage, 'observed_at': data.get('observed_at'), 'complete_account': False,
                           'message': result.get('message', ''), 'provider': 'embedded_webview2'}
            else:
                catalog = await discover_account_works(homepage, timeout=min(40, budget) if budget is not None else 40,
                    stop=manager.stops.get(run_id), profile_dir=browser_profile(app.state.settings.data_dir, user))
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                run = _get(db, "learning_runs", user, run_id, error)
                check_callback(request, run)
                run["source_catalog"] = catalog
                run["version"] += 1
                _save_run(db, run)
            return discovery_response(run)

    @router.post("/runs/{run_id}/samples/read")
    async def sample_read(run_id: str, body: SampleRead, request: Request, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            run = _get(db, "learning_runs", str(auth["user"]["id"]), run_id, error)
            check_callback(request, run)
        return await read_background_sample(run_id, body, request, auth)

    async def read_background_sample(run_id, body, request, auth):
        """Return bounded pending responses for both CodeBuddy and WorkBuddy."""
        user = str(auth["user"]["id"])
        stamp = getattr(request.state, "auth_session_stamp", None)
        reported_failure = None
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            run = _get(db, "learning_runs", user, run_id, error)
            check_callback(request, run)
            if run["kind"] != "brain":
                raise error(403, "agent_scope_denied", "只有 IP 大脑学习任务可以读取账号样本")
            old = next((s for s in run["samples"] if s.get("requested_url") == body.url or s.get("source_url") == body.url), None)
            if old:
                return {"sample": old, "version": run["version"]}
            if len(run["samples"]) >= 20:
                raise error(409, "sample_limit", "本次学习最多读取 20 份样本")
            state = run.get("sample_read_job") or {}
            if state.get("status") == "pending" and state.get("url") != body.url:
                raise error(409, "sample_read_pending", "请先等待当前作品读取完成，再读取另一条作品")
            if state.get("status") == "failed":
                if state.get("url") == body.url:
                    reported_failure = state["error"]
                run.pop("sample_read_job", None)
                _save_run(db, run)
            if not reported_failure and not run.get("sample_read_job"):
                if sum(not item["task"].done() for item in sample_jobs.values()) >= MAX_WORKBUDDY_SAMPLE_JOBS:
                    raise error(503, "sample_read_busy", "当前读取任务较多，请稍后重试")
                run["sample_read_job"] = {"url": body.url, "status": "pending"}
                _save_run(db, run)
        if reported_failure:
            raise error(reported_failure["status"], reported_failure["code"], reported_failure["message"])

        job = sample_jobs.get(run_id)
        if job and not job["task"].done() and job["stamp"] != stamp:
            job["stop"].set()
            job["task"].cancel()
        if not job or job["task"].done():
            manual = run.get("execution_mode") == "workbuddy"
            stop = manager.stops.setdefault(run_id, threading.Event())

            async def perform_read():
                try:
                    return await read_sample_locked(run_id, body, request, auth)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if isinstance(exc, error):
                        failure = {"status": exc.status, "code": exc.code, "message": exc.message}
                    else:
                        failure = {"status": 502, "code": "sample_read_failed", "message": "读取学习样本失败，请稍后重试"}
                    if failure["code"] == "sample_read_interrupted":
                        # Shutdown or session change leaves the persisted job
                        # pending so the next authorized poll can restart it.
                        return {"status": "pending", "url": body.url, "retry_after_seconds": 15}
                    if stamp == app.state.local_agent_session_stamp():
                        with app.state.store.transaction() as db:
                            db.execute("BEGIN IMMEDIATE")
                            current = _get(db, "learning_runs", user, run_id, error)
                            if current["status"] in (*ACTIVE, "awaiting_workbuddy") and current.get("sample_read_job") == {"url": body.url, "status": "pending"}:
                                current["sample_read_job"] = {"url": body.url, "status": "failed", "error": failure}
                                _save_run(db, current)
                    return {"error": failure}

            task = asyncio.create_task(perform_read())
            job = {"task": task, "stamp": stamp, "stop": stop}
            sample_jobs[run_id] = job
            if manual:
                manager.tasks[run_id] = task
            manager.sample_tasks[run_id] = task

            def release(done):
                if sample_jobs.get(run_id) is job:
                    sample_jobs.pop(run_id, None)
                if manager.tasks.get(run_id) is done:
                    manager.tasks.pop(run_id, None)
                if manager.sample_tasks.get(run_id) is done:
                    manager.sample_tasks.pop(run_id, None)
                if manual and manager.stops.get(run_id) is stop:
                    manager.stops.pop(run_id, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(release)
        done, _ = await asyncio.wait({job["task"]}, timeout=WORKBUDDY_SAMPLE_WAIT_SECONDS)
        if not done:
            return {"status": "pending", "url": body.url,
                    "retry_after_seconds": 15 if run.get("execution_mode") == "workbuddy" else 0,
                    **({"message": "作品仍在后台读取；请用同一链接继续查询，不要并发读取其他作品或提交报告。"}
                       if run.get("execution_mode") != "workbuddy" else {})}
        if job["task"].cancelled():
            raise error(409, "sample_read_interrupted", "样本读取已中断，请重新调用以恢复")
        result = job["task"].result()
        if "error" in result:
            failure = result["error"]
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                current = _get(db, "learning_runs", user, run_id, error)
                if current.get("sample_read_job", {}).get("status") == "failed" and current["sample_read_job"]["url"] == body.url:
                    current.pop("sample_read_job")
                    _save_run(db, current)
            raise error(failure["status"], failure["code"], failure["message"])
        return result

    async def read_sample_locked(run_id, body, request, auth):
        from .learning_sources import LearningSourceFailure, read_learning_sample
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            run = _get(db, "learning_runs", user, run_id, error)
            check_callback(request, run)
            if run["kind"] != "brain":
                raise error(403, "agent_scope_denied", "只有 IP 大脑学习任务可以读取账号样本")
            old = next((s for s in run["samples"] if s.get("requested_url") == body.url or s.get("source_url") == body.url), None)
            if old:
                return {"sample": old, "version": run["version"]}
            if len(run["samples"]) >= 20:
                raise error(409, "sample_limit", "本次学习最多读取 20 份样本")
            brain = run["brain_snapshot"]
            manual_stop = manager.stops.setdefault(run_id, threading.Event()) if run.get("execution_mode") == "workbuddy" else None
            session_stamp = getattr(request.state, "auth_session_stamp", None) if manual_stop else None
        watcher = None
        if manual_stop:
            async def stop_after_session_change():
                while not manual_stop.is_set():
                    if session_stamp != app.state.local_agent_session_stamp():
                        manual_stop.set()
                        return
                    await asyncio.sleep(.5)
            watcher = asyncio.create_task(stop_after_session_change())
        try:
            budget = _source_read_budget(run)
            sample = await read_learning_sample(app, user, body.url, brain["mode"], brain["homepage_url"], manager.stops.get(run_id),
                                               **({"timeout_budget": budget} if budget is not None else {}))
            if sample.get("account_match") is False:
                raise LearningSourceFailure("account_mismatch", "作品归属与目标账号不一致，未纳入学习样本")
            if not sample.get("text", "").strip() or len(sample["text"]) > 60000:
                raise LearningSourceFailure("invalid_sample", "样本文字为空或超过 60000 字")
        except LearningSourceFailure as exc:
            if run.get("execution_mode") == "workbuddy" and exc.code == "cancelled":
                raise error(409, "sample_read_interrupted", "样本读取已中断，可用同一指令重试") from None
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                current = _get(db, "learning_runs", user, run_id, error)
                check_callback(request, current)
                current["source_failures"] = (current["source_failures"] + [{"url": body.url, "code": exc.code, "message": str(exc)}])[-30:]
                _save_run(db, current)
            raise error(exc.status, exc.code, str(exc)) from None
        finally:
            if watcher:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
                if session_stamp != app.state.local_agent_session_stamp() and manager.stops.get(run_id) is manual_stop:
                    manager.stops.pop(run_id, None)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            run = _get(db, "learning_runs", user, run_id, error)
            check_callback(request, run)
            if len(run["samples"]) >= 20:
                raise error(409, "sample_limit", "本次学习最多读取 20 份样本")
            old = next((s for s in run["samples"] if s.get("source_url") == sample["source_url"]), None)
            if old:
                run.pop("sample_read_job", None)
                _save_run(db, run)
                return {"sample": old, "version": run["version"]}
            sample["requested_url"] = body.url
            sample["user_designated"] = any(item["kind"] == "link" and item["url"] == body.url for item in brain["samples"])
            # A catalog work carries an explicit author ID from this account's
            # page. Bind only the same canonical work, never nickname matches.
            if sample.get("account_match") is None and brain["homepage_url"]:
                match = next((item for item in (run.get("source_catalog") or {}).get("items", [])
                    if item.get("account_match") is True and item.get("url") == sample.get("source_url")
                    and homepage_identity(item.get("account_url", ""), "douyin") == homepage_identity(brain["homepage_url"], "douyin")), None)
                if match:
                    sample.update(account_match=True, account_url=match["account_url"], account_match_basis="account_catalog_author_id")
            if sample.get("account_match") is None:
                sample.setdefault("limitations", []).append("未核实作品与目标账号的归属；" + ("仅按用户指定样本分析" if sample["user_designated"] else "此搜索样本不可代表已验证账号作品"))
            run["samples"].append(sample)
            run["version"] += 1
            run["stage"] = "generating"
            run.pop("sample_read_job", None)
            _save_run(db, run)
            _name_from_matched_sample(db, user, run, sample)
            return {"sample": sample, "version": run["version"]}

    @router.post("/runs/{run_id}/result")
    def submit(run_id: str, body: ResultInput, request: Request, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            run = _get(db, "learning_runs", user, run_id, error)
            check_callback(request, run)
            if run["version"] != body.expected_version:
                raise error(409, "version_conflict", "学习依据已变化，请重新读取 context")
            if run.get("sample_read_job", {}).get("status") == "pending":
                raise error(409, "sample_read_pending", "请等待作品读取完成后再提交分析结果")
            result, required = body.result.model_dump(), requirements(run)
            if run["kind"] != "brain":
                result.pop("account_profile", None)
            try:
                result["findings"] = resolve_findings(result["findings"], run["samples"])
            except ValueError as exc:
                raise error(400, "invalid_evidence", str(exc)) from None
            if len(result["topics"]) != required["topic_count"] or len(result["candidates"]) != required["candidate_count"]:
                raise error(400, "result_count", f"本轮需要 {required['topic_count']} 个选题和 {required['candidate_count']} 份文案")
            for key in ("topics", "candidates"):
                if len({i["id"] for i in result[key]}) != len(result[key]) or any(not i["title"].strip() for i in result[key]):
                    raise error(400, "invalid_result", "候选编号必须唯一，标题不能为空")
            if any(not t["hook"].strip() or not t["angle"].strip() for t in result["topics"]):
                raise error(400, "invalid_result", "选题开头和角度不能为空")
            if run["kind"] == "topics" and not result["opportunity"].strip():
                raise error(400, "invalid_result", "请提供具体内容机会说明")
            if any(not c["body"].strip() for c in result["candidates"]):
                raise error(400, "invalid_result", "候选文案应为完整正文")
            samples = {s["id"]: s for s in run["samples"]}
            for topic in result["topics"]:
                if any(ref not in samples for ref in topic["source_refs"]):
                    raise error(400, "invalid_reference", "选题只能引用本轮实际读取的样本")
            for finding in result["findings"]:
                sample = samples.get(finding["sample_id"])
                if not sample or not finding["excerpt"].strip() or finding["excerpt"] not in sample["text"] or not finding["observation"].strip():
                    raise error(400, "invalid_evidence", "风格分析引用必须来自实际样本原文")
            if run["kind"] == "brain":
                if not samples or not result["findings"] or not result["style_analysis"].strip():
                    raise error(409, "evidence_required", "尚无真实样本及有引用的风格分析，不能完成 IP 学习")
                if any(not topic["source_refs"] for topic in result["topics"]):
                    raise error(400, "invalid_reference", "IP 大脑选题需引用实际学习样本")
                supported = {finding["sample_id"] for finding in result["findings"]}
                profile = result.get("account_profile")
                if profile is None:
                    raise error(400, "invalid_result", "请提交account_profile中的industry、audience、offering、persona，分析对象是对标账号；每项含conclusion、certainty、source_refs，无证据填unknown并说明。")
                for key, insight in profile.items():
                    refs = insight["source_refs"]
                    if (any(ref not in supported for ref in refs)
                            or insight["certainty"] != "unknown" and not refs):
                        raise error(400, "invalid_evidence", f"account_profile.{key}必须引用有原文依据的样本；无法判断时certainty填unknown。")
                if any(ref not in supported for topic in result["topics"] for ref in topic["source_refs"]):
                    raise error(400, "invalid_evidence", "每份被选题引用的样本至少需要一条原文依据，可使用 evidence_bank 中的 quote_id")
                mode = run["brain_snapshot"]["mode"]
                spoken = [s for s in samples.values() if _is_spoken_sample(db, user, s)]
                if mode == "deep" and not spoken:
                    raise error(409, "spoken_evidence_required", "深度学习至少需要一份真实口播全文或用户提供的完整文案")
                target = 5 if mode == "deep" else 3
                eligible = spoken if mode == "deep" else list(samples.values())
                covered = sum(s["id"] in supported and (s.get("account_match") is True if run["brain_snapshot"].get("homepage_url")
                              else s.get("account_match") is not False) for s in eligible)
                result["coverage"] = {"mode": mode, "actual": covered, "target": target,
                                      "sample_count": len(samples), "verified_account_count": sum(s.get("account_match") is True for s in samples.values()),
                                      "cached_sample_count": sum(bool(s.get("cached_from_run_id")) for s in samples.values()),
                                      "limited": covered < target}
                limitations = [message for sample in samples.values() for message in sample.get("limitations", [])]
                if result["coverage"]["cached_sample_count"]:
                    limitations.append(f"复用了同一账号档案版本中已读取的 {result['coverage']['cached_sample_count']} 份样本，保留原始读取时间；不代表本轮重新抓取。")
                if covered < target:
                    limitations.append(f"本次使用了 {covered} 份{'口播' if mode == 'deep' else '实际'}样本，少于目标 {target} 份；风格结论仅适用于已读取范围")
                limitations += [f"读取失败：{item['message']}" for item in run["source_failures"]]
                result["limitations"] = merge_limitations(result["limitations"], limitations)
            if run.get("text_policy") == TEXT_POLICY:
                result = simplify_learning(result)
            if "length_policy" in run:
                for candidate in result["candidates"]:
                    candidate["body_length"] = count_text(candidate["body"])
            status = "incomplete" if run["kind"] == "brain" and result["coverage"]["limited"] else "completed"
            run.update(result=result, status=status, stage=status, error=None, finished_at=timestamp())
            append_run_event(run, status)
            _save_run(db, run)
            if run["kind"] == "brain":
                brain = _get(db, "learning_brains", user, run["brain_id"], error)
                if brain["version"] == run["brain_version"] and not brain["archived"]:
                    brain.update(latest_run_id=run_id, updated_at=timestamp())
                    db.execute("UPDATE learning_brains SET value=? WHERE id=?", (encoded(brain), brain["id"]))
        if run.get("execution_mode") == "workbuddy" and run["status"] in {"completed", "incomplete", "failed"}:
            stop = manager.stops.pop(run_id, None)
            if stop:
                stop.set()
        return {"run": _public_run(run)}

    @router.post("/runs/{run_id}/adopt")
    def adopt(run_id: str, body: AdoptInput, auth=Depends(authenticated)):
        from .video_copy import create_learning_project
        user = str(auth["user"]["id"])
        payload = encoded({"run_id": run_id, "candidate_id": body.candidate_id})
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload,value FROM learning_adoptions WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他候选文案")
                adoption = json.loads(old["value"])
                project = _get(db, "video_copy_projects", user, adoption["project_id"], error)
                return {"project": project, "adoption": adoption}
            run = _get(db, "learning_runs", user, run_id, error)
            if run["status"] != "completed":
                raise error(409, "run_not_complete", "请等待候选文案生成完成")
            candidate = next((c for c in run["result"]["candidates"] if c["id"] == body.candidate_id), None)
            if not candidate:
                raise error(404, "candidate_not_found", "候选文案不存在")
            project = create_learning_project(db, user, error, run=run, candidate=candidate, request_id="learning:" + str(uuid.uuid4()))
            adoption = {"id": str(uuid.uuid4()), "run_id": run_id, "candidate_id": candidate["id"],
                        "project_id": project["id"], "creation_id": project["current_creation_id"], "created_at": timestamp()}
            db.execute("INSERT INTO learning_adoptions VALUES(?,?,?,?,?)", (adoption["id"], user, body.request_id, payload, encoded(adoption)))
            return {"project": project, "adoption": adoption}

    return router
