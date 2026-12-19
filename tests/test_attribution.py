from datetime import datetime, timezone

from fastapi.testclient import TestClient
import pytest

from superip.app import create_app
from superip.community_runtime.attribution import report

VIDEO = "https://www.douyin.com/video/72334396809032"
VIDEO_2 = "https://www.douyin.com/video/72334396809033"
NOTE = "https://www.xiaohongshu.com/explore/65d0ab5a120000001100a29f"
PROFILE = "https://www.douyin.com/user/customer_one"
HEAD = {"X-Lead-Workspace": "1"}
URL = "/api/acquisition"
REPORT = URL + "/attribution"
NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def lead(key, **fields):
    value = dict(
        id=key,
        platform="douyin",
        source="本人作品",
        work=VIDEO,
        profile=PROFILE,
        nickname="顾客",
        intent="高意向",
        stage="待跟进",
        title="试用",
        text="需要多少钱",
        created_at=NOW.isoformat(),
        history=[],
    )
    return {**value, **fields}


def test_work_totals_separate_facts_from_intent():
    rows = [
        lead("a"),
        lead("b", work=VIDEO + "?share=1"),
        lead("c", work=VIDEO_2, outcome="已预约", stage="已联系"),
        lead(
            "d",
            work=NOTE,
            platform="xhs",
            profile="https://www.xiaohongshu.com/user/profile/customer_one",
            stage="成交",
        ),
    ]
    result = report(rows, [], [])
    assert len(result["works"]) == 3
    assert result["total"] == dict(
        comments=4,
        people=2,
        unidentified=0,
        inquiries=2,
        confirmed=2,
        contacted=2,
        booked=1,
        deals=1,
    )
    first = next(w for w in result["works"] if w["work"] == VIDEO)
    assert first["inquiries"] == 1 and first["confirmed"] == 0 and first["people"] == 1
    assert report(rows, [], [], platform="douyin")["total"]["deals"] == 0
    assert sum(w["people"] for w in result["works"]) == 3


def test_unknown_excluded_and_competitors_are_never_sales_for_a_work():
    rows = [
        lead("a", work="", stage="成交"),
        lead("b", source="行业对标", stage="成交"),
        lead("c", work=NOTE),
        lead("d", excluded=True, stage="成交"),
        lead("e", work="https://other.invalid/a"),
    ]
    r = report(rows, [], [])
    assert set(r["unknown"]) == {"a", "c", "e"} and r["excluded"] == 1
    assert r["works"] == [] and not any(r["total"].values())


def test_missing_profiles_do_not_dedup_on_nickname_or_same_text():
    rows = [
        lead("a", profile="", outcome="已预约"),
        lead("b", profile="", stage="成交"),
        lead("c", profile=""),
    ]
    r = report(rows, [], [])
    assert r["total"]["unidentified"] == r["total"]["people"] == 3
    assert r["total"]["booked"] == r["total"]["deals"] == 1


def test_lifetime_cost_zero_rounding_and_unknown_denominators():
    rows = [
        lead("a", profile="", outcome="确认咨询"),
        lead("b", profile="", outcome="已预约"),
    ]
    for value, expected in [(0, 0), (1, 1), (225, 113), (None, None)]:
        costs = [dict(work=VIDEO, platform="douyin", cost_minor=value, revision=1)]
        item = report(rows, [], costs)["works"][0]
        assert item["per_confirmed"] == expected and item["per_deal"] is None
        assert (
            report(rows, [], costs, days=30, now=NOW)["works"][0]["per_confirmed"]
            is None
        )
    assert report([lead("x")], [], costs)["works"][0]["per_confirmed"] is None


@pytest.mark.parametrize(
    "stamp", ["2025-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "no timestamp"]
)
def test_time_window_excludes_other_cohorts(stamp):
    assert not report([lead("old", created_at=stamp)], [], [], days=7, now=NOW)["works"]


def test_works_without_leads_visible_and_conflicts_do_not_choose_a_project():
    src = dict(platform="douyin", work=VIDEO, account_id="id", project="演示", views=0)
    item = report([], [src], [])["works"][0]
    assert item["source"] == "发布记录" and item["comments"] == 0 and item["views"] == 0
    for diff in [dict(account_id="other"), dict(batch="new", project="其他")]:
        clash = report([lead("a")], [src, {**src, **diff}], [])["works"][0]
        assert clash["source"] == "冲突待核对" and clash["project"] is None
        assert clash["views"] is None and clash["comments"] == 1


def test_api_approval_history_cost_cas_ownership_and_exclusion(tmp_path, monkeypatch):
    monkeypatch.setenv("SIP_COMMUNITY_HOME", str(tmp_path / "work"))
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:34720") as c:
        desk = app.state.leads
        owner = "local-creator"
        for row in [lead("a"), lead("b", source="行业对标")]:
            desk.put(owner, "lead", row)
        desk.put("another", "lead", lead("hidden", work=VIDEO_2, stage="成交"))

        def outcome(value, **other):
            return c.post(
                URL,
                json=dict({"op": "outcome", "id": "a", "outcome": value}, **other),
                headers=HEAD,
            )

        def get():
            r = c.get(REPORT, headers=HEAD)
            assert r.status_code == 200, r.text
            return r.json()

        def cost(value, **changes):
            return c.put(
                REPORT + "/cost",
                headers=HEAD,
                json={
                    "work": VIDEO,
                    "platform": "douyin",
                    "revision": 0,
                    "cost_minor": value,
                    **changes,
                },
            )

        assert c.get(REPORT).status_code == 403
        assert c.get(
            REPORT, headers={**HEAD, "X-SuperIP-Agent": "fake"}
        ).status_code in (401, 403)
        assert len(get()["works"]) == 1 and get()["total"]["confirmed"] == 0
        assert get()["total"]["people"] == 1 and "customer_one" not in str(get())
        assert c.get(REPORT + "?days=6", headers=HEAD).status_code in (400, 422)
        assert cost(100, work=VIDEO_2).status_code == 404
        assert cost(100, work=NOTE).status_code == 422
        for bad in [-1, True, 1.5, "100", 10000000000]:
            assert cost(bad).status_code in (400, 422)
        assert cost(12000).status_code == 200 and cost(1).status_code == 409
        assert outcome("已预约", id="hidden").status_code == 422
        assert outcome("已预约", id="b").status_code == 422
        assert outcome("已预约", platform="xhs").status_code == 422
        assert outcome("已预约", ids=["a"]).status_code == 422
        assert outcome("确认咨询").status_code == 200
        assert get()["total"]["confirmed"] == 1 and get()["total"]["booked"] == 0
        assert (
            outcome("已预约").status_code == 200
            and outcome("已预约").status_code == 200
        )
        assert len(desk.get(owner, "lead", "a")["history"]) == 2
        assert get()["total"]["booked"] == 1 and get()["total"]["deals"] == 0
        assert (
            c.post(
                URL, headers=HEAD, json={"op": "review", "id": "a", "stage": "成交"}
            ).status_code
            == 200
        )
        w = get()["works"][0]
        assert w["per_deal"] == 12000 and w["cost_revision"] == 1
        assert c.get(URL + "/feedback", headers=HEAD).json()["outcomes"][VIDEO] == [
            1,
            1,
        ]
        assert (
            cost(None, revision=1).status_code == 200
            and get()["works"][0]["cost_minor"] is None
        )
        assert (
            c.post(URL, headers=HEAD, json={"op": "exclude", "id": "a"}).status_code
            == 200
        )
        assert get()["total"]["deals"] == 0 and get()["excluded"] == 1
        assert not desk.rows(owner, "queue") and not desk.rows(owner, "run")
