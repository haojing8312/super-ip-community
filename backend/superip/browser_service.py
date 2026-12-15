"""Account-scoped browser jobs. The native desktop owns all website sessions."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, quote

from fastapi import APIRouter, Depends, Request
from pydantic import Field, StrictBool, model_validator

from .ip_profile import StrictInput, encoded
from .manual_publishing_models import ManualSurfaceEvent
from .account_analytics import AccountAnalytics, AccountEvent
from .business_number_store import assign_number
from .diagnostics.error_details import redact_error

ACTIVE = {'queued', 'reading', 'waiting_user'}
PLATFORMS = {'douyin': '抖音', 'xiaohongshu': '小红书', 'webpage': '文章网页'}


def now():
    return datetime.now(timezone.utc).isoformat()


def platform_url(platform, url):
    if platform == 'webpage':
        from .article_content import public_url
        return public_url(url)
    p = urlsplit(url)
    hosts = {'douyin.com', 'www.douyin.com', 'v.douyin.com','iesdouyin.com','www.iesdouyin.com'} if platform == 'douyin' else {
        'xiaohongshu.com', 'www.xiaohongshu.com', 'xhslink.com', 'xhslink.cn'}
    try:
        valid = p.scheme == 'https' and p.hostname in hosts and p.port in (None,443) and not p.username and not p.password
    except ValueError:
        valid = False
    if not valid or any(c.isspace() for c in url):
        raise ValueError('请使用对应平台的 HTTPS 作品或账号链接')
    return url


def public_asset_url(value):
    """Only known public platform/CDN hosts; never accept local-network image URLs."""
    if not isinstance(value,str) or len(value)>8000:return ''
    try:
        p=urlsplit(value);host=p.hostname or ''
        domains=('douyinpic.com','douyincdn.com','byteimg.com','ibytedtos.com','bytecdn.cn','xhscdn.com','xiaohongshu.com')
        return value if p.scheme=='https' and not p.username and not p.password and p.port in (None,443) and any(host==d or host.endswith('.'+d) for d in domains) else ''
    except ValueError:return ''


class BrowserRead(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    platform: Literal['douyin','xiaohongshu','webpage']
    operation: Literal['connect','account','work','search','article']
    url: str = Field(default='', max_length=4000)
    keyword: str = Field(default='', max_length=120)
    limit: int = Field(default=20, ge=1, le=30)
    start_paused: StrictBool = False
    background: StrictBool = False
    account_id: str | None = Field(default=None, max_length=200)

    @model_validator(mode='after')
    def valid_target(self):
        if not self.request_id.strip(): raise ValueError('Missing request ID')
        if (self.platform == 'webpage') != (self.operation == 'article'):
            raise ValueError('网页来源只能使用文章读取')
        if self.platform == 'webpage' and self.account_id:
            raise ValueError('文章读取不使用发布账号')
        if self.operation in {'account','work','article'}:
            platform_url(self.platform, self.url)
        elif self.operation == 'search' and not self.keyword.strip():
            raise ValueError('请输入搜索关键词')
        return self

    def target(self):
        if self.operation == 'connect':
            return 'https://www.douyin.com/user/self' if self.platform=='douyin' else 'https://www.xiaohongshu.com/explore'
        if self.operation == 'search':
            return ('https://www.douyin.com/search/' + quote(self.keyword,safe='') if self.platform=='douyin' else
                    'https://www.xiaohongshu.com/search_result/?keyword=' + quote(self.keyword,safe=''))
        return self.url


class HostEvent(StrictInput):
    job_id: str
    lease: str
    state: Literal['reading','waiting_user','succeeded','partial','failed','cancelled']
    message: str = Field(default='',max_length=500)
    stage: str = Field(default='',max_length=60)
    elapsed_ms: int = Field(default=0,ge=0)
    ui_owned: StrictBool = False
    result: dict = Field(default_factory=dict)


class NativeProfileEvent(StrictInput):
    host_id: str = Field(min_length=1, max_length=100)
    profile_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    port: int | None = Field(default=None, ge=1024, le=65535)
    error: str | None = Field(default=None, max_length=500)
    ui_owned: StrictBool = False


class BrowserAccountChoice(StrictInput):
    platform: Literal['douyin', 'xiaohongshu']
    account_id: str = Field(min_length=1, max_length=200)


def normalized_result(platform, data):
    """Do not persist arbitrary network responses, headers or browser secrets."""
    if platform == 'webpage' and data.get('html'):
        from .article_content import extract_article
        return {**extract_article(data), 'observed_at': now(), 'items': []}
    if len(encoded(data)) > 700_000: raise ValueError('读取结果超过本次范围')
    items=[]
    seen=set()
    if not isinstance(data.get('items',[]),list) or not isinstance(data.get('errors',[]),list):
        raise ValueError('Invalid result lists')
    for raw in data.get('items',[])[:30]:
        if not isinstance(raw,dict): continue
        identifier=str(raw.get('id') or '')[:100]
        if not identifier or identifier in seen: continue
        url=str(raw.get('url') or '')
        if url:
            try: platform_url(platform,url)
            except ValueError: continue
        seen.add(identifier)
        counts=raw.get('metrics') if isinstance(raw.get('metrics'),dict) else {}
        metrics={k:v if type(v) is int and 0<=v<=10**15 else None for k,v in
                 ((k,counts.get(k)) for k in ('likes','comments','saves','shares','views'))}
        account_url=str(raw.get('account_url') or '')[:1500]
        if account_url:
            try:platform_url(platform,account_url)
            except ValueError:account_url=''
        items.append({'id':identifier,'url':url,'title':str(raw.get('title') or '')[:1500],
                      'author':str(raw.get('author') or '')[:100],
                      'account_url':account_url,
                      'published_at':str(raw.get('published_at') or '')[:80] or None,
                      'metrics':metrics,'observed_at':now(),'kind':str(raw.get('kind') or 'work')[:20]})
        if type(raw.get('pinned')) is bool:
            items[-1]['pinned']=raw['pinned']
        items[-1].update(cover_url=public_asset_url(raw.get('cover_url')),
            description=str(raw.get('description') or '')[:6000],
            duration_seconds=raw.get('duration_seconds') if type(raw.get('duration_seconds')) in (int,float) and 0<raw['duration_seconds']<86400 else None,
            metric_display={k:str(v)[:30] for k,v in (raw.get('metric_display') if isinstance(raw.get('metric_display'),dict) else {}).items() if k in metrics and isinstance(v,str)},
            source_text=str(raw.get('source_text') or '')[:24000])
    url=str(data.get('url') or '')
    if url: platform_url(platform,url)
    fans=data.get('author_followers')
    return {'url':url,'title':str(data.get('title') or '')[:300],
            'author_followers':fans if type(fans) is int and 0<=fans<=10**12 else None,
            'text':str(data.get('text') or '')[:24000],'items':items,
            'observed_at':now(),'coverage':'本次页面实际读取范围，不代表平台或账号全部内容；发布时间缺失的作品不能认定为今日新作。',
            'login_verified':data.get('login_verified') is True,
            'errors':[{k:redact_error(e.get(k) or '')[:400] for k in ('stage','code','message','method')}
                      for e in data.get('errors',[])[:20] if isinstance(e,dict)]}


class BrowserService:
    def __init__(self, store, root, error):
        self.store,self.root,self.error=store,Path(root),error
        self.lock=threading.RLock()
        self.host=None
        self.required=os.environ.get('SUPERIP_EMBEDDED_BROWSER')=='1'
        self.media={}
        self.token=secrets.token_urlsafe(32)
        self.root.mkdir(parents=True,exist_ok=True)
        file=self.root/'browser-host.key'
        temporary=file.with_suffix('.tmp')
        temporary.write_text(self.token,encoding='utf-8');temporary.replace(file)
        with store.transaction() as db:
            from .topic_library import schema
            schema(db)
            db.execute('CREATE TABLE IF NOT EXISTS browser_jobs(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))')
            db.execute("CREATE INDEX IF NOT EXISTS browser_active_owner ON browser_jobs(json_extract(value,'$.status'),user_id)")
            for row in db.execute("SELECT id,value FROM browser_jobs WHERE json_extract(value,'$.status') IN ('queued','reading','waiting_user')").fetchall():
                value=json.loads(row['value'])
                if value['status'] in ACTIVE:
                    value.update(status='interrupted',message='工作台已重启，已有结果保留，请重新读取。',lease=None,updated_at=now())
                    db.execute('UPDATE browser_jobs SET value=? WHERE id=?',(encoded(value),row['id']))

        from .browser_sessions import NativeSessions
        self.sessions = NativeSessions(self)
        self.analytics = AccountAnalytics(self)

    def _save(self,db,value):
        value['updated_at']=now()
        db.execute('UPDATE browser_jobs SET value=? WHERE id=?',(encoded(value),value['id']))

    def _row(self,db,owner,identifier):
        row=db.execute('SELECT value FROM browser_jobs WHERE id=? AND user_id=?',(identifier,str(owner))).fetchone()
        if row is None: raise self.error(404,'not_found','读取任务不存在')
        return json.loads(row['value'])

    def public(self,value):
        result = {k:v for k,v in value.items() if k not in {'lease','user_id'} and not k.startswith('_')}
        if value.get('input', {}).get('platform') == 'webpage' and result.get('result'):
            from .article_wechat import public_snapshot
            result['result'] = public_snapshot(result['result'])
        return result

    def article_capture(self, owner, identifier):
        """Private, owned handoff; signed media URLs never enter public responses."""
        with self.lock, self.store.transaction() as db:
            value = self._row(db, owner, identifier)
            if value['input']['platform'] != 'webpage':
                raise self.error(409, 'article_capture_required', '请使用文章读取结果')
            return value.get('result')

    def available(self):
        return bool(self.host and time.monotonic()-self.host['seen']<20)

    def startup_failure(self):
        from .diagnostics.safe_io import read_json
        startup,_=read_json(self.root,self.root/'browser-host-failure.json',16384)
        return {k:redact_error(startup.get(k,'')) for k in ('stage','code','message','at')} if isinstance(startup,dict) else None

    def diagnostics(self,owner):
        jobs=[]
        for job in self.listing(owner)[:20]:
            jobs.append({'id':job['id'],'status':job['status'],'platform':job['input']['platform'],
                         'operation':job['input']['operation'],'updated_at':job['updated_at'],
                         'history':job.get('history',[]), 'errors':(job.get('result') or {}).get('errors',[])})
        return {'available':self.available(),'startup_failure':self.startup_failure(),'jobs':jobs}

    def start(self,owner,body,*,radar=False,lead=None):
        if lead:
            channel = (lead.get('config') or {}).get('platform','douyin')
            if body.platform != {'douyin':'douyin','xhs':'xiaohongshu'}.get(channel) or body.operation not in ('connect','account','search','work'):
                raise self.error(400,'invalid_request','获客平台与读取请求不一致')
            profile = self.sessions.profiles.get(owner, lead['profile'])
            if profile['platform'] != channel:
                raise self.error(409,'account_mismatch','请选择对应平台的账号')
        elif radar:
            if body.operation not in ('account','search') or body.platform not in ('douyin','xiaohongshu') or not body.background:
                raise self.error(400,'invalid_request','雷达仅支持后台读取对标主页与搜索结果')
            profile = self.sessions.profiles.for_radar(owner,body.platform)
        else:
            profile = self.sessions.profiles.for_reading(owner, body.platform, body.account_id)
        profile = {'profile_id': profile['id'], 'platform': profile['platform'],
                   'directory': self.sessions.profiles.relative_directory(owner, profile['id']),
                   'expected_identity_hash':self.sessions.profiles.identity_hash(owner,profile['id'])}
        if radar:profile['native_read']=True
        if lead:
            expected = profile['expected_identity_hash']
            if expected and lead.get('identity') and expected != lead['identity']:
                raise self.error(409,'account_mismatch','原账号已变化，请重新选择')
            profile.update(lead_read=True,expected_identity_hash=expected or lead.get('identity'))
        with self.lock,self.store.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            payload=encoded(body.model_dump(exclude={'request_id'}))
            row=db.execute('SELECT value,payload FROM browser_jobs WHERE user_id=? AND request_id=?',(str(owner),body.request_id)).fetchone()
            if row:
                previous=encoded(BrowserRead(request_id=body.request_id,**json.loads(row['payload'])).model_dump(exclude={'request_id'}))
                if previous!=payload: raise self.error(409,'idempotency_conflict','此请求编号已用于其他读取任务')
                return self.public(json.loads(row['value']))
            if not self.available(): raise self.error(409,'browser_desktop_required','请在超级 IP 工作台桌面窗口中使用内置浏览器。')
            active=db.execute("SELECT count(*) FROM browser_jobs WHERE user_id=? AND json_extract(value,'$.status') IN ('queued','reading','waiting_user')",(str(owner),)).fetchone()[0]
            if active>=12:
                raise self.error(409,'browser_queue_full','等待中的读取任务较多，请先完成或停止部分任务。')
            value={'id':str(uuid.uuid4()),'user_id':str(owner),'status':'queued','message':'等待读取','_profile':profile,
                   'input':body.model_dump(exclude={'request_id'}),'created_at':now(),'updated_at':now(),
                   'result':None,'lease':None,'history':[{'stage':'accepted','at':now(),'elapsed_ms':0}]}
            assign_number(db,'browser_jobs',str(owner),value)
            db.execute('INSERT INTO browser_jobs VALUES(?,?,?,?,?)',(value['id'],str(owner),body.request_id,payload,encoded(value)))
            return self.public(value)

    def get(self,owner,identifier):
        with self.lock,self.store.transaction() as db:
            value=self._row(db,owner,identifier)
            return self.public(value)

    def listing(self,owner):
        with self.lock,self.store.transaction() as db:
            values=[json.loads(r['value']) for r in db.execute('SELECT value FROM browser_jobs WHERE user_id=? ORDER BY rowid DESC LIMIT 40',(str(owner),))]
            return [self.public(v) for v in values]

    def reconcile(self):
        """Executor watchdog, never a side effect of a status GET."""
        available=self.available()
        if not available:self.sessions.invalidate()
        with self.lock,self.store.transaction() as db:
            for row in db.execute("SELECT value FROM browser_jobs WHERE json_extract(value,'$.status') IN ('reading','waiting_user')").fetchall():
                value=json.loads(row['value'])
                try:age=(datetime.now(timezone.utc)-datetime.fromisoformat(value['updated_at'])).total_seconds()
                except (ValueError,TypeError):age=0
                stalled=value['status']=='reading' and age>180
                human_expired=value['status']=='waiting_user' and age>600
                if not available or stalled or human_expired:
                    if value.get('_profile'):
                        self.sessions.release(value['_profile']['profile_id'], 'read:'+value['id'])
                    message=('人工操作等待已暂停，已保存资料保留，可继续。' if human_expired else
                             '页面读取长时间未更新，已有结果保留，可继续。' if stalled else
                             '平台窗口暂时断开，已有结果保留，可继续。')
                    value.update(status='interrupted',message=message,lease=None)
                    self._save(db,value)

    def cancel(self,owner,identifier):
        with self.lock,self.store.transaction() as db:
            value=self._row(db,owner,identifier)
            if value.get('_profile'):
                self.sessions.release(value['_profile']['profile_id'], 'read:'+value['id'])
            if value['status'] in ACTIVE:
                value.update(status='cancelled',message='已停止，已读取的资料保留。',lease=None)
                self._save(db,value)
            self.media.pop(identifier,None)
            return self.public(value)

    def poll(self,owner,host_id):
        with self.lock,self.store.transaction() as db:
            if self.available() and self.host['id']!=host_id:
                return {'standby':True,'job':None}
            replaced=bool(self.host and self.host['id']!=host_id)
            self.host={'id':host_id,'seen':time.monotonic()}
            self.sessions.poll(owner, host_id)
            rows=db.execute("SELECT value FROM browser_jobs WHERE json_extract(value,'$.status') IN ('queued','reading','waiting_user') ORDER BY rowid").fetchall()
            for row in rows:
                value=json.loads(row['value'])
                if value['status'] in ACTIVE and value['user_id']!=str(owner):
                    value.update(status='interrupted',message='工作台账号已变化，本次读取已停止。',lease=None)
                    self._save(db,value)
            jobs=[json.loads(r['value']) for r in db.execute("SELECT value FROM browser_jobs WHERE user_id=? AND json_extract(value,'$.status') IN ('queued','reading','waiting_user') ORDER BY rowid",(str(owner),))]
            current=next((v for v in jobs if v['status']=='reading' or (v['status']=='waiting_user' and v.get('ui_owned'))),None)
            if current is None:
                from .browser_publish_platforms import BrowserPublishError
                for candidate in (v for v in jobs if v['status']=='queued'):
                    try:
                        if candidate.get('_profile'):
                            self.sessions.reserve(owner, candidate['_profile']['profile_id'], 'read', token='read:'+candidate['id'], validated=True)
                        current=candidate
                        break
                    except BrowserPublishError as exc:
                        if exc.code not in {'browser_account_busy','browser_account_in_use'}:raise
                        if candidate.get('message')!=exc.message:
                            candidate['message']=exc.message;self._save(db,candidate)
                if current:
                    current.update(status='reading',message='正在读取平台页面',lease=secrets.token_urlsafe(24),started_at=now())
                    self._save(db,current)
            if current is None:
                current=next((v for v in jobs if v['status']=='waiting_user'),None)
            if current and replaced:
                if current.get('_profile'):
                    self.sessions.reserve(owner, current['_profile']['profile_id'], 'read', token='read:'+current['id'], validated=True)
                current['lease']=secrets.token_urlsafe(24)
                self._save(db,current)
            return {'owner':str(owner),'job':current}

    def receive(self,owner,event):
        with self.lock,self.store.transaction() as db:
            value=self._row(db,owner,event.job_id)
            if value['status'] not in ACTIVE or not value.get('lease') or not hmac.compare_digest(value['lease'],event.lease):
                raise self.error(409,'browser_lease_expired','此读取已结束或账号已变化。')
            try:
                result=normalized_result(value['input']['platform'],event.result) if event.result else value.get('result')
            except (ValueError,TypeError) as exc:
                raise self.error(400,'invalid_browser_result','平台读取结果格式无效。') from exc
            if (value.get('_profile') or {}).get('native_read') and event.state in ('succeeded','partial') and not (result or {}).get('login_verified'):
                raise self.error(409,'unverified_account','请在工作台确认平台账号后再试。')
            if (value.get('_profile') or {}).get('lead_read') and event.state in ('partial','succeeded'):
                from .community_runtime.lead_browser import capture
                try:
                    value['_lead'] = capture(value, event.result)
                except ValueError as exc:
                    event.state = 'failed'
                    event.message = str(exc)
                    result = None
                if result:
                    result['text'] = ''
            value.update(status=event.state,message=event.message,result=result)
            value['ui_owned']=event.ui_owned
            if event.stage:
                value['history']=(value.get('history',[])+[{'stage':redact_error(event.stage),
                    'at':now(),'elapsed_ms':event.elapsed_ms}])[-40:]
            if event.state not in ACTIVE: value.update(lease=None,completed_at=now())
            if event.state not in ACTIVE and value.get('_profile'):
                self.sessions.release(value['_profile']['profile_id'], 'read:'+value['id'])
            self._save(db,value)
            from .topic_library import ingest
            if not (value.get('_profile') or {}).get('lead_read'):
                ingest(db,str(owner),value)
            if event.result.get('_media'):
                self.media[value['id']]=event.result['_media']
            return self.public(value)

    def wait(self,owner,body,stop=None,timeout=120):
        job=self.start(owner,body)
        remaining=float(timeout);human_remaining=600.;last=time.monotonic()
        while remaining>0 and human_remaining>0:
            if stop and stop.is_set():
                self.cancel(owner,job['id']); return self.get(owner,job['id'])
            tick=time.monotonic();elapsed=tick-last;last=tick
            if job['status']=='waiting_user':human_remaining-=elapsed
            else:remaining-=elapsed
            if remaining<=0 or human_remaining<=0:break
            job=self.get(owner,job['id'])
            if job['status'] not in ACTIVE:return job
            time.sleep(.25)
        self.cancel(owner,job['id'])
        raise self.error(409,'browser_read_timeout','读取等待超时，已有资料保留，可在平台页面完成验证后重试。')

    def close(self):
        self.sessions.close()
        self.host=None
        self.media.clear()

    def import_source(self,owner,identifier,*,as_evidence=False):
        from .benchmark import SourceInput,create_source
        with self.lock,self.store.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            job=self._row(db,owner,identifier)
            if job['input']['platform'] == 'webpage':
                raise self.error(409, 'article_import_required', '请从文章来源中采用这份资料')
            result=job.get('result') or {}
            if job['status'] not in {'succeeded','partial'} or not (result.get('text') or result.get('items')):
                raise self.error(409,'browser_result_required','请先完成平台内容读取。')
            lines=[f"来源：{result.get('url') or job['input'].get('url')}",f"读取时间：{result.get('observed_at')}",result.get('coverage','')]
            if result.get('text'):lines.append(result['text'])
            for item in result.get('items',[]):
                lines.append(encoded(item))
            authors={item.get('author','').strip() for item in result.get('items',[]) if item.get('author','').strip()}
            title=(result.get('title') or '').strip() or ((next(iter(authors))+' · '+PLATFORMS[job['input']['platform']]+'账号')
                if job['input']['operation']=='account' and len(authors)==1 else PLATFORMS[job['input']['platform']]+'内容')
            body=SourceInput(title=title,
                kind='account' if job['input']['operation']=='account' and not as_evidence else 'work',
                url=result.get('url') or job['input'].get('url') or '',
                evidence_text='\n'.join(lines),notes='从工作台内置浏览器读取；指标为当次观察，不代表长期表现。')
            source_id=str(uuid.uuid5(uuid.NAMESPACE_URL,'superip-browser:'+str(owner)+':'+identifier))
            source=create_source(db,owner,body,identifier=source_id,retrieved=True)
            job['imported_source_id']=source['id'];self._save(db,job)
            return source


def register_browser(app, authenticated, error):
    router=APIRouter(prefix='/api/browser')
    def service():return app.state.browser_service
    @router.get('/status')
    def status(auth=Depends(authenticated)):
        return {'available':service().available(),'jobs':service().listing(auth['user']['id']),
                'startup_failure':service().startup_failure()}
    @router.get('/accounts')
    def accounts(platform:Literal['douyin','xiaohongshu'],auth=Depends(authenticated)):
        from .browser_profiles import platform_key
        owner=str(auth['user']['id'])
        with service().store.transaction() as db:
            rows=db.execute('SELECT b.account_id,a.value,d.profile_id=b.profile_id AS selected FROM native_browser_bindings b JOIN native_browser_profiles p ON p.id=b.profile_id JOIN publishing_browser_accounts a ON a.id=b.account_id AND a.user_id=b.user_id LEFT JOIN native_browser_defaults d ON d.user_id=b.user_id AND d.platform=b.platform WHERE b.user_id=? AND b.platform=? AND p.initialized=2', (owner,platform_key(platform))).fetchall()
        return {'items':[{'id':r['account_id'],'nickname':json.loads(r['value']).get('nickname','平台账号'),'selected':bool(r['selected'])} for r in rows]}
    @router.put('/account')
    def select_account(body:BrowserAccountChoice,auth=Depends(authenticated)):
        from .browser_publish_platforms import BrowserPublishError
        try:service().sessions.profiles.select(auth['user']['id'],body.platform,body.account_id)
        except BrowserPublishError as exc:raise error(409,exc.code,exc.message) from None
        return {'selected':body.account_id}
    @router.post('/jobs')
    def start(body:BrowserRead,auth=Depends(authenticated)):
        return {'job':service().start(auth['user']['id'],body)}
    @router.get('/jobs/{identifier}')
    def get(identifier:str,auth=Depends(authenticated)):
        return {'job':service().get(auth['user']['id'],identifier)}
    @router.post('/jobs/{identifier}/cancel')
    def cancel(identifier:str,auth=Depends(authenticated)):
        return {'job':service().cancel(auth['user']['id'],identifier)}
    @router.post('/jobs/{identifier}/import')
    def import_source(identifier:str,auth=Depends(authenticated)):
        return {'source':service().import_source(auth['user']['id'],identifier)}
    def host(request:Request):
        if request.headers.get('origin') or not hmac.compare_digest(request.headers.get('x-browser-host',''),service().token):
            raise error(403,'browser_host_denied','平台窗口连接无效')
        try:return authenticated(request)
        except Exception as exc:
            if getattr(exc,'status',None) in (401,403):
                service().sessions.invalidate()
                service().host=None
            raise
    @router.get('/host/next')
    def next_job(host_id:str,auth=Depends(host)):
        if not host_id or len(host_id)>100:raise error(400,'invalid_request','平台窗口标识无效')
        value = service().poll(auth['user']['id'],host_id)
        if not value.get('standby'):
            value['profiles'] = service().sessions.poll(auth['user']['id'], host_id)
            value['manual_surfaces'] = service().sessions.surfaces.poll(auth['user']['id'], host_id)
            value['account_analytics'] = service().analytics.command(str(auth['user']['id']),host_id,idle=value.get('job') is None)
        if not value.get('standby') and value.get('job') is None:
            scheduler=getattr(app.state,'daily_topics_schedule',None)
            if scheduler:scheduler(auth['user']['id'])
        return value
    @router.post('/host/event')
    def event(body:HostEvent,auth=Depends(host)):
        return {'job':service().receive(auth['user']['id'],body)}
    @router.post('/host/profile')
    def profile_event(body:NativeProfileEvent,auth=Depends(host)):
        from .browser_publish_platforms import BrowserPublishError
        try:
            service().sessions.report(auth['user']['id'], body.host_id, body.profile_id, body.port, body.error, body.ui_owned)
        except BrowserPublishError as exc:
            raise error(409, exc.code, exc.message) from None
        return {'accepted': True}
    @router.post('/host/account-analytics')
    def account_observations(body:AccountEvent,auth=Depends(host)):
        from .browser_publish_platforms import BrowserPublishError
        try:
            service().analytics.receive(str(auth['user']['id']),body)
        except BrowserPublishError as exc:
            raise error(409,exc.code,exc.message) from None
        return {'accepted':True}

    @router.post('/host/manual-surface')
    def manual_surface(body: ManualSurfaceEvent, auth=Depends(host)):
        from .browser_publish_platforms import BrowserPublishError
        try:
            return {'surface': service().sessions.surfaces.report(auth['user']['id'], body)}
        except BrowserPublishError as exc:
            raise error(409, exc.code, exc.message) from None
    app.include_router(router)
