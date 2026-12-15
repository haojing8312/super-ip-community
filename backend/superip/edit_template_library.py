"""Signed, immutable template snapshots. Reads never sync or run package code."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import math
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from contextlib import contextmanager

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from .media_runner import MediaFailure
from .feature_updates import _process_lock
from .read_verification import file_digest, once_per_read, resource_per_read

ID = re.compile(r"^tpl\.[a-z0-9-]{1,48}\.[a-zA-Z0-9_-]{1,40}$")
PROFILES = {"kinetic-user-core-v1", "motiongit-helper-v1", "motiongit-content-v1", "motiongit-content-v2"}
KNOWN_PROFILES = PROFILES | {"talkcraft-library-v1"}
MAX_PACKAGE = 128 * 1024 * 1024
MAX_CONTENT_PACKAGE = 192 * 1024 * 1024
MAX_EXPANDED = 384 * 1024 * 1024


def _fail(message="剪辑模板未通过检查，请到模板库检查更新后重试。"):
    return MediaFailure("edit_template_invalid", message)


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        from .atomic_json import replace_with_retry
        replace_with_retry(temp, path)
    finally:
        try:temp.unlink(missing_ok=True)
        except OSError:pass


def _asset(value, max_bytes=MAX_PACKAGE):
    if not isinstance(value, dict) or set(value) != {"url", "sha256", "size"}:
        raise _fail()
    if not isinstance(value['url'],str) or not isinstance(value['sha256'],str):raise _fail()
    try:parsed = urlsplit(value["url"])
    except ValueError:raise _fail() from None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise _fail()
    if not re.fullmatch("[0-9a-f]{64}", value["sha256"]) or type(value["size"]) is not int or not 0 < value["size"] <= max_bytes:
        raise _fail()


def validate_entry(item):
    required = {"id", "name", "revision", "profile", "presenter", "modes", "aspect", "package", "poster", "video", "duration"}
    if not isinstance(item, dict) or not required <= set(item) or set(item) - required - {"limits","sample_note","legacy_id"} or not ID.fullmatch(item["id"]):
        raise _fail()
    if item["profile"] not in KNOWN_PROFILES or item["presenter"] not in {"required", "optional", "unsupported"}:
        raise _fail("此模板需要更新剪辑组件后使用。")
    if 'sample_note' in item and (item['profile'] not in {'motiongit-content-v1', 'motiongit-content-v2'} or not isinstance(item['sample_note'],str) or not 1<=len(item['sample_note'])<=160 or any(ord(c)<32 for c in item['sample_note'])):raise _fail()
    if not item["name"].strip() or len(item["name"]) > 100 or not re.fullmatch("[a-f0-9]{64}", item["revision"]):
        raise _fail()
    if (item["profile"] == "kinetic-user-core-v1") != item["id"].startswith("tpl.kinetic-"):
        raise _fail()
    if item["profile"] == "kinetic-user-core-v1" and item["modes"] != ["narration"]:
        raise _fail()
    if (item["profile"] in {"motiongit-helper-v1", "motiongit-content-v1", "motiongit-content-v2"}) != item["id"].startswith("tpl.motiongit-"):
        raise _fail()
    if item["profile"] == "motiongit-helper-v1" and (item["modes"] != ["narration"] or item["presenter"] != "unsupported"):
        raise _fail()
    modes = item["modes"]
    if not isinstance(modes, list) or not modes or len(modes) != len(set(modes)) or set(modes) - {"presenter", "narration"}:
        raise _fail()
    if item["presenter"] == "required" and "narration" in modes or item["presenter"] == "unsupported" and "presenter" in modes:
        raise _fail()
    # V2 advertises both verified input routes; V1 remains byte-compatible.
    if 'legacy_id' in item and (item['profile'] != 'motiongit-content-v2' or not isinstance(item['legacy_id'], str) or not ID.fullmatch(item['legacy_id']) or item['legacy_id'] == item['id'] or item['legacy_id'].rsplit('.',1)[0] != item['id'].rsplit('.',1)[0]):
        raise _fail()
    if len(modes) != 1 and (item['profile'] != 'motiongit-content-v2' or item['presenter'] != 'optional'):
        raise _fail()
    if item['profile']=='motiongit-content-v2' and item['presenter']=='optional' and set(modes)!={'presenter','narration'}:
        raise _fail()
    if item["aspect"] not in {"landscape", "portrait"} or type(item["duration"]) not in {int, float} or not 0 < item["duration"] <= 1800:
        raise _fail()
    if "limits" in item:
        limits = item["limits"]
        if not isinstance(limits, dict) or set(limits) - {"min_seconds", "max_seconds", "scene_ids", "max_scenes", "unique_scenes"}:
            raise _fail()
        low, high = limits.get("min_seconds", .8), limits.get("max_seconds", 180)
        if type(low) not in {int, float} or type(high) not in {int, float} or not .25 <= low <= high <= 1800:
            raise _fail()
        if "scene_ids" in limits and (not isinstance(limits["scene_ids"], list) or not limits["scene_ids"] or len(set(limits["scene_ids"])) != len(limits["scene_ids"]) or any(not isinstance(n, str) or not re.fullmatch("[A-Za-z0-9_-]{1,40}", n) for n in limits["scene_ids"])):
            raise _fail()
        if "max_scenes" in limits and (type(limits["max_scenes"]) is not int or not 1 <= limits["max_scenes"] <= 30):
            raise _fail()
        if "unique_scenes" in limits and type(limits["unique_scenes"]) is not bool:
            raise _fail()
    for key in ("package", "poster", "video"):
        _asset(item[key], MAX_CONTENT_PACKAGE if key == "package" and item["profile"] in {'motiongit-content-v1', 'motiongit-content-v2'} else MAX_PACKAGE)
    if item["package"]["sha256"] != item["revision"]:
        raise _fail()
    if item['profile'] in {'motiongit-content-v1', 'motiongit-content-v2'}:
        private=urlsplit(item['package']['url'])
        if private.path!='/api/v1/editing-templates/assets/'+item['revision'] or private.query:raise _fail('平台模板运行包必须使用会员内部下载入口。')
    return item


class TemplateLibrary:
    def __init__(self, data_dir, keys, *, clock=time.time):
        self.root = Path(data_dir) / "editing-templates"
        self.keys, self.clock = keys, clock
        self.catalog_path = self.root / "catalogs" / (hashlib.sha256(",".join(sorted(PROFILES)).encode()).hexdigest()[:16] + ".json")
        self.lock = threading.RLock()

    @contextmanager
    def updating(self):
        from .feature_trust import FeatureError
        try:
            with self.lock, _process_lock(self.root / "update.lock"):
                yield
        except FeatureError as exc:
            raise MediaFailure("edit_template_busy", "另一个窗口正在更新模板，请稍后重试。") from exc

    def verified(self, envelope):
        raw = base64.b64decode(envelope["payload"], validate=True)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("catalog_too_large")
        Ed25519PublicKey.from_public_bytes(self.keys[envelope["keyId"]]).verify(base64.b64decode(envelope["signature"], validate=True), raw)
        return json.loads(raw)

    @once_per_read
    def state(self):
        try:
            previous_profiles = (
                "kinetic-user-core-v1,motiongit-content-v1,motiongit-content-v2,motiongit-helper-v1,talkcraft-library-v1",
                "kinetic-user-core-v1,motiongit-content-v1,motiongit-helper-v1",
                "kinetic-user-core-v1,motiongit-content-v1,motiongit-helper-v1,talkcraft-library-v1",
                "kinetic-user-core-v1,motiongit-helper-v1,talkcraft-library-v1",
                "kinetic-user-core-v1,talkcraft-library-v1",
            )
            candidates = [self.catalog_path, *(self.root / "catalogs" / (hashlib.sha256(names.encode()).hexdigest()[:16] + ".json") for names in previous_profiles)]
            saved = _json(next(path for path in candidates if path.exists()))
            value = self.verified(saved["proof"])
            if saved["document"] != value:
                raise ValueError("cached_catalog_changed")
            return value
        except Exception:
            return {"revision": 0, "expires": 0, "items": []}

    def release(self, path):
        saved = _json(path)
        value = saved["document"]
        if value not in self.verified(saved["proof"])["items"]:
            raise ValueError("cached_release_changed")
        return value

    def sync(self, envelope):
        with self.updating():
            try:
                raw = base64.b64decode(envelope["payload"], validate=True)
                signature = base64.b64decode(envelope["signature"], validate=True)
                if len(raw) > 4 * 1024 * 1024:
                    raise ValueError()
                Ed25519PublicKey.from_public_bytes(self.keys[envelope["keyId"]]).verify(signature, raw)
                value = json.loads(raw)
                if set(value) != {"schema", "revision", "expires", "items"} or value["schema"] != 1 or type(value["revision"]) is not int or value["revision"] < 1 or type(value["expires"]) not in {int, float} or not math.isfinite(value["expires"]) or value["expires"] <= self.clock():
                    raise ValueError()
                if not isinstance(value["items"], list) or len(value["items"]) > 500:
                    raise ValueError()
                for item in value["items"]:
                    validate_entry(item)
                if len({i["id"] for i in value["items"]}) != len(value["items"]):
                    raise ValueError()
                old = self.state()
                if value["revision"] < old["revision"] or self.catalog_path.exists() and value["revision"] == old["revision"] and value["items"] != old["items"]:
                    raise ValueError()
                for item in value["items"]:
                    saved = self.root / "releases" / (item["id"] + ".json")
                    if saved.exists() and self.release(saved) != item:
                        raise ValueError()
                for item in value["items"]:
                    _write(self.root / "releases" / (item["id"] + ".json"), {"document": item, "proof": envelope})
                _write(self.catalog_path, {"document": value, "proof": envelope})
                return value
            except Exception as exc:
                if isinstance(exc, MediaFailure):
                    raise
                raise _fail() from None

    def resolve(self, identifier, revision=None, *, new_task=False):
        from .community_runtime.templates import bundled, community_dir
        from .community_runtime.motion_packages import PREFIX, resolve
        if isinstance(identifier,str) and identifier.startswith(PREFIX):
            return resolve(self.root.parent,identifier,revision,new_task=new_task)
        if community_dir(self.root.parent) and (layout:=bundled(identifier,revision)):
            return layout
        if not isinstance(identifier, str) or not ID.fullmatch(identifier):
            raise _fail()
        try:
            value = validate_entry(self.release(self.root / "releases" / (identifier + ".json")))
            if revision is not None and revision != value["revision"]:
                raise ValueError()
            if new_task:
                state = self.state()
                if state["expires"] <= self.clock() or value not in state["items"]:
                    raise ValueError()
            return value
        except Exception:
            raise _fail("此模板版本暂不可用，请到模板库检查更新或保留原任务后重试。") from None

    def install(self, identifier, fetch):
        with self.updating():
            item = self.resolve(identifier, new_task=True)
            from .editing_retirement import require_supported
            require_supported(identifier, profile=item['profile'])
            target = self.root / "packages" / item["revision"]
            if target.exists():
                self.package(item)
                return target
            raw = fetch(item["package"])
            if len(raw) != item["package"]["size"] or hashlib.sha256(raw).hexdigest() != item["revision"]:
                raise _fail()
            staging = self.root / "staging" / uuid.uuid4().hex
            staging.mkdir(parents=True)
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    members = archive.infolist()
                    if len(members) > 4000 or sum(i.file_size for i in members) > MAX_EXPANDED:
                        raise _fail()
                    names = set()
                    for member in members:
                        name = member.filename
                        path = PurePosixPath(name)
                        if not name or "\\" in name or ":" in name or path.is_absolute() or any(p in {"..", "."} or p.rstrip(" .") != p for p in path.parts) or name.casefold() in names or member.external_attr >> 28 == 10:
                            raise _fail()
                        if any(part.split(".")[0].upper() in {"CON","PRN","AUX","NUL",*[f"COM{i}" for i in range(1,10)],*[f"LPT{i}" for i in range(1,10)]} for part in path.parts):
                            raise _fail()
                        if path.name.lower() in {".env", "credentials.json", "id_rsa", "id_ed25519"} or path.suffix.lower() in {".pem", ".key", ".pfx", ".exe", ".dll", ".bat", ".ps1"}:
                            raise _fail()
                        names.add(name.casefold())
                    archive.extractall(staging)
                files = {p.relative_to(staging).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in staging.rglob("*") if p.is_file() and p != staging / "library.json"}
                if item["profile"] in {'motiongit-content-v1', 'motiongit-content-v2'}:
                    from .motiongit_content import descriptor
                    if set(files) != {"platform.json", "content.zip"}: raise _fail()
                    descriptor(staging, item)
                elif item["profile"] == "motiongit-helper-v1":
                    from .motiongit_helper import descriptor
                    descriptor(staging, item)
                elif item["profile"] == "kinetic-user-core-v1":
                    from .motiongit_native import validate_binding
                    validate_binding(staging, item)
                else:
                    manifest = _json(staging / "library.json")
                    if set(manifest) != {"schema", "files"} or manifest["schema"] != 1 or not isinstance(manifest["files"], dict):
                        raise _fail()
                    if files != manifest["files"] or "SKILL.md" not in files:
                        raise _fail()
                _write(staging / ".verified.json", {"sha256": item["revision"], "files": files})
                target.parent.mkdir(parents=True, exist_ok=True)
                staging.rename(target)
                return target
            except Exception as exc:
                shutil.rmtree(staging)
                if isinstance(exc, MediaFailure):
                    raise
                raise MediaFailure("edit_template_package_invalid", "模板包未通过检查，请重新同步正确版本。") from exc

    @once_per_read
    def package(self, item):
        from .editing_retirement import require_supported
        require_supported(item.get('id'), profile=item.get('profile'))
        root = self.root / "packages" / item["revision"]
        try:
            marker = _json(root / ".verified.json")
            if marker["sha256"] != item["revision"]:
                raise ValueError()
            for name, digest in marker["files"].items():
                path = root / name
                if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or file_digest(path) != digest:
                    raise ValueError()
            return root
        except (OSError, ValueError, KeyError):
            raise _fail("剪辑模板尚未准备好，请到模板库检查更新。") from None


@resource_per_read
def library(data_dir):
    # Trust keys are host configuration, never supplied by a catalog or package.
    from .runtime_paths import bundle_root
    path = bundle_root() / "editing-template-keys.json"
    keys = {}
    try:
        raw = _json(path) if path.is_file() else {}
        if not isinstance(raw, dict):
            raise ValueError("Invalid trust configuration")
        for key_id, encoded in raw.items():
            if not isinstance(key_id, str) or not key_id or not isinstance(encoded, str):
                raise ValueError("Invalid trust entry")
            decoded = base64.b64decode(encoded, validate=True)
            if len(decoded) != 32:
                raise ValueError("Invalid Ed25519 key length")
            keys[key_id] = decoded
    except (OSError, ValueError, TypeError):
        # Fail closed for remote code without breaking built-in editing methods.
        # Never log configuration contents or accept keys from a downloaded package.
        logging.getLogger(__name__).warning("Editing template host trust configuration is invalid")
        keys = {}
    return TemplateLibrary(data_dir, keys)


def effect(identifier, revision, data_dir, *, new_task=False):
    service = library(data_dir)
    item = service.resolve(identifier, revision, new_task=new_task)
    if item.get("profile") in ("community-native-v1","motiongit-personal-v1"):
        return {"schema":1, **item}
    root = service.package(item)
    return {"schema": 1, **item, "engine": "kinetic" if item["profile"] in {"kinetic-user-core-v1", "motiongit-helper-v1", "motiongit-content-v1", "motiongit-content-v2"} else "talkcraft", "family": "remote",
            "root": root, "reference_path": None, "recipe": {}, "remote_template": True}


def download(spec, *, app=None, user=None):
    import httpx
    private_prefix = "/api/v1/editing-templates/assets/"
    _asset(spec, MAX_CONTENT_PACKAGE)
    if not urlsplit(spec['url']).path.startswith(private_prefix) and spec['size']>MAX_PACKAGE:raise _fail()
    content = bytearray()
    try:
        parsed = urlsplit(spec["url"])
        private_path = "/api/v1/editing-templates/assets/" + spec["sha256"]
        if parsed.path.startswith("/api/v1/editing-templates/assets/"):
            if parsed.path != private_path or parsed.query or parsed.fragment or app is None or user is None:
                raise _fail()
            # The configured control-plane client owns authentication and refresh.
            # Never send its bearer to a URL host supplied by a template catalog.
            stream = app.state.cloud_media._request_stream(str(user), "GET", private_path, timeout=180)
        else:
            stream = httpx.stream("GET", spec["url"], follow_redirects=False, timeout=30)
        with stream as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(64 * 1024):
                content.extend(chunk)
                if len(content) > spec["size"]:
                    raise _fail()
    except httpx.HTTPError as exc:
        raise MediaFailure("edit_template_download_failed", "模板文件暂时无法下载，请检查网络后重试。") from exc

    if len(content) != spec["size"] or hashlib.sha256(content).hexdigest() != spec["sha256"]:
        raise _fail()
    return bytes(content)


def sample_path(identifier, kind, data_dir, revision=None, *, fetch=False, downloader=None):
    if kind not in {"poster", "video"}:
        raise MediaFailure("invalid_edit_sample", "请选择视频或封面。")
    service = library(data_dir)
    item = service.resolve(identifier, revision)
    spec = item[{"poster": "poster", "video": "video"}[kind]]
    path = service.root / "samples" / spec["sha256"]
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == spec["sha256"]:
        return path
    if not fetch:
        raise _fail()
    raw = (downloader or download)(spec)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(uuid.uuid4().hex + ".tmp")
    try:
        temp.write_bytes(raw)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return path
