"""Isolation tests for the three viral recipes. No remote model is contacted."""

from collections import Counter
import json
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest
from pydantic import ValidationError

from superip.app import create_app
from superip.cloud_media import CloudMediaError
from superip.community_runtime.rh_contract import build_payload
from superip.replica import initial
from superip.replica_contract import RECIPES, ScenarioDraft, compile_prompt, draft_rules
from superip.remix import RemixInput
from superip.task_history import task_overview
from superip.viral_contract import VIRAL_RECIPES


def sample(recipe):
    draft = initial("viral", recipe)["draft"]
    draft["duration_seconds"] = 2
    draft["roles"].update(people=["face"], images=["shirt"], products=["shirt"], store=["wall"])
    direction = draft["direction"]
    direction.update(
        authorized=True,
        preserve="保留右侧人物",
        goal="解释面料",
        cta="留言咨询尺码",
        beats=[
            dict(start=0, end=1, visual="展示版型", line="看看细节"),
            dict(start=1, end=2, visual="展示领口"),
        ],
    )
    if recipe != "viral_max":
        draft["start_seconds"] = 1
        draft["roles"]["audio"] = ["sound"]
        direction["marks"] = [
            dict(time=1.5, x=0.2, y=0.8, role="people", description="左侧讲解员"),
            dict(time=2, x=0.2, y=0.6, role="images", description="换上衣"),
            dict(time=2.5, x=0.7, y=0.3, role="keep", description="杯子"),
        ]
    return draft


def response(r):
    assert r.status_code == 200, r.text[:500]
    return r.json()


def test_real_clip_and_quote_without_paid_dispatch(tmp_path, monkeypatch):
    def deny(request):
        raise AssertionError("offline only")

    app = create_app()
    user = "local-creator"
    with TestClient(app, base_url="http://127.0.0.1:34720") as client:
        generation = app.state.remix_generation
        assert generation.shutdown()
        app.state.cloud_media.network = httpx.MockTransport(deny)
        base = "/api/remix/jobs"
        capabilities = response(client.get("/api/remix/scenarios/capabilities"))["recipes"]
        assert {r["id"] for r in capabilities if "viral" in r["scenes"]} == set(VIRAL_RECIPES)
        # Actual MP4 import and clip. Both file kinds cross the ordinary snapshot/quote path.
        video = tmp_path / "demo.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=320x320:d=4",
                "-c:v",
                "libx264",
                "-threads",
                "1",
                str(video),
            ],
            check=True,
        )
        audio = tmp_path / "audio.wav"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=2",
                str(audio),
            ],
            check=True,
        )
        with app.state.store.transaction() as db:
            for uid, kind, path in [("video", "reference_video", video), ("sound", "reference_audio", audio)]:
                data = dict(id=uid, kind=kind, name=path.name, path=str(path))
                db.execute("INSERT INTO media_assets VALUES(?,?,?)", (uid, user, json.dumps(data)))
            for uid, color in [("face", "blue"), ("shirt", "green"), ("wall", "red")]:
                path = tmp_path / (uid + ".png")
                Image.new("RGB", (512, 512), color).save(path)
                data = dict(id=uid, kind="image", name=path.name, path=str(path))
                db.execute("INSERT INTO production_assets VALUES(?,?,?)", (uid, user, json.dumps(data)))

        for recipe, spec in VIRAL_RECIPES.items():
            body = dict(scenario="viral", recipe=recipe, brief="服装", request_id=recipe)
            if spec["reference"]:
                body["reference_asset_id"] = "video"
            job = response(client.post(base, json=body))["job"]
            jid = job["id"]
            assert response(client.post(base, json=body))["job"]["id"] == jid
            assert client.post(base, json={**body, "brief": "other"}).status_code == 409
            assert job["title"] == "爆款视频复刻"
            assert len(job["frames"]) == (6 if spec["reference"] else 0)
            url = f"{base}/{jid}"
            endpoint = url + "/scenario"
            assert (
                client.post(
                    endpoint + "/quotes", json=dict(expected_version=1, request_id="unauthorized")
                ).status_code
                == 409
            )
            draft = sample(recipe)
            saved = response(client.put(endpoint, json=dict(expected_version=1, draft=draft)))["job"]
            assert saved["version"] == 2
            assert (
                response(client.put(endpoint, json=dict(expected_version=2, draft=draft)))["job"]["version"]
                == 2
            )
            assert client.put(endpoint, json=dict(expected_version=1, draft=draft)).status_code == 409
            assert response(client.get(url))["job"]["replica"]["draft"]["direction"]["authorized"]
            assert response(client.get(base + "?scenario=viral"))["items"][0]["id"] == jid
            # Exercise the real direct provider validation and frozen-input preparation
            # without enabling any worker or HTTP requests.
            monkeypatch.setattr(
                app.state.community_store, "route", lambda service: (service, "test-revision")
            )
            quote_input = dict(expected_version=2, request_id="quote-" + recipe)
            state = response(client.post(endpoint + "/quotes", json=quote_input))
            batch = state["batch"]
            assert batch["status"] == "quoted" and batch["model_code"] == spec["model"]
            assert response(client.post(endpoint + "/quotes", json=quote_input))["batch"]["id"] == batch["id"]
            assert (
                client.post(
                    url + "/generation/submit", json=dict(batch_id=batch["id"], accepted_points="1")
                ).status_code
                == 409
            )
            stored = generation._load(user, jid, batch["id"])
            assert not stored.get("confirmed_at")
            shot = stored["shots"][0]
            assert shot["parameters"]["prompt"] == shot["prompt"]
            assert shot["parameters"]["duration"] == 2
            assert "图2：要穿着的服装" in shot["prompt"] and "图3：要展示的商品" in shot["prompt"]
            assert "留言咨询尺码" in shot["prompt"]
            if spec["reference"]:
                assert "0.500秒" in shot["prompt"] and "保留此处主体" in shot["prompt"]
                assert Path(stored["_scenario"]["reference_path"]).is_file()
            else:
                assert stored["_scenario"]["reference_path"] is None
            assert (
                Counter(item["slot"] for item in shot["_assets"])
                == {
                    "viral_edit": {"imageUrls": 4, "audioUrls": 1, "videoUrl": 1},
                    "viral_story": {"imageUrls": 4, "audioUrls": 1, "videoUrls": 1},
                    "viral_max": {"imageUrls": 4},
                }[recipe]
            )
            photos = [item for item in shot["_assets"] if item["slot"] == "imageUrls"]
            assert photos[1]["_source"]["sha256"] == photos[2]["_source"]["sha256"]
            assert photos[1]["asset_id"] != photos[2]["asset_id"]
            assert client.get(url + "/generation").status_code == 200
            assert (
                client.post(
                    endpoint + "/select", json=dict(expected_version=3, batch_id=batch["id"])
                ).status_code
                == 409
            )
            assert not generation.pending(user, jid)
            # Render the provider-specific request using inert upload responses.
            # A given image can occupy two slots even if storage deduplicates its bytes.
            uploaded = {}
            for asset in shot["_assets"]:
                file_name = asset["asset_id"] + ".test"
                uploaded.setdefault(asset["slot"], []).append(
                    {"download_url": "https://example.invalid/input/" + file_name, "fileName": file_name}
                )
            _, request = build_payload(spec["model"], shot, uploaded)
            nodes = {r["nodeId"]: r["fieldValue"] for r in request["nodeInfoList"]}
            prompt_id, duration_id, image_ids, video_id = {
                "viral_edit": ("263", "259", ["51", "49", "50", "43"], "27"),
                "viral_story": ("49", "27", ["6", "35", "36", "37"], "161"),
                "viral_max": ("138", "132", ["137", "139", "142", "147"], None),
            }[recipe]
            assert nodes[prompt_id] == shot["prompt"]
            assert nodes[duration_id] == "2"
            for image_id, photo in zip(image_ids, photos, strict=True):
                assert nodes[image_id].endswith(photo["asset_id"] + ".test")
            if video_id:
                assert nodes[video_id] == shot["_assets"][-1]["asset_id"] + ".test"
            if recipe == "viral_story":
                # The job now points to B. A retry of A must never expose B for confirmation.
                request_b = {"request_id": "newer-quote", "expected_version": state["job_version"]}
                next_state = response(client.post(endpoint + "/quotes", json=request_b))
                newer = next_state["batch"]
                assert newer["request_id"] == request_b["request_id"] and newer["id"] != batch["id"]
                stale = client.post(endpoint + "/quotes", json=quote_input)
                assert stale.status_code == 409 and stale.json()["error"]["code"] == "plan_changed"
                assert (
                    response(client.post(endpoint + "/quotes", json=request_b))["batch"]["id"] == newer["id"]
                )
                # Same id, but the plan changed after the original quote.
                changed = {**draft, "instructions": "新的画面要求"}
                response(
                    client.put(
                        endpoint, json={"expected_version": next_state["job_version"], "draft": changed}
                    )
                )
                stale = client.post(endpoint + "/quotes", json=request_b)
                assert stale.status_code == 409 and stale.json()["error"]["code"] == "plan_changed"
                history = response(client.get(url + "/generation"))["history"]
                assert len(history) == 2 and all(not h["plan_current"] for h in history)
            if recipe == "viral_max":
                # The inactive generation worker cannot submit a real request.
                with pytest.raises(CloudMediaError) as foreign:
                    generation._owned("other-user", jid)
                assert foreign.value.status == 404
                Image.new("RGB", (512, 512), "yellow").save(tmp_path / "wall.png")
                assert (
                    client.post(
                        url + "/generation/submit",
                        json=dict(batch_id=batch["id"], accepted_points=batch["quote"]["points"]),
                    ).status_code
                    == 409
                )
                assert generation._load(user, jid, batch["id"])["status"] == "quoted"
        assert (
            len([r for r in task_overview(app.state.store, user)["items"] if r["source"] == "replica"]) == 3
        )


@pytest.mark.parametrize(
    "scenario,recipe",
    [(scenario, key) for key, spec in RECIPES.items() for scenario in spec["scenes"] if scenario != "viral"],
)
def test_existing_recipe_fingerprint(scenario, recipe):
    raw = initial(scenario, recipe)["draft"]
    assert set(raw) == {
        "recipe",
        "roles",
        "start_seconds",
        "duration_seconds",
        "script",
        "instructions",
        "facts",
        "sound",
        "parameters",
    }
    assert ScenarioDraft.model_validate(raw).model_dump() == raw
    with pytest.raises(CloudMediaError) as err:
        draft_rules(scenario, ScenarioDraft(**raw, direction={}))
    assert err.value.code == "unsupported_direction"


@pytest.mark.parametrize("recipe", list(VIRAL_RECIPES))
def test_can_save_empty_viral_draft_before_auth_and_no_cross_scene(recipe):
    draft = ScenarioDraft.model_validate(initial("viral", recipe)["draft"])
    draft_rules("viral", draft)
    with pytest.raises(CloudMediaError) as err:
        draft_rules("viral", draft, complete=True)
    assert err.value.code == "authorization_required"
    with pytest.raises(CloudMediaError) as err:
        draft_rules("commerce", draft)
    assert err.value.code == "unsupported_recipe"


@pytest.mark.parametrize(
    "recipe,asset", [("viral_edit", None), ("viral_story", None), ("viral_max", "video")]
)
def test_import_rejects_incompatible_video(recipe, asset):
    with pytest.raises(ValidationError):
        RemixInput(scenario="viral", recipe=recipe, reference_asset_id=asset, brief="测试")


@pytest.mark.parametrize(
    "field,values",
    [
        ("marks", [{"time": 1, "role": "products", "x": -0.01, "y": 0.5}]),
        ("marks", [{"time": 1, "role": "keep", "x": 0.5, "y": 1.1}]),
        ("marks", [{"time": 1, "role": "other", "x": 0.5, "y": 0.5}]),
        ("marks", [{"time": float("nan"), "role": "keep", "x": 0.3, "y": 0.5}]),
        ("marks", [{"time": 1, "role": "keep", "x": 0.5, "y": 0.5}] * 13),
        ("beats", [{"start": 0, "end": 1, "visual": "x"}] * 13),
        ("beats", [{"start": 0, "end": 1, "visual": "x" * 601}]),
        ("authorized", "yes"),
        ("goal", "x" * 301),
        ("preserve", "x" * 1001),
    ],
)
def test_invalid_draft_shape(field, values):
    raw = sample("viral_edit")
    raw["direction"][field] = values
    with pytest.raises(ValidationError):
        ScenarioDraft.model_validate(raw)


@pytest.mark.parametrize(
    "recipe,edit,code",
    [
        ("viral_edit", lambda d: d["direction"]["marks"][0].update(time=0.999), "invalid_mark_time"),
        ("viral_edit", lambda d: d["direction"]["marks"][1].update(time=3.01), "invalid_mark_time"),
        ("viral_edit", lambda d: d["roles"].update(people=[]), "mark_missing_asset"),
        ("viral_edit", lambda d: d["direction"]["beats"][1].update(start=0.8), "invalid_beat_time"),
        ("viral_story", lambda d: d["direction"]["beats"][0].update(end=0), "invalid_beat_time"),
        ("viral_story", lambda d: d["direction"]["beats"][1].update(end=2.1), "invalid_beat_time"),
        ("viral_story", lambda d: d["direction"]["beats"][1].update(visual=" "), "empty_beat"),
        ("viral_story", lambda d: d["roles"].update(products=[]), "assets_required"),
        ("viral_edit", lambda d: d["roles"].update(store=["a", "b", "c", "d"]), "invalid_asset_count"),
        (
            "viral_max",
            lambda d: d["roles"].update(store=[], people=[], images=[], products=[]),
            "invalid_asset_count",
        ),
        (
            "viral_max",
            lambda d: d["direction"].update(marks=[dict(time=0.5, x=0.2, y=0.5, role="keep")]),
            "unsupported_mark",
        ),
    ],
)
def test_draft_may_be_incomplete_until_quote(recipe, edit, code):
    raw = sample(recipe)
    edit(raw)
    draft = ScenarioDraft.model_validate(raw)
    draft_rules("viral", draft)
    with pytest.raises(CloudMediaError) as err:
        draft_rules("viral", draft, complete=True)
    assert err.value.code == code


def test_reject_overlong_prompt_before_sending():
    raw = sample("viral_edit")
    raw["script"] = "字" * 8000
    with pytest.raises(CloudMediaError) as err:
        compile_prompt(ScenarioDraft.model_validate(raw), [{"kind": "image", "role": "people"}])
    assert err.value.code == "text_too_long"
