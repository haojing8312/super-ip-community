"""Validated paths and digests shared by native method definitions."""
from pathlib import Path
from .read_verification import file_digest, once_per_read
from .read_timing import measured

@once_per_read
def _resolved(path):
    return path.resolve()


@once_per_read
def _linked(path):
    return path.is_symlink() or getattr(path, 'is_junction', lambda: False)()


@once_per_read
@measured('catalog_paths')
def _safe(root, name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("Invalid recipe path")
    if any(part in {"", ".", ".."} for part in name.split("/")):
        raise ValueError("Invalid recipe path")
    path = root / name
    if not _resolved(path).is_relative_to(_resolved(root)):
        raise ValueError("Invalid recipe path")
    for part in [path, *path.parents]:
        if part == root.parent:
            break
        if _linked(part):
            raise ValueError("Linked recipe path")
    return path


@once_per_read
def _sha(path):
    return file_digest(path)
