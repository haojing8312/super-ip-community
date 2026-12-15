"""Shared immutable component identities, independent of product releases."""
import base64
from pathlib import Path
import re

IDENTITY = "archive-sha256-v1"
SLOTS = {"customer-service": "c", "video-render": "v", "native-edit": "n"}


def content_version(digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid component digest")
    return "content-" + digest[:16]


def archive_name(identifier, item, version, commit):
    if item.get("identity") == IDENTITY:
        if item.get("version") != content_version(item.get("sha256")):
            raise ValueError("Component version differs from its immutable content")
        return f"{identifier}-{item['sha256']}-windows-x64.zip"
    if "identity" in item:
        raise ValueError("Unsupported component identity")
    return f"{identifier}-{version}-{commit[:8]}-windows-x64.zip"


def storage_path(root, item, commit, identifier):
    """Full 256-bit identity in 53 case-insensitive-safe path characters.

    A flattened role + lowercase Base32 key is no longer than the legacy
    video path's commit/component pair. No digest bits are truncated.
    """
    prefix = SLOTS[identifier]
    if item.get("identity") == IDENTITY:
        content_version(item.get("sha256"))
        encoded = base64.b32encode(bytes.fromhex(item["sha256"])).decode("ascii").rstrip("=").lower()
        return Path(root) / (prefix + encoded)
    if "identity" in item or not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Invalid legacy component storage identity")
    return Path(root) / commit / identifier


def staging_path(root, identifier, job_id):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise ValueError("Invalid component preparation identity")
    return Path(root) / ".staging" / (SLOTS[identifier] + job_id)


def marker(item, commit, identifier):
    if "identity" in item and item["identity"] != IDENTITY:
        raise ValueError("Unsupported component identity")
    result = {"component_id": identifier, "version": item["version"], "sha256": item["sha256"]}
    if item.get("identity") == IDENTITY:
        if item["version"] != content_version(item["sha256"]):
            raise ValueError("Invalid immutable component version")
        result["schema"] = 2
    else:
        result["release_commit"] = commit
    return result
