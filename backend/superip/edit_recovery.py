"""Explicit same-task recovery against saved inputs, without selecting old content."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import threading
import uuid

from .media_runner import MediaFailure


def authorize_execution_continuation(job, *, user_initiated=False):
    """Called only inside authenticated, deduplicated user-resume transactions."""
    job['_edit_continuation_id'] = uuid.uuid4().hex
    if user_initiated:
        job['_edit_report_attempt'] = job.get('_edit_report_attempt', 1) + 1


def is_recoverable_local_edit(job, directory=None):
    from .edit_harness import EXECUTOR, STATE
    if job.get('kind') != 'edit' or job.get('execution') == 'cloud':
        return False
    if job.get('_edit_executor') == EXECUTOR:
        return True
    return directory is not None and (Path(directory) / STATE).is_file()


def fingerprint(job):
    value = {key: job.get(key) for key in ('id', 'project_id', 'creation_id', 'revision',
             '_source_hash', 'source_job_id', '_runner_inputs', '_edit_method_snapshot')}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def source_owned(db, user, job):
    """Selection changes do not change ownership; missing/deleted parents do."""
    seen = {job['id']}
    source_id = job.get('source_job_id')
    if not source_id:
        return False
    while source_id:
        if source_id in seen or len(seen) > 8:
            return False
        seen.add(source_id)
        row = db.execute('SELECT value FROM production_jobs WHERE id=? AND user_id=?', (source_id, user)).fetchone()
        if not row:
            return False
        source = json.loads(row["value"])
        if source.get('status') != 'succeeded' or source.get('project_id') != job.get('project_id'):
            return False
        source_id = source.get('source_job_id')
    return True


def original_resume_active(db, user, job):
    return (job.get('kind') == 'edit' and job.get('execution') != 'cloud'
            and job.get('_resume_original_fingerprint') == fingerprint(job)
            and source_owned(db, user, job))


def validate_original_resume(source, user, job, root):
    from .long_edit import sha
    from .production import _freeze_snapshot
    from .edit_harness import EXECUTOR, STATE, verified_cached_path
    directory = Path(root) / job['id']
    if is_recoverable_local_edit(job, directory):
        video = job.get('_runner_inputs', {}).get('video') or {}
        path = Path(video.get('path') or video.get('_path') or '')
        expected = video.get('sha256')
        if (not expected or path.is_symlink() or not path.is_file()
                or path.resolve() != Path(source.get('_output_path') or '').resolve()
                or not path.resolve().is_relative_to((Path(root) / source['id']).resolve())
                or sha(path) != expected):
            raise MediaFailure('edit_source_changed', '原视频校验未通过，请核对原素材后再继续。')
        _freeze_snapshot(deepcopy(job['_runner_inputs']), threading.Event())
        checkpoint = directory / STATE
        if checkpoint.is_file():
            state = json.loads(checkpoint.read_bytes())
            if (checkpoint.is_symlink() or state.get('executor') != EXECUTOR
                    or state.get('template_id') != job.get('effect_id')
                    or state.get('template_revision') != job.get('effect_revision')):
                raise MediaFailure('motion_checkpoint_changed', '原剪辑工程与任务不匹配，已有结果已保留。')
            if state.get('result'):
                verified_cached_path(directory, state['result'])
        return fingerprint(job)
    raise MediaFailure('editing_engine_retired', '原剪辑方式已停止使用，已有文件已保留。')
