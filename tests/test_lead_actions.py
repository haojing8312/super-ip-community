"""Batch lifecycle with a fake browser. No live platform access."""

from contextlib import contextmanager
from uuid import uuid4

import pytest
from superip.community_runtime import lead_actions, lead_page, leads
from test_acquisition import workbench_fixture, ready, wait_for, HEAD, URL, VIDEO  # noqa: F401

OWNER = "local-creator"
PROFILE = "https://www.douyin.com/user/fixture1"


@pytest.fixture
def rig(desk, monkeypatch):
    app, client, state, post = desk
    service = app.state.leads
    # The real desktop polls throughout a session. A single pulse at setup
    # outlives the 20 s host lease only on fast machines. Keep the test host
    # connected through the real poll interface when it performs a command.
    send = client.post

    def post_with_desktop(*args, **kwargs):
        service.browser.poll(OWNER, "host")
        return send(*args, **kwargs)

    monkeypatch.setattr(client, "post", post_with_desktop)
    service.browser.poll(OWNER, "host")
    profile = service.browser.sessions.profiles.for_reading(OWNER, "douyin")["id"]
    service.put(OWNER, "verified", dict(id=profile, hash="a" * 64))
    account = state()["accounts"][0]
    plan = dict(
        profile=profile,
        account_tag=account["tag"],
        gap=1,
        dwell=1,
        mode="live",
        confirm=True,
        permission=True,
    )
    entered = []
    effects = []

    class Mock:
        fail = False

        def visit(self, row):
            entered.append(row["url"])

        def perform(self, row, part, preview, before, dwell):
            if not preview and part != "浏览":
                before()
                effects.append((row["url"], part))
                if self.fail:
                    raise TimeoutError()
            return "已核验"

    page = Mock()

    @contextmanager
    def session(*args):
        yield page

    monkeypatch.setattr(lead_page, "session", session)

    def read(browser, owner, run, op, target, stop, progress):
        if op == "search":
            return {"items": [dict(title="课程", url=VIDEO, metrics={})]}, []
        return {"items": []}, [
            dict(nickname="小陆", text="怎么报名", profile=PROFILE),
            dict(nickname="路人", text="谢谢", profile=PROFILE + "2"),
        ]

    monkeypatch.setattr(leads, "read", read)

    def add(n=1, channel="私信", body="你好 {nickname}"):
        run = dict(
            id=uuid4().hex,
            config=leads.Source().model_dump(),
            account="测试",
            profile=profile,
            identity="a" * 64,
        )
        row = service.add(
            OWNER,
            run,
            dict(nickname="用户" + str(n), text=body, profile=PROFILE + str(n)),
            dict(url=VIDEO, title="测试"),
        )
        post("enqueue", id=row["id"], channel=channel, text=body if channel == "私信" else "")
        return state()["queue"][0]

    def batch(rows, execution=None, request=None):
        return dict(
            op="batch",
            ids=[x["id"] for x in rows],
            proofs={x["id"]: x["proof"] for x in rows},
            execution=execution or plan,
            request=request or uuid4().hex,
        )

    def refused(data):
        r = client.post(URL, headers=HEAD, json=data)
        assert r.status_code == 422, r.text

    return service, plan, entered, effects, page, add, batch, refused


def test_opt_in_and_frozen_batch(desk, rig):
    _, _, state, post = desk
    svc, plan, entered, effects, page, add, batch, refused = rig
    dm, follow = add(), add(2, "关注")
    for bad in (
        dict(confirm=False),
        dict(permission=False),
        dict(account_tag="different"),
        dict(profile="not-mine"),
    ):
        refused(batch([dm], {**plan, **bad}))
    refused({**batch([dm]), "proofs": {}})
    refused({**batch([dm]), "execution": None})
    assert not entered
    post(**batch([dm, follow], {**plan, "mode": "preview", "confirm": False}))
    report = wait_for(lambda: ready(state))
    assert report["status"] == "succeeded" and len(entered) == 2 and not effects
    request = batch([dm, follow])
    original = post(**request)
    assert post(**request)["run"] == original["run"]
    report = wait_for(lambda: ready(state))
    assert report["status"] == "succeeded", report
    assert effects == [(PROFILE + "1", "私信"), (PROFILE + "2", "关注")]
    assert all(x["status"] == "已完成" for x in state()["queue"])
    assert all(x["stage"] == "已联系" for x in state()["lead"])
    refused(batch([dm]))
    refused({"op": "rerun", "id": report["id"]})
    duplicate = add(1, body="同一个人再次出现")
    post(**batch([duplicate]))
    assert wait_for(lambda: ready(state))["status"] == "succeeded"
    assert len(effects) == 2 and state()["queue"][0]["status"] == "已跳过"


def test_uncertain_send_stops_next_and_survives_restart(desk, rig):
    _, _, state, post = desk
    svc, plan, entered, effects, page, add, batch, refused = rig
    dm, other = add(1), add(2)
    page.fail = True
    post(**batch([dm, other]))
    assert wait_for(lambda: ready(state))["status"] == "failed"
    assert len(effects) == 1 and len(entered) == 1
    row = next(x for x in state()["queue"] if x["id"] == dm["id"])
    assert row["status"] == "待核对"
    refused(dict(op="remove", title="queue", id=row["id"]))
    refused(batch([row]))
    refused(dict(op="resolve", id=row["id"]))
    post("resolve", id=row["id"], proofs={row["id"]: row["proof"]}, verified=True, completed=True)
    assert any(x["status"] == "已完成" for x in state()["queue"])
    with svc.db.transaction() as db:
        db.execute(
            """UPDATE lead_records SET value=json_set(value,'$.status','执行中') WHERE kind='queue' AND id=?""",
            (other["id"],),
        )
        lead_actions.recover(db)
    assert svc.get(OWNER, "queue", other["id"])["status"] == "待核对"


def test_monitor_only_new_high_intent_and_nurture(desk, rig):
    _, _, state, post = desk
    svc, plan, entered, effects, page, add, batch, refused = rig
    cfg = dict(mode="work", target=VIDEO, profile=plan["profile"])
    auto = {**plan, "auto_follow": True, "auto_dm": True, "template": "你好，{昵称}，{评论}"}
    post("monitor", request=uuid4().hex, config=cfg, execution=auto)
    watch = state()["monitor"][0]
    refused(dict(op="edit", id=watch["id"]))
    post("edit", id=watch["id"], verified=True)
    result = wait_for(lambda: ready(state))
    assert result["status"] == "succeeded", result
    assert effects == [(PROFILE, "关注"), (PROFILE, "私信")]
    assert any(x["text"] == "你好，小陆，怎么报名" for x in state()["queue"])
    post("edit", id=watch["id"], verified=True)
    assert wait_for(lambda: ready(state))["status"] == "succeeded"
    assert len(effects) == 2
    cfg = dict(mode="nurture", target="咖啡", like=100, save=100, share=100, profile=plan["profile"])
    post("start", request=uuid4().hex, config=cfg, execution=plan)
    assert wait_for(lambda: ready(state))["status"] == "succeeded"
    assert effects[2:] == [(VIDEO, "点赞"), (VIDEO, "收藏"), (VIDEO, "分享")]
    post("start", request=uuid4().hex, config=cfg, execution=plan)
    assert wait_for(lambda: ready(state))["status"] == "failed"
    assert len(effects) == 5


def test_stop_mid_batch_and_no_implicit_upgrade(desk, rig):
    _, _, state, post = desk
    svc, plan, entered, effects, page, add, batch, refused = rig
    first, second = add(), add(2)
    assert not effects
    run = post(**batch([first, second], {**plan, "gap": 30}))
    wait_for(lambda: effects)
    post("stop", id=run["run"])
    assert wait_for(lambda: ready(state))["status"] == "cancelled"
    assert len(effects) == 1
    assert svc.get(OWNER, "queue", second["id"])["status"] == "待处理"
