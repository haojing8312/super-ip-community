"""Authenticated topic-radar actions. No model call is made by a refresh."""

import json

from fastapi import Depends
from pydantic import Field, StrictBool

from .benchmark import SourceInput, create_source
from .browser_extract import canonical_account
from .browser_service import now
from .creator import RequestId
from .ip_profile import StrictInput, encoded
from . import radar_collection as collection
from .radar_ranking import dashboard


class Refresh(StrictInput):
    request_id: RequestId


class Watchlist(StrictInput):
    source_ids: list[str] = Field(max_length=10)


class Ignore(StrictInput):
    ignored: StrictBool


class Idea(StrictInput):
    fingerprint: str = Field(min_length=64, max_length=64)
    title: str = Field(min_length=1, max_length=180, pattern=r"\S")
    hook: str = Field(min_length=1, max_length=1000, pattern=r"\S")
    angle: str = Field(min_length=1, max_length=1000, pattern=r"\S")
    expected_version: int = Field(default=0, ge=0)


def save_config(db, owner, cfg, *, watch_only=False):
    sub = cfg.model_dump(include={"source_ids", "enabled"})
    rest = cfg.model_dump(exclude={"source_ids", "enabled"})
    for table, data in [("browser_subscriptions", sub), ("radar_settings", rest)]:
        if watch_only and table == "radar_settings":
            continue
        db.execute(
            f"INSERT INTO {table} VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value",
            (owner, encoded(data)),
        )


def choice(db, user, wid):
    row = db.execute(
        "SELECT value FROM radar_choices WHERE user_id=? AND work_id=?", (user, wid)
    ).fetchone()
    return json.loads(row[0]) if row else {}


def put_choice(db, user, wid, data):
    db.execute(
        "INSERT INTO radar_choices VALUES(?,?,?) ON CONFLICT(user_id,work_id) DO UPDATE SET value=excluded.value",
        (user, wid, encoded(data)),
    )


def register_radar(router, manager, authenticated):
    error = manager.error

    def member(auth=Depends(authenticated)):
        return str(auth["user"]["id"])

    def data(db, user):
        result = dashboard(db, user)
        if result["job"]:
            result["job"] = manager.public(result["job"])
        return result

    @router.get("/radar")
    def listing(user=Depends(member)):
        with manager.store.transaction() as db:
            return data(db, user)

    @router.put("/radar/watchlist")
    def watchlist(body: Watchlist, user=Depends(member)):
        return update_config(body, user)

    @router.put("/radar/settings")
    def update(body: collection.Preferences, user=Depends(member)):
        return update_config(body, user)

    def update_config(body, user):
        with manager.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            watch_only = isinstance(body, Watchlist)
            if watch_only:
                body = collection.settings(db, user).model_copy(
                    update={"source_ids": body.source_ids}
                )
                if not body.source_ids and not body.keywords:
                    body.enabled = False
            accounts = collection.accounts(db, user)
            if any(i not in accounts for i in body.source_ids):
                raise error(409, "invalid_source", "对标资料已变化，请重新选择账号。")
            if len({accounts[i]["url"] for i in body.source_ids}) != len(
                body.source_ids
            ):
                raise error(409, "duplicate_source", "同一账号只需选择一次。")
            if body.enabled and not (body.source_ids or body.keywords):
                raise error(400, "radar_empty", "请先选择账号或填写搜索关键词。")
            body.platforms = list(dict.fromkeys(body.platforms))
            save_config(db, user, body, watch_only=watch_only)
            return body.model_dump()

    @router.post("/radar/refresh")
    def refresh(body: Refresh, user=Depends(member)):
        return {"job": manager.public(collection.start(manager, user, body.request_id))}

    @router.post("/radar/{wid}/follow")
    def follow(wid: str, user=Depends(member)):
        with manager.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            raw = db.execute(
                "SELECT value FROM topic_works WHERE id=? AND user_id=?", (wid, user)
            ).fetchone()
            if not raw:
                raise error(404, "not_found", "未找到参考作品。")
            work = json.loads(raw[0])
            home = canonical_account(work["platform"], work.get("account_url"))
            if not home:
                raise error(
                    400, "no_author", "无法确认作者主页，请先在对标分析中核对链接。"
                )
            cfg = collection.settings(db, user)
            sources = collection.accounts(db, user)
            if any(sources.get(i, {}).get("url") == home for i in cfg.source_ids):
                return cfg.model_dump()
            if len(cfg.source_ids) >= 10:
                raise error(409, "watch_limit", "已关注 10 个账号，请先调整关注名单。")
            source = next(
                (v["source_id"] for v in sources.values() if v["url"] == home), None
            )
            if not source:
                source = create_source(
                    db,
                    user,
                    SourceInput(
                        kind="account",
                        url=home,
                        title=work.get("author") or "待确认的对标账号",
                    ),
                )["id"]
            cfg.source_ids.append(source)
            save_config(db, user, cfg, watch_only=True)
            return cfg.model_dump()

    @router.put("/radar/{wid}/ignore")
    def ignore(wid: str, body: Ignore, user=Depends(member)):
        manager.work(user, wid)
        with manager.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            state = choice(db, user, wid)
            put_choice(db, user, wid, {**state, "ignored": body.ignored})
            return {"ignored": body.ignored}

    @router.put("/radar/{wid}/idea")
    def save(wid: str, body: Idea, user=Depends(member)):
        with manager.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            state = choice(db, user, wid)
            previous = state.get("saved") or {}
            if previous.get("request") == body.model_dump():
                return previous
            if previous.get("version", 0) != body.expected_version:
                raise error(409, "idea_changed", "选题已在其他窗口更新，请刷新后查看。")
            result = dashboard(db, user)
            row = next((v for v in result["items"] if v["id"] == wid), None)
            if not row or row["fingerprint"] != body.fingerprint:
                raise error(
                    409,
                    "stale_evidence",
                    "原作数据或定位已更新，请重新查看依据再保存。",
                )
            source = next(
                (
                    s
                    for s in result["sources"]
                    if s["url"] == row["account_url"]
                    and s["source_id"] in result["config"]["source_ids"]
                ),
                {},
            )
            frozen = {
                k: v
                for k, v in row.items()
                if k not in {"cover_url", "saved", "ignored", "score"}
            }
            card = dict(
                id=wid,
                title=body.title.strip(),
                hook=body.hook.strip(),
                angle=body.angle.strip(),
                reason=row["idea"]["reason"],
                source_id=source.get("source_id"),
                source_version=source.get("source_version"),
                versions=result["versions"],
                evidence=frozen,
                request=body.model_dump(),
                version=body.expected_version + 1,
                saved_at=now(),
            )
            if previous.get("creation_id"):
                card["creation_id"] = previous["creation_id"]
            put_choice(db, user, wid, dict(saved=card, ignored=False))
            return card

    @router.post("/radar/{wid}/write")
    def write(wid: str, user=Depends(member)):
        # Serialize edits and the existing creation transaction. A retry after an
        # interrupted handoff resolves the same deterministic creation request.
        with manager.lock, manager.store.lock:
            with manager.store.transaction() as db:
                saved = choice(db, user, wid).get("saved")
                if not saved:
                    raise error(404, "not_found", "请先保存选题。")
                if saved.get("creation_id"):
                    return {"creation_id": saved["creation_id"]}
                current = next(
                    v for v in dashboard(db, user)["saved"] if v["id"] == wid
                )
                if current["stale"]:
                    raise error(
                        409,
                        "stale_evidence",
                        "IP、内容计划或对标资料已更新，请重新核对选题。",
                    )
            ref = saved["evidence"]
            evidence = {
                "标题": ref["title"],
                "原作": ref["url"],
                "作者": ref["author"],
                "平台": ref["platform"],
                "观测时间": ref["observed_at"],
                "公开指标": ref["metrics"],
                "历史点赞中位数": ref["median"],
                "作者粉丝": ref["followers"],
                "历史样本": ref["history"],
                "选择理由": saved["reason"],
            }
            creation = manager.app.state.creation_create(
                user,
                dict(
                    request_id=f"radar:{wid}:{saved['version']}",
                    format="script",
                    topic=saved["title"],
                    brief="开头参考："
                    + saved["hook"]
                    + "\n我的切入点："
                    + saved["angle"],
                    material_text="雷达里的公开参考资料，仅供分析，按本人事实原创。\n"
                    + encoded(evidence),
                ),
            )["creation"]
            with manager.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                state = choice(db, user, wid)
                state["saved"]["creation_id"] = creation["id"]
                put_choice(db, user, wid, state)
            return {"creation_id": creation["id"]}
