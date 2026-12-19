"""End-to-end from a real MP4 and local pictures to a reusable media job.

Only RunningHub's HTTPS boundary is replaced. The isolated app retains its normal
private key store, quote journal, worker, media probes, FFmpeg and result importer.
"""

from collections import Counter
import json
import subprocess
import time

from fastapi.testclient import TestClient
import httpx
from PIL import Image

from superip.app import create_app
from superip.community_runtime.generation_catalog import MODELS
from superip.remix_generation import RemixGeneration
from superip.replica import initial


def movie(path, color, audio):
    args = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=320x320:d=3",
    ]
    if audio:
        args.extend(
            ["-f", "lavfi", "-i", "sine=frequency=441:duration=3", "-c:a", "aac"]
        )
    subprocess.run([*args, "-c:v", "libx264", "-threads", "1", str(path)], check=True)
    return path.read_bytes()


def response(r):
    assert r.status_code == 200, r.text[:600]
    return r.json()


def test_generation_to_media_journal(tmp_path, monkeypatch):
    video = tmp_path / "source.mp4"
    original = movie(video, "blue", False)
    outputs = {
        "viral_edit": movie(tmp_path / "one.mp4", "red", True),
        "viral_story": movie(tmp_path / "two.mp4", "green", True),
        "viral_max": movie(tmp_path / "three.mp4", "magenta", False),
    }
    image = tmp_path / "product.png"
    Image.new("RGB", (512, 512), "cyan").save(image)
    calls = Counter()
    downloads = "https://rh-images.xiaoyaoyou.com/"

    def network(req):
        if req.method == "GET":
            assert str(req.url) == downloads + recipe + ".mp4"
            calls["download"] += 1
            return httpx.Response(
                200, content=outputs[recipe], headers={"Content-Type": "video/mp4"}
            )
        assert req.url.host == "www.runninghub.cn" and req.method == "POST"
        assert req.headers["authorization"] == "Bearer test-only-runninghub"
        if req.url.path == "/openapi/v2/media/upload/binary":
            calls["upload"] += 1
            blob = req.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            name = "product.png" if blob == image.read_bytes() else "source.mp4"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "download_url": downloads + "input/" + name,
                        "fileName": name,
                        "size": len(blob),
                    }
                },
            )
        if req.url.path == "/openapi/v2/query":
            calls["poll"] += 1
            assert json.loads(req.content) == {"taskId": recipe}
            return httpx.Response(
                200,
                json={
                    "taskId": recipe,
                    "status": "SUCCESS",
                    "results": [{"url": downloads + recipe + ".mp4"}],
                },
            )
        assert req.url.path == MODELS[code]["endpoint"]
        assert "春日试饮" in json.dumps(
            json.loads(req.content)["nodeInfoList"], ensure_ascii=False
        )
        calls["submit"] += 1
        return httpx.Response(200, json={"taskId": recipe})

    # Drive the same pending batches explicitly through recover, without a second poller.
    monkeypatch.setattr(RemixGeneration, "start", lambda self: None)
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:34720") as client:
        app.state.cloud_media.network = httpx.MockTransport(network)
        app.state.community_store.put("runninghub", "test-only-runninghub")
        owner = "local-creator"
        with app.state.store.transaction() as db:
            for uid, kind, path, table in [
                ("reference", "reference_video", video, "media_assets"),
                ("picture", "image", image, "production_assets"),
            ]:
                data = dict(id=uid, kind=kind, path=str(path), name=path.name)
                db.execute(
                    f"INSERT INTO {table} VALUES(?,?,?)", (uid, owner, json.dumps(data))
                )

        for recipe, code in [
            ("viral_edit", "rh-multimodal-video"),
            ("viral_story", "rh-shortdrama-reference"),
            ("viral_max", "rh-multiref-video"),
        ]:
            calls.clear()
            params = dict(
                request_id=recipe, brief="春日试饮", scenario="viral", recipe=recipe
            )
            if recipe != "viral_max":
                params["reference_asset_id"] = "reference"
            job = response(client.post("/api/remix/jobs", json=params))["job"]
            url = "/api/remix/jobs/" + job["id"]
            draft = initial("viral", recipe)["draft"]
            draft.update(
                duration_seconds=3,
                script="春日试饮",
                sound="silent" if recipe == "viral_story" else "generated",
            )
            draft["direction"]["authorized"] = True
            draft["roles"]["products"] = ["picture"]
            saved = response(
                client.put(
                    url + "/scenario",
                    json={"expected_version": job["version"], "draft": draft},
                )
            )["job"]
            batch = response(
                client.post(
                    url + "/scenario/quotes",
                    json={
                        "request_id": "quote-" + recipe,
                        "expected_version": saved["version"],
                    },
                )
            )["batch"]
            assert batch["status"] == "quoted" and not calls
            submit = {
                "batch_id": batch["id"],
                "accepted_points": batch["quote"]["points"],
            }
            submitted = response(client.post(url + "/generation/submit", json=submit))
            assert submitted["batch"]["status"] == "queued"
            # Retrying confirmation and recovering a running task must not duplicate submission.
            assert (
                response(client.post(url + "/generation/submit", json=submit))["batch"][
                    "id"
                ]
                == batch["id"]
            )

            def recover():
                return response(
                    client.post(
                        url + "/generation/recover", json={"batch_id": batch["id"]}
                    )
                )["batch"]

            deadline = time.monotonic() + 90
            result = recover()
            while (
                result["status"] in {"running", "queued"}
                and time.monotonic() < deadline
            ):
                time.sleep(0.25)
                result = recover()
            assert result["status"] == "succeeded", (result, calls)
            assert recover()["status"] == "succeeded"
            assert result["shots"][0]["job_id"]
            assert calls == Counter(
                upload=1 if recipe == "viral_max" else 2, submit=1, poll=1, download=1
            )
            shot = client.get(result["shots"][0]["file_url"])
            assert (
                shot.status_code == 200
                and shot.content == outputs[recipe]
                and shot.content != original
            )
            current = response(client.get(url))["job"]
            selection = {
                "expected_version": current["version"],
                "batch_id": batch["id"],
            }
            selected = response(client.post(url + "/scenario/select", json=selection))[
                "job"
            ]
            assert (
                selected["status"] == "succeeded"
                and selected["replica"]["selected_batch_id"] == batch["id"]
            )
            assert selected["output_info"]["has_audio"] == (recipe == "viral_edit")
            assert (
                response(client.post(url + "/scenario/select", json=selection))["job"][
                    "version"
                ]
                == selected["version"]
            )
            clip = client.get(selected["file_url"])
            assert clip.status_code == 200 and clip.content
            assert (
                client.post(
                    url + "/materials", json={"expected_version": current["version"]}
                ).status_code
                == 409
            )
            version = {"expected_version": selected["version"]}
            if recipe == "viral_story":
                # One failed copy must leave the source intact and no partial media job.
                from superip import remix

                with monkeypatch.context() as patch:
                    config = remix.load_config(app.state.store, owner)
                    patch.setattr(
                        remix,
                        "load_config",
                        lambda *args: {
                            **config,
                            "ffmpeg": str(tmp_path / "missing" / "ffmpeg"),
                        },
                    )
                    rejected = client.post(url + "/materials", json=version)
                    assert rejected.status_code == 400
                    assert rejected.json()["error"]["code"] == "silent_track_failed"
                assert len(response(client.get("/api/media/jobs"))["items"]) == 1
                assert client.get(selected["file_url"]).content == clip.content
            media = response(client.post(url + "/materials", json=version))["job"]
            assert (
                media["origin"] == "reference_adaptation"
                and media["status"] == "succeeded"
            )
            # Verify the immutable selection after a real handoff. Only insert local test receipts;
            # no call to platform or publishing endpoints is allowed here.
            assert "_viral_origin" not in media
            raw = app.state.store.one(
                "SELECT value FROM media_jobs WHERE id=? AND user_id=?",
                (media["id"], owner),
            )
            origin = json.loads(raw["value"])["_viral_origin"]
            assert (
                origin["batch"] == batch["id"]
                and origin["recipe"] == recipe
                and origin["revision"] >= 1
            )
            at = "2025-10-02T01:00:00+00:00"
            work_id = str(7150011234000000000 + list(outputs).index(recipe))
            post_url = "https://www.douyin.com/video/" + work_id
            post = dict(
                platform="douyin",
                work_id=work_id,
                published_at=at,
                account_id="local-test",
                title="门店测试",
            )
            with app.state.store.transaction() as db:
                db.execute(
                    "INSERT INTO publishing_batches VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        recipe,
                        owner,
                        recipe,
                        "test",
                        "published",
                        1,
                        json.dumps({"media_job_id": media["id"]}),
                        at,
                        at,
                    ),
                )
                db.execute(
                    "INSERT INTO publishing_targets VALUES(?,?,?,?,?)",
                    (recipe, recipe, owner, "published", json.dumps(post)),
                )
            app.state.leads.put(
                owner,
                "lead",
                dict(
                    id="l-" + recipe,
                    platform="douyin",
                    source="本人作品",
                    work=post_url,
                    stage="成交",
                    intent="高意向",
                    created_at=at,
                ),
            )
            works = response(
                client.get(
                    "/api/acquisition/attribution", headers={"X-Lead-Workspace": "1"}
                )
            )["works"]
            record = next(w for w in works if w["work"] == post_url)
            assert record["confirmed"] == record["deals"] == 1
            assert record["batch"] == batch["id"] and record["recipe"] == recipe
            assert media["script"] == "春日试饮"
            assert (
                response(client.post(url + "/materials", json=version))["job"]["id"]
                == media["id"]
            )
            assert (
                response(client.get("/api/media/jobs/" + media["id"]))["job"]["id"]
                == media["id"]
            )
            archived = client.get("/api/media/jobs/" + media["id"] + "/file")
            assert archived.status_code == 200 and archived.content
            saved = tmp_path / f"{recipe}-local.mp4"
            saved.write_bytes(archived.content)
            streams = json.loads(
                subprocess.run(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-show_entries",
                        "stream=codec_type,duration",
                        "-of",
                        "json",
                        str(saved),
                    ],
                    check=True,
                    capture_output=True,
                ).stdout
            )["streams"]
            assert len(streams) == 2
            assert {stream["codec_type"] for stream in streams} == {"video", "audio"}
            for stream in streams:
                assert abs(float(stream["duration"]) - 3) < 0.06
            pcm = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(saved),
                    "-map",
                    "0:a:0",
                    "-f",
                    "s16le",
                    "-ac",
                    "1",
                    "-",
                ],
                check=True,
                capture_output=True,
            ).stdout
            assert len(pcm) > 0 and any(pcm) == (recipe == "viral_edit")
            assert (archived.content == clip.content) == (recipe == "viral_edit")
            assert (
                len(response(client.get("/api/media/jobs"))["items"])
                == list(outputs).index(recipe) + 1
            )
            assert client.get(selected["file_url"]).content == clip.content
            assert calls["submit"] == 1
