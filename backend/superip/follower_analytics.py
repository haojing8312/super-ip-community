"""Account-level follower observations. Work-attributed follows live on work observations."""

from datetime import timedelta
import re

EXACT = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)")
APPROXIMATE = re.compile(
    r"(?:[0-9]+(?:\.[0-9]+)?\s*[万千亿wWkK]\+?|(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\+)"
)


def count(raw):
    if not isinstance(raw, str) or not EXACT.fullmatch(raw) or len(raw) > 21:
        return None
    value = int(raw.replace(",", ""))
    return value if value <= 9007199254740991 else None


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS creator_follower_samples(
        owner TEXT, platform TEXT, uid TEXT, run TEXT, observed TEXT NOT NULL,
        display TEXT NOT NULL, total INTEGER, PRIMARY KEY(owner,platform,uid,run))""")
    db.execute("""CREATE INDEX IF NOT EXISTS creator_follower_times
        ON creator_follower_samples(owner,platform,uid,observed)""")


def record(db, owner, platform, uid, run, observed, raw):
    if raw is None:
        return
    raw = raw.strip()
    exact = count(raw)
    if exact is None and not APPROXIMATE.fullmatch(raw):
        return
    db.execute(
        "INSERT OR IGNORE INTO creator_follower_samples VALUES(?,?,?,?,?,?,?)",
        (owner, platform, uid, run, observed, raw, exact),
    )


def trend(db, owner, platform, uid, now, days):
    today = now.date()
    baseline = today - timedelta(days=days)
    key = (owner, platform, uid)
    end = now.isoformat()
    latest = db.execute(
        """SELECT observed,display,total FROM creator_follower_samples
        WHERE owner=? AND platform=? AND uid=? AND observed<=? ORDER BY observed DESC,rowid DESC LIMIT 1""",
        (*key, end),
    ).fetchone()
    rows = db.execute(
        """SELECT observed,total FROM creator_follower_samples
        WHERE owner=? AND platform=? AND uid=? AND observed>=? AND observed<=? AND total IS NOT NULL
        ORDER BY observed,rowid""",
        (*key, baseline.isoformat(), end),
    )
    daily = {r["observed"][:10]: r for r in rows}
    first = daily.get(baseline.isoformat())
    last = daily.get(today.isoformat())
    points = []
    for i in range(1, days + 1):
        day = baseline + timedelta(days=i)
        prior, current = (
            daily.get((day - timedelta(days=1)).isoformat()),
            daily.get(day.isoformat()),
        )
        points.append(
            {
                "date": day.isoformat(),
                "delta": current["total"] - prior["total"]
                if current and prior
                else None,
            }
        )
    return {
        "latest": dict(latest) if latest else None,
        "baseline": dict(first) if first else None,
        "end": dict(last) if last else None,
        "net": last["total"] - first["total"] if last and first else None,
        "points": points,
        "timezone": "UTC",
    }
