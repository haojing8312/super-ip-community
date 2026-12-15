"""Pinned optional desktop runtimes; reading status never downloads or launches a task."""
from __future__ import annotations

from datetime import datetime, timezone
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid
import zipfile

import httpx

from .component_sources import DownloadSource, SourceCancelled, SourcePolicyError, SourceDownloadTimeout, SourceSlow, stream_download
from .media_runner import child_options, terminate_tree
from .component_identity import IDENTITY, archive_name, marker as component_marker, storage_path, staging_path


ROOTS = {"customer-service": "customer-service", "video-render": "video-runtime", "native-edit": "adu-runtime"}
ACTIVE = {"queued", "running"}
MARKER = ".runtime-component.json"
MAX_ARCHIVE = 4 * 1024**3
MAX_EXPANDED = 12 * 1024**3


class RuntimeComponentError(Exception):
    def __init__(self, code: str, message: str, status: int = 409, *, details=None):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
        self.details = details

    def __str__(self):
        return self.message if self.details is None else self.message + " " + json.dumps(self.details, ensure_ascii=False)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, value):
    from .atomic_json import _atomic_json
    _atomic_json(path, value)


def _rename_component(source, destination, stop):
    # A successful native probe can leave short-lived Windows image handles.
    # Preserve atomic promotion and fail normally for persistent permissions.
    deadline = time.monotonic() + 10
    delay = .05
    for attempt in range(32):
        if stop.is_set():
            raise SourceCancelled()
        try:
            return source.rename(destination)
        except PermissionError as error:
            remaining = deadline - time.monotonic()
            if os.name != "nt" or getattr(error, "winerror", None) not in {5, 32, 33} or remaining <= 0 or attempt == 31:
                raise
            if stop.wait(min(delay, remaining)):
                raise SourceCancelled() from error
            delay = min(1., delay * 2)


def _digest(path: Path, stop=None):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            if stop is not None and stop.is_set():
                raise SourceCancelled()
            digest.update(chunk)
    return digest.hexdigest()


def _safe_name(value):
    if not isinstance(value, str) or not value or any(char in value for char in '\\:<>"|?*\x00'):
        return False
    if value.startswith("/") or any(ord(char) < 32 for char in value):
        return False
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    return all(part not in {"", ".", ".."} and not part.endswith((" ", "."))
               and part.split(".", 1)[0].upper() not in reserved
               for part in value.split("/"))


def _inside(path: Path, base: Path):
    """Reject existing symlinks/junctions as well as lexical path escapes."""
    if not path.absolute().is_relative_to(base.absolute()) or not path.resolve().is_relative_to(base.resolve()):
        raise RuntimeComponentError("component_path_invalid", "组件保存位置无效，请检查工作目录。")
    current = path
    while current != base.parent:
        if current.exists() and (current.is_symlink() or getattr(current, "is_junction", lambda: False)()):
            raise RuntimeComponentError("component_path_invalid", "组件保存位置包含链接，请检查工作目录。")
        if current == base:
            break
        current = current.parent


def _manifest(path: Path):
    value = _json(path)
    if not value:
        raise RuntimeComponentError("component_manifest_missing", "当前版本未提供组件下载信息，请检查软件更新。", 503)
    commit = value.get("release_commit", "")
    components = value.get("components")
    if (value.get("schema") not in (1, 2) or value.get("platform") != "windows" or value.get("arch") != "x64"
            or not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}", commit)
            or not isinstance(value.get("release_version"), str) or not value["release_version"]
            or not isinstance(components, dict) or set(components) != (set(ROOTS) if value.get("schema") == 2 else set(ROOTS) - {"native-edit"})):
        raise RuntimeComponentError("component_manifest_invalid", "组件下载信息不完整，请检查软件更新。", 503)
    for identifier, item in components.items():
        if not isinstance(item, dict):
            raise RuntimeComponentError("component_manifest_invalid", "组件下载信息无效。", 503)
        filename = item.get("filename", "")
        try:
            if value["schema"] == 2:
                if item.get("identity") != IDENTITY or filename != archive_name(identifier, item, value["release_version"], commit):
                    raise ValueError()
            elif "identity" in item:
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            raise RuntimeComponentError("component_manifest_invalid", "组件内容身份未通过检查。", 503) from None
        entries = item.get("entrypoints")
        try:
            url = urlsplit(item.get("url", ""))
            allowed_url = (url.scheme == "https" and url.hostname == "community.invalid"
                           and url.port in {None, 443} and not url.username and not url.password
                           and not url.query and not url.fragment and url.path.startswith("/downloads/components/")
                           and url.path.rsplit("/", 1)[-1] == filename)
        except (ValueError, TypeError):
            allowed_url = False
        if (item.get("root") != ROOTS[identifier] or not isinstance(item.get("version"), str) or not item["version"]
                or not _safe_name(filename) or "/" in filename or not filename.endswith(".zip") or not allowed_url
                or not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"])
                or type(item.get("size")) is not int or not 0 < item["size"] <= MAX_ARCHIVE
                or type(item.get("unpacked_size")) is not int or not 0 < item["unpacked_size"] <= MAX_EXPANDED
                or type(item.get("file_count")) is not int or not 0 < item["file_count"] <= 250000
                or not isinstance(entries, list) or not entries or len(entries) > 30
                or any(not _safe_name(entry) or entry == MARKER for entry in entries)):
            raise RuntimeComponentError("component_manifest_invalid", "组件下载信息未通过检查，请检查软件更新。", 503)
    return value


class RuntimeComponentManager:
    def __init__(self, data_dir, manifest_path=None, *, bundle_root=None, transport=None, probe=None):
        from .runtime_paths import manifest_path as default_manifest_path
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.manifest_path = Path(manifest_path) if manifest_path else default_manifest_path()
        self.bundle_root = Path(bundle_root) if bundle_root else self.manifest_path.parent
        self.root = self.data_dir / "runtimes/bundled"
        self.transport, self.probe = transport, probe or self._probe
        self._lock = threading.RLock()
        self._threads, self._stops, self._jobs, self._leases = {}, {}, {}, {}
        self._pending_states = {}
        self._closed = False
        try:
            self.manifest, self.manifest_error = _manifest(self.manifest_path), None
        except RuntimeComponentError as exc:
            self.manifest, self.manifest_error = None, exc
        for identifier in self.manifest["components"] if self.manifest else ROOTS:
            self._refresh_job(identifier)

    def _item(self, identifier):
        if identifier not in ROOTS:
            raise RuntimeComponentError("component_unknown", "没有找到这个组件。", 404)
        if self.manifest_error:
            raise self.manifest_error
        if identifier not in self.manifest["components"]:
            raise RuntimeComponentError("component_manifest_missing", "当前安装使用内置的原生剪辑环境。", 503)
        return self.manifest["components"][identifier]

    def _target(self, identifier):
        return storage_path(self.root, self._item(identifier), self.manifest["release_commit"], identifier)

    def _acquire(self, identifier, *, timeout=0):
        path = self.root / "jobs" / (identifier + ".lock")
        _inside(path, self.data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return handle
            except OSError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    handle.close()
                    return None
                time.sleep(min(.01, remaining))

    @staticmethod
    def _release(handle):
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def _ready_root(self, identifier, item):
        from .runtime_paths import is_component_ready
        for candidate in (self.bundle_root / item["root"], self._target(identifier)):
            if is_component_ready(candidate, item, self.manifest["release_commit"], identifier):
                _inside(candidate, self.bundle_root if candidate.parent == self.bundle_root else self.root)
                return candidate
        return None

    def _refresh_job(self, identifier):
        """Recover abandoned work even when this observer outlives its installer."""
        with self._lock:
            if identifier in self._leases:
                return self._jobs.get(identifier)
            path = self.root / "jobs" / (identifier + ".json")
            pending = self._pending_states.get(identifier)
            if pending:
                lease = self._acquire(identifier, timeout=.25)
                if lease is not None:
                    try:
                        # Every new installer persists its new ID before starting.
                        # Never flush this process's old outcome over that new job.
                        saved = _json(path)
                        if saved.get('id') not in (None, pending['id']):
                            self._pending_states.pop(identifier, None)
                        else:
                            self._jobs[identifier] = pending
                            _inside(path, self.root)
                            try:_write(path, pending)
                            except OSError:return pending
                            self._pending_states.pop(identifier, None)
                            return pending
                    finally:self._release(lease)
            job = _json(path)
            if job.get("component_id") != identifier:
                return self._jobs.get(identifier)
            if job.get("status") in ACTIVE:
                # A Windows process can exit before its native lock is released.
                # Use the same bounded retry as prepare; the OS lock remains
                # authoritative while another installer is still running.
                lease = self._acquire(identifier, timeout=.25)
                if lease is not None:
                    try:
                        # Only the OS lock establishes that no installer owns the job.
                        # Re-read and persist while holding it, so a new preparation
                        # cannot be overwritten by an observer's stale initial read.
                        job = _json(path)
                        if job.get("component_id") == identifier and job.get("status") in ACTIVE:
                            job.update(status="interrupted", stage="interrupted", message="组件准备已中断，可以继续准备。",
                                       updated_at=_now(), finished_at=_now())
                            self._jobs[identifier] = job
                            self._save(identifier)
                    finally:
                        self._release(lease)
            if job.get("component_id") == identifier:
                self._jobs[identifier] = job
            return self._jobs.get(identifier)

    @property
    def running(self):
        with self._lock:
            return any(thread.is_alive() for thread in self._threads.values())

    def status(self, component_id, owner=None):
        with self._lock:
            base = {"id": component_id, "available": False, "job": None}
            try:
                item = self._item(component_id)
                ready = self._ready_root(component_id, item)
            except RuntimeComponentError as exc:
                return {**base, "status": "unavailable", "message": exc.message, "error_code": exc.code}
            job = self._refresh_job(component_id)
            mine = job and owner is not None and job.get("owner") == str(owner)
            thread = self._threads.get(component_id)
            local_active = bool(component_id in self._leases and thread and thread.is_alive())
            active = bool(job and job.get("status") in ACTIVE) or local_active
            public = {key: value for key, value in job.items() if key != "owner"} if mine and (not active or local_active) else None
            if public and local_active and job.get("status") not in ACTIVE and not ready:
                # The worker publishes its outcome before removing staging
                # files/releasing the native lease. Do not offer an accepted
                # retry while prepare() can only return this old terminal job.
                public.update(status="running", stage="finishing", error=None,
                              message="正在结束本次组件准备。", finished_at=None)
            state = "ready" if ready else ("running" if mine and local_active else "running_other") if active else "error" if mine and job.get("status") == "failed" else "not_ready"
            return {**base, "status": state, "available": bool(ready), "root": str(ready or self._target(component_id)),
                    "path": str(ready or self._target(component_id)), "version": item["version"],
                    "download_bytes": item["size"], "required_free_bytes": item["size"] + item["unpacked_size"] + 64 * 1024**2,
                    "message": "" if ready else "另一项组件准备正在进行。" if active and not (mine and local_active) else "可按需要准备组件。",
                    "job": public if not ready else None}

    def _save(self, identifier, **fields):
        with self._lock:
            job = self._jobs[identifier]
            job.update(fields, updated_at=_now())
            path = self.root / "jobs" / (identifier + ".json")
            _inside(path, self.root)
            try:_write(path, job)
            except OSError:
                self._pending_states[identifier] = deepcopy(job)
                raise
            else:self._pending_states.pop(identifier, None)

    def prepare(self, owner, component_id):
        if not owner:
            raise RuntimeComponentError("component_owner_required", "请先登录再准备组件。", 401)
        with self._lock:
            item = self._item(component_id)
            if self._closed:
                raise RuntimeComponentError("component_closed", "工作台正在关闭，请重新打开后再准备组件。")
            if self._ready_root(component_id, item) or component_id in self._leases:
                return self.status(component_id, owner)
            _inside(self.root, self.data_dir)
            self.root.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.root).free < item["size"] + item["unpacked_size"] + 64 * 1024**2:
                raise RuntimeComponentError("component_disk_space", "工作目录可用空间不足，请释放空间后继续。")
            # Decide and start under one execution lock. On Windows a terminated
            # process can be signalled before its file lock becomes acquirable;
            # a bounded acquisition handles that cleanup interval without
            # returning the cached running job as a newly accepted preparation.
            lease = self._acquire(component_id, timeout=.25)
            if lease is None:
                return {**self.status(component_id, owner), "status": "running_other",
                        "message": "另一项组件准备正在进行。"}
            if self._ready_root(component_id, item):
                self._release(lease)
                return self.status(component_id, owner)
            self._leases[component_id] = lease
            job_id = uuid.uuid4().hex
            previous = self._jobs.get(component_id)
            previous_pending = self._pending_states.get(component_id)
            self._jobs[component_id] = {"id": job_id, "component_id": component_id, "owner": str(owner),
                "status": "queued", "stage": "queued", "message": "等待准备组件。", "created_at": _now(),
                "downloaded_bytes": 0, "total_bytes": item["size"], "reused_bytes": 0, "progress": 0,
                "error": None, "release_commit": self.manifest["release_commit"]}
            try:self._save(component_id)
            except OSError as exc:
                self._leases.pop(component_id, None)
                self._release(lease)
                if previous is None:self._jobs.pop(component_id, None)
                else:self._jobs[component_id] = previous
                if previous_pending is None:self._pending_states.pop(component_id, None)
                else:self._pending_states[component_id] = previous_pending
                raise RuntimeComponentError('component_state_write_failed',
                    '组件准备状态暂时无法保存，请检查工作目录后重试。',
                    details={'error_type':type(exc).__name__,'errno':exc.errno,'winerror':getattr(exc,'winerror',None)}) from None
            stop = self._stops[component_id] = threading.Event()
            thread = threading.Thread(target=self._install, args=(component_id, stop), daemon=True,
                                      name="component-" + component_id)
            self._threads[component_id] = thread
            thread.start()
            return self.status(component_id, owner)

    def cancel(self, owner, component_id):
        with self._lock:
            self._item(component_id)
            job = self._refresh_job(component_id)
            if not owner or not job or job.get("owner") != str(owner):
                raise RuntimeComponentError("component_job_not_found", "没有找到可取消的组件准备任务。", 404)
            if job.get("status") in ACTIVE:
                thread = self._threads.get(component_id)
                if (component_id not in self._leases or not thread or not thread.is_alive()
                        or component_id not in self._stops):
                    raise RuntimeComponentError("component_busy", "组件正在另一个工作台窗口准备，请在原窗口取消。")
                self._stops[component_id].set()
                self._save(component_id, message="正在取消准备，已下载的文件会保留。")
            return self.status(component_id, owner)

    def shutdown(self, timeout=15):
        with self._lock:
            self._closed = True
            for stop in self._stops.values():
                stop.set()
            threads = list(self._threads.values())
        deadline = time.monotonic() + timeout
        for thread in threads:
            thread.join(max(0, deadline - time.monotonic()))
        return all(not thread.is_alive() for thread in threads)

    def _download(self, identifier, item, stop):
        folder = self.root / ".downloads"
        _inside(folder, self.root)
        folder.mkdir(parents=True, exist_ok=True)
        archive = folder / (item["sha256"] + ".zip")
        partial = archive.with_suffix(".part")
        for path in (archive, partial):
            _inside(path, self.root)
        for source in (self.bundle_root / item["filename"], self.bundle_root / "components" / item["filename"], archive):
            if source.is_file() and source.stat().st_size == item["size"] and _digest(source, stop) == item["sha256"]:
                self._save(identifier, downloaded_bytes=item["size"], reused_bytes=item["size"], progress=100)
                return source
        position = partial.stat().st_size if partial.is_file() else 0
        if position > item["size"] or (position == item["size"] and _digest(partial, stop) != item["sha256"]):
            partial.unlink()
            position = 0
        if position == item["size"]:
            os.replace(partial, archive)
            self._save(identifier, downloaded_bytes=position, reused_bytes=position, progress=100)
            return archive
        self._save(identifier, downloaded_bytes=position, reused_bytes=position, progress=100 * position / item["size"])
        from .public_distribution import sources
        candidates = sources("components", item["sha256"], item["filename"], item["url"])
        source = candidates[0]
        started, initial, last = time.monotonic(), position, 0.0
        with partial.open("ab") as output, httpx.Client(transport=self.transport, timeout=httpx.Timeout(30, connect=10),
                                                       follow_redirects=False, trust_env=False) as client:
            def response(value):
                nonlocal position, initial
                value.raise_for_status()
                if value.headers.get("content-encoding", "identity").lower() != "identity":
                    raise RuntimeComponentError("component_download_invalid", "组件下载响应异常，请稍后重试。")
                if value.status_code not in {200, 206}:
                    raise RuntimeComponentError("component_download_invalid", "组件下载响应异常，请稍后重试。")
                if value.status_code == 206:
                    expected = f"bytes {position}-"
                    content_range = value.headers.get("content-range", "")
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
                    if (not match or not content_range.startswith(expected) or int(match[3]) != item["size"]
                            or int(match[2]) != item["size"] - 1):
                        raise RuntimeComponentError("component_download_range", "组件下载续传信息异常，请稍后重试。")
                elif position:
                    output.seek(0)
                    output.truncate()
                    position = initial = 0
                    self._save(identifier, reused_bytes=0)
                length = value.headers.get("content-length")
                if length is not None and (not length.isdigit() or int(length) != item["size"] - position):
                    raise RuntimeComponentError("component_download_size", "组件下载大小异常，请稍后重试。")

            def chunk(value):
                nonlocal position, last
                if position + len(value) > item["size"]:
                    raise RuntimeComponentError("component_download_size", "组件下载大小超出预期，请稍后重试。")
                output.write(value)
                position += len(value)
                now = time.monotonic()
                if now - last >= .15 or position == item["size"]:
                    speed = (position - initial) / max(.01, now - started)
                    self._save(identifier, downloaded_bytes=position, progress=100 * position / item["size"],
                               download_speed_bytes=speed, remaining_seconds=(item["size"] - position) / speed if speed else None,
                               download_source_host=urlsplit(source.url).hostname, download_source_label=source.label)
                    last = now
            try:
                failure = None
                for source in candidates:
                    if stop.is_set():
                        raise SourceCancelled()
                    try:
                        stream_download(client, source, headers={"Range": f"bytes={position}-"} if position else {},
                                        on_response=response, on_chunk=chunk, cancel_event=stop,
                                        deadline=time.monotonic() + 7200, slow_window_seconds=None)
                        output.flush()
                        if position == item["size"] and _digest(partial, stop) == item["sha256"]:
                            failure = None
                            break
                        if position == item["size"]:
                            output.seek(0); output.truncate(); position = 0
                        raise RuntimeComponentError("component_hash_mismatch", "组件文件校验失败，请重新准备。")
                    except (httpx.HTTPError, RuntimeComponentError, SourcePolicyError, SourceDownloadTimeout, SourceSlow) as exc:
                        failure = exc
                if failure is not None:
                    raise failure
            finally:
                output.flush()
                self._save(identifier, downloaded_bytes=position, progress=100 * position / item["size"])
        if position != item["size"] or _digest(partial, stop) != item["sha256"]:
            # A complete corrupt archive cannot be resumed. A short transfer can.
            if position == item["size"]:
                partial.unlink(missing_ok=True)
            raise RuntimeComponentError("component_hash_mismatch", "组件文件校验失败，请重新准备。")
        os.replace(partial, archive)
        return archive

    def _extract(self, archive, stage, item, stop):
        with zipfile.ZipFile(archive) as packed:
            members = packed.infolist()
            paths, files, expanded = set(), 0, 0
            if len(members) > item["file_count"] * 3 + 1000:
                raise RuntimeComponentError("component_archive_invalid", "组件压缩包内容异常。")
            for entry in members:
                name = entry.filename.rstrip("/") if entry.is_dir() else entry.filename
                original = entry.orig_filename.rstrip("/") if entry.is_dir() else entry.orig_filename
                mode = entry.external_attr >> 16
                if (not _safe_name(name) or not _safe_name(original) or original != name
                        or name.casefold() == MARKER.casefold() or name.casefold() in paths
                        or stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}
                        or entry.flag_bits & 1):
                    raise RuntimeComponentError("component_archive_invalid", "组件压缩包包含无效文件或路径。")
                paths.add(name.casefold())
                if not entry.is_dir():
                    files += 1
                    expanded += entry.file_size
                if expanded > item["unpacked_size"] or files > item["file_count"]:
                    raise RuntimeComponentError("component_archive_size", "组件展开大小超出预期。")
            if files != item["file_count"] or expanded != item["unpacked_size"]:
                raise RuntimeComponentError("component_archive_size", "组件文件数量或大小与下载信息不符。")
            for entry in members:
                if stop.is_set():
                    raise SourceCancelled()
                target = stage.joinpath(*PurePosixPath(entry.filename).parts)
                _inside(target, stage)
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with packed.open(entry) as source, target.open("xb") as output:
                    while data := source.read(1024 * 1024):
                        if stop.is_set():
                            raise SourceCancelled()
                        written += len(data)
                        if written > entry.file_size:
                            raise RuntimeComponentError("component_archive_size", "组件文件展开大小异常。")
                        output.write(data)
                if written != entry.file_size:
                    raise RuntimeComponentError("component_archive_size", "组件文件未能完整展开。")
        if any(not (stage / entry).is_file() for entry in item["entrypoints"]):
            raise RuntimeComponentError("component_entry_missing", "组件缺少必要文件，请重新准备。")

    @staticmethod
    def _probe(identifier, root, stop):
        from .runtime_paths import shared_node
        if stop.is_set():
            raise SourceCancelled()
        environment = os.environ.copy()
        if identifier == "customer-service":
            command = [str(root / "electron/electron.exe"), "-e", "if(!process.versions.electron)process.exit(2)"]
            environment["ELECTRON_RUN_AS_NODE"] = "1"
        elif identifier == "native-edit":
            from .adu_edit_runtime import PYTHON_DEPENDENCY_PROBE
            for name in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
                environment.pop(name, None)
            script = PYTHON_DEPENDENCY_PROBE + "\nimport subprocess,os\n" + (
                "options={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}\n"
                "root=Path(sys.argv[1])\n"
                "for name,flag in [('node.exe','--version'),('ffmpeg.exe','-version'),('ffprobe.exe','-version')]:\n"
                " subprocess.run([str(root/'bin'/name),flag],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,**options)\n")
            command = [str(root / "python/python.exe"), "-I", "-B", "-c", script, str(root)]
        else:
            from .render_browser import pinned_browser
            from .media_runner import MediaFailure
            try:
                browser = pinned_browser(root / "runtime")
            except MediaFailure as exc:
                raise RuntimeComponentError(exc.code, exc.message) from exc
            # Merely requiring the JS package misses Windows spawn/path errors
            # in its native compositor tools. Exercise the real binaries too.
            script = ("const p=require('path'),c=require('child_process'),root=process.argv[1];"
                "require(p.join(root,'@remotion/renderer'));"
                "for(const name of ['ffmpeg.exe','ffprobe.exe']){"
                "const r=c.spawnSync(p.join(root,'@remotion/compositor-win32-x64-msvc',name),['-version'],"
                "{encoding:'utf8',timeout:10000,windowsHide:true});"
                "if(r.error)throw r.error;if(r.status!==0)throw Error(name+' exit '+r.status+' '+(r.stderr||r.stdout||''));}"
                "(async()=>{const b=await require(p.join(root,'@remotion/renderer')).openBrowser('chrome',"
                "{browserExecutable:process.argv[2],chromeMode:'headless-shell',chromiumOptions:{headless:true},logLevel:'error'});"
                "try{await b.pages();}finally{await b.close({silent:true});}})()"
                ".catch(e=>{console.error(e);process.exitCode=1});")
            command = [str(shared_node(root / "runtime")), "-e", script, str(root / "runtime/node_modules"), browser]
        process = None
        owned_job = None
        # File-backed capture cannot deadlock on a full stderr pipe. Only a
        # bounded, path-redacted tail enters the owned job's failure evidence.
        with tempfile.TemporaryFile() as captured:
            def details():
                captured.seek(0, os.SEEK_END)
                size = captured.tell()
                captured.seek(max(0, size - 16384))
                output = captured.read().decode("utf-8", errors="replace")
                for path in (str(root), Path(root).as_posix()):
                    output = output.replace(path, "<component>")
                return {"exit_code": process.returncode if process else None,
                        "output": output, "output_truncated": size > 16384,
                        "root_utf16_units": len(str(root).encode("utf-16-le", "surrogatepass")) // 2}
            try:
                if identifier == "video-render":
                    from .render_process import spawn_owned
                    process, owned_job = spawn_owned(command, stdin=subprocess.DEVNULL, stdout=captured,
                                                    stderr=subprocess.STDOUT, env=environment)
                else:
                    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=captured,
                                               stderr=subprocess.STDOUT, env=environment, **child_options())
                deadline = time.monotonic() + (60 if identifier == "video-render" else 20)
                while process.poll() is None:
                    if stop.wait(.1):
                        raise SourceCancelled()
                    if time.monotonic() >= deadline:
                        terminate_tree(process)
                        raise RuntimeComponentError("component_probe_failed", "组件运行检查超时，请重新准备或检查系统环境。", details=details())
                if process.returncode:
                    raise RuntimeComponentError("component_probe_failed", f"组件运行检查未通过（退出码 {process.returncode}），请重新准备。", details=details())
            except OSError as error:
                raise RuntimeComponentError("component_probe_failed", "组件无法正常启动，请重新准备或检查系统环境。",
                    details={"error_type": type(error).__name__, "errno": error.errno,
                             "winerror": getattr(error, "winerror", None)}) from None
            finally:
                if process is not None:
                    if identifier == "video-render":
                        from .render_process import reap_owned
                        reap_owned(process, owned_job)
                    elif process.poll() is None:
                        terminate_tree(process)

    def _install(self, identifier, stop):
        item = self._item(identifier)
        target = self._target(identifier)
        # Keep the job suffix separate from the content path: native Windows
        # tools still impose MAX_PATH on some executables and resource files.
        stage = staging_path(self.root, identifier, self._jobs[identifier]["id"])
        try:
            _inside(stage, self.root)
            _inside(target, self.root)
            self._save(identifier, status="running", stage="download", message="正在下载组件。", stage_started_at=_now())
            archive = self._download(identifier, item, stop)
            if stop.is_set():
                raise SourceCancelled()
            stage.mkdir(parents=True)
            self._save(identifier, stage="extract", message="正在解压组件。", stage_started_at=_now())
            self._extract(archive, stage, item, stop)
            self._save(identifier, stage="verify", message="正在检查组件能否运行。", stage_started_at=_now())
            self.probe(identifier, stage, stop)
            with self._lock:
                if stop.is_set() or self._closed:
                    raise SourceCancelled()
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    # Retain a damaged prior copy for diagnosis; never replace live files.
                    previous = target.with_name(identifier + ".previous-" + uuid.uuid4().hex)
                    _inside(previous, self.root)
                    _rename_component(target, previous, stop)
                _rename_component(stage, target, stop)
            # Relocation may expose another native-loader path limit. Keep the
            # target unmarked/ineligible until it runs from its final location.
            self._save(identifier, verification_location="installed", message="正在确认组件在实际目录中可用。")
            self.probe(identifier, target, stop)
            with self._lock:
                if stop.is_set() or self._closed:
                    raise SourceCancelled()
                _write(target / MARKER, component_marker(item, self.manifest["release_commit"], identifier))
                self._save(identifier, status="succeeded", stage="ready", message="组件准备完成。", finished_at=_now())
        except SourceCancelled:
            try:self._save(identifier, status="cancelled", stage="cancelled", message="准备已取消，已下载的文件会保留。", finished_at=_now())
            except OSError:pass  # _save retained the exact outcome for a guarded later flush.
        except Exception as exc:
            message = exc.message if isinstance(exc, RuntimeComponentError) else "组件准备未完成，请检查网络和工作目录后重试。"
            code = exc.code if isinstance(exc, RuntimeComponentError) else "component_install_failed"
            error = {"code": code, "message": message}
            if isinstance(exc, RuntimeComponentError) and exc.details is not None:
                error["details"] = exc.details
            else:
                error['details'] = {'error_type': type(exc).__name__}
                if isinstance(exc, OSError):
                    error['details'].update(errno=exc.errno, winerror=getattr(exc, 'winerror', None))
            try:
                self._save(identifier, status="failed", failure_stage=self._jobs[identifier].get("stage"), stage="failed",
                           message=message, error=error, finished_at=_now())
            except OSError:pass  # The worker must still release its lease and retain the failure.
        finally:
            try:
                if stage.exists():
                    _inside(stage, self.root)
                    shutil.rmtree(stage)
            finally:
                with self._lock:
                    lease = self._leases.pop(identifier, None)
                    if lease is not None:
                        self._release(lease)
