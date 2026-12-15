"""Offline boundary tests for the native workbench's personal providers."""

import base64
import io
import time
import wave
import httpx
import pytest
from PIL import Image

from superip.cloud_media import CloudMediaError
from superip.community import LocalOnly
from superip.community_runtime.service import PersonalMedia
from superip.community_runtime.storage import Store


@pytest.fixture
def example(tmp_path):
    audio = tmp_path / "sample.wav"
    with wave.open(str(audio), "wb") as recording:
        recording.setparams((1, 2, 16000, 0, "NONE", "none"))
        recording.writeframes(b"\0" * 32000)
    photo = io.BytesIO()
    Image.new("RGB", (144, 256), "navy").save(photo, "PNG")
    (tmp_path / "photo.png").write_bytes(photo.getvalue())
    return audio, photo.getvalue()


@pytest.fixture(name="service")
def personal_service(tmp_path, example):
    store = Store(tmp_path / "profile")
    for key in ("aihotbear", "runninghub", "volcengine", "mixtoken"):
        store.put(key, "fixture-" + key)
    s = PersonalMedia(
        "https://community.invalid",
        lambda u: dict(user_key=u, access_token="local"),
        tmp_path / "workbench.db",
        tmp_path / "results",
        connections=store,
        transport=LocalOnly(),
        network=httpx.MockTransport(lambda req: httpx.Response(400)),
    )
    s.recording = s.register_asset("user", "voice", example[0], "audio", "本机录音")["id"]
    try:
        yield s
    finally:
        s.close()


def submit(service, q):
    s = service
    j = s.submit_job("user", q["id"], "0", "start-" + q["id"])
    for _ in range(120):
        job = s.get_job("user", j["id"])
        if job["status"] != "running":
            return job
        time.sleep(0.12)
    pytest.fail("timeout waiting for local task")


def test_clone_and_tts(service, example):
    calls = []

    def vendor(req):
        calls.append(req.url.path)
        if req.method == "GET":
            assert "authorization" not in req.headers
            return httpx.Response(200, content=example[0].read_bytes())
        assert req.url.host == "api.aihotbear.com"
        if len(calls) == 1:
            assert b"voice_clone" in req.content
            return httpx.Response(200, json={"success": True, "model_id": "recording-1"})
        assert b"recording-1" in req.content
        return httpx.Response(200, json={"success": True, "audio_url": "/output.wav"})

    service.network = httpx.MockTransport(vendor)
    q = service.quote("user", "voice_clone", requestId="clone", name="声音", sampleAssetId=service.recording)
    assert not calls
    assert submit(service, q)["result"]["voiceId"] == "recording-1"
    assert service.list_voices("other") == []
    speak = service.quote("user", "tts", requestId="speak", voiceId="recording-1", text="示例")
    assert submit(service, speak)["status"] == "succeeded"
    service.connections.put("aihotbear", "different")
    with pytest.raises(CloudMediaError):
        service.quote("user", "tts", requestId="again", voiceId="recording-1", text="示例")
    assert len(calls) == 3


@pytest.mark.parametrize("align", [False, True])
def test_transcribe_and_align(service, align):
    calls = []

    def vendor(req):
        calls.append(req.url.path)
        result = {"utterances": [{"text": "原稿", "start_time": 0, "end_time": 1000}]}
        if req.url.path.endswith("submit"):
            return httpx.Response(200, json={"code": 0, "id": "fixture-alignment"})
        if req.url.path.endswith("query"):
            return httpx.Response(200, json={"code": 0, "result": result})
        return httpx.Response(200, json={"result": result}, headers={"X-Api-Status-Code": "20000000"})

    service.network = httpx.MockTransport(vendor)
    q = service.quote(
        "user",
        "speech_align" if align else "speech_transcribe",
        requestId="prepare",
        audioAssetId=service.recording,
        text="原稿" if align else None,
    )
    assert not calls and q["billing"]["durationSeconds"] == 1
    job = submit(service, q)
    assert job["result"]["speech"]["text"] == "原稿"
    assert len(calls) == (2 if align else 1)


def test_scene_preflight_binds_image_and_key(service, example):
    photo = example[0].parent / "photo.png"
    ref = service.register_asset("user", "photo", photo, "image", "自用参考")
    calls = []

    def vendor(req):
        calls.append(req.url.path)
        assert req.headers["Authorization"] == "Bearer fixture-mixtoken"
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(example[1]).decode()}]})

    service.network = httpx.MockTransport(vendor)
    q = service.avatar_scene_quote("user", ref["id"], "明亮", "9:16", "scene")
    assert not calls
    assert submit(service, q)["result"]["items"][0]["kind"] == "image"
    assert len(calls) == 1


def test_unknown_acceptance_is_never_reposted(service):
    calls = []

    def vendor(r):
        calls.append(r.url.path)
        raise httpx.ReadTimeout("ambiguous")

    service.network = httpx.MockTransport(vendor)
    q = service.quote("user", "speech_transcribe", requestId="p", audioAssetId=service.recording, text=None)
    job = submit(service, q)
    assert job["status"] == "reconciliation_required"
    assert service.recover_submission("user", job["requestId"])["id"] == job["id"]
    assert len(calls) == 1
