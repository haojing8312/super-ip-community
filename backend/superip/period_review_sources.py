"""Reconcile publication receipts and bound-account work observations for period reports."""

import json
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256

from .account_analytics import WORK_IDS, publication_work_id
from .content_center import parse_time


def _identity(prefix, *parts):
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return prefix + ":" + sha256(raw.encode()).hexdigest()


def _bindings(db, owner):
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    bindings = []
    if {"native_browser_bindings", "publishing_browser_accounts"} <= tables:
        bindings.extend(
            db.execute(
                """SELECT b.platform,b.uid,a.id,json_extract(a.value,'$.nickname') FROM
            native_browser_bindings b JOIN publishing_browser_accounts a ON a.id=b.account_id
            AND a.user_id=b.user_id AND a.uid=b.uid AND a.platform=b.platform WHERE b.user_id=? ORDER BY a.id""",
                (owner,),
            )
        )
    if {"manual_browser_accounts", "creator_account_bindings"} <= tables:
        scope = (
            "b.platform=m.platform"
            if any(
                r[1] == "platform"
                for r in db.execute("PRAGMA table_info(creator_account_bindings)")
            )
            else "m.platform='douyin'"
        )
        bindings.extend(
            db.execute(
                f"""SELECT m.platform,b.uid,m.id,m.label FROM manual_browser_accounts m
            JOIN creator_account_bindings b ON b.owner=m.owner_id AND b.profile=m.profile_id AND {scope}
            WHERE m.owner_id=? ORDER BY m.id""",
                (owner,),
            )
        )
    aliases, accounts = {}, {}
    for platform, uid, account, label in bindings:
        if uid and account:
            primary = accounts.setdefault((platform, uid), (account, label or account))
            aliases[platform, account] = primary
    return (
        aliases,
        accounts,
        {r[1] for r in db.execute("PRAGMA table_info(creator_work_observations)")},
    )


def reconcile(db, owner, eligible, by_pub, begin, end, keys):
    aliases, accounts, observation_columns = _bindings(db, owner)
    works, records, redirects = {}, defaultdict(list), {}
    # Old receipts without a verified identity are kept separate, even if the titles match.
    groups = defaultdict(list)
    for pub in eligible:
        platform = "kuaishou" if pub["platform"] == "KWAI" else pub["platform"]
        account, label = aliases.get(
            (platform, pub.get("account_id")),
            (pub.get("account_id"), pub["account_name"]),
        )
        wid = (
            publication_work_id(pub, platform)
            if platform in WORK_IDS
            else pub.get("work_id")
        )
        if platform in WORK_IDS and not WORK_IDS[platform].fullmatch(str(wid or "")):
            wid = None
        key = (platform, account, wid) if account and wid else ("ledger", pub["id"])
        groups[key].append(
            dict(pub, platform=platform, account_id=account, account_name=label)
        )
    count = {
        "ledger_records": len(eligible),
        "unconfirmed_records": 0,
        "auto_works": 0,
        "matched_works": 0,
        "account_only": 0,
        "duplicate_receipts": 0,
        "unidentified_works": 0,
    }
    auto = {}
    for (platform, uid), (account, label) in accounts.items():
        if not observation_columns:
            break
        if "platform" not in observation_columns and platform != "douyin":
            continue
        platform_clause = "AND platform=?" if "platform" in observation_columns else ""
        params = (
            (owner, platform, uid, end.isoformat())
            if platform_clause
            else (owner, uid, end.isoformat())
        )
        rows = db.execute(
            f"""SELECT work,run,observed,value FROM creator_work_observations
            WHERE owner=? {platform_clause} AND uid=? AND observed<? ORDER BY work,observed,rowid""",
            params,
        )
        for row in rows:
            work = json.loads(row["value"])
            wid = row["work"]
            if (
                work.get("publication_time_verified")
                and work.get("published_at")
                and parse_time(work["published_at"]) >= end
            ):
                continue
            key = (platform, account, wid)
            entry = auto.setdefault(
                key,
                {
                    "id": _identity("work", owner, platform, uid, wid),
                    "content_id": None,
                    "platform": platform,
                    "account_id": account,
                    "account_name": label,
                    "work_id": wid,
                    "source": "account",
                    "first_observed_at": row["observed"],
                    "topic": "",
                    "direction": "",
                    "tags": [],
                },
            )
            entry.update(
                title=work.get("title") or "平台作品",
                published_at=work.get("published_at"),
                status=work.get("status"),
            )
            precise = {
                k: v
                for k, v in (work.get("metrics") or {}).items()
                if k in keys and type(v) is int and v >= 0
            }
            snap = {
                "id": _identity("observation", owner, platform, uid, wid, row["run"]),
                "observed_at": row["observed"],
                "source": "account",
                "metrics": precise,
            }
            # Keep only the end and opening candidates per field, independently of history size.
            slots = entry.setdefault("_slots", {})
            is_opening = (
                begin - timedelta(days=1) <= parse_time(row["observed"]) <= begin
            )
            for k in precise:
                slots[k, "end"] = snap
                if is_opening:
                    slots[k, "base"] = snap
    for key in dict.fromkeys([*groups, *auto]):
        ledger = groups.get(key, [])
        confirmed = [
            p
            for p in ledger
            if p.get("status") == "published"
            or any(
                any(type(v) is int for v in s["metrics"].values())
                for s in by_pub.get(p["id"], [])
            )
        ]
        observation = auto.get(key)
        if observation is None and not confirmed:
            count["unconfirmed_records"] += len(ledger)
            continue
        if observation:
            count["auto_works"] += 1
            count["matched_works" if ledger else "account_only"] += 1
        accepted = ledger if observation else confirmed
        if not observation:
            count["unconfirmed_records"] += len(ledger) - len(confirmed)
        count["duplicate_receipts"] += max(0, len(accepted) - 1)
        if key[0] == "ledger":
            count["unidentified_works"] += 1
        pub = dict((confirmed or accepted)[0]) if accepted else dict(observation)
        pub.pop("_slots", None)
        if observation:
            pub["work_id"] = observation["work_id"]
            pub["first_observed_at"] = observation["first_observed_at"]
            if len({p["content_id"] for p in accepted}) > 1:
                pub["content_id"] = None
            if not pub.get("title"):
                pub["title"] = observation["title"]
            slots = observation["_slots"]
            records[pub["id"]].extend({s["id"]: s for s in slots.values()}.values())
        for p in accepted:
            redirects[p["id"]] = pub["id"]
            records[pub["id"]].extend(by_pub.get(p["id"], []))
        works[pub["id"]] = pub
    return list(works.values()), records, redirects, count


def measurements(records, begin, keys):
    latest, base = {}, {}
    # At identical timestamps prefer a manually recorded precise field.
    ordered = sorted(
        records,
        key=lambda r: (parse_time(r["observed_at"]), r.get("source") != "account"),
    )
    for r in ordered:
        t = parse_time(r["observed_at"])
        for k in keys:
            if type(r["metrics"].get(k)) is int and r["metrics"][k] >= 0:
                latest[k] = r
                if begin - timedelta(days=1) <= t <= begin:
                    base[k] = r
    metrics, delta, reasons = {}, {}, {}
    for k in keys:
        last, first = latest.get(k), base.get(k)
        metrics[k] = last["metrics"][k] if last else None
        delta[k] = None
        if not last:
            reasons[k] = "无精确累计数据"
        elif not first:
            reasons[k] = "缺期初数据"
        elif parse_time(last["observed_at"]) <= begin:
            reasons[k] = "期内无新观测"
        elif metrics[k] < first["metrics"][k]:
            reasons[k] = "累计值回落"
        else:
            delta[k] = metrics[k] - first["metrics"][k]
    snapshot = next(
        (r for r in reversed(ordered) if any(r is s for s in latest.values())), None
    )
    baseline = next(
        (r for r in reversed(ordered) if any(r is s for s in base.values())), None
    )
    refs = {
        k: {
            "end": v["id"],
            "end_time": v["observed_at"],
            "start": base[k]["id"] if k in base else None,
            "start_time": base[k]["observed_at"] if k in base else None,
            "start_value": base[k]["metrics"][k] if k in base else None,
            "end_value": metrics[k],
        }
        for k, v in latest.items()
    }
    return snapshot, baseline, metrics, delta, reasons, refs
