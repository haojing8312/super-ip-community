"""Read-only installation inventory and explicit, journalled local data changes.

This module must not import app/Store or create a replacement application DB
while inspecting a broken installation. The stable journal is outside all data
roots, survives uninstall, and records exactly what the user approved.
"""
from __future__ import annotations

from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import uuid

from . import workdir


class LifecycleError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def default_root():
    from .config import Settings
    return Settings.default_data_dir()


def state_root(default):
    return workdir._pointer_path(default).with_suffix('.lifecycle')


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def diagnostic(default, event, result):
    # Only our bounded, classified response is logged. Never serialize an
    # exception, environment, session, connection secret or supplier response.
    path = state_root(default) / 'diagnostics' / (uuid.uuid4().hex + '.json')
    atomic_json(path, {'event': event, **result})
    return str(path)


def _json(path):
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('expected object')
    return value


def _location(default):
    path = workdir._pointer_path(default)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, None
    value = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('invalid pointer')
    workdir._pending_target(value)
    for key in ('active_data_dir', 'pending_directory'):
        item = value.get(key)
        if key == 'pending_directory' and item is None:
            continue
        if not isinstance(item, str) or not Path(item).is_absolute() or '..' in Path(item).parts:
            raise ValueError('invalid directory')
    return value, raw


def _presence(path):
    """An offline drive or denied directory is never equivalent to deletion."""
    try:
        path.stat()
        if not path.is_dir():
            return 'damaged'
        with os.scandir(path) as entries:
            next(entries, None)
        return 'present'
    except FileNotFoundError:
        try:
            Path(path.anchor).stat()
        except OSError:
            return 'unavailable'
        return 'missing'
    except OSError:
        return 'unavailable'


def _binding_matches(root):
    from .tenant_binding import environment_identity
    from .oem import profile
    expected, oem = environment_identity(), profile()
    path = root / '.tenant-binding.json'
    try:
        actual = _json(path)
    except FileNotFoundError:
        return not oem and expected['tenant_id'] == 0
    if oem:
        return actual == expected or (actual.get('tenant_id') == oem['tenant_id']
                                      and actual.get('installation_id') == oem['installation_id'])
    return actual == expected


def _database_ok(root):
    path = root / 'workbench.sqlite3'
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        return db.execute('PRAGMA quick_check').fetchall() == [('ok',)]


MESSAGES = {
    'clean': '可以安装工作台。',
    'ready': '原资料可继续使用。',
    'missing': '原资料目录已不存在。可以先安装程序，打开后选择已有资料或新建工作目录。',
    'unavailable': '暂时无法访问原资料目录。请连接原磁盘并检查目录权限，再打开工作台恢复资料。',
    'damaged': '原资料需要恢复。可以先修复安装程序，打开后选择已有资料；原资料不会被覆盖。',
    'invalid_config': '工作目录设置无法读取。可以先安装程序，打开后重新选择已有资料。',
    'cleanup_pending': '上次资料清理尚未完成。请继续清理，或联系支持人员处理未清理的目录。',
}


def cleanup_pending(default):
    try:
        return _json(state_root(default) / 'cleanup.json').get('status') in ('applying', 'incomplete')
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def _previous_cleanup(default):
    if not cleanup_pending(default):
        return None
    try:
        path = Path(_json(state_root(default) / 'cleanup.json')['plan']).absolute()
        if path.parent != state_root(default) / 'uninstall' or path.resolve() != path:
            return None
        plan = _json(path)
        if (plan.get('version') == 1 and plan.get('default') == str(default) and plan.get('id') == path.stem
                and all(isinstance(plan.get(key), list) and len(plan[key]) <= 128
                        and all(isinstance(item, str) and Path(item).is_absolute() and '..' not in Path(item).parts
                                for item in plan[key]) for key in ('roots', 'retained'))):
            return plan
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def inspect_installation(default=None):
    default = Path(default or default_root()).absolute()
    pointer = None
    status = None
    try:
        pointer, raw = _location(default)
    except (OSError, ValueError, UnicodeError):
        try:
            raw = workdir._pointer_path(default).read_bytes()
        except OSError:
            raw = None
        status = 'invalid_config'
    root = Path(pointer['active_data_dir']).absolute() if pointer else default
    candidates = [default, root]
    if pointer and pointer.get('pending_directory'):
        candidates.append(workdir._pending_target(pointer))
    presence = _presence(root)
    from .oem import installation_id
    oem_id = installation_id()
    adopted = bool(oem_id and (default.parent / (oem_id + '.adopted.json')).exists())
    if status is None:
        if presence != 'present':
            status = 'clean' if presence == 'missing' and pointer is None and not adopted else presence
        else:
            try:
                if not _binding_matches(root):
                    status = 'damaged'
                elif not (root / 'workbench.sqlite3').exists():
                    # Fresh startup creates a few lock/cache files before Store.
                    # Desktop diagnostics are emitted before the child service
                    # creates Store. They must not turn a fresh bootstrap into
                    # a damaged library at the service's second inspection.
                    known = {'service.lock', 'desktop-lifecycle.lock', 'windows', 'updates', '.tenant-binding.json', 'diagnostics'}
                    status = 'clean' if pointer is None and not adopted and all(p.name in known for p in root.iterdir()) else 'damaged'
                elif not _database_ok(root):
                    status = 'damaged'
                else:
                    if root != default:
                        workdir._validate_active_root(root, pointer.get('active_marker_id') if pointer else '')
                    status = 'ready'
            except PermissionError:
                status = 'unavailable'
            except (OSError, ValueError, sqlite3.Error):
                status = 'damaged'
    if cleanup_pending(default):
        status = 'cleanup_pending'
        previous = _previous_cleanup(default)
        if previous:
            candidates.extend(Path(item) for item in previous['roots'] + previous['retained'])
    fingerprint = hashlib.sha256((raw or b'') + str(root).encode() + status.encode()).hexdigest()
    return {'status': status, 'message': MESSAGES[status], 'default': str(default),
            'active': str(root), 'candidates': list(dict.fromkeys(map(str, candidates))),
            'pointer': pointer, 'fingerprint': fingerprint}


def _assert_idle(roots):
    from .runtime import named_installation_mutex_active
    if any(named_installation_mutex_active(name) for name in
           ('SuperIPWorkbenchRunning', 'SuperIPWorkbenchService', 'SuperIPWorkbenchTools')):
        raise LifecycleError('other_instance', '工作台或外部工具仍在使用资料，请保存并退出后重试。')
    for root in roots:
        if workdir._runtime_busy(root):
            raise LifecycleError('other_instance', '资料仍在使用中，请等待任务和更新完成后重试。')


def _backup_pointer(default, directory):
    path = workdir._pointer_path(default)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return
    directory.mkdir(parents=True, exist_ok=True)
    backup = directory / path.name
    if not backup.exists():
        with backup.open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())


def recover_location(default, *, action, selected, fingerprint):
    """Explicitly attach an existing library or create a separate, empty root."""
    default = Path(default).absolute()
    with workdir._pointer_lock(default):
        current = inspect_installation(default)
        if current['fingerprint'] != fingerprint:
            raise LifecycleError('data_location_changed', '工作目录状态已变化，请重新检查后选择。')
        if current['status'] == 'cleanup_pending':
            raise LifecycleError('cleanup_pending', MESSAGES['cleanup_pending'])
        roots = [Path(item) for item in current['candidates']]
        _assert_idle(roots)
        target = Path(selected).absolute()
        if not Path(selected).is_absolute() or '..' in Path(selected).parts or workdir._is_remote_directory(target):
            raise LifecycleError('invalid_selection', '请选择本机上的完整目录。')
        if target.resolve() != target or target == Path(target.anchor):
            raise LifecycleError('invalid_selection', '请选择真实资料目录，不要选择目录链接。')
        attempt = state_root(default) / 'recovery' / uuid.uuid4().hex
        _backup_pointer(default, attempt)
        atomic_json(attempt / 'operation.json', {'action': action, 'target': str(target), 'status': 'preparing'})
        with ExitStack() as guards:
            for root in roots:
                if root.is_dir():
                    guards.enter_context(workdir._migration_source_guards(root))
            if action == 'existing':
                _assert_idle([target])
                if target not in roots and target.is_dir():
                    guards.enter_context(workdir._migration_source_guards(target))
                if _presence(target) != 'present' or not _binding_matches(target) or not _database_ok(target):
                    raise LifecycleError('invalid_library', '所选目录没有可用的本工作台资料库，请选择其他目录。')
                marker = workdir._read_marker(target) if (target / workdir._MARKER_NAME).exists() else None
                if target != default and not marker:
                    raise LifecycleError('invalid_library', '所选目录缺少工作台资料标识，请选择原资料目录。')
                if marker:
                    workdir._validate_active_root(target, marker.get('migration_id', ''))
                marker_id = marker['migration_id'] if marker else None
            elif action == 'new':
                try:
                    workdir._validate_data_target_outside_installation(target)
                except workdir.WorkdirError as exc:
                    raise LifecycleError('invalid_selection', str(exc)) from exc
                if target.name not in (workdir.MANAGED_DIR_NAME, workdir.NEW_DATA_DIR_NAME) or any(
                        (_presence(root) != 'missing' if target == root else
                         target.is_relative_to(root) or root.is_relative_to(target)) for root in roots):
                    raise LifecycleError('invalid_selection', '请选择一个新的空文件夹，用于保存工作台资料。')
                target.mkdir(parents=True, exist_ok=False)
                from .tenant_binding import claim, environment_identity
                binding = environment_identity()
                claim(target, binding['control_origin'], binding['tenant_id'])
                marker_id = uuid.uuid4().hex
                with closing(sqlite3.connect(target / 'workbench.sqlite3')) as db, db:
                    db.execute('CREATE TABLE superip_workdir_identity(id TEXT PRIMARY KEY)')
                    db.execute('INSERT INTO superip_workdir_identity VALUES(?)', (marker_id,))
                atomic_json(target / workdir._MARKER_NAME, {'version': 1, 'migration_id': marker_id,
                            'source_data_dir': str(default), 'target_data_dir': str(target)})
                workdir._validate_active_root(target, marker_id)
            else:
                raise ValueError('unknown recovery action')
            pointer = {'version': 1, 'active_data_dir': str(target), 'active_marker_id': marker_id, 'pending_directory': None}
            atomic_json(attempt / 'operation.json', {'action': action, 'target': str(target), 'status': 'prepared'})
            workdir._write_pointer(default, pointer)
            atomic_json(attempt / 'operation.json', {'action': action, 'target': str(target), 'status': 'completed'})
        return inspect_installation(default)


def _owned_root(root, default):
    if root.resolve() != root or workdir._is_unsafe_link(root) or not _binding_matches(root):
        return False
    if root == default:
        # LOCALAPPDATA itself may be redirected. A link from the product root
        # into an unrelated shared folder must not make that whole folder ours.
        return root.name == workdir.MANAGED_DIR_NAME or root.name.startswith(('SuperIPWorkbench-', 'superip-tenant-'))
    if root.name not in (workdir.MANAGED_DIR_NAME, workdir.NEW_DATA_DIR_NAME):
        return False
    marker = workdir._read_marker(root)
    return marker.get('target_data_dir') == str(root) and bool(marker.get('migration_id'))


def uninstall_plan(default=None):
    default = Path(default or default_root()).absolute()
    state = inspect_installation(default)
    roots, retained = [], []
    queue = [Path(item) for item in state['candidates']]
    # Follow only the bounded migration ancestry, never walk a disk or parent.
    for _ in range(32):
        if not queue:
            break
        root = queue.pop(0)
        if str(root) in roots or str(root) in retained:
            continue
        presence = _presence(root)
        if presence == 'missing':
            continue
        try:
            if presence != 'present' or not _owned_root(root, default):
                retained.append(str(root))
                continue
            roots.append(str(root))
            if root != default:
                source = Path(workdir._read_marker(root).get('source_data_dir', ''))
                if source.is_absolute() and source not in (root, default):
                    queue.append(source)
        except (OSError, ValueError):
            retained.append(str(root))
    retained.extend(str(item) for item in queue if str(item) not in roots + retained)
    _assert_idle([Path(item) for item in roots])
    backups = []
    folder = default.parent / 'SuperIPWorkbench-recovery-backups'
    if folder.is_dir() and folder.resolve() == folder:
        for candidate in folder.iterdir():
            if candidate.resolve() != candidate or not candidate.is_dir():
                continue
            try:
                saved = _json(candidate / workdir._pointer_path(default).name)
                if saved.get('active_data_dir') in state['candidates'] + roots:
                    backups.append(str(candidate))
            except (OSError, ValueError):
                continue
    return {'version': 1, 'default': str(default), 'fingerprint': state['fingerprint'],
            'roots': roots, 'retained': retained, 'backups': backups, 'status': 'planned'}


def approve_uninstall(plan, clear=False):
    default = Path(plan['default'])
    with workdir._pointer_lock(default):
        fresh = uninstall_plan(default)
        if any(fresh[key] != plan[key] for key in ('fingerprint', 'roots', 'retained', 'backups')):
            raise LifecycleError('data_location_changed', '资料目录已变化，请重新检查卸载选项。')
        approved = {**plan, 'clear': bool(clear), 'id': uuid.uuid4().hex, 'status': 'approved'}
        approved['identities'] = {str(root): [root.stat().st_dev, root.stat().st_ino]
                                  for root in map(Path, plan['roots'])}
        path = state_root(default) / 'uninstall' / (approved['id'] + '.json')
        atomic_json(path, approved)
        return path


def _remove_tree(root):
    """Never follow a reparse point, including nested rendering junctions."""
    info = root.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        if stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x10:
            os.rmdir(root)
        else:
            root.unlink()
        return
    if not stat.S_ISDIR(info.st_mode):
        root.unlink()
        return
    for child in root.iterdir():
        _remove_tree(child)
    root.rmdir()


def apply_uninstall(plan_path, default=None):
    default = Path(default or default_root()).absolute()
    plan_path = Path(plan_path).absolute()
    expected_parent = state_root(default) / 'uninstall'
    if plan_path.parent != expected_parent or plan_path.resolve() != plan_path:
        raise LifecycleError('invalid_plan', '卸载清理记录不属于当前工作台。')
    with workdir._pointer_lock(default):
        plan = _json(plan_path)
        if plan.get('version') != 1 or plan.get('default') != str(default) or plan.get('id') != plan_path.stem:
            raise LifecycleError('invalid_plan', '卸载清理记录不可用，请重新运行卸载。')
        if plan.get('status') == 'completed':
            return plan
        roots = [Path(item) for item in plan['roots']]
        _assert_idle(roots)
        journal = state_root(default) / 'cleanup.json'
        if plan.get('status') == 'approved':
            fresh = uninstall_plan(default)
            if any(fresh[key] != plan[key] for key in ('fingerprint', 'roots', 'retained', 'backups')):
                raise LifecycleError('data_location_changed', '资料目录已变化，卸载清理尚未开始。请重新运行卸载。')
        _backup_pointer(default, plan_path.parent / plan['id'])
        if not plan['clear']:
            plan['status'] = 'applying'
            atomic_json(plan_path, plan)
            try:
                pointer, raw = _location(default)
            except (OSError, ValueError, UnicodeError):
                pointer = None
            if pointer and pointer.get('pending_directory'):
                workdir._clear_pending(pointer)
                workdir._write_pointer(default, pointer)
            # A corrupt pointer is preserved verbatim for recovery after repair.
            plan['status'] = 'completed'
            atomic_json(plan_path, plan)
            return plan
        plan['status'] = 'applying'
        atomic_json(plan_path, plan)
        atomic_json(journal, {'status': 'applying', 'plan': str(plan_path)})
        remaining = []
        for root in roots:
            if not root.is_absolute() or root == Path(root.anchor) or root == default.parent:
                raise LifecycleError('invalid_plan', '资料清理路径不可用，已停止清理。')
            try:
                if root.exists():
                    # Approval survives partial deletion; pin filesystem identity
                    # before the first delete to reject a replaced root on retry.
                    identities = plan.get('identities', {})
                    info = root.lstat()
                    identity = [info.st_dev, info.st_ino]
                    if (identity != identities.get(str(root)) or workdir._is_unsafe_link(root)
                            or root.resolve() != root):
                        raise OSError('directory replaced')
                    _remove_tree(root)
            except OSError:
                remaining.append(str(root))
        if not remaining:
            workdir._pointer_path(default).unlink(missing_ok=True)
            # Clear only recovery copies associated with this profile. Diagnostic
            # operation metadata remains available outside application data.
            for folder in ('recovery',):
                candidate = state_root(default) / folder
                if candidate.exists():
                    _remove_tree(candidate)
            for backup in plan.get('backups', []):
                candidate = Path(backup)
                if candidate.parent != default.parent / 'SuperIPWorkbench-recovery-backups' or candidate.resolve() != candidate:
                    raise LifecycleError('invalid_plan', '恢复备份路径已经变化，已停止清理。')
                if candidate.exists():
                    _remove_tree(candidate)
            original = plan_path.parent / plan['id']
            if original.exists():
                _remove_tree(original)
            from .oem import installation_id
            oem_id = installation_id()
            if oem_id:
                adoption = default.parent / (oem_id + '.adopted.json')
                if adoption.exists() and Path(_json(adoption).get('path', '')) == default:
                    adoption.unlink()
        plan['remaining'] = remaining + [item for item in plan['retained'] if _presence(Path(item)) != 'missing']
        plan['status'] = 'incomplete' if plan['remaining'] else 'completed'
        atomic_json(plan_path, plan)
        atomic_json(journal, {'status': plan['status'], 'plan': str(plan_path), 'remaining': plan['remaining']})
        if plan['remaining']:
            raise LifecycleError('cleanup_incomplete', '部分资料目录未能清理，程序尚未卸载。请关闭占用程序或连接原磁盘后重试。')
        return plan


def resume_cleanup(default=None):
    default = Path(default or default_root())
    return apply_uninstall(_json(state_root(default) / 'cleanup.json')['plan'], default)
