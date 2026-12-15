"""Host acceptance is distinct from a subprocess completing its render step."""
from contextlib import contextmanager
from pathlib import Path
import json
import re
import uuid

from .media_runner import MediaFailure


def blocked_plan_error(response,instance=None,original=None):
    """A completed native command can still explicitly report an infeasible plan."""
    report=None
    if instance is not None:
        from .motiongit_session import report_path
        from .edit_task_support import safe_path
        path=report_path(instance,'plan_report')
        if safe_path(instance,path) and path.is_file() and path.stat().st_size<=4*1024*1024:
            try:
                report_bytes=path.read_bytes()
                report=json.loads(report_bytes.decode('utf-8'))
            except (OSError,ValueError):pass
        if isinstance(report,dict) and (report.get('ready') is False or report.get('status')=='blocked'):
            response=report
    if not isinstance(response,dict) or not (response.get('ready') is False or response.get('status')=='blocked'):
        return None
    # Some native recipes nest the real candidate ledger under native_contract.
    # Keep the complete outer report for replay and read the matching segment
    # results for repair. The outer segments describe planned output geometry.
    ledger=response.get('native_contract')
    if not isinstance(ledger,dict) or ledger.get('ready') is not False:ledger=response
    from .diagnostics.error_details import redact_error
    reasons=[];segments=[]
    preferred={}
    if instance is not None:
        parameters=instance/'parameters.json'
        if safe_path(instance,parameters) and parameters.is_file() and parameters.stat().st_size<=4*1024*1024:
            try:
                authored=json.loads(parameters.read_bytes()).get('brief',{}).get('segments',[])
                preferred={row['id']:row['preferredScenes'] for row in authored if isinstance(row,dict)
                           and isinstance(row.get('id'),str) and isinstance(row.get('preferredScenes'),list)}
            except (ValueError,OSError,AttributeError):
                pass
    for index,segment in enumerate(ledger.get('segments',[])):
        if not isinstance(segment,dict):continue
        candidates=[]
        for candidate in segment.get('candidates',[]):
            if not isinstance(candidate,dict):continue
            # The native planner keeps a usable but incomplete candidate under
            # "missing". Dropping it sends the model to a rejected alternative.
            missing=[redact_error(value[:300]) for value in candidate.get('missing',[]) if isinstance(value,str)]
            candidate_reasons=['Missing binding: '+value for value in missing]
            for reason in candidate.get('reasons',[]):
                if isinstance(reason,str):
                    # Preserve a bounded technical enum without treating its
                    # quotes as arbitrary user text in the diagnostic redactor.
                    match=re.fullmatch(r"intent '([a-z][a-z0-9:_-]{0,80})' is not supported",reason)
                    clean=redact_error('intent='+match[1]+' is not supported' if match else reason[:300])
                    candidate_reasons.append(clean)
                    if clean not in reasons:reasons.append(clean)
            if candidate_reasons:
                row={'scene':candidate.get('sceneId'),'reasons':candidate_reasons[:8]}
                if candidate.get('status')=='needs-binding':row['status']='needs-binding'
                candidates.append(row)
        if candidates and not any(isinstance(c,dict) and c.get('status')=='ready' for c in segment.get('candidates',[])):
            selected=preferred.get(segment.get('segmentId'),[])
            candidates.sort(key=lambda c:(c.get('scene') not in selected,c.get('status')!='needs-binding',len(c['reasons'])))
            segments.append({'index':index,'segment':segment.get('segmentId'),'candidates':candidates[:5]})
    details=dict(original.details) if original is not None else {}
    for field in ('step','code','message','phase','execution_error'):details.pop(field,None)
    if original is not None:details['secondary_validation']=details.get('validation','')
    details.update(report='plan_report',reasons=reasons[:16],validation='Native plan blocked: '+(
        '; '.join(reasons[:16])[:2000] or 'read plan_report for the actual semantic, duration and dependency constraints.'))
    details.update(segment_conflicts=segments[:8],affected_segments=len(segments),
                   tool='submit_parameters',next_action='Read plan_report for every candidate. Revise the affected segments and submit.')
    if segments:
        first=segments[0];candidate=first['candidates'][0]
        details['validation']=f"Segment {first['index']+1} ({first['segment']}), candidate {candidate['scene']}: "+'; '.join(candidate['reasons'])[:1200]+'. '+details['validation'][:800]
    else:
        global_conflicts={k:ledger[k] for k in ('problems','blocking','missing','seamRejections','reason') if ledger.get(k)}
        if global_conflicts:
            details['validation']='Native plan blocked: '+redact_error(json.dumps(global_conflicts,ensure_ascii=False))[:1800]
        elif details.get('secondary_validation') and not reasons:
            details['validation']=details['secondary_validation']
    if instance is not None:
        import hashlib
        from .edit_execution_revisions import contained
        from .motiongit_session import digest
        raw=report_bytes if response is report else json.dumps(response,ensure_ascii=False).encode()
        signature=hashlib.sha256(raw).hexdigest()
        if response is report:details['primary_report_sha256']=signature
        details['failure_report']='planning-failures/'+signature+'.json'
        folder=instance.parent/'planning-failures'
        contained(instance.parent,folder)
        folder.mkdir(exist_ok=True)
        target=folder/(signature+'.json')
        contained(instance.parent,target)
        if not target.exists():
            with target.open('xb') as stream:stream.write(raw)
        elif digest(target)!=signature:
            raise MediaFailure('motion_checkpoint_changed','已保存的规划故障报告发生变化。')
    # Native feasibility is parameter/semantic validation. Actual content and
    # visual reviewer rejections keep their independent review budget.
    message=('第'+str(segments[0]['index']+1)+'段与当前可选镜头不匹配，需要调整这一段的剪辑方案。'
             if segments else '模板镜头规划尚无可执行方案，请根据规划报告调整后继续。')
    return MediaFailure('motion_parameters_invalid',message,details=details)


@contextmanager
def host_acceptance(controller):
    try:
        yield
    except MediaFailure as error:
        # A timeout or unavailable checker is not proof that a movie is bad.
        if error.code in {'invalid_output','invalid_asset','motion_frame_mismatch','edit_output_coverage'}:
            reject_render(controller,error)
        raise
    else:
        controller.state['host_accepted']=True
        controller.checkpoint()


def reject_render(controller,error,extra_outputs=()):
    from .motiongit_session import digest
    from .edit_execution_errors import failure_facts
    if 'render' not in controller.state['completed']:return
    instance=controller.instance.resolve()
    names={'output.mp4','output-retry.mp4','final.mp4','legacy-output.mp4'}
    for name in extra_outputs:
        p=Path(name)
        if p.is_absolute() or '..' in p.parts or not p.parts or p.parts[0]!='out':
            raise MediaFailure('motion_output_invalid','成片退回范围无效，原文件已保留。')
        names.add(p.as_posix())
    response=controller.state.get('results',{}).get('render',{})
    if isinstance(response,dict):
        for key in ('output','video'):
            value=response.get(key)
            if not isinstance(value,str):continue
            p=Path(value)
            if not p.is_absolute():p=instance/p
            if p.resolve().is_relative_to(instance):
                relative=p.resolve().relative_to(instance)
                if len(relative.parts)==1 or relative.parts[0].startswith('render-'):names.add(relative.as_posix())
    # Check accepted inputs before changing the registry. Never bless an
    # unrelated source/preview modification while rejecting a generated movie.
    for name,expected in controller.state.get('artifacts',{}).items():
        if name in names:continue
        p=instance/name
        if p.is_symlink() or not p.resolve().is_relative_to(instance) or not p.is_file() or digest(p)!=expected:
            raise MediaFailure('motion_checkpoint_changed','完整性检查期间原工程发生变化，已有资料已保留。')
    for name in names:
        p=instance/name
        if p.is_symlink() or not p.resolve().is_relative_to(instance):
            raise MediaFailure('motion_checkpoint_changed','成片输出包含无法核验的链接，已有资料已保留。')
    controller.failures+=1;controller.total_failures+=1
    failure={'step':'render','phase':'host_acceptance','code':error.code,'message':error.message,**error.details,
             'execution_error':failure_facts('render',error,controller.state.get('authored_parameters'))}
    controller.last_failure=failure;controller.state['last_failure']=failure
    controller.state.setdefault('failure_history',[]).append(failure)
    controller.state['completed']=[step for step in controller.state['completed'] if step not in {'render','check'}]
    controller.state.get('results',{}).pop('render',None)
    controller.state.get('results',{}).pop('check',None)
    controller.state['host_accepted']=False
    controller.state.update(running_step='host_acceptance',active_outputs=sorted(names))
    controller.store()  # Crash-safe rename intent; originals and successful upstream stages stay.
    for name in names:
        p=instance/name
        if p.is_file():p.rename(p.with_name(p.name+'.rejected-'+uuid.uuid4().hex[:12]))
    controller.checkpoint()
    controller.state['running_step']=None;controller.state.pop('active_outputs',None);controller.store()
