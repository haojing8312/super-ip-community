"""Verified, non-destructive reuse of native plan/project outputs."""
from pathlib import Path
import json,re,uuid
from .media_runner import MediaFailure
from .motiongit_session import digest,save,preserve_partial_output


def inventory(instance,target):
    from .edit_execution_revisions import files,contained
    contained(instance,target)
    paths=[target] if target.is_file() else list(files(target)) if target.is_dir() else []
    return {p.relative_to(instance).as_posix():digest(p) for p in paths}


def blocked_report(target):
    candidates=[target] if target.is_file() else [target/'report.json',target/'plan.json',target/'binding-report.json']
    for path in candidates:
        if path.suffix!='.json' or not path.is_file():continue
        try:value=json.loads(path.read_text(encoding='utf-8'))
        except (ValueError,OSError):continue
        if isinstance(value,dict) and (value.get('ready') is False or value.get('status') in {'failed','blocked'}):return True
    return False


def legacy_proof(instance,target,identity,registered,state):
    previous_render=('render' in state.get('completed',[]) or (
        state.get('last_failure',{}).get('phase')=='host_acceptance' and state['last_failure'].get('step')=='render'))
    if not previous_render or blocked_report(target):return False
    candidates=[target] if target.is_file() else [target/'binding-report.json',target/'plan.json']
    for report in candidates:
        if report.suffix!='.json' or not report.is_file():continue
        try:value=json.loads(report.read_text(encoding='utf-8'))
        except (ValueError,OSError):continue
        if isinstance(value,dict) and value.get('inputSHA256')==identity['parameters']:
            observed=inventory(instance,target)
            return bool(observed) and all(registered.get(k)==v for k,v in observed.items())
    return False


def mutable_outputs(instance,names):
    """Persist crash-recovery scope before changing derived substage files."""
    from .edit_execution_revisions import contained
    for name in names:
        path=Path(name)
        if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] in {'inputs','input-assets'}:
            raise ValueError('Protected output scope')
        contained(instance,instance/path)
    marker=instance.parent/'motion-agent-state.json'
    if marker.is_file():
        state=json.loads(marker.read_text(encoding='utf-8'))
        if state.get('instance')==instance.name and state.get('running_step'):
            state['active_outputs']=list(dict.fromkeys([*state.get('active_outputs',[]),*names]));save(marker,state)


def prepared_stage(instance,name,target,identity,produce,registered=None,state=None):
    instance=Path(instance);target=Path(target)
    if not re.fullmatch('[a-z0-9_-]{1,80}',name):raise ValueError('Invalid stage name')
    relative=target.resolve().relative_to(instance.resolve())
    if not relative.parts or relative.parts[0] in {'inputs','input-assets'}:raise ValueError('Protected input')
    from .edit_execution_revisions import contained
    folder=instance/'prepared-stages';contained(instance,folder)
    mutable_outputs(instance,['prepared-stages',relative.as_posix()])
    folder.mkdir(exist_ok=True);receipt=folder/(name+'.json');contained(instance,receipt)
    if receipt.is_file():
        record=json.loads(receipt.read_text(encoding='utf-8'))
        if record['identity']==identity and target.exists():
            current=inventory(instance,target)
            # Later stages may add their own outputs inside the native project.
            # Preparation owns its recorded files, not every future directory entry.
            if any(current.get(path)!=sha for path,sha in record['files'].items()):
                raise MediaFailure('motion_checkpoint_changed','已保存的规划或工程发生变化，原结果已保留。')
            return record.get('result',{'reused':True})
        receipt.rename(receipt.with_name(receipt.name+'.preserved-'+uuid.uuid4().hex))
    if target.exists():
        if legacy_proof(instance,target,identity,registered or {},state or {}):
            save(receipt,{'identity':identity,'files':inventory(instance,target),'adopted_verified_legacy':True})
            return {'reused':True}
        preserve_partial_output(instance,['--out',str(target)])
    result=produce()
    if (isinstance(result,dict) and (result.get('ready') is False or result.get('status') in {'failed','blocked'})) or blocked_report(target):
        raise MediaFailure('motion_parameters_invalid','原生规划或工程尚不可执行，已有资料已保留。',details={'validation':'Native preparation reports blocked; inspect its public report before revising.'})
    observed=inventory(instance,target)
    if not observed:raise MediaFailure('motion_result_invalid','原生准备未产生完整规划或工程，原结果已保留。')
    save(receipt,{'identity':identity,'files':observed,'result':result})
    return result
