"""Retired editing identities: readable history, never an executable fallback."""
from .media_runner import MediaFailure

RETIRED_IDS = frozenset({'video-talkcraft', '01', '02', '03', '04', '05'})
RETIRED_PROFILE = 'talkcraft-library-v1'
MESSAGE = '此旧剪辑方式已停用，原视频和历史结果保留。请选择当前模板重新剪辑。'
NAMES = {'video-talkcraft': '智能口播剪辑', '01': '纸面拼贴', '02': '科技多屏',
         '03': '卡通图解', '04': '亮色大字', '05': '素材讲解'}

def retired_selection(identifier=None, engine=None, profile=None):
    return (isinstance(identifier, str) and identifier in RETIRED_IDS or engine == 'talkcraft' or profile == RETIRED_PROFILE
            or isinstance(identifier, str) and identifier.startswith('tpl.')
            and not identifier.startswith(('tpl.motiongit-', 'tpl.kinetic-')))

def retired_job(job):
    inputs = job.get('_runner_inputs') or {}
    options = (job.get('inputs') or {}).get('options') or {}
    metadata = job.get('_edit_method_snapshot') or job.get('_effect') or {}
    if (job.get('output') or {}).get('engine') == 'video-talkcraft' or job.get('origin') == 'ai_edit_talkcraft': return True
    return retired_selection(job.get('effect_id') or inputs.get('effect_id') or options.get('effect_id'),
                             inputs.get('engine') or options.get('engine'), metadata.get('profile'))

def require_supported(identifier=None, engine=None, profile=None):
    if retired_selection(identifier, engine, profile):
        raise MediaFailure('editing_engine_retired', MESSAGE)

def history_fields(job):
    if not retired_job(job):
        return {}
    return {'editing_retired': True, 'retirement_message': MESSAGE,
            'can_resume': False, 'can_resume_original': False,
            'effect_capabilities': {'revise': False, 'retry': False}}
