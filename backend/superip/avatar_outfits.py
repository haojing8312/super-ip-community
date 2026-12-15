"""Account-owned outfit upload/list/cache; no generation is dispatched here."""
from pathlib import Path
import hashlib
import re
import uuid

from fastapi import Depends, File, Form, Header, UploadFile
from fastapi.responses import FileResponse
import httpx
from PIL import Image, ImageOps
from pydantic import Field

from .avatar_style_catalog import AvatarStyleCatalog, validate_catalog, _error
from .cloud_media import CloudMediaError
from .ip_profile import StrictInput
from .local_files import file_route
from .photo_assets import inspect_portrait
from .media_runner import MediaFailure

_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_MAX = 10 * 1024 * 1024


class OutfitRename(StrictInput):
    name: str = Field(min_length=1, max_length=80)


class AvatarOutfits(AvatarStyleCatalog):
    def __init__(self, app, *, poll_interval=1):
        super().__init__(app, poll_interval=poll_interval, personal=True)
        self.namespace = "avatar-outfits"
        self.remote_catalog = "/api/v1/avatar-style/outfits"
        self.remote_files = "/api/v1/avatar-style/outfits/files/"
        self.local_files = "/api/avatar-style/outfits/files/"

    def selected(self, user, identifier, revision, ratio, target_pose=None):
        state = self.get(user)
        catalog = state.get("catalog")
        if not catalog:
            raise _error("outfit_unavailable", "请先更新我的服装后再生成", 409)
        value = self.resolve(user, catalog["revision"], outfit_id=identifier, outfit_revision=revision,
                             scene_id=None, scene_revision=None,
                             aspect_ratio=ratio, target_pose=target_pose)["outfits"]
        value["personal"] = True
        value["referenceKind"] = "outfit"
        return value

    def _request(self, user, method, path, **kwargs):
        if hasattr(self.cloud,"gallery"):
            return self.cloud.gallery.request(user,method,path,**kwargs)
        identity = self._identity(user)
        headers, _ = self.cloud._request_credentials(user)
        headers.update(kwargs.pop("headers", {}))
        try:
            response = self.cloud.client.request(method, path, headers=headers,
                                                 timeout=httpx.Timeout(120, connect=10), **kwargs)
            self.cloud._check_response(response)
            self._assert_identity(identity)
            return response
        except CloudMediaError as exc:
            if exc.status in {401, 403}:
                self._remember_denial(identity, exc.status, hashlib.sha256(headers["Authorization"].encode()).hexdigest())
            raise
        except httpx.HTTPError:
            # Upload has an explicit request ID; the caller may retry that ID.
            raise _error("outfit_request_uncertain", "服装操作结果暂未确认，请先刷新列表；上传重试会沿用原编号", 503) from None

    def upload(self, user, file, name, ratio, request_id):
        if not name.strip() or len(name.strip()) > 80 or ratio not in {"16:9", "9:16"} or not _ID.fullmatch(request_id):
            raise _error("outfit_invalid", "请填写服装名称并选择横版或竖版", 422)
        identity = self._identity(user)
        directory = self._directory(identity) / "upload-staging"
        directory.mkdir(parents=True, exist_ok=True)
        raw = directory / (uuid.uuid4().hex + ".input")
        converted = raw.with_suffix(".png")
        try:
            size = 0
            with raw.open("wb") as out:
                for chunk in iter(lambda: file.read(64 * 1024), b""):
                    size += len(chunk)
                    if size > _MAX:
                        raise _error("outfit_too_large", "当前形象模型支持10MB以内的服装图片", 422)
                    out.write(chunk)
            try:
                info = inspect_portrait(raw)
            except MediaFailure:
                raise _error("outfit_invalid", "请选择可读取的单张JPG、PNG或WebP服装图片", 422) from None
            if min(info["width"], info["height"]) < 128:
                raise _error("outfit_invalid", "服装图片的宽和高至少为128像素，建议使用更清晰的原图", 422)
            source, mime = raw, info["mime"]
            if mime == "image/webp":
                with Image.open(raw) as img:
                    ImageOps.exif_transpose(img).convert("RGB").save(converted, format="PNG")
                if converted.stat().st_size > _MAX:
                    raise _error("outfit_too_large", "WebP转换后超过10MB，请选择较小的JPG或PNG图片", 422)
                source, mime = converted, "image/png"
            self._assert_identity(identity)
            with source.open("rb") as content:
                response = self._request(user, "POST", self.remote_catalog,
                                         data={"name": name.strip(), "aspectRatio": ratio, "requestId": request_id},
                                         files={"file": ("outfit.png" if mime == "image/png" else "outfit.jpg", content, mime)})
            item = response.json()
            validated = validate_catalog({"schemaVersion": 1, "revision": 1, "tenantId": identity[0],
                                          "industries": [], "outfits": [item], "scenes": [], "recommendations": []}, identity[0])["outfits"][0]
            self._assert_identity(identity)
            state = self.refresh(user)
            return {"item": {**validated, "personal": True}, "library": state}
        finally:
            raw.unlink(missing_ok=True)
            converted.unlink(missing_ok=True)

    def mutate(self, user, identifier, revision, name=None):
        if not _ID.fullmatch(identifier) or revision < 1:
            raise _error("outfit_invalid", "服装版本无效，请刷新后重试", 422)
        path = self.remote_catalog + "/" + identifier
        if name is None:
            self._request(user, "DELETE", path, headers={"If-Match": str(revision)})
        else:
            if not name.strip() or len(name.strip()) > 80:
                raise _error("outfit_invalid", "请填写80字以内的服装名称", 422)
            self._request(user, "PATCH", path, headers={"If-Match": str(revision)}, json={"name": name.strip()})
        return self.refresh(user)


def add_outfit_routes(router, app, helper, cached_auth, authenticated, invoke):
    @router.get("/outfits")
    def outfits(auth=Depends(cached_auth)):
        return invoke(lambda: helper.get(str(auth["user"]["id"])))

    @router.post("/outfits/refresh")
    def refresh(auth=Depends(authenticated)):
        return invoke(lambda: helper.request_refresh(str(auth["user"]["id"])))

    @router.post("/outfits")
    def upload(file: UploadFile = File(...), name: str = Form(...), aspect_ratio: str = Form(...),
               request_id: str = Form(...), expected_user_id: str = Form(...), auth=Depends(authenticated)):
        def save_for_owner():
            user = str(auth["user"]["id"])
            if expected_user_id != user:
                raise _error("session_changed", "账号已变化，请重新选择服装后上传", 409)
            return helper.upload(user, file.file, name, aspect_ratio, request_id)
        return invoke(save_for_owner)

    @router.patch("/outfits/{identifier}")
    def rename(identifier: str, body: OutfitRename, if_match: int = Header(alias="If-Match"), auth=Depends(authenticated)):
        return invoke(lambda: helper.mutate(str(auth["user"]["id"]), identifier, if_match, body.name))

    @router.delete("/outfits/{identifier}")
    def remove(identifier: str, if_match: int = Header(alias="If-Match"), auth=Depends(authenticated)):
        return invoke(lambda: helper.mutate(str(auth["user"]["id"]), identifier, if_match))

    @file_route(router, app, "/outfits/files/{sha}")
    def file(sha: str, auth=Depends(cached_auth)):
        path: Path = invoke(lambda: helper.file(str(auth["user"]["id"]), sha))
        return FileResponse(path, headers={"Cache-Control": "private, no-store"})
