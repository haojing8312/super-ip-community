"""Read public benchmark works with the existing subscription, queue and desktop host."""

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import Field, StrictBool, field_validator
from .browser_extract import canonical_account, work_id
from .browser_service import BrowserRead, PLATFORMS
from .creator import current_profile
from .ip_profile import StrictInput, encoded


class RadarSettings(StrictInput):
    keywords: list[str] = Field(default_factory=list, max_length=6)
    platforms: list[Literal["douyin", "xiaohongshu"]] = Field(
        default_factory=lambda: ["douyin"], min_length=1, max_length=2
    )
    max_fans: int = Field(default=10000, ge=100, le=1000000, strict=True)
    min_likes: int = Field(default=500, ge=1, le=10000000, strict=True)
    multiple: float = Field(default=3, ge=1, le=1000, allow_inf_nan=False)

    @field_validator("keywords")
    @classmethod
    def clean_keywords(cls, values):
        terms = list(dict.fromkeys(s.strip() for s in values if s.strip()))
        if any(len(s) > 40 for s in terms):
            raise ValueError("关键词过长")
        return terms


class Preferences(RadarSettings):
    source_ids: list[str] = Field(default_factory=list, max_length=10)
    enabled: StrictBool = False


def install(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS browser_subscriptions(user_id TEXT PRIMARY KEY,value TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS radar_settings(user_id TEXT PRIMARY KEY,value TEXT NOT NULL)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS radar_choices(
        user_id TEXT,work_id TEXT,value TEXT NOT NULL,PRIMARY KEY(user_id,work_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS radar_profiles(
        user_id TEXT, platform TEXT, url TEXT, observed TEXT, value TEXT NOT NULL, PRIMARY KEY(user_id,platform,url))""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS radar_recent ON radar_profiles(user_id,observed)"
    )


def suggested_keywords(profile):
    """Use only short subject phrases in the confirmed public positioning."""
    if not profile:
        return []
    found = {}
    for field in ("columns", "business", "positioning"):
        text = unicodedata.normalize("NFKC", profile["fields"].get(field) or "")
        for part in re.split(r"[,、。;|!?\n]+", text):
            if re.search(
                r"@|://|www\.|联系方式|微信|电话|手机|客户名|保密|地址|身份证|\d{5}",
                part,
                re.I,
            ):
                continue
            for phrase in re.split(
                r"[/：:·]|以及|专注于?|聚焦|擅长|主要做|从事|提供|分享|讲解|介绍|服务于",
                part,
            ):
                word = re.sub(
                    r"^\s*(?:\d{1,2}[.、)]|[-#•]|我是|主营|业务|栏目|方向|定位)\s*",
                    "",
                    phrase,
                ).strip()
                word = re.sub(
                    r"(?:的)?(?:落地顾问|博主|顾问|专家|讲师|从业者|创业者|解决方案|实战案例|案例分享|科普|教程|干货)$",
                    "",
                    word,
                ).strip()
                word = re.sub(
                    r"(?<=[\u4e00-\u9fff])\s+(?=[a-zA-Z])|(?<=[a-zA-Z])\s+(?=[\u4e00-\u9fff])",
                    "",
                    word,
                )
                if (
                    not 2 <= len(word) <= 18
                    or not re.fullmatch(r"[\w +#.-]+", word)
                    or word.isdigit()
                ):
                    continue
                if word in {
                    "行业",
                    "客户",
                    "业务",
                    "产品",
                    "服务",
                    "内容",
                    "案例",
                    "知识",
                    "公司",
                    "企业",
                    "我的",
                    "日常",
                    "经验",
                    "干货",
                    "分享",
                    "帮助企业",
                } or re.search(r"^(帮助|面向|致力于|我|让|围绕|为.+提供|针对)", word):
                    continue
                found.setdefault(word.casefold(), word)
                if len(found) == 6:
                    return list(found.values())
    return list(found.values())


def settings(db, user):
    row = db.execute(
        "SELECT value FROM radar_settings WHERE user_id=?", (user,)
    ).fetchone()
    result = (
        RadarSettings.model_validate_json(row[0])
        if row
        else RadarSettings(keywords=suggested_keywords(current_profile(db, user)))
    )
    sub = db.execute(
        "SELECT value FROM browser_subscriptions WHERE user_id=?", (user,)
    ).fetchone()
    return Preferences(**result.model_dump(), **(json.loads(sub[0]) if sub else {}))


def accounts(db, user):
    result = {}
    for row in db.execute(
        "SELECT value FROM benchmark_sources WHERE user_id=? ORDER BY rowid DESC",
        (user,),
    ):
        v = json.loads(row[0])
        if v["kind"] != "account":
            continue
        for pf in ("douyin", "xiaohongshu"):
            url = canonical_account(pf, v.get("url", ""))
            if url:
                result[v["id"]] = dict(
                    source_id=v["id"],
                    source_version=v["version"],
                    title=v["title"],
                    platform=pf,
                    url=url,
                )
                break
    return result


def checked_time(raw):
    try:
        t = datetime.fromisoformat(raw)
        if t.tzinfo:
            return t.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def valid_work(w, pf, home):
    return bool(
        w.get("id")
        and canonical_account(pf, w.get("account_url")) == home
        and work_id(pf, w.get("url") or "") == w["id"]
    )


def remember_profile(db, user, job):
    inp = job["input"]
    result = job.get("result") or {}
    if inp.get("operation") != "account" or not result.get("login_verified"):
        return
    pf = inp["platform"]
    home = canonical_account(pf, result.get("url"))
    if not home or home != canonical_account(pf, inp.get("url")):
        return
    fields = (
        "id",
        "title",
        "url",
        "author",
        "published_at",
        "kind",
        "pinned",
        "metrics",
        "metric_display",
        "cover_url",
    )
    works = [
        {k: i.get(k) for k in fields}
        for i in result["items"]
        if valid_work(i, pf, home)
    ]
    if not works:
        return
    at = result["observed_at"]
    snapshot = dict(
        works=works,
        followers=result.get("author_followers"),
        observed_at=at,
        job_id=job["id"],
    )
    db.execute(
        """INSERT INTO radar_profiles VALUES(?,?,?,?,?) ON CONFLICT(user_id,platform,url)
        DO UPDATE SET observed=excluded.observed,value=excluded.value WHERE radar_profiles.observed<excluded.observed""",
        (user, pf, home, at, encoded(snapshot)),
    )


def search_sources(config):
    return [
        dict(
            source_id=hashlib.sha256(encoded([pf, k]).encode()).hexdigest()[:24],
            title=PLATFORMS[pf] + " · " + k,
            platform=pf,
            keyword=k,
            job_id=None,
        )
        for pf in dict.fromkeys(config.platforms)
        for k in config.keywords
    ]


def scheduled(manager, user, day, signature, now=None):
    """One discovery pass per Beijing day. Only recheck young potential authors."""
    user = str(user)
    now = now or datetime.now(timezone.utc)
    request = "scheduled-radar:" + day + ":" + signature
    with manager.store.transaction() as db:
        previous = db.execute(
            """SELECT j.status,j.value FROM topic_requests r JOIN topic_jobs j ON j.id=r.job_id AND j.user_id=r.user_id
                 WHERE r.user_id=? AND r.kind='refresh' AND r.request_id=?""",
            (user, request),
        ).fetchone()
        if previous:
            if previous["status"] != "completed":
                return
            last = db.execute(
                "SELECT value FROM topic_jobs WHERE user_id=? AND kind='refresh' ORDER BY rowid DESC LIMIT 1",
                (user,),
            ).fetchone()
            if last:
                latest = json.loads(last[0])
                if latest["status"] != "completed" or now - checked_time(
                    latest["updated_at"]
                ) < timedelta(hours=6):
                    return
            from .radar_ranking import compare

            cfg = settings(db, user)
            if not cfg.enabled:
                return
            watched = {
                s["url"]
                for sid, s in accounts(db, user).items()
                if sid in cfg.source_ids
            }
            active = {
                canonical_account(r[0], r[1])
                for r in db.execute(
                    """SELECT platform,json_extract(value,'$.account_url')
                FROM topic_works WHERE user_id=? AND json_extract(value,'$.discovery_keyword') IN (SELECT value FROM json_each(?))
                AND json_extract(value,'$.observed_at')>=?""",
                    (
                        user,
                        encoded(cfg.keywords),
                        (now - timedelta(hours=72)).isoformat(),
                    ),
                )
                if r[0] in cfg.platforms
            }
            targets = []
            for row in db.execute(
                """SELECT url,platform,value FROM radar_profiles WHERE user_id=? AND observed>=? ORDER BY observed DESC""",
                (user, (now - timedelta(hours=48)).isoformat()),
            ):
                snap = json.loads(row["value"])
                if row["url"] not in watched and row["url"] not in active:
                    continue
                if now - checked_time(snap["observed_at"]) < timedelta(hours=6):
                    continue
                for item in snap["works"]:
                    published = checked_time(item.get("published_at"))
                    if not published or now - published > timedelta(hours=72):
                        continue
                    if compare(item, snap, cfg, now)["bucket"] == "potential":
                        targets.append(
                            dict(
                                platform=row["platform"],
                                url=row["url"],
                                title=item.get("author") or "潜力作品",
                                source_id=hashlib.sha256(
                                    row["url"].encode()
                                ).hexdigest()[:24],
                                job_id=None,
                            )
                        )
                        break
                if len(targets) >= 10:
                    break
    if not previous:
        return start(manager, user, request)
    if targets:
        payload = dict(radar=True, recheck=True, authors=[s["url"] for s in targets])
        return manager._begin(
            user,
            "refresh",
            request + ":" + str(int(now.timestamp() // 21600)),
            payload,
            lambda: {"sources": targets, "expanded": True},
        )


def start(manager, user, request):
    user = str(user)
    with manager.store.transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        config = settings(db, user)
        saved = accounts(db, user)
        if config.keywords and all(i in saved for i in config.source_ids):
            db.execute(
                "INSERT OR IGNORE INTO radar_settings VALUES(?,?)",
                (user, encoded(config.model_dump(exclude={"source_ids", "enabled"}))),
            )
    watched = [saved[i] for i in config.source_ids if i in saved]
    if len(watched) != len(config.source_ids):
        raise manager.error(
            409,
            "source_changed",
            "关注名单中的资料已失效，请在管理对标账号中重新选择。",
        )
    sources = [dict(v, job_id=None) for v in watched] + search_sources(config)
    if not sources:
        raise manager.error(400, "radar_empty", "请先选择对标账号或填写行业关键词。")
    signature = dict(
        radar=True,
        source_ids=config.source_ids,
        source_versions=[[s["source_id"], s["source_version"]] for s in watched],
        platforms=config.platforms,
        keywords=config.keywords,
        min_likes=config.min_likes,
    )
    return manager._begin(
        user,
        "refresh",
        request,
        signature,
        lambda: {"sources": sources, "expanded": False},
    )


def expand(manager, value):
    """Only inspect authors of recent candidates, with a per-refresh cap."""
    seen = {s.get("url") for s in value["sources"]}
    targets = {}
    now = datetime.now(timezone.utc)
    for s in value["sources"]:
        if (
            not s.get("keyword")
            or not s.get("job_id")
            or s["status"] not in ("succeeded", "partial")
        ):
            continue
        result = (
            manager.app.state.browser_service.get(value["user_id"], s["job_id"]).get(
                "result"
            )
            or {}
        )
        if not result.get("login_verified"):
            continue
        for w in result.get("items", []):
            home = canonical_account(s["platform"], w.get("account_url"))
            if not home or home in seen or not valid_work(w, s["platform"], home):
                continue
            likes = w.get("metrics", {}).get("likes")
            pub = checked_time(w.get("published_at"))
            if (
                likes is None
                or likes < value["input"]["min_likes"]
                or not pub
                or not now - timedelta(days=7) <= pub <= now
            ):
                continue
            if home not in targets or targets[home][0] < likes:
                targets[home] = (
                    likes,
                    dict(
                        source_id="verify-"
                        + hashlib.sha256(home.encode()).hexdigest()[:24],
                        platform=s["platform"],
                        url=home,
                        title=w.get("author") or "核对公开主页",
                        job_id=None,
                        discovered=True,
                    ),
                )
    choices = sorted(targets.values(), key=lambda v: v[0], reverse=True)
    taken = sum(1 for s in value["sources"] if s.get("discovered"))
    value["candidate_authors"] = max(
        value.get("candidate_authors", 0), taken + len(choices)
    )
    value["sources"].extend(s for _, s in choices[: max(0, 10 - taken)])
    value["expanded"] = True


def tick(manager, value):
    owner = value["user_id"]
    browser = manager.app.state.browser_service
    blocked = set()
    with manager.lock:
        current = manager.get(owner, value["id"])
        if (
            current["status"] not in ("running", "queued", "retry_wait", "waiting_user")
            or current["attempt"] != value["attempt"]
        ):
            return
        if current["status"] == "waiting_user":
            waiting = [s for s in value["sources"] if s.get("status") == "waiting_user"]
            if all(
                browser.get(owner, s["job_id"])["status"] == "waiting_user"
                for s in waiting
            ):
                return
            if not value["input"].get("recheck"):
                value["expanded"] = False
        for source in value["sources"]:
            if source.get("status") == "succeeded":
                continue
            pf = source["platform"]
            if pf in blocked:
                source.update(status="deferred", message="等待这个平台恢复登录后继续。")
                continue
            if not source.get("job_id"):
                body = BrowserRead(
                    request_id=f"radar:{value['id']}:{source['source_id']}:{value['attempt']}",
                    platform=pf,
                    operation="search" if source.get("keyword") else "account",
                    keyword=source.get("keyword", ""),
                    url=source.get("url", ""),
                    limit=30,
                    background=True,
                )
                try:
                    job = browser.start(owner, body, radar=True)
                except Exception as exc:
                    if getattr(exc, "code", "") not in {
                        "account_required",
                        "platform_login_required",
                        "account_not_found",
                    }:
                        raise
                    source.update(status="failed", message=exc.message)
                    blocked.add(pf)
                    continue
                source["job_id"] = job["id"]
            job = browser.get(owner, source["job_id"])
            source.update(status=job["status"], message=job["message"])
            if job["status"] == "waiting_user":
                blocked.add(pf)
            if job["status"] in ("queued", "reading"):
                break
        else:
            if not value["expanded"]:
                expand(manager, value)
        done = sum(s.get("status") == "succeeded" for s in value["sources"])
        total = len(value["sources"])
        states = {s.get("status") for s in value["sources"]}
        if states & {None, "queued", "reading"}:
            value.update(
                status="running", message=f"正在核对作品与作者 · 已完成 {done}/{total}"
            )
        elif "waiting_user" in states:
            value.update(
                status="waiting_user",
                message="部分平台需要确认登录或验证。已读作品已保留。",
            )
        elif done == total:
            value.update(status="completed", message=f"已完成 {done} 项搜索与主页读取")
        else:
            value.update(
                status="partial",
                message=f"已完成 {done}/{total} 项，请查看未完成的来源。",
            )
        value.update(completed_accounts=done, total_accounts=total, stage="collect")
        with manager.store.transaction() as db:
            manager.save(db, value)
