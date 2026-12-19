"""Read-only per-owner work catalogue and immutable viral handoff evidence."""

from collections import defaultdict
from datetime import datetime, timezone
import json
import re

from .lead_browser import link

_PREFIX = {
    "douyin": "https://www.douyin.com/video/",
    "xhs": "https://www.xiaohongshu.com/explore/",
}
_RECIPES = {"viral_edit", "viral_story", "viral_max"}


def _obj(value):
    return value if isinstance(value, dict) else {}


def _data(raw):
    try:
        return _obj(json.loads(raw))
    except (TypeError, ValueError):
        return {}


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _identifier(value):
    return str(value) if type(value) is int else _text(value)


def _stamp(value):
    try:
        dt = datetime.fromisoformat(value)
        if dt.utcoffset() is not None and dt <= datetime.now(timezone.utc):
            return dt.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        pass
    return ""


def _origin(job):
    replica = _obj(job.get("replica"))
    recipe = _obj(replica.get("draft")).get("recipe")
    batch = _text(replica.get("selected_batch_id"))
    rev = job.get("replica_revision", 1)
    if (
        job.get("status") == "succeeded"
        and replica.get("scenario") == "viral"
        and batch
        and _text(recipe) in _RECIPES
        and type(rev) is int
        and rev > 0
    ):
        return dict(
            project=_text(job.get("business_number")) or _text(job.get("title")),
            recipe=recipe,
            revision=rev,
            batch=batch,
        )
    return {}


def remember_handoff(store, user, source, media_id):
    """Bind the same immutable selection to the import even after a retry. Never copy source assets."""
    origin = _origin(source)
    if not origin:
        return
    request_id = f"reference-materials:{source['id']}:{source['version']}"
    with store.transaction() as db:
        # The media API omits private keys. Only an importer-produced successful result qualifies.
        db.execute(
            """UPDATE media_jobs SET value=json_set(value, '$._viral_origin', json(?))
                      WHERE user_id=? AND id=? AND request_id=? AND status='succeeded'
                      AND json_extract(value,'$.origin')='reference_adaptation'
                      AND json_type(value,'$._viral_origin') IS NULL""",
            (json.dumps(origin, ensure_ascii=False), user, media_id, request_id),
        )


def _lineage(db, tables, user):
    # Avoid material payloads, private file paths and a query for every publication.
    parents, origins, legacy = {}, {}, {}
    if "remix_jobs" in tables:
        for row in db.execute(
            """SELECT id,value FROM remix_jobs WHERE user_id=? AND json_valid(value)
                                 AND json_extract(value,'$.replica.scenario')='viral'""",
            (user,),
        ):
            job = _data(row["value"])
            if job.get("id") == row["id"] and type(job.get("version")) is int:
                legacy[f"reference-materials:{row['id']}:{job['version']}"] = _origin(
                    job
                )
    edits = {}
    if "ai_edit_projects" in tables:
        edits = {
            r["id"]: _text(r["parent"])
            for r in db.execute(
                """SELECT id,json_extract(value,'$.source_media_job_id') AS parent
               FROM ai_edit_projects WHERE user_id=? AND json_valid(value)""",
                (user,),
            )
        }
    if "media_jobs" in tables:
        for row in db.execute(
            """SELECT id,request_id,
                json_extract(value,'$.origin') AS origin,
                json_extract(value,'$._viral_origin') AS frozen,
                json_extract(value,'$.parent_job_id') AS parent,
                json_extract(value,'$.output_metadata.base_media_job_id') AS base,
                json_extract(value,'$.output_metadata.ai_edit_project_id') AS edit
                FROM media_jobs WHERE user_id=? AND status='succeeded' AND json_valid(value)""",
            (user,),
        ):
            mid = row["id"]
            if row["origin"] == "reference_adaptation":
                if not re.fullmatch(
                    r"reference-materials:[^:]+:[1-9][0-9]*", _text(row["request_id"])
                ):
                    continue
                frozen = (
                    _data(row["frozen"])
                    if row["frozen"] is not None
                    else legacy.get(row["request_id"], {})
                )
                rev = frozen.get("revision")
                if (
                    _text(frozen.get("recipe")) in _RECIPES
                    and type(rev) is int
                    and rev > 0
                    and _text(frozen.get("batch"))
                ):
                    origins[mid] = {
                        k: frozen[k] for k in ("recipe", "revision", "batch")
                    }
                    origins[mid]["project"] = _text(frozen.get("project"))
            else:
                parents[mid] = {
                    _text(row["parent"]),
                    _text(row["base"]),
                    edits.get(_text(row["edit"]), ""),
                } - {""}

    def resolve(media):
        seen = set()
        while media in parents and parents[media]:
            if len(parents[media]) > 1 or media in seen:
                return {"conflict": True}
            seen.add(media)
            media = next(iter(parents[media]))
        return origins.get(media, {})

    return resolve


def _accounts(db, tables, user):
    # UID is a lookup key only. Expose only local publish IDs / profile IDs to the lead UI.
    names, ids, owners = {}, {}, defaultdict(set)
    if "creator_account_details" in tables:
        for r in db.execute(
            "SELECT platform,uid,display_name FROM creator_account_details WHERE owner=?",
            (user,),
        ):
            names[r["platform"], r["uid"]] = _text(r["display_name"])
    if "native_browser_profiles" not in tables:
        return names, ids, owners
    profiles = {
        (r["platform"], r["id"]): r["initialized"]
        for r in db.execute(
            "SELECT platform,id,initialized FROM native_browser_profiles WHERE user_id=?",
            (user,),
        )
    }
    mapped = {}
    if "creator_account_bindings" in tables:
        mapped = {
            (r["platform"], r["profile"]): r["uid"]
            for r in db.execute(
                "SELECT platform,profile,uid FROM creator_account_bindings WHERE owner=?",
                (user,),
            )
        }
    if {"native_browser_bindings", "publishing_browser_accounts"} <= tables:
        for r in db.execute(
            """SELECT b.platform,b.profile_id,b.account_id,b.uid,
                 json_extract(a.value, '$.nickname') AS nickname
                 FROM native_browser_bindings b JOIN publishing_browser_accounts a ON
                 a.id=b.account_id AND a.user_id=b.user_id AND a.platform=b.platform AND a.uid=b.uid
                 WHERE b.user_id=? AND json_valid(a.value)""",
            (user,),
        ):
            site, pid, account, uid = (
                r["platform"],
                r["profile_id"],
                r["account_id"],
                r["uid"],
            )
            if (
                (site, pid) not in profiles
                or mapped.get((site, pid), uid) != uid
                or not uid
            ):
                continue
            ids[site, account] = (
                pid if profiles[site, pid] == 2 else "",
                uid,
                _text(r["nickname"]),
            )
            owners[site, uid].add(account)
    if "manual_browser_accounts" in tables:
        for r in db.execute(
            "SELECT platform,profile_id,id,label FROM manual_browser_accounts WHERE owner_id=?",
            (user,),
        ):
            site, pid, account = r["platform"], r["profile_id"], r["id"]
            if (site, pid) in profiles:
                uid = mapped.get((site, pid), "")
                ids[site, account] = (pid, uid, _text(r["label"]))
                if uid:
                    owners[site, uid].add(account)
    return names, ids, owners


def _publications(db, tables, user):
    # Content Center can be absent or have stale projections until it is opened.
    known = set()
    if {"publishing_targets", "publishing_batches"} <= tables:
        for r in db.execute(
            """SELECT t.id,t.status,t.value,b.value AS batch FROM publishing_targets t
                              JOIN publishing_batches b ON b.user_id=t.user_id AND b.id=t.batch_id
                              WHERE t.user_id=?""",
            (user,),
        ):
            known.add(r["id"])
            if r["status"] == "published":
                target, batch = _data(r["value"]), _data(r["batch"])
                yield target, batch.get("media_job_id"), batch.get("title")
    if "manual_publish_plans" in tables:
        for r in db.execute(
            "SELECT id,value FROM manual_publish_plans WHERE owner_id=?", (user,)
        ):
            plan = _data(r["value"])
            for item in plan.get("targets") or []:
                target = _obj(item)
                known.add("manual:" + r["id"] + ":" + _text(target.get("id")))
                if target.get("state") == "confirmed_by_user" and target.get(
                    "confirmed_at"
                ):
                    yield (
                        {**target, "work_url": target.get("work_link")},
                        plan.get("media_job_id"),
                        plan.get("title"),
                    )
    if "content_center_publications" in tables:
        for r in db.execute(
            "SELECT source_target_id,value FROM content_center_publications WHERE user_id=?",
            (user,),
        ):
            pub = _data(r["value"])
            if r["source_target_id"] not in known and pub.get("status") == "published":
                yield pub, pub.get("media_job_id"), ""


def _work(site, identifier):
    if site not in _PREFIX:
        return ""
    pattern = r"[0-9]{1,24}" if site == "douyin" else r"[a-zA-Z0-9_-]{1,96}"
    if re.fullmatch(pattern, identifier):
        return link(_PREFIX[site] + identifier, platform=site)
    return ""


def published_sources(store, user: str) -> list[dict]:
    """Current owner's verifiable local publication and creator records only."""
    fields = dict(
        account="",
        account_id="",
        binding="",
        title="",
        published_at="",
        observed_at="",
        views=None,
        project="",
        recipe="",
        revision=None,
        batch="",
        conflict=False,
    )
    grouped = defaultdict(list)
    now = datetime.now(timezone.utc).isoformat()
    with store.transaction() as db:
        tables = {
            r["name"]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        names, ids, owners = _accounts(db, tables, user)
        lineage = _lineage(db, tables, user)
        for pub, media, title in _publications(db, tables, user):
            platform = _text(pub.get("platform"))
            if platform not in _PREFIX:
                continue
            by_id = _work(platform, _identifier(pub.get("work_id")))
            by_url = link(_text(pub.get("work_url")), platform=platform)
            work = by_id or by_url
            if not work:
                continue
            account = _text(pub.get("account_id"))
            profile, uid, nickname = ids.get((platform, account), ("", "", ""))
            entry = dict(
                fields,
                platform=platform,
                work=work,
                account_id=account,
                binding=profile,
                account=_text(pub.get("account_name")) or nickname,
                title=_text(pub.get("title")) or _text(title),
                published_at=_stamp(pub.get("published_at")),
            )
            entry.update(lineage(_text(media)))
            if by_id and by_url and by_id != by_url:
                entry["conflict"] = True
            grouped[platform, work].append((uid, entry))
        if "creator_work_observations" in tables:
            for r in db.execute(
                """WITH ranked AS (
                     SELECT platform,uid,work,observed,value,ROW_NUMBER() OVER (
                        PARTITION BY platform,uid,work ORDER BY observed DESC,rowid DESC
                     ) AS seq FROM creator_work_observations
                     WHERE owner=? AND platform IN ('douyin','xhs') AND observed<=?)
                     SELECT * FROM ranked WHERE seq=1""",
                (user, now),
            ):
                platform, uid = r["platform"], r["uid"]
                value = _data(r["value"])
                work = _work(platform, _text(r["work"]))
                when = _stamp(r["observed"])
                if (
                    not uid
                    or not work
                    or not value
                    or not when
                    or value.get("work_id") != r["work"]
                ):
                    continue
                key = (platform, work)
                candidates = owners[platform, uid]
                matched = {
                    row["account_id"]
                    for other, row in grouped[key]
                    if uid == other and row["account_id"]
                }
                possible = matched or candidates
                account = next(iter(possible)) if len(possible) == 1 else ""
                profile, _, nickname = ids.get((platform, account), ("", "", ""))
                views = _obj(value.get("metrics")).get("play_count")
                entry = dict(
                    fields,
                    platform=platform,
                    work=work,
                    account_id=account,
                    binding=profile,
                    account=names.get((platform, uid)) or nickname,
                    title=_text(value.get("title")),
                    observed_at=when,
                    views=views if type(views) is int and views >= 0 else None,
                    published_at=_stamp(value.get("published_at"))
                    if value.get("publication_time_verified") is True
                    else "",
                )
                grouped[key].append((uid, entry))
    results = []
    for records in grouped.values():
        conflict = len({uid for uid, _ in records if uid}) > 1
        records.sort(key=lambda pair: pair[1]["observed_at"], reverse=True)
        result = records[0][1]
        for _, item in records[1:]:
            for field in (
                "account_id",
                "binding",
                "project",
                "batch",
                "revision",
                "recipe",
            ):
                if result[field] and item[field] and result[field] != item[field]:
                    conflict = True
            for field in (
                "account_id",
                "binding",
                "project",
                "batch",
                "revision",
                "recipe",
                "title",
                "account",
                "published_at",
            ):
                if not result[field]:
                    result[field] = item[field]
            conflict |= item["conflict"]
        if conflict or result["conflict"]:
            result = dict(
                fields, platform=result["platform"], work=result["work"], conflict=True
            )
        results.append(result)
    return results
