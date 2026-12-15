"""Stable installation identity shared by desktop, CLI and MCP."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_CONTROL_URL = "https://community.invalid"


def identity(base_url: str, tenant: int) -> dict:
    parsed = urlsplit(base_url.rstrip("/"))
    if not 0 <= tenant <= 2**63 - 1 or parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
        raise ValueError("工作台服务地址或租户配置无效")
    origin = f"{parsed.scheme}://{parsed.netloc.lower()}"
    return {"version": 1, "control_origin": origin, "tenant_id": tenant}


def profile_root(root: Path, base_url: str, tenant: int, *, read_only=False) -> Path:
    binding = identity(base_url, tenant)
    from .oem import profile
    oem = profile()
    if oem:
        if tenant != oem['tenant_id']:
            raise ValueError('客户端租户身份不匹配')
        # Stable across domain/brand changes. Keep an existing v1 directory on upgrade.
        marker = root / '.tenant-binding.json'
        if marker.exists():
            try:
                old = json.loads(marker.read_text(encoding='utf-8'))
                if not isinstance(old, dict):
                    old = {}
            except (OSError, ValueError):
                old = {}
            if old.get('tenant_id') == tenant and (old.get('installation_id') == oem['installation_id'] or old == binding):
                return root
        legacy_digest = hashlib.sha256(json.dumps({**binding, "root": os.path.normcase(str(root.resolve()))}, sort_keys=True).encode()).hexdigest()[:20]
        legacy = root.parent / "SuperIPProfiles" / f"SuperIPWorkbench-{legacy_digest}"
        stable = root.parent / "SuperIPProfiles" / oem['installation_id']
        adoption = stable.with_suffix('.adopted.json')
        if adoption.exists():
            adopted = Path(json.loads(adoption.read_text(encoding='utf-8'))['path'])
            # This is the stable location anchor, including after data removal.
            # Actual data ownership is checked by lifecycle inspection and claim()
            # before Store opens it. Missing data must not hide this anchor.
            if (not adopted.is_absolute() or adopted.parent != legacy.parent
                    or not adopted.name.startswith('SuperIPWorkbench-') or '..' in adopted.parts):
                raise ValueError('历史资料目录位置不可用')
            return adopted
        if not stable.exists() and (legacy / '.tenant-binding.json').is_file():
            if json.loads((legacy / '.tenant-binding.json').read_text(encoding='utf-8')) != binding:
                raise ValueError('历史资料目录与当前工作台不匹配')
            if not read_only:
                adoption.parent.mkdir(parents=True, exist_ok=True)
                with adoption.open('x', encoding='utf-8') as stream:
                    json.dump({'path':str(legacy.resolve())}, stream)
            return legacy
        return stable
    marker = root / ".tenant-binding.json"
    if marker.exists():
        try:
            recorded = json.loads(marker.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            recorded = None
        if recorded == binding:
            return root
    if tenant == 0 and binding["control_origin"] == DEFAULT_CONTROL_URL:
        return root
    digest = hashlib.sha256(json.dumps({**binding, "root": os.path.normcase(str(root.resolve()))}, sort_keys=True).encode()).hexdigest()[:20]
    return root.parent / "SuperIPProfiles" / f"SuperIPWorkbench-{digest}"


def environment_identity() -> dict:
    return identity(os.environ.get("SUPERIP_CONTROL_BASE_URL", DEFAULT_CONTROL_URL),
                    int(os.environ.get("SUPERIP_TENANT_ID", "0")))


def default_local_port() -> int:
    binding = environment_identity()
    from .oem import installation_id
    installed = installation_id()
    if installed:
        return 33721 + int(hashlib.sha256(installed.encode()).hexdigest()[:8], 16) % 26000
    if binding == identity(DEFAULT_CONTROL_URL, 0):
        return 33720
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    return 33721 + int(digest[:8], 16) % 26000


def claim(root: Path, base_url: str, tenant: int) -> None:
    """Refuse an accidentally reused profile before any DB/recovery mutation."""
    expected = identity(base_url, tenant)
    from .oem import profile
    oem = profile()
    if oem:
        if tenant != oem['tenant_id']:
            raise ValueError('客户端租户身份不匹配')
        expected = {"version": 2, "installation_id": oem['installation_id'], "tenant_id": tenant}
    path = root / ".tenant-binding.json"
    root.mkdir(parents=True, exist_ok=True)
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        if oem and old == identity(base_url, tenant):
            temporary = path.with_suffix('.oem.tmp')
            temporary.write_text(json.dumps(expected), encoding='utf-8')
            temporary.replace(path)
            return
        if old != expected:
            raise ValueError("当前资料目录属于另一工作台，请使用对应的工作台配置重新打开")
        return
    if tenant != 0 and (root / "workbench.sqlite3").exists():
        raise ValueError("当前目录存在尚未绑定的历史资料，请使用新的租户资料目录")
    # Exclusive create makes concurrent starts agree on exactly one identity.
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(expected, stream, ensure_ascii=False)
    except FileExistsError:
        if json.loads(path.read_text(encoding="utf-8")) != expected:
            raise ValueError("当前资料目录属于另一工作台") from None


def public_brand(value: dict, tenant: int) -> dict:
    import re
    if not isinstance(value, dict) or str(value.get("tenantId")) != str(tenant):
        raise ValueError("工作台配置与当前租户不一致")
    name = value.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
        raise ValueError("工作台名称无效")
    color = value.get("accentColor", "#dec28d")
    if not isinstance(color, str) or not re.fullmatch(r"#[a-fA-F0-9]{6}", color):
        raise ValueError("工作台颜色无效")
    urls = {}
    for field in ("logoUrl", "loginBackgroundUrl", "helpUrl"):
        url = value.get(field, "")
        if not isinstance(url, str) or len(url) > 2048:
            raise ValueError("工作台图片或帮助地址无效")
        parsed = urlsplit(url)
        if url and (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password):
            raise ValueError("工作台图片或帮助地址无效")
        urls[field] = url
    support = value.get("supportText", "")
    if not isinstance(support, str) or len(support) > 200 or any(ord(c) < 32 for c in support):
        raise ValueError("工作台联系说明无效")
    markdown = value.get("helpMarkdown", "")
    if (not isinstance(markdown, str)
            or len(markdown.encode("utf-16-le", errors="surrogatepass")) > 40000
            or any((ord(c) < 32 or 127 <= ord(c) <= 159) and c not in "\n\r\t" for c in markdown)):
        raise ValueError("工作台帮助内容无效")
    return {"tenantId": str(tenant), "name": name.strip(), **urls, "supportText": support, "helpMarkdown": markdown,
            "accentColor": color, "available": value.get("available") is True,
            "revision": value.get("revision", 0)}
