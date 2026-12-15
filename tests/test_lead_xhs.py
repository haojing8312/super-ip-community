"""Synthetic dual-platform read, review, import and confirmed batch regressions."""

from contextlib import contextmanager
import time
from uuid import uuid4

import pytest
from test_acquisition import HEAD, URL, VIDEO, ready, wait_for, workbench_fixture  # noqa: F401
from superip.browser_service import HostEvent
from superip.community_runtime import lead_actions, lead_import, lead_page, leads
from superip.community_runtime.lead_browser import link, capture

OWNER = "local-creator"
NOTE = "https://www.xiaohongshu.com/explore/abcd1234"
PERSON = "https://www.xiaohongshu.com/user/profile/visitor"


def reject(c, op, **kw):
    r = c.post(URL, headers=HEAD, json=dict(op=op, **kw))
    assert r.status_code == 422, r.text


def test_links_capture_and_validation():
    for url in [
        VIDEO,
        "https://www.xiaohongshu.com.fake/explore/1",
        "https://evil@www.xiaohongshu.com/explore/1",
        PERSON,
        "https://www.xiaohongshu.com/explore/x/other",
    ]:
        assert not link(url, platform="xhs")
    assert link(NOTE.replace("explore", "discovery/item") + "?secret=x", platform="xhs") == NOTE
    assert not link(NOTE)
    assert not link(PERSON, "user")
    assert link(PERSON, "user", "xhs") == PERSON
    job = {
        "input": dict(operation="work", url=NOTE, platform="xiaohongshu"),
        "_profile": {"expected_identity_hash": "a" * 64},
    }
    data = dict(url=NOTE, login_verified=True, lead_identity="a" * 64)
    for wrong in [
        dict(url=VIDEO),
        dict(url=NOTE + "2"),
        dict(login_verified=False),
        dict(lead_identity="b" * 64),
    ]:
        with pytest.raises(ValueError):
            capture(job, {**data, **wrong})
    assert (
        leads.prepare(leads.Source(platform="xhs", mode="work", target=NOTE + "?secret=1"))["target"] == NOTE
    )


def test_read_monitor_dual_and_review(desk):
    app, c, state, post = desk
    b = app.state.browser_service
    b.poll(OWNER, "host")
    dy = b.sessions.profiles.for_reading(OWNER, "douyin")["id"]
    key = b.sessions.profiles.for_reading(OWNER, "xhs")["id"]
    assert {i["platform"] for i in state()["accounts"]} == {"douyin", "xhs"}
    cfg = dict(platform="xhs", mode="work", source="本人作品", target=NOTE, profile=key)
    reject(c, "start", config={**cfg, "profile": dy})
    reject(c, "start", config={**cfg, "target": VIDEO})
    post("monitor", config=cfg, interval=20)
    watch = state()["monitor"][0]
    for expected, who in [(2, "a"), (0, "a"), (0, "b")]:
        post("edit", id=watch["id"])
        job = wait_for(lambda: b.poll(OWNER, "host")["job"])
        assert job["input"]["platform"] == "xiaohongshu" and job["_profile"]["profile_id"] == key
        info = dict(
            url=NOTE,
            items=[],
            login_verified=True,
            lead_identity=who * 64,
            lead_comments=[
                dict(comment_id=k, nickname="小林", text="求价", profile=PERSON + "?private=secret")
                for k in ["1", "1", "2"]
            ],
        )
        b.receive(OWNER, HostEvent(job_id=job["id"], lease=job["lease"], state="succeeded", result=info))
        run = wait_for(lambda: ready(state))
        assert run["added"] == expected, run
    assert not state()["monitor"][0]["enabled"]
    assert "secret" not in str(state())
    assert b.sessions.profiles.for_reading(OWNER, "douyin")["id"] == dy
    data = state()["lead"]
    assert len(data) == 2 and data[0]["intent"] == "高意向"
    for x in data:
        post("review", id=x["id"], stage="成交", text="已签约")
    post("plan_topic", id=data[0]["id"], text="部署需要哪些费用？")
    post("plan_topic", id=data[0]["id"], text="部署需要哪些费用？")
    post("start", config=dict(mode="manual", platform="xhs", target=NOTE, lines="小林|上海|多少钱"))
    assert wait_for(lambda: ready(state))["added"] == 1
    feedback = c.get(URL + "/feedback", headers=HEAD).json()
    assert feedback["works"] == {NOTE: [1, 1, 1]} and len(feedback["topics"]) == 1
    assert c.get(URL + "/feedback").status_code == 403
    post("start", config=dict(mode="manual", target=VIDEO, lines="小林|上海|多少钱"))
    assert wait_for(lambda: ready(state))["added"] == 1
    assert state()["lead"][0]["platform"] == "douyin"


def test_preview_import_dedup_and_exclusion(desk, monkeypatch):
    app, c, state, post = desk
    key = "uid:visitor#1234567890abcdef"
    source = dict(
        identity_key=key,
        nickname="甲",
        comment_text="求价",
        note_id="abcd1234",
        intention=2,
        raw_json="never",
        touch_total=3,
    )

    def fetch(path):
        if path == "leads/exclusions":
            return [dict(identity_key=key, reason="不联系")]
        if path in ("personas", "dm-templates"):
            return [dict(name="预约", identity="顾问", text="你好", cookie="never")]
        assert path == "leads?limit=100&offset=0"
        return {"items": [source, source], "total": 120}

    monkeypatch.setattr(lead_import, "fetch", fetch)
    for kind in ["线索", "人设", "话术", "排除名单"]:
        before = post("xhs_import", title=kind)
        if kind == "线索":
            assert not state()["lead"] and before["more"]
        reject(c, "xhs_import", title=kind, id="stale", verified=True)
        for _ in range(2):
            post("xhs_import", title=kind, verified=True, id=before["token"])
    data = state()
    assert len(data["lead"]) == len(data["template"]) == len(data["exclude"]) == 1
    assert not data["queue"] and not data["monitor"] and "never" not in str(data)
    lead = data["lead"][0]
    assert lead["intent"] == "中意向" and lead["profile"] == PERSON and lead["excluded"]
    reject(c, "enqueue", id=lead["id"], text="你好")
    post("restore", id=data["exclude"][0]["id"])
    assert not state()["lead"][0]["excluded"]


def test_schedule_preview_stop_and_proof(desk, monkeypatch):
    app, c, state, post = desk
    svc = app.state.leads
    monkeypatch.setattr(svc.browser, "available", lambda: True)
    profile = svc.browser.sessions.profiles.for_reading(OWNER, "xhs")["id"]
    svc.put(OWNER, "verified", dict(id=profile, hash="a" * 64))
    plan = dict(
        platform="xhs",
        profile=profile,
        account_tag=state()["accounts"][0]["tag"],
        gap=1,
        dwell=1,
        mode="live",
        confirm=True,
        permission=True,
    )
    run = dict(
        id=uuid4().hex,
        config=leads.Source(platform="xhs").model_dump(),
        account="甲",
        profile=profile,
        identity="a" * 64,
    )
    row = svc.add(
        OWNER, run, dict(text="求价", nickname="小林", profile=PERSON), dict(title="课程", url=NOTE)
    )
    effects = []

    class Mock:
        def visit(self, row):
            pass

        def perform(self, row, part, preview, before, dwell):
            if not preview:
                before()
                effects.append(part)
            return "ok"

    @contextmanager
    def session(*args):
        yield Mock()

    monkeypatch.setattr(lead_page, "session", session)
    for channel in ["评论", "首作评论", "首作点赞", "首作收藏", "关注", "私信"]:
        post("enqueue", id=row["id"], channel=channel, text="{nickname} {noteTitle} {comment}")
    assert len(state()["queue"]) == 6
    item = next(x for x in state()["queue"] if x["channel"] == "评论")
    assert item["url"] == NOTE and item["text"] == "小林 课程 求价"
    args = dict(ids=[item["id"]], proofs={item["id"]: item["proof"]})
    reject(c, "batch", **args, execution={**plan, "platform": "douyin"}, request=uuid4().hex)
    reject(c, "batch", **args, execution={**plan, "confirm": False}, request=uuid4().hex)
    post("batch", **args, execution={**plan, "mode": "preview"}, request=uuid4().hex)
    assert wait_for(lambda: ready(state))["status"] == "succeeded" and not effects

    def schedule():
        post("batch", **args, execution=plan, due=int(time.time() + 120), request=uuid4().hex)
        task = state()["scheduled"][0]
        assert "identity" not in task and "plan" not in task
        return task["id"]

    def fire(key, delay):
        with svc.lock:
            task = svc.get(OWNER, "scheduled", key)
            task["due"] = int(time.time() - delay)
            svc.put(OWNER, "scheduled", task)
            lead_actions.dispatch_due(svc, OWNER)

    key = schedule()
    reject(c, "batch", **args, execution=plan, request=uuid4().hex)
    fire(key, 700)
    assert state()["scheduled"][0]["error"] and not effects
    post("cancel_schedule", id=key)
    key = schedule()
    post("exclude", id=row["id"])
    fire(key, 1)
    assert state()["scheduled"][0]["error"] and not effects
    post("restore", id=state()["exclude"][0]["id"])
    post("cancel_schedule", id=key)
    fire(schedule(), 1)
    wait_for(lambda: effects)
    assert wait_for(lambda: ready(state))["status"] == "succeeded"
    assert effects == ["评论"] and not state()["scheduled"]


def test_search_account_auto_and_nurture(desk, monkeypatch):
    app, c, state, post = desk
    svc = app.state.leads
    key = svc.browser.sessions.profiles.for_reading(OWNER, "xhs")["id"]
    svc.put(OWNER, "verified", dict(id=key, hash="f" * 64))
    monkeypatch.setattr(svc.browser, "available", lambda: True)
    seen = []

    def read(browser, owner, run, op, target, stop, progress):
        assert run["profile"] == key
        run["identity"] = "f" * 64
        if op in ("search", "account"):
            return {"items": [dict(id="abcd1234", url="", title="课程", metrics={"comments": 8})]}, []
        assert target == NOTE
        return {"items": []}, [dict(nickname="小吴", profile=PERSON, text="求价", comment_id="1")]

    class Mock:
        def visit(self, row):
            assert row["platform"] == "xhs"

        def perform(self, row, part, preview, before, dwell):
            if part != "浏览":
                before()
            seen.append(part)
            return "已模拟"

    @contextmanager
    def session(*args):
        yield Mock()

    monkeypatch.setattr(leads, "read", read)
    monkeypatch.setattr(lead_page, "session", session)
    cfg = dict(platform="xhs", mode="search", target="课程", profile=key)
    plan = dict(
        platform="xhs",
        profile=key,
        account_tag=state()["accounts"][0]["tag"],
        mode="live",
        confirm=True,
        permission=True,
        auto_dm=True,
        template="你好，{nickname}",
    )
    for mode, target in [("search", "课程"), ("account", PERSON)]:
        post("start", config={**cfg, "mode": mode, "target": target}, request=uuid4().hex, execution=plan)
        result = wait_for(lambda: ready(state))
        assert result["status"] == "succeeded", result
    assert seen == ["私信"] and len(state()["lead"]) == 1
    assert state()["lead"][0]["source"] == "行业对标"
    post(
        "start",
        config={**cfg, "mode": "nurture", "save": 100},
        request=uuid4().hex,
        execution={**plan, "auto_dm": False},
    )
    assert wait_for(lambda: ready(state))["status"] == "succeeded"
    assert seen == ["私信", "浏览", "收藏"]


def test_local_intent_and_history():
    cfg = leads.Source(platform="xhs").model_dump()
    assert leads.local("求教程", cfg)[0] == "中意向"
    assert leads.local("不想买", cfg)[0] == "普通互动"
    assert leads.local("求价", cfg)[0] == "高意向"
    assert leads.local("求价", {**cfg, "platform": "douyin"})[0] == "待判断"
    assert not lead_import.customer("nick:same#0123456789012345")
    assert (
        lead_import.normalize("线索", dict(note_id="x", identity_key="x", comment_text="想了解", intention=4))
        is None
    )
    assert link("https://www.xiaohongshu.com/user/profile/visitor/abcd1234", platform="xhs") == NOTE
