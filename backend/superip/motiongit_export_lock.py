"""Handle the native exporter's PID file under the task's execution lock."""
import re
import stat
from uuid import uuid4

import psutil

from .edit_task_support import safe_path
from .media_runner import MediaFailure


EXPORT_LOCK = 'project/exports/.render.lock'


def prepare_export(session):
    path = session.instance / EXPORT_LOCK
    if not safe_path(session.instance, path):
        raise MediaFailure('motion_checkpoint_changed', '导出锁路径异常，原工程已保留。')
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise MediaFailure('motion_export_locked', '导出锁不是普通文件，已保留工程。')
        with path.open('rb') as stream:
            raw = stream.read(32)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise MediaFailure('motion_export_locked', '暂时无法核验导出锁，已保留工程。') from exc
    if len(raw) == 32 or not re.fullmatch(rb'[1-9][0-9]{0,9}', raw.strip()) or int(raw) > 0x7fffffff:
        raise MediaFailure('motion_export_locked', '无法核验上次导出进程，已保留工程。')
    pid = int(raw)
    if psutil.pid_exists(pid):
        raise MediaFailure('motion_export_locked', '上次导出进程仍存在，已保留工程，请稍后继续。')
    # Store the receipt before the atomic rename. If interrupted on either
    # side of it, a retry inspects the actual PID file and never resets the plan.
    archive = session.directory / ('previous-render-lock-' + uuid4().hex)
    session.state.setdefault('export_lock_recoveries', []).append({'pid': pid, 'archive': archive.name})
    session.state.get('artifacts', {}).pop(EXPORT_LOCK, None)
    session.store()
    try:
        path.rename(archive)
    except OSError as exc:
        raise MediaFailure('motion_export_locked', '旧渲染进程已退出，但导出锁未能归档，工程已保留。') from exc
