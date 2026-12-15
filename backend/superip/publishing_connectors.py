"""Signed, independently updated publishing code; never downloads during import.

The host keeps account ownership and the durable submission boundary. These
packages are trusted code signed by the release authority, not a Python sandbox.
Sources are verified and imported from memory: neither ZIP paths nor cached pyc
files can become executable input. See docs/contracts/publishing-connectors-v1.md.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib
import importlib.abc
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import threading
import time
from types import ModuleType, SimpleNamespace
import uuid
import zipfile

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import __version__
from .update_trust import DOWNLOAD_ORIGIN, PUBLIC_KEYS, canonical, version_tuple


ABI = 1
from .publishing_platform_registry import NATIVE_PLATFORMS as PLATFORMS
LEGACY_FILES = frozenset({"engine.py", "bridge.py", "payloads.py", "douyin.py", "wechat.py",
                   "cos.py", "receipts.py", "response.py", "defaults.py", "status.py"})
FILES = LEGACY_FILES | {"creator_api.py", "bilibili.py", "kuaishou.py"}
MAX_MANIFEST = 64 * 1024
MAX_ARCHIVE = 8 * 1024 * 1024
MAX_SOURCE = 2 * 1024 * 1024
MAX_EXPANDED = 16 * 1024 * 1024
BASE_URL = DOWNLOAD_ORIGIN + "/downloads/publishing-connectors"
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
_IMPORT_LOCK = threading.RLock()


class ConnectorError(Exception):
    def __init__(self, code, message, status=409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _invalid():
    return ConnectorError("publishing_connector_invalid", "发布连接更新校验失败，原有版本已保留", 422)


def _platform(value):
    if not isinstance(value, str) or value not in PLATFORMS:
        raise ConnectorError("publishing_platform_invalid", "请选择支持的平台", 422)
    return value


def latest_url(platform):
    return f"{BASE_URL}/{_platform(platform)}/latest.json"


def archive_url(platform, version, revision, digest):
    return f"{BASE_URL}/{platform}/{version}/r{revision}-{digest[:16]}.zip"


def _object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _decode_json(raw):
    if len(raw) > MAX_MANIFEST:
        raise _invalid()
    try:
        return json.loads(raw, object_pairs_hook=_object_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError):
        raise _invalid() from None


def validate_manifest(envelope, *, platform=None, keys=None, client_version=__version__,
                      now=None, allow_expired=False):
    """Compatibility errors are emitted only after signature and all fields verify."""
    try:
        if type(envelope) is not dict or set(envelope) != {"manifest", "key_id", "signature"}:
            raise ValueError()
        if not isinstance(envelope["key_id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", envelope["key_id"]):
            raise ValueError()
        value = envelope["manifest"]
        key = (PUBLIC_KEYS if keys is None else keys)[envelope["key_id"]]
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key, validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(value))
        expected = {"kind", "schema", "abi", "platform", "version", "revision", "minimum_client",
                    "issued_at", "expires_at", "archive", "files"}
        if type(value) is not dict or set(value) != expected or value["kind"] != "superip-publishing-connector":
            raise ValueError()
        if type(value["schema"]) is not int or value["schema"] != 1:
            raise ValueError()
        if type(value["abi"]) is not int or not 1 <= value["abi"] <= 1000:
            raise ValueError()
        if value["platform"] not in PLATFORMS or platform is not None and value["platform"] != platform:
            raise ValueError()
        version_tuple(value["version"])
        minimum = version_tuple(value["minimum_client"])
        if type(value["revision"]) is not int or not 1 <= value["revision"] <= 2**31 - 1:
            raise ValueError()
        issued = datetime.fromisoformat(value["issued_at"].replace("Z", "+00:00"))
        expires = datetime.fromisoformat(value["expires_at"].replace("Z", "+00:00"))
        now = now or datetime.now(timezone.utc)
        if issued.tzinfo is None or expires.tzinfo is None or not issued < expires or issued > now:
            raise ValueError()
        if not allow_expired and now >= expires:
            raise ValueError()
        archive = value["archive"]
        if type(archive) is not dict or set(archive) != {"url", "size", "sha256"}:
            raise ValueError()
        if not isinstance(archive["sha256"], str) or not _HASH.fullmatch(archive["sha256"]):
            raise ValueError()
        if type(archive["size"]) is not int or not 1 <= archive["size"] <= MAX_ARCHIVE:
            raise ValueError()
        if archive["url"] != archive_url(value["platform"], value["version"], value["revision"], archive["sha256"]):
            raise ValueError()
        files = value["files"]
        if type(files) is not dict or set(files) not in (FILES, LEGACY_FILES):
            raise ValueError()
        if value["platform"] in {"bilibili", "kuaishou"} and set(files) != FILES:
            raise ValueError()
        total = 0
        for info in files.values():
            if type(info) is not dict or set(info) != {"sha256", "size"}:
                raise ValueError()
            if type(info["size"]) is not int or not 1 <= info["size"] <= MAX_SOURCE:
                raise ValueError()
            if not isinstance(info["sha256"], str) or not _HASH.fullmatch(info["sha256"]):
                raise ValueError()
            total += info["size"]
        if total > MAX_EXPANDED:
            raise ValueError()
    except Exception:
        raise _invalid() from None
    if value["abi"] != ABI or minimum > version_tuple(client_version):
        raise ConnectorError("publishing_connector_client_upgrade_required",
                             "此发布连接更新需要新版客户端，请先在软件更新中升级", 409)
    return deepcopy(value)


def verify_archive(raw, manifest):
    """Return verified source bytes without extracting or importing any code."""
    try:
        archive = manifest["archive"]
        if len(raw) != archive["size"] or hashlib.sha256(raw).hexdigest() != archive["sha256"]:
            raise ValueError()
        result = {}
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            entries = bundle.infolist()
            if len(entries) != len(manifest["files"]) or {entry.filename for entry in entries} != set(manifest["files"]):
                raise ValueError()
            for entry in entries:
                mode = stat.S_IFMT(entry.external_attr >> 16)
                info = manifest["files"][entry.filename]
                if (entry.is_dir() or mode not in (0, stat.S_IFREG) or entry.flag_bits & 1
                        or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or entry.file_size != info["size"]):
                    raise ValueError()
                with bundle.open(entry) as source:
                    content = source.read(info["size"] + 1)
                if len(content) != info["size"] or hashlib.sha256(content).hexdigest() != info["sha256"]:
                    raise ValueError()
                # Compile checks syntax without executing top-level statements.
                compile(content.decode("utf-8"), f"<publishing-connector/{entry.filename}>", "exec")
                result[entry.filename] = content
        return result
    except Exception:
        raise _invalid() from None


def _is_link(path):
    if path.is_symlink():
        return True
    try:
        return bool(getattr(path.stat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    except FileNotFoundError:
        return False


def _safe_path(root, *parts):
    path = root
    for part in parts:
        path = path / part
        if _is_link(path):
            raise _invalid()
    return path


def _read(path, maximum):
    if _is_link(path) or not path.is_file() or path.stat().st_size > maximum:
        raise _invalid()
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise _invalid()
    return raw


def _write_atomic(path, raw):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as destination:
            destination.write(raw)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _file_lock(root, timeout=10):
    root.mkdir(parents=True, exist_ok=True)
    key = str(root)
    with _LOCKS_GUARD:
        thread_lock = _LOCKS.setdefault(key, threading.RLock())
    if not thread_lock.acquire(timeout=timeout):
        raise ConnectorError("publishing_connector_busy", "正在更新发布连接，请稍后重试")
    handle = None
    locked = False
    try:
        lock_path = _safe_path(root, ".update.lock")
        handle = lock_path.open("a+b")
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ConnectorError("publishing_connector_busy", "正在更新发布连接，请稍后重试") from None
                time.sleep(0.05)
        yield
    finally:
        if handle is not None:
            try:
                if locked:
                    handle.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
        thread_lock.release()


class _SourceImporter(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self):
        self.packages = {}

    def find_spec(self, fullname, path=None, target=None):
        parent, _, name = fullname.rpartition(".")
        if parent in self.packages and name + ".py" in self.packages[parent]:
            return importlib.util.spec_from_loader(fullname, self, origin=f"<{fullname}>")
        return None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        parent, _, name = module.__name__.rpartition(".")
        source = self.packages[parent][name + ".py"]
        module.__file__ = f"<{module.__name__}>"
        exec(compile(source.decode("utf-8"), module.__file__, "exec"), module.__dict__)


_IMPORTER = _SourceImporter()


def _runtime(namespace):
    engine = importlib.import_module(namespace + ".engine")
    receipts = importlib.import_module(namespace + ".receipts")
    response = importlib.import_module(namespace + ".response")
    status = importlib.import_module(namespace + ".status")
    exports = {"NativePublisher": engine.NativePublisher, "read_douyin_work": receipts.read_douyin_work,
               "refresh_target": status.refresh_target, "receipt_from_response": response.receipt_from_response}
    if not all(callable(value) for value in exports.values()):
        raise ValueError("invalid connector exports")
    return SimpleNamespace(**exports)


class PublishingConnectors:
    def __init__(self, root, *, keys=None, client_version=__version__, transport=None):
        # Resolve the user-selected data root once; internal junctions are rejected.
        self.root = Path(root).resolve()
        self.keys, self.client_version, self.transport = keys, client_version, transport

    def _validate(self, envelope, platform=None, *, allow_expired=False):
        return validate_manifest(envelope, platform=platform, keys=self.keys,
                                 client_version=self.client_version, allow_expired=allow_expired)

    def _state_path(self, platform):
        return _safe_path(self.root, _platform(platform), "active.json")

    def _state(self, platform):
        path = self._state_path(platform)
        if not path.exists():
            return {"active": {"kind": "builtin", "platform": platform, "host_version": self.client_version}, "rollback_highest": 0}
        state = _decode_json(_read(path, MAX_MANIFEST))
        if (type(state) is not dict or set(state) != {"active", "rollback_highest"}
                or type(state["rollback_highest"]) is not int or not 0 <= state["rollback_highest"] <= 2**31 - 1):
            raise _invalid()
        self._reference(state["active"], platform=platform)
        # An explicit rollback selects the current built-in version for new work.
        # Existing batch references keep their original host_version and load()
        # rejects them after a full client upgrade instead of silently swapping.
        if state["active"]["kind"] == "builtin":
            state["active"]["host_version"] = self.client_version
        return state

    def _reference(self, reference, *, platform=None):
        if type(reference) is not dict:
            raise _invalid()
        expected = {"kind", "platform"}
        kind = reference.get("kind")
        if kind == "package":
            expected |= {"revision", "sha256"}
        elif kind == "builtin":
            expected.add("host_version")
        if set(reference) != expected or not isinstance(kind, str) or kind not in {"builtin", "package"}:
            raise _invalid()
        if reference["platform"] not in PLATFORMS or platform is not None and reference["platform"] != platform:
            raise _invalid()
        if kind == "builtin":
            try:
                version_tuple(reference["host_version"])
            except ValueError:
                raise _invalid() from None
        if kind == "package" and (type(reference["revision"]) is not int or not 1 <= reference["revision"] <= 2**31 - 1
                                  or not isinstance(reference["sha256"], str) or not _HASH.fullmatch(reference["sha256"])):
            raise _invalid()
        return reference

    def _package_path(self, reference):
        return _safe_path(self.root, reference["platform"], "packages",
                          f"r{reference['revision']}-{reference['sha256']}")

    def _cached(self, reference):
        self._reference(reference)
        package = self._package_path(reference)
        envelope = _decode_json(_read(_safe_path(package, "manifest.json"), MAX_MANIFEST))
        manifest = self._validate(envelope, reference["platform"], allow_expired=True)
        if (manifest["revision"] != reference["revision"]
                or manifest["archive"]["sha256"] != reference["sha256"]):
            raise _invalid()
        raw = _read(_safe_path(package, "package.zip"), MAX_ARCHIVE)
        return manifest, verify_archive(raw, manifest)

    def snapshot(self, platform):
        """Pin before work starts. Updates never modify this serializable reference."""
        reference = self._state(_platform(platform))["active"]
        if reference["kind"] == "package":
            self._cached(reference)
        return deepcopy(reference)

    def _metadata(self, reference):
        if reference["kind"] == "builtin":
            return {"platform": reference["platform"], "source": "builtin", "revision": 0,
                    "version": self.client_version, "minimum_client": self.client_version}
        manifest, _ = self._cached(reference)
        return {"platform": reference["platform"], "source": "package", "revision": manifest["revision"],
                "version": manifest["version"], "minimum_client": manifest["minimum_client"],
                "sha256": manifest["archive"]["sha256"]}

    def status(self):
        result = {}
        for platform in PLATFORMS:
            try:
                result[platform] = self._metadata(self.snapshot(platform))
            except (ConnectorError, OSError) as error:
                result[platform] = {"platform": platform, "source": "unavailable",
                                    "error": {"code": getattr(error, "code", "publishing_connector_unavailable"),
                                              "message": getattr(error, "message", "发布连接暂不可用，请检查更新后重试")}}
        return {"abi": ABI, "platforms": result}

    def _accepted(self, platform):
        directory = _safe_path(self.root, platform, "accepted")
        result = {}
        for path in directory.glob("r*.json") if directory.exists() else ():
            envelope = _decode_json(_read(path, MAX_MANIFEST))
            manifest = self._validate(envelope, platform, allow_expired=True)
            if path.name != f"r{manifest['revision']}.json":
                raise _invalid()
            result[manifest["revision"]] = manifest
        return result

    def _fetch(self, url, maximum, *, size=None):
        # The only callers supply fixed latest_url or a signature-validated archive URL.
        raw = bytearray()
        deadline = time.monotonic() + 45
        try:
            with httpx.Client(timeout=httpx.Timeout(20, connect=10), follow_redirects=False,
                              trust_env=False, transport=self.transport) as client:
                with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                    if response.status_code != 200:
                        raise httpx.HTTPStatusError("unavailable", request=response.request, response=response)
                    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                        raise _invalid()
                    length = response.headers.get("content-length")
                    if length is not None and (not 0 <= int(length) <= maximum or size is not None and int(length) != size):
                        raise _invalid()
                    for chunk in response.iter_bytes():
                        if time.monotonic() > deadline:
                            raise httpx.TimeoutException("download deadline exceeded")
                        if len(raw) + len(chunk) > maximum:
                            raise _invalid()
                        raw.extend(chunk)
            if size is not None and len(raw) != size:
                raise _invalid()
            return bytes(raw)
        except ConnectorError:
            raise
        except (httpx.HTTPError, ValueError, OSError):
            raise ConnectorError("publishing_connector_network_unavailable",
                                 "暂时无法检查发布连接更新，当前版本已保留", 503) from None

    def update(self, platform):
        platform = _platform(platform)
        envelope = _decode_json(self._fetch(latest_url(platform), MAX_MANIFEST))
        manifest = self._validate(envelope, platform)
        # All mutation checks repeat under the process lock after the download.
        with _file_lock(self.root):
            unchanged = self._unchanged(manifest)
            if unchanged:
                return unchanged
        raw = self._fetch(manifest["archive"]["url"], MAX_ARCHIVE, size=manifest["archive"]["size"])
        return self._install(envelope, raw)

    def _unchanged(self, manifest):
        platform, revision = manifest["platform"], manifest["revision"]
        accepted = self._accepted(platform)
        state = self._state(platform)
        active = state["active"]
        # The current pin and rollback floor still prevent an automatic
        # downgrade if an accepted-history file was accidentally removed.
        highest = max(max(accepted, default=0), state["rollback_highest"],
                      active.get("revision", 0))
        if active["kind"] == "package" and active["revision"] not in accepted:
            try:
                accepted[active["revision"]], _ = self._cached(active)
            except (ConnectorError, OSError):
                pass
        if revision < highest:
            raise ConnectorError("publishing_connector_older", "发布连接更新版本较旧，当前版本已保留")
        if highest in accepted and version_tuple(manifest["version"]) < version_tuple(accepted[highest]["version"]):
            raise ConnectorError("publishing_connector_older", "发布连接更新版本较旧，当前版本已保留")
        if revision in accepted and canonical(accepted[revision]) != canonical(manifest):
            raise ConnectorError("publishing_connector_conflict", "发布连接更新版本冲突，当前版本已保留")
        if active.get("revision") == revision and active.get("sha256") != manifest["archive"]["sha256"]:
            raise ConnectorError("publishing_connector_conflict", "发布连接更新版本冲突，当前版本已保留")
        reference = {"kind": "package", "platform": platform, "revision": revision, "sha256": manifest["archive"]["sha256"]}
        if state["active"] == reference:
            try:
                return {"updated": False, "current": self._metadata(state["active"])}
            except (ConnectorError, OSError):
                # The identical signed update may repair missing/corrupt cache
                # bytes. Do not reinterpret an unusable cache as "up to date".
                return None
        if revision <= state["rollback_highest"]:
            return {"updated": False, "current": self._metadata(state["active"])}
        # Same accepted revision can finish an interrupted activation, unless the
        # user explicitly rolled back. A higher revision ends that rollback hold.
        return None

    def install(self, envelope, archive_path):
        return self._install(envelope, _read(Path(archive_path), MAX_ARCHIVE))

    def _install(self, envelope, raw):
        manifest = self._validate(envelope)
        verify_archive(raw, manifest)
        platform = manifest["platform"]
        reference = {"kind": "package", "platform": platform, "revision": manifest["revision"],
                     "sha256": manifest["archive"]["sha256"]}
        with _file_lock(self.root):
            unchanged = self._unchanged(manifest)
            if unchanged:
                return unchanged
            package = self._package_path(reference)
            package.parent.mkdir(parents=True, exist_ok=True)
            if package.exists():
                try:
                    self._cached(reference)
                except (ConnectorError, OSError):
                    # Both replacement files have already passed signature and
                    # complete archive verification, and their expected digest
                    # is unchanged. Replacing exact files preserves pinned refs
                    # and never exposes partially written executable bytes.
                    if not package.is_dir():
                        raise _invalid() from None
                    _write_atomic(_safe_path(package, "package.zip"), raw)
                    _write_atomic(_safe_path(package, "manifest.json"), canonical(envelope))
            else:
                staging = _safe_path(package.parent, ".staging-" + uuid.uuid4().hex)
                staging.mkdir()
                try:
                    _write_atomic(staging / "manifest.json", canonical(envelope))
                    _write_atomic(staging / "package.zip", raw)
                    if (not staging.resolve().is_relative_to(self.root)
                            or not package.resolve().is_relative_to(self.root)):
                        raise _invalid()
                    os.replace(staging, package)
                finally:
                    # Only our two exact temporary files; never recursive deletion.
                    if staging.exists():
                        (staging / "manifest.json").unlink(missing_ok=True)
                        (staging / "package.zip").unlink(missing_ok=True)
                        staging.rmdir()
            # The package is already signature/hash/size verified. Import its
            # required ABI before changing accepted history or active state; a
            # missing dependency/export must leave the working version active.
            self.load(reference)
            accepted = _safe_path(self.root, platform, "accepted")
            accepted.mkdir(parents=True, exist_ok=True)
            history = _safe_path(accepted, f"r{manifest['revision']}.json")
            if not history.exists():
                _write_atomic(history, canonical(envelope))
            _write_atomic(self._state_path(platform), canonical({"active": reference, "rollback_highest": 0}))
            return {"updated": True, "current": self._metadata(reference)}

    def rollback(self, platform, revision):
        platform = _platform(platform)
        if type(revision) is not int or revision < 0:
            raise ConnectorError("publishing_connector_revision_invalid", "请选择已有的发布连接版本", 422)
        with _file_lock(self.root):
            accepted = self._accepted(platform)
            previous = self._state(platform)
            reference = {"kind": "builtin", "platform": platform, "host_version": self.client_version}
            if revision:
                if revision not in accepted:
                    raise ConnectorError("publishing_connector_revision_missing", "此发布连接版本尚未保存", 404)
                manifest = accepted[revision]
                reference = {"kind": "package", "platform": platform, "revision": revision,
                             "sha256": manifest["archive"]["sha256"]}
                self._cached(reference)
            self._state_path(platform).parent.mkdir(parents=True, exist_ok=True)
            highest = max(max(accepted, default=0), previous["rollback_highest"], previous["active"].get("revision", 0))
            _write_atomic(self._state_path(platform), canonical({"active": reference, "rollback_highest": highest}))
            return {"updated": True, "current": self._metadata(reference)}

    def load(self, reference):
        self._reference(reference)
        if reference["kind"] == "builtin":
            if reference["host_version"] != self.client_version:
                raise ConnectorError("publishing_connector_host_changed",
                                     "客户端已更新，请重新准备尚未提交的账号后再发布")
            return _runtime("superip.publishing_native")
        _, sources = self._cached(reference)
        namespace = f"superip._publishing_connector_{reference['platform']}_{reference['sha256']}"
        with _IMPORT_LOCK:
            try:
                if namespace not in sys.modules:
                    package = ModuleType(namespace)
                    package.__package__ = namespace
                    package.__path__ = []
                    package.__spec__ = importlib.util.spec_from_loader(namespace, loader=None, is_package=True)
                    _IMPORTER.packages[namespace] = sources
                    if _IMPORTER not in sys.meta_path:
                        sys.meta_path.insert(0, _IMPORTER)
                    sys.modules[namespace] = package
                    # Host-owned persistence and legacy signed data updates.
                    for name in ("journal", "rules"):
                        sys.modules[namespace + "." + name] = importlib.import_module("superip.publishing_native." + name)
                return _runtime(namespace)
            except Exception:
                for name in tuple(sys.modules):
                    if name == namespace or name.startswith(namespace + "."):
                        sys.modules.pop(name, None)
                _IMPORTER.packages.pop(namespace, None)
                raise ConnectorError("publishing_connector_load_failed", "发布连接暂不可用，请检查更新或恢复上一版本后重试") from None
