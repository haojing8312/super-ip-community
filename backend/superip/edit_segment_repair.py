"""Repair one rejected scene range using the registered plan and measured source clock."""
from copy import deepcopy
import json

from .media_runner import MediaFailure
from .motiongit_scene_timing import timing_options


def repair_window(session):
    failure=session.last_failure
    if failure.get('step')!='plan' or failure.get('code')!='motion_parameters_invalid':return None
    saved=(session.state.get('parameters') or {}).get('parameters',{}).get('brief',{})
    segments=saved.get('segments',[])
    source=session.request.get('source_unit_index',{}).get('rows',[])
    rate=session.request.get('output',{}).get('fps',{})
    relative=failure.get('failure_report')
    if not segments or not source or not rate.get('num') or not rate.get('den') or not relative:return None
    from .edit_task_support import safe_path
    from .motiongit_session import digest
    path=session.directory/relative
    if path.parent!=session.directory/'planning-failures' or not safe_path(session.directory,path) or not path.is_file() or digest(path)!=path.stem:return None
    cache=(session.state.get('committed_revision'),path.stem)
    if getattr(session,'_segment_window_key',None)==cache:return session._segment_window
    doc=json.loads(path.read_bytes())
    ledger=doc.get('native_contract') or doc
    rows=ledger.get('segments',[])
    if len(rows)!=len(segments) or any(r.get('segmentId')!=s.get('id') for r,s in zip(rows,segments)):return None
    blocked=[i for i,r in enumerate(rows) if not any(c.get('status')=='ready' for c in r.get('candidates',[]))]
    if len(blocked)!=1:return None
    ix=blocked[0];segment=segments[ix];refs=segment.get('ownershipRefs')
    if not refs or not isinstance(refs,list):return None
    lookup={u[0]:u for u in source}
    if not all(k in lookup for k in refs):return None
    start=sum(s['durationFrames'] for s in segments[:ix]);span=segment['durationFrames']
    fps=rate['num']/rate['den'];units=[[k,lookup[k][1],lookup[k][2]-start/fps,lookup[k][3]-start/fps] for k in refs]
    groups=(session.request.get('native_scene_index') or {}).get('choices',[])
    styles=saved.get('allowedStyles')
    choices=[g for g in groups if not styles or g.get('style') in styles]
    req={'source_unit_index':{'rows':units},'output':{'fps':rate},'native_scene_index':{'choices':choices},'full_narration_frames':span}
    routes=timing_options(req,following_frames=sum(s['durationFrames'] for s in segments[ix+1:]))
    for route in routes:
        for row in route:row['endFrame']+=start
    preferred=set(segment.get('preferredScenes',[]))
    conflicts=[c for c in rows[ix].get('candidates',[]) if c.get('sceneId') in preferred]
    window={'revision':cache[0],'segment_id':segment['id'],'index':ix,'start_frame':start,'end_frame':start+span,
            'first':refs[0],'last':refs[-1],'range_choices':routes,'preferred_conflicts':conflicts,
            'preserved_segment_ids':[s['id'] for i,s in enumerate(segments) if i!=ix],
            'instruction':'Submit {"replace_segment":{"revision":revision,"id":segment_id,"segments":[...]}}. Keep the exact source range. Use absolute endFrame in compact ownershipRefs. Each proposed range needs its native intent, display fields, phases and anchor roles. All native checks and seams run again.'}
    session._segment_window_key=cache;session._segment_window=window
    return window


def apply_patch_to_plan(session, patch, window):
    if not window or not isinstance(patch,dict) or (patch.get('id'),patch.get('revision'))!=(window['segment_id'],window['revision']):
        raise MediaFailure('motion_parameter_revision_required','请刷新当前镜头的纠错范围，再提交修订。')
    values=deepcopy(session.state['authored_parameters'])
    incoming=patch.get('segments')
    if not isinstance(incoming,list) or not 1<=len(incoming)<=32:
        raise MediaFailure('motion_parameters_invalid','需要提供这个范围内的替换镜头。')
    incoming=deepcopy(incoming)
    old=session.state['parameters']['parameters']['brief']['segments'][window['index']]
    ids=old['ownershipRefs'];cursor=0
    for row in incoming:
        refs=row.get('ownershipRefs') if isinstance(row,dict) else None
        if not isinstance(refs,dict) or cursor>=len(ids) or refs.get('first')!=ids[cursor] or refs.get('last') not in ids[cursor:]:
            raise MediaFailure('motion_parameters_invalid','修订必须连续覆盖原镜头的全部口播，且不能改变相邻镜头。')
        cursor=ids.index(refs['last'],cursor)+1
    if cursor!=len(ids):raise MediaFailure('motion_parameters_invalid','替换镜头未覆盖原口播结尾。')
    incoming[-1]['ownershipRefs']['endFrame']=window['end_frame']
    i=window['index']
    if isinstance(values['brief']['segments'][i]['ownershipRefs'],list):
        # Explicit-array checkpoints carry authored frame durations. Preserve
        # their representation and every neighboring cut on the saved clock.
        start=window['start_frame']
        for row in incoming:
            refs=row['ownershipRefs']
            end=refs.get('endFrame')
            if type(end) is not int or not start<end<=window['end_frame']:
                raise MediaFailure('motion_parameters_invalid','需要给出范围内递增的绝对结束帧。')
            row['ownershipRefs']=ids[ids.index(refs['first']):ids.index(refs['last'])+1]
            row['durationFrames']=end-start
            start=end
    values['brief']['segments'][i:i+1]=incoming
    return values
