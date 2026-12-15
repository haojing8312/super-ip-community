"""Observed works and durable, text-only handoff into the existing video workflow."""
from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import Field,StrictBool

from .browser_service import BrowserRead, now
from . import radar_collection
from .ip_profile import StrictInput, encoded
from .diagnostics.error_details import redact_error

RUNNING={'queued','running','retry_wait'}


def schema(db):
    radar_collection.install(db)
    db.execute('CREATE TABLE IF NOT EXISTS topic_works(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,platform TEXT NOT NULL,work_id TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,platform,work_id))')
    db.execute('CREATE TABLE IF NOT EXISTS topic_observations(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,work_id TEXT NOT NULL,value TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS topic_jobs(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,kind TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS topic_jobs_active ON topic_jobs(user_id,kind,status)')
    db.execute('CREATE TABLE IF NOT EXISTS topic_requests(user_id TEXT NOT NULL,request_id TEXT NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,job_id TEXT NOT NULL,PRIMARY KEY(user_id,request_id,kind))')
    db.execute('CREATE TABLE IF NOT EXISTS topic_previews(user_id TEXT NOT NULL,work_id TEXT NOT NULL,download_id TEXT NOT NULL,attempt INTEGER NOT NULL,PRIMARY KEY(user_id,work_id))')
    db.execute("CREATE INDEX IF NOT EXISTS topic_project_lookup ON topic_jobs(user_id,json_extract(value,'$.project_id'))")
    db.execute("CREATE INDEX IF NOT EXISTS video_source_work_lookup ON video_sources(user_id,json_extract(value,'$.platform'),json_extract(value,'$.platform_video_id'))")


def ingest(db,owner,job):
    """Same transaction as the browser result; immutable observations and stable cards."""
    if job['status'] not in {'succeeded','partial'}:return
    result=job.get('result') or {};pf=job['input']['platform']
    radar_collection.remember_profile(db,str(owner),job)
    for item in result.get('items',[]):
        if not item.get('id') or not item.get('url'):continue
        identifier=str(uuid.uuid5(uuid.NAMESPACE_URL,f'superip-work:{owner}:{pf}:{item["id"]}'))
        observation=str(uuid.uuid5(uuid.NAMESPACE_URL,identifier+':'+job['id']))
        if db.execute('SELECT id FROM topic_observations WHERE id=?',(observation,)).fetchone():continue
        value={**item,'id':identifier,'work_id':item['id'],'platform':pf,'source_job_id':job['id'],
               'observed_at':result['observed_at'],'observation_id':observation}
        if job['input'].get('operation')=='search':
            value['discovery_keyword']=job['input'].get('keyword','')
        old=db.execute('SELECT value FROM topic_works WHERE id=? AND user_id=?',(identifier,str(owner))).fetchone()
        previous=json.loads(old['value']) if old else {}
        # An author lookup also returns unrelated posts. They can provide a
        # baseline without becoming search hits for the same keyword.
        if (job.get('_profile') or {}).get('native_read') and job['input'].get('operation')=='account':
            value['radar_context_only']=previous.get('radar_context_only',not bool(previous))
        if not value.get('account_url') and previous.get('account_url'):
            value['account_url']=previous['account_url']
        if previous.get('discovery_keyword') and not value.get('discovery_keyword'):
            value['discovery_keyword']=previous['discovery_keyword']
        value['first_seen_at']=previous.get('first_seen_at') or result['observed_at']
        value['favorite']=previous.get('favorite',False)
        db.execute('INSERT INTO topic_observations VALUES(?,?,?,?)',(observation,str(owner),identifier,encoded(value)))
        if previous.get('observed_at','')>value['observed_at']:continue
        db.execute('INSERT INTO topic_works VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value',
                   (identifier,str(owner),pf,item['id'],encoded(value)))


class RefreshInput(StrictInput):
    request_id:str=Field(min_length=1,max_length=128)
    source_ids:list[str]=Field(min_length=1,max_length=10)


class HandoffInput(StrictInput):
    request_id:str=Field(min_length=1,max_length=128)
    mode:Literal['preserve','persona']='preserve'
    expected_profile_version:int|None=Field(default=None,ge=1)


class FavoriteInput(StrictInput):
    favorite:StrictBool


class TopicLibrary:
    def __init__(self,app,error):
        self.app,self.error=app,error
        self.lock=threading.RLock()
        self.task=None

    @property
    def store(self):return self.app.state.store

    async def start(self):
        with self.store.transaction() as db:
            schema(db)
            for row in db.execute('SELECT user_id,value FROM browser_jobs ORDER BY rowid').fetchall():
                ingest(db,row['user_id'],json.loads(row['value']))
            for row in db.execute("SELECT value FROM topic_jobs WHERE status IN ('queued','running','retry_wait')").fetchall():
                value=json.loads(row['value']);value.update(status='interrupted',message='上次处理已中断，已保存内容保留，可继续。')
                self.save(db,value)
        self.task=asyncio.create_task(self.loop())

    async def close(self):
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass

    def save(self,db,value,*,resume=False):
        old=db.execute('SELECT status,value FROM topic_jobs WHERE id=?',(value['id'],)).fetchone()
        if old and old['status']=='cancelled' and value['status']!='cancelled' and not resume:return False
        if old and not resume and json.loads(old['value']).get('attempt',0)!=value.get('attempt',0):return False
        value['updated_at']=now()
        db.execute('UPDATE topic_jobs SET status=?,value=? WHERE id=?',(value['status'],encoded(value),value['id']))
        return True

    def public(self,value):return {k:v for k,v in value.items() if k not in {'user_id'}}

    def get(self,owner,identifier):
        with self.store.transaction() as db:
            row=db.execute('SELECT value FROM topic_jobs WHERE id=? AND user_id=?',(identifier,str(owner))).fetchone()
        if not row:raise self.error(404,'not_found','任务不存在')
        return json.loads(row['value'])

    def work(self,owner,identifier):
        with self.store.transaction() as db:
            row=db.execute('SELECT value FROM topic_works WHERE id=? AND user_id=?',(identifier,str(owner))).fetchone()
        if not row:raise self.error(404,'not_found','作品不存在')
        return json.loads(row['value'])

    def source(self,owner,work):
        with self.store.transaction() as db:
            rows=db.execute("SELECT id,value FROM video_sources WHERE user_id=? AND json_extract(value,'$.platform')=? AND json_extract(value,'$.platform_video_id')=? ORDER BY rowid DESC",(str(owner),work['platform'],work['work_id'])).fetchall()
        for row in rows:
            value=json.loads(row['value'])
            if value.get('platform')!=work['platform'] or value.get('platform_video_id')!=work['work_id']:continue
            source=self.app.state.video_downloads.get_source(str(owner),row['id'])
            texts=[t for t in source.get('texts',[]) if t['kind'] in {'transcript','user_correction'} and t.get('text','').strip()]
            path=source.get('managed_file_path')
            if texts or (path and Path(path).is_file() and source.get('file_cleanup_status')=='available'):
                return source
        return None

    def active_download(self,owner,work):
        from .browser_extract import work_id
        with self.store.transaction() as db:
            rows=db.execute("SELECT value FROM video_download_jobs WHERE user_id=? AND status IN ('queued','running') ORDER BY rowid",(str(owner),)).fetchall()
        for row in rows:
            job=json.loads(row['value'])
            if job.get('platform')==work['platform'] and (job.get('platform_video_id') or work_id(work['platform'],job.get('source_url','')))==work['work_id']:return job
        return None

    def _begin(self,owner,kind,request,payload,make):
        with self.lock,self.store.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            signature=encoded(payload)
            prior=db.execute('SELECT * FROM topic_requests WHERE user_id=? AND kind=? AND request_id=?',(str(owner),kind,request)).fetchone()
            if prior:
                if prior['payload']!=signature:raise self.error(409,'idempotency_conflict','此请求已用于其他操作。')
                return json.loads(db.execute('SELECT value FROM topic_jobs WHERE id=?',(prior['job_id'],)).fetchone()['value'])
            values=[json.loads(r['value']) for r in db.execute('SELECT value FROM topic_jobs WHERE user_id=? AND kind=? ORDER BY rowid DESC',(str(owner),kind))]
            value=next((v for v in values if (kind=='handoff' and v['work_id']==payload['work_id']) or
                        (kind=='refresh' and v['status'] in RUNNING|{'waiting_user'} and v['input']==payload)),None)
            if value is None:
                value={'id':str(uuid.uuid4()),'user_id':str(owner),'kind':kind,'status':'queued','stage':'prepare',
                    'message':'正在准备','created_at':now(),'updated_at':now(),'attempt':0,'input':payload,'error':None,**make()}
                db.execute('INSERT INTO topic_jobs VALUES(?,?,?,?,?)',(value['id'],str(owner),kind,value['status'],encoded(value)))
            db.execute('INSERT INTO topic_requests VALUES(?,?,?,?,?)',(str(owner),request,kind,signature,value['id']))
            return value

    def refresh(self,owner,body):
        ids=list(dict.fromkeys(body.source_ids));selected=[]
        from .discovery import homepage_identity
        with self.store.transaction() as db:
            identities=set()
            for identifier in ids:
                row=db.execute('SELECT value FROM benchmark_sources WHERE id=? AND user_id=?',(identifier,str(owner))).fetchone()
                if not row:raise self.error(404,'not_found','关注资料不存在')
                source=json.loads(row['value'])
                pf=next((p for p in ('douyin','xiaohongshu') if homepage_identity(source['url'],p)),None)
                if source['kind']!='account' or not pf:raise self.error(400,'account_required','请选择有效的对标账号主页。')
                identity=homepage_identity(source['url'],pf)
                if identity in identities:continue
                identities.add(identity);selected.append({'source_id':identifier,'source_version':source['version'],'title':source['title'],'platform':pf,'url':source['url'],'job_id':None})
        frozen={'source_ids':sorted(ids),'source_versions':sorted([[s['source_id'],s['source_version']] for s in selected])}
        return self._begin(owner,'refresh',body.request_id,frozen,lambda:{'sources':selected})

    def handoff(self,owner,identifier,body):
        work=self.work(owner,identifier)
        from .rewrite_policy import capture_rewrite
        with self.store.transaction() as db:
            capture_rewrite(db,str(owner),body.mode,self.error,body.expected_profile_version)
        value=self._begin(owner,'handoff',body.request_id,{'work_id':identifier,**body.model_dump(exclude={'request_id'})},
            lambda:{'work_id':identifier,'work':work,'project_id':None,'source_id':None,'download_id':None,'transcription_id':None,'run_id':None,'project_version':None})
        self.ensure_project(value)
        return self.get(owner,value['id'])

    def ensure_project(self,value):
        if value.get('project_id'):return
        from .video_copy import ProjectCreate,ManualProjectCreate
        value['work']=self.work(value['user_id'],value['work_id'])
        source=self.source(value['user_id'],value['work'])
        if value['work'].get('kind') in {'image','normal'}:
            text=value['work'].get('source_text','').strip()
            if not text:raise self.error(409,'source_required','这条图文笔记尚未取得正文，请先在平台查看并读取，不能用标题代替原稿。')
            project=self.app.state.video_copy_actions.create_manual(value['user_id'],ManualProjectCreate(request_id='topic-project:'+value['id'],title=value['work']['title'][:300],body=text))['project']
        else:
            project=self.app.state.video_copy_actions.create(value['user_id'],ProjectCreate(request_id='topic-project:'+value['id'],source_id=source['id'] if source else None))['project']
        value.update(project_id=project['id'],project_version=project['version'],source_id=source['id'] if source else None)
        if value.get('status')=='failed' and (value.get('error') or {}).get('code')=='source_required':
            value.update(status='queued',error=None,message='原稿已补齐，正在继续改写。')
        with self.store.transaction() as db:
            project['topic_rewrite_mode']=value['input']['mode']
            project['topic_source']={'work_id':value['work_id'],'observation_id':value['work'].get('observation_id'),'handoff_id':value['id']}
            db.execute('UPDATE video_copy_projects SET value=? WHERE id=? AND user_id=?',(encoded(project),project['id'],value['user_id']))
            self.save(db,value)

    def resume(self,owner,identifier):
        with self.lock:
            value=self.get(owner,identifier)
            if value['status'] in RUNNING or value['status']=='completed':return value
            value.update(status='queued',error=None,message='正在继续未完成部分',attempt=value['attempt']+1)
            if value['kind']=='refresh':
                if value['input'].get('radar') and not value['input'].get('recheck'):
                    value['expanded']=False
                for s in value['sources']:
                    if s.get('job_id'):
                        job=self.app.state.browser_service.get(str(owner),s['job_id'])
                        if job['status'] in {'waiting_user','interrupted','failed','cancelled','partial'}:
                            self.app.state.browser_service.cancel(str(owner),job['id'])
                            s['job_id']=None
            else:
                if value.get('download_id'):
                    job=self.app.state.video_downloads.get_download(str(owner),value['download_id'])
                    if job['status'] in {'failed','interrupted','cancelled'}:value['download_id']=None
                if value.get('transcription_id'):
                    job=self.app.state.video_downloads.get_transcription(str(owner),value['source_id'],value['transcription_id'])
                    if job['status'] in {'failed','interrupted','cancelled'}:value['transcription_id']=None
                if value.get('run_id'):
                    run=self.app.state.video_copy_actions.get_run(str(owner),value['run_id'])
                    if run['status'] in {'failed','interrupted','cancelled'}:value['run_id']=None
            with self.store.transaction() as db:self.save(db,value,resume=True)
            return value

    async def cancel(self,owner,identifier):
        with self.lock:
            value=self.get(owner,identifier)
            if value['status']=='completed':return value
            value.update(status='cancelled',message='已停止，已保存的资料和原稿保留。')
            with self.store.transaction() as db:self.save(db,value)
        if value['kind']=='refresh':
            for source in value['sources']:
                if source.get('job_id'):self.app.state.browser_service.cancel(str(owner),source['job_id'])
        else:
            if value.get('download_id') and not value.get('download_shared'):
                with self.store.transaction() as db:preview=db.execute('SELECT 1 FROM topic_previews WHERE user_id=? AND download_id=?',(str(owner),value['download_id'])).fetchone()
                if not preview:self.app.state.video_downloads.cancel_download(str(owner),value['download_id'])
            if value.get('transcription_id') and not value.get('transcription_shared'):self.app.state.video_downloads.cancel_transcription(str(owner),value['source_id'],value['transcription_id'])
            if value.get('run_id'):await self.app.state.video_copy_actions.cancel(str(owner),value['run_id'])
        return value

    async def loop(self):
        while True:
            try:
                self.app.state.browser_service.reconcile()
                session=self.store.get_session() or {};owner=str(session.get('user',{}).get('id') or '')
                with self.store.transaction() as db:
                    values=[json.loads(r['value']) for r in db.execute("""SELECT value FROM topic_jobs WHERE user_id=?
                        AND (status IN ('queued','running','retry_wait') OR
                             (status='waiting_user' AND kind='refresh' AND json_extract(value,'$.input.radar')=1))
                        ORDER BY rowid""",(owner,))]
                for value in values:
                    try:
                        if value['kind']=='refresh':self.tick_refresh(value)
                        else:await self.tick_handoff(value)
                    except Exception as exc:
                        code=getattr(exc,'code','topic_task_failed')
                        temporary=code in {'agent_busy','local_agent_busy','download_queue_full','asr_queue_full','asr_busy','browser_queue_full'}
                        value.update(status='retry_wait' if temporary else 'failed',
                            message='等待当前任务完成后继续' if temporary else getattr(exc,'message','本次处理未完成，已保存内容保留。'),
                            error={'code':code,'message':redact_error(exc)})
                        with self.store.transaction() as db:self.save(db,value)
            except asyncio.CancelledError:raise
            except Exception as exc:
                self.app.state.support_diagnostics.record('topic_worker_failed',error_type=type(exc).__name__)
            await asyncio.sleep(2)

    def tick_refresh(self,value):
        if value['input'].get('radar'):
            radar_collection.tick(self,value)
            return
        owner=value['user_id'];states=[]
        for source in value['sources']:
            if not source.get('job_id'):
                job=self.app.state.browser_service.start(owner,BrowserRead(request_id=f'topic-refresh:{value["id"]}:{source["source_id"]}:{value["attempt"]}',platform=source['platform'],operation='account',url=source['url'],limit=30,background=True))
                source['job_id']=job['id']
                with self.store.transaction() as db:self.save(db,value)
            job=self.app.state.browser_service.get(owner,source['job_id']);source['status']=job['status'];source['message']=job['message'];states.append(job['status'])
        complete=sum(s=='succeeded' for s in states)
        value.update(completed_accounts=complete,total_accounts=len(states),stage='collect',status='running',message=f'已更新 {complete}/{len(states)} 个账号')
        if all(s not in {'queued','reading'} for s in states):
            value['status']='completed' if complete==len(states) else 'waiting_user' if 'waiting_user' in states else 'partial'
        with self.store.transaction() as db:self.save(db,value)

    async def tick_handoff(self,value):
        owner=value['user_id'];self.ensure_project(value)
        actions=self.app.state.video_copy_actions;downloads=self.app.state.video_downloads
        # Recover a committed model submission before considering another invocation.
        request_id=f'topic-rewrite:{value["id"]}:{value["attempt"]}'
        if not value.get('run_id'):
            with self.store.transaction() as db:
                prior=db.execute('SELECT id FROM video_copy_runs WHERE user_id=? AND request_id=?',(owner,request_id)).fetchone()
            if prior:value['run_id']=prior['id']
        if value.get('run_id'):
            run=actions.get_run(owner,value['run_id']);value.update(stage='rewrite',message='AI正在改写',status='running')
            if run['status'] in {'completed','succeeded'}:value.update(status='completed',message='改写已完成，可在工作流中编辑')
            elif run['status'] in {'failed','interrupted','cancelled'}:value.update(status='failed',message='原稿已保留，改写未完成，可继续。',error=run.get('error'))
            with self.store.transaction() as db:self.save(db,value)
            return
        detail=actions.detail(owner,value['project_id']);project=detail['project']
        if project['version']!=value['project_version']:
            binding=value.get('binding')
            if binding and project['version']==binding['expected_version']+1 and all(project.get(k)==v for k,v in binding.items() if k not in {'expected_version','target_words','prompt_template_id','prompt_template_version'}):
                value['project_version']=project['version']
                with self.store.transaction() as db:self.save(db,value)
            else:raise self.error(409,'context_changed','工作流输入已有修改，已停止自动衔接，请在原工作流核对后继续。')
        if project.get('script_origin'):
            await self.start_rewrite(value,project)
            return
        source=downloads.get_source(owner,value['source_id']) if value.get('source_id') else None
        if not source:
            source=self.source(owner,value['work'])
            if source:value['source_id']=source['id']
        if not source:
            if not value.get('download_id'):
                with self.lock:
                    job=self.active_download(owner,value['work'])
                    value['download_shared']=bool(job)
                    if not job:job=downloads.create_download(owner,f'topic-download:{value["id"]}:{value["attempt"]}',value['work']['url'],value['project_id'])
                value['download_id']=job['id']
                with self.store.transaction() as db:self.save(db,value)
            job=downloads.get_download(owner,value['download_id'])
            if job['status'] in {'failed','cancelled','interrupted'}:raise self.error(409,'download_failed',job.get('error',{}).get('message') or '视频提取未完成，可继续。')
            if job['status']!='succeeded':
                value.update(status='running',stage='download',message=job['stage'])
                with self.store.transaction() as db:self.save(db,value)
                return
            source=downloads.get_source(owner,job['video_source_id']);value['source_id']=source['id']
        texts=[t for t in source.get('texts',[]) if t['kind'] in {'transcript','user_correction'} and t.get('text','').strip()]
        if not texts:
            if not value.get('transcription_id'):
                shared=source.get('transcription_job_id') if source.get('transcription_status') in {'queued','running'} else None
                value['transcription_shared']=bool(shared)
                # The existing manager queues the expensive ASR itself. Keep its
                # short submission atomic with this coordinator's checkpoint.
                job={'id':shared} if shared else downloads.create_transcription(owner,source['id'],f'topic-transcript:{value["id"]}:{value["attempt"]}',value['project_id'])
                value['transcription_id']=job['id']
                with self.store.transaction() as db:saved=self.save(db,value)
                if not saved:
                    if not shared:downloads.cancel_transcription(owner,source['id'],job['id'])
                    return
            job=downloads.get_transcription(owner,source['id'],value['transcription_id'])
            if job['status'] in {'failed','cancelled','interrupted'}:raise self.error(409,'transcription_failed','视频已保存，原稿提取未完成，可继续。')
            if job['status']!='succeeded':
                value.update(status='running',stage='transcribe',message=job['stage'])
                with self.store.transaction() as db:self.save(db,value)
                return
            source=downloads.get_source(owner,source['id']);texts=[t for t in source['texts'] if t['kind'] in {'transcript','user_correction'} and t.get('text','').strip()]
        if not texts:raise self.error(409,'source_required','没有可用于改写的完整原稿。')
        from .video_copy import ProjectInputs,RewriteStart
        if self.get(owner,value['id'])['status']=='cancelled':return
        if project['source_id']!=source['id'] or project['text_id']!=texts[-1]['id']:
            binding=ProjectInputs(expected_version=project['version'],source_id=source['id'],text_id=texts[-1]['id'])
            value['binding']=binding.model_dump()
            with self.store.transaction() as db:self.save(db,value)
            project=actions.update_inputs(owner,project['id'],binding)['project']
            value['project_version']=project['version']
            with self.store.transaction() as db:self.save(db,value)
        await self.start_rewrite(value,project)

    async def start_rewrite(self,value,project):
        from .video_copy import RewriteStart
        if self.get(value['user_id'],value['id'])['status']=='cancelled':return
        result=await self.app.state.video_copy_actions.rewrite(value['user_id'],project['id'],RewriteStart(request_id=f'topic-rewrite:{value["id"]}:{value["attempt"]}',expected_project_version=project['version'],rewrite_mode=value['input']['mode'],expected_profile_version=value['input']['expected_profile_version'],candidate_mode=True))
        run=result.get('run',result);value.update(run_id=run['id'],stage='rewrite',status='running',message='AI正在改写')
        with self.store.transaction() as db:self.save(db,value)


def register_topic_library(app,authenticated,error):
    manager=app.state.topic_library=TopicLibrary(app,error)
    router=APIRouter(prefix='/api/topic-library')
    from .topic_radar import register_radar
    register_radar(router,manager,authenticated)
    @router.get('/items')
    def items(limit:int=60,offset:int=0,auth=Depends(authenticated)):
        owner=str(auth['user']['id']);limit=max(1,min(limit,100));offset=max(0,offset)
        with manager.store.transaction() as db:
            rows=db.execute('SELECT value FROM topic_works WHERE user_id=? ORDER BY rowid DESC LIMIT ? OFFSET ?',(owner,limit,offset)).fetchall()
            total=db.execute('SELECT count(*) FROM topic_works WHERE user_id=?',(owner,)).fetchone()[0]
        return {'items':[json.loads(r['value']) for r in rows],'total':total}
    @router.get('/jobs')
    def jobs(summary:bool=False,auth=Depends(authenticated)):
        with manager.store.transaction() as db:
            rows=db.execute('SELECT value FROM topic_jobs WHERE user_id=? ORDER BY rowid DESC LIMIT 30',(str(auth['user']['id']),)).fetchall()
        values=[manager.public(json.loads(r['value'])) for r in rows]
        if summary:
            values=[{**{k:v.get(k) for k in ('id','kind','status','message','updated_at','project_id')},
                     'radar':bool(v.get('input',{}).get('radar'))} for v in values]
        return {'items':values}
    @router.put('/items/{identifier}/favorite')
    def favorite(identifier:str,body:FavoriteInput,auth=Depends(authenticated)):
        with manager.store.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT value FROM topic_works WHERE id=? AND user_id=?',(identifier,str(auth['user']['id']))).fetchone()
            if not row:raise error(404,'not_found','作品不存在')
            value=json.loads(row['value']);value['favorite']=body.favorite
            db.execute('UPDATE topic_works SET value=? WHERE id=?',(encoded(value),identifier))
        return {'item':value}
    @router.get('/projects/{project_id}')
    def project_job(project_id:str,auth=Depends(authenticated)):
        with manager.store.transaction() as db:
            rows=db.execute("SELECT value FROM topic_jobs WHERE user_id=? AND kind='handoff' AND json_extract(value,'$.project_id')=? ORDER BY rowid DESC",(str(auth['user']['id']),project_id)).fetchall()
        return {'job':next((manager.public(v) for r in rows if (v:=json.loads(r['value'])).get('project_id')==project_id),None)}
    @router.post('/refresh')
    def refresh(body:RefreshInput,auth=Depends(authenticated)):
        return {'job':manager.public(manager.refresh(str(auth['user']['id']),body))}
    @router.post('/items/{identifier}/rewrite')
    def handoff(identifier:str,body:HandoffInput,auth=Depends(authenticated)):
        return {'job':manager.public(manager.handoff(str(auth['user']['id']),identifier,body))}
    @router.post('/jobs/{identifier}/resume')
    def resume(identifier:str,auth=Depends(authenticated)):
        return {'job':manager.public(manager.resume(str(auth['user']['id']),identifier))}
    @router.post('/jobs/{identifier}/cancel')
    async def cancel(identifier:str,auth=Depends(authenticated)):
        return {'job':manager.public(await manager.cancel(str(auth['user']['id']),identifier))}
    @router.post('/items/{identifier}/preview')
    def preview(identifier:str,retry:bool=False,auth=Depends(authenticated)):
        owner=str(auth['user']['id']);work=manager.work(owner,identifier);source=manager.source(owner,work)
        if work.get('kind') in {'image','normal'}:
            return {'message':'这是图文笔记，可在平台查看原文。'}
        if source and source.get('managed_file_path') and Path(source['managed_file_path']).is_file():
            return {'source_id':source['id'],'url':f'/api/media/assets/{source["asset_id"]}/file'}
        with manager.lock:
            active=manager.active_download(owner,work)
            if active:
                with manager.store.transaction() as db:
                    db.execute('INSERT INTO topic_previews VALUES(?,?,?,0) ON CONFLICT(user_id,work_id) DO UPDATE SET download_id=excluded.download_id',(owner,identifier,active['id']))
                return {'download':active}
            with manager.store.transaction() as db:
                previous=db.execute('SELECT * FROM topic_previews WHERE user_id=? AND work_id=?',(owner,identifier)).fetchone()
            attempt=0
            if previous:
                job=app.state.video_downloads.get_download(owner,previous['download_id'])
                if not retry or job['status'] not in {'failed','cancelled','interrupted'}:return {'download':job}
                attempt=previous['attempt']+1
            job=app.state.video_downloads.create_download(owner,f'topic-preview:{identifier}:{attempt}',work['url'])
            with manager.store.transaction() as db:
                db.execute('INSERT INTO topic_previews VALUES(?,?,?,?) ON CONFLICT(user_id,work_id) DO UPDATE SET download_id=excluded.download_id,attempt=excluded.attempt',(owner,identifier,job['id'],attempt))
            return {'download':job}
    @router.post('/items/{identifier}/open')
    def open_original(identifier:str,auth=Depends(authenticated)):
        owner=str(auth['user']['id']);work=manager.work(owner,identifier)
        return {'job':app.state.browser_service.start(owner,BrowserRead(request_id='topic-open:'+str(uuid.uuid4()),platform=work['platform'],operation='work',url=work['url'],start_paused=True))}
    app.include_router(router)
