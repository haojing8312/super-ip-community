"""Import a creator's timestamped cumulative video readings. No path or remote URL input."""
import csv
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from io import StringIO
import json
import re

from pydantic import Field
from .ip_profile import StrictInput
from .creator_list_reader import channel_work_id

COLUMNS = {"播放量": "播放", "点赞数": "点赞", "评论数": "评论", "收藏数": "收藏", "转发数": "分享"}
REQUIRED = {"视频号ID", "作品ID", "标题", "观测时间"}
BEIJING = timezone(timedelta(hours=8))


class ChannelCSV(StrictInput):
    text: str = Field(min_length=1, max_length=2_000_000)


def _stamp(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value):
        raise ValueError
    return datetime.fromisoformat(value).replace(tzinfo=BEIJING).astimezone(timezone.utc)


def parse(text, uid, now):
    from .account_analytics import Observation, _normalize_work
    rows = csv.DictReader(StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    names = rows.fieldnames or []
    if not REQUIRED.issubset(names) or not COLUMNS.keys() & set(names) or len(set(names)) != len(names):
        raise ValueError("请按模板填写视频号ID、作品ID、标题、观测时间和至少一列累计指标。")
    records = {}
    for index, row in enumerate(rows, 2):
        if index > 5001:
            raise ValueError("一次最多导入 5000 行，请拆分文件。")
        if row.get("视频号ID") != uid:
            raise ValueError(f"第 {index} 行的视频号ID与所选账号不一致。")
        try:
            if None in row or None in row.values() or not row["标题"].strip():
                raise ValueError
            observed = _stamp(row["观测时间"])
            published = _stamp(row["发布时间"]) if row.get("发布时间") else None
            if observed > now or (published and published > observed):
                raise ValueError
            values = {key:row[name] for name,key in COLUMNS.items() if row.get(name) not in (None,"","-","—")}
            if not values or not all(re.fullmatch(r"[0-9]{1,16}", v) for v in values.values()):
                raise ValueError
            obs = Observation(id=channel_work_id(row["作品ID"]), title=row["标题"], time=published.isoformat() if published else None,
                              publication_time_verified=bool(published), metrics=values)
        except (ValueError, OverflowError):
            raise ValueError(f"第 {index} 行的作品编号、标题、北京时间或累计数据有误。") from None
        key = obs.id, observed.isoformat()
        if key in records:
            raise ValueError(f"第 {index} 行重复，请核对作品编号和观测时间。")
        records[key] = dict(_normalize_work("wxSph", obs), source="channel_csv")
    if not records:
        raise ValueError("文件没有作品记录。")
    return records


def import_channel(service, owner, profile, text):
    pid = profile["id"]
    with service.lock, service.store.transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        # Require an existing binding. Importing a file must never certify a new identity.
        bound = db.execute("""SELECT uid FROM native_browser_bindings
          WHERE user_id=? AND profile_id=? AND platform='wxSph' UNION
          SELECT uid FROM creator_account_bindings WHERE owner=? AND profile=? AND platform='wxSph'""",
          (owner,pid,owner,pid)).fetchall()
        if profile["platform"] != "wxSph" or len(bound) != 1:
            raise ValueError("请先在官方窗口核对视频号账号。")
        uid = bound[0][0]
        try:
            records = parse(text, uid, datetime.now(timezone.utc))
        except csv.Error:
            raise ValueError("无法读取 CSV，请检查列名和文件内容。") from None
        added = 0
        for (wid, stamp), work in records.items():
            key = owner, uid, wid, stamp
            existing = db.execute("""SELECT value FROM creator_work_observations
                WHERE owner=? AND platform='wxSph' AND uid=? AND work=? AND observed=?""",key).fetchall()
            if existing:
                if any(json.loads(r[0]) != work for r in existing):
                    raise ValueError("同一作品在该观测时间已有不同记录，已取消本次导入。")
                continue
            run = "channel-csv:" + sha256(json.dumps(key).encode()).hexdigest()
            db.execute("""INSERT INTO creator_work_observations(owner,platform,uid,work,run,observed,value)
                VALUES(?,'wxSph',?,?,?,?,?)""",(owner,uid,wid,run,stamp,json.dumps(work,ensure_ascii=False)))
            added += 1
        db.execute("""INSERT OR IGNORE INTO creator_account_bindings(owner,profile,uid,platform)
                    VALUES(?,?,?,'wxSph')""", (owner,pid,uid))
        return {"added":added,"unchanged":len(records)-added}
