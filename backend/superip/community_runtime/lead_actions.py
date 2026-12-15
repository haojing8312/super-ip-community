"""Confirmed batch plans. All writes go through the single LeadDesk worker."""

from __future__ import annotations
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

from . import lead_page
from .lead_browser import link, select, site


class Plan(BaseModel):
    platform: Literal["douyin", "xhs"] = "douyin"
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["preview", "live"] = "preview"
    profile: str = Field(min_length=1, max_length=200)
    account_tag: str = Field(min_length=1, max_length=64)
    confirm: bool = False
    permission: bool = False
    gap: int = Field(default=20, ge=1, le=600)
    dwell: int = Field(default=5, ge=1, le=120)
    auto_follow: bool = False
    auto_dm: bool = False
    follow_limit: int = Field(default=10, ge=1, le=200)
    dm_limit: int = Field(default=10, ge=1, le=200)
    template: str = Field(default="", max_length=1600)
    force: bool = False


def stamp(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def clock():
    return datetime.now(timezone.utc).isoformat()


def render(text, lead):
    fields = {
        "昵称": "nickname",
        "nickname": "nickname",
        "评论": "text",
        "comment": "text",
        "noteTitle": "title",
        "作品": "title",
        "keyword": "keyword",
        "关键词": "keyword",
    }
    return re.sub(
        r"\{(昵称|nickname|评论|keyword|关键词|comment|noteTitle|作品)\}",
        lambda m: lead.get(fields[m[1]]) or "",
        text,
    ).strip()


def proof(row):
    return stamp(
        *(
            row.get(f)
            for f in (
                "id",
                "updated_at",
                "url",
                "name",
                "text",
                "channel",
                "binding",
                "status",
            )
        )
    )


def actor(desk, user, profile):
    native = desk.browser.sessions.profiles.identity_hash(user, profile)
    known = desk.get(user, "verified", profile, True)
    return native or (known or {}).get("hash")


def tag(profile, identity):
    return stamp(profile, identity)[:16] if identity else ""


def approve(desk, user, a):
    plan = a.execution
    if not plan or not a.request:
        raise ValueError("请重新核对本次操作。")
    if plan.mode == "live" and not plan.confirm:
        raise ValueError("真实操作需要明确确认。")
    if not desk.browser.available():
        raise ValueError("请在桌面工作台连接对应平台。")
    selected = select(desk.browser, user, plan.profile, plan.platform)
    identity = actor(desk, user, selected["id"])
    if not identity or tag(selected["id"], identity) != plan.account_tag:
        raise ValueError("账号尚未核验或已切换，请重新连接对应平台。")
    outreach = plan.auto_follow or plan.auto_dm
    if a.op == "batch":
        if outreach or not a.ids or len(a.ids) != len(set(a.ids)):
            raise ValueError("请选择待处理记录。")
    elif a.op in ("monitor", "start"):
        if (
            not a.config
            or a.config.platform != plan.platform
            or a.config.profile != plan.profile
            or a.config.mode not in ("search", "work", "account", "nurture")
        ):
            raise ValueError("自动任务必须指定同一个平台账号和在线来源。")
        if (a.config.mode == "nurture") == outreach:
            raise ValueError("请核对自动执行类型。")
        if plan.auto_dm and not plan.template.strip():
            raise ValueError("请填写私信模板。")
        if a.op == "monitor" and plan.mode != "live":
            raise ValueError("自动监控需要单独确认。")
    else:
        raise ValueError("该操作不接受自动执行配置。")
    if plan.mode == "live" and plan.auto_dm and not plan.permission:
        raise ValueError("请确认有权向本批对象发送私信。")
    return plan.model_dump(), identity


def allowed(row, profile, platform="douyin"):
    if site(row) != platform:
        return False
    if row.get("binding") and row["binding"] != profile:
        return False
    kind = "video" if row["channel"] in ("互动", "评论") else "user"
    return bool(link(row["url"], kind, platform)) and not row["url"].endswith("/self")


def prepare_batch(desk, user, a, plan, identity):
    ids = []
    for key in a.ids:
        row = desk.get(user, "queue", key)
        if row["status"] != "待处理" or a.proofs.get(key) != proof(row):
            raise ValueError("队列已变化，请刷新后确认。")
        if desk.excluded(user, row):
            raise ValueError("该对象已排除，请重新选择。")
        if not allowed(row, plan["profile"], site(plan)):
            raise ValueError("包含其他账号的任务或缺少准确主页，请重新选择。")
        if row["channel"] == "私信" and not row["text"].strip():
            raise ValueError("没有可发送的文字。")
        if row["channel"] == "私信" and plan["mode"] == "live" and not plan["permission"]:
            raise ValueError("请确认有权向本批对象发送私信。")
        ids.append(key)
    if any(
        r.get("status") in ("queued", "running") and set(ids).intersection(r.get("batch", []))
        for r in desk.rows(user, "run")
    ):
        raise ValueError("已有批次正在处理选中记录。")
    existing = desk.rows(user, "scheduled")
    if any(set(ids).intersection(x["ids"]) and x["request"] != a.request for x in existing):
        raise ValueError("该待办已排期，请先取消排期。")
    if a.due:
        if (
            not time.time() < a.due <= time.time() + 90 * 86400
            or plan["mode"] != "live"
            or site(plan) != "xhs"
        ):
            raise ValueError("请选择未来 90 天内的小红书跟进时间。")
        if any(x["request"] == a.request for x in existing):
            raise ValueError("选中记录已有排期。")
        return desk.put(
            user,
            "scheduled",
            dict(
                id=stamp(user, a.request),
                platform="xhs",
                ids=ids,
                proofs=a.proofs,
                identity=identity,
                plan=plan,
                due=a.due,
                request=a.request,
            ),
        )
    from .leads import Source

    return desk.queue(
        user,
        Source(profile=plan["profile"], platform=site(plan)).model_dump(),
        a.request,
        previous={"identity": identity},
        execution=plan,
        batch=ids,
        proofs=a.proofs,
    )


def dispatch_due(desk, user):
    from .leads import Action

    for task in desk.rows(user, "scheduled"):
        if task.get("error") or task["due"] > time.time():
            continue
        try:
            if time.time() - task["due"] > 600:
                raise ValueError("已错过排期，请重新确认。")
            a = Action(
                op="batch",
                ids=task["ids"],
                proofs=task["proofs"],
                execution=task["plan"],
                request=task["request"],
            )
            plan, identity = approve(desk, user, a)
            if identity != task["identity"]:
                raise ValueError("原账号已变化。")
            prepare_batch(desk, user, a, plan, identity)
            desk.remove(user, "scheduled", task["id"])
        except Exception:
            task["error"] = "未执行，请核对时间、账号及待办后重新安排。"
            desk.put(user, "scheduled", task)


def actions(row):
    if row["channel"] != "互动":
        return [row["channel"]]
    return ["浏览"] + [s for s in ("点赞", "收藏", "分享") if s in row["text"]]


def key_for(run, row, part):
    if site(row) == "xhs":
        return stamp("xhs", run["identity"], row["url"], part)
    return stamp(run["identity"], row["url"], part)


def recover(db):
    # Never auto-replay an outbound action if the process exited between click and receipt.
    db.execute("""UPDATE lead_records SET value=json_set(value,'$.status','待核对','$.note','工作台中断，请先在平台确认结果。')
        WHERE kind='queue' AND json_extract(value,'$.status')='执行中'""")
    db.execute("""UPDATE lead_records SET value=json_set(value,'$.enabled',json('false'),'$.message','上轮中断，请核对记录再恢复')
        WHERE kind='monitor' AND id IN (SELECT json_extract(value,'$.watch') FROM lead_runs
        WHERE json_extract(value,'$.status') IN ('running','queued') AND json_extract(value,'$.execution.mode')='live')""")


def reconcile(desk, user, a):
    row = desk.get(user, "queue", a.id)
    if row["status"] != "待核对" or a.proofs.get(a.id) != proof(row) or not a.verified:
        raise ValueError("请核对该条在平台上的实际结果。")
    receipt = desk.get(user, "receipt", row["uncertain"], True)
    if receipt and receipt["state"] == "done" and not a.completed:
        raise ValueError("该动作已有完成记录，请勿再次执行。")
    if receipt and receipt["state"] == "pending":
        if a.completed:
            receipt.update(state="done", result="人工核实已完成")
            desk.put(user, "receipt", receipt)
        else:
            desk.remove(user, "receipt", receipt["id"])
    row.update(
        status="已完成" if a.completed else "待处理",
        note="人工核实已完成" if a.completed else "已核实未执行，待重新确认",
        uncertain="",
    )
    desk.put(user, "queue", row)
    if a.completed:
        record(desk, user, row, row["note"])


def record(desk, user, row, note):
    if not row["lead"]:
        return
    lead = desk.get(user, "lead", row["lead"], True)
    if lead:
        if lead["stage"] == "待跟进":
            lead["stage"] = "已联系"
        lead["history"].append(dict(at=clock(), action=row["channel"] + " · " + note, text=row["text"]))
        desk.put(user, "lead", lead)


def check(desk, user, run):
    if desk.closing.is_set() or desk.stop.is_set():
        raise ValueError("已停止。")
    if run.get("watch"):
        watch = desk.get(user, "monitor", run["watch"], True)
        if not watch or not watch["enabled"] or watch.get("execution") != run["execution"]:
            raise ValueError("监控已暂停或删除，自动操作已停止。")
    if actor(desk, user, run["profile"]) != run["identity"]:
        raise ValueError("账号已变化，请重新连接。")


def execute_batch(desk, user, run, rows, progress):
    plan = run["execution"]
    preview = plan["mode"] == "preview"
    results = run["results"] = []
    if not rows:
        return "没有需要执行的新目标。"
    manual = {
        (item["url"], item["channel"])
        for item in desk.rows(user, "queue")
        if item["status"] == "已完成"
        and item["channel"] in ("关注", "私信")
        and (not item.get("binding") or item["binding"] == run["profile"])
    }
    pending = []

    def result(row, msg):
        results.append({"name": row["name"], "channel": row["channel"], "message": msg})

    for row in rows:
        if row["channel"] == "私信" and not preview and not plan.get("permission"):
            raise ValueError("缺少私信授权，请重新确认。")
        if desk.excluded(user, row) or not allowed(row, run["profile"], site(plan)):
            raise ValueError("请核对操作账号和目标。")
        if row["status"] != "待处理":
            raise ValueError("队列状态已改变。")
        if run.get("batch") and run["proofs"].get(row["id"]) != proof(row):
            raise ValueError("待办内容已变化，批次未执行。")
        pending.append(row)
    check(desk, user, run)
    with lead_page.session(desk, user, run) as page:
        for index, row in enumerate(pending):
            check(desk, user, run)
            if index and desk.stop.wait(plan["gap"]):
                raise ValueError("已停止。")
            progress(
                f"{'试运行' if preview else '执行'} {index + 1}/{len(pending)} · {row['channel']} · {row['name']}"
            )
            notes = []
            acted = False
            with desk.lock:
                check(desk, user, run)
                if desk.excluded(user, row) or proof(desk.get(user, "queue", row["id"])) != proof(row):
                    raise ValueError("队列已变化。")
                desk.reserved = row["id"]
            try:
                visited = False
                for part in actions(row):
                    if (row["url"], part) in manual:
                        notes.append(part + "已有完成记录")
                        continue
                    key = key_for(run, row, part)
                    receipt = desk.get(user, "receipt", key, True)
                    if receipt and receipt["state"] == "pending":
                        raise ValueError("此目标有未核对的操作，已停止。")
                    if receipt and receipt["state"] == "done" and part != "浏览":
                        notes.append(part + "已处理")
                        continue
                    if not visited:
                        page.visit(row)
                        visited = True

                    def before():
                        nonlocal acted
                        with desk.lock:
                            check(desk, user, run)
                            if desk.excluded(user, row) or preview or not plan["confirm"]:
                                raise ValueError("未确认执行。")
                            if desk.get(user, "receipt", key, True):
                                raise ValueError("已有操作记录。")
                            # Durable intent is written before the first irreversible browser input.
                            row.update(status="执行中", uncertain=key, note=part + "结果待核实")
                            desk.put(user, "queue", row)
                            desk.put(
                                user,
                                "receipt",
                                dict(id=key, state="pending", run=run["id"], part=part),
                            )
                            acted = True

                    outcome = page.perform(row, part, preview, before, plan["dwell"])
                    notes.append(outcome)
                    if not preview and part != "浏览":
                        desk.put(
                            user,
                            "receipt",
                            dict(
                                id=key,
                                state="done",
                                run=run["id"],
                                part=part,
                                result=outcome,
                            ),
                        )
                        row.update(status="待处理", uncertain="", note=" · ".join(notes))
                        desk.put(user, "queue", row)
                message = " · ".join(notes)
                if not preview:
                    row.update(
                        status="已完成" if acted or row["channel"] == "互动" else "已跳过",
                        note=message,
                    )
                    desk.put(user, "queue", row)
                    if acted:
                        record(desk, user, row, message)
                result(row, message)
            except Exception:
                if row.get("uncertain"):
                    row["status"] = "待核对"
                    desk.put(user, "queue", row)
                    result(row, row["note"])
                    raise ValueError(
                        "提交后未确认结果，批次已停止。请在跟进队列核对，系统不会重发。"
                    ) from None
                result(row, "已停止，未继续操作")
                raise
            finally:
                with desk.lock:
                    desk.reserved = None
    return f"{'试运行结束，未提交' if preview else '批次结束'} · 已检查 {len(results)} 条，详见操作记录。"


def contact(desk, user, run, progress):
    plan = run["execution"]
    rows = []
    candidates = [
        x
        for x in reversed(desk.rows(user, "lead"))
        if x["run"] == run["id"]
        and x["intent"] == "高意向"
        and link(x["profile"], "user", site(plan))
        and not desk.excluded(user, x)
    ]
    for channel, enabled, cap in [
        ("关注", plan["auto_follow"], plan["follow_limit"]),
        ("私信", plan["auto_dm"], plan["dm_limit"]),
    ]:
        if not enabled:
            continue
        seen = set()
        for lead in candidates:
            url = lead["profile"]
            if url in seen:
                continue
            text = render(plan["template"], lead) if channel == "私信" else ""
            if channel == "私信" and not text:
                continue
            item = dict(
                id=stamp(run["id"], channel, url),
                lead=lead["id"],
                platform=site(plan),
                name=lead["nickname"],
                text=text,
                url=url,
                binding=run["profile"],
                channel=channel,
                status="待处理",
                created_at=clock(),
            )
            if desk.get(user, "receipt", key_for(run, item, channel), True):
                continue
            seen.add(url)
            rows.append(desk.put(user, "queue", item))
            if len(seen) >= cap:
                break
    return execute_batch(desk, user, run, rows, progress)


def cooldown(desk, user, run):
    key = stamp(run["identity"], run["config"]["target"].casefold())
    old = desk.get(user, "cooldown", key, True)
    if old and not run["execution"]["force"] and time.time() - old["at"] < 720:
        raise ValueError("该账号 12 分钟内已运行相同关键词。请稍后再试或勾选再次执行。")
    desk.put(user, "cooldown", dict(id=key, at=time.time()))
