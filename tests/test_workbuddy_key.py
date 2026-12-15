"""Community API key contract tests. No paid calls or real credentials."""

import hashlib
import json
import time
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from superip.app import create_app
from superip.cloud_media import CloudMediaError
from superip.community_runtime import workbuddy as wb
from superip.community_runtime.storage import Notice
from superip.desktop import DesktopBridge
from test_personal_providers import example, personal_service  # noqa: F401

KEY = "wb_" + "a" * 43
KEY2 = "wb_" + "b" * 43


def fixture_api(request):
    assert str(request.url).startswith(wb.BASE)
    assert request.headers["authorization"] == "Bearer " + KEY
    if request.url.path.endswith("/voices"):
        return httpx.Response(200, json={"voices": []})
    return httpx.Response(200, json={"subject": "a" * 64, "operations": ["voice_clone", "tts", "lip_sync"]})


def test_manual_only(tmp_path, monkeypatch):
    monkeypatch.setenv("SIP_COMMUNITY_HOME", str(tmp_path / "desk"))
    endpoint = "/api/community/connections/workbuddy"
    headers = {"X-Community-Settings": "1"}
    app = create_app()
    calls = []
    with TestClient(app, base_url="http://127.0.0.1:34720") as c:

        def handler(request):
            calls.append(str(request.url))
            return fixture_api(request)

        app.state.cloud_media.network = httpx.MockTransport(handler)
        assert c.post("/api/session/login").status_code == 404
        assert c.put(endpoint, headers=headers, json={"key": "invalid"}).status_code == 400
        assert (
            c.put("/api/community/connections/runninghub", headers=headers, json={"key": KEY}).status_code
            == 400
        )
        saved = c.put(endpoint, headers=headers, json={"key": KEY})
        assert saved.status_code == 200 and KEY not in saved.text
        rev = next(r["revision"] for r in saved.json() if r["service"] == "workbuddy")
        assert not calls and KEY not in c.get("/api/community/connections").text
        url = endpoint + "/test?revision=" + rev
        assert c.post(url).status_code == 403
        assert c.post(url, headers=headers).json() == {"operations": ["voice_clone", "tts", "lip_sync"]}
        assert calls == [wb.BASE + "verify", wb.BASE + "voices"]
        assert c.delete(endpoint + "?revision=" + rev, headers=headers).status_code == 200
        assert c.post(url, headers=headers).status_code == 409
        assert KEY.encode() not in (tmp_path / "desk" / "workbench.sqlite").read_bytes()
    with patch("superip.desktop.os.startfile") as opened:
        assert DesktopBridge().open_community_api_keys()
        opened.assert_called_once_with("https://workbuddy.taoofagi.com/api-keys/")


def test_quote_and_recovery(service):
    s = service
    s.connections.put("workbuddy", KEY)
    s.connections.remove("runninghub")
    posts = []

    def handler(req):
        assert str(req.url).startswith(wb.BASE)
        assert req.headers["authorization"] == "Bearer " + KEY
        path = req.url.path.rsplit("/", 1)[-1]
        if path == "verify":
            return fixture_api(req)
        if path == "assets":
            return httpx.Response(
                200,
                json=dict(
                    id="sample",
                    kind=req.headers["x-asset-kind"],
                    size=len(req.content),
                    sha256=hashlib.sha256(req.content).hexdigest(),
                ),
            )
        if path == "quotes":
            data = json.loads(req.content)
            assert data["sampleAssetId"] == "sample" and data["operation"] == "voice_clone"
            return httpx.Response(
                200,
                json=dict(
                    id="quoted", operation="voice_clone", points="2.50", expiresAt="2099-01-01T00:00:00Z"
                ),
            )
        if path == "jobs":
            data = json.loads(req.content)
            assert data["acceptedPoints"] == "2.5" and data["quoteId"] == "quoted"
            posts.append(data["requestId"])
            raise httpx.ReadTimeout("dropped after acceptance")
        assert req.method == "GET" and "/requests/" in req.url.path and path == posts[0]
        return httpx.Response(
            200,
            json=dict(
                id="created", status="succeeded", operation="voice_clone", result={"voiceId": "voice-id"}
            ),
        )

    s.network = httpx.MockTransport(handler)
    quote = s.quote("user", "voice_clone", requestId="demo", sampleAssetId=s.recording, name="样本")
    assert quote["points"] == "2.5" and quote["workbuddy"] and not quote["usesTemporaryUpload"]
    assert not posts and KEY not in str(quote)
    with pytest.raises(CloudMediaError):
        s.submit_job("user", quote["id"], "0", "mismatch")
    assert not posts
    job = s.submit_job("user", quote["id"], "2.5", "approved")
    for _ in range(200):
        job = s.get_job("user", job["id"])
        if job["status"] != "running":
            break
        time.sleep(0.1)
    assert job["status"] == "succeeded", job
    assert len(posts) == 1 and s.list_voices("user")[0]["id"] == "voice-id"
    s.connections.put("workbuddy", KEY2)
    assert not s.list_voices("user")


def test_key_failure_never_falls_back(service):
    service.connections.put("workbuddy", KEY)
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(401, json={"key": KEY})

    service.network = httpx.MockTransport(handler)
    with pytest.raises(CloudMediaError) as exc:
        service.quote(
            "user",
            "lip_sync",
            requestId="unused",
            videoAssetId=service.recording,
            audioAssetId=service.recording,
        )
    assert KEY not in str(exc.value) and calls == [wb.BASE + "verify"]


def test_download_is_pinned_and_checked(tmp_path):
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(302, headers={"location": "https://other.invalid"})
        )
    ) as net:
        site = wb.WorkBuddy(net, lambda: KEY)
        with pytest.raises(Notice):
            site.download({"siteAsset": "bad"}, tmp_path / "bad", 200)
        with pytest.raises(Notice):
            site.download({"siteAsset": "../bad"}, tmp_path / "outside", 200)
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"data"))) as net:
        with pytest.raises(Notice):
            wb.WorkBuddy(net, lambda: KEY).download(
                {"siteAsset": "asset", "sha256": "f" * 64}, tmp_path / "changed", 200
            )
