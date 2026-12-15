"""One-key routing, pricing and receipt checks. No live network or account."""

import hashlib
import json
import time
from pathlib import Path

import httpx
import pytest

from superip.community_runtime import workbuddy as wb
from superip.community_runtime.generation_catalog import MODELS
from superip.community_runtime.storage import Store, Notice
from superip.cloud_media import CloudMediaError
from test_personal_providers import example, personal_service  # noqa: F401

KEY = "wb_" + "c" * 43


def test_routing_is_explicit_and_stale_preferences_rejected(tmp_path):
    store = Store(tmp_path / "routing")
    store.put("runninghub", "demo")
    old = store.revision("runninghub")
    assert store.route("runninghub") == ("runninghub", old)
    store.put("workbuddy", KEY)
    universal = ("workbuddy", store.revision("workbuddy"))
    for provider in ("volcengine", "runninghub", "aihotbear", "mixtoken"):
        assert store.route(provider) == universal
    store.direct("runninghub", old, True)
    assert store.route("runninghub") == ("runninghub", old)
    assert store.route("volcengine") == universal
    store.put("runninghub", "demo-new")
    with pytest.raises(Notice):
        store.direct("runninghub", old, False)
    assert store.route("runninghub")[0] == "runninghub"
    store.remove("runninghub")
    assert store.route("runninghub") == universal


def catalog(codes):
    return {
        "subject": "a" * 64,
        "operations": list(wb.ASSETS) + sorted({MODELS[k]["operation"] for k in codes}),
        "models": codes,
        "rates": {"speech_transcribe": "0.75", "speech_align": "0.5", "photo_avatar": "2"},
    }


def quote(operation):
    return dict(id="quoted", operation=operation, points="1.00", expiresAt="2099-01-01T00:00:00Z")


def test_catalog_filters_before_any_upload(service):
    service.connections.put("workbuddy", KEY)
    calls = []

    def only(req):
        calls.append(req.url.path)
        assert str(req.url) == wb.BASE + "verify"
        return httpx.Response(200, json=catalog(["rh-gpt-image-2", "mt-sunburst-2k-edit"]))

    service.network = httpx.MockTransport(only)
    models = service.generation_models("user")["models"]
    assert {v["modelCode"] for v in models if v["enabled"]} == {"rh-gpt-image-2", "mt-sunburst-2k-edit"}
    assert service.portrait_model() == "mt-sunburst-2k-edit"
    assert service.capabilities("user")["operations"]["speech_transcribe"]["pointsPerMinute"] == "0.75"
    with pytest.raises(CloudMediaError):
        service.generation_quote(
            "user",
            "rh-indextts2",
            {"text": "试音"},
            [dict(slot="audio", assetId=service.recording)],
            "unsupported",
        )
    assert len(calls) == 2


def test_all_models_preserve_refs_and_use_only_site(tmp_path):
    # Wire contract only: the server performs a second schema check on real requests.
    file = tmp_path / "synthetic"
    file.write_bytes(b"fixture")
    seen = []

    def gateway(req):
        assert req.headers["Authorization"] == "Bearer " + KEY
        assert req.url.host == "workbuddy.taoofagi.com"
        if str(req.url) == wb.BASE + "verify":
            return httpx.Response(200, json=catalog(list(MODELS)))
        if str(req.url) == wb.BASE + "assets":
            return httpx.Response(
                200,
                json=dict(
                    id="uploaded",
                    size=len(req.content),
                    kind=req.headers["x-asset-kind"],
                    sha256=hashlib.sha256(req.content).hexdigest(),
                ),
            )
        assert str(req.url) == wb.BASE + "quotes"
        data = json.loads(req.content)
        assert str(tmp_path) not in req.content.decode()
        code = data["modelCode"]
        assert data["operation"] == MODELS[code]["operation"]
        assert data["assets"] == [
            dict(slot=v["slot"], assetId="uploaded") for v in MODELS[code]["asset_slots"]
        ]
        seen.append(code)
        return httpx.Response(200, json={**quote(data["operation"]), "billing": {"mode": "actual_cost_v1"}})

    with httpx.Client(transport=httpx.MockTransport(gateway)) as net:
        provider = wb.WorkBuddy(net, lambda: KEY)
        for code, model in MODELS.items():
            files = {}
            refs = []
            for i, slot in enumerate(model["asset_slots"]):
                ref = "local" + str(i)
                files[ref] = dict(
                    path=file,
                    mime=slot["kind"] + "/fixture",
                    size=7,
                    sha256=hashlib.sha256(b"fixture").hexdigest(),
                )
                refs.append(dict(slot=slot["slot"], assetId=ref))
            provider.quote(
                model["operation"], dict(modelCode=code, assets=refs, parameters={}), {"by_id": files}, code
            )
    assert set(seen) == set(MODELS)


def test_speech_integrity_and_no_rh_dependency(service):
    service.connections.put("workbuddy", KEY)
    service.connections.remove("runninghub")
    service.connections.remove("volcengine")

    def respond(req):
        assert req.url.host == "workbuddy.taoofagi.com"
        endpoint = req.url.path.split("/")[-1]
        if endpoint == "verify":
            return httpx.Response(200, json=catalog([]))
        if endpoint == "assets":
            return httpx.Response(
                200,
                json=dict(
                    id="uploaded",
                    kind="audio",
                    size=len(req.content),
                    sha256=hashlib.sha256(req.content).hexdigest(),
                ),
            )
        assert endpoint == "quotes" and len(json.loads(req.content)["text"]) == 900
        return httpx.Response(
            200,
            json={
                **quote("speech_align"),
                "billing": {"mode": "speech_actual_v1", "durationSeconds": 1, "pointsPerMinute": "0.50"},
            },
        )

    service.network = httpx.MockTransport(respond)
    q = service.quote(
        "user", "speech_align", audioAssetId=service.recording, text="中" * 900, requestId="speech"
    )
    assert q["workbuddy"] and not q["usesTemporaryUpload"] and q["billing"]["pointsPerMinute"] == "0.5"
    site = wb.WorkBuddy(None, None)
    spec = dict(operation="speech_align", site_quote={"source_sha256": "a" * 64})
    data = dict(
        id="job",
        status="succeeded",
        operation="speech_align",
        result=dict(
            speech=dict(
                schema="speech-analysis-v1",
                source_sha256="b" * 64,
                duration_seconds=1,
                text="文",
                segments=[dict(text="文", start=0, end=1, words=[])],
            )
        ),
    )
    with pytest.raises(Notice):
        site.receipt(spec, data)


def wait_job(service, job, ready):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        row = service.get_job("user", job["id"])
        if ready(row):
            return row
        time.sleep(0.1)
    raise AssertionError("timeout")


def test_hold_requires_exact_separate_consent(service):
    service.connections.put("workbuddy", KEY)
    blob = Path(service._file("user", service.recording)["path"]).read_bytes()
    confirmed = []

    def mock(req):
        assert req.url.host == "workbuddy.taoofagi.com"
        path = req.url.path.split("/")[-1]
        if path == "verify":
            return httpx.Response(200, json=catalog([]))
        if path == "voices":
            return httpx.Response(200, json={"voices": [dict(id="voice", name="演示")]})
        if path == "quotes":
            return httpx.Response(200, json=quote("tts"))
        if path == "content":
            return httpx.Response(200, content=blob)
        if path == "confirm-billing":
            confirmed.append(json.loads(req.content))
        bill = dict(
            mode="actual_cost_v1",
            reservedPoints="1",
            finalPoints="2",
            status="captured" if confirmed else "awaiting_confirmation",
        )
        return httpx.Response(
            200,
            json=dict(
                id="remote",
                operation="tts",
                status="succeeded",
                result=dict(billing=bill, assetId="output", sha256=hashlib.sha256(blob).hexdigest()),
            ),
        )

    service.network = httpx.MockTransport(mock)
    service.verify_workbuddy("user", service.connections.revision("workbuddy"))
    qt = service.quote("user", "tts", requestId="quote", voiceId="voice", text="测试")
    job = service.submit_job("user", qt["id"], "1", "approved")
    wait_job(service, job, lambda v: (v.get("result") or {}).get("billing"))
    with pytest.raises(CloudMediaError):
        service.confirm_billing("user", job["id"], "1")
    assert not confirmed
    service.confirm_billing("user", job["id"], "2.00")
    final = wait_job(service, job, lambda v: v["status"] != "running")
    assert final["status"] == "succeeded" and final["result"]["billing"]["status"] == "captured"
    assert confirmed == [{"acceptedPoints": "2"}]
    with pytest.raises(CloudMediaError):
        service.confirm_billing("user", job["id"], "2")


def test_reserved_result_is_not_downloaded_until_settled():
    provider = wb.WorkBuddy(None, None)
    row = provider.receipt(
        {"operation": "photo_avatar"},
        {
            "id": "reserved",
            "operation": "photo_avatar",
            "status": "succeeded",
            "result": {"billing": {"status": "reserved", "mode": "actual_cost_v1"}},
        },
    )
    assert row["settling"] and "siteAsset" not in row


def estimate_with_table(service, table, *, seconds=10, subtitles=True, direct=False):
    from superip.workflow_execution_estimates import estimate_points

    service.connections.put("workbuddy", KEY)
    if direct:
        service.connections.put("runninghub", "demo")
        service.connections.direct("runninghub", service.connections.revision("runninghub"), True)

    def net(req):
        assert req.method == "GET" and str(req.url) == wb.BASE + "verify"
        return httpx.Response(200, json={**catalog(["rh-indextts2"]), "photoAvatarEstimates": table})

    service.network = httpx.MockTransport(net)
    caps = service.estimate_capabilities("user")
    preset = dict(
        options=dict(narration={}, avatar={"quality": "advanced"}, subtitles={"enabled": subtitles}),
        asset_refs={"avatar": {"kind": "avatar_image"}},
    )
    return estimate_points(
        caps, preset, "配音", seconds, {}, "cloud", 1, speech_quote={"points": "0" if direct else "7.20"}
    )


def test_production_photo_minimum_and_captions(service):
    total, stages, limits = estimate_with_table(service, ["70.00"] * 100)
    assert total == {"min": "77.30", "max": "77.36"}
    assert limits["avatar"] == "70.00"
    assert limits["captions"] == "0.16"
    assert [s["kind"] for s in stages] == ["narration", "avatar", "captions", "edit", "cover"]


def test_photo_tier_boundary_and_no_subtitles(service):
    table = [str(n) for n in range(1, 61)] + [str(n - 60) for n in range(61, 101)]
    total, _, limits = estimate_with_table(service, table, seconds=60, subtitles=False)
    assert total == {"min": "8.20", "max": "67.20"}
    assert "captions" not in limits


@pytest.mark.parametrize("table", [None, [], ["1"] * 99, ["1"] * 99 + ["-10"], ["1"] * 99 + ["NaN"]])
def test_partial_photo_pricing_never_falls_back_to_seconds(service, table):
    from superip.workflow_execution_estimates import EstimateUnavailable

    with pytest.raises(EstimateUnavailable):
        estimate_with_table(service, table)


def test_direct_photo_override_not_priced_as_workbuddy(service):
    total, _, _ = estimate_with_table(service, ["70.00"] * 100, direct=True, subtitles=False)
    assert total == {"min": "0.00", "max": "0.00"}
