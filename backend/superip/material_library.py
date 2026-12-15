"""Shared material metadata, durable analysis jobs and frozen editing selections."""
from __future__ import annotations
from .task_concurrency import task_key, TaskExecutor

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import threading
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import Field
from .ip_profile import StrictInput, encoded
from .creator import timestamp
from .local_agent import AgentConfig
from .ai_policies import capture, job_scope, parameters_for, model_for
from .media import load_config
from .media_runner import MediaFailure
from .material_analysis import POLICY, analyze_frames, clean_tags, frames_for

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
_libraries_lock = threading.RLock()


class MaterialRef(StrictInput):
    id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def schema(store):
    with store.transaction() as db:
        db.execute("CREATE TABLE IF NOT EXISTS material_details (id TEXT PRIMARY KEY,user_id TEXT NOT NULL,value TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS material_analysis_jobs (id TEXT PRIMARY KEY,user_id TEXT NOT NULL,item_id TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS material_analysis_owner ON material_analysis_jobs(user_id,item_id,status)")
        db.execute("CREATE TABLE IF NOT EXISTS material_tags (user_id TEXT NOT NULL,item_id TEXT NOT NULL,tag TEXT NOT NULL,PRIMARY KEY(user_id,item_id,tag))")
        db.execute("CREATE INDEX IF NOT EXISTS material_tag_lookup ON material_tags(user_id,tag,item_id)")
        db.execute("CREATE TABLE IF NOT EXISTS material_preferences (user_id TEXT PRIMARY KEY,auto_analyze INTEGER NOT NULL DEFAULT 1)")


def detail(db, user, identifier):
    row = db.execute("SELECT value FROM material_details WHERE id=? AND user_id=?", (identifier, user)).fetchone()
    return json.loads(row["value"]) if row else {"tags": [], "segments": [], "analysis_status": "pending"}


def save_detail(db, user, identifier, value):
    db.execute("INSERT INTO material_details VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
               (identifier, user, encoded(value)))
    db.execute("DELETE FROM material_tags WHERE user_id=? AND item_id=?", (user, identifier))
    db.executemany("INSERT INTO material_tags VALUES(?,?,?)", [(user, identifier, tag) for tag in value.get("tags", [])])


def ungrouped_id(user):
    # Identity never depends on a user-editable name or a legacy category.
    return str(uuid5(NAMESPACE_URL, "superip:material:ungrouped:" + user))


def defaults(store, user):
    identifier = ungrouped_id(user)
    if store.one("SELECT id FROM material_categories WHERE id=? AND user_id=?", (identifier, user)):
        return identifier
    with store.transaction() as db:
        # Keep every existing group and item as-is. Only add the system state.
        db.execute("INSERT OR IGNORE INTO material_categories VALUES(?,?,?,?,?,?)",
                   (identifier, user, "未分组", "system:ungrouped:" + identifier, "", timestamp()))
    return identifier


def owned_path(app, user, row):
    from .material_catalog import owner_directory
    root = Path(app.state.settings.data_dir).resolve() / "material_catalog"
    path = Path(row["path"])
    expected = root / owner_directory(user) / row["id"] / ("clip" + Path(row["filename"]).suffix.lower())
    if path != expected or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise MediaFailure("material_missing", "关联素材文件不存在，请重新上传或移除这份关联。")
    return path


class MaterialLibrary:
    def __init__(self, app):
        self.app = app
        self.store = app.state.store
        schema(self.store)
        self.lock = threading.RLock()
        self.pool = TaskExecutor(thread_name_prefix="material-analysis")
        self.stops = {}
        self.closed = False
        # Startup never buys a new model turn. Interrupted items can be explicitly resumed.
        with self.store.transaction() as db:
            for row in db.execute("SELECT * FROM material_analysis_jobs WHERE status IN ('queued','running')").fetchall():
                job = json.loads(row["value"])
                job.update(status="interrupted", error="整理已中断，可重试。")
                db.execute("UPDATE material_analysis_jobs SET status=?,value=? WHERE id=?", (job["status"], encoded(job), row["id"]))
                value = detail(db, row["user_id"], row["item_id"])
                value.update(analysis_status="interrupted", analysis_error=job["error"])
                save_detail(db, row["user_id"], row["item_id"], value)

    def enrich(self, row):
        user = row.get("user_id")
        if user is None:
            found = self.store.one("SELECT user_id FROM material_items WHERE id=?", (row["id"],))
            user = found["user_id"] if found else ""
        with self.store.transaction() as db:
            value = detail(db, user, row["id"])
        return {"kind": "image" if Path(row["filename"]).suffix.lower() in IMAGE_SUFFIXES else "video",
                **{k: value[k] for k in ("tags", "segments", "analysis_status", "analysis_error", "analysis_job_id", "analysis_raw_output", "analysis_raw_output_truncated") if k in value}}

    def auto_enabled(self, user):
        row = self.store.one("SELECT auto_analyze FROM material_preferences WHERE user_id=?", (user,))
        return row is None or bool(row["auto_analyze"])

    def start(self, user, identifier, *, force=False):
        with self.lock:
            if self.closed:
                raise MediaFailure("material_unavailable", "素材整理暂不可用，请重新打开工作台。")
            row = self.store.one("SELECT * FROM material_items WHERE id=? AND user_id=?", (identifier, user))
            if not row:
                raise MediaFailure("not_found", "素材不存在或不属于当前账号。")
            row = dict(row)
            owned_path(self.app, user, row)
            active = self.store.one("SELECT value FROM material_analysis_jobs WHERE user_id=? AND item_id=? AND status IN ('queued','running')", (user, identifier))
            if active:
                return json.loads(active["value"])
            with self.store.transaction() as db:
                value = detail(db, user, identifier)
            actual_hash = digest(owned_path(self.app, user, row))
            if value.get("sha256") and value["sha256"] != actual_hash:
                raise MediaFailure("material_changed", "素材文件已变化，请重新上传。")
            policy_snapshot = capture("material-analysis.")
            selected_policy = policy_snapshot["entries"].get("material-analysis.analyze-frames.1", {})
            policy_sha = hashlib.sha256(encoded(selected_policy).encode()).hexdigest()
            if not force and value.get("analysis_status") == "succeeded" and value.get("analysis_policy") == POLICY and value.get("analysis_policy_sha256") == policy_sha:
                old = self.store.one("SELECT value FROM material_analysis_jobs WHERE id=? AND user_id=?", (value.get("analysis_job_id"), user))
                if old:
                    return json.loads(old["value"])
            getter = getattr(self.app.state, "local_agent_config", None)
            if getter:
                current_config = getter(user)
                config = AgentConfig(provider=current_config.provider, executable=current_config.executable, model=current_config.model)
            else:
                table = self.store.one("SELECT name FROM sqlite_master WHERE name='local_agent_settings'")
                agent = self.store.one("SELECT value FROM local_agent_settings WHERE user_id=?", (user,)) if table else None
                config = AgentConfig.model_validate_json(agent["value"]) if agent else AgentConfig()
            # This feature's verified vision model is independent of the user's
            # writing/editing model. Never mutate their general agent settings.
            if config.provider=="codebuddy":
                config = AgentConfig(provider="codebuddy", executable=config.executable, model=model_for("material-analysis.analyze-frames.1", "glm-5.3-flash"))
            else:
                policy_sha=hashlib.sha256((policy_sha+config.provider+config.model).encode()).hexdigest()
            job = {"_ai_policy_snapshot": policy_snapshot, "policy_sha256": policy_sha, "id": str(uuid4()), "item_id": identifier, "status": "queued", "created_at": timestamp(),
                   "progress": 0, "error": None, "policy": POLICY, "model": config.model or config.provider}
            cached = None
            if not force:
                cached = self.store.one("""SELECT value FROM material_details WHERE user_id=? AND id<>?
                    AND json_extract(value,'$.sha256')=? AND json_extract(value,'$.analysis_status')='succeeded'
                    AND json_extract(value,'$.analysis_policy')=? AND json_extract(value,'$.analysis_policy_sha256')=? LIMIT 1""", (user, identifier, actual_hash, POLICY, policy_sha))
                if cached:
                    job.update(status="succeeded", progress=100, cached=True, sha256=actual_hash)
            if config.provider not in ("codebuddy","codex") and job["status"] != "succeeded":
                job.update(status="failed", error="请在AI工具连接中选择已登录的 WorkBuddy及支持图片的模型。")
            with self.store.transaction() as db:
                # Re-read inside the same write boundary so manual edits made
                # while hashing/configuring cannot be lost to a cached result.
                value = detail(db, user, identifier)
                if cached:
                    prior = json.loads(cached["value"])
                    value.update({k: deepcopy(prior[k]) for k in ("segments", "ai_description", "analysis_policy", "analysis_policy_sha256", "evidence") if k in prior})
                    if not value.get("tags_manual"):
                        value["tags"] = deepcopy(prior.get("ai_tags", []))
                    value["ai_tags"] = deepcopy(prior.get("ai_tags", []))
                    if not value.get("description_manual"):
                        db.execute("UPDATE material_items SET description=? WHERE id=? AND user_id=?", (prior.get("ai_description", ""), identifier, user))
                value.update(analysis_status=job["status"], analysis_error=job["error"], analysis_job_id=job["id"], analysis_raw_output="")
                db.execute("INSERT INTO material_analysis_jobs VALUES(?,?,?,?,?)", (job["id"], user, identifier, job["status"], encoded(job)))
                save_detail(db, user, identifier, value)
            if job["status"] == "queued":
                stop = threading.Event(); self.stops[job["id"]] = stop
                stamp = getattr(self.app.state, "local_agent_session_stamp", lambda: None)()
                try:
                    self.pool.submit(self._run, user, row, job, config, stop, stamp)
                except RuntimeError:
                    self.stops.pop(job["id"], None)
                    job.update(status="failed", error="系统暂时无法启动素材分析，原文件已保留，请稍后重试")
                    self._save_job(user, job)
                    with self.store.transaction() as db:
                        latest = detail(db, user, identifier)
                        if latest.get("analysis_job_id") == job["id"]:
                            latest.update(analysis_status="failed", analysis_error=job["error"])
                            save_detail(db, user, identifier, latest)
            return job

    def _save_job(self, user, job):
        job["updated_at"] = timestamp()
        with self.store.transaction() as db:
            db.execute("UPDATE material_analysis_jobs SET status=?,value=? WHERE id=? AND user_id=?", (job["status"], encoded(job), job["id"], user))

    @job_scope(3)
    def _run(self, user, row, job, config, stop, stamp):
        from .material_catalog import owner_directory
        directory = Path(self.app.state.settings.data_dir) / "material_analysis" / owner_directory(user) / job["id"]
        def valid():
            return not stop.is_set() and stamp == getattr(self.app.state, "local_agent_session_stamp", lambda: None)()
        reserved = False
        installer = getattr(self.app.state, "codebuddy_installer", None)
        busy = getattr(self.app.state, "local_agent_busy", None)
        try:
            if not valid():
                raise MediaFailure("interrupted", "登录状态变化，素材整理已停止。")
            job.update(status="running"); self._save_job(user, job)
            path = owned_path(self.app, user, row)
            content_hash = digest(path)
            kind = "image" if path.suffix.lower() in IMAGE_SUFFIXES else "video"
            frames = frames_for(path, kind, row["duration"], directory, load_config(self.store, user), stop)
            results, evidence = [], []
            for i in range(0, len(frames), 8):
                if installer is not None and busy is not None:
                    while valid():
                        try:
                            installer.reserve_agent(busy, task_key(user, "material", job["id"]), "codebuddy"); reserved = True; break
                        except ValueError:
                            stop.wait(.5)
                    if not reserved:
                        raise MediaFailure("interrupted", "整理已停止，素材已保留。")
                chunk = frames[i:i + 8]
                chunk[0]["window_start"] = 0 if i == 0 else round((frames[i - 1]["time"] + chunk[0]["time"]) / 2, 3)
                chunk[-1]["window_end"] = row["duration"] if i + 8 >= len(frames) else round((chunk[-1]["time"] + frames[i + 8]["time"]) / 2, 3)
                try:
                    result, proof = analyze_frames(chunk, row["duration"], [], config, directory, stop, valid)
                finally:
                    if reserved:
                        installer.release_agent(busy, task_key(user, "material", job["id"])); reserved = False
                results.append(result); evidence.append(proof)
                job["progress"] = min(95, round((i + 8) / len(frames) * 90)); self._save_job(user, job)
            if not valid() or digest(path) != content_hash:
                raise MediaFailure("material_changed", "素材或登录状态已变化，请重新整理。")
            description = "；".join(dict.fromkeys(r["description"] for r in results))[:2000]
            tags = list(dict.fromkeys(t for r in results for t in r["tags"]))[:12]
            segments = sorted([s for r in results for s in r["segments"]], key=lambda s: s["start"])
            with self.store.transaction() as db:
                current = db.execute("SELECT * FROM material_items WHERE id=? AND user_id=?", (row["id"], user)).fetchone()
                if not current:
                    raise MediaFailure("not_found", "素材已移除，整理已停止。")
                value = detail(db, user, row["id"])
                if value.get("analysis_job_id") != job["id"] or stop.is_set():
                    raise MediaFailure("interrupted", "整理已停止。")
                text = current["description"] if value.get("description_manual") or (current["description"] and not value.get("ai_description")) else description
                if not value.get("tags_manual"):
                    value["tags"] = tags
                value.update(segments=segments, sha256=content_hash, ai_tags=tags, ai_description=description, analysis_policy=POLICY, analysis_policy_sha256=job.get("policy_sha256"),
                             analysis_status="succeeded", analysis_error=None, evidence=evidence)
                save_detail(db, user, row["id"], value)
                db.execute("UPDATE material_items SET description=?,updated_at=? WHERE id=? AND user_id=?",
                           (text, timestamp(), row["id"], user))
            job.update(status="succeeded", progress=100, evidence=evidence, sha256=content_hash)
        except Exception as exc:
            job.update(status="interrupted" if stop.is_set() else "failed",
                       error=exc.message if isinstance(exc, MediaFailure) else "素材整理未完成，请重试；原文件已保留。")
            with self.store.transaction() as db:
                value = detail(db, user, row["id"])
                if value.get("analysis_job_id") == job["id"] and db.execute("SELECT id FROM material_items WHERE id=? AND user_id=?", (row["id"], user)).fetchone():
                    value.update(analysis_status=job["status"], analysis_error=job["error"])
                    value["analysis_raw_output"] = getattr(exc, "raw_output", "")[:30000]
                    value["analysis_raw_output_truncated"] = bool(getattr(exc, "raw_output_truncated", False))
                    save_detail(db, user, row["id"], value)
        finally:
            if reserved:
                installer.release_agent(busy, task_key(user, "material", job["id"]))
            self._save_job(user, job)
            self.stops.pop(job["id"], None)

    def cancel(self, user, identifier):
        with self.lock:
            row = self.store.one("SELECT value FROM material_analysis_jobs WHERE id=? AND user_id=?", (identifier, user))
            if not row:
                raise MediaFailure("not_found", "整理任务不存在。")
            if identifier in self.stops:
                self.stops[identifier].set()
            return json.loads(row["value"])

    def shutdown(self):
        self.closed = True
        for stop in list(self.stops.values()):
            stop.set()
        self.pool.shutdown(wait=True)


def library(app):
    with _libraries_lock:
        service = getattr(app.state, "material_library", None)
        if service is None or service.store is not app.state.store:
            service = app.state.material_library = MaterialLibrary(app)
        return service


def freeze_materials(app, db, user, references, text=""):
    """Pin the entire selected scope; engines rank it after actual speech is available."""
    if references is None:
        return None  # Historical callers keep their old policy.
    if len({r["id"] for r in references}) != len(references):
        raise MediaFailure("invalid_materials", "关联素材有重复，请重新选择。")
    query = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.casefold()))
    candidates = []
    for ref in references:
        row = db.execute("SELECT * FROM material_items WHERE id=? AND user_id=?", (ref["id"], user)).fetchone()
        if not row:
            raise MediaFailure("material_missing", "关联素材已移除或不属于当前账号，请重新选择。")
        row = dict(row)
        if row["version"] != ref["version"]:
            raise MediaFailure("material_changed", "关联素材信息已修改，请重新选择。")
        info = detail(db, user, row["id"])
        if not row["description"].strip() and info.get("analysis_status") != "succeeded":
            raise MediaFailure("material_not_ready", "关联素材还未整理完成，请等待或在素材详情补充说明后再开始。")
        path = owned_path(app, user, row)
        words = row["description"] + " " + row["name"] + " " + " ".join(info.get("tags", []))
        score = len(query & set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", words.casefold())))
        candidates.append((score, row, info, path))
    candidates.sort(key=lambda c: (-c[0], c[1]["id"]))
    from .material_catalog import owner_directory
    if not candidates:
        return []
    root = Path(app.state.settings.data_dir).resolve() / "material_frozen" / owner_directory(user)
    root.mkdir(parents=True, exist_ok=True)
    result = []
    for _, row, info, path in candidates:
        sha = digest(path)
        if info.get("sha256") and info["sha256"] != sha:
            raise MediaFailure("material_changed", "关联素材文件已变化，请重新上传。")
        target = root / (sha + path.suffix.lower())
        if not target.is_file() or digest(target) != sha:
            temporary = root / (uuid4().hex + ".tmp")
            try:
                try:
                    os.link(path, temporary)
                except OSError:
                    shutil.copyfile(path, temporary)
                if digest(temporary) != sha or digest(path) != sha:
                    raise MediaFailure("material_changed", "素材在准备时发生变化，请重试。")
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        result.append({"id": row["id"], "version": row["version"], "kind": "image" if path.suffix.lower() in IMAGE_SUFFIXES else "reference_video",
                       "name": row["name"], "description": row["description"], "tags": deepcopy(info.get("tags", [])),
                       "segments": deepcopy(info.get("segments", [])), "duration": row["duration"], "_path": str(target),
                       "material_snapshot": True, "sha256": sha, "size": target.stat().st_size, "mtime_ns": target.stat().st_mtime_ns,
                       **{k: info[k] for k in ("width", "height") if k in info}})
    return result


def rank_materials(assets, text, limit=24):
    def terms(value):
        words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", value.casefold())
        return set(t for word in words for t in ([word] if word.isascii() or len(word) < 2 else [word[i:i+2] for i in range(len(word)-1)]))
    query = terms(text)
    def score(asset):
        description = asset.get("description", "") + " " + " ".join(asset.get("tags", []))
        description += " " + " ".join(s.get("description", "") for s in asset.get("segments", []))
        return len(query & terms(description))
    return sorted(assets, key=lambda a: (-score(a), a["id"]))[:limit]
