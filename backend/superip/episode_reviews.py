"""Same-age evidence and follow-up experiments on a member's verified platform works."""

from datetime import timedelta
from hashlib import sha256
from fractions import Fraction
import json
from statistics import median
from typing import Literal
from uuid import uuid4

from pydantic import Field, field_validator
from .content_center import ContentCenterError, parse_time, iso
from .ip_profile import StrictInput, encoded


Metric = Literal[
    "save_rate",
    "follow_rate",
    "follower_count",
    "play_count",
    "collect_count",
    "like_count",
    "share_count",
    "comment_count",
]
from .manual_publishing_models import Platform, NAMES
HOURS = (24, 72, 168)


class SeriesEdit(StrictInput):
    series: str = Field(max_length=100)
    expected_version: int = Field(ge=0)
    published_at: str | None = Field(default=None, max_length=100)
    content_id: str | None = Field(default=None, max_length=128)
    production_method: Literal["真人录制", "数字人制作", "未知"] | None = None


class BatchSeries(StrictInput):
    series: str = Field(min_length=1, max_length=100)
    versions: dict[str, int] = Field(min_length=1, max_length=50)


class Freeze(StrictInput):
    hours: Literal[24, 72, 168]
    metric: Metric = "save_rate"
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


class Adopt(StrictInput):
    title: str = Field(min_length=1, max_length=300)
    change: str = Field(min_length=1, max_length=2000)
    keep: str = Field(min_length=1, max_length=2000)
    improvement: float = Field(gt=0, le=1_000_000_000, allow_inf_nan=False)

    @field_validator("title", "change", "keep")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("blank")
        return value.strip()


class Followup(StrictInput):
    production_method: Literal["真人录制", "数字人制作", "未知"] = "未知"
    work_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=0)


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS episode_series (
        owner TEXT,platform TEXT,uid TEXT,work TEXT,series TEXT,published TEXT,version INTEGER,
        PRIMARY KEY(owner,platform,uid,work))""")
    db.execute("""CREATE TABLE IF NOT EXISTS episode_reports (
        id TEXT PRIMARY KEY,owner TEXT,platform TEXT,uid TEXT,work TEXT,value TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS episode_experiments (
        id TEXT PRIMARY KEY,owner TEXT,platform TEXT,uid TEXT,work TEXT,series TEXT,hours INTEGER,metric TEXT,
        report TEXT,creation TEXT,value TEXT,followup TEXT,version INTEGER,
        UNIQUE(owner,platform,uid,work,series,hours,metric))""")
    db.execute(
        """CREATE TABLE IF NOT EXISTS episode_methods(owner TEXT,platform TEXT,uid TEXT,work TEXT,method TEXT, PRIMARY KEY(owner,platform,uid,work))"""
    )
    db.execute("""CREATE TABLE IF NOT EXISTS episode_content_links (
        owner TEXT,platform TEXT,uid TEXT,work TEXT,content TEXT,PRIMARY KEY(owner,platform,uid,work))""")
    db.execute("""CREATE TABLE IF NOT EXISTS episode_verdicts (
        owner TEXT,experiment TEXT,value TEXT,PRIMARY KEY(owner,experiment))""")


def scope(db, owner, platform, profile):
    row = db.execute(
        "SELECT uid FROM creator_account_bindings WHERE owner=? AND platform=? AND profile=?",
        (owner, platform, profile),
    ).fetchone()
    if not row:
        raise ContentCenterError(
            409, "account_unobserved", "请先同步这个发布账号的作品"
        )
    return owner, platform, row["uid"]


def work_row(db, key, work):
    row = db.execute(
        """SELECT value FROM creator_work_observations
        WHERE owner=? AND platform=? AND uid=? AND work=? ORDER BY observed DESC,rowid DESC LIMIT 1""",
        (*key, work),
    ).fetchone()
    if not row:
        raise ContentCenterError(404, "work_missing", "当前账号中没有这条作品")
    return json.loads(row["value"])


def metadata(db, key, work):
    row = db.execute(
        "SELECT series,published,version FROM episode_series WHERE owner=? AND platform=? AND uid=? AND work=?",
        (*key, work),
    ).fetchone()
    return dict(row) if row else {"series": "", "published": None, "version": 0}


def production_method(db, key, work):
    row = db.execute(
        "SELECT method FROM episode_methods WHERE owner=? AND platform=? AND uid=? AND work=?",
        (*key, work),
    ).fetchone()
    return row["method"] if row else "未知"


def official_time(item):
    return (
        item.get("published_at")
        if item.get("publication_time_verified") is True
        else None
    )


def measure(metrics, metric):
    def exact(k):
        value = metrics.get(k)
        return value if type(value) is int and value >= 0 else None

    if metric in {"save_rate","follow_rate"}:
        plays = exact("play_count")
        numerator = exact("follower_count" if metric=="follow_rate" else "collect_count")
        return 1000 * numerator / plays if plays and numerator is not None else None
    return exact(metric)


def node(db, key, work, published, hours, metric, now):
    result = {
        "value": None,
        "cutoff": None,
        "observed": None,
        "observation_id": None,
        "metrics": None,
        "status": "缺少发布时间",
    }
    if not published:
        return result
    end = parse_time(published) + timedelta(hours=hours)
    result["cutoff"] = iso(end)
    if end > now:
        return {**result, "status": "尚未到期"}
    records = db.execute(
        """SELECT run,observed,value FROM creator_work_observations
        WHERE owner=? AND platform=? AND uid=? AND work=? AND observed BETWEEN ? AND ?
        ORDER BY observed DESC,rowid DESC""",
        (*key, work, iso(end - timedelta(hours=6)), iso(end)),
    )
    result["status"] = "窗口内没有观测"
    for row in records:
        values = json.loads(row["value"]).get("metrics") or {}
        number = measure(values, metric)
        if number is not None:
            return {
                **result,
                "status": "可比较",
                "observed": row["observed"],
                "observation_id": row["run"],
                "metrics": values,
                "value": number,
            }
        if result["observed"] is None:
            result.update(
                observed=row["observed"], observation_id=row["run"], metrics=values
            )
            result["status"] = (
                "播放或浏览为零，无法计算收藏率"
                if metric == "save_rate" and values.get("play_count") == 0
                else "播放或浏览为零，无法计算千次关注" if metric=="follow_rate" and values.get("play_count")==0
                else "缺少可用的精确指标"
            )
    return result


class EpisodeReviews:
    def __init__(self, center):
        self.center = center
        self.store = center.store

    def assign(self, owner, platform, profile, work, body, account_id=None):
        with self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            key = scope(db, owner, platform, profile)
            item = work_row(db, key, work)
            old = metadata(db, key, work)
            linked = db.execute(
                "SELECT content FROM episode_content_links WHERE owner=? AND platform=? AND uid=? AND work=?",
                (*key, work),
            ).fetchone()
            previous = linked["content"] if linked else None
            content = (
                (body.content_id or None)
                if "content_id" in body.model_fields_set
                else previous
            )
            if content:
                self.center._get(db, owner, content)
                from .account_analytics import _attach_local_content

                proven = {"work_id": work}
                _attach_local_content(db, owner, platform, account_id, [proven])
                if proven.get("content_id") and proven["content_id"] != content:
                    raise ContentCenterError(
                        409,
                        "publication_mismatch",
                        "作品已经匹配到其他发布档案，请核对原记录",
                    )
            published = (
                iso(parse_time(body.published_at))
                if body.published_at
                else old["published"]
            )
            if body.published_at and (
                official_time(item) or parse_time(published) > self.center.clock()
            ):
                raise ContentCenterError(
                    422, "publish_time", "请使用平台已经显示的实际发布时间"
                )
            series = body.series.strip()
            old_method = production_method(db, key, work)
            method = body.production_method or old_method
            if (old["series"], old["published"], previous, old_method) == (
                series,
                published,
                content,
                method,
            ):
                return old
            if old["version"] != body.expected_version:
                raise ContentCenterError(
                    409, "series_changed", "系列资料已更新，请刷新后再试"
                )
            if method != old_method:
                db.execute(
                    "INSERT OR REPLACE INTO episode_methods VALUES(?,?,?,?,?)",
                    (*key, work, method),
                )
            if content != previous:
                db.execute(
                    "DELETE FROM episode_content_links WHERE owner=? AND platform=? AND uid=? AND work=?",
                    (*key, work),
                )
                if content:
                    db.execute(
                        "INSERT INTO episode_content_links VALUES(?,?,?,?,?)",
                        (*key, work, content),
                    )
            db.execute(
                "INSERT OR REPLACE INTO episode_series VALUES(?,?,?,?,?,?,?)",
                (*key, work, series, published, old["version"] + 1),
            )
            return metadata(db, key, work)

    def group(self, owner, platform, profile, body):
        series = body.series.strip()
        if not series:
            raise ContentCenterError(422, "empty_series", "请填写系列名称")
        with self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            key = scope(db, owner, platform, profile)
            for work, expected in body.versions.items():
                work_row(db, key, work)
                old = metadata(db, key, work)
                if old["series"] == series:
                    continue
                if old["version"] != expected:
                    raise ContentCenterError(
                        409, "series_changed", "作品归类已变化，请刷新后重新选择"
                    )
                db.execute(
                    "INSERT OR REPLACE INTO episode_series VALUES(?,?,?,?,?,?,?)",
                    (*key, work, series, old["published"], expected + 1),
                )
        return {"count": len(body.versions)}

    def _report(self, db, key, work, hours, metric, account_id=None):
        item = work_row(db, key, work)
        tag = metadata(db, key, work)
        published = official_time(item) or tag["published"]
        now = self.center.clock()
        current = node(db, key, work, published, hours, metric, now)
        samples = []
        if tag["series"] and published:
            rows = db.execute(
                """SELECT s.work, s.published, (SELECT o.value FROM creator_work_observations o
                WHERE o.owner=s.owner AND o.platform=s.platform AND o.uid=s.uid AND o.work=s.work
                ORDER BY observed DESC,rowid DESC LIMIT 1) AS data FROM episode_series s
                WHERE s.owner=? AND s.platform=? AND s.uid=? AND s.series=? AND s.work<>?""",
                (*key, tag["series"], work),
            )
            earlier = []
            for row in rows:
                if not row["data"]:
                    continue
                value = json.loads(row["data"])
                start = official_time(value) or row["published"]
                if start and parse_time(start) < parse_time(published):
                    earlier.append(
                        (parse_time(start), row["work"], value["title"], start)
                    )
            for _, wid, title, start in sorted(earlier, reverse=True)[:10]:
                samples.append(
                    {
                        "work_id": wid,
                        "title": title,
                        "published_at": start,
                        **node(db, key, wid, start, hours, metric, now),
                    }
                )
        valid = [s["value"] for s in samples if s["value"] is not None]
        result = {
            "platform": key[1],
            "work_id": work,
            "title": item["title"],
            "published_at": published,
            "time_source": (
                "平台发布时间"
                if official_time(item)
                else "用户核对"
                if published
                else "待核对"
            ),
            "series": tag["series"],
            "version": tag["version"],
            "hours": hours,
            "metric": metric,
            "current": current,
            "samples": samples,
            "coverage": len(valid),
            "baseline": median(valid) if len(valid) >= 3 else None,
        }
        link = db.execute(
            "SELECT content FROM episode_content_links WHERE owner=? AND platform=? AND uid=? AND work=?",
            (*key, work),
        ).fetchone()
        from .account_analytics import _attach_local_content, publication_work_id

        _attach_local_content(db, key[0], key[1], account_id, [item])
        result["production_method"] = production_method(db, key, work)
        result["platform_displayed_at"] = item.get("published_at")
        result["work_followers_available"] = item.get("display",{}).get("follower_count") is not None or bool(db.execute(
            """SELECT 1 FROM creator_work_observations WHERE owner=? AND platform=? AND uid=? AND work=?
            AND observed<=? AND json_type(value,'$.metrics.follower_count')='integer' LIMIT 1""",
            (*key,work,iso(now))).fetchone())
        result["content_id"] = link["content"] if link else item.get("content_id")
        result["source"] = None
        if result["content_id"]:
            content = self.center._get(db, key[0], result["content_id"])
            creation = db.execute(
                "SELECT value FROM creations WHERE user_id=? AND id=?",
                (key[0], content.get("creation_id")),
            ).fetchone()
            task = json.loads(creation["value"]) if creation else {}
            refs = (task.get("context_snapshot") or {}).get("reports", [])
            pubs = [
                json.loads(r["value"])
                for r in db.execute(
                    "SELECT value FROM content_center_publications WHERE user_id=? AND content_id=?",
                    (key[0], content["id"]),
                )
            ]
            versions = {
                p.get("content_version_id")
                for p in pubs
                if p.get("account_id") == account_id
                and p.get("platform") == key[1]
                and publication_work_id(p, key[1]) == work
                and p.get("content_version_id")
            }
            result["source"] = {
                "title": content["title"],
                "content_version_id": next(iter(versions))
                if len(versions) == 1
                else None,
                "creation_id": task.get("id"),
                "current_approved_revision": task.get("approved_revision"),
                "benchmarks": [
                    {
                        "id": r.get("id"),
                        "title": r.get("title") or r.get("name") or "对标分析",
                        "profile_version": r.get("profile_version"),
                    }
                    for r in refs
                ],
            }
        result["fingerprint"] = sha256(encoded([1, *key, result]).encode()).hexdigest()
        return result

    def overview(self, owner, platform, profile, account_id, work=None):
        from .account_analytics import (
            _attach_local_content,
            publication_work_id,
            _image_url,
        )

        with self.store.transaction() as db:
            binding = db.execute(
                "SELECT uid FROM creator_account_bindings WHERE owner=? AND platform=? AND profile=?",
                (owner, platform, profile),
            ).fetchone()
            if not binding:
                return {"item": None, "channels": []}
            key = (owner, platform, binding["uid"])
            if not work:
                latest = db.execute(
                    """WITH ranked AS (SELECT work,value,row_number() OVER
                    (PARTITION BY work ORDER BY observed DESC,rowid DESC) AS n FROM creator_work_observations
                    WHERE owner=? AND platform=? AND uid=?) SELECT work FROM ranked WHERE n=1
                    ORDER BY json_extract(value,'$.published_at') DESC,work DESC LIMIT 1""",
                    key,
                ).fetchone()
                if not latest:
                    return {"item": None, "channels": []}
                work = latest["work"]
            item = work_row(db, key, work)
            item["cover_url"] = _image_url(platform, item.get("cover_url"))
            _attach_local_content(db, owner, platform, account_id, [item])
            link = db.execute(
                "SELECT content FROM episode_content_links WHERE owner=? AND platform=? AND uid=? AND work=?",
                (*key, work),
            ).fetchone()
            cid = link["content"] if link else item.get("content_id")
            candidates = {(platform, key[2], work): account_id}
            if cid:
                item["content_id"] = cid
                for r in db.execute(
                    "SELECT platform,uid,work FROM episode_content_links WHERE owner=? AND content=?",
                    (owner, cid),
                ):
                    candidates.setdefault((r["platform"], r["uid"], r["work"]), None)
                for r in db.execute(
                    "SELECT value FROM content_center_publications WHERE user_id=? AND content_id=?",
                    (owner, cid),
                ):
                    pub = json.loads(r["value"])
                    pf, aid = pub.get("platform"), pub.get("account_id")
                    if pf == "KWAI":
                        pf = "kuaishou"
                    if pf not in NAMES or not aid:
                        continue
                    wid = publication_work_id(pub, pf)
                    if not wid:
                        continue
                    bound = db.execute(
                        """SELECT b.uid FROM creator_account_bindings b WHERE owner=? AND platform=? AND profile IN
                        (SELECT profile_id FROM manual_browser_accounts WHERE owner_id=? AND platform=? AND id=?
                         UNION SELECT profile_id FROM native_browser_bindings WHERE user_id=? AND platform=? AND account_id=?)""",
                        (owner, pf, owner, pf, aid, owner, pf, aid),
                    ).fetchone()
                    if not bound:
                        continue
                    # The normal content resolver rejects ambiguous implicit links.
                    check = {"work_id": wid}
                    _attach_local_content(db, owner, pf, aid, [check])
                    if check.get("content_id") != cid:
                        continue
                    explicit = db.execute(
                        "SELECT content FROM episode_content_links WHERE owner=? AND platform=? AND uid=? AND work=?",
                        (owner, pf, bound["uid"], wid),
                    ).fetchone()
                    if explicit and explicit["content"] != cid:
                        continue
                    candidates[(pf, bound["uid"], wid)] = aid
            channels = []
            for (pf, uid, wid), aid in candidates.items():
                row = db.execute(
                    """SELECT value,observed FROM creator_work_observations WHERE owner=? AND platform=? AND uid=? AND work=?
                    ORDER BY observed DESC,rowid DESC LIMIT 1""",
                    (owner, pf, uid, wid),
                ).fetchone()
                if row:
                    value = json.loads(row["value"])
                    name = db.execute(
                        "SELECT display_name FROM creator_account_details WHERE owner=? AND platform=? AND uid=?",
                        (owner, pf, uid),
                    ).fetchone()
                    channels.append(
                        {
                            "platform": pf,
                            "work_id": wid,
                            "account_id": aid,
                            "account_name": name["display_name"] if name else None,
                            "published_at": official_time(value)
                            or metadata(db, (owner, pf, uid), wid)["published"],
                            "display": value.get("display", {}),
                            "observed_at": row["observed"],
                        }
                    )
            review = self._report(db, key, work, 72, "save_rate", account_id)
            hint = {
                "status": review["current"]["status"],
                "value": review["current"]["value"],
                "baseline": review["baseline"],
                "series": review["series"],
                "coverage": review["coverage"],
            }
            return {"item": item, "channels": channels, "review_hint": hint}

    def preview(self, owner, platform, profile, work, hours, metric, account_id=None):
        with self.store.transaction() as db:
            db.execute("BEGIN")
            key = scope(db, owner, platform, profile)
            reports = [
                self._report(db, key, work, h, metric, account_id) for h in HOURS
            ]
            selected = next(r for r in reports if r["hours"] == hours)
            nodes = [
                {
                    "hours": r["hours"],
                    "current": r["current"],
                    "baseline": r["baseline"],
                    "coverage": r["coverage"],
                }
                for r in reports
            ]
            from .account_analytics import _image_url

            cover = _image_url(platform, work_row(db, key, work).get("cover_url"))
            return {
                **selected,
                "cover_url": cover,
                "nodes": nodes,
                "creation_id": self._creation_for(db, key, selected),
            }

    def freeze(self, owner, platform, profile, work, body, account_id=None):
        with self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            key = scope(db, owner, platform, profile)
            # Replaying a saved observation returns its original evidence.
            saved = db.execute(
                "SELECT value FROM episode_reports WHERE id=? AND owner=? AND platform=? AND uid=? AND work=?",
                (body.fingerprint, *key, work),
            ).fetchone()
            if saved:
                frozen = json.loads(saved["value"])
                if (body.hours, body.metric) != (frozen["hours"], frozen["metric"]):
                    raise ContentCenterError(
                        409, "review_changed", "复盘节点或指标不一致"
                    )
                return frozen
            report = self._report(db, key, work, body.hours, body.metric, account_id)
            if report["fingerprint"] != body.fingerprint:
                raise ContentCenterError(
                    409, "review_changed", "作品或样本已变化，请重新查看后保存"
                )
            report.update(id=body.fingerprint, created_at=self.center._stamp())
            db.execute(
                "INSERT INTO episode_reports VALUES(?,?,?,?,?,?)",
                (report["id"], *key, work, encoded(report)),
            )
            return report

    @staticmethod
    def _creation_for(db, key, report):
        row = db.execute(
            """SELECT creation FROM episode_experiments WHERE owner=? AND platform=? AND uid=?
            AND work=? AND series=? AND hours=? AND metric=?""",
            (
                *key,
                report["work_id"],
                report["series"],
                report["hours"],
                report["metric"],
            ),
        ).fetchone()
        return row["creation"] if row else None

    def detail(self, owner, rid):
        with self.store.transaction() as db:
            row, report = self._saved(db, owner, rid)
            return {
                **report,
                "creation_id": self._creation_for(
                    db, (owner, row["platform"], row["uid"]), report
                ),
            }

    def reports(self, owner):
        with self.store.transaction() as db:
            result = []
            for row in db.execute(
                "SELECT id,value FROM episode_reports WHERE owner=? ORDER BY rowid DESC",
                (owner,),
            ):
                report = json.loads(row["value"])
                result.append(
                    {
                        k: report[k]
                        for k in (
                            "id",
                            "title",
                            "platform",
                            "series",
                            "hours",
                            "metric",
                            "created_at",
                        )
                    }
                )
            return result

    @staticmethod
    def _saved(db, owner, rid):
        row = db.execute(
            "SELECT * FROM episode_reports WHERE owner=? AND id=?", (owner, rid)
        ).fetchone()
        if not row:
            raise ContentCenterError(404, "not_found", "找不到这份作品复盘")
        return row, json.loads(row["value"])

    def saved(self, owner, rid):
        with self.store.transaction() as db:
            return self._saved(db, owner, rid)[1]

    def adopt(self, owner, rid, body):
        with self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row, report = self._saved(db, owner, rid)
            if report["baseline"] is None or report["current"]["value"] is None:
                raise ContentCenterError(
                    409,
                    "no_basis",
                    "本节点缺少可比数据，请选择其他节点或补充同系列样本",
                )
            exp_key = (
                owner,
                row["platform"],
                row["uid"],
                row["work"],
                report["series"],
                report["hours"],
                report["metric"],
            )
            existing = db.execute(
                """SELECT creation,report,value FROM episode_experiments WHERE
                owner=? AND platform=? AND uid=? AND work=? AND series=? AND hours=? AND metric=?""",
                exp_key,
            ).fetchone()
            if existing:
                if (
                    existing["report"] != rid
                    or json.loads(existing["value"]) != body.model_dump()
                ):
                    raise ContentCenterError(
                        409,
                        "experiment_exists",
                        "该作品与节点已有选题，可在续集验证中打开",
                    )
                return {"creation_id": existing["creation"]}
            experiment = str(uuid4())
            brief = f"{body.change}\n保持条件：{body.keep}\n在发布后 {report['hours']} 小时验证，指标相对原作至少增加 {body.improvement:g}。"
            source = {
                "review_id": rid,
                "experiment_id": experiment,
                "experiment": body.model_dump(),
                "report": report,
            }
            reference_ids = []
            for reference in (report.get("source") or {}).get("benchmarks", []):
                ref_id = reference.get("id")
                if (
                    ref_id
                    and ref_id not in reference_ids
                    and db.execute(
                        "SELECT 1 FROM benchmark_reports WHERE user_id=? AND id=?",
                        (owner, ref_id),
                    ).fetchone()
                ):
                    reference_ids.append(ref_id)
            creation = self.center.create_review_script(
                db,
                owner,
                rid,
                experiment,
                body.title,
                brief,
                source,
                [rid],
                report_ids=reference_ids[:5],
            )
            db.execute(
                "INSERT INTO episode_experiments VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    experiment,
                    *exp_key,
                    rid,
                    creation,
                    encoded(body.model_dump()),
                    None,
                    0,
                ),
            )
            return {"creation_id": creation}

    def experiments(self, owner, platform=None, profile=None):
        with self.store.transaction() as db:
            args = [owner]
            predicate = "e.owner=?"
            if platform and profile:
                b = db.execute(
                    "SELECT uid FROM creator_account_bindings WHERE owner=? AND platform=? AND profile=?",
                    (owner, platform, profile),
                ).fetchone()
                if not b:
                    return []
                predicate += " AND e.platform=? AND e.uid=?"
                args.extend((platform, b["uid"]))
            rows = db.execute(
                f"""SELECT e.*,r.value AS evidence FROM episode_experiments e
                JOIN episode_reports r ON e.report=r.id AND r.owner=e.owner WHERE {predicate} ORDER BY e.rowid DESC""",
                args,
            )
            result = []
            for row in rows:
                report = json.loads(row["evidence"])
                config = json.loads(row["value"])
                actual = None
                if row["followup"]:
                    key = (owner, row["platform"], row["uid"])
                    item = work_row(db, key, row["followup"])
                    start = (
                        official_time(item)
                        or metadata(db, key, row["followup"])["published"]
                    )
                    actual = {
                        "title": item["title"],
                        **node(
                            db,
                            key,
                            row["followup"],
                            start,
                            row["hours"],
                            row["metric"],
                            self.center.clock(),
                        ),
                    }
                final = db.execute(
                    "SELECT value FROM episode_verdicts WHERE owner=? AND experiment=?",
                    (owner, row["id"]),
                ).fetchone()
                result.append(
                    {
                        "id": row["id"],
                        "work_id": row["work"],
                        "platform": row["platform"],
                        "hours": row["hours"],
                        "series": row["series"],
                        "metric": row["metric"],
                        "report_id": row["report"],
                        "original_title": report["title"],
                        "base": report["current"]["value"],
                        "creation_id": row["creation"],
                        "experiment": config,
                        "version": row["version"],
                        "followup": row["followup"],
                        "actual": actual,
                        "verdict": json.loads(final["value"]) if final else None,
                    }
                )
            return result

    def confirm(self, owner, eid, version, observation_id):
        with self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            done = db.execute(
                "SELECT value FROM episode_verdicts WHERE owner=? AND experiment=?",
                (owner, eid),
            ).fetchone()
            if done:
                return json.loads(done["value"])
            row = db.execute(
                "SELECT * FROM episode_experiments WHERE owner=? AND id=?", (owner, eid)
            ).fetchone()
            if not row:
                raise ContentCenterError(404, "not_found", "找不到这个验证目标")
            if not row["followup"] or row["version"] != version:
                raise ContentCenterError(409, "unlinked", "请重新核对已关联的续集")
            key = (owner, row["platform"], row["uid"])
            work = work_row(db, key, row["followup"])
            published = (
                official_time(work) or metadata(db, key, row["followup"])["published"]
            )
            actual = node(
                db,
                key,
                row["followup"],
                published,
                row["hours"],
                row["metric"],
                self.center.clock(),
            )
            if actual["value"] is None:
                raise ContentCenterError(409, "no_evidence", actual["status"])
            if actual["observation_id"] != observation_id:
                raise ContentCenterError(
                    409, "evidence_changed", "续集观测已更新，请刷新并核对最新结果"
                )
            frozen = self._saved(db, owner, row["report"])[1]
            first = frozen["current"]
            base = first["value"]
            target = json.loads(row["value"])["improvement"]
            original = frozen.get("production_method", "未知")
            if row["metric"] in {"save_rate", "follow_rate"}:

                def rate(observation):
                    counts = observation["metrics"]
                    return Fraction(
                        1000 * counts["follower_count" if row["metric"]=="follow_rate" else "collect_count"], counts["play_count"]
                    )

                delta = rate(actual) - rate(first)
            else:
                delta = actual["value"] - base
            sequel = production_method(db, key, row["followup"])
            verdict = {
                "original_method": original,
                "sequel_method": sequel,
                "work_id": row["followup"],
                "actual": actual,
                "base": base,
                "delta": float(delta),
                "met": delta >= Fraction(str(target)),
                "confirmed_at": self.center._stamp(),
            }
            db.execute(
                "INSERT INTO episode_verdicts VALUES(?,?,?)",
                (owner, eid, encoded(verdict)),
            )
            return verdict

    def link_followup(self, owner, platform, profile, experiment, body):
        with self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            key = scope(db, owner, platform, profile)
            row = db.execute(
                "SELECT * FROM episode_experiments WHERE id=? AND owner=? AND platform=? AND uid=?",
                (experiment, *key),
            ).fetchone()
            if not row:
                raise ContentCenterError(
                    404, "wrong_account", "请选择原作所在的发布账号"
                )
            if row["followup"] == body.work_id and (
                body.production_method == "未知"
                or production_method(db, key, body.work_id) == body.production_method
            ):
                return {"linked": True}
            if db.execute(
                "SELECT 1 FROM episode_verdicts WHERE owner=? AND experiment=?",
                (owner, experiment),
            ).fetchone():
                raise ContentCenterError(409, "verified", "验证结果已保存")
            if row["version"] != body.expected_version:
                raise ContentCenterError(409, "conflict", "续集关联已变化，请刷新")
            work = work_row(db, key, body.work_id)
            creation = db.execute(
                "SELECT value FROM creations WHERE user_id=? AND id=?",
                (owner, row["creation"]),
            ).fetchone()
            started = (
                official_time(work) or metadata(db, key, body.work_id)["published"]
            )
            if (
                not started
                or body.work_id == row["work"]
                or not creation
                or parse_time(started)
                <= parse_time(json.loads(creation["value"])["created_at"])
            ):
                raise ContentCenterError(
                    422, "invalid_followup", "请选择采用建议后在同一账号实际发布的续集"
                )
            tag = metadata(db, key, body.work_id)
            if tag["series"] and tag["series"] != row["series"]:
                raise ContentCenterError(
                    409, "series_mismatch", "续集已归入其他系列，请先核对作品归类"
                )
            if not tag["series"] or (
                body.production_method != "未知"
                and production_method(db, key, body.work_id) != body.production_method
            ):
                db.execute(
                    "INSERT OR REPLACE INTO episode_series VALUES(?,?,?,?,?,?,?)",
                    (
                        *key,
                        body.work_id,
                        row["series"],
                        tag["published"],
                        tag["version"] + 1,
                    ),
                )
            if body.production_method != "未知":
                db.execute(
                    "INSERT OR REPLACE INTO episode_methods VALUES(?,?,?,?,?)",
                    (*key, body.work_id, body.production_method),
                )
            db.execute(
                "UPDATE episode_experiments SET followup=?,version=version+1 WHERE id=?",
                (body.work_id, experiment),
            )
            return {"linked": True}
