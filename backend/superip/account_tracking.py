"""Plan owner-scoped creator reads on the active desktop host's heartbeat."""

from datetime import datetime, timedelta, timezone

NODES = (24, 72, 168)


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS creator_tracking_accounts(
        owner TEXT, profile TEXT, next_scan TEXT NOT NULL, retry_after TEXT NOT NULL,
        failures INTEGER NOT NULL DEFAULT 0, notice TEXT NOT NULL DEFAULT '',
        changed TEXT NOT NULL, enabled_at TEXT NOT NULL, active_run TEXT NOT NULL DEFAULT '', PRIMARY KEY(owner,profile))""")
    db.execute("""CREATE TABLE IF NOT EXISTS creator_tracking_nodes(
        owner TEXT,platform TEXT,uid TEXT,work TEXT,hours INTEGER,cutoff TEXT,observed TEXT,
        PRIMARY KEY(owner,platform,uid,work,hours))""")
    db.execute("""CREATE INDEX IF NOT EXISTS creator_tracking_pending ON
        creator_tracking_nodes(owner,platform,uid,cutoff) WHERE observed IS NULL""")


def remember(db, owner, profile, platform, uid, works, observed):
    now = datetime.fromisoformat(observed)
    works = list(works)
    tracking = db.execute(
        "SELECT enabled_at FROM creator_tracking_accounts WHERE owner=? AND profile=?",
        (owner, profile),
    ).fetchone()
    since = datetime.fromisoformat(tracking[0]) if tracking else now
    needs_time = [w["work_id"] for w in works if not w.get("publication_time_verified")]
    corrected = {}
    if (
        needs_time
        and db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='episode_series'"
        ).fetchone()
    ):
        marks = ",".join("?" for _ in needs_time)
        corrected = dict(
            db.execute(
                f"""SELECT work,published FROM episode_series WHERE owner=? AND
            platform=? AND uid=? AND published IS NOT NULL AND work IN ({marks})""",
                (owner, platform, uid, *needs_time),
            )
        )
    for work in works:
        start = (
            work.get("published_at")
            if work.get("publication_time_verified")
            else corrected.get(work["work_id"])
        )
        if not start:
            continue
        published = datetime.fromisoformat(start)
        if (
            not published.tzinfo
            or published > now
            or published + timedelta(days=14) < now
        ):
            continue
        exact = any(type(v) is int for v in work["metrics"].values())
        for hours in NODES:
            cutoff = published + timedelta(hours=hours)
            key = (owner, platform, uid, work["work_id"], hours)
            if (
                cutoff < since
                and cutoff < now
                and not db.execute(
                    "SELECT 1 FROM creator_tracking_nodes WHERE owner=? AND platform=? AND uid=? AND work=? AND hours=?",
                    key,
                ).fetchone()
            ):
                continue
            hit = (
                observed
                if exact and cutoff - timedelta(hours=6) <= now <= cutoff
                else None
            )
            if (
                hit is None
                and work["work_id"] in corrected
                and now >= cutoff - timedelta(hours=6)
            ):
                # Calibrating a publication time can make a previous real observation eligible.
                past = db.execute(
                    """SELECT observed FROM creator_work_observations AS o
                    WHERE owner=? AND platform=? AND uid=? AND work=? AND observed BETWEEN ? AND ?
                    AND EXISTS(SELECT 1 FROM json_each(o.value,'$.metrics') WHERE type='integer')
                    ORDER BY observed DESC LIMIT 1""",
                    (
                        *key[:4],
                        (cutoff - timedelta(hours=6)).isoformat(),
                        cutoff.isoformat(),
                    ),
                ).fetchone()
                hit = past[0] if past else None
            db.execute(
                """INSERT INTO creator_tracking_nodes VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(owner,platform,uid,work,hours) DO UPDATE SET
                observed=CASE WHEN creator_tracking_nodes.cutoff=excluded.cutoff
                    THEN COALESCE(excluded.observed,creator_tracking_nodes.observed) ELSE excluded.observed END,
                cutoff=excluded.cutoff""",
                (
                    owner,
                    platform,
                    uid,
                    work["work_id"],
                    hours,
                    cutoff.astimezone(timezone.utc).isoformat(),
                    hit,
                ),
            )


def accounts(db, owner, now):
    # A manually named profile has no verified platform identity until its first sync.
    # Historical analytics-only databases can be read before the publishing
    # services have opened and installed their account directory.
    registry = (
        "native_browser_profiles",
        "native_browser_bindings",
        "publishing_browser_accounts",
        "manual_browser_accounts",
    )
    count = db.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN (?,?,?,?)",
        registry,
    ).fetchone()[0]
    if count != len(registry):
        return []
    return db.execute(
        """SELECT p.id,p.platform,COALESCE(b.uid,c.uid) AS uid,
        COALESCE(d.display_name,m.label,json_extract(a.value,'$.nickname'),p.platform) AS label,s.next_scan,s.retry_after,s.notice,s.changed,
        (SELECT min(n.cutoff) FROM creator_tracking_nodes n WHERE n.owner=p.user_id AND
         n.platform=p.platform AND n.uid=COALESCE(b.uid,c.uid) AND n.observed IS NULL AND n.cutoff>=?) AS next_node
        FROM native_browser_profiles p
        LEFT JOIN native_browser_bindings b ON b.profile_id=p.id AND b.user_id=p.user_id AND b.platform=p.platform
        LEFT JOIN publishing_browser_accounts a ON a.id=b.account_id AND a.user_id=p.user_id AND a.platform=p.platform AND a.uid=b.uid
        LEFT JOIN manual_browser_accounts m ON m.profile_id=p.id AND m.owner_id=p.user_id AND m.platform=p.platform
        LEFT JOIN creator_account_bindings c ON c.profile=p.id AND c.owner=p.user_id AND c.platform=p.platform
        LEFT JOIN creator_account_details d ON d.owner=p.user_id AND d.platform=p.platform AND d.uid=COALESCE(b.uid,c.uid)
        LEFT JOIN creator_tracking_accounts s ON s.owner=p.user_id AND s.profile=p.id
        WHERE p.user_id=? AND p.platform IN ('douyin','xhs','wxSph','bilibili','kuaishou') AND
        ((a.id IS NOT NULL AND (p.initialized>=1 OR (c.uid=b.uid AND EXISTS (
            SELECT 1 FROM creator_sync_runs r WHERE r.owner=p.user_id AND r.platform=p.platform
            AND r.profile=p.id AND (r.n>0 OR r.state='complete')
        )))) OR (m.id IS NOT NULL AND c.uid IS NOT NULL))
        ORDER BY (b.uid IS NULL),p.rowid""",
        (now.isoformat(), owner),
    ).fetchall()


def primary_profiles(rows):
    chosen = {}
    for row in rows:
        chosen.setdefault((row["platform"], row["uid"]), row)
    return chosen


def due(db, owner, now):
    scheduled = []
    for row in primary_profiles(accounts(db, owner, now)).values():
        if row["retry_after"] and row["retry_after"] > now.isoformat():
            continue
        when = datetime.fromisoformat(row["next_scan"]) if row["next_scan"] else now
        if row["next_node"]:
            when = min(
                when, datetime.fromisoformat(row["next_node"]) - timedelta(hours=2)
            )
        if when <= now:
            scheduled.append((when, dict(row)))
    return [profile for _, profile in sorted(scheduled, key=lambda pair: pair[0])]


def result(db, task, now, problem=""):
    owner, pid = task["owner"], task["profile_id"]
    prior = db.execute(
        "SELECT failures,notice,changed FROM creator_tracking_accounts WHERE owner=? AND profile=?",
        (owner, pid),
    ).fetchone()
    failures = (prior["failures"] if prior else 0) + 1 if problem else 0
    wait = min(60, 10 * 2 ** min(failures - 1, 3)) if failures else 20
    stamp = now.isoformat()
    changed = prior["changed"] if prior and prior["notice"] == problem else stamp
    db.execute(
        """INSERT INTO creator_tracking_accounts(owner,profile,next_scan,retry_after,failures,notice,changed,enabled_at) VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(owner,profile) DO UPDATE SET next_scan=excluded.next_scan,retry_after=excluded.retry_after,
        active_run='',failures=excluded.failures,notice=excluded.notice,changed=excluded.changed""",
        (
            owner,
            pid,
            (now + timedelta(minutes=wait if problem else 240)).isoformat(),
            (now + timedelta(minutes=wait)).isoformat(),
            failures,
            problem,
            changed,
            stamp,
        ),
    )


def missed(db, owner, platform, uid, now):
    row = db.execute(
        """SELECT COUNT(*),MAX(cutoff) FROM creator_tracking_nodes
        WHERE owner=? AND platform=? AND uid=? AND observed IS NULL AND cutoff>=? AND cutoff<?""",
        (owner, platform, uid, (now - timedelta(days=7)).isoformat(), now.isoformat()),
    ).fetchone()
    return row[0], row[1]


def status(db, owner, account, now):
    count, last = missed(db, owner, account["platform"], account["uid"], now)
    return dict(
        enabled=True,
        notice=account["notice"] or "",
        changed=account["changed"],
        missed=count,
        last_missed=last,
        next_node=account["next_node"],
        retry_after=account["retry_after"],
    )
