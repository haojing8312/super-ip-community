"""Export selected, verified production outputs without preparing a platform publish."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import weakref
import zipfile

from fastapi.responses import FileResponse
from pydantic import ValidationError

from .creator import timestamp
from .production import Metadata, _current, _read, _stale, _workspace


CHUNK_BYTES = 1024 * 1024
FREE_MARGIN_BYTES = 64 * 1024 * 1024
_SPACE_LOCK = threading.Lock()
_SPACE_RESERVED: dict[int, int] = {}


class _Reservation:
    def __init__(self, filesystem, size):
        self.filesystem, self.size, self.released = filesystem, size, False

    def release(self):
        with _SPACE_LOCK:
            if self.released:
                return
            self.released = True
            remaining = _SPACE_RESERVED.get(self.filesystem, 0) - self.size
            if remaining > 0:
                _SPACE_RESERVED[self.filesystem] = remaining
            else:
                _SPACE_RESERVED.pop(self.filesystem, None)


def _reserve_space(root, required, error):
    # Conservative until response cleanup: physical bytes may already be in
    # disk_usage, but retaining the full reservation avoids concurrent overcommit.
    filesystem = root.stat().st_dev
    budget = required + CHUNK_BYTES
    with _SPACE_LOCK:
        free = shutil.disk_usage(root).free
        reserved = _SPACE_RESERVED.get(filesystem, 0)
        if free - reserved < budget + FREE_MARGIN_BYTES:
            raise error(409, "insufficient_disk", "磁盘可用空间不足，或其他发布包仍在导出，请完成下载后重试")
        _SPACE_RESERVED[filesystem] = reserved + budget
    return _Reservation(filesystem, budget)


def _job_directory(root, identifier, error):
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identifier):
        raise error(409, "invalid_output", "无法找到这份生成结果，请刷新后重试")
    directory = root.resolve() / identifier
    if directory.resolve() != directory:
        raise error(409, "invalid_output", "生成结果保存目录无法使用，请检查工作目录")
    return directory


def _controlled(raw, root, error):
    if not isinstance(raw, str) or not Path(raw).is_absolute():
        raise error(409, "invalid_output", "制作文件位置不可用")
    path = Path(raw)
    resolved = path.resolve()
    if resolved != path.absolute() or not resolved.is_relative_to(root) or not resolved.is_file():
        raise error(409, "invalid_output", "制作文件不在对应任务目录中或已不存在")
    return resolved


def _success(db, table, identifier, user, error):
    value = _read(db, table, identifier, user, error)
    state = db.execute(f"SELECT status FROM {table} WHERE id=? AND user_id=?", (identifier, user)).fetchone()
    if not state or state["status"] != "succeeded" or value.get("status") != "succeeded":
        raise error(409, "production_incomplete", "请先完成并选择剪辑成片和封面")
    return value


def _capture(app, user, project_id, error):
    with app.state.store.transaction() as db:
        creation = _current(db, user, project_id, error, require=True)
        workspace = _workspace(db, user, project_id)
        selected = workspace["selected"]
        if not selected.get("edit") or not selected.get("cover"):
            raise error(409, "production_incomplete", "请先完成并选择剪辑成片和封面")
        edit = _success(db, "production_jobs", selected["edit"], user, error)
        cover = _success(db, "production_jobs", selected["cover"], user, error)
        if (edit.get("kind") != "edit" or cover.get("kind") != "cover" or
                edit.get("project_id") != project_id or cover.get("project_id") != project_id or
                cover.get("source_job_id") != edit["id"] or
                _stale(db, user, edit, error) or _stale(db, user, cover, error)):
            raise error(409, "stale_input", "成片或封面已不对应当前制作版本")
        media_id = (edit.get("output") or {}).get("media_job_id")
        if not media_id:
            raise error(409, "production_incomplete", "当前成片尚未归档到我的作品")
        media = _success(db, "media_jobs", media_id, user, error)
        if media.get("creation_id") != creation["id"] or media.get("revision") != creation["revision"]:
            raise error(409, "stale_input", "归档成片不属于当前稿件版本")
        metadata = workspace["metadata"]
        if any(metadata.get(key) for key in ("title", "description", "tags", "cover_lines")) and (
                workspace.get("metadata_source") != {"creation_id": creation["id"], "revision": creation["revision"]}):
            raise error(409, "metadata_stale", "发布文案属于其他稿件版本，请先保存当前文案")
        try:
            metadata = Metadata.model_validate({**metadata, "title": metadata.get("title") or creation["title"]}).model_dump()
        except ValidationError:
            raise error(409, "metadata_invalid", "已保存的发布文案无效，请重新保存") from None
        # No filesystem paths or account fields go in this comparison record.
        stamp = {"project_id": project_id, "creation_id": creation["id"], "creation_version": creation["version"],
                 "revision": creation["revision"], "source_hash": creation["source_hash"],
                 "workspace_version": workspace["version"], "metadata_version": workspace["metadata_version"],
                 "selected": deepcopy(selected), "metadata": metadata,
                 "edit_sha256": (edit.get("output") or {}).get("sha256"),
                 "cover_sha256": (cover.get("output") or {}).get("sha256"), "media_job_id": media_id}
    for key in ("edit_sha256", "cover_sha256"):
        if not isinstance(stamp[key], str) or not re.fullmatch(r"[0-9a-fA-F]{64}", stamp[key]):
            raise error(409, "invalid_output", "无法确认生成文件是否完整，请重新生成")
    video_root = _job_directory(app.state.media.root, media_id, error)
    video_path = _controlled(media.get("output_path"), video_root, error)
    if video_path != video_root / "final.mp4":
        raise error(409, "invalid_output", "归档成片文件位置不一致")
    cover_root = _job_directory(app.state.production.root, cover["id"], error)
    cover_path = _controlled(cover.get("_output_path"), cover_root, error)
    if cover_path.stat().st_size > 10 * 1024 * 1024:
        raise error(409, "invalid_cover", "封面文件超过 10 MB")
    return {"stamp": stamp, "script": creation["body"], "metadata": metadata,
            "files": [("video.mp4", video_path, stamp["edit_sha256"], video_root),
                      ("cover.png", cover_path, stamp["cover_sha256"], cover_root)]}


def _stat(path):
    value = path.stat()
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns


def _write_media(archive, name, path, expected, root, error):
    _controlled(str(path), root, error)
    before = _stat(path)
    if before[2] <= 0:
        raise error(409, "invalid_output", "制作文件为空")
    total, digest = 0, hashlib.sha256()
    with path.open("rb") as source, archive.open(name, "w", force_zip64=True) as target:
        opened = os.fstat(source.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != before:
            raise error(409, "asset_changed", "制作文件在导出前发生变化")
        while block := source.read(CHUNK_BYTES):
            total += len(block)
            if total > before[2]:
                raise error(409, "asset_changed", "制作文件在导出期间发生变化")
            digest.update(block)
            target.write(block)
    if (total != before[2] or _stat(path) != before or digest.hexdigest() != expected.lower() or
            _controlled(str(path), root, error) != path):
        raise error(409, "asset_changed", "制作文件与已选中版本的校验记录不一致")
    return {"name": name, "size": total, "sha256": digest.hexdigest()}


def _cleanup(path, root):
    # Only our individual archive, never a source or a recursive directory delete.
    try:
        if path.parent == root and root.resolve() == root and path.name.startswith("delivery-"):
            path.unlink(missing_ok=True)
    except OSError:
        pass


class DeliveryResponse(FileResponse):
    def __init__(self, path, root, filename, reservation):
        self.delivery_path, self.delivery_root = path, root
        self._finish = weakref.finalize(self, _finish_delivery, path, root, reservation)
        super().__init__(path, media_type="application/zip", filename=filename,
                         headers={"Cache-Control": "no-store", "Accept-Ranges": "none"})

    async def __call__(self, scope, receive, send):
        # A new export is a new immutable file; do not resume ranges from a prior
        # temporary ZIP assembled for a different request.
        scope = {**scope, "headers": [(key, value) for key, value in scope.get("headers", [])
                                      if key.lower() not in {b"range", b"if-range"}]}
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._finish()


def _finish_delivery(path, root, reservation):
    try:
        _cleanup(path, root)
    finally:
        reservation.release()


def build_delivery(app, uid, project_id, error) -> FileResponse:
    part = target = None
    root = None
    reservation = None
    try:
        snapshot = _capture(app, uid, project_id, error)
        metadata = snapshot["metadata"]
        publish = (f"标题：{metadata['title']}\n\n正文：\n{metadata['description']}\n\n标签：\n"
                   + " ".join("#" + tag.lstrip("#") for tag in metadata["tags"]) + "\n")
        guide = ("超级 IP 工作台 · 发布交接说明\n\n"
                 "本包仅导出文件，没有上传或发布，也不包含账号或登录信息。\n"
                 "video.mp4：本次选定成片；cover.png：对应封面；publish.txt：标题、正文与标签；script.txt：口播稿。\n"
                 "manifest.json 保存版本与文件校验值，可用于确认交付是否完整。\n\n"
                 "抖音：可返回工作台选择已授权账号，核对内容并确认提交；如平台要求扫码或手机操作，请按平台提示完成。\n"
                 "小红书、视频号：当前 AiToEarn 接口要求插件路径。请打开 https://aitoearn.cn/ ，"
                 "按其网页提示使用官方插件，或进入平台创作者后台上传。\n"
                 "上传 video.mp4，选择 cover.png，复制 publish.txt 中的内容；按目标平台提示调整标题、正文与标签，预览后再发布。\n"
                 "发布前核对登录账号、原创/转载、可见范围和定时设置。平台提示成功后，核对作品链接和审核状态。\n"
                 "遇到超时，先在平台确认是否已收到作品，避免重复发布。在平台手工发布后，工作台不会自动将原任务标为发布成功。\n")
        texts = {"script.txt": snapshot["script"].encode("utf-8"), "publish.txt": publish.encode("utf-8"),
                 "发布说明.txt": guide.encode("utf-8")}
        root = (app.state.settings.data_dir / "delivery-tmp").resolve()
        root.mkdir(parents=True, exist_ok=True)
        required = sum(path.stat().st_size for _, path, _, _ in snapshot["files"]) + sum(map(len, texts.values()))
        reservation = _reserve_space(root, required, error)
        handle, filename = tempfile.mkstemp(prefix="delivery-", suffix=".part.zip", dir=root)
        os.close(handle)
        part = Path(filename)
        files = []
        with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            for name, path, digest, directory in snapshot["files"]:
                files.append(_write_media(archive, name, path, digest, directory, error))
            for name, data in texts.items():
                archive.writestr(name, data)
                files.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            stamp = snapshot["stamp"]
            manifest = {"schema": 1, "created_at": timestamp(), "project_id": project_id,
                        "creation_id": stamp["creation_id"], "revision": stamp["revision"],
                        "workspace_version": stamp["workspace_version"], "metadata_version": stamp["metadata_version"],
                        "production_jobs": {kind: stamp["selected"][kind] for kind in ("edit", "cover")},
                        "files": files, "published": False}
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        if _capture(app, uid, project_id, error)["stamp"] != snapshot["stamp"]:
            raise error(409, "input_changed", "制作选用或发布文案在导出期间变化，请重新导出")
        target = part.with_name(part.name.replace(".part.zip", ".zip"))
        part.replace(target)
        title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", metadata["title"]).strip(" .")[:80] or "作品"
        return DeliveryResponse(target, root, f"{title}-v{snapshot['stamp']['revision']}-发布包.zip", reservation)
    except BaseException as exc:
        if root is not None:
            for path in (part, target):
                if path is not None:
                    _cleanup(path, root)
        if reservation is not None:
            reservation.release()
        if isinstance(exc, OSError):
            raise error(409, "delivery_unavailable", "发布包生成失败，请检查制作文件和本机存储空间") from None
        raise
