"""Read-only, transactional-input parser for a creator workspace ledger."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import stat


LEDGER = Path("00_运营台账") / "内容总表.csv"
REQUIRED_COLUMNS = ("内容ID", "内容类型", "主标题", "目标平台", "状态", "项目路径")
REQUIRED_VALUES = ("内容ID", "内容类型", "项目路径")


class IndexerError(ValueError):
    def __init__(self, message: str, code: str = "invalid_csv", details=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or {}


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _linked(path: Path) -> bool:
    metadata = path.lstat()
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _path_status(root: Path, candidate: Path) -> str:
    """Inspect each component without resolving or traversing a reparse point."""
    try:
        candidate.relative_to(root)
    except ValueError:
        return "out_of_scope"
    current = Path(candidate.anchor)
    try:
        for part in candidate.parts[1:]:
            current = current / part
            if _linked(current):
                return "out_of_scope"
        return "ok" if candidate.is_dir() else "missing"
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "out_of_scope"


def _project_path(root: Path, raw: str) -> tuple[str, str]:
    text = raw.strip().replace("\\", "/")
    # A Windows drive path remains external when parsing fixtures on POSIX.
    if os.name != "nt" and PureWindowsPath(text).drive:
        return text.casefold(), "out_of_scope"
    path = Path(text)
    candidate = Path(os.path.abspath(root / path))
    try:
        normalized = candidate.relative_to(root).as_posix()
    except ValueError:
        normalized = candidate.as_posix()
    if os.name == "nt":
        normalized = normalized.casefold()
    return normalized, _path_status(root, candidate)


def parse_workspace(root_path: str | Path) -> dict:
    """Parse a complete snapshot or raise; never write or recursively scan files.

    contents/summary is the service interface. variants and top-level counts are
    also supplied for batch consumers. Stable IDs are workspace-scoped by the DB.
    """
    root = Path(os.path.abspath(root_path))
    if _path_status(root, root) != "ok":
        raise IndexerError("工作区不存在或包含目录联接", "invalid_workspace")
    source = root / LEDGER
    if _path_status(root, source.parent) != "ok":
        raise IndexerError("台账目录缺失或包含目录联接", "invalid_source")
    try:
        if _linked(source):
            raise IndexerError("台账文件不能是符号链接或重解析点", "invalid_source")
        snapshot = source.read_bytes()
    except OSError as exc:
        raise IndexerError("无法读取内容台账", "invalid_source") from exc
    try:
        decoded = snapshot.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise IndexerError("内容台账必须采用 UTF-8 编码") from exc
    if "\x00" in decoded:
        raise IndexerError("内容台账包含无效空字符")
    reader = csv.reader(io.StringIO(decoded, newline=""), strict=True)
    variants = {}
    contents = {}
    source_rows = duplicate_rows = 0
    warnings = []
    try:
        headers = next(reader, None)
        if not headers or len(set(headers)) != len(headers) or any(not h for h in headers):
            raise IndexerError("内容台账表头为空或重复")
        missing = [field for field in REQUIRED_COLUMNS if field not in headers]
        if missing:
            raise IndexerError("内容台账缺少必填列", details={"missing_columns": missing})
        while True:
            start_line = reader.line_num + 1
            try:
                values = next(reader)
            except StopIteration:
                break
            if not values:
                continue
            source_rows += 1
            if len(values) != len(headers):
                raise IndexerError("CSV 行列数与表头不一致", details={"line": start_line})
            raw = dict(zip(headers, values))
            for field in REQUIRED_VALUES:
                if not raw[field].strip():
                    raise IndexerError("必填字段为空", details={"line": start_line, "field": field})
            content_id = raw["内容ID"].strip()
            content_type = raw["内容类型"].strip()
            project_path, path_status = _project_path(root, raw["项目路径"])
            variant_key = _json([content_type, project_path])
            stable_key = _json([content_id, content_type, project_path])
            variant_id = hashlib.sha256(stable_key.encode("utf-8")).hexdigest()
            row_hash = hashlib.sha256(_json(raw).encode("utf-8")).hexdigest()
            if variant_id in variants:
                old = variants[variant_id]
                if old["raw_values"] != raw:
                    raise IndexerError("同一内容变体存在冲突行", "conflicting_rows", {
                        "line": start_line, "previous_line": old["source_row"],
                        "content_id": content_id,
                    })
                duplicate_rows += 1
                old["source_lines"].append(start_line)
                continue
            item = {
                "content_id": content_id, "variant_id": variant_id,
                "variant_key": variant_key, "content_type": content_type,
                "title": raw["主标题"].strip(), "source_status": raw["状态"].strip(),
                "platforms": list(dict.fromkeys(p.strip() for p in raw["目标平台"].split("|") if p.strip())),
                "project_path": project_path, "path_status": path_status,
                "source_row": start_line, "source_line": start_line,
                "source_lines": [start_line], "raw_values": raw, "row_hash": row_hash,
            }
            variants[variant_id] = item
            contents.setdefault(content_id, {"content_id": content_id, "variants": []})["variants"].append(item)
            if path_status != "ok":
                warnings.append({"code": "project_path_" + path_status, "line": start_line, "content_id": content_id})
    except csv.Error as exc:
        raise IndexerError("CSV 格式无效", details={"line": reader.line_num}) from exc
    summary = {"source_rows": source_rows, "content_count": len(contents),
               "variant_count": len(variants), "duplicate_rows": duplicate_rows, "warnings": warnings}
    return {"contents": list(contents.values()), "variants": list(variants.values()),
            "summary": summary, **summary, "source_file": LEDGER.as_posix(),
            "source_sha256": hashlib.sha256(snapshot).hexdigest()}
