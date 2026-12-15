"""Task-owned lifecycle shared by adapters, including work outside the AI session."""
from contextvars import ContextVar
from contextlib import contextmanager
from functools import wraps
import hashlib
import json
from pathlib import Path
import time
import uuid
import shutil

from .media_runner import MediaFailure
from .motiongit_session import save

CURRENT=ContextVar('edit_execution_host',default=None)


class Journal:
    def __init__(self,directory,identity):
        self.path=directory/'edit-host-state.json'
        self.state=json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {
            'schema':'edit-host-execution/1','identity':identity,'history':[],'phases':{}}
        if self.state['identity']!=identity:raise MediaFailure('motion_checkpoint_changed','任务输入发生变化，原任务和结果已保留。')
        if self.state.get('active'):
            self.end('interrupted',{'code':'host_interrupted'})

    def begin(self,name):
        if self.state.get('active')==name:return
        if self.state.get('active'):self.end('succeeded')
        self.state.update(active=name,status='running')
        self.state['phases'][name]={'status':'running','started_at':time.time()}
        self.store()

    def store(self):save(self.path,self.state)

    def end(self,status,error=None):
        name=self.state.get('active')
        if name:
            row={**self.state['phases'][name],'phase':name,'status':status,'finished_at':time.time()}
            if error:row['failure']=error
            self.state['history'].append(row);self.state['phases'][name]=row
        self.state.update(active=None,status=status);self.store()


def phase(name):
    journal=CURRENT.get()
    if journal:journal.begin(name)


@contextmanager
def lease(path):
    """Reuse only this task's outer lease; legacy/direct adapter calls still lock."""
    journal=CURRENT.get()
    if journal is not None and journal.path.parent==Path(path).resolve().parent:
        yield
    else:
        from .feature_updates import _process_lock
        with _process_lock(path):yield


def derived_file(target,identity,produce,validate,receipt_directory=None):
    """Publish only a verified local derivative; keep partial and legacy bytes."""
    from .motiongit_session import digest
    target=Path(target);legacy=target.with_name(target.name+'.prepared.json')
    receipt=legacy
    if receipt_directory is not None:
        directory=Path(receipt_directory)
        from .edit_execution_revisions import contained
        contained(target.parent.parent,directory)
        directory.mkdir(parents=True,exist_ok=True);receipt=directory/(target.name+'.json')
        if not receipt.exists() and legacy.is_file():
            previous=json.loads(legacy.read_text(encoding='utf-8'))
            if previous.get('identity')!=identity or not target.is_file() or digest(target)!=previous.get('sha256'):
                raise MediaFailure('motion_inputs_changed','原素材准备记录无法核验，已保留原文件。')
            save(receipt,previous)
    if target.is_symlink() or receipt.is_symlink():raise MediaFailure('motion_inputs_changed','素材准备路径包含无效链接。')
    if receipt.is_file():
        record=json.loads(receipt.read_text(encoding='utf-8'))
        if record['identity']!=identity or not target.is_file() or digest(target)!=record['sha256']:
            raise MediaFailure('motion_inputs_changed','已保存的素材准备结果发生变化，原文件已保留。')
        return target
    if target.exists():
        try:validate(target)
        except MediaFailure:target.rename(target.with_name(target.name+'.unfinished-'+uuid.uuid4().hex))
        else:
            save(receipt,{'identity':identity,'sha256':digest(target),'adopted_verified_legacy':True});return target
    temporary=target.with_name(target.stem+'.partial-'+uuid.uuid4().hex+target.suffix)
    produce(temporary);validate(temporary)
    from .atomic_json import replace_with_retry
    replace_with_retry(temporary, target)
    save(receipt,{'identity':identity,'sha256':digest(target)})
    return target


def sync_inputs(source,target,registered,stop=None):
    """Complete interrupted copies without replacing any checkpointed input."""
    from .motiongit_session import digest
    target.mkdir(parents=True,exist_ok=True)
    for path in source.rglob('*'):
        if stop is not None and stop.is_set():raise MediaFailure('cancelled','素材准备已停止，原文件保留。')
        if not path.is_file():continue
        if any(marker in path.name for marker in ('.partial-','.unfinished-','.copy-')):continue
        if path.name=='media-clock.json' or path.name.endswith('.prepared.json'):continue
        relative=path.relative_to(source);dest=target/relative
        if path.is_symlink() or dest.is_symlink() or not dest.resolve().is_relative_to(target.resolve()):
            raise MediaFailure('motion_inputs_changed','素材目录包含无效链接。')
        dest.parent.mkdir(parents=True,exist_ok=True)
        if dest.exists():
            if digest(dest)==digest(path):continue
            if ('inputs/'+relative.as_posix()) in registered:
                raise MediaFailure('motion_inputs_changed','已冻结的素材发生变化。')
            dest.rename(dest.with_name(dest.name+'.unfinished-'+uuid.uuid4().hex))
        temporary=dest.with_name(dest.name+'.copy-'+uuid.uuid4().hex)
        with path.open('rb') as incoming,temporary.open('xb') as outgoing:
            for chunk in iter(lambda:incoming.read(1024*1024),b''):
                if stop is not None and stop.is_set():raise MediaFailure('cancelled','素材准备已停止，原文件保留。')
                outgoing.write(chunk)
        shutil.copystat(path,temporary)
        if digest(temporary)!=digest(path):raise MediaFailure('asset_changed','素材复制期间发生变化。')
        from .atomic_json import replace_with_retry
        replace_with_retry(temporary, dest)


def tracked(adapter):
    def decorate(function):
        @wraps(function)
        def run(app,user,job,directory,stop,*args,**kwargs):
            from .feature_updates import _process_lock
            from .feature_trust import FeatureError
            directory=Path(directory).resolve();directory.mkdir(parents=True,exist_ok=True)
            current=CURRENT.get()
            if current is not None and current.path.parent==directory:
                return function(app,user,job,directory,stop,*args,**kwargs)
            try:
                with _process_lock(directory/'motion-execution.lock'):
                    identity=hashlib.sha256(json.dumps({'owner':str(user),'task':job['id'],'adapter':adapter,
                        'effect':job.get('effect_id'),'revision':job.get('effect_revision'),
                        'inputs':job['_runner_inputs']},sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()
                    journal=Journal(directory,identity);token=CURRENT.set(journal)
                    try:
                        phase('preparation')
                        result=function(app,user,job,directory,stop,*args,**kwargs)
                        journal.end('succeeded');return result
                    except BaseException as error:
                        from .edit_execution_errors import failure_facts
                        if isinstance(error,MediaFailure):
                            detail=failure_facts(journal.state.get('active'),error)
                            error.details.setdefault('execution_error',detail)
                            error.details.setdefault('host_phase',journal.state.get('active'))
                        else:detail={'code':'host_failed','type':type(error).__name__}
                        journal.end('cancelled' if getattr(error,'code',None)=='cancelled' else 'failed',detail)
                        raise
                    finally:CURRENT.reset(token)
            except FeatureError as error:
                raise MediaFailure('motion_prepare_busy','原任务仍在执行，请等待当前操作完成。') from error
        return run
    return decorate


def run_phases(app,user,job,directory,controller,run_agent,parent_stop,session_current,*,host_after_parameters=False):
    """Separate model authoring from host execution at the adapter's declared boundary.

    Keep the same revision ledger and enforce its budgets for semantic failures.
    Creating a new stop scope does not reset user cancellation or any counters.
    """
    from .motiongit_agent import Stop
    all_steps=list(controller.steps)
    split=all_steps.index('render') if 'render' in all_steps else len(all_steps)
    if host_after_parameters:
        controller.reconcile_saved_plan()
        controller.refresh_host_bindings()
        split=all_steps.index('parameters')+1
    authoring=all_steps[:split];tail=all_steps[split:]
    contract='edit-host-execution/3'
    upgrade_probe=(controller.state.get('host_contract')!=contract
                   and controller.last_failure.get('step')=='render'
                   and 'render' in tail
                   and all(s in controller.state['completed'] for s in authoring))
    controller.request['host_final_steps']=tail
    controller.task_owned_operations=True
    if host_after_parameters:
        controller.request['execution_ownership']='Submit parameters and finish. The host runs plan, reviews, preparation and render. When parameter_correction_required=true, inspect the rejected revision and submit a changed candidate; an unchanged submission or validation alone cannot finish.'
    def repairable():
        from .edit_recovery_policy import unknown_parameter_probe
        if (host_after_parameters and controller.last_failure.get('step')=='render'
                and 'review_preview' in controller.state['completed']
                and controller.last_failure.get('code') in {
                    'runtime_failed','motion_tool_failed','motion_result_invalid','motion_export_locked'}):
            # A reviewed project with an unexplained exporter exit provides no
            # evidence that changing creative parameters would resolve it.
            return False
        observed=any(isinstance(row,dict) and isinstance(row.get('message'),str)
                     and row['message'].strip() not in {'','RUNTIME_FAILED'}
                     for row in controller.last_failure.get('error',{}).get('errors',[]))
        return controller.can_revise_parameters() or (
            observed and unknown_parameter_probe(controller.last_failure)
            and controller.unknown_revisions<controller.unknown_limit
            and controller.candidate_checks<controller.candidate_limit
            and controller.failures<controller.operation_failure_limit
            and controller.remaining_parameter_revisions()>0)
    if not getattr(controller,'execution_prompt',None):
        from .ai_policies import render_policy
        controller.execution_prompt=str(render_policy('motiongit-agent.run.1',None,{}))+(
            '\n本次只执行get_context.steps列出的代理阶段，完成后调用finish交给宿主。'
            'host_final_steps中的导出和检查由宿主独立完成，不能越过工具步骤或提前宣称成片成功。')
    if host_after_parameters:
        controller.execution_prompt+='\n方案提交成功后调用finish。原生规划、审核、素材准备和导出由宿主持有。若要求纠错，必须实际提交修改后通过校验的新方案。'
        controller.execution_prompt+=' 如 get_context 提供 segment_repair，读取这一节，优先通过 submit_parameters 的 replace_segment 只替换失败段；已通过的段和原文由宿主保留。'
    def record_handoff(action,next_step):
        if not host_after_parameters:return
        controller.state.setdefault('host_handoffs',[]).append({
            'at':time.time(),'action':action,'next_step':next_step,'completed':list(controller.state['completed']),
            'committed_revision':controller.state.get('committed_revision'),
            'previous_error':controller.last_failure.get('code')})
        controller.store()
    while True:
        controller.stop=Stop(parent_stop,session_current);controller.runtime.stop=controller.stop
        controller.steps=authoring;controller.finished=False
        repair=controller.last_failure.get('step') in tail and repairable() and not upgrade_probe
        if (host_after_parameters and controller.last_failure.get('step') in tail and not repair
                and not upgrade_probe and controller.last_failure.get('code') in
                {'motion_parameters_invalid','motion_review_failed','motion_plan_rejected'}):
            f=controller.last_failure
            raise MediaFailure(f['code'],f['message'],details=f)
        if any(s not in controller.state['completed'] for s in authoring) or repair:
            before=controller.state.get('committed_revision')
            controller.force_parameter_repair=repair
            record_handoff('revise_parameters' if repair else 'author_parameters','parameters')
            phase('authoring')
            try:run_agent(app,user,job,directory,controller)
            except MediaFailure as error:
                disconnected=error.code in {'motion_agent_incomplete','studio_tools_timeout','studio_tools_unavailable','studio_agent_failed'}
                if disconnected and controller.last_failure:
                    failure=controller.last_failure
                    raise MediaFailure(failure['code'],failure['message'],details=failure) from error
                if not (disconnected and not controller.last_failure and all(s in controller.state['completed'] for s in authoring)):
                    if disconnected:
                        error.details.update(completed=list(controller.state['completed']),
                            next_step=next((s for s in all_steps if s not in controller.state['completed']),None),
                            committed_revision=controller.state.get('committed_revision'))
                    raise
                controller.state.setdefault('agent_disconnects',[]).append({'code':error.code,'recovered_by':'host_handoff','at':time.time()})
                controller.store()
            if repair and (controller.last_failure or controller.state.get('committed_revision')==before):
                failure=controller.last_failure
                detail={**failure,'resume_blocker':'corrected_revision_not_committed','revision_before':before,
                        'revision_after':controller.state.get('committed_revision'),'next_action':'submit_parameters'}
                raise MediaFailure(failure.get('code','motion_parameter_revision_required'),
                                   failure.get('message','需要提交修正后的方案，原工程已保留。'),details=detail)
        controller.force_parameter_repair=False
        controller.stop=Stop(parent_stop,session_current);controller.runtime.stop=controller.stop
        controller.steps=all_steps;controller.finished=False;controller.check()
        if upgrade_probe:
            controller.state.setdefault('host_migrations',[]).append({'from':controller.state.get('host_contract'),
                'to':contract,'mode':'one_native_probe','failure':controller.last_failure.get('execution_error',{}).get('fingerprint')})
            upgrade_probe=False
        controller.state['host_contract']=contract
        controller.state['finalization_owner']='host';controller.store()
        record_handoff('host_continue',next((s for s in tail if s not in controller.state['completed']),'acceptance'))
        try:
            for step in tail:
                if step not in controller.state['completed']:
                    if host_after_parameters and step=='render' and 'review_preview' in controller.state['completed']:
                        from .motiongit_export_lock import prepare_export
                        prepare_export(controller)
                    phase(step);controller.perform({'action':'execute','step':step})
            controller.perform({'action':'finish'});phase('acceptance');return controller
        except MediaFailure as error:
            if controller.last_failure.get('step') in tail and repairable():
                journal=CURRENT.get()
                if journal:
                    from .edit_execution_errors import failure_facts
                    journal.end('failed',failure_facts(controller.last_failure['step'],error))
                continue
            raise


def reject_cached_output(directory,identity,receipt,error,stop,extra_outputs=()):
    """Revoke only a disproven derived movie, retaining old receipt and bytes."""
    from types import SimpleNamespace
    from .motiongit_session import Session,instance_for
    from .edit_execution_state import reject_render
    runtime=SimpleNamespace(stop=stop,call=lambda *a,**kw:None)
    instance=instance_for(directory,identity,runtime)
    controller=Session(directory,identity,runtime,instance,{},None,[],None,lambda *a:None,stop)
    if receipt.exists():receipt.rename(receipt.with_name(receipt.name+'.rejected-'+uuid.uuid4().hex))
    reject_render(controller,error,extra_outputs)
