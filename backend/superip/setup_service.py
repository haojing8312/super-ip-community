"""Durable, account-scoped first-use preparation. Reading status never installs."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import threading
import uuid

from .atomic_json import _atomic_json, _read_json

CORE = (("directory", "保存位置"), ("video", "视频读写"), ("agent", "AI 写作助手"),
        ("render", "视频包装"))
RETIRED_SPEECH = {"asr", "alignment"}
ACTIVE = {"checking", "downloading", "installing", "configuring", "verifying", "queued"}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class PreparationIssue(Exception):
    def __init__(self, message, *, code="prepare_failed", action="retry", status="failed"):
        super().__init__(message)
        self.message, self.code, self.action, self.status = message, code, action, status


class SetupService:
    def __init__(self, root: Path, adapter):
        self.root, self.adapter = Path(root), adapter
        self.lock = threading.RLock()
        self.task = None
        self.stop = threading.Event()
        self.owner = None
        self.recovered = set()

    @property
    def running(self):
        return self.task is not None and not self.task.done()

    def _path(self, owner):
        return self.root / (hashlib.sha256(owner.encode()).hexdigest() + ".json")

    def _read(self, owner):
        value = _read_json(self._path(owner)) or {"schema": 1, "dismissed": False, "run": None}
        if owner not in self.recovered:
            self.recovered.add(owner)
            run = value.get("run")
            if run and run.get("status") in {"running", "cancelling"}:
                run["status"] = "interrupted"
                for item in run["items"]:
                    if item["status"] in ACTIVE:
                        item.update(status="interrupted", message="上次准备已中断，点击继续准备可从上次进度继续。", action="retry")
                self._write(owner, value)
        return value

    def _write(self, owner, value):
        _atomic_json(self._path(owner), value)

    def _fingerprints(self, owner):
        return self.adapter.item_fingerprints(owner)

    def status(self, owner):
        with self.lock:
            value = deepcopy(self._read(owner))
        directory = self.adapter.directory()
        run = value.get("run")
        if run:
            # Project old six-step records without rewriting their failure evidence.
            had_speech = any(item["id"] in RETIRED_SPEECH for item in run["items"])
            run["items"] = [item for item in run["items"] if item["id"] not in RETIRED_SPEECH]
            run.pop("retired_items", None)
        else:
            had_speech = False
        if run and run.get("status") not in {"running", "cancelling"}:
            from .read_timing import measure
            with measure('environment_files'):
                fingerprints = self._fingerprints(owner)
            # Older records have only a whole-environment hash. Accept that hash
            # only when it still matches; never invent per-component evidence.
            needs_legacy = any(item['status'] == 'ready' and not item.get('fingerprint') for item in run['items'])
            legacy_matches = False
            if needs_legacy:
                fingerprint_for_items = getattr(self.adapter, 'fingerprint_for_items', None)
                current = (fingerprint_for_items(fingerprints) if fingerprint_for_items
                           else self.adapter.fingerprint(owner))
                legacy_matches = run.get('fingerprint') == current
            legacy_fingerprint = getattr(self.adapter, "legacy_fingerprint", None)
            if needs_legacy and not legacy_matches and legacy_fingerprint:
                legacy_matches = run.get("fingerprint") == legacy_fingerprint(owner)
            for item in run["items"]:
                unchanged = (item["fingerprint"] == fingerprints[item["id"]]
                             if item.get("fingerprint") else legacy_matches)
                if item["status"] == "ready" and not unchanged:
                    message = ("这项工具或相关设置已变化，请重新检查。" if item.get("fingerprint")
                               else "旧检查记录无法确认当前工具状态，请重新检查一次。")
                    item.update(status="needs_check", message=message, action="retry")
            if run.get("status") == "ready" and any(item["status"] == "needs_check" for item in run["items"]):
                run["status"] = "needs_check"
            if (had_speech and run.get("status") in {"needs_attention", "interrupted", "needs_check"}
                    and {key for key, _ in CORE} == {item["id"] for item in run["items"]}
                    and all(item["status"] == "ready" for item in run["items"])):
                run["status"] = "ready"
        return {**value, "directory": directory, "busy_other": self.running and self.owner != owner,
                "welcome_needed": bool((directory.get("welcome_needed") or value.get("resume_needed")) and not value.get("dismissed")),
                "can_prepare": not directory.get("requires_restart"),
                "scope_note": "安装后会自动试运行；账号登录和付费制作仍需你本人完成。"}

    def dismiss(self, owner):
        with self.lock:
            value = self._read(owner)
            value["dismissed"] = True
            value["resume_needed"] = False
            self._write(owner, value)
        return self.status(owner)

    def resume_after_restart(self, owner):
        with self.lock:
            value = self._read(owner)
            value.update(resume_needed=True, dismissed=False)
            self._write(owner, value)
        return self.status(owner)

    def _update(self, owner, key=None, **fields):
        with self.lock:
            value = self._read(owner)
            run = value["run"]
            target = next(item for item in run["items"] if item["id"] == key) if key else run
            target.update(fields)
            run["updated_at"] = timestamp()
            self._write(owner, value)

    async def plan(self, owner, scope):
        return await asyncio.to_thread(self.adapter.plan, owner, scope)

    async def start(self, owner, request_id, scope, *, install, model_test, plan_id):
        with self.lock:
            value = self._read(owner)
            previous = value.get("run")
            if previous and previous.get("request_id") == request_id:
                return self.status(owner)
            if self.running:
                raise PreparationIssue("还有一项准备正在进行，请等待完成。", code="setup_busy")
        # Plan generation is read-only. Recheck after await before reserving the run.
        plan = await self.plan(owner, scope)
        with self.adapter.mutation_lock(), self.lock:
            previous = self._read(owner).get("run")
            if previous and previous.get("request_id") == request_id:
                return self.status(owner)
            if self.running:
                raise PreparationIssue("还有一项准备正在进行，请等待完成。", code="setup_busy")
            if plan_id != plan["id"]:
                raise PreparationIssue("保存位置或配置已变化，请重新查看准备清单。", code="plan_changed")
            self.adapter.guard(owner)
            if install and plan.get("free_bytes") is not None and plan["free_bytes"] < plan.get("required_free_bytes", 0):
                raise PreparationIssue("保存位置空间不足，请释放空间或更换位置后继续。", code="disk_space_low", action="directory")
            if self.adapter.directory().get("requires_restart"):
                raise PreparationIssue("新保存位置需要重启后生效，请先重启工作台。", action="restart")
            # Explicit/previously confirmed locations must not write the managed
            # user's first-run marker (isolated and configured services forbid it).
            if self.adapter.directory().get("welcome_needed"):
                self.adapter.confirm_directory()
            value = self._read(owner)
            stored_run = value.get("run") or {}
            retired_items = deepcopy(stored_run.get("retired_items", []))
            retired_items.extend({**deepcopy(item), "source_run_id": stored_run["id"]}
                                 for item in stored_run.get("items", []) if item["id"] in RETIRED_SPEECH)
            previous = self.status(owner).get("run")
            # Continuing an unfinished run keeps independently verified results,
            # including across restarts/logins. Explicit rechecks exercise all items.
            reuse_allowed = bool(install and previous and previous.get("status") != "ready")
            reuse = {item["id"]: deepcopy(item) for item in (previous or {}).get("items", [])
                     if item["status"] == "ready" and item["id"] != "directory"} if reuse_allowed else {}
            if reuse:
                fingerprints = self._fingerprints(owner)
                for key, item in reuse.items():
                    item.setdefault("fingerprint", fingerprints[key])
            run = {"id": uuid.uuid4().hex, "request_id": request_id, "scope": scope,
                   "install": install, "model_test": model_test, "status": "running",
                   "created_at": timestamp(), "updated_at": timestamp(),
                   "fingerprint": self.adapter.fingerprint(owner), "extras": [],
                   "session_stamp": self.adapter.session_stamp(),
                   "items": [reuse.get(key) or {"id": key, "title": title, "status": "queued", "message": "等待准备",
                              "action": "none", "evidence": None} for key, title in CORE]}
            if retired_items:
                run["retired_items"] = retired_items
            value.update(run=run, dismissed=True, resume_needed=False)
            self._write(owner, value)
            self.adapter.reserve_run(owner)
            self.owner, self.stop = owner, threading.Event()
            stamp = self.adapter.session_stamp()
            self.task = asyncio.create_task(self._execute(owner, stamp, run))
        return self.status(owner)

    def checkpoint(self, owner, stamp):
        if self.stop.is_set():
            raise PreparationIssue("准备已取消，已下载的文件会保留。", code="cancelled", status="cancelled")
        if self.adapter.session_stamp() != stamp:
            raise PreparationIssue("登录账号已变化，请登录原账号后继续。", code="session_changed", status="interrupted")
        self.adapter.guard(owner)

    async def _execute(self, owner, stamp, run):
        async def prepare(key, attempt=0):
            def report(status, message, **details):
                self._update(owner, key, status=status, message=message, **details)
            try:
                self.checkpoint(owner, stamp)
                if next(item for item in run["items"] if item["id"] == key)["status"] == "ready":
                    return True
                report("checking", "正在检查已有环境…", action="none")
                result = await self.adapter.prepare(key, owner, run, report,
                                                    lambda: self.checkpoint(owner, stamp), self.stop)
                self.checkpoint(owner, stamp)
                self._update(owner, key, status="ready", message=result["message"],
                             evidence=result.get("evidence"), checked_at=timestamp(), action="none",
                             fingerprint=self._fingerprints(owner)[key])
                return True
            except PreparationIssue as exc:
                self._update(owner, key, status=exc.status, message=exc.message,
                             error_code=exc.code, action=exc.action)
                transient = exc.code == 'download_network' or exc.code.startswith('download_http_5')
                if run['install'] and transient and attempt < 2 and not self.stop.is_set():
                    with self.lock:
                        item = next(i for i in self._read(owner)['run']['items'] if i['id'] == key)
                        failures = list(item.get('recovery_attempts', []))
                    failures.append({'attempt': attempt + 1, 'code': exc.code, 'at': timestamp()})
                    self._update(owner, key, status='checking', message='连接暂时中断，正在自动恢复准备…', recovery_attempts=failures)
                    await asyncio.sleep(2 ** (attempt + 1))
                    return await prepare(key, attempt + 1)
            except Exception as exc:
                # Keep a safe phase/type for support without exposing paths, inputs or credentials.
                with self.lock:
                    item = next((item for item in self._read(owner)["run"]["items"] if item["id"] == key), {})
                    phase = item.get("status", "checking")
                self._update(owner, key, status="failed", message="这一步暂未完成，请重试；其他已完成项目会保留。",
                             error_code="prepare_failed", action="retry", failure_stage=phase,
                             error_type=type(exc).__name__)
            return False
        try:
            if not await prepare("directory"):
                for key, _ in CORE[1:]:
                    self._update(owner, key, status="waiting_user", message="请先处理保存位置，再继续准备。", action="directory")
            else:
                # Agent login never stalls preparation of the independent video tools.
                async def media():
                    video = await prepare("video")
                    if video:
                        await prepare("render")
                    else:
                        self._update(owner, "render", status="waiting_user", message="视频读写准备好后，可继续检查包装效果。", action="retry")
                async def agent_with_login_resume():
                    deadline = asyncio.get_running_loop().time() + 600
                    while True:
                        if await prepare('agent'):
                            return
                        with self.lock:
                            item = next(i for i in self._read(owner)['run']['items'] if i['id'] == 'agent')
                            waiting = item.get('error_code') == 'agent_login_required'
                        if not waiting or run['model_test'] or asyncio.get_running_loop().time() >= deadline:
                            return
                        await asyncio.sleep(5)
                        # The next prepare() owns cancellation/session checks so
                        # gather still waits for the media worker before release.
                await asyncio.gather(agent_with_login_resume(), media())
                if not self.stop.is_set() and self.adapter.session_stamp() == stamp:
                    extras = await asyncio.to_thread(self.adapter.extras, owner, run["scope"])
                    self.checkpoint(owner, stamp)
                    self._update(owner, extras=extras)
            with self.lock:
                items = self._read(owner)["run"]["items"]
                state = "cancelled" if self.stop.is_set() else "ready" if all(item["status"] == "ready" for item in items) else "needs_attention"
            self._update(owner, status=state, fingerprint=self.adapter.fingerprint(owner))
        except Exception:
            self._update(owner, status="interrupted")
        finally:
            self.adapter.release_run(owner)

    async def cancel(self, owner, run_id):
        with self.lock:
            run = self._read(owner).get("run")
            if not run or run["id"] != run_id:
                raise PreparationIssue("找不到这项准备记录。", code="run_not_found")
            if self.running and self.owner == owner:
                self.stop.set()
                self._update(owner, status="cancelling")
        return self.status(owner)

    async def shutdown(self):
        try:
            if self.running:
                self.stop.set()
                # Child adapters own cancellation and process-tree cleanup.
                await asyncio.wait_for(asyncio.shield(self.task), 360)
        finally:
            close_login = getattr(self.adapter, "close_login", None)
            if close_login:
                await asyncio.to_thread(close_login)

    def diagnostics(self, owner):
        state = self.status(owner)
        with self.lock:
            run = deepcopy(self._read(owner).get("run") or {})
        fields = ("id", "status", "error_code", "failure_stage", "error_type", "checked_at", "evidence", "source_run_id")
        retired = run.get("retired_items", []) + [item for item in run.get("items", []) if item["id"] in RETIRED_SPEECH]
        return {"schema": 1, "created_at": timestamp(), "status": run.get("status", "not_started"),
                "current_status": (state.get("run") or {}).get("status", "not_started"),
                "items": [{k: item.get(k) for k in fields} for item in run.get("items", [])
                          if item["id"] not in RETIRED_SPEECH],
                "retired_items": [{k: item.get(k) for k in fields} for item in retired]}
