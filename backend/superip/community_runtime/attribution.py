"""Local acquisition evidence, per work. Never infer a sale from a model verdict."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from .lead_browser import SITES, link, site
from .attribution_sources import published_sources

LABELS = ("inquiries", "confirmed", "contacted", "booked", "deals")
WINDOWS = (0, 7, 30, 90)


class Cost(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platform: Literal["douyin", "xhs"]
    work: str = Field(min_length=1, max_length=2000)
    cost_minor: int | None = Field(ge=0, le=9999999999, strict=True)
    revision: int = Field(ge=0, strict=True)


def _person(row):
    # A display name or similar text is never proof of the same person.
    platform = site(row)
    profile = link(row.get("profile"), "user", platform)
    return platform, profile or ("record", row["id"])


def _metrics(rows):
    groups = {k: set() for k in LABELS}
    unidentified = set()
    for row in rows:
        person = _person(row)
        if isinstance(person[1], tuple):
            unidentified.add(person)
        stage = row.get("stage", "待跟进")
        outcome = row.get("outcome")
        if stage != "待跟进":
            groups["contacted"].add(person)
        if stage == "成交":
            groups["deals"].add(person)
        if outcome == "已预约":
            groups["booked"].add(person)
        if outcome in {"确认咨询", "已预约"} or stage == "成交":
            groups["confirmed"].add(person)
        if (
            row.get("intent") in ("高意向", "中意向")
            or stage != "待跟进"
            or outcome in {"确认咨询", "已预约"}
        ):
            groups["inquiries"].add(person)
    return dict(
        comments=len(rows),
        people=len({_person(row) for row in rows}),
        unidentified=len(unidentified),
        **{k: len(v) for k, v in groups.items()},
    )


def _within(row, cutoff, now):
    if cutoff is None:
        return True
    try:
        when = datetime.fromisoformat(row.get("created_at", ""))
        return cutoff <= when <= now
    except (TypeError, ValueError):
        return False


def _catalog(sources):
    grouped = defaultdict(list)
    for source in sources:
        platform = source["platform"]
        work = link(source["work"], platform=platform)
        if work and platform in SITES:
            grouped[(platform, work)].append(source)
    return grouped


def _source(rows):
    if not rows:
        return {}, False
    # Different publishers / distinct versions of the same URL require a human check.
    for key in ("account_id", "project", "batch", "revision"):
        if len({r.get(key) for r in rows if r.get(key) not in (None, "")}) > 1:
            return {}, True
    ordered = sorted(rows, key=lambda x: str(x.get("observed_at") or ""), reverse=True)
    selected = dict(ordered[0])
    for k in (
        "title",
        "project",
        "recipe",
        "revision",
        "batch",
        "account",
        "account_id",
        "binding",
        "published_at",
    ):
        if not selected.get(k):
            selected[k] = next((r[k] for r in ordered if r.get(k)), None)
    return selected, any(r.get("conflict") for r in rows)


def _cost_per(cost, count):
    if cost is None or not count:
        return None
    return int(
        (Decimal(cost) / Decimal(count)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )


def report(leads, sources, costs, *, platform="", days=0, now=None):
    """The date filter limits the lead cohort. Lifetime cost is never divided by period-only counts."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days) if days else None
    directory = _catalog(sources)
    stored = {(r["platform"], r["work"]): r for r in costs}
    groups = defaultdict(list)
    unknown, excluded = [], 0
    for row in leads:
        p = site(row)
        if (
            p not in SITES
            or (platform and platform != p)
            or row.get("source") != "本人作品"
        ):
            continue
        if not _within(row, cutoff, now):
            continue
        if row.get("excluded"):
            excluded += 1
            continue
        work = link(row.get("work"), platform=p)
        if not work:
            unknown.append(row)
        else:
            groups[(p, work)].append(row)
    works = []
    for p, work in sorted(set(directory) | set(groups)):
        if platform and p != platform:
            continue
        items = groups[(p, work)]
        if cutoff and not items:
            continue
        source, conflict = _source(directory.get((p, work)))
        if conflict:
            source = {}
        stats = _metrics(items)
        cost = stored.get((p, work), {})
        amount = cost.get("cost_minor")
        title = source.get("title") or next(
            (
                row["title"]
                for row in items
                if row.get("title") and row["title"] != "手工导入"
            ),
            "",
        )
        works.append(
            dict(
                platform=p,
                work=work,
                title=title
                or ("已关联的抖音作品" if p == "douyin" else "已关联的小红书笔记"),
                source="冲突待核对"
                if conflict
                else "发布记录"
                if source
                else "手工标记",
                account=source.get("account"),
                account_id=source.get("account_id"),
                binding=source.get("binding"),
                published_at=source.get("published_at"),
                views=source.get("views"),
                observed_at=source.get("observed_at"),
                project=source.get("project"),
                recipe=source.get("recipe"),
                revision=source.get("revision"),
                batch=source.get("batch"),
                lead_ids=[r["id"] for r in items],
                cost_minor=amount,
                cost_revision=cost.get("revision", 0),
                per_confirmed=None if cutoff else _cost_per(amount, stats["confirmed"]),
                per_deal=None if cutoff else _cost_per(amount, stats["deals"]),
                **stats,
            )
        )
    works.sort(
        key=lambda r: (
            r["deals"],
            r["booked"],
            r["confirmed"],
            r["inquiries"],
            r["comments"],
            r.get("published_at") or "",
        ),
        reverse=True,
    )
    attributed = [r for rows in groups.values() for r in rows]
    return dict(
        works=works,
        total=_metrics(attributed),
        unknown=[r["id"] for r in unknown],
        excluded=excluded,
        platform=platform,
        days=days,
        at=now.isoformat(),
    )


def register_attribution(app, authenticated, error, owner):
    from .leads import digest

    @app.get("/api/acquisition/attribution")
    def attribution(
        request: Request, platform: str = "", days: int = 0, auth=Depends(authenticated)
    ):
        user = owner(request, auth)
        desk = app.state.leads
        if (platform and platform not in SITES) or days not in WINDOWS:
            raise error(422, "attribution_filter", "请选择支持的平台和统计时间。")
        with desk.lock:
            records = desk.rows(user, "lead")
            excluded = {item["id"] for item in desk.rows(user, "exclude")}
            for row in records:
                row["excluded"] = (
                    digest(site(row), row.get("profile") or row["id"]) in excluded
                )
            costs = desk.rows(user, "work_cost")
        return report(
            records,
            published_sources(desk.db, user),
            costs,
            platform=platform,
            days=days,
        )

    @app.put("/api/acquisition/attribution/cost")
    def write_cost(body: Cost, request: Request, auth=Depends(authenticated)):
        user = owner(request, auth)
        desk = app.state.leads
        work = link(body.work, platform=body.platform)
        if not work or work != body.work:
            raise error(422, "invalid_work", "作品链接无效，请重新选择。")
        with desk.lock:
            known = any(
                r.get("source") == "本人作品"
                and site(r) == body.platform
                and link(r.get("work"), platform=body.platform) == work
                for r in desk.rows(user, "lead")
            )
            if not known and (body.platform, work) not in _catalog(
                published_sources(desk.db, user)
            ):
                raise error(404, "work_missing", "这条作品不在当前账号的获客记录中。")
            key = digest(body.platform, work)
            previous = desk.get(user, "work_cost", key, True)
            if (previous or {}).get("revision", 0) != body.revision:
                raise error(409, "cost_changed", "费用已在其他窗口更新，请刷新后核对。")
            desk.put(
                user,
                "work_cost",
                dict(
                    id=key,
                    platform=body.platform,
                    work=work,
                    cost_minor=body.cost_minor,
                    revision=body.revision + 1,
                ),
            )
        return {"revision": body.revision + 1, "cost_minor": body.cost_minor}
