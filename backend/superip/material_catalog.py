"""Local video clip catalog, separate from voice/avatar/production assets."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import unquote

import anyio
from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from .local_files import file_route

from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from .media import load_config, register_managed_reference_video
from .media_runner import MediaFailure, child_options, probe_media
from .material_library import IMAGE_SUFFIXES, MaterialRef, defaults, detail, digest, library, save_detail, ungrouped_id
from .material_analysis import clean_tags


VIDEO_SUFFIXES = {".mp4", ".mov", ".avi", ".mkv"}
VIDEO_MIME = {".mp4": "video/mp4", ".mov": "video/quicktime",
              ".avi": "video/x-msvideo", ".mkv": "video/x-matroska"}
MAX_UPLOAD_BYTES = 500 * 1024 * 1024


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def owner_directory(user_id: str) -> str:
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:24]


def _queue_cleanup(db, kind: str, user: str, item_id: str, path: str):
    db.execute(
        """INSERT OR IGNORE INTO material_file_cleanup
           (id,kind,user_id,item_id,path,created_at) VALUES(?,?,?,?,?,?)""",
        (str(uuid.uuid4()), kind, user, item_id, path, timestamp()),
    )


def _cleanup_target(app, row):
    """Return only a server-owned copy below the selected data directory."""
    base = Path(app.state.settings.data_dir).resolve()
    path = Path(row["path"])
    suffix = path.suffix.lower()
    if suffix not in VIDEO_SUFFIXES | IMAGE_SUFFIXES or path.name != "clip" + suffix:
        return None
    if row["kind"] == "catalog":
        root = (base / "material_catalog").resolve()
        expected = root / owner_directory(row["user_id"]) / row["item_id"] / path.name
    elif row["kind"] == "media_use":
        root = (base / "media" / "imports").resolve()
        try:
            directory_id = str(uuid.UUID(path.parent.name))
        except ValueError:
            return None
        expected = root / directory_id / path.name
    else:
        return None
    if not root.is_relative_to(base) or path != expected or not path.resolve().is_relative_to(root):
        return None
    return path


def cleanup_catalog_files(app, *, recover_in_progress: bool = True,
                          limit: int | None = None) -> dict:
    """Retry persisted cleanup debts. Call once at startup and after catalog deletion."""
    store = app.state.store
    if recover_in_progress:
        with store.transaction() as db:
            for op in db.execute("SELECT * FROM material_import_ops").fetchall():
                _queue_cleanup(db, "catalog", op["user_id"], op["item_id"], op["target_path"])
            db.execute("DELETE FROM material_import_ops")
            db.execute("DELETE FROM material_upload_keys WHERE status='processing'")
            for op in db.execute(
                    "SELECT * FROM material_use_ops WHERE status='processing'").fetchall():
                _queue_cleanup(db, "media_use", op["user_id"], op["item_id"], op["target_path"])
            db.execute("DELETE FROM material_use_ops WHERE status='processing'")
    with store.transaction() as db:
        for op in db.execute("SELECT * FROM material_use_ops WHERE status='ready'").fetchall():
            asset = db.execute(
                "SELECT 1 FROM media_assets WHERE id=? AND user_id=?",
                (op["asset_id"], op["user_id"]),
            ).fetchone()
            if asset:
                continue
            referenced = any(
                json.loads(row["value"]).get("path") == op["target_path"]
                for row in db.execute(
                    "SELECT value FROM media_assets WHERE user_id=?", (op["user_id"],),
                ).fetchall()
            )
            if not referenced:
                _queue_cleanup(db, "media_use", op["user_id"], op["item_id"], op["target_path"])
            db.execute(
                "DELETE FROM material_use_ops WHERE user_id=? AND item_id=? AND version=?",
                (op["user_id"], op["item_id"], op["version"]),
            )
    removed = 0
    sql = "SELECT * FROM material_file_cleanup ORDER BY created_at,id"
    for debt in store.all(sql + (" LIMIT ?" if limit is not None else ""),
                          (limit,) if limit is not None else ()):
        path = _cleanup_target(app, debt)
        if path is None:
            continue  # A modified path is never trusted as a deletion target.
        try:
            path.unlink(missing_ok=True)
            if path.parent.exists():
                path.parent.rmdir()
        except OSError:
            continue  # Windows preview handles may hold the file until a later retry.
        with store.transaction() as db:
            db.execute("DELETE FROM material_file_cleanup WHERE id=?", (debt["id"],))
        removed += 1
    return {"removed": removed, "remaining": len(store.all("SELECT id FROM material_file_cleanup"))}


def check_video(path: Path, ffprobe: str, ffmpeg: str) -> dict:
    """Probe a real video and decode its full video stream before indexing it."""
    info = probe_media(str(path), ffprobe)
    if not info["has_video"] or info["width"] <= 0 or info["height"] <= 0:
        raise MediaFailure("invalid_asset", "文件没有可播放的视频画面")
    try:
        result = subprocess.run(
            [ffmpeg or "ffmpeg", "-nostdin", "-v", "error", "-xerror",
             "-err_detect", "explode", "-i", str(path), "-map", "0:v:0",
             "-f", "null", "-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=300, check=False, shell=False,
            **child_options(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MediaFailure("video_validation_failed", "无法完成视频校验，请检查 FFmpeg 设置或视频文件") from exc
    if result.returncode:
        raise MediaFailure("invalid_asset", "视频无法完整解码，文件可能已损坏")
    return info


class CategoryInput(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)


class ItemUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    category_id: str
    expected_version: int = Field(ge=1)
    tags: list[str] | None = Field(default=None, max_length=12)


class MaterialSelection(BaseModel):
    items: list[MaterialRef] = Field(default_factory=list, max_length=5000)
    category_id: str | None = None
    force: bool = False


class MaterialSettings(BaseModel):
    auto_analyze: bool = True


class UseInput(BaseModel):
    expected_version: int = Field(ge=1)


def create_material_catalog_router(app, authenticated, error):
    router = APIRouter(prefix="/api/material-catalog")
    if hasattr(app.state, "store"):
        library(app)

    def uid(auth):
        library(app)
        return str(auth["user"]["id"])

    def local_root(relative: str):
        data_dir = Path(app.state.settings.data_dir).resolve()
        target = (data_dir / relative).resolve()
        if not target.is_relative_to(data_dir):
            raise error(400, "invalid_workdir", "工作目录中的素材路径指向目录外，请检查目录设置")
        return target

    def catalog_root():
        return local_root("material_catalog")

    def category_row(category_id: str, user: str, db=None):
        sql = "SELECT * FROM material_categories WHERE id=? AND user_id=?"
        row = (db.execute(sql, (category_id, user)).fetchone() if db is not None
               else app.state.store.one(sql, (category_id, user)))
        if row is None:
            raise error(404, "category_not_found", "分类不存在，请刷新后重新选择")
        return dict(row)

    def item_row(item_id: str, user: str, db=None):
        sql = "SELECT * FROM material_items WHERE id=? AND user_id=?"
        row = (db.execute(sql, (item_id, user)).fetchone() if db is not None
               else app.state.store.one(sql, (item_id, user)))
        if row is None:
            raise error(404, "not_found", "素材不存在")
        return dict(row)

    def public_item(row):
        return {key: row[key] for key in (
            "id", "category_id", "name", "description", "filename", "size",
            "duration", "version", "created_at", "updated_at"
        )} | {"file_url": f"/api/material-catalog/items/{row['id']}/file", **library(app).enrich(row)}

    @router.get("/settings")
    def settings_get(auth=Depends(authenticated)):
        return {"auto_analyze": library(app).auto_enabled(uid(auth))}

    @router.put("/settings")
    def settings_put(body: MaterialSettings, auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            db.execute("INSERT INTO material_preferences VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET auto_analyze=excluded.auto_analyze",
                       (uid(auth), int(body.auto_analyze)))
        return body.model_dump()

    @router.get("/tags")
    def tags_get(category_id: str = "", kind: Literal["", "image", "video"] = "", auth=Depends(authenticated)):
        rows = app.state.store.all("""SELECT t.tag,COUNT(*) AS count FROM material_tags t
            JOIN material_items i ON i.id=t.item_id AND i.user_id=t.user_id
            WHERE t.user_id=? AND (?='' OR i.category_id=?)
            AND (?='' OR CASE WHEN lower(i.filename) GLOB '*.png' OR lower(i.filename) GLOB '*.jpg'
                 OR lower(i.filename) GLOB '*.jpeg' OR lower(i.filename) GLOB '*.webp' THEN 'image' ELSE 'video' END=?)
            GROUP BY t.tag ORDER BY count DESC,t.tag LIMIT 100""",
            (uid(auth), category_id, category_id, kind, kind))
        return {"items": [dict(row) for row in rows]}

    def selected(body, user, db):
        if len({r.id for r in body.items}) != len(body.items):
            raise error(400, "invalid_selection", "请选择不重复的素材")
        rows = [item_row(ref.id, user, db) for ref in body.items]
        if any(row["version"] != ref.version for row, ref in zip(rows, body.items)):
            raise error(409, "version_conflict", "素材已修改，请刷新后重新选择")
        return rows

    @router.post("/selection")
    def selection(body: MaterialSelection, auth=Depends(authenticated)):
        user = uid(auth)
        with app.state.store.transaction() as db:
            if body.category_id:
                db.execute("BEGIN IMMEDIATE")
            rows = selected(body, user, db)
            if body.category_id:
                category_row(body.category_id, user, db)
                for row in rows:
                    db.execute("UPDATE material_items SET category_id=?,version=version+1,updated_at=? WHERE id=? AND user_id=?",
                               (body.category_id, timestamp(), row["id"], user))
                    value = detail(db, user, row["id"]); value["category_manual"] = True
                    save_detail(db, user, row["id"], value)
        return {"items": [public_item(item_row(row["id"], user)) for row in rows]}

    @router.post("/analyze")
    def analyze(body: MaterialSelection, auth=Depends(authenticated)):
        user = uid(auth)
        with app.state.store.transaction() as db:
            rows = selected(body, user, db)
        try:
            return {"jobs": [library(app).start(user, row["id"], force=body.force) for row in rows]}
        except MediaFailure as exc:
            raise error(409, exc.code, exc.message) from None

    @router.get("/analysis/{job_id}")
    def analysis_job(job_id: str, auth=Depends(authenticated)):
        row = app.state.store.one("SELECT value FROM material_analysis_jobs WHERE id=? AND user_id=?", (job_id, uid(auth)))
        if not row:
            raise error(404, "not_found", "整理任务不存在")
        return {"job": json.loads(row["value"])}

    @router.post("/analysis/{job_id}/cancel")
    def cancel_analysis(job_id: str, auth=Depends(authenticated)):
        try:
            return {"job": library(app).cancel(uid(auth), job_id)}
        except MediaFailure as exc:
            raise error(404, exc.code, exc.message) from None

    @router.get("/categories")
    def categories_get(auth=Depends(authenticated)):
        cleanup_catalog_files(app, recover_in_progress=False, limit=10)
        defaults(app.state.store, uid(auth))
        rows = app.state.store.all(
            """SELECT c.*, COUNT(i.id) AS count FROM material_categories c
               LEFT JOIN material_items i ON i.category_id=c.id AND i.user_id=c.user_id
               WHERE c.user_id=? GROUP BY c.id ORDER BY c.created_at,c.id""",
            (uid(auth),),
        )
        return {"categories": [{**{key: row[key] for key in
                 ("id", "name", "description", "count", "created_at")},
                 "is_system": row["id"] == ungrouped_id(uid(auth))} for row in rows]}

    @router.post("/categories")
    def category_create(body: CategoryInput, auth=Depends(authenticated)):
        user = uid(auth)
        name = body.name.strip()
        if not name:
            raise error(400, "invalid_category", "请填写分组名称")
        if name in {"未分组", "全部素材"}:
            raise error(400, "reserved_category", "这是系统筛选名称，请使用产品、服务或项目名称")
        value = {"id": str(uuid.uuid4()), "name": name,
                 "description": body.description.strip(), "created_at": timestamp()}
        try:
            with app.state.store.transaction() as db:
                db.execute(
                    "INSERT INTO material_categories(id,user_id,name,name_key,description,created_at) VALUES(?,?,?,?,?,?)",
                    (value["id"], user, name, name.casefold(), value["description"], value["created_at"]),
                )
        except sqlite3.IntegrityError:
            raise error(409, "duplicate_category", "此分组已存在") from None
        return {"category": {**value, "count": 0}}

    @router.put("/categories/{category_id}")
    def category_rename(category_id: str, body: CategoryInput, auth=Depends(authenticated)):
        name = body.name.strip()
        category_row(category_id, uid(auth))
        if category_id == ungrouped_id(uid(auth)):
            raise error(400, "system_category", "未分组是系统状态，无需改名")
        if not name:
            raise error(400, "invalid_category", "请填写分组名称")
        if name in {"未分组", "全部素材"}:
            raise error(400, "reserved_category", "这是系统筛选名称，请使用产品、服务或项目名称")
        try:
            with app.state.store.transaction() as db:
                category_row(category_id, uid(auth), db)
                db.execute("UPDATE material_categories SET name=?,name_key=? WHERE id=? AND user_id=?",
                           (name, name.casefold(), category_id, uid(auth)))
        except sqlite3.IntegrityError:
            raise error(409, "duplicate_category", "此分组已存在") from None
        return {"category": category_row(category_id, uid(auth))}

    @router.get("/items")
    def items_get(category_id: str | None = None, q: str = Query(default="", max_length=200), tag: list[str] = Query(default=[]),
                  kind: Literal["", "image", "video"] = "",
                  auth=Depends(authenticated)):
        user = uid(auth)
        if category_id:
            category_row(category_id, user)
        if category_id:
            rows = app.state.store.all(
                "SELECT * FROM material_items WHERE user_id=? AND category_id=? ORDER BY created_at DESC,id",
                (user, category_id),
            )
        else:
            rows = app.state.store.all(
                "SELECT * FROM material_items WHERE user_id=? ORDER BY created_at DESC,id", (user,),
            )
        needle = q.strip().casefold()
        if kind:
            rows = [row for row in rows if ("image" if Path(row["filename"]).suffix.lower() in IMAGE_SUFFIXES else "video") == kind]
        for term in set(t.strip().casefold() for t in tag if t.strip()):
            ids = {r["item_id"] for r in app.state.store.all("SELECT item_id FROM material_tags WHERE user_id=? AND tag=?", (user, term))}
            rows = [row for row in rows if row["id"] in ids]
        if needle:
            indexed = {r["id"]: json.loads(r["value"]) for r in app.state.store.all("SELECT id,value FROM material_details WHERE user_id=?", (user,))}
            rows = [row for row in rows if needle in row["name"].casefold()
                    or needle in row["description"].casefold() or needle in json.dumps(indexed.get(row["id"], {}).get("tags", []), ensure_ascii=False).casefold()
                    or needle in json.dumps(indexed.get(row["id"], {}).get("segments", []), ensure_ascii=False).casefold()]
        return {"items": [public_item(row) for row in rows]}

    @router.post("/items/import")
    async def item_import(request: Request, category_id: str = "",
                          description: str = Query(default="", max_length=500),
                          auto_analyze: bool = False,
                          request_id: str | None = Query(default=None, min_length=1, max_length=128),
                          auth=Depends(authenticated)):
        user = uid(auth)
        category_manual = bool(category_id)
        category_id = category_id or defaults(app.state.store, user)
        category_row(category_id, user)
        try:
            filename = unquote(request.headers.get("x-filename", ""), errors="strict")
        except UnicodeError:
            raise error(400, "invalid_asset", "文件名编码无效") from None
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
        filename = re.sub(r"[\x00-\x1f\x7f]", "", filename)[:255]
        suffix = Path(filename).suffix.lower()
        if not filename or suffix not in VIDEO_SUFFIXES | IMAGE_SUFFIXES:
            raise error(400, "invalid_asset", "请选择视频或 PNG、JPG、WebP 图片")
        mime = request.headers.get("content-type", "application/octet-stream").split(";", 1)[0].lower()
        if mime != "application/octet-stream" and not mime.startswith(("video/", "image/")):
            raise error(400, "invalid_asset", "请选择视频或图片文件")
        length = request.headers.get("content-length")
        if length:
            try:
                declared_size = int(length)
                if declared_size < 0:
                    raise ValueError()
                if declared_size > MAX_UPLOAD_BYTES:
                    raise error(413, "file_too_large", "单个视频不能超过 500 MB")
            except ValueError:
                raise error(400, "invalid_asset", "文件大小无效") from None
        item_id = str(uuid.uuid4())
        directory = catalog_root() / owner_directory(user) / item_id
        target = directory / ("clip" + suffix)
        saved = False
        request_key = request_id or str(uuid.uuid4())
        payload = json.dumps(
            {"category_id": category_id, "description": description.strip(), "filename": filename},
            ensure_ascii=False, sort_keys=True,
        )
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT * FROM material_upload_keys WHERE user_id=? AND request_id=?",
                (user, request_key),
            ).fetchone()
            if previous:
                if previous["payload"] != payload:
                    raise error(409, "request_conflict", "同一次上传的文件信息已变化，请重新选择文件")
                if previous["status"] == "processing":
                    raise error(409, "upload_in_progress", "视频仍在上传或校验，请稍后重试")
                existing = item_row(previous["item_id"], user, db)
                path = Path(existing["path"])
                expected = catalog_root() / owner_directory(user) / previous["item_id"] / (
                    "clip" + Path(existing["filename"]).suffix.lower())
                if path != expected or not path.resolve().is_relative_to(catalog_root()) or not path.is_file():
                    raise error(404, "file_missing", "已保存的视频文件不存在，请重新选择文件")
                return {"item": public_item(existing)}
            db.execute(
                """INSERT INTO material_upload_keys
                   (user_id,request_id,item_id,status,payload,updated_at)
                   VALUES(?,?,?,'processing',?,?)""",
                (user, request_key, item_id, payload, timestamp()),
            )
            db.execute(
                "INSERT INTO material_import_ops(item_id,user_id,target_path,updated_at) VALUES(?,?,?,?)",
                (item_id, user, str(target), timestamp()),
            )
        try:
            directory.mkdir(parents=True, exist_ok=False)
            size = 0
            async with await anyio.open_file(target, "xb") as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise error(413, "file_too_large", "单个视频不能超过 500 MB")
                    await output.write(chunk)
            if not size:
                raise error(400, "invalid_asset", "文件内容为空")
            config = load_config(app.state.store, user)
            try:
                if suffix in IMAGE_SUFFIXES:
                    from PIL import Image
                    def check_image():
                        with Image.open(target) as picture:
                            if picture.width * picture.height > 40_000_000:
                                raise MediaFailure("image_too_large", "图片尺寸过大，请缩小后上传")
                            picture.load()
                            return {"duration": 0, "width": picture.width, "height": picture.height}
                    metadata = await run_in_threadpool(check_image)
                else:
                    metadata = await run_in_threadpool(check_video, target, config["ffprobe"], config["ffmpeg"])
            except MediaFailure as exc:
                raise error(400, exc.code, exc.message) from None
            name = re.sub(r"[\x00-\x1f]", " ", Path(filename).stem).strip()[:200] or "视频素材"
            created_at = timestamp()
            row = {
                "id": item_id, "category_id": category_id, "name": name,
                "description": description.strip(), "filename": filename,
                "path": str(target), "size": size, "duration": metadata["duration"],
                "version": 1, "created_at": created_at, "updated_at": created_at,
            }
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                category_row(category_id, user, db)
                db.execute(
                    """INSERT INTO material_items
                       (id,user_id,category_id,name,description,filename,path,size,duration,version,created_at,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (item_id, user, category_id, name, row["description"], filename,
                     str(target), size, row["duration"], 1, created_at, created_at),
                )
                db.execute("DELETE FROM material_import_ops WHERE item_id=?", (item_id,))
                save_detail(db, user, item_id, {"sha256": digest(target), "tags": [], "segments": [],
                    "width": metadata.get("width"), "height": metadata.get("height"),
                    "category_manual": category_manual, "description_manual": bool(description.strip()), "analysis_status": "pending"})
                db.execute(
                    """UPDATE material_upload_keys SET status='ready',updated_at=?
                       WHERE user_id=? AND request_id=? AND item_id=?""",
                    (timestamp(), user, request_key, item_id),
                )
            saved = True
            if auto_analyze and library(app).auto_enabled(user):
                try:
                    library(app).start(user, item_id)
                except MediaFailure:
                    pass  # Import success is independent of optional analysis availability.
            return {"item": public_item(item_row(item_id, user))}
        except ClientDisconnect:
            raise error(400, "upload_cancelled", "上传已取消") from None
        except OSError:
            raise error(400, "save_failed", "无法保存视频，请检查工作目录和剩余磁盘空间") from None
        finally:
            if not saved:
                with app.state.store.transaction() as db:
                    db.execute("DELETE FROM material_import_ops WHERE item_id=?", (item_id,))
                    db.execute(
                        """DELETE FROM material_upload_keys
                           WHERE user_id=? AND request_id=? AND item_id=? AND status='processing'""",
                        (user, request_key, item_id),
                    )
                    _queue_cleanup(db, "catalog", user, item_id, str(target))
                cleanup_catalog_files(app, recover_in_progress=False)

    async def import_owned_file(user, path, *, description, request_id):
        """Internal producers use the identical import, validation and deduplication path."""
        from urllib.parse import quote
        path = Path(path)
        async def chunks():
            async with await anyio.open_file(path, 'rb') as stream:
                while chunk := await stream.read(1024 * 1024):
                    yield chunk
        iterator = chunks().__aiter__()
        async def receive():
            try:
                return {'type': 'http.request', 'body': await iterator.__anext__(), 'more_body': True}
            except StopAsyncIteration:
                return {'type': 'http.request', 'body': b'', 'more_body': False}
        request = Request({'type': 'http', 'method': 'POST', 'path': '/internal/material-import',
                           'headers': [(b'x-filename', quote(path.name).encode('ascii')),
                                       (b'content-type', b'application/octet-stream')]}, receive)
        return await item_import(request, category_id='', description=description[:500], auto_analyze=False,
                                 request_id=request_id, auth={'user': {'id': str(user)}})
    app.state.material_import_owned_file = import_owned_file

    @router.get("/items/{item_id}")
    def item_get(item_id: str, auth=Depends(authenticated)):
        return {"item": public_item(item_row(item_id, uid(auth)))}

    @router.put("/items/{item_id}")
    def item_update(item_id: str, body: ItemUpdate, auth=Depends(authenticated)):
        user = uid(auth)
        name = body.name.strip()
        if not name:
            raise error(400, "invalid_asset", "请填写素材名称")
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = item_row(item_id, user, db)
            category_row(body.category_id, user, db)
            if old["version"] != body.expected_version:
                raise error(409, "version_conflict", "素材已更新，请刷新后重试")
            updated_at = timestamp()
            db.execute(
                """UPDATE material_items SET category_id=?,name=?,description=?,version=?,updated_at=?
                   WHERE id=? AND user_id=?""",
                (body.category_id, name, body.description.strip(), old["version"] + 1,
                 updated_at, item_id, user),
            )
            value = detail(db, user, item_id)
            if body.category_id != old["category_id"]:
                value["category_manual"] = True
            if body.description.strip() != old["description"]:
                value["description_manual"] = True
            if body.tags is not None:
                value.update(tags=clean_tags(body.tags), tags_manual=True)
            save_detail(db, user, item_id, value)
        return {"item": public_item({**old, "category_id": body.category_id, "name": name,
                "description": body.description.strip(), "version": old["version"] + 1,
                "updated_at": updated_at})}

    @router.delete("/items/{item_id}")
    def item_delete(item_id: str, auth=Depends(authenticated)):
        user = uid(auth)
        with app.state.store.transaction() as db:
            row = item_row(item_id, user, db)
            _queue_cleanup(db, "catalog", user, item_id, row["path"])
            for operation in db.execute(
                    """SELECT target_path FROM material_use_ops
                       WHERE user_id=? AND item_id=? AND status='processing'""",
                    (user, item_id),
            ).fetchall():
                _queue_cleanup(db, "media_use", user, item_id, operation["target_path"])
            db.execute("DELETE FROM material_use_ops WHERE user_id=? AND item_id=?", (user, item_id))
            db.execute("DELETE FROM material_items WHERE id=? AND user_id=?", (item_id, user))
            db.execute("DELETE FROM material_tags WHERE item_id=? AND user_id=?", (item_id, user))
            db.execute("DELETE FROM material_details WHERE id=? AND user_id=?", (item_id, user))
        cleanup_catalog_files(app, recover_in_progress=False)
        return Response(status_code=204)

    @router.post("/items/{item_id}/use")
    async def item_use(item_id: str, body: UseInput, auth=Depends(authenticated)):
        user = uid(auth)
        token = str(uuid.uuid4())
        target = None
        reserved = False
        committed = False
        cleanup_stale = False
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            row = item_row(item_id, user, db)
            if row["version"] != body.expected_version:
                raise error(409, "version_conflict", "素材已更新，请刷新后重试")
            old = db.execute(
                "SELECT * FROM material_use_ops WHERE user_id=? AND item_id=? AND version=?",
                (user, item_id, row["version"]),
            ).fetchone()
            if old and old["status"] == "ready" and old["asset_id"]:
                asset_row = db.execute(
                    "SELECT value FROM media_assets WHERE id=? AND user_id=?",
                    (old["asset_id"], user),
                ).fetchone()
                if asset_row:
                    asset = json.loads(asset_row["value"])
                    copy_path = Path(asset["path"])
                    media_root = local_root("media/imports")
                    try:
                        copy_stat = copy_path.stat()
                    except OSError:
                        copy_stat = None
                    if (asset.get("kind") == "reference_video"
                            and asset.get("source", {}).get("material_catalog_item_id") == item_id
                            and asset.get("source", {}).get("material_catalog_version") == row["version"]
                            and copy_path.resolve().is_relative_to(media_root)
                            and copy_stat is not None
                            and copy_path.is_file()
                            and copy_stat.st_size == asset.get("size")
                            and copy_stat.st_mtime_ns == asset.get("mtime_ns")):
                        return {"asset": asset}
            if old and old["status"] == "ready":
                referenced = any(
                    json.loads(asset_row["value"]).get("path") == old["target_path"]
                    for asset_row in db.execute(
                        "SELECT value FROM media_assets WHERE user_id=?", (user,),
                    ).fetchall()
                )
                if not referenced:
                    _queue_cleanup(db, "media_use", user, item_id, old["target_path"])
                    cleanup_stale = True
            if old and old["status"] == "processing":
                raise error(409, "material_use_in_progress", "视频正在加入剪辑素材，请稍后重试")
            source = Path(row["path"])
            target = local_root("media/imports") / str(uuid.uuid4()) / ("clip" + source.suffix.lower())
            if old:
                db.execute(
                    """UPDATE material_use_ops SET status='processing',token=?,target_path=?,
                       asset_id=NULL,updated_at=? WHERE user_id=? AND item_id=? AND version=?""",
                    (token, str(target), timestamp(), user, item_id, row["version"]),
                )
            else:
                db.execute(
                    """INSERT INTO material_use_ops
                       (user_id,item_id,version,status,token,target_path,asset_id,updated_at)
                       VALUES(?,?,?,'processing',?,?,NULL,?)""",
                    (user, item_id, row["version"], token, str(target), timestamp()),
                )
        reserved = True
        try:
            if cleanup_stale:
                cleanup_catalog_files(app, recover_in_progress=False)
            expected = catalog_root() / owner_directory(user) / item_id / (
                "clip" + Path(row["filename"]).suffix.lower())
            if source != expected or not source.resolve().is_relative_to(catalog_root()) or not source.is_file():
                raise error(404, "file_missing", "本地视频文件不存在，请重新上传")
            before = source.stat()
            if before.st_size != row["size"]:
                raise error(409, "asset_changed", "视频文件已变化，请重新上传")
            target.parent.mkdir(parents=True, exist_ok=False)
            config = load_config(app.state.store, user)

            def copy_and_validate():
                shutil.copyfile(source, target)
                after = source.stat()
                if (after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns
                        or target.stat().st_size != before.st_size):
                    raise MediaFailure("asset_changed", "视频文件在复制期间发生变化，请重新上传")
                return check_video(target, config["ffprobe"], config["ffmpeg"])

            try:
                info = await run_in_threadpool(copy_and_validate)
            except MediaFailure as exc:
                raise error(400, exc.code, exc.message) from None
            with app.state.store.transaction() as db:
                db.execute("BEGIN IMMEDIATE")
                current = item_row(item_id, user, db)
                if (current["version"] != body.expected_version or current["path"] != row["path"]
                        or current["size"] != row["size"]):
                    raise error(409, "version_conflict", "素材已更新，请刷新后重试")
                operation = db.execute(
                    "SELECT token,status FROM material_use_ops WHERE user_id=? AND item_id=? AND version=?",
                    (user, item_id, row["version"]),
                ).fetchone()
                if not operation or operation["token"] != token or operation["status"] != "processing":
                    raise error(409, "material_use_in_progress", "视频处理状态已变化，请重试")
                asset = register_managed_reference_video(
                    db, user, target, info, name=current["name"],
                    source={"kind": "material_catalog",
                            "material_catalog_item_id": item_id,
                            "material_catalog_version": current["version"],
                            "description": current["description"]},
                )
                db.execute(
                    """UPDATE material_use_ops SET status='ready',asset_id=?,updated_at=?
                       WHERE user_id=? AND item_id=? AND version=? AND token=?""",
                    (asset["id"], timestamp(), user, item_id, row["version"], token),
                )
            committed = True
            return {"asset": asset}
        except MediaFailure as exc:
            raise error(400, exc.code, exc.message) from None
        except OSError:
            raise error(400, "copy_failed", "无法复制视频到工作目录，请检查磁盘空间") from None
        finally:
            if reserved and not committed:
                with app.state.store.transaction() as db:
                    db.execute(
                        """DELETE FROM material_use_ops
                           WHERE user_id=? AND item_id=? AND version=? AND token=? AND status='processing'""",
                        (user, item_id, row["version"], token),
                    )
                    _queue_cleanup(db, "media_use", user, item_id, str(target))
                cleanup_catalog_files(app, recover_in_progress=False)

    @file_route(router, app, "/items/{item_id}/file")
    def item_file(item_id: str, auth=Depends(authenticated)):
        user = uid(auth)
        row = item_row(item_id, user)
        expected = catalog_root() / owner_directory(user) / item_id / ("clip" + Path(row["filename"]).suffix.lower())
        path = Path(row["path"])
        if path != expected or not path.resolve().is_relative_to(catalog_root()) or not path.is_file():
            raise error(404, "file_missing", "本地视频文件不存在，请重新上传")
        return FileResponse(path, media_type=({".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"} | VIDEO_MIME).get(path.suffix.lower(), "application/octet-stream"))

    return router
