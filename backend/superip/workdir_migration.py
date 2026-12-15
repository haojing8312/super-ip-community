"""Bounded, durable migration evidence available before the service starts."""
from contextvars import ContextVar
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3

REPORT = ".workdir-migration-result.json"
phase = ContextVar("workdir_migration_phase", default="checking_location")
PHASES = {"checking_location": "检查保存位置", "checking_source": "检查原资料",
          "copying_files": "复制资料", "checking_assets": "检查声音和形象",
          "checking_workbuddy": "检查 AI 工具连接", "checking_copy": "校验资料副本",
          "activating": "启用新位置"}
CODES = {"file_in_use", "permission_denied", "disk_full", "source_busy", "missing_media", "file_missing", "unsupported_link",
         "workbuddy_record_invalid", "target_conflict", "database_invalid", "source_changed",
         "copy_verification_failed", "location_unavailable", "migration_io_failed"}


def selection_key(source, pending):
    return hashlib.sha256(json.dumps([str(source), str(pending)], ensure_ascii=False).encode()).hexdigest()


def _default_root():
    from .tenant_binding import environment_identity, profile_root
    binding = environment_identity()
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/share"))) / "SuperIPWorkbench"
    return profile_root(base, binding["control_origin"], binding["tenant_id"], read_only=True)


def read_report(root):
    from .diagnostics.safe_io import read_json
    default = _default_root()
    reports = []
    for directory, path in ((Path(root), Path(root) / REPORT),
                            (default.parent, default.parent / f".{default.name}.migration-result.json")):
        value, _ = read_json(directory, path, 16384)
        if not (isinstance(value, dict) and value.get("schema") == 1
                and value.get("source_identity") == selection_key(root, None)
                and isinstance(value.get("code"), str) and value["code"] in CODES
                and isinstance(value.get("stage"), str) and value["stage"] in PHASES
                and isinstance(value.get("id"), str) and re.fullmatch(r"[a-f0-9]{32}", value["id"])
                and all(isinstance(value.get(key), str) and len(value[key]) <= 600
                        for key in ("at", "reason", "action", "selection", "status"))):
            continue
        try:
            if datetime.fromisoformat(value["at"]).tzinfo is None:
                continue
        except ValueError:
            continue
        value["stage_label"] = PHASES[value["stage"]]
        if not isinstance(value.get("file_name"), str):
            value.pop("file_name", None)
        reports.append(value)
    return max(reports, key=lambda item: item["at"]) if reports else None


def failure_for(root, pending):
    value = read_report(root)
    if not value or value.get("status") != "failed" or value.get("selection") != selection_key(root, pending):
        return None
    return {key: value[key] for key in ("id", "at", "code", "stage", "stage_label", "reason", "action", "file_name") if key in value}


def _reason(exc):
    chain, current = [], exc
    while current is not None and all(current is not item for item in chain):
        chain.append(current)
        current = current.__cause__ or current.__context__
    text = " ".join(str(item) for item in chain)
    if re.search(r"工作台.*(?:仍在运行|仍在使用)", text):
        return "source_busy", "工作台或其他程序仍在使用原资料。", "关闭其他工作台窗口并等待任务结束后重试。", chain
    for item in chain:
        if getattr(item, "winerror", None) in (32, 33):
            return "file_in_use", "迁移文件仍被其他程序占用。", "关闭占用文件的程序后重试。", chain
        if isinstance(item, PermissionError):
            return "permission_denied", "没有权限读取原资料或写入新位置。", "检查两个位置的访问权限，或选择有写入权限的位置。", chain
        if getattr(item, "errno", None) == errno.ENOSPC or getattr(item, "winerror", None) == 112:
            return "disk_full", "迁移所需的磁盘空间不足。", "为新位置预留足够空间后重试。", chain
        if isinstance(item, FileNotFoundError):
            return "file_missing", "迁移需要的文件或目录不存在，可能已被移动或删除。", "检查并恢复缺失的文件或目录后重试。", chain
        if isinstance(item, sqlite3.DatabaseError):
            if getattr(item, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return "file_in_use", "资料库仍被其他程序占用。", "关闭使用该资料库的程序后重试。", chain
            return "database_invalid", "资料库无法读取或未通过完整性检查。", "请保留原目录并导出故障资料，联系支持人员处理。", chain
    rules = [
        ("仍在运行|仍在使用|迁移已取消.*占用", "source_busy", "工作台或其他程序仍在使用原资料。", "关闭其他工作台窗口并等待任务结束后重试。"),
        ("外部素材.*丢失|外部素材为空", "missing_media", "已保存的声音或形象引用了丢失或空的原始文件。", "恢复原始文件，或在素材中重新选择有效文件后重试。"),
        ("包含链接|不能是链接|不支持的文件", "unsupported_link", "资料中存在无法安全迁移的目录链接或特殊文件。", "请导出故障资料并联系支持人员核查对应文件。"),
        ("WorkBuddy", "workbuddy_record_invalid", "AI 工具连接或备份记录未通过检查。", "请导出故障资料，联系支持人员检查 AI 工具连接。"),
        ("目标.*已有资料|目标.*已存在|迁移副本", "target_conflict", "新位置已有资料，或上次留下的副本与原资料不一致。", "选择另一个空的保存位置；保留现有目录，避免覆盖资料。"),
        ("SQLite|资料库|无 rowid|外键", "database_invalid", "原资料库或复制后的资料库未通过完整性检查。", "请保留原目录并导出故障资料，联系支持人员处理。"),
        ("发生变化", "source_changed", "迁移期间原资料或素材发生了变化。", "停止使用这些资料的程序后重试。"),
        ("校验失败|复制检查|校验未通过", "copy_verification_failed", "复制后的文件与原文件不一致，未启用新位置。", "检查磁盘状态后重试，持续失败时请导出故障资料。"),
        ("软件安装目录", "location_unavailable", "所选资料位置位于软件安装目录内。", "请选择磁盘根目录或其他独立文件夹，保留现有安装目录。"),
        ("不可写|不可访问|不存在|网络共享|绝对路径|不能包含", "location_unavailable", "所选保存位置不可用或不符合迁移要求。", "检查磁盘连接和保存位置，重新选择本机可写目录。"),
    ]
    for pattern, code, reason, action in rules:
        if re.search(pattern, text):
            return code, reason, action, chain
    return "migration_io_failed", "迁移文件时发生读写或校验错误。", "检查磁盘和文件访问情况；持续失败时请凭诊断编号联系支持人员。", chain


def write_report(root, value, name=REPORT):
    root = Path(root)
    target = root / name
    from .diagnostics.safe_io import safe_path
    if not safe_path(root, target):
        raise ValueError("Unsafe migration diagnostic path")
    temporary = root / (name + "." + secrets.token_hex(8) + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def record_failure(root, pending, exc, default):
    code, reason, action, chain = _reason(exc)
    stage = phase.get()
    value = {"schema": 1, "id": secrets.token_hex(16), "at": datetime.now(timezone.utc).isoformat(),
             "status": "failed", "selection": selection_key(root, pending), "code": code,
             "source_identity": selection_key(root, None),
             "stage": stage, "stage_label": PHASES[stage], "reason": reason, "action": action,
             "error_type": type(chain[-1]).__name__}
    for attribute, field in (("errno", "os_errno"), ("winerror", "windows_error"), ("sqlite_errorcode", "sqlite_errorcode")):
        for item in chain:
            number = getattr(item, attribute, None)
            if type(number) is int:
                value[field] = number
                break
    for item in chain:
        if isinstance(item, OSError) and item.filename:
            value["file_name"] = Path(item.filename).name[:160].replace("\n", " ").replace("\r", " ")
            break
    if "file_name" not in value and code in {"missing_media", "unsupported_link", "copy_verification_failed"}:
        for item in chain:
            match = re.search(r"[：:]\s*([A-Za-z]:[\\/][^\r\n]+)$", str(item))
            if match:
                value["file_name"] = Path(match[1]).name[:160]
                break
    # The returned evidence remains useful even if the source disk becomes unwritable.
    saved = False
    for directory, name in ((Path(root), REPORT), (default.parent, f".{default.name}.migration-result.json")):
        try:
            write_report(directory, value, name)
            saved = True
        except (OSError, ValueError):
            pass
    if not saved:
        value["record_write_failed"] = True
    return value


def notice(failure):
    file_name = "\n相关文件：" + failure["file_name"] if failure.get("file_name") else ""
    return ("工作目录更换未完成，已继续使用原目录，原有资料仍保留。\n"
            + failure["stage_label"] + "时：" + failure["reason"] + file_name + "\n"
            + failure["action"] + "\n诊断编号：" + failure["id"]
            + ("\n诊断记录未能写入磁盘，请复制此提示后联系支持人员。" if failure.get("record_write_failed") else ""))


def diagnostic_report(root):
    value = read_report(root)
    if value is None:
        return None
    # Filenames and all other private values stay out of the machine diagnostic bundle.
    result = {k: value[k] for k in ("schema", "id", "at", "code", "stage")}
    result["status"] = "failed"
    allowed = {"OSError", "PermissionError", "FileNotFoundError", "FileExistsError", "WorkdirError",
               "DatabaseError", "OperationalError", "IntegrityError", "ValueError"}
    error_type = value.get("error_type")
    result["error_type"] = error_type if isinstance(error_type, str) and error_type in allowed else "Exception"
    for key in ("os_errno", "windows_error", "sqlite_errorcode"):
        if type(value.get(key)) is int:
            result[key] = value[key]
    return result
