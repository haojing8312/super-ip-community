"""One owner-scoped asset directory for management and production consumers."""
import json
from pathlib import Path


def public_asset(value, extra=False, *, include_path=False):
    from .production import _redact
    result = _redact(value)
    if include_path and value.get("path"):
        result["path"] = value["path"]  # Existing owned media-management contract.
    prefix = "production" if extra else "media"
    result["file_url"] = f"/api/{prefix}/assets/{value['id']}/file"
    path = Path(value["path"]) if value.get("path") else None
    try:
        stat = path.stat() if path and path.is_file() else None
        available = bool(stat and (value.get("size") is None or stat.st_size == value["size"]))
    except OSError:
        available = False
    result.update(available=available, reason=None if available else "素材文件暂不可用，请重新导入")
    if value.get("kind") == "avatar_image":
        result["thumbnail_url"] = result["file_url"] if available else None
    return result


def list_assets(db, user, *, include_extra=True, include_path=False):
    rows = []
    tables = ["media_assets", *(["production_assets"] if include_extra else [])]
    for table in tables:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        rows.extend(public_asset(json.loads(row["value"]), table == "production_assets", include_path=include_path)
                    for row in db.execute(f"SELECT value FROM {table} WHERE user_id=? ORDER BY rowid DESC", (user,)))
    return rows
