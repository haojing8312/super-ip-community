"""Local work directory selection and restart-time, copy-first migration.

The location pointer deliberately lives beside the original LOCALAPPDATA data
directory.  It remains reachable after the data directory itself moves.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import quote


MANAGED_DIR_NAME = "SuperIPWorkbench"
# Keep the legacy default/pointer names stable. Only newly selected locations
# use the data-specific name, separate from the installed program directory.
NEW_DATA_DIR_NAME = "SuperIPCommunityData"
_MARKER_NAME = ".superip-workdir.json"
_WELCOME_MARKER_NAME = ".work-directory-welcome-v1"
_JSON_STRING = re.compile(r'"(?:\\.|[^"\\])*"')
_VOLATILE_ROOT_FILES = {"service.json", "service.lock", "desktop-lifecycle.lock", _MARKER_NAME,
                        ".workdir-migration-result.json"}


class WorkdirError(RuntimeError):
    """A selection or migration cannot be completed without risking data."""


def _default_data_dir() -> Path:
    from .config import Settings

    return Settings.default_data_dir()


def _load_environment() -> None:
    from .config import load_configuration_environment

    load_configuration_environment()


def _pointer_path(default: Path) -> Path:
    name = default.name if default.name.startswith(("SuperIPWorkbench-", "superip-tenant-")) else MANAGED_DIR_NAME
    return default.parent / f"{name}.location.json"


def _fs(path: str | Path, *, recursive: bool = False) -> Path:
    """Use extended Windows paths only at the filesystem boundary.

    Directory creation can hit MAX_PATH before file paths reach 260 units.
    Recursive APIs need the prefix at the root so every descendant inherits it.
    Logical paths in pointers, database values and ownership checks stay normal.
    """
    path = Path(path)
    raw = str(path)
    if os.name != "nt" or raw.startswith("\\\\?\\"):
        return path
    if not recursive and len(raw.encode("utf-16-le")) // 2 < 248:
        return path
    raw = os.path.abspath(raw)
    return Path("\\\\?\\UNC\\" + raw[2:] if raw.startswith("\\\\") else "\\\\?\\" + raw)


def _logical(path: str | Path) -> Path:
    raw = str(path)
    if os.name == "nt":
        if raw.startswith("\\\\?\\UNC\\"):
            raw = "\\\\" + raw[8:]
        elif raw.startswith("\\\\?\\"):
            raw = raw[4:]
    return Path(raw)


def _canonical(path: str | Path) -> Path:
    return _logical(_fs(Path(path).expanduser()).resolve())


def _readonly_uri(path: Path) -> str:
    path = _fs(path)
    # as_uri() treats the extended prefix as a URI authority. Encode the native
    # filename instead, including its '?', and keep SQLite's read-only contract.
    uri = ("file:" + quote(str(path), safe="/\\:")
           if os.name == "nt" and str(path).startswith("\\\\?\\") else path.as_uri())
    return uri + "?mode=ro"


def _pending_target(pointer: dict) -> Path | None:
    """v1 freezes the legacy name; v2 explicitly freezes a new data target.

    Older clients reject v2 instead of silently migrating into the v1 target.
    Completed/cancelled moves return to v1 since active paths are explicit.
    This parser is also used by installation recovery before a root is online.
    """
    version = pointer.get("version")
    if type(version) is not int or version not in (1, 2):
        raise ValueError("unsupported location pointer")
    pending = pointer.get("pending_directory")
    if pending is None:
        if version == 2 or pointer.get("pending_data_dir") is not None:
            raise ValueError("pending target without directory")
        return None
    if not isinstance(pending, str) or not Path(pending).is_absolute() or ".." in Path(pending).parts:
        raise ValueError("invalid pending directory")
    if version == 1:
        if pointer.get("pending_data_dir") is not None:
            raise ValueError("explicit pending target requires version 2")
        return Path(pending) / MANAGED_DIR_NAME
    target = pointer.get("pending_data_dir")
    if (not isinstance(target, str) or not Path(target).is_absolute()
            or Path(target) != Path(pending) / NEW_DATA_DIR_NAME):
        raise ValueError("invalid pending data target")
    return Path(target)


def _clear_pending(pointer: dict) -> None:
    pointer["version"] = 1
    pointer["pending_directory"] = None
    pointer.pop("pending_data_dir", None)


def _migration_selection(pointer: dict) -> str | None:
    # Preserve v1 diagnostic identities; v2 identifies the actual target so
    # a new move to the same parent does not inherit an unrelated v1 failure.
    return pointer.get("pending_data_dir") or pointer["pending_directory"]


def _validate_data_target_outside_installation(target: Path) -> None:
    for directory in (target, *target.parents):
        # An executable installed directly at a drive root does not own the
        # whole drive; an independent data subdirectory remains a valid choice.
        if directory == Path(directory.anchor):
            continue
        if _fs(directory / "SuperIPWorkbench.exe").is_file():
            raise WorkdirError("工作资料不能保存在软件安装目录内。请选择磁盘根目录或其他独立文件夹。")


def isolated_data_dir_override(default: Path | None = None, *, environment=None) -> Path | None:
    """Only a different data root is an isolation override.

    The 0.10.5 update helper passed the ordinary LOCALAPPDATA root as an
    explicit override when relaunching a newer desktop client. Treating that
    redundant value as isolation disabled settings and skipped pending moves.
    """
    raw = (environment if environment is not None else os.environ).get("SUPERIP_DATA_DIR")
    if not raw:
        return None
    from .tenant_binding import environment_identity, profile_root
    binding = environment_identity()
    selected = profile_root(_canonical(raw), binding["control_origin"], binding["tenant_id"])
    return None if selected == _canonical(default or _default_data_dir()) else selected


def _read_pointer(default: Path) -> dict:
    path = _pointer_path(default)
    if not _fs(path).exists():
        return {"version": 1, "active_data_dir": str(default), "pending_directory": None}
    try:
        value = json.loads(_fs(path).read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("unsupported location pointer")
        pending_target = _pending_target(value)
        active = value.get("active_data_dir")
        pending = value.get("pending_directory")
        marker_id = value.get("active_marker_id")
        if not isinstance(active, str) or not Path(active).is_absolute():
            raise ValueError("invalid active directory")
        if pending is not None and (not isinstance(pending, str) or not Path(pending).is_absolute()):
            raise ValueError("invalid pending directory")
        active_path = _canonical(active)
        if not _fs(active_path).is_dir():
            raise ValueError("active directory is unavailable")
        if active_path != default:
            if not isinstance(marker_id, str) or not marker_id:
                raise ValueError("active directory identity is missing")
            _validate_active_root(active_path, marker_id)
        result = {"version": value["version"], "active_data_dir": str(active_path),
                "pending_directory": str(_canonical(pending)) if pending else None,
                "active_marker_id": marker_id}
        if value["version"] == 2:
            result["pending_data_dir"] = str(_canonical(pending) / pending_target.name)
        return result
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise WorkdirError(f"工作目录配置不可用：{exc}。请恢复原目录或配置文件，避免启动空白资料库。") from exc


def _write_pointer(default: Path, value: dict) -> None:
    pointer = _pointer_path(default)
    _fs(pointer.parent).mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=_fs(pointer.parent),
                                         prefix=f".{pointer.name}.", suffix=".tmp", delete=False) as stream:
            temp_path = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(_fs(temp_path), _fs(pointer))
    finally:
        if temp_path is not None:
            _fs(temp_path).unlink(missing_ok=True)


@contextmanager
def _pointer_lock(default: Path):
    """Prevent two starts, or a setting change during a migration."""
    lock_path = _pointer_path(default).with_suffix(".lock")
    _fs(lock_path.parent).mkdir(parents=True, exist_ok=True)
    with _fs(lock_path).open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise WorkdirError("另一个工作目录操作正在进行，请稍后重试。") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def active_data_dir(default: Path | None = None) -> Path:
    """Resolve the active user data root; never activate a pending selection."""
    default = _canonical(default or _default_data_dir())
    return _canonical(_read_pointer(default)["active_data_dir"])


def get_workdir_status(legacy_root: Path | None = None) -> dict:
    """Return UI-ready status. An explicit data-dir override is isolated."""
    _load_environment()
    default = _canonical(legacy_root or _default_data_dir())
    override = isolated_data_dir_override(default)
    if override:
        return {"data_dir": str(override), "selected_directory": str(override.parent),
                "pending_directory": None, "pending_data_dir": None,
                "requires_restart": False, "env_override": True,
                "change_allowed": False, "restriction_reason": "environment_override",
                "welcome_needed": False}
    pointer = _read_pointer(default)
    active = Path(pointer["active_data_dir"])
    pending = pointer["pending_directory"]
    from .workdir_migration import failure_for
    failure = failure_for(active, _migration_selection(pointer)) if pending else None
    if failure:
        # This is a member-facing machine setting. A file from another local
        # account must not reveal its name through this shared response.
        failure.pop("file_name", None)
    return {"data_dir": str(active), "selected_directory": str(active.parent),
            "pending_directory": pending,
            "pending_data_dir": str(_pending_target(pointer)) if pending else None,
            "requires_restart": pending is not None, "env_override": False,
            "change_allowed": True, "restriction_reason": None,
            "migration_failure": failure,
            "welcome_needed": not _fs(active / _WELCOME_MARKER_NAME).exists()
            and not _fs(_pointer_path(default)).exists()}


def acknowledge_workdir_welcome(legacy_root: Path | None = None) -> dict:
    """Persist a completed first-login decision with the movable user data."""
    _load_environment()
    default = _canonical(legacy_root or _default_data_dir())
    if isolated_data_dir_override(default):
        raise WorkdirError("隔离运行期间不能确认用户工作目录提示。")
    with _pointer_lock(default):
        active = Path(_read_pointer(default)["active_data_dir"])
        marker = active / _WELCOME_MARKER_NAME
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=_fs(active),
                                             prefix=f".{_WELCOME_MARKER_NAME}.",
                                             suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write("seen\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(_fs(temporary), _fs(marker))
        except OSError as exc:
            raise WorkdirError(f"无法保存工作目录提示状态：{exc}") from exc
        finally:
            if temporary is not None:
                _fs(temporary).unlink(missing_ok=True)
    return get_workdir_status(default)


def _validate_selection(selected_directory: str | Path, active: Path,
                        *, allow_existing_target: bool = False,
                        target_name: str | None = None) -> tuple[Path, Path]:
    candidate = Path(selected_directory).expanduser()
    if not candidate.is_absolute():
        raise WorkdirError("请选择绝对路径作为工作目录。")
    if _is_remote_directory(candidate):
        raise WorkdirError("工作目录须位于本机磁盘，请勿选择网络共享或映射网络盘。")
    parent = _canonical(candidate)
    if os.name=="nt" and parent.drive.upper()!="E:":
        raise WorkdirError("社区版资料请选择 E 盘目录。")
    if _is_remote_directory(parent):
        raise WorkdirError("工作目录须位于本机磁盘，请勿选择网络共享或映射网络盘。")
    if not _fs(parent).is_dir():
        raise WorkdirError("所选工作目录不存在或不可访问。")
    # Saving the current parent is a no-op, including old default/moved roots.
    target = (parent / target_name if target_name is not None else
              active if parent == active.parent else parent / NEW_DATA_DIR_NAME)
    if target != active:
        _validate_data_target_outside_installation(target)
    if target != active and (target.is_relative_to(active) or active.is_relative_to(target)):
        raise WorkdirError("新工作目录不能包含当前资料目录，也不能位于其中。")
    if target != active and _fs(target).exists() and not allow_existing_target:
        raise WorkdirError(f"目标资料目录已存在：{target}。请选择其他目录以避免覆盖资料。")
    if target != active:
        try:
            with tempfile.NamedTemporaryFile(dir=_fs(parent), prefix=".superip-write-test-", delete=True):
                pass
        except OSError as exc:
            raise WorkdirError(f"所选工作目录不可写：{exc}") from exc
    return parent, target


def _is_remote_directory(path: Path) -> bool:
    if os.name != "nt":
        return False
    raw = str(path)
    if raw.startswith(("\\\\", "//")):
        return True
    import ctypes

    drive = path.anchor
    if not drive:
        return True
    # DRIVE_FIXED=3 and DRIVE_REMOVABLE=2 are the supported local choices.
    return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive)) not in {2, 3}


def stage_workdir_change(selected_directory: str | Path, legacy_root: Path | None = None) -> dict:
    """Save a selection for next startup; leave all active services on old data."""
    _load_environment()
    if isolated_data_dir_override(legacy_root):
        raise WorkdirError("显式 SUPERIP_DATA_DIR 隔离运行期间不能修改本机工作目录。")
    default = _canonical(legacy_root or _default_data_dir())
    with _pointer_lock(default):
        pointer = _read_pointer(default)
        active = Path(pointer["active_data_dir"])
        pending_target = _pending_target(pointer)
        same_pending = (pending_target is not None
                        and _canonical(selected_directory) == pending_target.parent)
        parent, target = _validate_selection(
            selected_directory, active,
            target_name=pending_target.name if same_pending else None,
            allow_existing_target=same_pending)
        if target == active:
            _clear_pending(pointer)
        elif not same_pending:
            pointer["version"] = 2
            pointer["pending_directory"] = str(parent)
            pointer["pending_data_dir"] = str(target)
        _write_pointer(default, pointer)
    return get_workdir_status(default)


def _service_lock_held(source: Path) -> bool:
    return _byte_lock_held(source / "service.lock")


def _byte_lock_held(path: Path) -> bool:
    if not _fs(path).exists():
        return False
    try:
        with _fs(path).open("r+b") as handle:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        return True
    return False


def _window_locks_held(source: Path) -> bool:
    # A closing window marks its byte 1 as C, but still owns byte 0 until its
    # profile has shut down. Never ignore it during migration.
    for lock in _fs(source / "windows").glob("*.lock"):
        if _byte_lock_held(lock):
            return True
    return False


def _update_in_progress(source: Path, *, ignore_install_lock: bool = False) -> bool:
    updates = source / "updates"
    if not ignore_install_lock and _byte_lock_held(updates / "install.lock"):
        return True
    state_path = updates / "state.json"
    if _fs(state_path).exists():
        try:
            if json.loads(_fs(state_path).read_text(encoding="utf-8")).get("scheduled") is True:
                return True
        except (OSError, ValueError, AttributeError):
            return True
    request = updates / "install.json"
    if _fs(request).exists():
        try:
            from .update_state import read_result
            status = read_result(_fs(updates, recursive=True)).get("status")
        except (OSError, ValueError, AttributeError):
            return True
        if status not in {"succeeded", "failed", "cancelled"}:
            return True
    return False


def _runtime_busy(source: Path) -> bool:
    if not _fs(source).exists():
        return False
    from .runtime import service_mutex_active

    if service_mutex_active(source) or _service_lock_held(source) or _window_locks_held(source):
        return True
    return _update_in_progress(source)


@contextmanager
def _hold_byte_lock(path: Path):
    _fs(path.parent).mkdir(parents=True, exist_ok=True)
    with _fs(path).open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise WorkdirError(f"工作台或更新程序仍在使用目录，迁移已取消：{path}") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def _migration_source_guards(source: Path):
    """Keep old service/window/updater entrypoints out throughout the copy."""
    if not _fs(source).is_dir():
        raise WorkdirError("原资料目录不可访问，迁移已取消。")
    with _hold_byte_lock(source / "service.lock"):
        with _hold_byte_lock(source / "desktop-lifecycle.lock"):
            with _hold_byte_lock(source / "updates" / "install.lock"):
                from .runtime import service_mutex_active
                if (service_mutex_active(source) or _window_locks_held(source)
                        or _update_in_progress(source, ignore_install_lock=True)):
                    raise WorkdirError("工作台服务、窗口或更新仍在运行。请完全退出后重试迁移。")
                yield


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with _fs(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _is_sqlite(path: Path) -> bool:
    with _fs(path).open("rb") as stream:
        return stream.read(16) == b"SQLite format 3\0"


def _is_workbuddy_path_record(relative: Path) -> bool:
    parts = relative.parts
    return (parts == ("workbuddy-setup", "latest.json")
            or (len(parts) >= 4 and parts[0:2] == ("workbuddy-setup", "backups")
                and parts[-1] == "journal.json"))


def _remap_workbuddy_record(path: Path, old_root: Path, new_root: Path) -> None:
    try:
        original = _fs(path).read_text(encoding="utf-8-sig")
        json.loads(original)
    except (OSError, UnicodeError, ValueError) as exc:
        raise WorkdirError(f"WorkBuddy 接入记录不可读取：{path}") from exc
    changed = _remap_text(original, old_root, new_root)
    if _remap_text(changed, old_root, new_root) != changed:
        raise WorkdirError(f"WorkBuddy 接入记录仍指向旧目录：{path}")
    json.loads(changed)
    if changed != original:
        _fs(path).write_text(changed, encoding="utf-8")


def _workbuddy_staged_path(path: Path, stage: Path, target: Path) -> Path:
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("invalid WorkBuddy record path")
    return stage / path.relative_to(target) if path.is_relative_to(target) else path


def _workbuddy_skill_path(journal: dict, operation: dict, stage: Path, target: Path) -> Path:
    profile = Path(journal["profile_path"])
    name = operation["name"]
    if not isinstance(name, str) or not name or name in {".", ".."} or any(c in name for c in "/\\:"):
        raise ValueError("invalid WorkBuddy skill name")
    profile = _workbuddy_staged_path(profile, stage, target)
    return profile / "skills" / name


def _validate_workbuddy_records(stage: Path, target: Path) -> None:
    setup = stage / "workbuddy-setup"
    latest = setup / "latest.json"
    if not _fs(latest).exists():
        return
    try:
        record = json.loads(_fs(latest).read_text(encoding="utf-8"))
        journal_path = Path(record["journal"])
        if not journal_path.is_relative_to(target):
            raise ValueError("latest journal points outside the new work directory")
        staged_journal = _workbuddy_staged_path(journal_path, stage, target)
        journal = json.loads(_fs(staged_journal).read_text(encoding="utf-8"))
        if not isinstance(journal, dict) or not isinstance(journal.get("operations", []), list):
            raise ValueError("invalid WorkBuddy operations")
        for operation in journal.get("operations", []):
            if not isinstance(operation, dict):
                raise ValueError("invalid WorkBuddy operation")
            if (operation.get("kind") != "skill" or operation.get("before") is None
                    or operation.get("restored") is True):
                continue
            backup = Path(operation["backup"])
            candidate = _workbuddy_staged_path(backup, stage, target)
            if not backup.is_relative_to(target):
                current = _workbuddy_skill_path(journal, operation, stage, target)
                # Since cross-drive-safe setup, backups live on WorkBuddy's
                # volume beside its skills, not in the workbench data root.
                # Keep that reference unchanged and check only this exact run.
                expected = current.parent / (".superip-setup-" + journal_path.parent.name) / ("backup-" + operation["name"])
                if _canonical(candidate) != expected or _fs(candidate).is_symlink():
                    raise ValueError("WorkBuddy backup does not belong to the recorded profile/run")
            if _fs(candidate).is_dir():
                if _is_unsafe_link(candidate):
                    raise ValueError("WorkBuddy backup is a directory link")
                continue
            # Setup can move a backup back into place before persisting the
            # restored flag. Match restore()'s already-restored check, without
            # rewriting historical operations or inventing a replacement copy.
            if re.fullmatch(r"[a-f0-9]{64}", str(operation["before"])):
                current = _workbuddy_skill_path(journal, operation, stage, target)
                # This fallback reads live skill contents. A user-created
                # redirect must not be followed to stand in for a lost backup.
                if _canonical(current) != current:
                    raise ValueError("WorkBuddy skill path has been redirected")
                from .workbuddy_setup import tree_hash
                if tree_hash(_fs(current, recursive=True)) == operation["before"]:
                    continue
            raise ValueError("required WorkBuddy backup is missing: " + str(candidate))
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        logging.getLogger(__name__).warning("WorkBuddy migration record validation failed: %s", exc)
        raise WorkdirError("WorkBuddy 接入备份未通过检查，工作目录尚未更换。原资料仍保留在原目录。") from exc


def _check_integrity(db: sqlite3.Connection, path: Path) -> None:
    result = [row[0] for row in db.execute("PRAGMA integrity_check")]
    if result != ["ok"]:
        raise WorkdirError(f"SQLite 完整性检查失败：{path}：{result[:3]}")


def _read_marker(root: Path) -> dict:
    try:
        marker = json.loads(_fs(root / _MARKER_NAME).read_text(encoding="utf-8"))
        if not isinstance(marker, dict) or marker.get("version") != 1:
            raise ValueError("invalid work-directory marker")
        return marker
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"work-directory marker unavailable: {exc}") from exc


def _validate_active_root(root: Path, marker_id: str) -> None:
    """A missing/replaced moved directory must never become a fresh Store."""
    marker = _read_marker(root)
    if marker.get("migration_id") != marker_id or marker.get("target_data_dir") != str(root):
        raise ValueError("work-directory identity mismatch")
    database = root / "workbench.sqlite3"
    if not _fs(database).is_file() or not _is_sqlite(database):
        raise ValueError("application database is missing")
    try:
        with closing(sqlite3.connect(_readonly_uri(database), uri=True)) as db:
            names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "superip_workdir_identity" not in names:
                raise ValueError("application database schema is incomplete")
            identity = db.execute("SELECT id FROM superip_workdir_identity LIMIT 1").fetchone()
            if identity != (marker_id,):
                raise ValueError("application database identity mismatch")
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"application database unavailable: {exc}") from exc


def _backup_sqlite(source: Path, target: Path) -> None:
    with closing(sqlite3.connect(_readonly_uri(source), uri=True)) as old:
        _check_integrity(old, source)
        with closing(sqlite3.connect(_fs(target))) as new:
            old.backup(new)
            _check_integrity(new, target)


def _remap_path(value: str, old_root: Path, new_root: Path) -> str:
    """Change only an absolute path equal to or below this application's root."""
    old = str(old_root).replace("\\", "/").rstrip("/")
    item = value.replace("\\", "/")
    compare_old = old.casefold() if os.name == "nt" else old
    compare_item = item.casefold() if os.name == "nt" else item
    if compare_item != compare_old and not compare_item.startswith(compare_old + "/"):
        return value
    suffix = item[len(old):]
    new = str(new_root).replace("\\", "/") if "/" in value and "\\" not in value else str(new_root)
    return new + suffix.replace("/", "\\" if "\\" in value else "/")


def _remap_text(value: str, old_root: Path, new_root: Path) -> str:
    direct = _remap_path(value, old_root, new_root)
    if direct != value:
        return direct
    if not value.lstrip().startswith(("{", "[", '"')):
        return value
    try:
        json.loads(value)
    except (ValueError, TypeError):
        return value

    def replace(match: re.Match[str]) -> str:
        token = match.group(0)
        try:
            decoded = json.loads(token)
        except ValueError:
            return token
        changed = _remap_path(decoded, old_root, new_root)
        if changed == decoded:
            return token
        return json.dumps(changed, ensure_ascii="\\u" in token)

    return _JSON_STRING.sub(replace, value)


def _identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _table_rows(db: sqlite3.Connection, table: str, columns: list[str]):
    """Read bounded batches while updates run on the same connection."""
    projection = ", ".join(_identifier(name) for name in columns)
    last_rowid: int | None = None
    while True:
        where = "" if last_rowid is None else "WHERE rowid > ?"
        args = () if last_rowid is None else (last_rowid,)
        rows = db.execute(
            f"SELECT rowid, {projection} FROM {_identifier(table)} {where} ORDER BY rowid LIMIT 256", args
        ).fetchall()
        if not rows:
            break
        for row in rows:
            yield row
        last_rowid = rows[-1][0]


def _import_external_media_assets(db: sqlite3.Connection, old_root: Path,
                                  stage_root: Path, new_root: Path, marker_id: str) -> None:
    """Bring registered voice/avatar/reference files under the selected root."""
    rows = db.execute("SELECT rowid, value FROM media_assets").fetchall()
    for rowid, raw in rows:
        try:
            asset = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise WorkdirError(f"已有声音或形象记录不可读取（行 {rowid}）。") from exc
        if not isinstance(asset, dict) or asset.get("kind") not in {
                "voice", "avatar", "reference_audio", "reference_video"}:
            continue
        raw_path = asset.get("path")
        if not isinstance(raw_path, str) or not Path(raw_path).is_absolute():
            raise WorkdirError(f"已有素材路径无效（行 {rowid}），迁移已取消。")
        if _remap_path(raw_path, old_root, new_root) != raw_path:
            continue  # Inside the old application root; the tree copy covers it.
        original = Path(raw_path).expanduser()
        if not _fs(original).is_file():
            raise WorkdirError(f"已有外部素材已丢失，迁移已取消：{original}")
        original = _canonical(original)
        if _fs(original).stat().st_size <= 0:
            raise WorkdirError(f"已有外部素材为空，迁移已取消：{original}")
        asset_key = hashlib.sha256(str(asset.get("id", rowid)).encode("utf-8")).hexdigest()[:24]
        filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", original.name).strip(" .") or "asset"
        relative = Path("media") / "legacy-imports" / marker_id / asset_key / filename
        destination = stage_root / relative
        _fs(destination.parent).mkdir(parents=True, exist_ok=False)
        before = _sha256(original)
        shutil.copy2(_fs(original), _fs(destination))
        if before != _sha256(original) or before != _sha256(destination):
            raise WorkdirError(f"外部素材复制校验失败：{original}")
        # Do not normalize the frozen fingerprint here. A stale source record
        # must stay stale even if the destination filesystem rounds its mtime.
        asset["path"] = str(new_root / relative)
        db.execute("UPDATE media_assets SET value=? WHERE rowid=?",
                   (json.dumps(asset, ensure_ascii=False), rowid))


def _remap_application_database(path: Path, old_root: Path, new_root: Path,
                                marker_id: str, stage_root: Path) -> None:
    """Remap path-valued TEXT and JSON strings in the application's SQLite DB."""
    with closing(sqlite3.connect(_fs(path))) as db:
        db.execute("BEGIN IMMEDIATE")
        tables = db.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
        if any(table == "media_assets" for table, _ in tables):
            _import_external_media_assets(db, old_root, stage_root, new_root, marker_id)
        layouts: list[tuple[str, list[str]]] = []
        for table, ddl in tables:
            if ddl and "WITHOUT ROWID" in ddl.upper():
                raise WorkdirError(f"资料库包含暂不支持的无 rowid 表：{table}，迁移已取消。")
            columns = [row[1] for row in db.execute(f"PRAGMA table_info({_identifier(table)})")]
            if not columns:
                continue
            layouts.append((table, columns))
            for row in _table_rows(db, table, columns):
                for index, column in enumerate(columns, start=1):
                    original = row[index]
                    if not isinstance(original, str):
                        continue
                    changed = _remap_text(original, old_root, new_root)
                    if changed != original:
                        db.execute(f"UPDATE {_identifier(table)} SET {_identifier(column)}=? WHERE rowid=?",
                                   (changed, row[0]))
        if any(table == "workspaces" for table, _ in tables):
            for rowid, root_path, path_key in db.execute(
                    "SELECT rowid, root_path, path_key FROM workspaces").fetchall():
                expected = os.path.normcase(root_path)
                if path_key != expected:
                    db.execute("UPDATE workspaces SET path_key=? WHERE rowid=?", (expected, rowid))
        # This second pass verifies that every direct or JSON path our mapping
        # recognizes now points at the new root. Arbitrary prose is untouched.
        for table, columns in layouts:
            for row in _table_rows(db, table, columns):
                for value in row[1:]:
                    if isinstance(value, str) and _remap_text(value, old_root, new_root) != value:
                        raise WorkdirError(f"资料库仍包含旧根路径：{table}，迁移已取消。")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise WorkdirError("资料库外键校验失败，迁移已取消。")
        db.execute("CREATE TABLE IF NOT EXISTS superip_workdir_identity (id TEXT PRIMARY KEY)")
        db.execute("DELETE FROM superip_workdir_identity")
        db.execute("INSERT INTO superip_workdir_identity(id) VALUES (?)", (marker_id,))
        _check_integrity(db, path)
        db.commit()


def _is_unsafe_link(path: Path) -> bool:
    path = _fs(path)
    if path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)()):
        return True
    if os.name == "nt":
        # Python 3.11 has no Path.is_junction. All reparse points are rejected
        # so an untrusted junction cannot redirect traversal outside the root.
        attributes = getattr(os.stat(path, follow_symlinks=False), "st_file_attributes", 0)
        return bool(attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    return False


def _is_volatile_relative(relative: Path) -> bool:
    parts = relative.parts
    return (len(parts) == 1 and parts[0] in _VOLATILE_ROOT_FILES
            or len(parts) == 2 and parts[0] == "windows" and parts[1].endswith(".lock")
            or parts == ("updates", "install.lock"))


def _render_public_target(path: Path, root: Path) -> Path | None:
    """Recognize only the renderer's own alias, never arbitrary internal links."""
    parts = path.relative_to(root).parts
    if (len(parts) != 6 or parts[0] != "production" or parts[2:4] != ("project", "bundle")
            or parts[5] != "public" or not re.fullmatch(r"shared|isolated-\d+", parts[4])):
        return None
    expected = path.parents[2] / "public"
    # Do not accept a link hidden in any of the target's ancestors either.
    if any(_is_unsafe_link(parent) for parent in (expected, *expected.parents)
           if parent == root or parent.is_relative_to(root)):
        return None
    try:
        return expected if _fs(expected).is_dir() and _logical(_fs(path).resolve(strict=True)) == expected else None
    except (OSError, RuntimeError):
        return None


def _copy_tree(source: Path, stage: Path, target: Path, marker_id: str) -> None:
    if not _fs(source).exists():
        return
    if _is_unsafe_link(source):
        raise WorkdirError(f"资料目录不能是链接：{source}")
    files: list[tuple[Path, Path]] = []
    render_aliases: list[tuple[Path, Path]] = []
    def walk_error(error: OSError) -> None:
        raise WorkdirError(f"读取资料目录失败，迁移已取消：{error}") from error

    for current, directories, names in os.walk(_fs(source, recursive=True), followlinks=False, onerror=walk_error):
        current_path = _logical(current)
        relative_dir = current_path.relative_to(source)
        for name in directories[:]:
            folder = current_path / name
            if _is_unsafe_link(folder):
                original = _render_public_target(folder, source)
                if original is None:
                    raise WorkdirError(f"资料目录包含链接，无法安全迁移：{folder}")
                directories.remove(name)  # Windows os.walk can descend into junctions.
                render_aliases.append((folder.relative_to(source), original.relative_to(source)))
                continue
            _fs(stage / relative_dir / name).mkdir(parents=True, exist_ok=True)
        for name in names:
            old = current_path / name
            if _is_unsafe_link(old) or not _fs(old).is_file():
                raise WorkdirError(f"资料目录包含不支持的文件：{old}")
            relative = old.relative_to(source)
            if _is_volatile_relative(relative):
                continue
            files.append((old, relative))
    sqlite_paths = {relative for old, relative in files if _is_sqlite(old)}
    application_db = Path("workbench.sqlite3")
    if application_db not in sqlite_paths:
        raise WorkdirError("原资料库缺失或不是有效的 SQLite 文件，迁移已取消。")
    for old, relative in files:
        # SQLite backups include committed WAL content. Its transient journals
        # and shared-memory files must not be copied alongside the backup.
        if any(relative == Path(str(database) + suffix) for database in sqlite_paths
               for suffix in ("-wal", "-shm", "-journal")):
            continue
        new = stage / relative
        _fs(new.parent).mkdir(parents=True, exist_ok=True)
        if relative in sqlite_paths:
            _backup_sqlite(old, new)
            if relative == application_db:
                _remap_application_database(new, source, target, marker_id, stage)
        else:
            before = _sha256(old)
            shutil.copy2(_fs(old), _fs(new))
            if before != _sha256(old) or before != _sha256(new):
                raise WorkdirError(f"文件复制校验失败：{old}")
            if _is_workbuddy_path_record(relative):
                _remap_workbuddy_record(new, source, target)
    # Materialize from the already verified staged files. No source link is
    # followed and no absolute link back to the old workspace survives the move.
    def copy_render_file(old, new):
        shutil.copy2(old, new)
        if _sha256(Path(old)) != _sha256(Path(new)):
            raise WorkdirError("工程素材复制检查未通过，已保留原目录。")
        return new
    for alias, original in render_aliases:
        shutil.copytree(_fs(stage / original, recursive=True), _fs(stage / alias, recursive=True), copy_function=copy_render_file)


def _reconcile_media_fingerprints(source_db: Path, stage: Path, target: Path) -> None:
    """Rebase only fingerprints that matched the source before filesystem copy.

    FAT/exFAT may round mtime during copy2. Existing stale asset and handoff
    fingerprints must not be made valid merely because a new filesystem rounded
    the destination timestamp to their old value.
    """
    with closing(sqlite3.connect(_readonly_uri(source_db), uri=True)) as old:
        tables = {row[0] for row in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "media_assets" not in tables:
            return
        source_assets = {(user, asset_id): json.loads(value) for asset_id, user, value in old.execute(
            "SELECT id,user_id,value FROM media_assets")}
        with closing(sqlite3.connect(_fs(stage / "workbench.sqlite3"))) as new:
            new.execute("BEGIN IMMEDIATE")
            target_assets = {(user, asset_id): (rowid, json.loads(value))
                             for rowid, asset_id, user, value in new.execute(
                                 "SELECT rowid,id,user_id,value FROM media_assets")}
            source_stats: dict[tuple[str, str], os.stat_result | None] = {}
            target_stats: dict[tuple[str, str], os.stat_result | None] = {}
            for key, original in source_assets.items():
                target_row = target_assets.get(key)
                if target_row is None:
                    continue
                rowid, moved = target_row
                try:
                    source_file = Path(original["path"])
                    source_stat = _fs(source_file).stat() if _fs(source_file).is_file() else None
                    moved_path = Path(moved["path"])
                    staged_file = stage / moved_path.relative_to(target)
                    target_stat = _fs(staged_file).stat() if _fs(staged_file).is_file() else None
                except (KeyError, ValueError, OSError):
                    source_stat = target_stat = None
                source_stats[key], target_stats[key] = source_stat, target_stat
                if source_stat is None or target_stat is None:
                    continue
                old_fingerprint = (original.get("size"), original.get("mtime_ns"))
                before = (source_stat.st_size, source_stat.st_mtime_ns)
                after = (target_stat.st_size, target_stat.st_mtime_ns)
                if old_fingerprint == before:
                    moved["size"], moved["mtime_ns"] = after
                elif old_fingerprint == after:
                    # Preserve preexisting invalidity if rounding accidentally
                    # made the stale metadata equal to the destination file.
                    moved["mtime_ns"] = -1
                else:
                    continue
                new.execute("UPDATE media_assets SET value=? WHERE rowid=?",
                            (json.dumps(moved, ensure_ascii=False), rowid))
            if "media_handoffs" in tables:
                for rowid, user, raw in new.execute(
                        "SELECT rowid,user_id,value FROM media_handoffs").fetchall():
                    value = json.loads(raw)
                    snapshot = value.get("snapshot") or {}
                    changed = False
                    for kind in ("voice", "avatar"):
                        frozen = snapshot.get(kind)
                        if not isinstance(frozen, dict):
                            continue
                        key = (user, frozen.get("id"))
                        source_asset = source_assets.get(key)
                        source_stat = source_stats.get(key)
                        target_stat = target_stats.get(key)
                        if source_asset is None or source_stat is None or target_stat is None:
                            continue
                        if source_asset.get("version") != frozen.get("version"):
                            continue
                        fingerprint = frozen.get("fingerprint") or {}
                        old_fingerprint = (fingerprint.get("size"), fingerprint.get("mtime_ns"))
                        before = (source_stat.st_size, source_stat.st_mtime_ns)
                        after = (target_stat.st_size, target_stat.st_mtime_ns)
                        if old_fingerprint == before:
                            fingerprint["size"], fingerprint["mtime_ns"] = after
                            changed = True
                        elif old_fingerprint == after:
                            fingerprint["mtime_ns"] = -1
                            changed = True
                    if changed:
                        new.execute("UPDATE media_handoffs SET value=? WHERE rowid=?",
                                    (json.dumps(value, ensure_ascii=False), rowid))
            if new.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise WorkdirError("交接单迁移后的外键校验失败。")
            _check_integrity(new, stage / "workbench.sqlite3")
            new.commit()


def _snapshot_tree(root: Path) -> dict[str, dict[str, str | int]]:
    """Fingerprint each durable file for safe retry of an unactivated copy."""
    snapshot: dict[str, dict[str, str | int]] = {}
    def walk_error(error: OSError) -> None:
        raise WorkdirError(f"读取资料目录失败，迁移已取消：{error}") from error

    for current, directories, names in os.walk(_fs(root, recursive=True), followlinks=False, onerror=walk_error):
        current_path = _logical(current)
        for name in directories[:]:
            folder = current_path / name
            if _is_unsafe_link(folder):
                original = _render_public_target(folder, root)
                if original is None:
                    raise WorkdirError(f"资料目录包含链接，迁移已取消：{folder}")
                directories.remove(name)
                snapshot[folder.relative_to(root).as_posix()] = {"render_public": original.relative_to(root).as_posix()}
        for name in names:
            path = current_path / name
            if _is_unsafe_link(path) or not _fs(path).is_file():
                raise WorkdirError(f"资料目录包含不支持的文件：{path}")
            relative = path.relative_to(root)
            if _is_volatile_relative(relative):
                continue
            snapshot[relative.as_posix()] = {"size": _fs(path).stat().st_size, "sha256": _sha256(path)}
    return snapshot


def _external_asset_snapshot(database: Path, old_root: Path) -> dict[str, dict[str, str | int]]:
    result: dict[str, dict[str, str | int]] = {}
    try:
        with closing(sqlite3.connect(_readonly_uri(database), uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='media_assets'").fetchone() is None:
                return result
            for (raw,) in db.execute("SELECT value FROM media_assets"):
                asset = json.loads(raw)
                if not isinstance(asset, dict) or asset.get("kind") not in {
                        "voice", "avatar", "reference_audio", "reference_video"}:
                    continue
                path = asset.get("path")
                if not isinstance(path, str) or _remap_path(path, old_root, old_root / "__probe__") != path:
                    continue
                external = Path(path)
                if not _fs(external).is_file():
                    raise WorkdirError(f"已有外部素材已丢失，迁移已取消：{external}")
                result[str(external)] = {"size": _fs(external).stat().st_size, "sha256": _sha256(external)}
    except (sqlite3.DatabaseError, OSError, UnicodeError, ValueError) as exc:
        raise WorkdirError(f"读取已有素材记录失败，迁移已取消：{exc}") from exc
    return result


def _write_migration_marker(stage: Path, source: Path, target: Path,
                            marker_id: str, external_before: dict) -> None:
    external_after = _external_asset_snapshot(source / "workbench.sqlite3", source)
    if external_after != external_before:
        raise WorkdirError("外部素材在迁移期间发生变化，迁移已取消。")
    marker = {"version": 1, "migration_id": marker_id,
              "source_data_dir": str(source), "target_data_dir": str(target),
              "source_snapshot": _snapshot_tree(source),
              "external_snapshot": external_after,
              "target_snapshot": _snapshot_tree(stage)}
    _fs(stage / _MARKER_NAME).write_text(json.dumps(marker, ensure_ascii=False), encoding="utf-8")


def _verified_retry_copy(source: Path, target: Path) -> str:
    try:
        marker = _read_marker(target)
        marker_id = marker["migration_id"]
        if (not isinstance(marker_id, str) or not marker_id
                or marker.get("source_data_dir") != str(source)
                or marker.get("target_data_dir") != str(target)):
            raise ValueError("migration identity does not match")
        if marker.get("source_snapshot") != _snapshot_tree(source):
            raise ValueError("original data changed after the failed activation")
        if marker.get("external_snapshot") != _external_asset_snapshot(source / "workbench.sqlite3", source):
            raise ValueError("external media changed after the failed activation")
        if marker.get("target_snapshot") != _snapshot_tree(target):
            raise ValueError("unactivated target copy changed")
        _validate_workbuddy_records(target, target)
        _validate_active_root(target, marker_id)
        with closing(sqlite3.connect(_readonly_uri(target / "workbench.sqlite3"), uri=True)) as db:
            _check_integrity(db, target / "workbench.sqlite3")
        return marker_id
    except (OSError, UnicodeError, ValueError, sqlite3.DatabaseError, WorkdirError) as exc:
        raise WorkdirError(f"目标目录已有资料，且无法验证为可重试的迁移副本：{target}：{exc}") from exc


def _remove_owned_stage(stage: Path, parent: Path, identity: tuple[int, int]) -> None:
    """Only remove the exact temporary directory created by this migration."""
    prefix = f".{MANAGED_DIR_NAME}.moving-"
    if (not stage.name.startswith(prefix) or _is_unsafe_link(stage)
            or _canonical(stage).parent != _canonical(parent)
            or (_fs(stage).stat().st_dev, _fs(stage).stat().st_ino) != identity):
        raise WorkdirError(f"临时目录身份已变化，保留现场以避免误删：{stage}")
    shutil.rmtree(_fs(stage, recursive=True))


def _activate_pending_locked(default: Path) -> dict:
    """Caller holds the pointer lock through activation and startup handoff."""
    pointer = _read_pointer(default)
    pending = pointer["pending_directory"]
    if pending is None:
        return get_workdir_status(default)
    from .workdir_migration import phase
    phase.set("checking_location")
    source = Path(pointer["active_data_dir"])
    parent, target = _validate_selection(pending, source, allow_existing_target=True,
                                         target_name=_pending_target(pointer).name)
    if _runtime_busy(source):
        raise WorkdirError("工作台服务或窗口仍在运行。请完全退出后重新启动，再迁移工作目录。")
    phase.set("checking_source")
    with _migration_source_guards(source):
        return _activate_copy_locked(default, pointer, source, parent, target)


def _activate_copy_locked(default: Path, pointer: dict, source: Path,
                          parent: Path, target: Path) -> dict:
    from .workdir_migration import phase
    if _fs(target).exists():
        phase.set("checking_copy")
        marker_id = _verified_retry_copy(source, target)
        pointer["active_data_dir"] = str(target)
        pointer["active_marker_id"] = marker_id
        _clear_pending(pointer)
        try:
            phase.set("activating")
            _write_pointer(default, pointer)
        except OSError as exc:
            raise WorkdirError(f"工作目录副本已校验但仍无法激活，原目录保持不变：{exc}") from exc
        return get_workdir_status(default)
    marker_id = secrets.token_hex(16)
    source_db = source / "workbench.sqlite3"
    if not _fs(source_db).is_file() or not _is_sqlite(source_db):
        raise WorkdirError("原资料库缺失或不是有效的 SQLite 文件，迁移已取消。")
    external_before = _external_asset_snapshot(source / "workbench.sqlite3", source)
    stage = _logical(tempfile.mkdtemp(prefix=f".{MANAGED_DIR_NAME}.moving-", dir=_fs(parent)))
    stage_identity = (_fs(stage).stat().st_dev, _fs(stage).stat().st_ino)
    moved = False
    try:
        phase.set("copying_files")
        _copy_tree(source, stage, target, marker_id)
        phase.set("checking_assets")
        _reconcile_media_fingerprints(source / "workbench.sqlite3", stage, target)
        phase.set("checking_workbuddy")
        _validate_workbuddy_records(stage, target)
        phase.set("checking_copy")
        _write_migration_marker(stage, source, target, marker_id, external_before)
        if _fs(target).exists():
            raise WorkdirError(f"目标资料目录已存在：{target}。迁移已取消。")
        _fs(stage).rename(_fs(target))
        moved = True
        pointer["active_data_dir"] = str(target)
        pointer["active_marker_id"] = marker_id
        _clear_pending(pointer)
        if _snapshot_tree(source) != _read_marker(target)["source_snapshot"]:
            raise WorkdirError("原目录在激活前发生变化，原目录保持不变。")
        if _external_asset_snapshot(source / "workbench.sqlite3", source) != external_before:
            raise WorkdirError("外部素材在激活前发生变化，原目录保持不变。")
        _validate_workbuddy_records(target, target)
        phase.set("activating")
        _write_pointer(default, pointer)
    except Exception as exc:
        cleanup_error = None
        if not moved and _fs(stage).exists():
            try:
                _remove_owned_stage(stage, parent, stage_identity)
            except Exception as cleanup_exc:
                cleanup_error = cleanup_exc
        if moved:
            raise WorkdirError(
                f"工作目录副本已保留在 {target}，但未能激活；仍使用原目录：{exc}"
            ) from exc
        if cleanup_error is not None:
            raise WorkdirError(
                f"迁移工作目录失败，仍使用原目录；临时副本 {stage} 未清理：{cleanup_error}"
            ) from exc
        if isinstance(exc, WorkdirError):
            raise
        raise WorkdirError(f"迁移工作目录失败，仍使用原目录：{exc}") from exc
    return get_workdir_status(default)


def _attempt_pending_locked(default: Path) -> dict:
    from .workdir_migration import record_failure
    pointer = _read_pointer(default)
    try:
        return _activate_pending_locked(default)
    except (WorkdirError, OSError, sqlite3.DatabaseError) as exc:
        failure = record_failure(Path(pointer["active_data_dir"]), _migration_selection(pointer), exc, default)
        # Preserve evidence for the current startup even if its disk is read-only.
        exc.migration_failure = failure
        raise


def _startup_activation_locked(default: Path, *, child_service: bool = False) -> dict:
    """A failed move may not make a verified original library unstartable."""
    pointer = _read_pointer(default)  # Invalid/missing active roots still fail closed.
    token = hashlib.sha256((str(default) + json.dumps(pointer, sort_keys=True)).encode()).hexdigest()
    if not pointer["pending_directory"]:
        return get_workdir_status(default)
    failure = None
    if not child_service or os.environ.get("SUPERIP_WORKDIR_STARTUP_FALLBACK") != token:
        try:
            return _attempt_pending_locked(default)
        except (WorkdirError, OSError, sqlite3.DatabaseError) as exc:
            failure = exc.migration_failure
            logging.getLogger(__name__).warning("Work-directory migration failed; checking original library: %s", exc)
    # Re-read after the failed operation. Never fall back to a new empty DB,
    # or to a root whose identity changed during the attempted migration.
    if _read_pointer(default) != pointer:
        raise WorkdirError("工作目录配置已变化，请重新打开工作台。")
    database = Path(pointer["active_data_dir"]) / "workbench.sqlite3"
    if not _fs(database).is_file() or _is_unsafe_link(database) or not _is_sqlite(database):
        raise WorkdirError("原资料库不可用，请保留现有文件并联系支持人员。")
    with closing(sqlite3.connect(_readonly_uri(database), uri=True)) as db:
        _check_integrity(db, database)
    # The desktop's child service must not retry a failed multi-GB copy before
    # opening the original library. This token is scoped to the exact selection.
    os.environ["SUPERIP_WORKDIR_STARTUP_FALLBACK"] = token
    from .workdir_migration import failure_for, notice
    failure = failure or failure_for(Path(pointer["active_data_dir"]), _migration_selection(pointer))
    return {**get_workdir_status(default), "migration_failed": True, "migration_failure": failure,
            "migration_notice": notice(failure) if failure else "工作目录未能更换，已继续使用原目录。请到设置重试。"}


def activate_pending_workdir(legacy_root: Path | None = None, *, recover_on_failure: bool = False) -> dict:
    """Startup preflight. Copy, verify, then switch; old data stays for rollback."""
    _load_environment()
    if isolated_data_dir_override(legacy_root):
        return get_workdir_status(legacy_root)
    default = _canonical(legacy_root or _default_data_dir())
    with _pointer_lock(default):
        return (_startup_activation_locked(default) if recover_on_failure
                else _attempt_pending_locked(default))


@contextmanager
def service_startup_guard(legacy_root: Path | None = None):
    """Hold the migration lock until run_service owns its instance/service lock.

    The caller must obtain Settings.from_env(), the per-data-dir mutex, and the
    service.lock exclusive byte lock inside this context. Releasing earlier can
    let migration copy a just-starting service's old data into a second DB.
    """
    _load_environment()
    if isolated_data_dir_override(legacy_root):
        yield get_workdir_status(legacy_root)
        return
    default = _canonical(legacy_root or _default_data_dir())
    with _pointer_lock(default):
        from .installation_lifecycle import inspect_installation
        state = inspect_installation(default)
        if state['status'] not in ('ready', 'clean'):
            raise WorkdirError(state['message'] + ' 请打开工作台选择恢复方式。')
        yield _startup_activation_locked(default, child_service=True)
