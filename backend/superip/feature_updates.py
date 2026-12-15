"""Transactional, offline-capable updates for signed web and rewrite data."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

import httpx

from .feature_trust import (channel_url, candidate_identity, MAX_METADATA, FeatureError, checked_path, digest,
                           extract_bundle, json_bytes, validate_envelope, validate_policy, verify_tree)
from .update_trust import canonical


def _atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with temporary.open("xb") as stream:
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


@contextmanager
def _process_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0, 2)
        if not stream.tell():
            stream.write(b"0"); stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise FeatureError("feature_update_busy", "另一个工作台正在准备功能更新") from error
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


class FeatureUpdates:
    def __init__(self, data_dir, baseline_web, host_version, *, enabled=False, tenant_id=0,
                 transport=None, keys=None, now=None, interval=60, candidate_url=None):
        self.channel_url = channel_url(host_version)
        self.candidate = candidate_identity(host_version, candidate_url) if candidate_url else None
        if self.candidate:
            if os.name == "nt" and Path(data_dir).absolute().drive.casefold() != "e:":
                raise FeatureError("candidate_directory_rejected", "候选验证资料必须放在E盘独立目录")
            self.channel_url = candidate_url
        self.root = Path(data_dir).absolute() / "features" / "hosts" / host_version
        self.baseline_web = Path(baseline_web) if baseline_web else None
        self.host_version, self.tenant_id = host_version, tenant_id
        self.enabled = bool(enabled and tenant_id == 0)
        self.transport, self.keys, self.now, self.interval = transport, keys, now, interval
        self._lock, self._stop = threading.RLock(), threading.Event()
        self._wake = threading.Event()
        self._check_lock = threading.Lock()
        self._thread = None
        self.active, self.history = None, {}
        self.last_check, self.error, self.phase = None, None, "idle"
        if self.enabled:
            self._restore()

    def _path(self, name):
        return checked_path(self.root, name)

    def _validate(self, envelope, *, installed=False):
        return validate_envelope(envelope, self.host_version, tenant_id=self.tenant_id,
                                 keys=self.keys, now=self.now, installed=installed)

    def _read(self, name):
        path = self._path(name)
        if path.stat().st_size > MAX_METADATA:
            raise FeatureError("metadata_too_large", "本机更新记录过大")
        return json_bytes(path.read_bytes())

    def _verify_release(self, envelope):
        manifest = self._validate(envelope, installed=True)
        for kind, item in manifest["bundles"].items():
            folder = self._path("bundles/" + item["sha256"])
            verify_tree(folder, item)
            if kind == "rewrite-policy":
                validate_policy((folder / "rewrite.json").read_bytes())
        return manifest

    def _restore(self):
        self.active = None
        try:
            if not self._path("state.json").is_file():
                return
            state = self._read("state.json")
            # Preserve the high-water record even when the newest content is
            # damaged. Recovery may use a previously verified signed receipt.
            active = state["active"]
            previous = state.get("previous")
            if type(active) is not int or active < 1 or (previous is not None and (type(previous) is not int or not 0 < previous < active)):
                raise ValueError("Invalid feature state")
            for sequence in (active, previous):
                if sequence is None:
                    continue
                try:
                    envelope = self._read(f"receipts/{sequence}.json")
                    manifest = self._verify_release(envelope)
                    if manifest["sequence"] != sequence:
                        raise ValueError("Receipt sequence differs")
                    self.active = manifest
                    self.history.update({item["sha256"]: item for item in manifest["bundles"].values()})
                    if sequence != active:
                        self.error = {"code": "feature_cache_fallback", "message": "最新功能文件不完整，已恢复先前可用版本"}
                    return
                except Exception:
                    continue
            raise ValueError("No verified installed feature pair")
        except Exception:
            self.error = {"code": "feature_cache_unavailable", "message": "功能缓存不可用，继续使用安装包内置版本"}

    def _event(self, kind, **values):
        try:
            path = self._path("events.jsonl")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "event": kind,
                                         "phase": self.phase, **values}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _download(self, client, url, target, limit, expected=None, *, missing_ok=False):
        hashed, size = hashlib.sha256(), 0
        begun = time.monotonic()
        target.parent.mkdir(parents=True, exist_ok=True)
        with client.stream("GET", url, headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache"}) as response:
            if response.status_code == 404 and missing_ok:
                return None
            if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                raise FeatureError("feature_http_error", f"功能更新下载返回HTTP {response.status_code}或不兼容编码")
            with target.open("xb") as stream:
                for block in response.iter_bytes():
                    if self._stop.is_set():
                        raise FeatureError("feature_update_stopped", "功能更新已停止，原版本保持可用")
                    size += len(block)
                    if time.monotonic() - begun > 180:
                        raise FeatureError("feature_download_timeout", "功能更新下载超时，当前版本继续保留")
                    if size > limit:
                        raise FeatureError("feature_download_too_large", "功能更新下载超过允许大小")
                    stream.write(block); hashed.update(block)
        if expected and (size != limit or hashed.hexdigest() != expected):
            raise FeatureError("feature_download_mismatch", "功能更新下载长度或完整哈希不一致")
        return target

    def check(self, *, trial_url=None, recheck=None):
        trial = candidate_identity(self.host_version, trial_url) if trial_url else None
        if trial and (not recheck or self.candidate):
            raise FeatureError("trial_invalid", "请重新检查试用资格。")
        candidate = trial or self.candidate
        if not self.enabled or self._stop.is_set():
            return self.status()
        with self._check_lock:
            run = uuid.uuid4().hex
            self.last_check = datetime.now(timezone.utc).isoformat()
            self.phase = "metadata"
            try:
                with _process_lock(self._path("update.lock")), httpx.Client(
                        timeout=httpx.Timeout(2.5, connect=5), follow_redirects=False,
                        trust_env=False, transport=self.transport) as client:
                    attempt_path = self._path(f"attempts/{run}/manifest.json")
                    if trial:
                        recheck()
                    downloaded = self._download(client, trial_url or self.channel_url, attempt_path, MAX_METADATA,
                        missing_ok=not candidate and (not self._path("state.json").exists() or bool(self._read("state.json").get("trial"))))
                    if downloaded is None:
                        # A new host has no small-update channel until its first
                        # publication; its embedded baseline is the normal state.
                        attempt_path.parent.rmdir()
                        self.error, self.phase = None, "idle"
                        return self.status()
                    if candidate and digest(downloaded) != candidate[1]:
                        raise FeatureError("candidate_content_rejected", "候选功能包清单与批准内容不一致")
                    envelope = json_bytes(downloaded.read_bytes())
                    manifest = self._validate(envelope)
                    sequence = manifest["sequence"]
                    if candidate and sequence != candidate[0]:
                        raise FeatureError("candidate_sequence_rejected", "候选功能包序号不一致")
                    state = self._read("state.json") if self._path("state.json").is_file() else {}
                    highest = state.get("highest", 0)
                    if type(highest) is not int or highest < 0:
                        raise FeatureError("feature_state_invalid", "本机功能版本记录损坏，拒绝覆盖")
                    identity = hashlib.sha256(canonical(envelope)).hexdigest()
                    if not candidate and state.get("trial") and sequence < highest:
                        # The public channel can be behind a deliberately adopted trial.
                        self.phase, self.error = "idle", None
                        downloaded.unlink()
                        attempt_path.parent.rmdir()
                        return self.status()
                    if sequence < highest or (sequence == highest and state.get("envelope_sha256") != identity):
                        raise FeatureError("feature_rollback_rejected", "功能更新序号回退或同序号内容冲突")
                    if sequence == highest:
                        try:
                            self._verify_release(envelope)
                        except Exception:
                            self._event("repair_required", sequence=sequence)
                        else:
                            with self._lock:
                                self.active = manifest
                                self.history.update({item["sha256"]: item for item in manifest["bundles"].values()})
                                self.error, self.phase = None, "ready"
                            if not candidate and state.get("trial"):
                                _atomic(self._path("state.json"), {**state, "trial": False})
                            # This attempt created only its own unchanged metadata.
                            downloaded.unlink()
                            downloaded.parent.rmdir()
                            return self.status()
                    for kind, item in manifest["bundles"].items():
                        self.phase = "download-" + kind
                        folder = self._path("bundles/" + item["sha256"])
                        if folder.exists():
                            try:
                                verify_tree(folder, item)
                                if kind == "rewrite-policy":
                                    validate_policy((folder / "rewrite.json").read_bytes())
                            except Exception:
                                pass
                            else:
                                continue
                        archive = self._download(client, item["url"], self._path(f"attempts/{run}/{kind}.zip"),
                                                 item["size"], item["sha256"])
                        self.phase = "verify-" + kind
                        staged = self._path(f"staging/{run}-{kind}")
                        extract_bundle(archive, staged, kind, item)
                        folder.parent.mkdir(parents=True, exist_ok=True)
                        if folder.exists():
                            quarantine = self._path(f"quarantine/{run}-{kind}")
                            quarantine.parent.mkdir(parents=True, exist_ok=True)
                            folder.rename(quarantine)
                        staged.rename(folder)
                    if trial:
                        recheck()
                    self.phase = "activate"
                    receipt = self._path(f"receipts/{sequence}.json")
                    if receipt.exists() and canonical(self._read(f"receipts/{sequence}.json")) != canonical(envelope):
                        raise FeatureError("feature_receipt_conflict", "已保存的同序号更新内容不一致")
                    _atomic(receipt, envelope)
                    # The signed receipt and both complete bundles exist before
                    # one atomic state change commits the new pair/high-water.
                    _atomic(self._path("state.json"), {"highest": sequence, "active": sequence, "trial": bool(trial),
                            "previous": state.get("previous") if sequence == highest else state.get("active"), "envelope_sha256": identity})
                    with self._lock:
                        self.active = manifest
                        self.history.update({item["sha256"]: item for item in manifest["bundles"].values()})
                        self.error, self.phase = None, "ready"
                    self._event("activated", sequence=sequence, source_commit=manifest["source_commit"])
            except Exception as error:
                code = getattr(error, "code", "feature_update_failed")
                message = str(error) if isinstance(error, FeatureError) else "功能更新暂未完成，当前可用版本继续保留"
                self.error = {"code": code, "message": message, "phase": self.phase, "error_type": type(error).__name__}
                self._event("failed", **self.error, attempt=run)
                self.phase = "idle"
        return self.status()

    def policy_snapshot(self, _retry=True):
        with self._lock:
            if not self.active:
                return None
            item = self.active["bundles"]["rewrite-policy"]
            raw = self.asset(item["sha256"], "rewrite.json")
            if raw is None:
                if _retry and self.active and self.active["bundles"]["rewrite-policy"]["sha256"] != item["sha256"]:
                    return self.policy_snapshot(False)
                return None
            value = validate_policy(raw)
            return {"version": value["semantics"], "prompt": value["prompt"],
                    "outline_prompt": value["outline_prompt"], "review_prompt": value["review_prompt"],
                    **({"review_execution": "semantic", "review_model": "hy3"} if value["review_prompt"] else {}),
                    "distribution": {"sequence": self.active["sequence"], "revision": value["revision"],
                                     "sha256": item["sha256"], "source_commit": self.active["source_commit"],
                                     "host_version": self.host_version}}

    def asset(self, content_id, name):
        if not isinstance(content_id, str) or not re.fullmatch(r"[a-f0-9]{64}", content_id):
            return None
        with self._lock:
            item = self.history.get(content_id)
            if item is None:
                # Old windows may request immutable assets after a service
                # restart. Only retained, signed receipts can authorize them.
                receipts = self._path("receipts")
                for path in sorted(receipts.glob("*.json"), reverse=True) if receipts.exists() else ():
                    try:
                        if not re.fullmatch(r"[1-9][0-9]*\.json", path.name):
                            continue
                        envelope = self._read("receipts/" + path.name)
                        manifest = self._validate(envelope, installed=True)
                        for candidate in manifest["bundles"].values():
                            if candidate["sha256"] == content_id:
                                item = candidate; self.history[content_id] = candidate; break
                    except Exception:
                        continue
                    if item:
                        break
            if not item or name not in item["files"]:
                return None
            try:
                path = self._path("bundles/" + content_id + "/" + name)
                spec = item["files"][name]
                if path.stat().st_size != spec["size"]:
                    raise FeatureError("asset_integrity_failed", "功能文件大小不一致")
                raw = path.read_bytes()
                if hashlib.sha256(raw).hexdigest() != spec["sha256"]:
                    raise FeatureError("asset_integrity_failed", "功能文件内容不一致")
                return raw
            except (OSError, FeatureError) as error:
                if self.active and any(row["sha256"] == content_id for row in self.active["bundles"].values()):
                    self._event("asset_rejected", content_id=content_id, member=name, error_type=type(error).__name__)
                    self._restore()
                    self._wake.set()
                return None

    def web_index(self, _retry=True):
        with self._lock:
            if not self.active:
                return None
            identity = self.active["bundles"]["web"]["sha256"]
            raw = self.asset(identity, "index.html")
            if raw is None:
                if _retry and self.active and self.active["bundles"]["web"]["sha256"] != identity:
                    return self.web_index(False)
                return None
            html = raw.decode("utf-8")
            files = self.active["bundles"]["web"]["files"]
            def namespace(match):
                prefix, quote, url = match.groups()
                path = url.removeprefix("/").removeprefix("./")
                if path in files:
                    return prefix + quote + "/_feature_content/" + identity + "/" + path + quote
                return match.group(0)
            html = re.sub(r'((?:src|href)=)(["\'])([^"\']+)\2', namespace, html)
            tag = (f'<meta name="superip-feature-sequence" content="{self.active["sequence"]}">'
                   f'<meta name="superip-web-content-id" content="{identity}">')
            html = html.replace("</head>", tag + "</head>", 1) if "</head>" in html else tag + html
            return html.encode("utf-8")

    def web_response(self):
        with self._lock:
            content = self.web_index()
            return content, self.active["sequence"] if content is not None else 0

    def public_web_asset(self, name):
        # Public files referenced from React (for example changelog.html) also
        # belong to the active signed web bundle. JS chunks use immutable URLs.
        with self._lock:
            if not self.active:
                return None
            item = self.active["bundles"]["web"]
            return self.asset(item["sha256"], name) if name in item["files"] else None

    def status(self):
        with self._lock:
            policy = self.policy_snapshot() if self.active else None
            return {"enabled": self.enabled, "sequence": self.active["sequence"] if self.active else 0,
                    "web_content_id": self.active["bundles"]["web"]["sha256"] if self.active else None,
                    "policy_revision": (policy or {}).get("distribution", {}).get("revision"),
                    "source_commit": self.active["source_commit"] if self.active else None,
                    "phase": self.phase, "last_check": self.last_check, "error": self.error,
                    "restart_required": False}

    def start(self):
        if not self.enabled or self._thread is not None:
            return
        def worker():
            while not self._stop.is_set():
                self._wake.clear()
                self.check()
                self._wake.wait(self.interval)
        self._thread = threading.Thread(target=worker, name="feature-updates", daemon=True)
        self._thread.start()

    def request_check(self):
        self.start()
        self._wake.set()
        return self.status()

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=7)
        return not (self._thread and self._thread.is_alive())
