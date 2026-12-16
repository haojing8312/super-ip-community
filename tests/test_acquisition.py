import time
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from superip.app import create_app
from superip.community_runtime import leads
from superip.community_runtime.lead_browser import capture, link
from superip.browser_service import HostEvent
from superip.task_history import list_history

URL = "/api/acquisition"
HEAD = {"X-Lead-Workspace": "1"}
VIDEO = "https://www.douyin.com/video/72334396809032"


@pytest.fixture(name="desk")
def workbench_fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("SIP_COMMUNITY_HOME", str(tmp_path / "space"))
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:34720") as c:

        def state():
            response = c.get(URL, headers=HEAD)
            assert response.status_code == 200, response.text
            return response.json()

        def post(op, **data):
            result = c.post(URL, json={"op": op, **data}, headers=HEAD)
            assert result.status_code == 200, result.text
            return result.json()

        yield app, c, state, post


def wait_for(fn):
    end = time.monotonic() + 25
    while time.monotonic() < end:
        if value := fn():
            return value
        time.sleep(0.12)
    raise AssertionError("timeout")


def ready(state):
    run = state()["run"][0]
    return run if run["status"] not in ("running", "queued") else None


def test_local_flow_and_manual_authority(desk, monkeypatch):
    app, c, state, post = desk
    assert c.get(URL).status_code == 403
    assert c.post(URL, headers={**HEAD, "x-superip-agent": "fake"}, json={"op": "start"}).status_code in (
        401,
        403,
    )
    assert not state()["lead"]
    cfg = dict(
        mode="manual",
        target=VIDEO,
        lines="小林|上海|想报名多少钱\n小林|上海|想报名多少钱\n阿秋|北京|太好了\n同行|上海|广告",
        negative="广告",
    )
    request = uuid4().hex
    r = post("start", config=cfg, request=request)
    assert post("start", config=cfg, request=request) == r
    assert wait_for(lambda: ready(state))["added"] == 2
    item = next(i for i in state()["lead"] if i["intent"] == "高意向")
    assert item["source"] == "行业对标"
    post("review", id=item["id"], intent="普通互动", text="人工核对")
    for _ in range(2):
        post("enqueue", ids=[item["id"]], text="你好，{昵称}")
    queue = state()["queue"]
    assert len(queue) == 1 and queue[0]["text"] == "你好，小林"
    post("done", id=queue[0]["id"])
    post("review", id=item["id"], stage="成交", text="已到店")
    row = next(x for x in state()["lead"] if x["id"] == item["id"])
    assert len(row["history"]) == 3 and row["stage"] == "成交"
    assert "智能获客" in str(list_history(app.state.store, "local-creator"))
    monkeypatch.setattr(
        leads,
        "legacy_rows",
        lambda k: [
            {
                "nickname": "乙",
                "content": "怎么联系",
                "sec_uid": "userX",
                "video_id": "12345",
                "is_high_intention": 1,
                "secret": "hidden-data",
            }
        ],
    )
    post("legacy", title="线索")
    post("legacy", title="线索")
    assert len(state()["lead"]) == 3 and "hidden-data" not in str(state())
    post("template", title="开头", text="你好")
    t = state()["template"][0]
    post("template", id=t["id"], title="开头", text="您好")
    assert state()["template"][0]["text"] == "您好"


def test_browser_account_and_monitor(desk):
    app, c, state, post = desk
    b = app.state.browser_service
    owner = "local-creator"
    b.poll(owner, "host")
    key = b.sessions.profiles.for_reading(owner, "douyin")["id"]
    cfg = dict(mode="work", target=VIDEO, profile=key)
    post("monitor", config=cfg, interval=20)
    w = state()["monitor"][0]
    post("edit", id=w["id"])
    job = wait_for(lambda: b.poll(owner, "host")["job"])
    assert job["_profile"]["lead_read"] and job["_profile"]["profile_id"] == key
    info = {
        "lead_identity": "a" * 64,
        "login_verified": True,
        "url": VIDEO,
        "items": [],
        "lead_comments": [
            dict(nickname="张三", text="怎么预约", profile="https://www.douyin.com/user/test", cookie="never")
        ],
    }
    b.receive(owner, HostEvent(job_id=job["id"], lease=job["lease"], state="succeeded", result=info))
    run = wait_for(lambda: ready(state))
    assert run["added"] == 1, run
    assert "never" not in str(state()) and "a" * 64 not in str(state())
    post("edit", id=w["id"])
    job = wait_for(lambda: b.poll(owner, "host")["job"])
    assert job["_profile"]["expected_identity_hash"] == "a" * 64
    b.receive(
        owner,
        HostEvent(
            job_id=job["id"],
            lease=job["lease"],
            state="succeeded",
            result={**info, "lead_identity": "b" * 64},
        ),
    )
    assert wait_for(lambda: ready(state))["status"] == "failed"
    assert not state()["monitor"][0]["enabled"]
    assert len(state()["lead"]) == 1


def test_ai_and_persona(desk, monkeypatch):
    app, c, state, post = desk
    post("persona", title="测试", text="只看课程")
    person = state()["persona"][-1]
    calls = []

    def mock(config, prompt, data, *args, **kw):
        calls.append(config.provider)
        assert data["业务"].startswith("只看课程")
        assert "访客" not in str(data)
        return {"items": [dict(index=0, intent="高意向", reason="主动试听")], "reply": "欢迎咨询"}

    monkeypatch.setattr(leads, "generate_json", mock)
    post(
        "start", config={"mode": "manual", "lines": "访客|能试一节课吗", "persona": person["id"], "ai": True}
    )
    assert wait_for(lambda: ready(state))["checked"] == 1
    item = state()["lead"][0]
    assert item["method"] == "AI"
    assert post("reply", id=item["id"], title=person["id"])["reply"] == "欢迎咨询"
    assert calls == [state()["provider"]] * 2


def test_input_guards():
    assert not link("https://www.douyin.com.evil.invalid/video/1")
    assert not link("javascript:alert(1)")
    assert link(VIDEO + "?secret=x") == VIDEO
    with pytest.raises(ValueError):
        capture(
            {"input": dict(operation="work", url=VIDEO), "_profile": {}},
            dict(login_verified=True, lead_identity="a" * 64, url=VIDEO + "1"),
        )


def test_matching_labels_do_not_switch_accounts(desk):
    app, c, state, post = desk
    b = app.state.browser_service
    owner = "local-creator"
    b.poll(owner, "host2")
    first = b.sessions.profiles.for_reading(owner, "douyin")["id"]
    with b.store.transaction() as db:
        second = b.sessions.profiles._new(db, owner, "douyin")["id"]
        db.execute(
            "INSERT INTO manual_browser_accounts VALUES(?,?,?,?,?)",
            ("manual-account:demo", owner, "douyin", second, "我的账号"),
        )
    assert len(state()["accounts"]) == 2
    post("start", config={"mode": "search", "profile": second, "target": "咖啡工作室"})
    job = wait_for(lambda: b.poll(owner, "host2")["job"])
    assert job["_profile"]["profile_id"] == second
    assert b.sessions.profiles.for_reading(owner, "douyin")["id"] == first
    payload = dict(
        url="https://www.douyin.com/search/test",
        login_verified=True,
        lead_identity="1" * 64,
        items=[dict(id="72334396809032", url=VIDEO, title="咖啡工作室", metrics={"comments": 8})],
    )
    b.receive(owner, HostEvent(job_id=job["id"], lease=job["lease"], state="succeeded", result=payload))
    next_job = wait_for(lambda: b.poll(owner, "host2")["job"])
    assert next_job["_profile"]["profile_id"] == second and next_job["input"]["operation"] == "work"
    assert next_job["_profile"]["expected_identity_hash"] == "1" * 64
    post("stop", id=state()["run"][0]["id"])
    assert wait_for(lambda: ready(state))["status"] == "cancelled"
    assert b.get(owner, next_job["id"])["status"] == "cancelled"
    assert b.sessions.profiles.for_reading(owner, "douyin")["id"] == first


def test_sources_and_filters_do_not_mix(desk):
    app, c, state, post = desk
    cfg = dict(mode="manual", target=VIDEO, lines="小林|上海|预约多少钱\n另一位|北京|有链接吗", area="上海")
    for source in ("本人作品", "行业对标"):
        post("start", config={**cfg, "source": source})
        assert wait_for(lambda: ready(state))["added"] == 1
    assert {r["source"] for r in state()["lead"]} == {"本人作品", "行业对标"}
    assert (
        c.post(
            URL,
            headers=HEAD,
            json=dict(op="start", config={"mode": "work", "target": "https://evil.invalid/video/42"}),
        ).status_code
        == 422
    )
    assert (
        c.post(
            URL,
            headers=HEAD,
            json=dict(op="start", config={"mode": "work", "target": VIDEO, "profile": "unowned"}),
        ).status_code
        == 422
    )
    assert (
        c.post(URL, headers=HEAD, json=dict(op="reference", id=state()["lead"][0]["id"])).status_code == 422
    )


def test_overview_complete_owner_projection(desk):
    import json

    app, client, state, post = desk
    path = URL + "/overview"
    assert client.get(path).status_code == 403
    assert client.get(path, headers={**HEAD, "x-superip-agent": "external"}).status_code in (401, 403)
    assert client.get(path, headers=HEAD).json() == {"items": []}
    entries = []
    for i in range(106):
        row = dict(id=str(i), title="导入评论", kind="acquisition",
                   status="cancelled" if i == 3 else "succeeded",
                   created_at="2026-11-17T11:12:13Z", updated_at="2026-11-17T11:13:12Z",
                   prompt="private-text", config={"lines": "private-text"})
        entries.append((row["id"], "local-creator" if i != 5 else "other-creator", json.dumps(row)))
    with app.state.store.transaction() as db:
        db.executemany("INSERT INTO lead_runs(id,owner,value) VALUES(?,?,?)",entries)
    response = client.get(path, headers=HEAD)
    assert response.status_code == 200 and "private-text" not in response.text
    result = response.json()["items"]
    assert len(result) == 105 and all(r["source"] == "acquisition" for r in result)
    assert all(r["key"] != "acquisition:5" for r in result)
    assert sum(r["code"]=="succeeded" for r in result)==104
    assert sum(r["code"]=="cancelled" for r in result)==1
    old = list_history(app.state.store, "local-creator", limit=11)
    assert len(old["items"])==11 and old["next_cursor"]
    assert all("status_code" not in r and "operation_code" not in r for r in old["items"])


def test_overview_deduplicates_only_exact_execution():
    from superip.task_history import _overview_records

    def record(src, key, run_id):
        return dict(key=key,task_number=key,target=dict(source=src),operation_code="unknown",
                    status_code="draft", status="配音 · 进行中",kind="制作",title="同名项目",
                    execution=dict(id=run_id, status="running", current_stage="narration",
                                   updated_at="2026-12-01T13:04:00Z"))
    project = record("projects","project1","r1")
    run = record("orchestration","run1","r1")
    previous = record("orchestration","run0","r0")
    for rows in ([project,run,previous],[previous,run,project]):
        result = _overview_records(rows)
        assert {x["key"] for x in result}=={"project1","run0"}
        assert all(x["operation"]=="narration" and x["code"]=="running" for x in result)
        assert all(x["updated"]=="2026-12-01T13:04:00Z" for x in result)
