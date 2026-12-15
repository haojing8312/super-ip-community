"""Use the frozen native importer's actual video clock, not container duration."""
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
import json
import math
import uuid

from .media_runner import MediaFailure


def validate_clock(value,rows):
    clock=value['native'];fps=clock['fps'];duration=clock['duration']
    try:rate=float(Fraction(value['video_rate']))
    except (ValueError,ZeroDivisionError):rate=fps
    if not math.isfinite(rate) or rate<=0:rate=fps
    if any(not math.isfinite(clock[k]) or clock[k]<0 for k in ('audioStartSeconds','audioStreamDurationSeconds','videoStartSeconds')):
        raise MediaFailure('adu_media_clock_unsupported','原片音画时钟缺少有效信息。')
    audio_end=clock['audioStartSeconds']+clock['audioStreamDurationSeconds'] if clock['audioStreamDurationSeconds'] else value['container_duration']
    tail=max(0,audio_end-duration)
    spoken=max((r['end'] for r in rows),default=0)
    if (not math.isfinite(duration) or duration<=0 or clock['videoStartSeconds']>1/fps+1e-5
            or tail>max(1/rate,1/fps)+1e-5 or spoken>duration+1e-7):
        raise MediaFailure('adu_media_clock_unsupported','原片音画时钟超出原生帧量化范围，未截断口播；原素材已保留。')
    return {**value,'frames':clock['frames'],'duration':duration,'max_spoken_end':spoken,
            'audio_tail_delta_seconds':tail,'original_files_modified':False,
            'policy':'native video-grid import; original word clocks unchanged; native audio tail quantization recorded'}


def probe(source,root,python,env,stop,directory,rows):
    from . import adu_edit_runtime as native
    from .diagnostics.error_details import error_excerpt
    from .edit_media_clock import probe as probe_tracks
    import shutil
    tracks=probe_tracks(source,shutil.which('ffprobe',path=env['PATH']) or 'ffprobe')
    folder=Path(directory)/'clock-probes';folder.mkdir(exist_ok=True)
    log=folder/(uuid.uuid4().hex+'.log');before=native._sha(source)
    script="""import json,subprocess,sys
sys.path.insert(0,sys.argv[1])
from import_talk import input_timing
p=json.loads(subprocess.run(['ffprobe','-v','error','-show_streams','-show_format','-of','json',sys.argv[2]],capture_output=True,text=True,check=True).stdout)
v=next(s for s in p['streams'] if s['codec_type']=='video')
print('ADU_CLOCK_JSON='+json.dumps({'native':{'fps':60,**input_timing(p,60)},'video_rate':v.get('avg_frame_rate') or v.get('r_frame_rate'),'container_duration':float(p['format']['duration'])}))
"""
    code=native._command([python,'-c',script,root/'scripts',source],directory,env,stop,log,timeout=60)
    raw=log.read_text(encoding='utf-8',errors='replace')
    rows_json=[line[len('ADU_CLOCK_JSON='):] for line in raw.splitlines() if line.startswith('ADU_CLOCK_JSON=')]
    if code or not rows_json:raise MediaFailure('adu_clock_unavailable','原生视频帧时钟暂时无法核验。',details={'error':error_excerpt(raw),'exit_code':code})
    if native._sha(source)!=before:raise MediaFailure('asset_changed','核对期间原视频发生变化。')
    return validate_clock({**json.loads(rows_json[-1]),'source_sha256':before,'media_clock':tracks,
        'native_bundle_digest':native._json(root/'bundle-lock.json')['bundle_sha256']},rows)


def rebind_choice(choice,old,new):
    """Rebind only opaque path IDs when the exact semantic path survives."""
    if not choice or choice.get('status')!='selected':return None
    indexed_old={c['id']:c for c in old['candidates']};indexed_new={c['id']:c for c in new['candidates']}
    selected=choice['scenes']
    for path in new['paths']:
        ids=path['candidate_ids']
        if len(ids)!=len(selected):continue
        matches=True
        for i,(scene,identifier) in enumerate(zip(selected,ids)):
            a=indexed_old.get(scene['candidate_id']);b=indexed_new[identifier]
            if not a or any(a.get(k)!=b.get(k) for k in ('scene_id','source_text','ownership_refs','cue_words','cues','start_frame')):
                matches=False;break
            if a['end_frame']!=b['end_frame'] and not (i==len(ids)-1 and a['end_frame']==old['total_frames'] and b['end_frame']==new['total_frames']):
                matches=False;break
        if matches:
            result=deepcopy(choice);result['path_id']=path['id']
            for scene,identifier in zip(result['scenes'],ids):scene['candidate_id']=identifier
            return result
    return None


def reconcile(instance,directory,identity,prepared,clock,root,python,env,stop,event,manifest,profile):
    """Transactional host-only clock rebind; never discard accepted semantics."""
    from types import SimpleNamespace
    from . import adu_edit_runtime as native
    from .motiongit_session import Session,save
    from .edit_execution_revisions import begin,recover,invalidate,finish
    state=native._json(directory/'motion-agent-state.json')
    if 'render' in state['completed']:
        raise MediaFailure('motion_checkpoint_changed','已完成渲染不自动改写时钟，原结果已保留。')
    controller=Session(directory,identity,SimpleNamespace(stop=stop),instance,{},None,[],None,event,stop)
    record=begin(directory,instance,deepcopy(controller.state))
    try:
        fresh=deepcopy(prepared)
        fresh['base']['narrationDuration']=clock['duration']
        fresh['timing']=native._timing_paths(instance,root,python,env,stop,manifest,profile,
                                            fresh['rows'],clock['duration'],total_frames=clock['frames'])
        fresh['frame_clock']=clock
        authored=controller.state.get('authored_parameters')
        mapped=rebind_choice(authored,prepared['timing'],fresh['timing'])
        old_failure=deepcopy(controller.last_failure)
        if mapped:
            brief=native._selected_brief(mapped,fresh['base'],{k:Path(v) for k,v in fresh['assets'].items()},fresh['timing'],manifest,profile)
            native._write(instance/'parameters.json',brief)
            controller.state['parameters']={'parameters':brief}
            controller.state['authored_parameters']=mapped
            controller.state['pending_parameters']=None
            controller.last_failure={};controller.state['last_failure']={}
        elif 'parameters' in controller.state['completed']:
            from .edit_execution_errors import failure_facts
            error=MediaFailure('motion_parameters_invalid','原生帧时钟已核对，旧路径不再可用，请从新的完整路径中重新选择。',
                               details={'validation':'Read the updated schema and host_bound_fields; select a complete verified path without changing source words or clocks.'})
            controller.last_failure={'step':'plan','code':error.code,'message':error.message,**error.details,
                'execution_error':failure_facts('plan',error,authored),'phase':'host_clock_rebind_requires_selection'}
            controller.state['last_failure']=controller.last_failure
        invalidate(directory,instance,record,('out',))
        save(instance/'adu-prepared.json',fresh)
        controller.state['completed']=[s for s in controller.state['completed'] if s=='parameters']
        controller.state['results']={k:v for k,v in controller.state.get('results',{}).items() if k=='parameters'}
        controller.state['running_step']=None;controller.state.pop('active_outputs',None)
        controller.state.setdefault('revisions',[]).append({'kind':'host_frame_clock','old_frames':prepared['timing']['total_frames'],
            'new_frames':clock['frames'],'authored_content_preserved':mapped is not None,'failure':old_failure})
        controller.state['committed_revision']=record['id'];controller.checkpoint();finish(directory,record)
        return fresh
    except BaseException:
        recover(directory,identity)
        raise
