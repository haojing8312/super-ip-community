"""Persisted template stages, bounded recovery and original-input checkpoints."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import time
import uuid

from .media_runner import MediaFailure
from .edit_execution_tools import ExecutionTools

STATE = 'motion-agent-state.json'
MAX_RECOVERIES = 2
MAX_PARAMETER_VALIDATION_REPAIRS = 2
MAX_CONTENT_REVIEW_REVISIONS = 2
MAX_PARAMETER_REVISIONS = MAX_PARAMETER_VALIDATION_REPAIRS + MAX_CONTENT_REVIEW_REVISIONS
MAX_OPERATION_FAILURES = 6
REPORTS = {'plan_report': 'plan/report.json', 'plan_review': 'plan/review.json', 'preview_review': 'project/preview.json',
           'legacy_plan':'legacy-plan.json','media_preparation':'presenter-normalized.json',
           'caption_partition':'caption-partition-words-v2.json','render_clock':'native-render-clock-v2.json',
           'native_capabilities':'plan/capabilities.json'}
REPORT_ALTERNATIVES = {'plan_report': 'plan/plan.json', 'preview_review': 'project/preview-review.json'}


def report_path(instance,name):
    path=instance/REPORTS[name]
    if name=='legacy_plan' and path.is_dir():
        return next((path/p for p in ('plan.json','report.json') if (path/p).is_file()),path/'report.json')
    if not path.exists() and name in REPORT_ALTERNATIVES:path=instance/REPORT_ALTERNATIVES[name]
    extension={'plan_report':'plan/host-plan.json','plan_review':'plan/host-plan.json','preview_review':'stills/preview-review.json'}
    return instance/extension[name] if not path.exists() and name in extension and (instance/extension[name]).is_file() else path


def is_motion_job(job):
    identifier = (job.get('effect_id') or job.get('_runner_inputs', {}).get('effect_id')
                  or job.get('inputs', {}).get('options', {}).get('effect_id') or '')
    return (isinstance(identifier, str) and identifier.startswith('tpl.motiongit-')
            and job.get('kind', 'edit') == 'edit' and job.get('execution') != 'cloud')


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def save(path, value):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    from .atomic_json import replace_with_retry
    replace_with_retry(temporary, path)


def preserve_partial_output(instance, args):
    """An unfinished operation may leave --out behind. Keep it, then retry cleanly."""
    from .edit_task_support import safe_path
    args = [str(arg) for arg in args]
    if '--out' not in args:
        return
    index = args.index('--out') + 1
    if index >= len(args):
        raise MediaFailure('motion_output_invalid', '模板输出参数不完整。')
    target = Path(args[index])
    if not target.is_absolute():
        target = instance / target
    if (target.resolve() == instance.resolve() or not safe_path(instance, target)
            or target.resolve().relative_to(instance.resolve()).parts[0] in {'inputs', 'input-assets'}
            or target.name in {'parameters.json', 'voice.wav', 'source.mp4', 'inputs.json'}):
        raise MediaFailure('motion_output_invalid', '模板输出位置与原素材冲突，已停止本次操作。')
    if target.exists():
        marker = instance.parent / STATE
        if marker.is_file():
            record = json.loads(marker.read_text(encoding='utf-8'))
            if record.get('instance') == instance.name and record.get('running_step'):
                relative = target.resolve().relative_to(instance.resolve()).as_posix()
                record['active_outputs'] = list(dict.fromkeys([*record.get('active_outputs', []), relative]))
                save(marker, record)
        target.rename(target.with_name(target.name + '.unfinished-' + uuid.uuid4().hex[:12]))


def instance_for(directory, identity, runtime):
    from .edit_execution_revisions import recover
    recover(directory,identity)
    path = directory / STATE
    if path.is_file():
        state = json.loads(path.read_text(encoding='utf-8'))
        name = state.get('instance', '')
        instance = directory / name
        if (state.get('identity') != identity or Path(name).name != name or not name.startswith('instance-')
                or instance.is_symlink() or not instance.is_dir() or instance.resolve().parent != directory.resolve()):
            raise MediaFailure('motion_checkpoint_changed', '模板工程与原任务不一致，请保留故障资料后重新剪辑。')
        mutable = state.get('active_outputs', []) if state.get('running_step') else []
        if (not isinstance(mutable, list) or any(not isinstance(p, str) or Path(p).is_absolute()
                or '..' in Path(p).parts or p in ('', '.') for p in mutable)):
            raise MediaFailure('motion_checkpoint_changed', '模板恢复记录无效，请保留故障资料。')
        from .motiongit_export_lock import EXPORT_LOCK
        for relative, expected in state.get('artifacts', {}).items():
            if relative == EXPORT_LOCK:
                # Old checkpoints included the exporter's transient PID file.
                # It is checked for ownership at export, independently of assets.
                continue
            if any(relative == p or relative.startswith(p + '/') for p in mutable):
                continue
            file = instance / relative
            if (file.is_symlink() or not file.resolve().is_relative_to(instance.resolve())
                    or not file.is_file() or digest(file) != expected):
                raise MediaFailure('motion_checkpoint_changed', '已保存的模板工程发生变化，原任务恢复已停止。')
        return instance
    instance = directory / ('instance-' + uuid.uuid4().hex[:12])
    runtime.call('new', instance=instance)
    save(path, {'schema': 1, 'identity': identity, 'instance': instance.name,
                'completed': [], 'artifacts': {}, 'attempts': [], 'recoveries': [], 'parameters': None})
    return instance


class Session(ExecutionTools):
    def __init__(self, directory, identity, runtime, instance, request, validate, steps, execute, progress, stop,
                 session_current=lambda: True):
        from .motiongit_agent import Stop
        self.directory, self.identity, self.runtime, self.instance = directory, identity, runtime, instance
        self.request, self.validate, self.steps, self.execute = request, validate, list(steps), execute
        self.progress, self.stop = progress, Stop(stop, session_current)
        self.path = directory / STATE
        self.state = json.loads(self.path.read_text(encoding='utf-8'))
        self.state.setdefault('results', {})
        self.last_failure = self.state.get('last_failure') or {}
        if self.last_failure and not self.last_failure.get('execution_error'):
            from .edit_execution_errors import failure_facts
            self.last_failure=deepcopy(self.last_failure)
            legacy=MediaFailure(self.last_failure.get('code','runtime_failed'),self.last_failure.get('message',''),details=self.last_failure)
            self.last_failure['execution_error']=failure_facts(self.last_failure.get('step'),legacy,self.state.get('authored_parameters'))
            self.last_failure['execution_error']['reprojected_legacy_record']=True
            self.state['last_failure']=self.last_failure
        self.finished = False
        counters=self.state.get('execution_counters',{})
        self.recovery_count = counters.get('recoveries',0)
        self.revision_count = counters.get('revisions',0)
        self.revision_counts = dict(counters.get('revision_counts',{}))
        self.unknown_revisions=counters.get('unknown_revisions',0)
        self.inspected_fingerprint=None
        self.failures = counters.get('failures',0) if self.identity.startswith('v2:') else 0
        self.total_failures=counters.get('failed_operations_total',counters.get('failures',0))
        self.read_ranges = {}
        self.environment_probe=False
        self.document_reader=None
        self.source_timing_evidence=getattr(validate,'source_timing_evidence',None)
        self.generation=self.state.get('generation',0)
        self.candidate_checks=counters.get('candidate_checks',0) if self.identity.startswith('v2:') else 0
        self.image_inspections=counters.get('image_inspections',0)
        mapping=lambda value:value if isinstance(value,dict) else {}
        old=mapping(mapping(self.state.get('parameters')).get('parameters'))
        bound=mapping(request.get('host_bound_fields'))
        if old and 'render' not in self.state['completed']:
            if (mapping(old.get('media')).get('talk')=='source.mp4' and
                    mapping(bound.get('media')).get('talk')=='source-tail-aligned.mp4'):
                self.state['host_bindings_stale']=True
            if bound.get('layout') and old.get('layout')!=bound['layout']:
                self.state['host_bindings_stale']=True
            if (mapping(old.get('media')).get('subtitles')=='subtitles.srt' and
                    mapping(bound.get('media')).get('subtitles')=='subtitles-words-v2.srt'):
                self.state['host_bindings_stale']=True
                self.state['caption_bindings_stale']=True
            narration=mapping(bound.get('narration'))
            saved_voice=mapping(old.get('narration'))
            if (narration.get('source') and narration.get('source')==saved_voice.get('source') and
                    any(narration.get(k)!=saved_voice.get(k) for k in ('sourceDuration','srt'))):
                self.state['host_bindings_stale']=True
            if 'durationSeconds' in bound and old.get('durationSeconds')!=bound['durationSeconds']:
                self.state['host_bindings_stale']=True
        if self.last_failure.get('code')=='runtime_failed':
            # A previous installation may have filed an explicit native
            # validation error as an unknown process exit. On continuation,
            # classify the retained log with the current host's resolver.
            from .edit_execution_errors import native_parameter_reason,failure_facts
            from .edit_task_support import safe_path
            logfile=self.last_failure.get('native_log')
            if isinstance(logfile,str):
                path=directory/logfile
                if path.suffix=='.log' and safe_path(directory,path) and path.is_file():
                    with path.open('rb') as stream:
                        first=stream.read(65536);stream.seek(max(len(first),path.stat().st_size-65536))
                        raw=(first+b'\n'+stream.read(65536)).decode('utf8',errors='replace')
                        reason=native_parameter_reason(raw)
                    from .edit_execution_errors import encoder_pipe_closed
                    encoder_error=self.last_failure.get('step')=='render' and encoder_pipe_closed(raw)
                    if reason or encoder_error:
                        updated={**self.last_failure,'code':'render_encoder_disconnected' if encoder_error else 'motion_parameters_invalid','validation':reason,
                                 'original_code':'runtime_failed'}
                        error=MediaFailure(updated['code'],updated['message'],details=updated)
                        updated['execution_error']=failure_facts(updated['step'],error,self.state.get('authored_parameters'))
                        self.last_failure=updated
                        self.state['last_failure']=updated
        previous=mapping(mapping(old.get('media')).get('presenter'))
        current=mapping(mapping(bound.get('media')).get('presenter'))
        if previous.get('file')=='source.mp4' and current.get('file')=='source-normalized.mp4':
            self.state['host_bindings_stale']=True
        old_captions=mapping(old.get('timeline',old)).get('captions')
        new_captions=mapping(bound.get('timeline',bound)).get('captions')
        if (request.get('caption_partition')=='measured-word-boundaries' and isinstance(old_captions,list) and old_captions
                and isinstance(new_captions,list) and new_captions
                and all(isinstance(x,dict) and isinstance(x.get('text'),str) for x in old_captions+new_captions)
                and old_captions!=new_captions
                and ''.join(x['text'] for x in old_captions)==''.join(x['text'] for x in new_captions)):
            self.state['host_bindings_stale']=True
            self.state['caption_bindings_stale']=True
        segments=mapping(old.get('brief')).get('segments')
        if (isinstance(segments,list) and segments and mapping(bound.get('brief')).get('contentEvidence')
                and all(type(s.get('durationFrames')) is int for s in segments)
                and sum(s['durationFrames'] for s in segments)!=request.get('full_narration_frames')):
            self.state['host_bindings_stale']=True
            self.state['frame_clock_stale']=True

    def check(self):
        if self.stop.is_set():
            raise MediaFailure('cancelled', '剪辑已停止，已有工程和素材保留。')

    def reconcile_saved_plan(self):
        self.check()
        # Earlier executors accepted exit-0 plans even when their typed result
        # explicitly said blocked. Reconcile that saved state before the agent
        # sees frozen parameters; keep the exact report and all earlier history.
        from .edit_execution_state import blocked_plan_error
        blocked=blocked_plan_error(self.state.get('results',{}).get('plan'))
        from .edit_task_support import safe_path
        path=report_path(self.instance,'plan_report')
        saved_report=(safe_path(self.instance,path) and path.is_file()
                      and self.state.get('artifacts',{}).get(path.relative_to(self.instance).as_posix())==digest(path))
        reproject=(self.last_failure.get('step')=='plan'
                   and self.last_failure.get('code') in {'motion_parameters_invalid','motion_plan_rejected'} and saved_report
                   and self.last_failure.get('primary_report_sha256')!=self.state['artifacts'].get(path.relative_to(self.instance).as_posix()))
        if reproject:
            original=MediaFailure(self.last_failure['code'],self.last_failure['message'],details=self.last_failure)
            blocked=blocked_plan_error(None,self.instance,original)
        if (blocked and ('plan' in self.state['completed'] or reproject)
                and not any(s in self.state['completed'] for s in ('review_plan','prepare','preview','render'))):
            from .edit_execution_errors import failure_facts
            self.last_failure={'step':'plan','phase':'recovered_plan_status','code':blocked.code,'message':blocked.message,
                               **blocked.details,'execution_error':failure_facts('plan',blocked,self.state.get('authored_parameters'))}
            self.state['last_failure']=self.last_failure
            if reproject:
                self.last_failure['phase']='recovered_primary_plan_failure'
                self.state.setdefault('failure_evidence_revisions',[]).append(deepcopy(self.last_failure))
            else:
                self.state.setdefault('failure_history',[]).append(deepcopy(self.last_failure))
                self.failures+=1;self.total_failures+=1
            if 'plan' in self.state['completed']:self.state['completed'].remove('plan')
            self.store()

    def begin_attempt(self):
        self.reconcile_saved_plan()
        attempt = len(self.state['attempts']) + 1
        self.state['attempts'].append({'number': attempt, 'started_at': time.time()})
        # An explicit new attempt may follow a user fixing network or permissions.
        # Keep prior failure evidence, but allow one fresh probe of the same step.
        self.state['attempts'][-1]['previous_failure'] = deepcopy(self.last_failure)
        self.environment_probe=bool(self.last_failure.get('dependency'))
        self.store()
        return attempt

    def store(self):
        current=json.loads(self.path.read_text(encoding='utf-8'))
        if current.get('generation',0)!=self.generation:
            self.stop.local.set()
            raise MediaFailure('motion_checkpoint_changed','任务进度已被其他操作更新，请重新读取后继续。')
        self.generation+=1
        self.state['generation']=self.generation
        self.state['execution_counters']={'recoveries':self.recovery_count,'revisions':self.revision_count,
                                          'revision_counts':dict(self.revision_counts),'failures':self.failures,
                                          'candidate_checks':self.candidate_checks,'unknown_revisions':self.unknown_revisions}
        self.state['execution_counters']['failed_operations_total']=max(self.total_failures,self.failures)
        self.state['execution_counters']['image_inspections']=self.image_inspections
        save(self.path, self.state)
        from .diagnostics.error_details import motion_diagnostics
        failure = self.state.get('last_failure') or {}
        save(self.directory / 'motion-runtime-diagnostics.json', motion_diagnostics({
            'attempt_count': len(self.state['attempts']), 'completed_count': len(self.state['completed']),
            'recovery_count': len(self.state['recoveries']), 'recoveries': self.state['recoveries'],
            'dependency': failure.get('dependency'), 'code': failure.get('code'),
            'failure_history':self.state.get('failure_history',[]),
            'failure_evidence_revisions':self.state.get('failure_evidence_revisions',[])}))

    def remaining_parameter_revisions(self):
        if self.failures >= self.operation_failure_limit:
            return 0
        from .edit_recovery_policy import unknown_parameter_probe
        if self.last_failure.get('code') == 'motion_parameters_invalid' or self.state.get('caption_bindings_stale') or unknown_parameter_probe(self.last_failure):
            remaining = self.parameter_limit - sum(self.revision_counts.get(step,0) for step in ('parameters','plan','prepare','preview','render'))
        else:
            remaining = self.review_limit - sum(self.revision_counts.get(step, 0) for step in ('review_plan', 'review_preview'))
        return max(0, min(self.total_revision_limit - self.revision_count, remaining))

    @property
    def parameter_limit(self):
        return self.state.get('budget_ceilings',{}).get('parameters',4 if self.identity.startswith('v2:') else MAX_PARAMETER_VALIDATION_REPAIRS)

    @property
    def review_limit(self):
        return self.state.get('budget_ceilings',{}).get('review',MAX_CONTENT_REVIEW_REVISIONS)

    @property
    def total_revision_limit(self):
        return self.state.get('budget_ceilings',{}).get('total',self.parameter_limit+self.review_limit)

    @property
    def operation_failure_limit(self):
        return self.state.get('budget_ceilings',{}).get('operations',10 if self.identity.startswith('v2:') else MAX_OPERATION_FAILURES)

    @property
    def recovery_limit(self):return self.state.get('budget_ceilings',{}).get('recoveries',MAX_RECOVERIES)

    @property
    def unknown_limit(self):return self.state.get('budget_ceilings',{}).get('unknown',1)

    @property
    def candidate_limit(self):return self.state.get('budget_ceilings',{}).get('candidates',12)

    @property
    def image_limit(self):return self.state.get('budget_ceilings',{}).get('images',2)

    def apply_continuation(self,nonce):
        """Only the authenticated business controller supplies this nonce, never MCP."""
        if nonce is None:return False
        import re
        if not isinstance(nonce,str) or not re.fullmatch('[a-f0-9]{32}',nonce):
            raise MediaFailure('motion_checkpoint_changed','继续剪辑的操作记录无效。')
        self.check()
        grants=self.state.setdefault('continuation_grants',[])
        if nonce in grants:return False
        parameter_used=sum(v for k,v in self.revision_counts.items() if k not in {'review_plan','review_preview'})
        review_used=sum(self.revision_counts.get(k,0) for k in ('review_plan','review_preview'))
        base_parameters=4 if self.identity.startswith('v2:') else MAX_PARAMETER_VALIDATION_REPAIRS
        previous={'parameters':self.parameter_limit,'review':self.review_limit,'total':self.total_revision_limit,
                  'operations':self.operation_failure_limit,'recoveries':self.recovery_limit,
                  'unknown':self.unknown_limit,'candidates':self.candidate_limit,'images':self.image_limit}
        proposed={'parameters':parameter_used+base_parameters,'review':review_used+MAX_CONTENT_REVIEW_REVISIONS,
                  'total':self.revision_count+base_parameters+MAX_CONTENT_REVIEW_REVISIONS,
                  'operations':self.failures+(10 if self.identity.startswith('v2:') else MAX_OPERATION_FAILURES),
                  'recoveries':self.recovery_count+MAX_RECOVERIES,'unknown':self.unknown_revisions+1,
                  'candidates':self.candidate_checks+12,'images':self.image_inspections+2}
        grants.append(nonce)
        self.state['budget_ceilings']={k:max(previous[k],v) for k,v in proposed.items()}
        self.store();return True

    def can_revise_parameters(self):
        step, code = self.last_failure.get('step'), self.last_failure.get('code')
        rejected = (step in {'plan','review_plan', 'review_preview'} and code in {'motion_plan_rejected', 'motion_review_failed'}) or (
            step in {'parameters','plan','prepare','preview','render'} and code == 'motion_parameters_invalid')
        return ('parameters' in self.state['completed'] and 'render' not in self.state['completed']
                and self.failures<self.operation_failure_limit
                and (self.state.get('host_bindings_stale') or self.remaining_parameter_revisions() > 0 and (rejected or self.approved_unknown_probe())))

    def approved_unknown_probe(self,parameters=None):
        from .edit_recovery_policy import unknown_parameter_probe,parameter_digest
        receipt=self.state.get('validated_candidate',{})
        if (self.unknown_revisions>=self.unknown_limit or not unknown_parameter_probe(self.last_failure)
                or receipt.get('generation')!=self.generation
                or receipt.get('failure_fingerprint')!=self.last_failure.get('execution_error',{}).get('fingerprint')):return False
        return parameters is None or receipt.get('parameters_sha256')==parameter_digest(parameters)

    def refresh_capabilities(self):
        """Promote verified public native output, including runtimes with no caps action."""
        path=report_path(self.instance,'native_capabilities')
        relative=path.relative_to(self.instance).as_posix()
        expected=self.state.get('artifacts',{}).get(relative)
        if not expected:return
        from .edit_task_support import safe_path
        if (not safe_path(self.instance,path) or not path.is_file() or path.stat().st_size>4*1024*1024
                or digest(path)!=expected):
            raise MediaFailure('motion_checkpoint_changed','模板能力资料与已保存工程不一致，请保留故障资料。')
        if getattr(self,'capability_report_sha',None)==expected:return
        try:value=json.loads(path.read_text(encoding='utf-8'))
        except (OSError,ValueError):return
        if not isinstance(value,dict):return
        from .motiongit_content_render import native_scene_index
        public={k:v for k,v in value.items() if k not in {'parameterSchema','sourcePerformanceSchema','library','sourceFiles','sourceHashes','runtime','template','operations'}}
        guide=deepcopy(self.request.get('template_guide',{}));guide['runtime_constraints']=public
        index=native_scene_index(guide)
        if not index:return
        self.request['template_guide']=guide;self.request['native_scene_index']=index
        from .motiongit_scene_timing import timing_options
        options=timing_options(self.request)
        if options:self.request['measured_scene_ranges']=options
        else:self.request.pop('measured_scene_ranges',None)
        self.read_ranges.pop('measured_scene_ranges',None)
        self.capability_report_sha=expected
        self.read_ranges.pop('native_scene_index',None)
        self.read_ranges.pop('template_guide',None)

    def context(self):
        self.check()
        self.refresh_capabilities()
        from .edit_segment_repair import repair_window
        window=repair_window(self)
        if window:self.request['segment_repair']=window
        else:self.request.pop('segment_repair',None)
        sections = {}
        for key, value in self.request.items():
            sections[key] = {'characters': len(json.dumps(value, ensure_ascii=False)),
                             'keys': list(value)[:64] if isinstance(value, dict) else []}
        if self.source_timing_evidence is not None:
            sections['source_timing_evidence']={'characters':len(json.dumps(self.source_timing_evidence,ensure_ascii=False)),
                'keys':list(self.source_timing_evidence),'optional':True}
        from .edit_recovery_policy import unknown_parameter_probe
        return {'contract_sections': sections, 'required_sections': self.required_sections(), 'steps': self.steps,
                'parameter_correction_required':bool(getattr(self,'force_parameter_repair',False) and self.last_failure),
                'parameter_required_sections':self.parameter_sections(),
                'generation':self.generation,'revision':self.state.get('committed_revision','original'),
                'host_bindings_stale':bool(self.state.get('host_bindings_stale')),
                'caption_bindings_stale':bool(self.state.get('caption_bindings_stale')),
                'frame_clock_stale':bool(self.state.get('frame_clock_stale')),
                'failure_history_count':len(self.state.get('failure_history',[])),
                'unknown_parameter_probe_available':self.unknown_revisions<self.unknown_limit and unknown_parameter_probe(self.last_failure),
                'artifacts':self.list_artifacts(),
                'artifacts_next_offset':50 if len(self.list_artifacts(50,1)) else None,
                'available_reports': [name for name in REPORTS if report_path(self.instance,name).is_file()],
                'completed': list(self.state['completed']), 'saved_parameters_available': self.state.get('parameters') is not None,
                'pending_parameters_available': self.state.get('pending_parameters') is not None,
                'last_failure': deepcopy(self.last_failure),
                'can_revise_parameters': self.can_revise_parameters(),
                'remaining_parameter_revisions': self.remaining_parameter_revisions(),
                'remaining_parameter_revisions_total': max(0, self.total_revision_limit - self.revision_count),
                'parameter_revision_limits': {'parameter_validation': self.parameter_limit,
                                              'content_review': self.review_limit, 'per_attempt': (4 if self.identity.startswith('v2:') else MAX_PARAMETER_VALIDATION_REPAIRS)+MAX_CONTENT_REVIEW_REVISIONS,
                                              'scope':'task'},
                'remaining_dependency_recoveries': self.recovery_limit - self.recovery_count,
                'remaining_image_observations':max(0,self.image_limit-self.image_inspections),
                'environment_probe_available':self.environment_probe,
                'rules': 'Use only these tools. Execute steps in order; submit authored parameters at parameters. '
                         'Operations await deterministic work inside the tool. Poll only responses whose status is still running; do not poll finished results. Recover dependencies only after a retryable setup failure. '
                         'Read required contract sections fully with read_contract; never infer schema by probing validation errors. '
                         'Unchanged accepted parameters do not require rereading their schema. Before validating or changing parameters, '
                         'read parameter_required_sections completely; required_sections are scoped to the next action. '
                         'Read relevant template_guide sections by nested path. Reuse completed parameters unless can_revise_parameters is true; '
                         'then read the validation reason, saved_parameters and available plan_report, correct the authored parameters and submit_parameters. '
                         'Native parameter validation repairs have a separate budget; plan and preview content reviews share the two content-revision budget. '
                         'Preserve already validated source ownership and timing while fixing the reported scene or visual issues. '
                         'Do not repeat a rejected plan unchanged. An explicit resumed attempt may probe its failed environment step once '
                         'when environment_probe_available is true; this does not reset automatic recovery budgets. '
                         'If host_bindings_stale is true, read saved_authored_parameters and resubmit them unchanged to refresh '
                         'verified host media bindings, before repeating the failed step. Original media/text/clocks are unchanged. '
                         'If caption_bindings_stale is true, caption indices were re-laid out at existing measured word boundaries; '
                         'read the new captions and host_bound_fields and remap any authored caption references before submitting. '
                         'For an unknown failure, inspect_failure first, then validate_candidate with a concrete hypothesis. '
                         'One different authored candidate that passes the actual validator may be submitted as a bounded experiment; '
                         'this never permits changing protected inputs, dependencies, credentials or template code. '
                         'Finish only after every step succeeds.' + (
                         ' After reading the required contracts, you may declare a logically incompatible material request '
                         'before setup by submitting {"unsupported":true,"reason":"specific contract conflict"}. '
                         'Never omit requested materials to force a successful movie.' if self.request.get('preflight_decline_allowed') else '') + (
                         ' Saved authored parameters are earlier AI proposals, not extra user requirements. '
                         'When their native group cannot fit measured timing, choose another declared compatible group '
                         'within the user requirements and frozen template revision. Do not keep AI-authored allowedStyles, '
                         'preferredScenes or candidate choices solely because they were saved before. '
                         'Never invent narration facts, change speech timing or drop requested media to fit a group.'
                         if self.request.get('native_scene_index') else '')}

    def validate_candidate(self,parameters,hypothesis=''):
        """Run the actual validator transactionally, without changing the accepted plan."""
        from .edit_execution_revisions import begin,recover
        self.check()
        if self.unread_sections():raise MediaFailure('motion_contract_unread','请先完整读取模板要求。')
        if not isinstance(parameters,dict):raise ValueError('Parameters must be an object')
        if 'replace_segment' in parameters:
            from .edit_segment_repair import apply_patch_to_plan, repair_window
            parameters=apply_patch_to_plan(self,parameters['replace_segment'],repair_window(self))
        if self.candidate_checks>=self.candidate_limit:raise MediaFailure('motion_attempt_exhausted','本轮方案检查次数已用完，已有结果已保留。')
        self.candidate_checks+=1
        self.store()
        record=begin(self.directory,self.instance,deepcopy(self.state))
        try:
            self.validate(parameters)
            self.check()
            outcome={'valid':True,'committed':False,'base_generation':self.generation}
        except Exception as exc:
            from jsonschema.exceptions import ValidationError
            if isinstance(exc,ValidationError):
                from .diagnostics.error_details import redact_error
                outcome={'valid':False,'validation':redact_error(exc.message),'path':list(exc.absolute_path),'committed':False}
            elif isinstance(exc,MediaFailure) and exc.code=='motion_parameters_invalid':
                from .diagnostics.error_details import redact_error
                outcome={'valid':False,'validation':redact_error(exc.details.get('validation') or exc.message),
                         'path':exc.details.get('path',[]),'committed':False}
            else:raise
        finally:
            recover(self.directory,self.identity)
            self.state=json.loads(self.path.read_text(encoding='utf-8'))
            self.generation=self.state.get('generation',0)
        from .edit_recovery_policy import unknown_parameter_probe,parameter_digest
        fingerprint=self.last_failure.get('execution_error',{}).get('fingerprint')
        if (outcome['valid'] and self.unknown_revisions<self.unknown_limit and unknown_parameter_probe(self.last_failure)
                and fingerprint and fingerprint==self.inspected_fingerprint and isinstance(hypothesis,str) and hypothesis.strip()
                and parameters!=self.state.get('authored_parameters')):
            from .diagnostics.error_details import redact_error
            self.state['validated_candidate']={'generation':self.generation+1,'parameters_sha256':parameter_digest(parameters),
                'failure_fingerprint':fingerprint,'hypothesis':redact_error(hypothesis)}
            self.store();outcome['unknown_probe_approved']=True
        return outcome

    def required_sections(self):
        if 'parameters' in self.state['completed'] and not self.can_revise_parameters():return []
        return self.parameter_sections()

    def parameter_sections(self):
        self.refresh_capabilities()
        return [key for key in ('schema', 'host_bound_fields', 'script', 'instruction', 'available_files', 'native_scene_index','source_unit_index','measured_scene_ranges','subtitle_cut_frames') if key in self.request]

    def read_contract(self, section, path=None, offset=0, limit=6000):
        self.check()
        self.refresh_capabilities()
        if section=='template_document':
            if not self.document_reader or not isinstance(path,list) or len(path)!=1 or not isinstance(path[0],str):
                raise ValueError('Select a declared public document')
            from .edit_execution_tools import page
            return {'section':section,'path':path,**page(self.document_reader(path[0]),offset,limit)}
        saved={'saved_parameters':'parameters','pending_parameters':'pending_parameters','saved_authored_parameters':'authored_parameters'}
        value = self.source_timing_evidence if section=='source_timing_evidence' else self.state.get(saved[section]) if section in saved else self.request.get(section)
        if section not in saved and section not in self.request and not (section=='source_timing_evidence' and self.source_timing_evidence is not None):
            raise ValueError('Unknown contract section')
        if not isinstance(path or [], list) or len(path or []) > 24:
            raise ValueError('Invalid contract path')
        for key in path or []:
            if isinstance(value, list) and isinstance(key, str) and key.isdigit() and int(key) < len(value):
                value = value[int(key)]
                continue
            if not isinstance(key, str) or not isinstance(value, dict) or key not in value:
                raise ValueError('Unknown contract field')
            value = value[key]
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if type(offset) is not int or type(limit) is not int or not 0 <= offset <= len(text) or not 1 <= limit <= 6000:
            raise ValueError('Invalid contract page')
        end = min(offset + limit, len(text))
        if not path:
            ranges = self.read_ranges.setdefault(section, [])
            ranges.append((offset, end))
        return {'section': section, 'path': path or [], 'offset': offset, 'total_characters': len(text),
                'content': text[offset:end], 'next_offset': end if end < len(text) else None}

    def unread_sections(self):
        missing = []
        for key in self.parameter_sections():
            end = 0
            for start, stop in sorted(self.read_ranges.get(key, [])):
                if start > end:break
                end = max(end, stop)
            if end < len(json.dumps(self.request[key], ensure_ascii=False)):
                missing.append(key)
        return missing

    def read_report(self, name, offset=0, limit=6000):
        self.check()
        from .edit_task_support import safe_path
        if name not in REPORTS:
            raise ValueError('Unknown report')
        path = report_path(self.instance,name)
        if not safe_path(self.instance, path) or not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
            raise ValueError('Report unavailable')
        text = json.dumps(json.loads(path.read_text(encoding='utf-8')), ensure_ascii=False)
        if type(offset) is not int or type(limit) is not int or not 0 <= offset <= len(text) or not 1 <= limit <= 6000:
            raise ValueError('Invalid report page')
        end = min(offset + limit, len(text))
        return {'name': name, 'offset': offset, 'content': text[offset:end],
                'next_offset': end if end < len(text) else None, 'total_characters': len(text)}

    def checkpoint(self):
        from .motiongit_export_lock import EXPORT_LOCK
        # Only immutable user inputs and produced instance files, no external paths.
        files = {}
        for path in self.instance.rglob('*'):
            if path.is_symlink():
                raise MediaFailure('motion_checkpoint_changed', '模板工程包含无效文件链接。')
            if path.relative_to(self.instance).as_posix() == EXPORT_LOCK:
                continue
            if path.is_file() and not any(part in {'node_modules', '.venv', 'tmp', '.cache'} for part in path.relative_to(self.instance).parts):
                files[path.relative_to(self.instance).as_posix()] = digest(path)
                if len(files) > 20000:
                    raise MediaFailure('motion_checkpoint_too_large', '模板工程文件过多，已保留现有结果。')
        self.state['artifacts'] = files
        self.store()

    def refresh_host_bindings(self):
        """Rebind an accepted proposal through the normal journal and native validator."""
        authored = self.state.get('authored_parameters')
        if (self.state.get('host_bindings_stale') and not self.state.get('caption_bindings_stale')
                and self.last_failure.get('step') != 'plan' and isinstance(authored, dict)
                and self.can_revise_parameters()):
            self.perform({'action': 'parameters', 'parameters': deepcopy(authored)}, host_rebind=True)

    def perform(self, value, *, host_rebind=False):
        self.check()
        action = value['action']
        if action=='parameters' and isinstance(value.get('parameters'),dict) and self.last_failure.get('step')=='plan':
            from .edit_segment_repair import repair_window,apply_patch_to_plan
            proposal=value['parameters'];window=repair_window(self)
            if 'replace_segment' in proposal:
                value={**value,'parameters':apply_patch_to_plan(self,proposal['replace_segment'],window)}
            elif window and not proposal.get('unsupported'):
                old=self.state['authored_parameters'];i=window['index']
                original=old['brief']['segments'];brief=proposal.get('brief')
                new=brief.get('segments') if isinstance(brief,dict) else None
                if not isinstance(new,list):
                    raise MediaFailure('motion_parameters_invalid','修订缺少镜头列表。')
                right=len(original)-i-1;end=len(new)-right
                if (not isinstance(new,list) or end<=i or new[:i]!=original[:i] or new[end:]!=original[i+1:]
                        or {k:v for k,v in proposal.items() if k!='brief'}!={k:v for k,v in old.items() if k!='brief'}
                        or {k:v for k,v in proposal['brief'].items() if k!='segments'}!={k:v for k,v in old['brief'].items() if k!='segments'}):
                    raise MediaFailure('motion_parameter_revision_required','已有可用镜头，请读取 segment_repair，仅替换标出的口播范围。')
                value={**value,'parameters':apply_patch_to_plan(self,{'revision':window['revision'],'id':window['segment_id'],'segments':new[i:end]},window)}
        if action == 'repair':
            detail = self.last_failure.get('dependency', {})
            if self.last_failure.get('step') not in self.steps or not detail.get('retryable') or 'setup' not in self.steps:
                raise MediaFailure('motion_recovery_unavailable', '当前问题不适合自动重试，请查看故障资料。')
            if self.recovery_count >= self.recovery_limit:
                raise MediaFailure('motion_recovery_exhausted', '模板依赖下载重试仍未完成，已有工程保留，可稍后继续原任务。')
            self.recovery_count += 1
            row = {'attempt': len(self.state['attempts']), 'number': self.recovery_count, 'status': 'running',
                   'dependency': deepcopy(detail), 'started_at': time.time()}
            self.state['recoveries'].append(row); self.store()
            from .motiongit_dependencies import recover
            try:
                if self.recovery_count > 1 and self.stop.wait(2):
                    self.check()
                row['result'] = recover(self.runtime, detail)
                self.check()
                row['status'] = 'succeeded'
            except MediaFailure as exc:
                row.update(status='failed', code=exc.code)
                raise
            finally:
                row['duration_ms'] = round((time.time() - row['started_at']) * 1000)
                self.store()
            self.last_failure = {}; self.state['last_failure'] = {}; self.store()
            self.state['completed'] = [step for step in self.state['completed'] if step != 'setup']
            self.store()
            return row['result']
        if action == 'finish':
            if getattr(self,'force_parameter_repair',False) and self.last_failure:
                raise MediaFailure('motion_parameter_revision_required','请按本次失败原因提交修正后的剪辑方案。',
                                   details={'tool':'submit_parameters','validation':self.last_failure.get('validation','')})
            if any(step not in self.state['completed'] for step in self.steps):
                raise MediaFailure('motion_steps_incomplete', '模板制作还有未完成步骤。')
            self.finished = True
            return {'completed': True, 'host_acceptance': 'pending final video validation'}
        step = 'parameters' if action == 'parameters' else value.get('step')
        if (step=='parameters' and self.last_failure.get('step') in {'plan','prepare','preview','render'}
                and self.last_failure.get('code')=='motion_parameters_invalid' and not self.state.get('host_bindings_stale')
                and isinstance(value.get('parameters'),dict) and value['parameters']!=self.state.get('authored_parameters')):
            from .edit_recovery_policy import parameter_digest
            candidate_sha=parameter_digest(value['parameters'])
            if any(row.get('step')==self.last_failure['step'] and row.get('code')=='motion_parameters_invalid'
                   and row.get('rejected_parameters_sha256')==candidate_sha for row in self.state.get('failure_history',[])):
                raise MediaFailure('motion_parameter_revision_required','这一版方案已被同一步骤拒绝，请按该段的具体原因修改。',
                                   details={'tool':'read_report','report':'plan_report'} if self.last_failure['step']=='plan'
                                   else {'tool':'inspect_failure'})
        if (step=='parameters' and self.last_failure.get('code')=='motion_parameters_invalid'
                and self.state.get('pending_parameters') is not None
                and value.get('parameters')==self.state['pending_parameters']):
            raise MediaFailure('motion_parameter_revision_required','请先修正已指出的参数问题，再继续检查。',details={'tool':'inspect_failure'})
        if step == 'parameters' and action != 'parameters':
            raise MediaFailure('motion_parameters_required', '请读取模板要求后提交参数。', details={'tool': 'submit_parameters'})
        if step == 'parameters' and not host_rebind and self.unread_sections():
            raise MediaFailure('motion_contract_unread', '模板输入要求尚未读取完整，请先读取再规划。',
                               details={'required_sections': self.unread_sections(), 'tool': 'read_contract'})
        if step not in self.steps:
            raise MediaFailure('motion_step_invalid', '模板未声明这项操作。')
        if step=='parameters' and isinstance(value.get('parameters'),dict) and value['parameters'].get('unsupported') is True:
            from .diagnostics.error_details import redact_error
            from .edit_execution_errors import failure_facts
            reason=value['parameters'].get('reason','')
            reason=redact_error(reason) if isinstance(reason,str) else ''
            error=MediaFailure('motion_request_unsupported','这套剪辑方式暂时无法满足本次素材或要求，原有视频和配音已保留。请调整选择后重试。',
                               details={'validation':reason,'declared_before_setup':'setup' not in self.state['completed']})
            self.state['pending_parameters']=deepcopy(value['parameters'])
            self.last_failure={'step':'parameters','phase':'contract_preflight','code':error.code,'message':error.message,**error.details,
                               'execution_error':failure_facts('parameters',error,value['parameters'])}
            self.state['last_failure']=self.last_failure
            self.state.setdefault('failure_history',[]).append(deepcopy(self.last_failure))
            self.failures+=1;self.total_failures+=1;self.store()
            raise error
        if step=='parameters':
            missing=next((s for s in self.steps[:self.steps.index('parameters')] if s not in self.state['completed']),None)
            if missing:raise MediaFailure('motion_step_order',f'请先完成模板步骤：{missing}。')
            if self.last_failure.get('dependency',{}).get('retryable') and not self.environment_probe:
                raise MediaFailure('motion_recovery_required','请先恢复失败的依赖下载，再继续准备。',details=self.last_failure)
        transaction=None
        if step in self.state['completed']:
            if (step=='parameters' and getattr(self,'force_parameter_repair',False) and self.last_failure
                    and not self.state.get('host_bindings_stale') and value.get('parameters')==self.state.get('authored_parameters')):
                raise MediaFailure('motion_parameter_revision_required','当前提交仍是被拒的原方案，请修改后重新提交。',
                                   details={'tool':'submit_parameters','validation':self.last_failure.get('validation','')})
            if step == 'parameters' and (value.get('parameters') != self.state.get('authored_parameters') or self.state.get('host_bindings_stale')):
                host_only=self.state.get('host_bindings_stale') and not self.state.get('caption_bindings_stale') and value.get('parameters')==self.state.get('authored_parameters')
                if not self.can_revise_parameters():
                    raise MediaFailure('motion_parameters_frozen', '原任务的模板参数已经保存，请继续已有工程。')
                from .edit_recovery_policy import unknown_parameter_probe
                experiment=unknown_parameter_probe(self.last_failure) and not self.state.get('host_bindings_stale')
                if experiment and not self.approved_unknown_probe(value.get('parameters')):
                    raise MediaFailure('motion_parameters_frozen','请先读取具体错误，并验证本次待修改的方案。',details={'tool':'validate_candidate'})
                if not host_only and self.remaining_parameter_revisions()<=0:
                    raise MediaFailure('motion_parameters_frozen','本次方案修改次数已用完，原工程已保留。')
                from .edit_execution_revisions import begin
                transaction=begin(self.directory,self.instance,deepcopy(self.state))
                if not host_only:
                    self.revision_count += 1
                    failed_stage = ('parameters' if self.state.get('caption_bindings_stale') else
                                    'review_plan' if self.last_failure.get('step')=='plan' and self.last_failure.get('code')=='motion_plan_rejected' else self.last_failure['step'])
                    self.revision_counts[failed_stage] = self.revision_counts.get(failed_stage, 0) + 1
                if experiment:self.unknown_revisions+=1
                self.state.setdefault('revisions', []).append({
                    'kind':('host_frame_clock' if self.state.get('frame_clock_stale') else 'host_media_binding') if host_only else 'unknown_parameter_probe' if experiment else 'parameters',
                    'parameters': deepcopy(self.state['parameters']),
                    'authored_parameters': deepcopy(self.state['authored_parameters']),
                    'completed': list(self.state['completed']), 'failure': deepcopy(self.last_failure)})
                self.state['completed'] = [item for item in self.state['completed'] if item == 'setup']
                self.state['parameters'] = None
                self.state['results'] = {key: value for key, value in self.state['results'].items() if key == 'setup'}
                self.store()
            else:
                return {'step': step, 'reused': True}
        expected = next((item for item in self.steps if item not in self.state['completed']), None)
        if step != expected:
            raise MediaFailure('motion_step_order', f'请先完成模板步骤：{expected}。')
        if step == self.last_failure.get('step') and self.last_failure.get('code') in {'motion_parameters_invalid','motion_plan_rejected'} and step!='parameters':
            raise MediaFailure('motion_parameter_revision_required', '请先修正规划检查指出的问题，再继续制作。',
                               details={'tool': 'submit_parameters', 'remaining_revisions': self.remaining_parameter_revisions()})
        if self.last_failure.get('dependency', {}).get('retryable') and not self.environment_probe:
            raise MediaFailure('motion_recovery_required', '请先恢复失败的依赖下载，再继续准备。', details=self.last_failure)
        if self.last_failure.get('step') == 'setup' and self.last_failure.get('dependency', {}).get('category') not in (None, 'runtime_error') and not self.environment_probe:
            raise MediaFailure('motion_dependency_not_retryable', self.last_failure['message'], details=self.last_failure)
        if self.failures >= self.operation_failure_limit:
            raise MediaFailure('motion_attempt_exhausted', '本次模板制作多次失败，已有工程保留，请查看故障资料后继续。')
        self.state['running_step'] = step; self.store()
        self.environment_probe=False
        try:
            if step == 'parameters':
                authored = value.get('parameters')
                if not isinstance(authored, dict):
                    raise MediaFailure('motion_parameters_invalid', '请提供符合模板要求的参数。')
                self.state['pending_parameters'] = deepcopy(authored)
                self.state['active_outputs'] = ['parameters.json', 'inputs.json', 'inputs/captions.json']
                self.store()
                try:
                    planned = self.validate(authored)
                except MediaFailure:
                    raise
                except Exception as exc:
                    from jsonschema.exceptions import ValidationError
                    if not isinstance(exc, ValidationError):
                        raise
                    raise MediaFailure('motion_parameters_invalid', '模板参数未通过检查，请按错误说明修正。',
                                       details={'path': list(exc.absolute_path), 'validation': exc.message[:2000]}) from None
                self.state['parameters'] = deepcopy(planned)
                self.state['authored_parameters'] = deepcopy(authored)
                self.state['pending_parameters'] = None
                self.state.pop('host_bindings_stale',None)
                self.state.pop('caption_bindings_stale',None)
                self.state.pop('frame_clock_stale',None)
                self.state.pop('validated_candidate',None)
                response = {'parameters_accepted': True}
                if transaction:
                    from .edit_execution_revisions import invalidate
                    invalidate(self.directory,self.instance,transaction,getattr(self,'revision_outputs',()))
            else:
                response = self.execute(step, self.state.get('parameters'))
                if step=='plan':
                    from .edit_execution_state import blocked_plan_error
                    blocked=blocked_plan_error(response,self.instance)
                    if blocked:raise blocked
            self.check()
            self.state['results'][step] = response
            self.state['running_step'] = None
            self.state.pop('active_outputs', None)
            self.last_failure = {}; self.state['last_failure'] = {}
            self.checkpoint()
            self.state['completed'].append(step)
            if transaction:self.state['committed_revision']=transaction['id']
            self.store()
            if transaction:
                from .edit_execution_revisions import finish
                finish(self.directory,transaction)
            visible = response
            if len(json.dumps(response, ensure_ascii=False)) > 6000:
                visible = {'recorded_in_task': True, 'fields': list(response)[:40] if isinstance(response, dict) else [],
                           'message': 'The complete successful response is saved. Continue with the next declared step.'}
            return {'step': step, 'reused': False, 'result': visible}
        except MediaFailure as exc:
            if transaction:
                from .edit_execution_revisions import recover
                counts=(self.revision_count,dict(self.revision_counts))
                recover(self.directory,self.identity)
                self.state=json.loads(self.path.read_text(encoding='utf-8'))
                self.generation=self.state.get('generation',0)
                self.revision_count,self.revision_counts=counts
            self.failures += 1
            self.total_failures+=1
            self.last_failure = {'step': step, 'code': exc.code, 'message': exc.message, **exc.details}
            if (step in {'plan','prepare','preview','render'} and exc.code=='motion_parameters_invalid'
                    and isinstance(self.state.get('authored_parameters'),dict)):
                from .edit_recovery_policy import parameter_digest
                self.last_failure['rejected_parameters_sha256']=parameter_digest(self.state['authored_parameters'])
            from .edit_execution_errors import failure_facts
            self.last_failure['execution_error']=failure_facts(step,exc,self.state.get('pending_parameters') or self.state.get('authored_parameters'))
            self.state.setdefault('failure_history',[]).append(deepcopy(self.last_failure))
            self.state['last_failure'] = self.last_failure
            try:
                self.checkpoint()
            except (OSError, MediaFailure):
                # Retain the original failure. Unverifiable checkpoints stay
                # blocked on resume instead of being marked successful.
                pass
            self.store()
            raise
        except BaseException:
            if transaction:
                from .edit_execution_revisions import recover
                recover(self.directory,self.identity)
                self.state=json.loads(self.path.read_text(encoding='utf-8'))
                self.generation=self.state.get('generation',0)
            raise
