"""Fixed-root bounded reads; no recursive walks or application configuration writes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat


def safe_path(root: Path, path: Path) -> bool:
    root, path = Path(root).absolute(), Path(path).absolute()
    if not path.is_relative_to(root):
        return False
    try:
        for item in (path, *path.parents):
            if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
                return False
            if item.exists() and getattr(item.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400:
                return False
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError, RuntimeError):
        return False


def read_tail(root: Path, path: Path, limit: int = 512 * 1024):
    if not safe_path(root, path):
        return None, {"status": "unsafe_path"}
    try:
        before = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            return None, {"status": "unreadable"}
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino) or not safe_path(root, path):
                return None, {"status": "unsafe_path"}
            size = opened.st_size
            stream.seek(max(0, size - limit))
            raw = stream.read(min(limit, size))
        return raw, {"status": "truncated" if size > limit else "collected", "source_bytes": size,
                     "read_bytes": len(raw)}
    except FileNotFoundError:
        return None, {"status": "missing"}
    except OSError:
        return None, {"status": "unreadable"}


def read_json(root: Path, path: Path, limit: int = 512 * 1024):
    raw, info = read_tail(root, path, limit)
    if raw is None:
        return None, info
    if info["status"] == "truncated":
        return None, info
    try:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError()
        return value, info
    except (ValueError, UnicodeError):
        return None, {**info, "status": "invalid_format"}
