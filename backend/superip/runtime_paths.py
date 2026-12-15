"""Resolve pinned optional runtimes without downloading during a read/probe."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sys
from .component_identity import IDENTITY, archive_name, marker as component_marker, storage_path

COMPONENT_ROOTS = {"customer-service": "customer-service", "video-render": "video-runtime", "native-edit": "adu-runtime"}
_data_dir: Path | None = None


def bundle_root() -> Path:
    return (Path(sys._MEIPASS) if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[2] / ".local/runtime-bundle")


def manifest_path() -> Path:
    return bundle_root() / "runtime-components.json"


def load_manifest(path: Path | None = None) -> dict:
    path = path or manifest_path()
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(value, dict) or value.get("schema") not in (1, 2)
            or not re.fullmatch(r"[0-9a-f]{40}", str(value.get("release_commit", "")))
            or not isinstance(value.get("components"), dict)):
        raise ValueError("Invalid bundled component manifest")
    if value["schema"] == 2:
        if set(value["components"]) != set(COMPONENT_ROOTS):
            raise ValueError("Incomplete independent component manifest")
        for identifier, item in value["components"].items():
            if (item.get("identity") != IDENTITY or item.get("root") != COMPONENT_ROOTS[identifier]
                    or item.get("filename") != archive_name(identifier, item, value.get("release_version"), value["release_commit"])):
                raise ValueError("Invalid independent component identity")
    elif any("identity" in item for item in value["components"].values()):
        raise ValueError("Mixed legacy and independent component identities")
    return value


def is_component_ready(root: Path, item: dict, commit: str, component_id: str) -> bool:
    try:
        marker = json.loads((root / ".runtime-component.json").read_text(encoding="utf-8"))
        if marker != component_marker(item, commit, component_id):
            return False
        entries = item.get("entrypoints")
        return bool(entries) and all(
            isinstance(name, str) and "\\" not in name and ":" not in name
            and not Path(name).is_absolute() and ".." not in Path(name).parts
            and (root / name).resolve().is_relative_to(root.resolve())
            and (root / name).is_file() for name in entries)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def component_root(component_id: str, data_dir: Path | None = None) -> Path:
    name = COMPONENT_ROOTS[component_id]
    metadata_path = manifest_path()
    if not metadata_path.is_file():
        # Older full installations and source development remain usable.
        return (bundle_root() / name if getattr(sys, "frozen", False)
                else Path(__file__).resolve().parents[2] / "integrations" / name)
    try:
        manifest = load_manifest(metadata_path)
        if component_id == "native-edit" and manifest["schema"] == 1 and component_id not in manifest["components"]:
            return bundle_root() / name  # Legacy full packages bundled this runtime without a separate archive.
        item = manifest["components"][component_id]
        if item["root"] != name:
            raise ValueError("Unexpected component root")
        packaged = bundle_root() / name
        if is_component_ready(packaged, item, manifest["release_commit"], component_id):
            return packaged
        selected = data_dir or _data_dir
        if selected is None:
            from .config import Settings
            selected = Settings.from_env().data_dir
        managed = storage_path(Path(selected) / "runtimes/bundled", item, manifest["release_commit"], component_id)
        if is_component_ready(managed, item, manifest["release_commit"], component_id):
            return managed
        # Never fall back to stale full-package files after a lite upgrade.
        return managed / ".not-ready"
    except (OSError, ValueError, KeyError, TypeError):
        return bundle_root() / ".unavailable" / name


def shared_node(legacy_root: Path | None = None, *, allow_system: bool = True) -> Path:
    name = "node.exe" if os.name == "nt" else "node"
    shared = bundle_root() / "runtime-node" / name
    if shared.is_file():
        return shared
    if legacy_root is not None and (Path(legacy_root) / name).is_file():
        return Path(legacy_root) / name
    if not getattr(sys, "frozen", False):
        development = Path(__file__).resolve().parents[2] / "integrations/video-runtime/runtime" / name
        if development.is_file():
            return development
    found = shutil.which("node") if allow_system else None
    return Path(found) if found else shared


def configure(data_dir: Path) -> None:
    global _data_dir
    _data_dir = Path(data_dir)
    node = bundle_root() / "runtime-node" / ("node.exe" if os.name == "nt" else "node")
    if node.is_file():
        os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(node)
