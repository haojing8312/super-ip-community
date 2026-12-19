"""A real local clip, real ownership checks and a stubbed tool-free visual model."""
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from superip import viral_analysis as viral
from superip.app import create_app
from superip.media import register_managed_reference_video
from superip.media_runner import child_options, probe_media
from superip.viral_contract import Beat

URL = "/api/viral/analyze"


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    root = tmp_path_factory.mktemp("videocuts")
    reference = root / "短片 one.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         "color=c=red:s=160x240:r=24:d=2[r];color=c=blue:s=160x240:r=24:d=2[b];"
         "color=c=white:s=160x240:r=24:d=2[w];[r][b][w]concat=n=3:v=1:a=0",
         "-threads", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(reference)],
        timeout=30, check=True, **child_options())
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SIP_COMMUNITY_HOME", str(root / "isolated"))
        patch.setenv("SIP_COMMUNITY_PORT", "34720")
        app = create_app()
        with TestClient(app, base_url="http://127.0.0.1:34720") as client:
            info = probe_media(reference)
            with app.state.store.transaction() as db:
                def asset(owner):
                    value = register_managed_reference_video(db, owner, reference, info, name="cuts", source={})
                    return value["id"]
                mine, theirs = asset("local-creator"), asset("other-user")
            yield app, client, mine, theirs, reference


def post(service, **patch):
    app, client, mine, _, _ = service
    return client.post(URL, json={"reference_asset_id": mine, "start_seconds": 0, "duration_seconds": 6,
                                  "expected_version": 1, **patch})


def check_clean(app):
    assert not list((app.state.remix.root / "viral-analysis").glob("*"))
    assert not any("viral_analysis" in key for key in app.state.local_agent_busy)


def test_local_detects_real_cuts_and_never_contacts_ai_or_submits(service, monkeypatch):
    app = service[0]
    monkeypatch.setitem(app.state._state, "local_agent_config", lambda _: pytest.fail("unexpected agent"))
    monkeypatch.setattr(viral, "analyze_reference", lambda *a: pytest.fail("unexpected analysis"))
    response = post(service, start_seconds=1, duration_seconds=4, transcript="不应伪造对白")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["mode"] == "local" and result["notes"]
    assert [(b["start"], b["end"]) for b in result["beats"]] == [(0, 1), (1, 3), (3, 4)]
    assert all(b["line"] == "" for b in result["beats"])
    assert "偏暖" in result["beats"][0]["visual"]
    assert "偏冷" in result["beats"][1]["visual"]
    assert "偏亮" in result["beats"][2]["visual"]
    for beat in result["beats"]:
        Beat.model_validate(beat)
    assert not app.state.store.one("SELECT 1 FROM remix_jobs")
    assert len(post(service, start_seconds=2.5, duration_seconds=1).json()["beats"]) == 1
    check_clean(app)


def test_cli_input_is_clip_only_and_cleanup(service, monkeypatch):
    app = service[0]

    def mock(job, config, root, stop, valid):
        assert valid() and not stop.is_set()
        assert any("viral_analysis" in key for key in app.state.local_agent_busy)
        assert job["reference"] == {"duration": 4} and "手冲咖啡" in job["brief"]
        assert job["transcript"] == "原始文字"
        assert len(job["frames"]) == 12
        for frame in job["frames"]:
            path = Path(frame["path"])
            assert path.is_relative_to(root)
            with viral.Image.open(path) as image:
                assert image.height > image.width and image.height <= 640
        assert all(0 <= f["time"] < 4 for f in job["frames"])
        return {"analysis": "先给结果。", "own_script": "怎么冲？\n—",
                "segments": [{"start": 0, "end": 1, "role": "开场", "adaptation": "近景"},
                             {"start": 1, "end": 4, "role": "方法", "adaptation": "手部示范"}]}, "fixture"

    monkeypatch.setattr(viral, "analyze_reference", mock)
    response = post(service, mode="ai", start_seconds=1, duration_seconds=4, facts="手冲咖啡", transcript="原始文字")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["mode"] == "ai" and result["summary"] == "先给结果。"
    assert result["beats"] == [{"start": 0, "end": 1, "visual": "近景", "line": "怎么冲？"},
                               {"start": 1, "end": 4, "visual": "手部示范", "line": ""}]
    check_clean(app)


def test_owner_file_version_and_time_boundaries(service, monkeypatch):
    app, client, mine, theirs, file = service
    monkeypatch.setattr(viral, "analyze_reference", lambda *a: pytest.fail("unexpected agent"))
    assert post(service, reference_asset_id=theirs).status_code == 404
    assert post(service, reference_asset_id=str(file)).status_code == 404
    assert post(service, expected_version=2).status_code == 409
    assert post(service, start_seconds=2, duration_seconds=5).status_code == 400
    for patch in [{"duration_seconds": 0}, {"duration_seconds": 61}, {"mode": "other"},
                  {"start_seconds": -1}, {"start_seconds": "0"}, {"path": str(file)}]:
        response = post(service, **patch)
        assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_request"
    original = app.state.store.one("SELECT value FROM media_assets WHERE id=?", (mine,))["value"]
    try:
        for mutation, expected in [({"kind": "avatar_image"}, 400), ({"path": "../video.mp4"}, 400),
                                   ({"mtime_ns": 0}, 409), ({"sha256": "invalid"}, 409)]:
            with app.state.store.transaction() as db:
                db.execute("UPDATE media_assets SET value=? WHERE id=?",
                           (json.dumps({**json.loads(original), **mutation}), mine))
            assert post(service).status_code == expected
    finally:
        with app.state.store.transaction() as db:
            db.execute("UPDATE media_assets SET value=? WHERE id=?", (original, mine))
    check_clean(app)


def test_version_change_during_analysis_and_exclusive_ownership(service, monkeypatch):
    app, _, mine, _, _ = service
    original = app.state.store.one("SELECT value FROM media_assets WHERE id=?", (mine,))["value"]

    def changed(*args):
        assert post(service).status_code == 409
        with app.state.store.transaction() as db:
            db.execute("UPDATE media_assets SET value=? WHERE id=?",
                       (json.dumps({**json.loads(original), "version": 2}), mine))
        return {"analysis": "结果", "own_script": "对白",
                "segments": [{"start": 0, "end": 1, "role": "开场", "adaptation": "近景"}]}, "fixture"

    monkeypatch.setattr(viral, "analyze_reference", changed)
    try:
        assert post(service, mode="ai").status_code == 409
    finally:
        with app.state.store.transaction() as db:
            db.execute("UPDATE media_assets SET value=? WHERE id=?", (original, mine))
    check_clean(app)


def test_ai_failures_never_fall_back_and_frames_are_removed(service, monkeypatch):
    def failed(*args):
        raise viral.MediaFailure("analysis_failed", "未完成")

    monkeypatch.setattr(viral, "analyze_reference", failed)
    assert post(service, mode="ai").status_code == 400
    check_clean(service[0])
    overlapping = {"analysis": "结果", "own_script": "一句\n二句",
                   "segments": [{"start": 0, "end": 4, "adaptation": "一"},
                                {"start": 3, "end": 5, "adaptation": "二"}]}
    monkeypatch.setattr(viral, "analyze_reference", lambda *args: (overlapping, "fixture"))
    assert post(service, mode="ai").status_code == 400
    check_clean(service[0])


def test_bounded_segmentation_does_not_treat_a_single_flash_as_a_cut():
    red = viral.Image.new("RGB", viral.SIZE, "red")
    blue = viral.Image.new("RGB", viral.SIZE, "blue")
    assert viral._spans([red, red, blue, red, red]) == [(0, 5)]
    spans = viral._spans([red, red, red, blue, blue, blue] * 20)
    assert len(spans) == 12
    assert spans[0][0] == 0 and spans[-1][1] == 120
    assert all(a[1] == b[0] for a, b in zip(spans, spans[1:]))
