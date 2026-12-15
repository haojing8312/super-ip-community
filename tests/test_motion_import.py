"""Contract tests use a synthetic envelope. No identity or template bytes from a user."""

from pathlib import Path
import io
import json
import zipfile
import pytest

from superip.community_runtime import motion_packages as motion
from superip.tenant_binding import claim
from superip.media_runner import MediaFailure
from superip.editing_methods import resolve_harness_effect, list_effects


def envelope(template=605, release="1.0.0", extra=None, damaged=False):
    buffer = io.BytesIO()
    content = b"synthetic"
    files = {name: b"" for name in motion.ARCHIVE}
    files.update(
        {
            "motion.json": json.dumps(
                {
                    "format": "motiongit-template",
                    "specVersion": "1.0.0-rc.1",
                    "packageProfile": "personal-download-v1",
                }
            ).encode(),
            "assistant/guide.json": b'{"helperVersion":"1.0.0-rc.54"}',
            "assistant/motion.mjs": b"tamper" if damaged else b"fixture",
            "personal/motiongit.key.json": b"private-sentinel-never-expose",
            "personal/receipt.json": json.dumps(
                {
                    "releaseArchiveSha256": motion.sha(content),
                    "templateId": template,
                    "templateVersion": release,
                }
            ).encode(),
            "content/release.bin": content,
        }
    )
    if extra:
        files[extra] = b""
    with zipfile.ZipFile(buffer, "w") as zip:
        for name, value in files.items():
            zip.writestr(name, value)
    return buffer.getvalue()


class Tool:
    verified = True
    kind = "native-python-node/1"

    def __init__(self, root, raw, script, stop=None):
        self.script = Path(root) / "tool.mjs"
        self.script.write_bytes(script)
        self.helper_hash = motion.sha(script)

    def invoke(self, action, *args, **kwargs):
        assert action == "start"
        return {
            "verified": self.verified,
            "templateGuide": {"deliveryIdentity": {"releaseArchiveSha256": motion.sha(b"synthetic")}},
            "productionEntry": {"guide": "guide.json", "parameterSchema": "params.schema.json"},
        }

    def read(self, path):
        if path == "motion.json":
            return {
                "template": {"name": "已验证样本"},
                "runtime": {"hostProfile": self.kind},
                "output": {
                    "durationPolicy": "fit-voiceover",
                    "fps": {"num": 30, "den": 1},
                    "layouts": {"portrait": [1080, 1920], "landscape": [1920, 1080]},
                },
            }
        if path == "guide.json":
            return {
                "duration": {"min": 6, "max": 600},
                "materials": [{"role": "video.presenter", "required": True}],
            }
        return {}


@pytest.fixture
def data(tmp_path, monkeypatch):
    root = tmp_path / "community"
    claim(root, "https://community.invalid", 0)
    monkeypatch.setattr(motion, "_trust", lambda _: (motion.sha(b"fixture"), 7))
    monkeypatch.setattr(motion, "Official", Tool)
    return root


def test_dual_layout_catalog_frozen_versions_and_history(data):
    original = envelope()
    first = motion.install(data, original)
    assert not first["duplicate"]
    assert motion.install(data, original)["duplicate"]
    items = motion.catalog(data)
    assert {i["aspect"] for i in items} == {"portrait", "landscape"}
    assert all(i["modes"] == ["presenter"] and i["limits"]["min_seconds"] == 6 for i in items)
    assert len([i for i in list_effects(data) if i.get("imported")]) == 2
    assert "private-sentinel" not in json.dumps(motion.list_public(data))
    assert all(b"private-sentinel" not in f.read_bytes() for f in motion.vault(data).iterdir() if f.is_file())
    old = items[0]
    new = motion.install(data, envelope(release="1.1.0"))
    assert len(motion.catalog(data)) == 4
    assert new["revision"] != first["revision"]
    motion.set_visible(data, old["revision"], False)
    with pytest.raises(MediaFailure):
        resolve_harness_effect(old["id"], None, data)
    assert resolve_harness_effect(old["id"], old["revision"], data, new_task=False)["id"] == old["id"]
    with pytest.raises(MediaFailure):
        resolve_harness_effect(old["id"], new["revision"], data, new_task=False)
    motion.set_visible(data, old["revision"], True)
    assert resolve_harness_effect(old["id"], None, data)["package_version"] == "1.0.0"


@pytest.mark.parametrize(
    "raw", [b"", b"not-a-motion", envelope(extra="../evil"), envelope(damaged=True), envelope(615)]
)
def test_invalid_import_preserves_library(data, raw):
    motion.install(data, envelope())
    original = motion.list_public(data)
    with pytest.raises(MediaFailure):
        motion.install(data, raw)
    assert motion.list_public(data) == original


def test_signature_and_unknown_runtime_fail_closed(data, monkeypatch):
    monkeypatch.setattr(Tool, "verified", False)
    with pytest.raises(MediaFailure):
        motion.install(data, envelope())
    monkeypatch.setattr(Tool, "verified", True)
    monkeypatch.setattr(Tool, "kind", "future-native/5")
    with pytest.raises(MediaFailure):
        motion.install(data, envelope())
    assert not motion.catalog(data)


def test_reject_wrong_workspace_and_modified_package(data, tmp_path):
    raw = envelope()
    with pytest.raises(MediaFailure):
        motion.install(tmp_path / "unrelated", raw)
    rev = motion.install(data, raw)["revision"]
    item = motion.catalog(data)[0]
    f = motion.vault(data) / (rev + ".package")
    f.write_bytes(b"changed")
    with pytest.raises(MediaFailure):
        motion.PersonalRuntime(tmp_path, data, tmp_path, item, {}, None)
    assert motion.install(data, raw)["revision"] == rev
    assert motion.read_private(f) == raw


def test_only_verified_cleanup_receipt_is_recoverable(tmp_path):
    from superip.community_runtime.motion_packages import Official

    tool = Official.__new__(Official)
    tool.root = tmp_path
    instance = tmp_path / "instance"
    instance.mkdir()
    out = instance / "clip.mp4"
    out.write_bytes(b"fixture")
    args = ["--instance", instance, "render", "--out", "clip.mp4"]
    log = tmp_path / "browser" / "Default" / "chrome_debug.log"
    error = f"EBUSY: resource busy or locked, unlink '{log}'"
    assert not tool.recover_render_cleanup(error, args)
    Path(str(out) + ".json").write_text(
        json.dumps(
            {
                "output": str(out),
                "sha256": motion.sha(b"fixture"),
                "source": {"releaseArchiveSha256": "a" * 64},
                "status": "rendered",
            }
        )
    )
    assert tool.recover_render_cleanup(error, args)["status"] == "rendered"
    assert not tool.recover_render_cleanup(error.replace("chrome_debug.log", "anything.log"), args)
    out.write_bytes(b"changed")
    assert not tool.recover_render_cleanup(error, args)


def test_dispatch_to_original_harness_without_exposing_package(data, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from threading import Event
    from superip import edit_harness, motiongit_content_render
    from superip.edit_template_library import library

    monkeypatch.setattr(Tool, "env", {}, raising=False)
    rev = motion.install(data, envelope())["revision"]
    item = motion.catalog(data)[0]
    assert library(data).resolve(item["id"], new_task=True)["revision"] == rev
    template = resolve_harness_effect(item["id"], rev, data)
    app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(data_dir=data)))
    work = tmp_path / "job"
    received = []

    def render(app, user, job, directory, stop, progress, frozen, runtime):
        assert isinstance(runtime, motion.PersonalRuntime)
        assert frozen["revision"] == rev
        received.append(runtime.root)
        assert not runtime.root.is_relative_to(work)
        with zipfile.ZipFile(runtime.root / "content.zip") as docs:
            assert {"motion.json", "guide.json", "params.schema.json"} <= set(docs.namelist())
            assert not any("private-sentinel" in docs.read(n).decode() for n in docs.namelist())
        return "dispatched"

    monkeypatch.setattr(edit_harness, "render", render)
    motion.set_visible(data, rev, False)
    assert (
        motiongit_content_render.render(
            app,
            "local-creator",
            {"id": "frozen-task", "_runner_inputs": {}, "_config": {}},
            work,
            Event(),
            lambda *a: None,
            template,
        )
        == "dispatched"
    )
    assert len(received) == 1 and not received[0].exists()


def test_sample_is_optional_and_never_replaces_task_identity(data):
    import subprocess

    motion.install(data, envelope())
    item = motion.catalog(data)[0]
    snapshot = resolve_harness_effect(item["id"], item["revision"], data)
    mp4 = data / "user-clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=180x320:d=1:r=24",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            str(mp4),
        ],
        check=True,
    )
    motion.add_preview(data, item["id"], mp4.read_bytes())
    assert motion.catalog(data)[0]["sample"]["available"]
    assert not motion.catalog(data)[1]["sample"]["available"]
    assert motion.preview_path(data, item["id"], "poster").stat().st_size > 0
    assert resolve_harness_effect(item["id"], item["revision"], data) == snapshot
    with pytest.raises(MediaFailure):
        motion.add_preview(data, item["id"], b"broken")
    assert motion.catalog(data)[0]["sample"]["available"]


def test_browser_uses_managed_shell_with_isolated_profile(tmp_path, monkeypatch):
    managed = tmp_path / "browsers"
    for rev in ("9", "110", "other"):
        exe = (
            managed
            / f"chromium_headless_shell-{rev}"
            / "chrome-headless-shell-win64"
            / "chrome-headless-shell.exe"
        )
        exe.parent.mkdir(parents=True)
        exe.touch()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(managed))
    scratch = tmp_path / "private"
    env = motion.environment(scratch)
    assert "chromium_headless_shell-110" in env["CHROME_PATH"]
    for key in ("PLAYWRIGHT_BROWSERS_PATH", "APPDATA", "LOCALAPPDATA", "HOME", "TEMP"):
        assert env[key] == str(scratch)


def test_failed_setup_is_never_reused(data, tmp_path, monkeypatch):
    from threading import Event

    monkeypatch.setattr(Tool, "env", {}, raising=False)
    motion.install(data, envelope())
    item = motion.catalog(data)[0]
    scratch = tmp_path / "runtime"
    scratch.mkdir()
    runtime = motion.PersonalRuntime(scratch, data, tmp_path / "job", item, {}, Event())
    attempts = []

    def setup(action, *args, **kwargs):
        assert action == "run" and "setup" in args
        attempts.append(runtime.env["HOME"])
        assert Path(attempts[-1]).is_dir()
        if len(attempts) == 1:
            raise MediaFailure("motion_dependency_timeout", "incomplete")
        return {"ok": True}

    monkeypatch.setattr(runtime.tool, "invoke", setup)
    instance = runtime.work / "instance"
    with pytest.raises(MediaFailure):
        runtime.call("setup", instance=instance)
    assert not (runtime.cache / "ready").exists()
    runtime.call("setup", instance=instance)
    runtime.call("setup", instance=instance)
    assert attempts[0] != attempts[1] == attempts[2]
