"""Daily browser research, evidence-backed model output and existing writing handoff."""
import hashlib
import json
import threading
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Literal

from fastapi import APIRouter,Depends
from pydantic import Field

from .ip_profile import StrictInput,encoded
from .creator import build_context
from .browser_service import BrowserRead,now
from .creation import Topic
from .benchmark import Finding
from .business_number_store import assign_number


class Subscriptions(StrictInput):
    source_ids:list[str]=Field(default_factory=list,max_length=10)
    enabled:bool=False


class DailyStart(StrictInput):
    request_id:str=Field(min_length=1,max_length=128)
    source_ids:list[str]=Field(default_factory=list,max_length=10)


class DailyResult(StrictInput):
    summary:str=Field(min_length=1,max_length=3000)
    findings:list[Finding]=Field(min_length=1,max_length=30)
    recommendations:str=Field(default='',max_length=5000)
    limitations:str=Field(default='',max_length=3000)
    topics:list[Topic]=Field(min_length=1,max_length=5)


def register_daily_topics(app,authenticated,error):
    router=APIRouter(prefix='/api/daily-topics')
    lock=threading.RLock()
    def schema(db):
        db.execute('CREATE TABLE IF NOT EXISTS daily_topic_batches(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))')
        db.execute('CREATE TABLE IF NOT EXISTS browser_subscriptions(user_id TEXT PRIMARY KEY,value TEXT NOT NULL)')
    def load(db,user,identifier):
        schema(db)
        row=db.execute('SELECT value FROM daily_topic_batches WHERE user_id=? AND id=?',(str(user),identifier)).fetchone()
        if not row:raise error(404,'not_found','选题记录不存在')
        return json.loads(row['value'])
    def save(db,value):
        value['updated_at']=now()
        db.execute('UPDATE daily_topic_batches SET value=? WHERE id=?',(encoded(value),value['id']))
    def get_subscriptions(user):
        with app.state.store.transaction() as db:
            schema(db)
            row=db.execute('SELECT value FROM browser_subscriptions WHERE user_id=?',(str(user),)).fetchone()
            return json.loads(row['value']) if row else {'source_ids':[],'enabled':False}
    def sources(db,user,ids):
        if not ids or len(set(ids))!=len(ids):raise error(400,'invalid_request','请选择一至十个不同的对标账号。')
        result=[]
        identities=set()
        for identifier in ids:
            row=db.execute('SELECT value FROM benchmark_sources WHERE id=? AND user_id=?',(identifier,str(user))).fetchone()
            if not row:raise error(404,'not_found','对标资料不存在')
            source=json.loads(row['value'])
            if source['kind']!='account':raise error(400,'account_required','每日选题需要选择对标账号。')
            from .discovery import homepage_identity
            pf=next((p for p in ('douyin','xiaohongshu') if homepage_identity(source['url'],p)),None)
            if not pf:raise error(400,'homepage_required','请先保存抖音或小红书的标准账号主页链接。')
            identity=homepage_identity(source['url'],pf)
            if identity in identities:raise error(400,'duplicate_account','同一个对标账号只需要选择一份资料。')
            identities.add(identity)
            result.append({**source,'platform':pf})
        return result
    def start(user,body):
        ids=body.source_ids or get_subscriptions(user)['source_ids']
        payload=encoded({'source_ids':ids})
        with lock:
            with app.state.store.transaction() as db:
                schema(db)
                row=db.execute('SELECT value,payload FROM daily_topic_batches WHERE user_id=? AND request_id=?',(str(user),body.request_id)).fetchone()
                if row:
                    if row['payload']!=payload:raise error(409,'idempotency_conflict','此请求编号已用于另一组选题。')
                    return json.loads(row['value'])
                selected=sources(db,user,ids)
                context=build_context(db,user,error,'topic')
                if context['profile'] is None:raise error(409,'profile_required','请先确认保存我的 IP 档案。')
                value={'id':str(uuid.uuid4()),'status':'collecting','created_at':now(),'updated_at':now(),
                    'date':datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat(),
                    'context':context,'sources':selected,'jobs':[],'evidence':[],'topics':[],
                    'report_id':None,'creation_id':None,'submission':None}
                assign_number(db,'daily_topic_batches',user,value)
                db.execute('INSERT INTO daily_topic_batches VALUES(?,?,?,?,?)',(value['id'],str(user),body.request_id,payload,encoded(value)))
            try:
                for source in selected:
                    job=app.state.browser_service.start(user,BrowserRead(request_id='daily:'+value['id']+':'+source['id'],
                        platform=source['platform'],operation='account',url=source['url'],limit=20,background=True))
                    value['jobs'].append(job['id'])
                    with app.state.store.transaction() as db:save(db,value)
            except Exception:
                for jid in value['jobs']:app.state.browser_service.cancel(user,jid)
                value['status']='failed'
                with app.state.store.transaction() as db:save(db,value)
                raise
            return value
    def context(user,identifier):
        with app.state.store.transaction() as db:value=load(db,user,identifier)
        jobs=[app.state.browser_service.get(user,jid) for jid in value['jobs']]
        return {**value,'job_states':jobs}
    def prepare(user,identifier):
        with lock:
            value=context(user,identifier)
            if value['status'] in {'ready','completed'}:return value
            if any(j['status'] in {'queued','reading','waiting_user'} for j in value['job_states']):
                raise error(409,'browser_read_pending','平台资料仍在读取，请稍后整理选题。')
            evidence=[]
            for job in value['job_states']:
                if job['status'] in {'succeeded','partial'} and ((job.get('result') or {}).get('text') or (job.get('result') or {}).get('items')):
                    evidence.append(app.state.browser_service.import_source(user,job['id'],as_evidence=True))
            if not evidence:raise error(409,'browser_evidence_missing','没有取得可引用的资料，请完成平台登录后重试。')
            value.update(status='ready',evidence=evidence)
            value.pop('job_states',None)
            with app.state.store.transaction() as db:save(db,value)
            return value
    def submit(user,identifier,body):
        with lock:
            value=prepare(user,identifier)
            if value['status']=='completed':
                if value.get('submission')!=body.model_dump():
                    raise error(409,'idempotency_conflict','本次选题已保存，请恢复原结果或新建一轮。')
                return value
            allowed={s['id']:s for s in value['evidence']}
            if {f.source_id for f in body.findings}!=set(allowed):raise error(400,'invalid_evidence','每份读取资料都需要真实摘录。')
            for finding in body.findings:
                if finding.excerpt not in allowed[finding.source_id]['evidence_text']:
                    raise error(400,'invalid_evidence','分析摘录必须来自本次读取的原文。')
            for topic in body.topics:
                if not topic.source_refs or any(ref.removeprefix('source:') not in allowed for ref in topic.source_refs):
                    raise error(400,'invalid_evidence','每个选题必须引用本次读取的来源。')
            with app.state.store.transaction() as db:
                latest=build_context(db,user,error,'topic')
                if latest['versions']!=value['context']['versions']:
                    raise error(409,'context_stale','人设或运营计划已变化，请重新生成今日选题。')
                for source in value['sources']:
                    row=db.execute('SELECT version FROM benchmark_sources WHERE id=? AND user_id=?',(source['id'],str(user))).fetchone()
                    if not row or row['version']!=source['version']:raise error(409,'context_stale','对标资料已变化，请重新读取。')
                data=body.model_dump()
                if value.get('submission') and value['submission']!=data:
                    raise error(409,'idempotency_conflict','本次已有保存中的选题，请恢复原结果。')
                value['submission']=data;save(db,value)
            report=app.state.benchmark_report_submit(user,{'request_id':'daily-report:'+identifier,
                'profile_version':value['context']['versions']['profile'],
                'source_versions':[{'source_id':s['id'],'version':s['version']} for s in value['evidence']],
                **body.model_dump(exclude={'topics'})})['report']
            creation=app.state.creation_create(user,{'request_id':'daily-creation:'+identifier,'format':'script',
                'brief':'根据今日对标资料，结合我的人设策划口播。','report_ids':[report['id']]})['creation']
            topics=[{**t.model_dump(),'source_refs':['report:'+report['id']]} for t in body.topics]
            creation=app.state.creation_topics_submit(user,creation['id'],{'expected_version':creation['version'],
                'request_id':'daily-topics:'+identifier,'topics':topics})['creation']
            value.update(status='completed',report_id=report['id'],creation_id=creation['id'],topics=topics)
            with app.state.store.transaction() as db:save(db,value)
            return value
    @router.get('/subscriptions')
    def subscriptions(auth=Depends(authenticated)):return get_subscriptions(auth['user']['id'])
    @router.put('/subscriptions')
    def put_subscriptions(body:Subscriptions,auth=Depends(authenticated)):
        user=auth['user']['id']
        with app.state.store.transaction() as db:
            schema(db)
            if body.source_ids:sources(db,user,body.source_ids)
            elif body.enabled:raise error(400,'account_required','请先选择对标账号。')
            db.execute('INSERT INTO browser_subscriptions VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value',(str(user),encoded(body.model_dump())))
        return body.model_dump()
    @router.post('/batches')
    def create(body:DailyStart,auth=Depends(authenticated)):return {'batch':start(auth['user']['id'],body)}
    @router.get('/batches')
    def listing(auth=Depends(authenticated)):
        with app.state.store.transaction() as db:
            schema(db)
            ids=[r['id'] for r in db.execute('SELECT id FROM daily_topic_batches WHERE user_id=? ORDER BY rowid DESC LIMIT 10',(str(auth['user']['id']),))]
        return {'items':[context(auth['user']['id'],i) for i in ids]}
    @router.get('/batches/{identifier}')
    def get(identifier:str,auth=Depends(authenticated)):return {'batch':context(auth['user']['id'],identifier)}
    @router.post('/batches/{identifier}/prepare')
    def prep(identifier:str,auth=Depends(authenticated)):return {'batch':prepare(auth['user']['id'],identifier)}
    @router.post('/batches/{identifier}/result')
    def result(identifier:str,body:DailyResult,auth=Depends(authenticated)):return {'batch':submit(auth['user']['id'],identifier,body)}
    app.include_router(router)
    last_check={}
    def schedule(user):
        import time
        if time.monotonic()-last_check.get(str(user),0)<60:return
        last_check[str(user)]=time.monotonic()
        settings=get_subscriptions(user)
        if not settings['enabled']:return
        day=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
        with app.state.store.transaction() as db:
            versions=[]
            for identifier in settings['source_ids']:
                row=db.execute('SELECT version FROM benchmark_sources WHERE id=? AND user_id=?',(identifier,str(user))).fetchone()
                versions.append([identifier,row['version'] if row else None])
        fingerprint=hashlib.sha256(encoded(versions).encode()).hexdigest()[:12]
        try:
            from . import radar_collection
            with app.state.store.transaction() as db:
                radar=db.execute('SELECT value FROM radar_settings WHERE user_id=?',(str(user),)).fetchone()
            if radar:
                signature=hashlib.sha256(encoded([versions,radar[0]]).encode()).hexdigest()[:20]
                radar_collection.scheduled(app.state.topic_library,user,day,signature)
                return
            from .topic_library import RefreshInput
            app.state.topic_library.refresh(user,RefreshInput(request_id='scheduled:'+day+':'+fingerprint,source_ids=settings['source_ids']))
        except Exception as exc:
            app.state.support_diagnostics.record('daily_topics_schedule_failed',error_type=type(exc).__name__)
    app.state.daily_topics_schedule=schedule
