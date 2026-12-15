"""Open a verified edit result in an isolated local OpenFilm Studio."""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from fastapi import Request

from .ai_edit import _hash_file
from .media_runner import MediaFailure


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def long_audio_tracks(assets, task_dir, plan, config):
    """Materialize only audio; the approved video pictures are never rendered again."""
    from .media_runner import run_command
    layers = plan.get("studio_audio")
    if not layers or not config:
        return []
    sources = {}
    for role, binding in layers.items():
        path = (task_dir / binding["file"]).resolve()
        if not path.is_relative_to(task_dir.resolve()) or not path.is_file() or _hash_file(path) != binding["sha256"]:
            return []
        sources[role] = path
    duration = float(plan["source_duration"])
    tracks = []
    for role, source in sources.items():
        name = role + ".wav"
        args = [config["ffmpeg"], "-v", "error", "-nostdin", "-y"]
        filters = ["asetpts=PTS-STARTPTS"]
        if role == "music":
            music = layers[role]
            if music.get("loop", True):
                args += ["-stream_loop", "-1"]
            filters += [f"atrim=start={float(music.get('offset', 0)):.12f}", "asetpts=PTS-STARTPTS",
                        f"volume={float(music['volume'])}"]
            fade = min(float(music.get("fade_seconds", 1)), duration / 2)
            if fade:
                filters += [f"afade=t=in:st=0:d={fade:.12f}", f"afade=t=out:st={duration - fade:.12f}:d={fade:.12f}"]
        args += ["-i", str(source), "-map", "0:a:0", "-af", ",".join(filters), "-ar", "48000",
                 "-c:a", "pcm_f32le", "-t", f"{duration:.12f}", str(assets / name)]
        run_command(args, cwd=assets, env=os.environ.copy(), log=assets.parent.parent / "audio-preparation.log",
                    stop=threading.Event(), timeout=600, owned_tree=True)
        title = "背景音乐" if role == "music" else "连续原声"
        tracks.append(f'<section title="{title}"><audio id="{role}" src="assets/{name}"></audio></section>')
    return tracks


def prepare_film(draft, archive, output, task_dir, config=None):
    """A draft is created once. Reopening it never rewrites a person's edits."""
    film = draft / "film"
    if film.is_dir():
        try:
            binding = read_json(film / "source.json")
        except (ValueError, OSError) as exc:
            raise MediaFailure("edit_source_changed", "剪辑草稿的来源记录无法读取，已有工程已保留。") from exc
        if binding.get("sha256") != output["sha256"]:
            raise MediaFailure("edit_source_changed", "原版成片已变化，请重新核对剪辑版本。")
        return
    draft.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".new-film-", dir=draft))
    try:
        assets = temp / "assets"
        assets.mkdir()
        source = assets / "original.mp4"
        shutil.copyfile(archive, source)
        if _hash_file(source) != output["sha256"]:
            raise MediaFailure("edit_archive_changed", "原版视频校验未通过，请保留原任务。")
        # Reuse frame-verified cut boundaries only from the committed final attempt.
        # Both picture and sound use the matching range of the accepted master.
        ranges = [(0., float(output["duration"]))]
        audio_tracks = []
        proof = task_dir / "long-edit.finished"
        manifest = task_dir / "long-edit.json"
        if proof.is_file() and manifest.is_file():
            receipt = read_json(proof)
            if receipt.get("final", {}).get("sha256") == output["sha256"] and receipt.get("manifest_sha256") == _hash_file(manifest):
                plan = read_json(manifest)
                if plan.get("segments"):
                    fps = float(plan["fps"])
                    ranges = [(part["start_frame"] / fps, part["end_frame"] / fps) for part in plan["segments"]]
                    audio_tracks = long_audio_tracks(assets, task_dir, plan, config)
        width, height = int(output["width"]), int(output["height"])
        tracks = ["<section title=\"成片片段\">"]
        mute = " muted" if audio_tracks else ""
        for index, (start, end) in enumerate(ranges):
            tracks.append(f'<video{mute} id="clip-{index + 1}" src="assets/original.mp4#t={start:.9f},{end:.9f}" at="{start:.9f}"></video>')
        tracks.append("</section>")
        tracks.extend(audio_tracks)
        state_file = task_dir / "harness-state.json"
        if state_file.is_file():
            state = read_json(state_file).get("result") or {}
            layers = state.get("studio_tracks")
            if layers and state.get("output_sha256") == output["sha256"]:
                ready = {}
                for role in ("picture", "voice"):
                    binding = layers[role]
                    path = (task_dir / binding["file"]).resolve()
                    if not path.is_file() or not path.is_relative_to(task_dir.resolve()):
                        break
                    suffix = path.suffix.lower()
                    name = role + (".wav" if role == "voice" else suffix if suffix in {".mp4", ".mov", ".webm"} else ".mp4")
                    asset = assets / name
                    shutil.copyfile(path, asset)
                    if _hash_file(asset) != binding["sha256"]:
                        break
                    ready[role] = name
                if len(ready) == 2:
                    end = float(layers["duration"])
                    tracks = [f'<section title="模板画面"><video id="picture" muted src="assets/{ready["picture"]}#t=0,{end:.9f}"></video></section>',
                              f'<section title="口播"><audio id="voice" src="assets/{ready["voice"]}#t=0,{end:.9f}"></audio></section>']
                    if layers["template_audio"]:
                        tracks.append(f'<section title="模板声音"><audio id="template-sound" src="assets/{ready["picture"]}#t=0,{end:.9f}"></audio></section>')
                    source.unlink()
        (temp / "film.html").write_text(
            f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width={width}, height={height}"></head>'
            + "<body>" + "\n".join(tracks) + "</body></html>", encoding="utf-8")
        (temp / "source.json").write_text(json.dumps({"sha256": output["sha256"], "ranges": ranges}), encoding="utf-8")
        temp.rename(film)
    finally:
        if temp.exists() and temp.resolve().parent == draft.resolve():
            shutil.rmtree(temp)


def component():
    root = Path(os.environ.get("SUPERIP_OPENFILM_RUNTIME") or
                Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2] / "integrations")) / "openfilm")
    package = root / "node_modules/openfilm/package.json"
    if not package.is_file() or read_json(package).get("version") != "0.5.2":
        raise MediaFailure("edit_component_missing", "可视化剪辑组件尚未准备好。")
    return root


class EditStudio:
    def __init__(self, manager):
        self.manager = manager
        self.lock = threading.RLock()
        self.children = {}

    def draft(self, user, identifier):
        job = self.manager._read(user, identifier)
        output = job.get("output") or {}
        if job["status"] != "succeeded" or not output.get("media_job_id") or not output.get("sha256"):
            raise MediaFailure("edit_not_ready", "请先选择已完成并保存的视频。")
        from .media_files import media_output_path
        row = self.manager.app.state.store.one("SELECT value FROM media_jobs WHERE id=? AND user_id=?",
                                               (output["media_job_id"], user))
        archive = media_output_path(self.manager.service.media.root, json.loads(row["value"])) if row else None
        if archive is None:
            raise MediaFailure("edit_archive_changed", "原版视频文件已移动，请检查工作目录。")
        task = self.manager.root / job["id"]
        return job, archive, task / "openfilm"

    def open(self, user, identifier):
        stamp = self.manager.authorize(user)
        with self.lock:
            job, source, draft = self.draft(user, identifier)
            runtime = component()
            active = self.children.get(identifier)
            if active and active[0].poll() is None and active[1] == stamp:
                return {"url": active[2]}
            try:
                prepare_film(draft, source, job["output"], draft.parent, job["_config"])
                url, child = self._launch(draft, runtime, job["_config"])
            except OSError as exc:
                raise MediaFailure("edit_workspace_unavailable", "剪辑工程无法读写，请检查工作盘空间和文件是否被占用。") from exc
            self.children[identifier] = (child, stamp, url)
            threading.Thread(target=self._watch, args=(identifier, child, stamp), daemon=True).start()
            return {"url": url}

    def _watch(self, identifier, child, stamp):
        try:
            while child.poll() is None:
                if self.manager.stopping.is_set() or self.manager.session_stamp() != stamp:
                    break
                time.sleep(1)
        finally:
            try:
                child.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            with self.lock:
                if self.children.get(identifier, (None,))[0] is child:
                    del self.children[identifier]

    @staticmethod
    def _launch(draft, runtime, config):
        home = draft / "studio"
        home.mkdir(exist_ok=True)
        child_env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "LANG"
        }}
        for key, folder in {"HOME":"profile", "USERPROFILE":"profile", "APPDATA":"profile/roaming",
                            "LOCALAPPDATA":"profile/local", "TEMP":"tmp", "TMP":"tmp", "TMPDIR":"tmp",
                            "XDG_CACHE_HOME":"cache", "XDG_CONFIG_HOME":"config", "OPENFILM_HOME":"home",
                            "OPENFILM_SHARED_HOME":"home", "OPENFILM_SAVED":"saved", "OPENFILM_LIBRARY":"library",
                            "OPENFILM_EXPORTS":"exports"}.items():
            dest = home / folder
            dest.mkdir(parents=True, exist_ok=True)
            child_env[key] = str(dest)
        child_env.update(OPENFILM_NO_UPDATE_CHECK="1", OPENFILM_NO_BROWSER="1",
                         SUPERIP_EXPORT_PROBE=str(config.get("ffprobe") or "ffprobe"),
                         PLAYWRIGHT_BROWSERS_PATH=str(runtime / "browser-cache"),
                         PATH=str(Path(config["ffmpeg"]).parent) + os.pathsep + child_env.get("PATH", ""))
        node = runtime / ("node.exe" if os.name == "nt" else "node")
        if not node.is_file():
            shared = getattr(sys, "_MEIPASS", None)
            node = (Path(shared) / "runtime-node/node.exe" if shared else
                    Path(__file__).resolve().parents[2] / "integrations/video-runtime/runtime/node.exe")
        if not node.is_file():
            raise MediaFailure("edit_component_missing", "可视化剪辑组件缺少运行程序。")
        with (home / "studio.log").open("ab") as log:
            child = subprocess.Popen([str(node), str(Path(__file__).with_name("edit_openfilm_host.mjs")), str(runtime), str(draft)],
                                     cwd=home, env=child_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ready = queue.Queue(maxsize=1)
        def read_ready():
            for line in child.stdout:
                try:
                    value = json.loads(line)
                    if isinstance(value, dict) and value.get("url", "").startswith("http://127.0.0.1:") and ready.empty():
                        ready.put_nowait(value["url"])
                except (ValueError, TypeError):
                    continue
            if ready.empty():
                ready.put_nowait(None)
        threading.Thread(target=read_ready, daemon=True).start()
        try:
            url = ready.get(timeout=180)
        except queue.Empty:
            url = None
        if not url:
            try:
                child.stdin.close()
            except OSError:
                pass
            if child.poll() is None:
                child.kill()
            child.wait()
            raise MediaFailure("edit_component_failed", "剪辑窗口未能启动，请检查本机剪辑组件。")
        return url, child

    def render(self, user, identifier, request_id, submit=False):
        if len(request_id) != 32 or any(c not in "0123456789abcdef" for c in request_id):
            raise MediaFailure("invalid_request", "导出请求编号无效。")
        stamp = self.manager.authorize(user)
        job, source, draft = self.draft(user, identifier)
        path = draft / "requests" / (request_id + ".json")
        with self.lock:
            active = self.children.get(identifier)
            running = bool(active and active[0].poll() is None and active[1] == stamp)
            if path.is_file():
                record = read_json(path)
                if record.get("export_id") and (draft / "receipts" / (record["export_id"] + ".json")).is_file():
                    return {"status": "done", "export_id": record["export_id"]}
                if running and active[0].pid == record.get("pid") and record["status"] in {"submitting", "rendering"}:
                    return {"status": "rendering", "percent": record.get("percent", 0)}
                return {"status": "failed"}
            if not running:
                raise MediaFailure("edit_studio_closed", "请重新打开剪辑工程，再从草稿导出。")
            if submit:
                from fractions import Fraction
                from .edit_media_clock import probe
                rate = probe(source, job["_config"].get("ffprobe") or "ffprobe")["tracks"]["video"].get("rate")
                fps = float(Fraction(rate)) if rate and rate != "0/0" else 30
                line = f"render {request_id} {min(120, max(1, fps)):.8f}\n"
                try:
                    active[0].stdin.write(line.encode("ascii"))
                    active[0].stdin.flush()
                except OSError as exc:
                    raise MediaFailure("edit_studio_closed", "剪辑窗口已结束，请重新打开草稿。") from exc
            return {"status": "rendering"}

    def exports(self, user, identifier):
        _, _, draft = self.draft(user, identifier)
        rows = [read_json(file) for file in (draft / "receipts").glob("*.json")]
        return [{"id": row["id"], "name": Path(row["file"]).name} for row in
                sorted(rows, key=lambda item: item["finished"], reverse=True)]

    def adopt_export(self, user, identifier, export_id):
        if not (len(export_id) == 12 and all(c in "0123456789abcdef" for c in export_id)):
            raise MediaFailure("invalid_output", "导出编号无效。")
        stamp = self.manager.authorize(user)
        with self.lock:
            parent, _, draft = self.draft(user, identifier)
            receipt = draft / "receipts" / (export_id + ".json")
            if not receipt.is_file():
                raise MediaFailure("edit_not_ready", "这次导出还没有完成。")
            record = read_json(receipt)
            root = (draft / "studio/exports").resolve()
            file = (root / record["file"]).resolve()
            if (record.get("id") != export_id or file.suffix.lower() != ".mp4" or not file.is_relative_to(root)
                    or not file.is_file() or file.stat().st_size != record["bytes"]):
                raise MediaFailure("invalid_output", "已导出的视频被移动或修改，请重新导出。")
            return self.manager.register_studio_export(user, parent, export_id, file, record, stamp)


def register_studio_routes(router, base, studio, authenticated, foreground, error):
    from fastapi import Depends

    def call(action):
        try:
            return action()
        except MediaFailure as exc:
            raise error(409, exc.code, exc.message) from None

    @router.post(base)
    def open_studio(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return call(lambda: studio.open(str(auth["user"]["id"]), identifier))

    @router.get(base + "/exports")
    def exports(identifier: str, auth=Depends(authenticated)):
        return call(lambda: {"items": studio.exports(str(auth["user"]["id"]), identifier)})

    @router.post(base + "/exports/{export_id}")
    def save(identifier: str, export_id: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        result = call(lambda: studio.adopt_export(str(auth["user"]["id"]), identifier, export_id))
        return {"job_id": result.get("job_id") or result["job"]["id"]}

    @router.post(base + "/renders/{request_id}")
    def start_render(identifier: str, request_id: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return call(lambda: studio.render(str(auth["user"]["id"]), identifier, request_id, submit=True))

    @router.get(base + "/renders/{request_id}")
    def render_status(identifier: str, request_id: str, auth=Depends(authenticated)):
        return call(lambda: studio.render(str(auth["user"]["id"]), identifier, request_id))
