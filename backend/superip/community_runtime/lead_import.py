"""Read only selected fields from the user's local Lead Workbench instance."""

import json
import re
from datetime import datetime, timezone
import httpx
from .lead_browser import link
from .lead_actions import stamp, clock


def fetch(path):
    buf = bytearray()
    with httpx.stream(
        "GET",
        "http://127.0.0.1:8800/api/" + path,
        trust_env=False,
        follow_redirects=False,
        timeout=5,
    ) as response:
        response.raise_for_status()
        for part in response.iter_bytes():
            buf.extend(part)
            if len(buf) > 4000000:
                raise ValueError()
    obj = json.loads(buf)
    if obj["ok"] is not True:
        raise ValueError()
    return obj["data"]


def clean(value, size=1600):
    return value.strip()[:size] if isinstance(value, str) else ""


def customer(key):
    m = re.fullmatch(r"uid:([A-Za-z0-9_-]{1,58})#[0-9a-f]{16}", clean(key))
    return link("https://www.xiaohongshu.com/user/profile/" + m[1], "user", "xhs") if m else ""


def normalize(kind, item):
    title = clean(item.get("name"), 90)
    if kind in ("人设", "话术"):
        text = clean(
            item.get("text")
            if kind == "话术"
            else " ".join(clean(item.get(k)) for k in ("identity", "goal", "style", "prompt"))
        )
        if title and text:
            return ("persona" if kind == "人设" else "template"), dict(
                id=stamp("xhs", kind, title, text), title=title, text=text
            )
        return
    profile = customer(item.get("identity_key"))
    if kind == "排除名单":
        if profile:
            from .leads import digest

            return "exclude", dict(
                id=digest("xhs", profile),
                platform="xhs",
                name="原项目 · " + profile[-6:],
                reason=clean(item.get("reason")),
            )
        return
    work = link(
        "https://www.xiaohongshu.com/explore/" + clean(item.get("note_id")),
        platform="xhs",
    )
    text = clean(item.get("comment_text"), 650)
    if not work or not text or not item.get("identity_key"):
        return
    score = item.get("intention")
    if type(score) is not int or not 0 <= score <= 3:
        return
    at = clock()
    if type(item.get("first_captured_at")) is int and 0 < item["first_captured_at"] < 4102444800000:
        at = datetime.fromtimestamp(item["first_captured_at"] / 1000, timezone.utc).isoformat()
    history = []
    if item.get("touch_total"):
        history.append(dict(at=at, action="原项目曾有互动", text="仅供核对，未导入消息正文"))
    return "lead", dict(
        id=stamp("workbench", item["identity_key"], work),
        platform="xhs",
        nickname=clean(item.get("nickname"), 80) or "匿名",
        account="获客工作台导入",
        profile=profile,
        binding="",
        region="",
        stamp="",
        keyword="",
        source="行业对标",
        work=work,
        title=clean(item.get("note_title"), 160),
        text=text,
        comment_id=clean(item.get("comment_id"), 96),
        intent=["无关", "低意向", "中意向", "高意向"][score],
        original_score=score,
        reason=clean(item.get("intention_reason"), 260) or "原项目判定",
        method="历史导入",
        stage="待跟进",
        history=history,
        created_at=at,
        run="",
    )


def transfer(desk, user, a):
    path = {
        "线索": f"leads?limit=100&offset={a.offset}",
        "人设": "personas",
        "话术": "dm-templates",
        "排除名单": "leads/exclusions",
    }.get(a.title)
    if not path:
        raise ValueError("未知导入类型。")
    try:
        raw = fetch(path)
        rows = raw["items"] if a.title == "线索" else raw
        if (
            not isinstance(rows, list)
            or len(rows) > (100 if a.title == "线索" else 5000)
            or (a.title == "线索" and type(raw.get("total")) is not int)
        ):
            raise ValueError()
        batch = [v for i in rows if isinstance(i, dict) and (v := normalize(a.title, i))]
    except Exception:
        raise ValueError("无法读取本机获客工作台，请核对 8800 端口和资料格式。") from None
    token = stamp(user, a.title, a.offset, rows)
    with desk.lock:
        existing = {
            (row["kind"], row["id"])
            for row in desk.db.all(
                "SELECT kind,id FROM lead_records WHERE owner=? AND kind IN ('lead','persona','template','exclude')",
                (user,),
            )
        }
        new = {(k, v["id"]): v for k, v in batch if (k, v["id"]) not in existing}
        if not a.verified:
            return dict(
                token=token,
                message=f"本页 {len(rows)} 条，新增 {len(new)} 条，格式不符 {len(rows) - len(batch)} 条。重复项跳过。",
                sample=[v.get("nickname") or v.get("title") or v.get("name") for v in list(new.values())[:4]],
                more=a.title == "线索" and a.offset + len(rows) < raw.get("total", 0),
            )
        if a.id != token:
            raise ValueError("来源资料已变动，请重新预览。")
        # Commit a previewed page as one unit. Never replace a user's review.
        with desk.db.transaction() as db:
            db.executemany(
                "INSERT OR IGNORE INTO lead_records(owner,kind,id,value) VALUES(?,?,?,?)",
                [
                    (user, k, key, json.dumps(dict(v, updated_at=clock()), ensure_ascii=False))
                    for (k, key), v in new.items()
                ],
            )
        return {"message": f"新增 {len(new)} 条{a.title}，未启动任何任务。"}
