"""Speech charges scoped to an explicitly automatic production run."""
import json
from decimal import Decimal

from .media_runner import MediaFailure


def waiting_request(db, available, user, job_ids):
    """Project only owned speech dependencies; never submit or poll remotely."""
    if 'cloud_speech_analysis' not in available or not job_ids:
        return None
    for row in db.execute('SELECT value FROM cloud_speech_analysis WHERE owner=? ORDER BY rowid DESC', (str(user),)):
        value = json.loads(row[0])
        if not job_ids.intersection(value.get('production_job_ids', [])) or value['status'] in {'completed', 'cancelled'}:
            continue
        status = value['status']
        name = '逐字对齐' if value.get('operation') == 'speech_align' else '语音转文字'
        error = value.get('error')
        message = (error or {}).get('message') or ({
            'quoted': f'{name}等待费用确认，尚未开始处理。',
            'unknown': f'{name}的原请求结果尚未确认，请核对或恢复原请求。',
            'failed': f'{name}未完成，请查看原因并处理。',
        }.get(status, f'正在进行{name}，完成后继续制作。'))
        return {'id': value['id'], 'status': status, 'message': message,
                'needs_attention': bool(error) or status in {'quoted', 'unknown', 'failed'}}
    return None


def initialize(store):
    with store.transaction() as db:
        db.execute('CREATE TABLE IF NOT EXISTS workflow_speech_receipts(owner TEXT,run_id TEXT,scope TEXT,value TEXT NOT NULL,PRIMARY KEY(owner,run_id,scope))')


def _verified_job_audio(data_root,identifier,frozen_sha,audio_sha):
    """Accept only the PCM derivative produced and recorded by this exact edit job."""
    from pathlib import Path
    from .edit_task_support import safe_path
    from .read_verification import file_digest
    import re
    if not data_root or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}',str(identifier)) or not frozen_sha:return False
    root=Path(data_root)/'production'
    job=root/identifier
    receipt=job/'prepared-materials/voice.wav.json'
    voice=job/'inputs/voice.wav'
    if not all(safe_path(root,p) and p.is_file() for p in (receipt,voice)):return False
    try:
        record=json.loads(receipt.read_bytes())
        return (record['identity']=={'source':frozen_sha,'operation':'pcm-voice/1'}
                and record['sha256']==audio_sha and file_digest(voice)==audio_sha)
    except (OSError,ValueError,KeyError,TypeError):return False


def _automatic_run(db,user,source_sha,identifier,*,data_root=None):
    tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'production_jobs','production_runs'}.issubset(tables):return None
    row=db.execute('SELECT value FROM production_jobs WHERE user_id=? AND id=?',(str(user),identifier)).fetchone()
    job=json.loads(row[0]) if row else {}
    control=job.get('_workflow_control')
    if not control or job.get('kind') not in {'edit','captions'}:return None
    row=db.execute('SELECT value FROM production_runs WHERE user_id=? AND id=? AND project_id=?',
                   (str(user),control['run_id'],job['project_id'])).fetchone()
    run=json.loads(row[0]) if row else {}
    if (run.get('configuration',{}).get('fee_policy') or run.get('fee_policy'))!='automatic':return None
    from .workflow_execution_control import require_control
    def error(status,code,message):return MediaFailure(code,message)
    require_control(db,str(user),job['project_id'],error,control)
    frozen=job.get('_runner_inputs',{}).get('video',{}).get('sha256')
    if job.get('status')!='running' or not (frozen==source_sha or
            job.get('kind')=='edit' and _verified_job_audio(data_root,identifier,frozen,source_sha)):
        raise MediaFailure('speech_scope_changed','语音处理与本次制作素材不一致，已停止提交')
    from .production import _stale
    if _stale(db,str(user),job,error):raise MediaFailure('stale_input','本次制作素材已变化，已停止语音提交')
    return run


def require_batch_scope(service,user,source_sha,config):
    """Check ownership/control before preparing any automatic batch audio."""
    with service.store.transaction() as db:
        run=_automatic_run(db,user,source_sha,config.get('_speech_production_job'),data_root=service.root.parent)
    if run is None:
        raise MediaFailure('task_fee_required','请确认本次分段费用，或从已授权的自动制作任务开始')


def check_single_source(service, user, source_sha, job_id):
    """Check an automatic job's original/derived material before upload and quote."""
    with service.store.transaction() as db:
        run = _automatic_run(db, user, source_sha, job_id, data_root=service.root.parent)
    return bool(run and run.get('configuration', {}).get('submission_limit_points') is None)


def claim(service, user, value, config):
    identifier = config.get('_speech_production_job')
    if not identifier or value['status'] != 'quoted' or value.get('confirmed'):
        return False
    from .speech_segments import validate_binding
    segment=validate_binding(service,user,value,config)
    source_sha=segment['parent_sha256'] if segment else value['source_sha256']
    with service.store.transaction() as db:
        run=_automatic_run(db,user,source_sha,identifier,data_root=service.root.parent)
        if run is None:return False
        if value.get('operation') not in {'speech_transcribe','speech_align'}:
            raise MediaFailure('speech_scope_changed', '语音处理与本次制作素材不一致，已停止提交')
        if value.get('error'):
            raise MediaFailure(value['error']['code'], value['error']['message'])
        points = Decimal(str(value['quote']['points']))
        if not points.is_finite() or points < 0:
            raise MediaFailure('invalid_quote', '语音报价无效，原任务已保留')
        # One accepted quote per analysis in this run. Recovery reuses that
        # receipt; a failed paid attempt cannot silently authorize another one.
        scope = value['source_sha256'] + ':' + value['operation']
        row = db.execute('SELECT value FROM workflow_speech_receipts WHERE owner=? AND run_id=? AND scope=?',
                         (str(user), run['id'], scope)).fetchone()
        prior = json.loads(row[0]) if row else None
        receipt = {'analysis_id': value['id'], 'quote_id': value['quote']['id'], 'points': str(points), 'operation': value['operation']}
        if prior is not None and prior != receipt:
            raise MediaFailure('speech_quote_changed', '原语音报价已变化，请在原任务中处理后继续')
        if prior is None:
            limit = run.get('configuration', {}).get('submission_limit_points')
            if limit is not None:
                from .connector_workflow_budget import reserve_points
                reserve_points(db, str(user), run['id'], 'workflow-speech:' + value['id'], points, limit,
                               lambda status, code, message: MediaFailure(code, message))
            db.execute('INSERT INTO workflow_speech_receipts VALUES(?,?,?,?)',
                       (str(user), run['id'], scope, json.dumps(receipt)))
        value['confirmation_mode'] = 'workflow'
        return True
