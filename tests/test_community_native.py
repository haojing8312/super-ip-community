"""Isolated native desktop business flows, not a substitute desktop."""

import json, sys, time, threading, subprocess
from pathlib import Path
import httpx
import pytest
from fastapi.testclient import TestClient
from superip.app import create_app
from superip import local_agent, local_text_runner
from superip.channel_protocol import AgentCommand
from superip.community_runtime import templates
from superip.community_runtime.service import PersonalMedia
from superip.community_runtime.storage import Store
from superip.cloud_media import CloudMediaError
from superip.community import LocalOnly


def command(provider, mode):
    return AgentCommand(
        provider,
        [
            sys.executable,
            "-B",
            str(Path(__file__).with_name("native_cli_fixture.py").resolve()),
            provider,
            mode,
        ],
    )


@pytest.fixture
def voice(tmp_path):
    file = tmp_path / "voice.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=417:duration=1",
            "-ar",
            "16000",
            str(file),
        ],
        check=True,
    )
    return file


def test_real_native_routes_not_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPERIP_CONTROL_BASE_URL", "https://tenant.example")
    monkeypatch.setenv("SUPERIP_DATA_DIR", str(tmp_path / "commercial"))
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:34720") as c:
        assert c.get("/api/session").json()["user"]["id"] == "local-creator"
        assert c.get("/api/health").json()["service"] == "super-ip-community"
        assert c.post("/api/session/login").status_code == 404
        for route in ("/api/session/register", "/api/recharge/catalog", "/api/points/records",
                      "/api/update/status", "/api/client-trials"):
            assert c.get(route).status_code == 404
        assert not any(getattr(route, "path", "").startswith(("/api/session/", "/api/recharge/", "/api/update/"))
                       for route in app.routes)
        assert c.get("/api/cloud-media/context").json()["capabilities"]["community"]
        assert len(app.state.cloud_media.generation_models("local-creator")["models"]) == 52
        items = c.get("/api/production/edit-effects").json()["items"]
        assert len(items) >= 4 and all(t["preview_url"] and t["poster_url"] for t in items)
        for route in ("poster_url", "preview_url"):
            r = c.get(items[0][route])
            assert r.status_code == 200 and len(r.content) > 1000, (route, r.status_code, r.content[:60])
        assert c.get("/api/avatar-scenes/capabilities").status_code == 200
        import io
        from PIL import Image

        binary = io.BytesIO()
        Image.new("RGB", (180, 320), "white").save(binary, "PNG")
        for group in ("outfits", "backgrounds"):
            path = "/api/avatar-style/" + group
            r = c.post(
                path,
                data={
                    "expected_user_id": "local-creator",
                    "aspect_ratio": "9:16",
                    "name": "自用测试",
                    "request_id": "sample1",
                },
                files={"file": ("image.png", binary.getvalue(), "image/png")},
            )
            assert r.status_code == 200, r.text[:260]
            ref = r.json()["item"]
            assert c.get(path).status_code == 200
            assert (
                c.patch(
                    path + "/" + ref["id"], headers={"If-Match": "1"}, json={"name": "修改名称"}
                ).status_code
                == 200
            )
            assert c.delete(path + "/" + ref["id"], headers={"If-Match": "2"}).status_code == 200
        url = "/api/community/connections"
        h = {"x-community-settings": "1"}
        assert c.put(url + "/runninghub", json={"key": "fixture-key"}).status_code == 403
        assert (
            c.put(
                url + "/runninghub",
                headers={**h, "Origin": "https://evil.invalid"},
                json={"key": "fixture-key"},
            ).status_code
            == 403
        )
        changed = c.put(url + "/runninghub", headers=h, json={"key": "fixture-key"})
        assert changed.status_code == 200 and "fixture-key" not in changed.text
        revision = changed.json()[0]["revision"]
        assert c.put(url + "/runninghub", headers=h, json={"key": "changed"}).status_code == 409
        assert c.delete(url + "/runninghub?revision=" + revision, headers=h).status_code == 200
        assert c.get(url).json()[0]["revision"] is None
        assert not (tmp_path / "commercial").exists()


@pytest.mark.parametrize("channel", ["codex", "codebuddy"])
def test_real_text_pipeline(channel, tmp_path):
    config = local_agent.AgentConfig(provider=channel, model="")
    result = local_text_runner.run_text(
        config,
        "只返回正文",
        "这是原稿",
        tmp_path,
        command_override=command(channel, "text"),
        timeout=30,
        first_text_timeout=18,
    )
    assert result == "完整正文"


@pytest.mark.parametrize("channel", ["codex", "codebuddy"])
def test_real_native_harness(channel, tmp_path, voice, monkeypatch):
    from types import SimpleNamespace
    from superip.motiongit_content_render import render
    from superip.tenant_binding import claim
    from superip.media_runner import probe_media
    from superip.editing_methods import resolve_harness_effect

    claim(tmp_path, "https://community.invalid", 0)
    item = next(t for t in templates.catalog() if t["aspect"] == "landscape")
    template = resolve_harness_effect(item["id"], item["revision"], tmp_path)
    state = SimpleNamespace(
        settings=SimpleNamespace(data_dir=tmp_path),
        local_agent_config=lambda user: local_agent.AgentConfig(provider=channel),
        local_agent_busy=set(),
        local_agent_session_stamp=lambda: "session",
        codebuddy_installer=SimpleNamespace(reserve_agent=lambda *a: None, release_agent=lambda *a: None),
    )

    def cli(provider, *a, **kw):
        assert provider == channel
        return command(provider, "edit")

    monkeypatch.setattr(local_agent, "cli_command", cli)
    job = {
        "id": "test",
        "_session_stamp": "session",
        "_runner_inputs": {"text": "第一段", "video": {"path": str(voice)}, "presenter_mode": "narration"},
        "_config": {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
    }
    result = render(
        SimpleNamespace(state=state),
        "creator",
        job,
        tmp_path / "delivery",
        threading.Event(),
        lambda *x: None,
        template,
    )
    info = probe_media(result["path"], "ffprobe")
    assert info["has_audio"] and info["has_video"] and info["width"] == 1920
    assert result["engine"] == "motiongit-harness" and result["effect_revision"] == template["revision"]


def test_original_job_journal_and_key_swap(tmp_path, voice):
    events = []

    def net(r):
        events.append(r.url.path)
        if r.url.path.endswith("/binary"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "fileName": "a.wav",
                        "size": voice.stat().st_size,
                        "download_url": "https://rh-images.xiaoyaoyou.com/a.wav",
                    }
                },
            )
        if "/ai-app/" in r.url.path:
            assert json.loads(r.content)["nodeInfoList"][1]["fieldValue"] == "第一段"
            return httpx.Response(200, json={"taskId": "rh-local"})
        if r.url.path.endswith("query"):
            return httpx.Response(
                200,
                json={
                    "taskId": "rh-local",
                    "status": "SUCCESS",
                    "results": [{"url": "https://rh-images.xiaoyaoyou.com/out.wav"}],
                },
            )
        assert r.url.path == "/out.wav" and "authorization" not in r.headers
        return httpx.Response(200, content=voice.read_bytes())

    store = Store(tmp_path / "private")
    store.put("runninghub", "fixture-key")
    service = PersonalMedia(
        "https://community.invalid",
        lambda u: dict(user_key=u, access_token="test-local"),
        tmp_path / "db",
        tmp_path / "media",
        connections=store,
        transport=LocalOnly(),
        network=httpx.MockTransport(net),
    )
    try:
        audio = service.register_asset("u1", "a", voice, "audio", "参考")
        refs = [{"slot": "audio", "assetId": audio["id"]}]
        q = service.generation_quote("u1", "rh-indextts2", {"text": "第一段"}, refs, "request")
        assert not events
        j = service.submit_job("u1", q["id"], "0", "job")
        for _ in range(80):
            j = service.get_job("u1", j["id"])
            if j["status"] != "running":
                break
            time.sleep(0.15)
        assert j["status"] == "succeeded", j
        assert service.submit_job("u1", q["id"], "0", "job")["id"] == j["id"]
        assert len(events) == 4
        f = j["result"]["items"][0]
        assert (
            service.download_result("u1", f["assetId"], tmp_path / "copy.wav", f["sha256"]).read_bytes()
            == voice.read_bytes()
        )
        with pytest.raises(CloudMediaError):
            service.download_result("u2", f["assetId"])
        q2 = service.generation_quote("u1", "rh-indextts2", {"text": "第二段"}, refs, "request2")
        store.put("runninghub", "new-key")
        with pytest.raises(CloudMediaError):
            service.submit_job("u1", q2["id"], "0", "job2")
        assert len(events) == 4
    finally:
        service.close()


def test_native_workbench_voice_flow(tmp_path, voice):
    events = []

    def net(r):
        events.append(r.url.path)
        if r.url.path.endswith("/binary"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "fileName": "voice.wav",
                        "size": voice.stat().st_size,
                        "download_url": "https://rh-images.xiaoyaoyou.com/in.wav",
                    }
                },
            )
        if "/ai-app/" in r.url.path:
            return httpx.Response(200, json={"taskId": "t1"})
        if r.url.path.endswith("query"):
            return httpx.Response(
                200,
                json={
                    "taskId": "t1",
                    "status": "SUCCESS",
                    "results": [{"url": "https://rh-images.xiaoyaoyou.com/out.wav"}],
                },
            )
        assert r.url.path == "/out.wav"
        return httpx.Response(200, content=voice.read_bytes())

    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:34720", raise_server_exceptions=True) as c:
        uid = "local-creator"
        app.state.cloud_media.network = httpx.MockTransport(net)
        app.state.community_store.put("runninghub", "test-local-only")
        with app.state.store.transaction() as db:
            source = dict(id="myvoice", kind="voice", name="测试", duration=1.0, path=str(voice))
            db.execute("INSERT INTO media_assets VALUES(?,?,?)", ("myvoice", uid, json.dumps(source)))
        response = c.post(
            "/api/cloud-media/quotes",
            json={
                "request_id": "prepare",
                "operation": "tts",
                "voice_asset_id": "myvoice",
                "text": "测试文稿",
            },
        )
        assert response.status_code == 200, response.text
        q = response.json()["quote"]
        assert q["community"] and q["operation"] == "tts" and not events
        data = {"request_id": "speak", "quote_id": q["id"], "accepted_points": q["points"]}
        response = c.post("/api/cloud-media/jobs", json=data)
        assert response.status_code == 200, response.text
        jid = response.json()["job"]["id"]
        for _ in range(90):
            response = c.get("/api/cloud-media/jobs/" + jid)
            assert response.status_code == 200, response.text
            job = response.json()["job"]
            if job["status"] != "running":
                break
            time.sleep(0.2)
        assert job["status"] == "succeeded" and job["archive_status"] == "ready", job
        assert len(events) == 4 and c.get(job["file_url"]).content == voice.read_bytes()
        assert c.post("/api/cloud-media/jobs", json=data).json()["job"]["id"] == jid
        assert len(events) == 4


@pytest.fixture
def layout_context(tmp_path):
    from types import SimpleNamespace
    from superip.community_runtime.templates import Layout

    folder = tmp_path / "harness" / "instance"
    folder.mkdir(parents=True)
    return SimpleNamespace(
        directory=tmp_path,
        instance=folder,
        runtime=object.__new__(Layout),
        template={"profile": "community-native-v1"},
        manifest={"narration": {"frames_at_template_fps": 90}, "files": []},
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"path": "elsewhere"},
        {"captions": [{"text": "a", "start": 0, "end": 4}]},
        {"captions": [{"text": "a", "start": 0, "end": 1, "image": 0}]},
        {"captions": [{"text": "a", "start": 0, "end": 1, "overlay": {"path": "x"}}]},
        {"captions": [{"text": "a", "start": 0, "end": 2}, {"text": "b", "start": 1, "end": 3}]},
    ],
)
def test_bad_layout_preserves_existing(layout_context, bad):
    from superip.community_runtime.templates import save_layout

    ref = {"title": "测试", "captions": [{"text": "字幕", "start": 0, "end": 1.2}]}
    assert save_layout(layout_context, ref)["ok"]
    with pytest.raises(ValueError):
        save_layout(layout_context, bad)
    assert json.loads((layout_context.instance / "parameters.json").read_text(encoding="utf8")) == ref


def test_deny_outside(layout_context):
    from superip.community_runtime.templates import save_layout

    layout_context.instance = layout_context.directory
    with pytest.raises(ValueError):
        save_layout(layout_context, {"title": "外部"})


def test_reject_unrelated(layout_context):
    from superip.community_runtime.templates import save_layout

    layout_context.template["profile"] = "motiongit-personal-v1"
    with pytest.raises(ValueError):
        save_layout(layout_context, {"title": "外部"})


def test_codex_native_tools_only_for_bundled_templates():
    from superip.channel_protocol import codex_harness

    conf = {"env": {}, "command": "python", "args": []}
    for native in (True, False):
        cmd, _, _ = codex_harness(["codex"], "", "harness_test", conf, community_layout=native)
        assert any("community_layout" in arg for arg in cmd) == native
        assert ("features.shell_tool=false" in cmd) == native
