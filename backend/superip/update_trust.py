"""Release trust root and strict signed manifest validation (no network or execution)."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# No hosted release trust roots in the community source distribution.
PUBLIC_KEYS: dict[str, str] = {}
DOWNLOAD_ORIGIN = "https://community.invalid"
MAX_PACKAGE_SIZE = 2 * 1024 ** 3


class UpdateError(Exception):
    def __init__(self, code, message, status=409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})", value):
        raise ValueError("Invalid version")
    return tuple(map(int, value.split(".")))


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def validate_manifest(envelope, current_version, *, keys=None, oem_profile=..., target=None):
    """Never use unsigned outer response fields to authorize installation."""
    try:
        if set(envelope) != {"manifest", "key_id", "signature"}:
            raise ValueError()
        manifest = envelope["manifest"]
        from .client_platform import current_target, SUPPORTED
        selected = current_target() if target is None else target
        if selected not in SUPPORTED or (manifest.get("platform"), manifest.get("arch"), manifest.get("channel")) != (selected.platform, selected.arch, selected.channel):
            raise ValueError()
        public = (PUBLIC_KEYS if keys is None else keys)[envelope["key_id"]]
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(manifest))
        from .oem import profile
        local_oem = profile() if oem_profile is ... else oem_profile
        scope = manifest.get('oem')
        expected_keys = {"schema", "version", "minimum_supported_version", "published_at", "expires_at", "release_notes", "platform", "arch", "channel", "installer"}
        if scope is not None:
            expected_keys.add('oem')
            if not local_oem or scope != {k: local_oem[k] for k in ('installation_id','tenant_id')} | {'brand_revision':scope.get('brand_revision')}:
                raise ValueError()
            if type(scope.get('brand_revision')) is not int or scope['brand_revision'] < 1:
                raise ValueError()
        elif local_oem:
            raise ValueError()
        if set(manifest) != expected_keys:
            raise ValueError()
        if manifest["schema"] != (2 if scope else 1) or (manifest["platform"], manifest["arch"], manifest["channel"]) != ("windows", "x64", "stable"):
            raise ValueError()
        if (version_tuple(manifest["version"]) < version_tuple(current_version) or
                version_tuple(manifest["version"]) == version_tuple(current_version) and not (scope and scope["brand_revision"] > local_oem["brand_revision"])):
            raise UpdateError("not_newer", "此版本不高于当前版本，不能安装")
        if version_tuple(manifest["minimum_supported_version"]) > version_tuple(manifest["version"]):
            raise ValueError()
        published = datetime.fromisoformat(manifest["published_at"].replace("Z", "+00:00"))
        expires = datetime.fromisoformat(manifest["expires_at"].replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        if published.tzinfo is None or expires.tzinfo is None or not published <= now < expires:
            raise ValueError()
        notes = manifest["release_notes"]
        if not isinstance(notes, list) or len(notes) > 100 or any(not isinstance(note, str) or len(note) > 2000 for note in notes):
            raise ValueError()
        package = manifest["installer"]
        if set(package) != {"url", "size", "sha256", "commit"}:
            raise ValueError()
        url = urlsplit(package["url"])
        filename = f'SuperIPWorkbench-Setup-{manifest["version"]}-{package["commit"][:8]}.exe'
        expected_url = f"{DOWNLOAD_ORIGIN}/downloads/{filename}"
        if scope:
            filename = f'SuperIPOEM-{scope["installation_id"]}-{manifest["version"]}-{package["commit"][:8]}-r{scope["brand_revision"]}.exe'
            expected_url = f'{DOWNLOAD_ORIGIN}/downloads/{filename}'
        if package["url"] != expected_url or url.username or url.password:
            raise ValueError()
        if type(package["size"]) is not int or not 0 < package["size"] <= MAX_PACKAGE_SIZE:
            raise ValueError()
        if not re.fullmatch(r"[a-f0-9]{64}", package["sha256"]) or not re.fullmatch(r"[a-f0-9]{40}", package["commit"]):
            raise ValueError()
        return manifest
    except UpdateError:
        raise
    except Exception:
        raise UpdateError("invalid_release", "更新清单签名、有效期或发布内容校验失败", 422) from None


def security_block_error(exc):
    """Use Windows' explicit virus/removed status, never infer it from access denied."""
    if getattr(exc, "winerror", None) in (225, 226):
        return UpdateError("security_blocked", "更新文件被 Windows 安全防护阻止或隔离，请查看 Windows 安全中心的保护历史记录。请勿反复安装或关闭防护。", 422)
    return None


def verify_package(path: Path, manifest):
    try:
        _verify_package(path, manifest)
    except OSError as exc:
        blocked = security_block_error(exc)
        if blocked:
            raise blocked from exc
        raise


def _verify_package(path: Path, manifest):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != manifest["installer"]["size"]:
        raise UpdateError("invalid_package", "更新文件不完整，请重新下载", 422)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != manifest["installer"]["sha256"]:
        raise UpdateError("invalid_package", "更新文件校验失败，请重新下载", 422)
