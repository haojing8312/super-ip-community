"""Task-scoped diagnostics and verified artifacts, never arbitrary filesystem reads."""
import base64
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .media_runner import MediaFailure


def attach_image_observer(controller,app,user,job):
    """Text planners can inspect pixels through the existing qualified reviewer.

    This is observation only: it never approves or changes a native project.
    The parent's existing model slot is borrowed, as in the normal review step.
    """
    def observe(path,question,artifact_id):
        from .ai_policies import render_policy,capture
        from .motiongit_content_review import LEGACY_REVIEW_PROMPT
        from .material_observations import image_review_model
        from .local_text_runner import run_text
        from .local_text_results import cached_result,parse_object
        from .read_verification import file_digest
        from types import SimpleNamespace
        model=image_review_model()
        config=app.state.local_agent_config(user)
        config=SimpleNamespace(provider=config.provider,executable=config.executable,model=model)
        prompt=render_policy('motiongit-content.review.1',LEGACY_REVIEW_PROMPT)
        expected=file_digest(path)
        payload={'scope':'one verified image only; never claim audio/full-film inspection or mark any project reviewed',
                 'question':question,'source_text':job.get('_runner_inputs',{}).get('text',''),
                 'image_sha256':expected,'artifact_id':artifact_id,'revision':controller.state.get('committed_revision','original'),
                 'model':model,'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest()}
        def check():
            controller.check()
            if file_digest(path)!=expected:raise MediaFailure('motion_checkpoint_changed','观察期间画面发生变化，请重新读取。')
        def compute():
            if controller.image_inspections>=controller.image_limit:
                raise MediaFailure('motion_attempt_exhausted','本轮画面观察次数已用完，已有结果已保留。')
            controller.image_inspections+=1;controller.store()
            directory=controller.directory/'image-observations'/hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:24]
            directory.mkdir(parents=True,exist_ok=True)
            answer=run_text(config,prompt,json.dumps(payload,ensure_ascii=False),directory,app=app,user=user,
                            stop=controller.stop,task='motion-content-review-image',image_paths=[path],slot_reserved=True)
            check()
            return {'observation':parse_object(answer),'artifact_id':artifact_id,'scope':'single-image','project_approved':False}
        return cached_result(controller.directory,'image-observation-'+artifact_id,payload,compute,check=check)
    controller.image_observer=observe


def page(text,offset=0,limit=6000):
    if type(offset) is not int or type(limit) is not int or not 0<=offset<=len(text) or not 1<=limit<=6000:
        raise ValueError('Invalid evidence page')
    end=min(len(text),offset+limit)
    return {'content':text[offset:end],'offset':offset,'next_offset':end if end<len(text) else None,'total_characters':len(text)}


class ExecutionTools:
    def observe_preview(self,identifier,question):
        self.check()
        if not isinstance(question,str) or not 0<len(question.strip())<=2000:raise ValueError('A bounded image question is required')
        path=self.artifact_path(identifier)
        if path.suffix.lower() not in {'.png','.jpg','.jpeg'} or path.stat().st_size>8*1024*1024:
            raise ValueError('A bounded checkpointed image is required')
        observer=getattr(self,'image_observer',None)
        if observer is None:raise MediaFailure('motion_observation_unavailable','此任务没有可用的画面观察入口。')
        return observer(path,question,identifier)

    def inspect_failure(self,offset=0,limit=6000,history_index=None):
        self.check()
        from .diagnostics.error_details import process_failure_details,redact_error
        failure=self.last_failure
        if history_index is not None:
            history=self.state.get('failure_history',[])
            if type(history_index) is not int or not 0<=history_index<len(history):raise ValueError('Unknown failure record')
            failure=history[history_index]
        else:self.inspected_fingerprint=failure.get('execution_error',{}).get('fingerprint')
        public={'step':failure.get('step'),'code':failure.get('code'),
                'message':redact_error(failure.get('message','')),
                'validation':redact_error(failure.get('validation','')),
                'details':process_failure_details(failure),
                'can_revise_parameters':self.can_revise_parameters()}
        if failure.get('segment_conflicts'):
            public['segment_conflicts']=failure['segment_conflicts']
            public['affected_segments']=failure.get('affected_segments')
            public['next_action']=failure.get('next_action')
        from .edit_execution_errors import failure_facts
        public['execution_error']=failure_facts(failure.get('step'),MediaFailure(
            failure.get('code','runtime_failed'),failure.get('message',''),details={'validation':failure.get('validation','')}))
        if self.can_revise_parameters() and 'submit_parameters' not in public['execution_error']['allowed_actions']:
            public['execution_error']['allowed_actions'].append('submit_parameters')
        return page(json.dumps(public,ensure_ascii=False),offset,limit)

    def list_artifacts(self,offset=0,limit=50):
        self.check()
        if type(offset) is not int or type(limit) is not int or offset<0 or not 1<=limit<=100:raise ValueError('Invalid artifact page')
        result=[]
        entries=self.state.get('artifacts',{})
        for name in sorted(entries,key=lambda n:(not any(p in {'preview','stills'} for p in Path(n).parts),n)):
            sha=entries[name]
            # Only known public preview images/media; source/parameters use their own contracts.
            p=Path(name)
            if p.suffix.lower() not in {'.png','.jpg','.jpeg','.mp4','.wav'}:continue
            result.append({'artifact_id':hashlib.sha256(name.encode()).hexdigest()[:24],
                           'relative_path':name,
                           'kind':'image' if p.suffix.lower() in {'.png','.jpg','.jpeg'} else 'media',
                           'sha256':sha})
        return result[offset:offset+limit]

    def artifact_path(self,identifier):
        self.check()
        from .motiongit_session import digest
        for name,expected in self.state.get('artifacts',{}).items():
            if hashlib.sha256(name.encode()).hexdigest()[:24]!=identifier:continue
            path=self.instance/name
            if not path.resolve().is_relative_to(self.instance.resolve()):break
            if any(p.is_symlink() or getattr(p,'is_junction',lambda:False)() for p in [path,*path.parents] if p!=self.instance.parent):break
            if path.is_file() and digest(path)==expected:return path
            break
        raise MediaFailure('motion_checkpoint_changed','文件与已保存工程不一致，请保留故障资料。')

    def inspect_artifact(self,identifier):
        path=self.artifact_path(identifier)
        if path.suffix.lower() not in {'.png','.jpg','.jpeg','.mp4','.wav'}:raise ValueError('Artifact unavailable')
        result={'artifact_id':identifier,'bytes':path.stat().st_size,'extension':path.suffix.lower()}
        config=getattr(self.runtime,'config',{})
        if path.suffix.lower() in {'.mp4','.wav'} and config.get('ffprobe'):
            from .media_runner import probe_media
            result['media']=probe_media(path,config['ffprobe'],geometry=True)
        return result

    def inspect_preview(self,identifier):
        path=self.artifact_path(identifier)
        if path.suffix.lower() not in {'.png','.jpg','.jpeg'} or path.stat().st_size>8*1024*1024:
            raise ValueError('A bounded, checkpointed preview image is required')
        return {'artifact_id':identifier,'format':'png' if path.suffix.lower()=='.png' else 'jpeg',
                'image_base64':base64.b64encode(path.read_bytes()).decode()}
