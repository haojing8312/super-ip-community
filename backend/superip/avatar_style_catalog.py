"""Authenticated, atomic, account-scoped avatar style catalog cache.

Only published metadata and verified thumbnails live here. Reference originals
are resolved by Admin at quote time; a browser cannot supply template URLs.
"""
from __future__ import annotations

from copy import deepcopy
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import threading
import uuid
import warnings

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from PIL import Image, UnidentifiedImageError

from .cloud_media import CloudAuthenticationError, CloudMediaError
from .local_files import file_route
from .media import now

_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_MIMES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
_RATIOS = {"9:16", "16:9", "3:4", "4:3", "1:1", "2:3", "3:2"}
_MAX_JSON = 4 * 1024 * 1024
_MAX_THUMB = 4 * 1024 * 1024
_MAX_TOTAL = 100 * 1024 * 1024


def _error(code="catalog_invalid", message="衣服和场景内容校验失败，已保留上次完整内容", status=502):
    return CloudMediaError(code, message, status)


def _text(value, maximum=200, *, identifier=False, optional=False):
    if not isinstance(value, str) or len(value) > maximum or (not optional and not value.strip()):
        raise _error()
    if identifier and not _ID.fullmatch(value):
        raise _error()
    return value


def _integer(value, minimum=0):
    if type(value) is not int or value < minimum or value > 2**53 - 1:
        raise _error()
    return value


def _credential_hash(session):
    token = session.get("token") or session.get("access_token")
    return hashlib.sha256(("Bearer " + token).encode()).hexdigest() if isinstance(token, str) and token else None


def _file(value, *, thumbnail=False):
    if not isinstance(value, dict):
        raise _error()
    sha = value.get("sha256")
    if (not isinstance(sha, str) or not _SHA.fullmatch(sha)
            or not isinstance(value.get("mime"), str) or value["mime"] not in _MIMES):
        raise _error()
    size = _integer(value.get("size"), 1)
    if size > (_MAX_THUMB if thumbnail else 20 * 1024 * 1024):
        raise _error()
    # URL is intentionally discarded. All requests use our fixed authenticated
    # endpoint, and cache keys use SHA rather than short-lived signed URLs.
    return {"fileId": _text(value.get("fileId"), 128, identifier=True), "sha256": sha,
            "size": size, "mime": value["mime"]}


def _thumbnail_mime(path):
    """Thumbnails may be narrower than source portraits after downscaling."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as picture:
                if (picture.format not in {"JPEG", "PNG", "WEBP"} or getattr(picture, "n_frames", 1) != 1
                        or min(picture.size) < 1 or max(picture.size) > 4096
                        or picture.width * picture.height > 16_000_000):
                    raise ValueError("invalid thumbnail")
                picture.load()
                return Image.MIME[picture.format]
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise _error() from None


def validate_catalog(value, tenant: str) -> dict:
    if not isinstance(value, dict) or value.get("schemaVersion") != 1 or type(value.get("schemaVersion")) is not int:
        raise _error("catalog_incompatible", "当前衣服和场景内容需要更新客户端后使用")
    if str(value.get("tenantId")) != tenant:
        raise _error("catalog_tenant_mismatch", "图库不属于当前工作台", 403)
    result = {"schemaVersion": 1, "revision": _integer(value.get("revision"), 1), "tenantId": tenant}
    if "allowPersonalBackgrounds" in value:
        if type(value["allowPersonalBackgrounds"]) is not bool:
            raise _error()
        result["allowPersonalBackgrounds"] = value["allowPersonalBackgrounds"]
    if "portraitPolicyVersion" in value:
        result["portraitPolicyVersion"] = _integer(value["portraitPolicyVersion"], 1)
        if result["portraitPolicyVersion"] > 2:
            raise _error("catalog_incompatible", "当前口播场景需要更新客户端后使用")
    if value.get("generationModelCode"):
        result["generationModelCode"] = _text(value["generationModelCode"], 128, identifier=True)
    identities = {}
    for category in ("industries", "outfits", "scenes", "recommendations"):
        rows = value.get(category, value.get("combinations", []) if category == "recommendations" else [])
        if not isinstance(rows, list) or len(rows) > 1000:
            raise _error()
        identities[category], result[category] = set(), []
        for raw in rows:
            if not isinstance(raw, dict):
                raise _error()
            identifier = _text(raw.get("id"), 128, identifier=True)
            if identifier in identities[category] or type(raw.get("enabled")) is not bool:
                raise _error()
            identities[category].add(identifier)
            row = {"id": identifier, "name": _text(raw.get("name"), 150),
                   "sortOrder": _integer(raw.get("sortOrder", 0)), "enabled": raw["enabled"]}
            if category in {"outfits", "scenes"}:
                industry_ids = raw.get("industryIds", [])
                ratios = raw.get("aspectRatios", list(sorted(_RATIOS)))
                if (not isinstance(industry_ids, list) or len(industry_ids) > 1000
                        or any(not isinstance(item, str) or item not in identities["industries"] for item in industry_ids)
                        or not isinstance(ratios, list) or not ratios or any(not isinstance(item, str) or item not in _RATIOS for item in ratios)):
                    raise _error()
                row.update(revision=_integer(raw.get("revision"), 1), industryIds=industry_ids,
                           aspectRatios=ratios, description=_text(raw.get("description", ""), 4000, optional=True),
                           thumbnail=_file(raw.get("thumbnail"), thumbnail=True), reference=_file(raw.get("reference")))
                if raw.get("targetPose") is not None:
                    if category != "scenes" or not isinstance(raw["targetPose"], str) or raw["targetPose"] not in {"seated", "standing"}:
                        raise _error()
                    row["targetPose"] = raw["targetPose"]
                for key, maximum in (("framing", 40), ("layoutNote", 1000)):
                    if raw.get(key):
                        row[key] = _text(raw[key], maximum)
                if "outfitCategory" in raw:
                    if category != "outfits" or raw["outfitCategory"] not in ("male", "female", "unisex", "unclassified"):
                        raise _error()
                    row["outfitCategory"] = raw["outfitCategory"]
                for key in ("outfitGroupId", "themeId"):
                    if key in raw:
                        if (key == "themeId") != (category == "scenes"):
                            raise _error()
                        row[key] = _text(raw[key], 80, identifier=True)
                for key, limit in (("outfitParts", 500), ("themeName", 80)):
                    if key in raw:
                        if (key == "themeName") != (category == "scenes"):
                            raise _error()
                        row[key] = _text(raw[key], limit, optional=key == "outfitParts")
                if ("themeId" in raw) != ("themeName" in raw):
                    raise _error()
                for key in ("styleTags", "seasons"):
                    if key in raw:
                        values = raw[key]
                        if (not isinstance(values, list) or len(values) > 12
                                or any(not isinstance(tag, str) for tag in values)):
                            raise _error()
                        clean = [_text(tag, 40) for tag in values]
                        if len(clean) != len(set(clean)) or key == "seasons" and (category != "outfits" or any(tag not in {"spring", "summer", "autumn", "winter"} for tag in clean)):
                            raise _error()
                        row[key] = clean
            elif category == "recommendations":
                row.update(industryId=raw.get("industryId"), outfitId=raw.get("outfitId"), sceneId=raw.get("sceneId"))
                if (not isinstance(row["industryId"], str) or row["industryId"] not in identities["industries"]
                        or row["outfitId"] is not None and (not isinstance(row["outfitId"], str) or row["outfitId"] not in identities["outfits"])
                        or row["sceneId"] is not None and (not isinstance(row["sceneId"], str) or row["sceneId"] not in identities["scenes"])
                        or row["outfitId"] is None and row["sceneId"] is None):
                    raise _error()
            result[category].append(row)
    return result


class AvatarStyleCatalog:
    def __init__(self, app, *, poll_interval=1, personal=False):
        self.app = app
        self.personal = personal
        self.namespace = "avatar-backgrounds" if personal else "avatar-style"
        self.remote_catalog = "/api/v1/avatar-style/backgrounds" if personal else "/api/v1/avatar-style/catalog"
        self.remote_files = "/api/v1/avatar-style/backgrounds/files/" if personal else "/api/v1/avatar-style/files/"
        self.local_files = "/api/avatar-style/backgrounds/files/" if personal else "/api/avatar-style/files/"
        self.poll_interval = poll_interval
        self._guard = threading.RLock()
        self._locks = {}
        self._states = {}
        self._verified = {}
        self._denied = {}
        self._requested = set()
        self._seen = set()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None

    @property
    def cloud(self):
        return self.app.state.cloud_media

    def _identity(self, user):
        session = self.app.state.store.get_session()
        tenant = str(self.app.state.settings.tenant_id)
        if (not session or str((session.get("user") or {}).get("id", "")) != str(user)
                or str(session.get("tenant_id", 0)) != tenant):
            raise _error("invalid_session", "登录状态已变化，请重新读取衣服和场景", 401)
        if session.get("disabled") is True or session.get("user", {}).get("disabled") is True or session.get("user", {}).get("enabled") is False:
            raise _error("account_disabled", "当前账号已停用，请联系管理员", 403)
        stamp = session.get("session_id") or session.get("access_token") or session.get("token")
        credential_hash = _credential_hash(session)
        if not stamp or not credential_hash:
            raise _error("invalid_session", "请先登录工作台", 401)
        identity = tenant, str(user), hashlib.sha256(str(stamp).encode()).hexdigest()
        with self._guard:
            saved = self._denied.get(identity, {})
        denied = saved.get("status") if saved.get("credential_sha256") == credential_hash else None
        if denied is None:
            marker = self._directory(identity) / "denied-session.json"
            try:
                if marker.is_file():
                    if marker.stat().st_size > 1024:
                        raise ValueError("invalid session marker")
                    saved = json.loads(marker.read_text(encoding="utf-8"))
                    if (saved.get("session_sha256") == identity[2] and saved.get("credential_sha256") == credential_hash
                            and saved.get("status") in {401, 403}):
                        denied = saved["status"]
            except (OSError, ValueError, TypeError, AttributeError):
                raise _error("catalog_cache_unavailable", "暂时无法验证本机图库访问状态，请重新登录后重试", 503) from None
        if denied:
            raise _error("catalog_access_denied", "当前登录已无法访问衣服和场景，请重新登录后重试", denied)
        return identity

    def _directory(self, identity):
        tenant, user, _ = identity
        return (self.app.state.settings.data_dir / "catalogs" / self.namespace /
                hashlib.sha256(tenant.encode()).hexdigest()[:24] / hashlib.sha256(user.encode()).hexdigest()[:24])

    def _bytes_valid(self, path, item):
        try:
            stamp = path.stat()
            if not path.is_file() or stamp.st_size != item["size"]:
                return False
            fingerprint = (str(path), stamp.st_size, stamp.st_mtime_ns, item["sha256"])
            with self._guard:
                if fingerprint in self._verified:
                    return True
            if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                return False
            with self._guard:
                self._verified[fingerprint] = True
            return True
        except OSError:
            return False

    def _asset_path(self, directory, item):
        return directory / "assets" / (item["sha256"] + _MIMES[item["mime"]])

    def _cached(self, identity):
        directory = self._directory(identity)
        try:
            path = directory / "current.json"
            if path.stat().st_size > _MAX_JSON:
                return None
            saved = json.loads(path.read_text(encoding="utf-8"))
            catalog = validate_catalog(saved["catalog"], identity[0])
            # A completed manifest must never make missing/corrupt cards visible.
            if any(not self._bytes_valid(self._asset_path(directory, row["thumbnail"]), row["thumbnail"])
                   for category in ("outfits", "scenes") for row in catalog[category]):
                return None
            return {"catalog": catalog, "etag": saved.get("etag"), "last_checked_at": saved.get("last_checked_at")}
        except (OSError, ValueError, KeyError, TypeError, CloudMediaError):
            return None

    def get(self, user):
        identity = self._identity(user)
        cached = self._cached(identity)
        with self._guard:
            status = deepcopy(self._states.get(identity, {}))
            if self._thread and self._thread.is_alive() and identity not in self._seen:
                status["state"] = "refreshing"
        catalog = deepcopy(cached["catalog"]) if cached else None
        if catalog:
            for category in ("outfits", "scenes"):
                for row in catalog[category]:
                    row["thumbnail"]["localUrl"] = self.local_files + row["thumbnail"]["sha256"]
                    if self.personal:
                        row["personal"] = True
        state = status.get("state", "stale" if cached else "empty")
        if not catalog and state in {"ready", "stale"}:
            state = "empty"
        result = {"catalog": catalog, "state": state,
                  "last_checked_at": status.get("last_checked_at") or (cached or {}).get("last_checked_at")}
        if status.get("error"):
            result["error"] = status["error"]
        self._assert_identity(identity)
        return result

    def _assert_identity(self, expected):
        if self._identity(expected[1]) != expected:
            raise _error("session_changed", "登录状态已变化，请重新读取衣服和场景", 409)

    def _remember_denial(self, identity, status, credential_hash):
        # Do not revoke the application's shared account or touch another
        # session. This marker only disables cached templates for this exact
        # login, including after a local process restart.
        self._assert_identity(identity)
        current = self.app.state.store.get_session() or {}
        if not credential_hash or _credential_hash(current) != credential_hash:
            return
        marker = {"session_sha256": identity[2], "credential_sha256": credential_hash, "status": status}
        with self._guard:
            self._denied[identity] = marker
        self._write(self._directory(identity) / "denied-session.json", marker)

    @contextmanager
    def _read(self, user, path, *, etag=None):
        if hasattr(self.cloud, "gallery"):
            yield self.cloud.gallery.request(user,"GET",path)
            return
        # Keep the shared client's origin, TLS/proxy and transport policy, while
        # retaining ETag headers (the general JSON helper does not expose them).
        headers, session_id = self.cloud._request_credentials(user)
        for attempt in range(2):
            extra = {"If-None-Match": etag} if etag else {}
            with self.cloud.client.stream("GET", path, headers={**headers, **extra},
                                          timeout=httpx.Timeout(10, connect=5)) as response:
                try:
                    if response.status_code != 304:
                        self.cloud._check_response(response)
                except CloudMediaError as exc:
                    if isinstance(exc, CloudAuthenticationError) and exc.status == 401 and not attempt:
                        current, current_session = self.cloud._request_credentials(user)
                        if (session_id and current_session == session_id
                                and current.get("tenant-id") == headers.get("tenant-id")
                                and current.get("Authorization") != headers.get("Authorization")):
                            headers = current
                            continue
                    if response.status_code in {401, 403}:
                        exc.catalog_access_denied = True
                        exc.catalog_failed_credential_sha256 = hashlib.sha256(headers["Authorization"].encode()).hexdigest()
                    raise
                yield response
                return

    def _download(self, identity, directory, item):
        target = self._asset_path(directory, item)
        if self._bytes_valid(target, item):
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + "." + uuid.uuid4().hex + ".part")
        try:
            with self._read(identity[1], self.remote_files + item["fileId"]) as response:
                if response.status_code != 200 or response.headers.get("Content-Type", "").split(";")[0].lower() != item["mime"]:
                    raise _error()
                digest, size = hashlib.sha256(), 0
                with temporary.open("wb") as output:
                    for chunk in response.iter_bytes(64 * 1024):
                        if self._stop.is_set():
                            raise _error("catalog_interrupted", "内容更新已暂停，保留上次完整内容", 503)
                        size += len(chunk)
                        if size > item["size"]:
                            raise _error()
                        digest.update(chunk)
                        output.write(chunk)
                if size != item["size"] or digest.hexdigest() != item["sha256"]:
                    raise _error()
                if _thumbnail_mime(temporary) != item["mime"]:
                    raise _error()
            self._assert_identity(identity)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def refresh(self, user):
        identity = self._identity(user)
        with self._guard:
            lock = self._locks.setdefault(identity[:2], threading.Lock())
        with lock:
            self._assert_identity(identity)
            cached = self._cached(identity)
            with self._guard:
                self._states[identity] = {"state": "refreshing"}
            try:
                with self._read(user, self.remote_catalog, etag=(cached or {}).get("etag")) as response:
                    if response.status_code == 304:
                        if not cached:
                            raise _error()
                        candidate = cached
                    else:
                        if response.status_code != 200:
                            raise _error()
                        content = bytearray()
                        for chunk in response.iter_bytes(64 * 1024):
                            content.extend(chunk)
                            if len(content) > _MAX_JSON:
                                raise _error()
                        value = json.loads(content)
                        if isinstance(value, dict) and value.get("code") == 0 and "data" in value:
                            value = value["data"]
                        catalog = validate_catalog(value, identity[0])
                        if cached and (catalog["revision"] < cached["catalog"]["revision"] or
                                       catalog["revision"] == cached["catalog"]["revision"] and catalog != cached["catalog"]):
                            raise _error("catalog_revision_changed", "图库版本校验失败，已保留上次完整内容")
                        etag = response.headers.get("ETag")
                        if etag and (len(etag) > 256 or any(ord(char) < 32 or ord(char) > 126 for char in etag)):
                            raise _error()
                        candidate = {"catalog": catalog, "etag": etag}
                directory = self._directory(identity)
                files = {}
                for category in ("outfits", "scenes"):
                    for row in candidate["catalog"][category]:
                        item = row["thumbnail"]
                        previous = files.setdefault(item["sha256"], item)
                        if any(previous[key] != item[key] for key in ("size", "mime")):
                            raise _error()
                if sum(item["size"] for item in files.values()) > _MAX_TOTAL:
                    raise _error()
                for item in files.values():
                    self._download(identity, directory, item)
                self._assert_identity(identity)
                candidate["last_checked_at"] = now()
                if cached and cached["catalog"]["revision"] != candidate["catalog"]["revision"]:
                    self._write(directory / "previous.json", cached)
                self._write(directory / "versions" / str(candidate["catalog"]["revision"]) / "manifest.json", candidate)
                self._assert_identity(identity)
                self._write(directory / "current.json", candidate)
                with self._guard:
                    self._states[identity] = {"state": "ready", "last_checked_at": candidate["last_checked_at"]}
            except (CloudMediaError, httpx.HTTPError, OSError, ValueError) as exc:
                # Persist only bounded public diagnostics, never transport URLs,
                # exception reprs, session secrets or HTML response bodies.
                code = exc.code if isinstance(exc, CloudMediaError) else "catalog_unavailable"
                if getattr(exc, "catalog_access_denied", False):
                    try:
                        self._remember_denial(identity, 403 if exc.status == 403 else 401,
                                              getattr(exc, "catalog_failed_credential_sha256", None))
                    except (CloudMediaError, OSError):
                        # Account switches never revoke a different login. If
                        # storage failed the in-process denial still applies.
                        pass
                with self._guard:
                    self._states[identity] = {"state": "stale" if cached else "empty", "last_checked_at": now(),
                                              "error": {"code": code, "message": "暂时无法更新衣服和场景，使用上次完整内容" if cached else "暂时无法加载衣服和场景，请联网后重试"}}
            return self.get(user)

    def request_refresh(self, user):
        identity = self._identity(user)
        with self._guard:
            self._requested.add(identity)
            self._states[identity] = {"state": "refreshing"}
        self._wake.set()
        return self.get(user)

    def resolve(self, user, revision, *, outfit_id, outfit_revision, scene_id, scene_revision, aspect_ratio, target_pose=None):
        identity = self._identity(user)
        cached = self._cached(identity)
        if not cached or cached["catalog"]["revision"] != revision:
            raise _error("catalog_changed", "衣服和场景内容已更新，请刷新后重新确认搭配", 409)
        catalog = cached["catalog"]
        selected = {}
        for category, identifier, item_revision in (("outfits", outfit_id, outfit_revision), ("scenes", scene_id, scene_revision)):
            if identifier is None:
                if item_revision is not None:
                    raise _error("catalog_selection_invalid", "搭配版本不完整，请重新选择", 400)
                selected[category] = None
                continue
            item = next((row for row in catalog[category] if row["id"] == identifier), None)
            if not item or not item["enabled"] or item["revision"] != item_revision or aspect_ratio not in item["aspectRatios"]:
                raise _error("catalog_changed", "所选衣服或场景已变化或不支持该画幅，请重新选择", 409)
            if category == "scenes" and target_pose and item.get("targetPose") and target_pose != item["targetPose"]:
                raise _error("catalog_pose_mismatch", "所选背景与目标口播姿态不匹配，请重新选择", 409)
            selected[category] = deepcopy(item)
        selected["generationModelCode"] = catalog.get("generationModelCode")
        return selected

    def file(self, user, sha):
        if not _SHA.fullmatch(sha):
            raise _error("catalog_file_not_found", "图库图片不存在", 404)
        identity = self._identity(user)
        directory = self._directory(identity)
        # A draft or frozen batch can still display its original cards after a
        # publication. Old manifests only authorize this account's own files;
        # they do not make retired selections eligible for a new paid quote.
        manifests = [directory / "current.json", directory / "previous.json"]
        manifests.extend((directory / "versions").glob("*/manifest.json"))
        for manifest in manifests:
            try:
                if manifest.stat().st_size > _MAX_JSON:
                    continue
                catalog = validate_catalog(json.loads(manifest.read_text(encoding="utf-8"))["catalog"], identity[0])
                item = next((row["thumbnail"] for category in ("outfits", "scenes")
                             for row in catalog[category] if row["thumbnail"]["sha256"] == sha), None)
                if item and self._bytes_valid(self._asset_path(directory, item), item):
                    self._assert_identity(identity)
                    return self._asset_path(directory, item)
            except (OSError, ValueError, TypeError, KeyError, CloudMediaError):
                continue
        raise _error("catalog_file_not_found", "图库图片不存在或不属于当前账号", 404)

    def start(self):
        with self._guard:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="avatar-style-catalog", daemon=True)
            self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                session = self.app.state.store.get_session()
                user = str((session or {}).get("user", {}).get("id", ""))
                if user:
                    identity = self._identity(user)
                    with self._guard:
                        should_refresh = identity not in self._seen or identity in self._requested
                        self._seen.add(identity)
                        self._requested.discard(identity)
                        if should_refresh:
                            self._states[identity] = {"state": "refreshing"}
                    if should_refresh:
                        self.refresh(user)
            except Exception:
                # Startup remains usable with no session or an unavailable
                # account service. No generation/submission occurs here.
                pass
            self._wake.wait(self.poll_interval)

    def shutdown(self, timeout=15):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
        return self._thread is None or not self._thread.is_alive()


def create_avatar_style_catalog_router(app, authenticated, error):
    router = APIRouter(prefix="/api/avatar-style")
    helper = AvatarStyleCatalog(app)
    app.state.avatar_style_catalog = helper
    from .avatar_backgrounds import AvatarBackgrounds, add_background_routes
    personal = AvatarBackgrounds(app)
    app.state.avatar_backgrounds = personal
    from .avatar_outfits import AvatarOutfits, add_outfit_routes
    outfits = AvatarOutfits(app)
    app.state.avatar_outfits = outfits

    def cached_auth(request: Request):
        # Cached public templates remain readable offline for the locally
        # stored account. Do not wait on a network account check just to show
        # this account's existing thumbnails. Refresh and every quote still
        # authenticate remotely; scoped agents retain their usual ACL checks.
        if request.headers.get("x-superip-agent"):
            return authenticated(request)
        session = app.state.store.get_session()
        user = str((session or {}).get("user", {}).get("id", ""))
        try:
            helper._identity(user)
        except CloudMediaError as failure:
            raise error(failure.status, failure.code, failure.message) from None
        return {"user": {"id": user}}

    def invoke(action):
        try:
            return action()
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.get("/catalog")
    def catalog(auth=Depends(cached_auth)):
        return invoke(lambda: helper.get(str(auth["user"]["id"])))

    @router.post("/catalog/refresh")
    def refresh(auth=Depends(authenticated)):
        return invoke(lambda: helper.request_refresh(str(auth["user"]["id"])))

    @file_route(router, app, "/files/{sha}")
    def file(sha: str, auth=Depends(cached_auth)):
        path = invoke(lambda: helper.file(str(auth["user"]["id"]), sha))
        return FileResponse(path, headers={"Cache-Control": "private, no-store"})

    add_background_routes(router, app, personal, cached_auth, authenticated, invoke)
    add_outfit_routes(router, app, outfits, cached_auth, authenticated, invoke)
    return router
