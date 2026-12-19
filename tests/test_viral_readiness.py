"""Offline tests for the local RunningHub preflight and result probe."""

import json
import shutil
import socket
import sqlite3
import subprocess
from contextlib import closing

from PIL import Image
import pytest

from tools import verify_viral_readiness as checks


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SIP_COMMUNITY_HOME", str(tmp_path))
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("external request"))
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: pytest.fail("external request"))


@pytest.fixture
def picture(tmp_path):
    jpg = tmp_path / "不得显示的客户名称.jpg"
    Image.new("RGB", (64, 48), "teal").save(jpg)
    return str(jpg)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "本地测试参考片.mp4"
    subprocess.run(
        [
            shutil.which("ffmpeg") or "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=96x64:d=3:r=12",
            "-an",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
        timeout=45,
    )
    return str(path)


def invoke(capsys, *params, rc=0):
    assert checks.main(list(params)) == rc
    output = capsys.readouterr().out
    for forbidden in ["不得显示的客户名称", "本地测试参考片", "private-test-credential", "not-for-report"]:
        assert forbidden not in output
    data = json.loads(output)
    assert data["online"] == "not_tested"
    assert all(not r["provider_verified"] for r in data["routes"])
    assert all(x is None for x in data["review"].values())
    return data


def test_all_routes_have_real_slots_and_share_photo_roles(capsys, video, picture):
    data = invoke(
        capsys,
        "--video",
        video,
        "--seconds",
        "2",
        "--start",
        "1",
        "--product",
        picture,
        "--outfit",
        picture,
        "--check-config",
    )
    assert data["configuration"]["state"] == "missing"
    edit, story, multi = data["routes"]
    assert edit["slots"] == {"videoUrl": 1, "imageUrls": 2}
    assert story["slots"] == {"videoUrls": 1, "imageUrls": 2}
    assert multi["slots"] == {"imageUrls": 2}
    assert [img["role"] for img in multi["images"]] == ["images", "products"]
    assert edit["source"]["seconds"] == 3
    assert "source" not in multi and "start" not in multi


def test_result_is_checked_without_modifying_files(capsys, picture, video, tmp_path):
    inputs = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    options = ("--recipe", "viral_max", "--product", picture, "--result", video)
    data = invoke(capsys, *options, "--seconds", "3")
    assert "configuration" not in data
    assert data["routes"][0]["result"] == {"width": 96, "height": 64, "seconds": 3, "has_audio": False}
    assert "时长" in invoke(capsys, *options, "--seconds", "5", rc=1)["routes"][0]["issue"]
    assert inputs == {f.name: f.read_bytes() for f in tmp_path.iterdir()}


@pytest.mark.parametrize(
    ("recipe", "opts"),
    [
        ("viral_edit", ["--start", "nan"]),
        ("viral_story", ["--start", "-1"]),
        ("viral_max", ["--seconds", "31"]),
        ("viral_edit", ["--seconds", "0"]),
        ("viral_edit", []),
        ("viral_story", []),
        ("viral_max", ["--video", "missing"]),
        ("viral_edit", ["--video", "https://example.invalid/private"]),
        ("viral_edit", ["--video", "//example.invalid/share"]),
    ],
)
def test_reject_out_of_bounds_and_missing_roles(capsys, recipe, opts, picture):
    invoke(capsys, "--recipe", recipe, "--outfit", picture, *opts, rc=1)


def test_trim_out_of_range(capsys, picture, video):
    report = invoke(
        capsys,
        "--recipe",
        "viral_story",
        "--product",
        picture,
        "--video",
        video,
        "--start",
        "1.2",
        "--seconds",
        "2",
        rc=1,
    )
    assert "超出" in report["routes"][0]["issue"]


def test_images_and_tools(capsys, tmp_path, monkeypatch):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"unreadable")
    options = ("--recipe", "viral_max", "--person", str(bad))
    assert "图片" in invoke(capsys, *options, rc=1)["routes"][0]["issue"]
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert "ffmpeg" in invoke(capsys, *options, rc=1)["routes"][0]["issue"]


def test_duplicate_in_same_role(capsys, picture):
    record = invoke(capsys, "--recipe", "viral_max", "--person", picture, "--person", picture, rc=1)
    assert "重复" in record["routes"][0]["issue"]


def test_catalog_drift(monkeypatch):
    model = checks.MODELS["rh-multimodal-video"]
    monkeypatch.setitem(model, "nodes", [n for n in model["nodes"] if not n[2].startswith("a:videoUrl:")])
    with pytest.raises(checks.CheckFailed, match="videoUrl"):
        checks.inspect_contract("viral_edit", 5, 2)


@pytest.mark.parametrize(
    ("relay", "direct_revision", "expected"),
    [
        (False, None, "runninghub"),
        (True, None, "workbuddy"),
        (True, "not-for-report", "runninghub"),
        (True, "outdated", "workbuddy"),
    ],
)
def test_config_readonly_and_never_select_key(tmp_path, monkeypatch, relay, direct_revision, expected):
    path = tmp_path / "workbench.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE connections(service TEXT PRIMARY KEY,revision TEXT,value BLOB);
            CREATE TABLE direct_services(service TEXT PRIMARY KEY,revision TEXT);
            INSERT INTO connections VALUES('runninghub','not-for-report','private-test-credential');
        """)
        if relay:
            db.execute("INSERT INTO connections VALUES('workbuddy','not-for-report','private-test-credential')")
        if direct_revision:
            db.execute("INSERT INTO direct_services VALUES('runninghub',?)", (direct_revision,))
        db.commit()

    before = path.read_bytes()
    connect = sqlite3.connect

    def reader(*args, **kw):
        assert "mode=ro&immutable=1" in args[0]
        db = connect(*args, **kw)
        db.set_authorizer(
            lambda op, table, col, *_: sqlite3.SQLITE_DENY
            if op == sqlite3.SQLITE_READ and col == "value"
            else sqlite3.SQLITE_OK
        )
        return db

    monkeypatch.setattr(sqlite3, "connect", reader)
    data = checks.connection_info()
    assert data == {"state": "checked", "runninghub": True, "workbuddy": relay, "route": expected}
    assert path.read_bytes() == before
    assert len(list(tmp_path.iterdir())) == 1
    path.with_name(path.name + "-wal").write_bytes(b"pending")
    assert checks.connection_info() == {"state": "pending_writes"}
