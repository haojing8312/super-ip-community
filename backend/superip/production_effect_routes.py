"""Authenticated, fixed-manifest previews for independent editing methods."""
import mimetypes
import threading
import time
import json
from types import SimpleNamespace
from urllib.parse import quote
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from .editing_methods import effect_sample_path, list_effects, method_capability
from .media_runner import MediaFailure
from .cloud_media import CloudMediaError
from .read_verification import read_projection, SharedRead
from .read_timing import measured


def create_production_effects_router(app, authenticated, error):
    router = APIRouter(prefix="/api/production/edit-effects")
    metadata_lock = threading.Lock()
    metadata_attempts = {}
    metadata_outcomes = {}
    full_reads = SharedRead()

    def full_listing(uid):
        stamp = getattr(app.state, 'local_agent_session_stamp', lambda: None)()
        root = Path(app.state.settings.data_dir) / 'editing-templates'
        # A sync or package preparation starts a new read generation even while
        # an older window is still validating the previous directory.
        paths = [root / 'packages', root / 'personal',root/'local-motion',root/'local-motion'/'previews', *sorted((root / 'catalogs').glob('*.json'))]
        generation = []
        for path in paths:
            try:
                stat = path.stat()
                generation.append((str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
            except OSError:
                generation.append((str(path), None))
        return full_reads.run((uid, stamp, tuple(generation)), lambda: listing_owned(uid))

    @read_projection
    @measured('catalog_projection')
    def listing_owned(uid, metadata_only=False):
        rows = []
        items = (list_effects(app.state.settings.data_dir, metadata_only=True) if metadata_only
                 else list_effects(app.state.settings.data_dir))
        for item in items:
            sample = item.get("sample", {})
            # Approved preview identity/poster and a working integration are
            # required; the video itself is fetched only when played.
            if not item.get("catalog_ready", bool(item["available"] and sample.get("available"))):
                continue
            pending = bool(item.get('verification_pending'))
            ready = ({'available': False, 'message': item['unavailable_reason'],
                      'max_seconds': item.get('limits', {}).get('max_seconds')}
                     if pending else method_capability(app, uid, item["id"]))
            base = f"/api/production/edit-effects/{item['id']}"
            suffix = "?revision=" + quote(item["revision"], safe="")
            rows.append({"id": item["id"], "revision": item["revision"],
                         "name": item["name"], "family": item["family"],
                         "presenter": item.get("presenter", "required"), "modes": item.get("modes", ["presenter"]),
                         "aspect": item.get("aspect"), "aspects": item.get("aspects") or ([item["aspect"]] if item.get("aspect") else []),
                         "min_seconds": item.get("limits", {}).get("min_seconds", 8 if item.get("profile") == "kinetic-user-core-v1" else .8 if item.get("modes") == ["narration"] else None),
                         "max_seconds": ready.get("max_seconds"), "family_label": "",
                         "sample_kind": item["sample_kind"], "capabilities": item["capabilities"],
                         "imported": bool(item.get("imported")),
                         "package_version": item.get("package_version"),
                         "material_roles": item.get("material_roles",[]),
                         "sample_note": item.get('sample_note'),
                         "catalog_ready": True,
                         "verification_pending": pending,
                         "personal_package": item.get("profile") == "motiongit-helper-v1",
                         "supplemental_inputs": item.get("profile") in {'motiongit-content-v1', 'motiongit-content-v2'},
                         "available": bool(item["available"] and ready["available"]),
                         "reason": item.get("unavailable_reason") or ("" if ready["available"] else ready["message"]),
                         "preview_url": base + "/video" + suffix if sample.get("available") else None,
                         "poster_url": base + "/poster" + suffix if sample.get("available") else None,
                         "duration": sample.get("duration")})
        return {"items": rows}

    @router.get("")
    def listing(cached_only: bool = False, metadata_only: bool = False, auth=Depends(authenticated)):
        uid = str(auth["user"]["id"])
        # First paint uses the verified local directory, without waiting for cloud.
        if getattr(app.state.settings,"auth_protocol",None)=="community":
            return {**full_listing(uid),"template_library":{"status":"ready"}}
        if cached_only or metadata_only:
            return listing_owned(uid, True) if metadata_only else full_listing(uid)
        from .edit_template_library import library, PROFILES
        service = library(app.state.settings.data_dir)
        cloud = getattr(app.state, "cloud_media", None)
        try:
            cached = service.state()
            fresh = cached["revision"] > 0 and cached["expires"] > time.time() and time.time() - service.catalog_path.stat().st_mtime < 300
        except (OSError, KeyError):
            fresh = False
        status = "ready" if fresh else "error" if metadata_outcomes.get(uid) == "error" else "unavailable"
        # Metadata only: never install packages, start an agent or submit work.
        if not fresh and service.keys and hasattr(cloud, "_json_request") and time.monotonic() - metadata_attempts.get(uid, -1000) >= 300 and metadata_lock.acquire(blocking=False):
            try:
                metadata_attempts[uid] = time.monotonic()
                from .read_timing import measure
                with measure('catalog_cloud_metadata'):
                    envelope = cloud._json_request(uid, "GET", "/api/v1/editing-templates/catalog", params={"profiles": ",".join(sorted(PROFILES))})
                    service.sync(envelope)
                status = metadata_outcomes[uid] = "ready"
            except Exception as exc:
                status = metadata_outcomes[uid] = "error"
                service.root.mkdir(parents=True, exist_ok=True)
                with (service.root / "metadata-sync-failures.jsonl").open("a", encoding="utf-8") as log:
                    log.write(json.dumps({"at": time.time(), "type": type(exc).__name__, "code": getattr(exc, "code", "metadata_read_failed")}) + "\n")
            finally:
                metadata_lock.release()
        elif not fresh and metadata_lock.locked():
            status = "deferred"
        return {**full_listing(uid), "template_library": {"status": status}}

    @router.api_route("/{effect_id}/{kind}", methods=["GET", "HEAD"])
    def sample(effect_id: str, kind: str, request: Request, revision: str | None = None, auth=Depends(authenticated)):
        if app.state.settings.auth_protocol=="community" and kind in ("poster","video"):
            from .community_runtime.templates import bundled,preview
            try:
                from .community_runtime.motion_packages import PREFIX, resolve, preview_path
                if effect_id.startswith(PREFIX):
                    resolve(app.state.settings.data_dir,effect_id,revision,new_task=False)
                    path=preview_path(app.state.settings.data_dir,effect_id,kind)
                    if not path.is_file():raise error(404,"preview_missing","尚未添加预览样片。")
                    return FileResponse(path,media_type="video/mp4" if kind=="video" else "image/jpeg",headers={"Cache-Control":"private, no-store"})
                layout=bundled(effect_id,revision)
                if layout:
                    path=preview(app.state.settings.data_dir,layout,kind)
                    return FileResponse(path,media_type="video/mp4" if kind=="video" else "image/jpeg")
            except MediaFailure as exc:
                raise error(409,exc.code,exc.message) from None
        # All approved samples are shared product references, not member results.
        try:
            if effect_id.startswith("tpl.") and kind=="video":
                from .template_preview import preview_response
                return preview_response(app,auth['user']['id'],effect_id,revision,request)
            if kind=="video":
                from .read_verification import read_verification
                try:
                    with read_verification():path=effect_sample_path(effect_id,kind,app.state.settings.data_dir,revision,download=False)
                except MediaFailure:
                    from .template_preview import builtin_preview_response
                    return builtin_preview_response(app,auth['user']['id'],effect_id,revision,request)
                return FileResponse(path,media_type='video/mp4',headers={'Cache-Control':'private, max-age=3600','X-Preview-Cache':'hit'})
            if effect_id.startswith("tpl."):
                from .edit_template_library import sample_path, download
                path = sample_path(effect_id, kind, app.state.settings.data_dir, revision, fetch=True,
                    downloader=lambda spec: download(spec, app=app, user=auth["user"]["id"]))
            else:
                path = effect_sample_path(effect_id, kind, app.state.settings.data_dir, revision, download=True)
        except MediaFailure as exc:
            raise error(503 if exc.code == "edit_preview_download_failed" else 404, exc.code, exc.message) from exc
        except CloudMediaError as exc:
            raise error(exc.status,exc.code,exc.message) from None
        content_type = "video/mp4" if kind == "video" else mimetypes.guess_type(str(path))[0] or "image/jpeg"
        if kind == "poster" and effect_id.startswith("tpl."):
            with path.open("rb") as stream:
                header = stream.read(16)
            content_type = "image/png" if header.startswith(b"\x89PNG") else "image/webp" if header.startswith(b"RIFF") and header[8:12] == b"WEBP" else "image/jpeg"
        return FileResponse(path, media_type=content_type,
                            headers={"Cache-Control": "private, max-age=3600"})

    app.state.edit_effect_actions = SimpleNamespace(listing=listing_owned)
    return router
