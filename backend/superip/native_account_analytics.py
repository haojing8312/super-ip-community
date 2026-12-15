"""Foreground WebView2 reader. Only fixed creator-page operations reach the control."""
import json
import time
from hashlib import sha256
from urllib.parse import urlsplit

from . import douyin_account_reader, xhs_account_reader, creator_list_reader as lists
from .manual_publishing_models import NAMES
from .browser_publish_platforms import identity_from_response
from .native_browser_controls import allowed_navigation

IDENTITY = """const r=await fetch('/web/api/media/user/info/',{cache:'no-store'});
const body=await r.json();const u=body.user;
if(body.status_code!==0 || !u?.uid || !u.nickname)return {login:true};
if(typeof u.uid==='number' && !Number.isSafeInteger(u.uid))return {invalidIdentity:true};
const avatar=u.avatar_thumb?.url_list?.[0] || u.avatar_medium?.url_list?.[0] || u.avatar_url;
const total=u.follower_count;
const identity={uid:String(u.uid),nickname:String(u.nickname),account_followers:
  (Number.isSafeInteger(total)&&total>=0 || typeof total==='string'&&total.length<=32) ? String(total) : null,
  avatar_url:typeof avatar==='string' && avatar.startsWith('https://') && avatar.length<=8000 ? avatar : null};"""

_XHS_SELF_PATH = '/api/galaxy/user/info'
_XHS_ALT_PATH = '/api/galaxy/creator/home/personal_info'
_XHS_TOTAL = """(async()=>{
const path='/api/galaxy/creator/data/fans/overall_new';
const r=await fetch(path,{cache:'no-store',redirect:'error',signal:AbortSignal.timeout(4500)});
if(!r.ok || r.url!==location.origin+path)return null;
const v=await r.json();if(v.success===false || (v.success!==true&&v.code!==0))return null;
const n=v.data?.thirty?.fans_count;
if(!(Number.isSafeInteger(n)&&n>=0 || typeof n==='string'&&n.length<=32))return null;
const me='/api/galaxy/user/info';
const self=await fetch(me,{cache:'no-store',redirect:'error',signal:AbortSignal.timeout(2500)});
if(!self.ok || self.url!==location.origin+me)return null;
const body=await self.json();if(body.success===false || (body.success!==true&&body.code!==0))return null;
const user=body.data?.userInfo||body.data?.user_info||body.data;
const uid=user?.userId??user?.user_id??user?.userid;
return typeof uid==='string'||Number.isSafeInteger(uid)?{uid:String(uid),total:String(n)}:null;
})()"""
_XHS_PROBE = """
const r=await fetch('/api/galaxy/user/info',{cache:'no-store',redirect:'error'});
if(!r.ok || new URL(r.url).origin!==location.origin ||
    new URL(r.url).pathname!=='/api/galaxy/user/info')return null;
const body=await r.json();
if(body.success===false || (body.success!==true && body.code!==0))return null;
const u=body.data?.userInfo || body.data?.user_info || body.data;
const id=u?.user_id || u?.userId || u?.userid;
if(typeof id!=='string' && !(typeof id==='number' && Number.isSafeInteger(id) && id>0))return null;
const avatar=u.avatar || u.image || u.avatarUrl;
return {success:true,data:{userId:String(id),nickname:u.nickname || u.nickName || u.userName,
  avatar:typeof avatar==='string' && avatar.length<=8000 ? avatar : null}};
"""

def _document(url):
    parts = urlsplit(str(url))
    return parts.scheme, parts.netloc, parts.path.rstrip('/')


class XhsIdentity:
    MAX_BYTES = 65536
    """Observe self responses inside this creator window, scoped to its current document."""
    HOSTS = {'creator.xiaohongshu.com', 'edith.xiaohongshu.com', 'www.xiaohongshu.com'}
    PATHS = {'/api/galaxy/user/info', '/api/galaxy/creator/home/personal_info', '/api/sns/web/v2/user/me'}
    MAX_AGE = 22

    def __init__(self):
        self.serial = 0
        self.epoch = 0
        self.pending_bodies = []
        self.in_flight = {}
        self.reset()

    def reset(self):
        self.epoch += 1
        self.serial += 1
        self.identity = None
        self.confirmed_response = None
        self.probe = None
        self.time = 0
        self.last_probe = 0
        self.probe_path = _XHS_SELF_PATH
        self.next_path = _XHS_SELF_PATH
        self.waiting_since = time.monotonic()

    @classmethod
    def accepts(cls, url):
        scheme, host, path = _document(url)
        return scheme == 'https' and host in cls.HOSTS and path in cls.PATHS

    def replace(self, serial, value):
        if serial != self.serial:
            return
        try:
            self.identity = identity_from_response('xhs', value)
        except (TypeError, AttributeError):
            self.identity = None
        if self.identity is not None:
            user = value['data']
            user = user.get('userInfo') or user.get('user_info') or user
            avatar = user.get('avatar') or user.get('image') or user.get('avatarUrl')
            if isinstance(avatar, str) and len(avatar) <= 8000:
                self.identity['avatar_url'] = avatar
        self.time = time.monotonic()

    def requested(self, request, current):
        key = str(request.Method).upper(), str(request.Uri)
        if key[0] not in ('GET','POST') or not self.accepts(key[1]):
            return
        # Retire both the last identity and any DOM evaluation issued against it
        # as soon as the page starts looking up its account again.
        ticket = None
        if current:
            self.serial += 1
            self.identity = None
            self.confirmed_response = None
            ticket = (self.epoch,self.serial)
        # WebView2 supplies no request ID on these events. Same-URL overlaps
        # cannot be disambiguated even if they came from the same document.
        _, count = self.in_flight.get(key,(None,0))
        self.in_flight[key] = (None if count else ticket,count+1)

    def completed_request(self, request):
        key = str(request.Method).upper(), str(request.Uri)
        match = self.in_flight.get(key)
        if not match:
            return None
        ticket, count = match
        if count == 1:
            del self.in_flight[key]
        else:
            self.in_flight[key] = (ticket,count-1)
        return ticket if ticket == (self.epoch,self.serial) else None

    def observe(self, event, current):
        ticket = self.completed_request(event.Request)
        if not ticket or not current():
            return
        _, serial = ticket
        if int(event.Response.StatusCode) != 200:
            self.replace(serial, None)
            return
        if not urlsplit(str(event.Request.Uri)).query:
            self.confirmed_response = (ticket, _document(event.Request.Uri))
        try:
            # Older incomplete body tasks cannot authorize the current request.
            self.pending_bodies[:] = [(serial,event.Response.GetContentAsync(),time.monotonic())]
        except Exception:
            self.replace(serial,None)

    def poll_bodies(self):
        # Poll on the owning WinForms STA. The control may have no .NET
        # SynchronizationContext suitable for scheduling a Python continuation.
        for serial, task, received in self.pending_bodies[:]:
            if not task.IsCompleted:
                continue
            self.pending_bodies.remove((serial,task,received))
            stream = None
            try:
                stream = task.Result
                if stream is None or serial != self.serial or time.monotonic()-received>=self.MAX_AGE:
                    continue
                from System import Array, Byte
                buffer = Array.CreateInstance(Byte, 4096)
                body = bytearray()
                while count := stream.Read(buffer, 0, len(buffer)):
                    if len(body) + count > self.MAX_BYTES:
                        raise ValueError('Creator identity response too large')
                    body.extend(bytes(buffer)[:count])
                self.replace(serial, json.loads(body))
                self.time = received
            except Exception:
                self.replace(serial, None)
            finally:
                if stream is not None:
                    stream.Dispose()

    def probe_self(self,core,origin,page_url,now):
        if self.probe is not None:
            epoch, serial, task = self.probe
            target = (*_document(page_url)[:2],self.probe_path)
            if self.epoch!=epoch or self.serial>serial+1 or now-self.last_probe>=12:
                self.probe = None
                if self.epoch==epoch and self.serial==serial:
                    self.next_path = self.probe_path
            elif task.IsCompleted and self.confirmed_response == ((epoch,serial+1),target):
                self.probe = None
                # An evaluation started while the WebView was still navigating
                # can return null before the page's own matching self response.
                # Never erase a verified native body with that empty fallback.
                if not self.current():
                    try:
                        reply = json.loads(str(task.Result))
                        self.replace(serial+1,reply.get('result',{}).get('value'))
                    except Exception:
                        self.replace(serial+1,None)
        if (self.probe is not None or now-self.last_probe<15 or now-self.waiting_since<3
                or (self.current() is not None and now-self.time<=15)):
            return
        # Some WebView2 runtimes acknowledge the response but never return its
        # content stream. The fixed same-origin fetch returns only identity fields.
        # It is accepted exclusively for its single matching native request and
        # HTTP 200 response in the same document epoch. Any overlap invalidates it.
        self.last_probe = now
        if not self.current():
            self.probe_path = self.next_path
        self.next_path = _XHS_ALT_PATH if self.probe_path == _XHS_SELF_PATH else _XHS_SELF_PATH
        self.identity = None
        self.confirmed_response = None
        self.serial += 1
        epoch,serial=self.epoch,self.serial
        expression='(async()=>{if(!('+origin+'))return null;'+_XHS_PROBE.replace(_XHS_SELF_PATH,self.probe_path)+'})()'
        task=core.CallDevToolsProtocolMethodAsync('Runtime.evaluate',json.dumps(dict(
            expression=expression,awaitPromise=True,returnByValue=True)))
        self.probe=(epoch,serial,task)

    def current(self):
        return self.identity if time.monotonic() - self.time < self.MAX_AGE else None

    def attach(self,core,current):
        from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext
        def requested(_,event):
            self.requested(event.Request,current())
        def response(_,event):
            self.observe(event,current)
        for domain in self.HOSTS:
            for path in self.PATHS:
                core.AddWebResourceRequestedFilter('https://'+domain+path+'*',CoreWebView2WebResourceContext.All)
        core.WebResourceRequested+=requested
        core.WebResourceResponseReceived+=response


class CreatorList(XhsIdentity):
    """Use the current site's own date range and cursor, not a guessed POST body."""
    MAX_BYTES = 4 * 1024 * 1024

    def replace(self, serial, value):
        if serial == self.serial:
            self.identity = value
            self.time = time.monotonic()

    def consume(self):
        self.poll_bodies()
        result = self.identity
        self.identity = None
        return result


class KuaishouList(CreatorList):
    HOSTS = {'cp.kuaishou.com'}
    PATHS = {urlsplit(lists.KS_LIST).path}


class PostedNotes(CreatorList):
    HOSTS = {'creator.xiaohongshu.com'}
    PATHS = {'/api/galaxy/creator/note/user/posted','/api/galaxy/v2/creator/note/user/posted'}

    def reset(self):
        super().reset()
        self.notes = {}

    def replace(self, serial, value):
        if serial != self.serial or not isinstance(value, dict):
            return
        if value.get('success') is False or (value.get('success') is not True and value.get('code') != 0):
            return
        data = value.get('data')
        rows = data.get('notes') if isinstance(data,dict) else None
        if isinstance(rows,list):
            for row in rows:
                if isinstance(row,dict) and isinstance(row.get('id'),str):
                    self.notes[row['id']] = row


def background_panel(parent):
    from System.Drawing import Point,Size
    from System.Windows.Forms import Panel
    # Keep the WebView rendered outside the desktop client area. Hidden
    # top-level controls can suspend an official page's lazy list.
    panel=Panel()
    scale=max(1.0,parent.DeviceDpi/96.0)
    panel.Size=Size(round(1280*scale),round(860*scale))
    panel.Location=Point(-panel.Width-32,0)
    panel.TabStop=False
    parent.Controls.Add(panel)
    panel.SendToBack()
    return panel


class NativeAccountAnalytics:
    def __init__(self, host):
        self.host=host
        self.job=None
        self.form=None
        self.disposing=False
        self.session_ready=False
        self.saving_session=False
        self.retiring=False
        self.failed_handoff=None

    def _dispose_form(self):
        self.disposing=True
        try:
            if self.form is not None:
                if self.job and getattr(self.host,'account_controls',None) and getattr(self,'control',None) is not None:
                    self.host.account_controls.cancel_preservation(self.job['profile_id'],self.control)
                if getattr(self,'timer',None) is not None:
                    self.timer.Stop()
                    self.timer.Dispose()
                self.form.Dispose()
        finally:
            self.form=None
            self.timer=None
            self.session_ready=False
            self.disposing=False

    def owns_control(self, profile_id):
        return self.form is not None and self.job is not None and self.job['profile_id']==profile_id

    def close(self):
        # Standby, logout or owner change revokes the old window immediately.
        if self.saving_session and self.job:
            self.host.account_controls.cancel_preservation(self.job['profile_id'], self.control)
        self.saving_session=False
        self.failed_handoff=None
        self._dispose_form()
        self.job=None

    def _retire(self):
        if self.job['owner']!=self.host.owner:
            self.close()
            return
        self.retiring=True
        if self.failed_handoff is not None:
            self.close()
            return
        if not self.saving_session:
            self._finish({})

    def _handoff_complete(self,job,values):
        if self.job is not job:return
        self.saving_session=False
        self.failed_handoff=None
        self._dispose_form()
        if self.retiring or self.host.owner!=job['owner']:
            self.job=None
        else:
            self._event(**values)

    def _finish(self, values):
        """Hand back the browser session before acknowledging a terminal event."""
        job=self.job
        self.finished=True
        def failed():
            if self.job is not job:return
            self.saving_session=False
            if job.get('automatic'):
                self._handoff_complete(job,dict(stopped=True,message='这次未能保留登录状态，请从账号分析打开官方页面确认登录。'))
                return
            if self.retiring or self.host.owner!=job['owner']:
                self.close()
                return
            # Retain this control and the exact terminal event. It is sent once,
            # after retry succeeds or the user explicitly chooses to close.
            self.failed_handoff=values
            self.button.Text='登录状态未能保留。点此重试，关闭窗口后可能需要重新登录。'
            self.button.Enabled=True
            self.form.Show()
        if self.session_ready and job['profile_id'] not in self.host.account_controls.views:
            self.saving_session=True
            self.failed_handoff=None
            self.control.Enabled=False
            self.form.Hide()
            self.host.account_controls.preserve_session(job['profile_id'],self.control,
                lambda: self.job is job and self.host.owner==job['owner'],
                lambda:self._handoff_complete(job,values),failed)
        else:
            # A still-live control already shares WebView2's cookie manager.
            self._handoff_complete(job,values)

    def receive(self,job):
        if not job or job['owner']!=self.host.owner:
            if self.job:self._retire()
            return
        if (self.job and self.job['job_id']==job['job_id'] and self.job['token']==job['token']
                and self.job.get('platform','douyin')==job.get('platform','douyin')):
            self.ack=job['sequence']
            return
        if self.job:
            self._retire()
            if self.job:return
        self.job=job
        self.retiring=False
        self.seq=self.ack=job['sequence']
        self.finished=False
        self.pending=None
        self.started=False
        self.fans_sent=False
        self.fans_probe=None
        self.fans_attempted=False
        self.seen=set()
        self.uid=None
        self.last_progress=time.monotonic()
        self.platform=job.get('platform','douyin')
        if self.platform not in NAMES:
            self._stop('这个平台暂不支持同步')
            return
        self.list_page=1
        self.list_cursor=None
        self.ks_list=KuaishouList() if self.platform=='kuaishou' else None
        self.posted_notes=PostedNotes() if self.platform=='xhs' else None
        self.next_probe=0
        self.xhs_identity=None
        self.reader=douyin_account_reader
        self.name='抖音'
        self.works='作品'
        if self.platform=='xhs':
            self.xhs_identity=XhsIdentity()
            self.reader=xhs_account_reader
            self.name='小红书'
            self.works='笔记'
        elif self.platform in lists.PAGES:
            from types import SimpleNamespace
            self.reader=SimpleNamespace(MANAGE_URL=lists.PAGES[self.platform])
            self.name=NAMES[self.platform]
            self.works={'bilibili':'稿件','wxSph':'视频','kuaishou':'作品'}[self.platform]
        scheme,host,path=_document(self.reader.MANAGE_URL)
        self.origin="location.origin==="+json.dumps(scheme+'://'+host)+" && location.pathname.replace(/\\/$/,'')==="+json.dumps(path)
        self.viewport_checked=False
        self.last_advanced_cursor=None
        self.missing_since=None
        self.returned_from=None
        try:
            self._open()
        except Exception:
            self._stop(self.name+'窗口未能打开，请稍后重新同步')

    def _event(self,**values):
        self.seq+=1
        self.host.updates.put(dict(_analytics_event=True,job_id=self.job['job_id'],
                              host_id=self.job['host_id'],token=self.job['token'],sequence=self.seq,**values))

    def _stop(self,message):
        if self.finished or not self.job:return
        self._finish(dict(stopped=True,message=message))

    def _open(self):
        job=self.job
        pid=job['profile_id']
        if pid in self.host.manual_workspace.surfaces or pid in self.host.account_controls.pending:
            self._stop('这个账号的官方页面正在使用，请完成后重新同步')
            return
        entry=self.host.account_controls.views.get(pid)
        directory=(self.host.root/job['directory']).resolve()
        if not directory.is_relative_to(self.host.root.resolve()):
            raise ValueError('Invalid account profile')
        from Microsoft.Web.WebView2.WinForms import WebView2,CoreWebView2CreationProperties
        from System.Windows.Forms import Form,Button,DockStyle,Timer
        from System.Drawing import Size
        self.control=control=WebView2()
        props=CoreWebView2CreationProperties()
        props.UserDataFolder=str(directory)
        control.CreationProperties=props
        background=job.get('automatic',False)
        if background:
            self.form=form=background_panel(self.host.form)
            control.TabStop=False
        else:
            self.form=form=Form()
            form.Text='超级 IP 工作台 · '+self.name+'账号分析'
            form.ClientSize=Size(1080,740)
        self.button=button=Button()
        button.Height=44
        button.Dock=DockStyle.Top
        button.Text='正在核对已选平台账号'
        button.Enabled=False
        control.Dock=DockStyle.Fill
        form.Controls.Add(control)
        button.Visible=not background
        form.Controls.Add(button)
        self.timer=timer=Timer()
        timer.Interval=1000
        def ready(_,event):
            if self.job is not job:return
            if not event.IsSuccess:
                self._stop(self.name+'账号页面初始化失败')
                return
            core=control.CoreWebView2
            core.Settings.AreHostObjectsAllowed=False
            core.Settings.IsWebMessageEnabled=False
            core.Settings.AreDevToolsEnabled=False
            def navigate(_,e):
                if not allowed_navigation(self.platform,str(e.Uri)):
                    e.Cancel=True
                    return
                if self.job is job and self.platform in lists.PAGES and self.started:
                    self._stop(self.name+'页面已切换，已保留读取结果。')
                    return
                if self.job is job and (self.xhs_identity or self.platform in lists.PAGES):
                    if self.xhs_identity or self.ks_list:
                        (self.xhs_identity or self.ks_list).reset()
                    if self.posted_notes:
                        self.posted_notes.reset()
                    self.pending=None
                    if not self.started:
                        self.button.Enabled=False
                        self.uid=None
            def popup(_,e):e.Handled=True
            def download(_,e):e.Cancel=True
            core.NavigationStarting+=navigate
            core.NewWindowRequested+=popup
            core.DownloadStarting+=download
            if self.xhs_identity or self.ks_list:
                identity=self.xhs_identity or self.ks_list
                def current():
                    return (self.job is job and not self.finished and
                            _document(control.Source)==_document(self.reader.MANAGE_URL))
                def source_changed(_,e):
                    if self.job is job and not current():
                        identity.reset()
                        if self.posted_notes:
                            self.posted_notes.reset()
                        self.pending=None
                core.SourceChanged+=source_changed
                identity.attach(core,current)
                if self.posted_notes:
                    self.posted_notes.attach(core,current)
            def restored():
                self.session_ready=True
                if self.xhs_identity:
                    from System import Uri
                    control.Source=Uri(self.reader.MANAGE_URL)
                else:
                    core.Navigate(self.reader.MANAGE_URL)
                timer.Start()
            if entry is not None and self.host.account_controls.views.get(pid) is entry:
                restored()
            else:
                self.host.account_controls.restore_session(pid,control,
                    lambda:self.job is job and self.host.owner==job['owner'] and not self.finished,
                    restored,lambda:self._stop('未能恢复这个账号的登录状态，请重新打开账号'))
        def begin(*_):
            if self.job is job and self.failed_handoff is not None:
                self._finish(self.failed_handoff)
                return
            if self.job is job and self.uid and not self.started:
                if self.xhs_identity and (_document(control.Source)!=_document(self.reader.MANAGE_URL) or
                        (self.xhs_identity.current() or {}).get('uid')!=self.uid):
                    button.Enabled=False
                    return
                self.started=True
                self.last_progress=time.monotonic()
                button.Enabled=False
                button.Text='正在同步'+self.works+'…'
        def closing(_,event):
            if not self.disposing and self.job is job:
                event.Cancel=True
                if self.failed_handoff is not None:
                    self._handoff_complete(job,self.failed_handoff)
                else:
                    self._stop('窗口已关闭，已读取的作品已保留')
        def tick(*_):
            if self.job is not job or self.finished or self.seq!=self.ack:return
            try:self._tick()
            except Exception:self._stop('未能继续读取'+self.name+'数据，已读取的'+self.works+'已保留')
        control.CoreWebView2InitializationCompleted+=ready
        button.Click+=begin
        timer.Tick+=tick
        if not background:
            form.FormClosing+=closing
            form.Show()
        # Reuse a live environment only when the same account has an idle control.
        environment=entry['control'].CoreWebView2.Environment if entry else None
        control.EnsureCoreWebView2Async(environment)

    def _tick(self):
        if self.job.get('automatic') and not self.started and time.monotonic()-self.last_progress>45:
            if self.platform=='xhs' and getattr(self,'control',None) is not None and _document(self.control.Source)==_document(self.reader.MANAGE_URL):
                self._stop('已打开小红书笔记管理，但未能核对账号。请点击同步，在官方页面确认账号和登录状态。')
                return
            self._stop('未能确认'+self.name+'登录状态，请在账号分析点击同步，在官方页面核对账号。')
            return
        core=self.control.CoreWebView2
        document=_document(self.control.Source)
        scheme,host,path=document
        if document!=_document(self.reader.MANAGE_URL):
            if self.started:self._stop(self.name+'页面已切换，请重新同步')
            else:
                self.uid=None
                self.pending=None
                self.button.Enabled=False
                self.button.Text='请在官方页面登录后打开'+self.works+'管理'
                home_paths=('/new/home','/new','/creator/home','/home','') if self.platform=='xhs' else (
                    '/creator-micro/home','/creator-micro','/creator-micro/content')
                if self.platform in lists.PAGES:
                    home_paths=('', '/platform', '/platform/home', '/article', '/profile/overview')
                # A newly created control can finish its initial about:blank
                # navigation after the initialization callback has requested the target.
                is_blank = document == ('about','','blank')
                if is_blank or ((scheme,host)==_document(self.reader.MANAGE_URL)[:2] and path in home_paths):
                    if self.returned_from!=document:
                        self.returned_from=document
                        core.Navigate(self.reader.MANAGE_URL)
                else:
                    self.returned_from=None
            return
        self.returned_from=None
        if self.platform in lists.PAGES:
            self._tick_creator(core)
        elif self.xhs_identity:
            self._tick_xhs(core)
        else:
            self._tick_douyin(core)

    def _tick_creator(self, core):
        now = time.monotonic()
        if self.ks_list:
            self.ks_list.poll_bodies()
        if self.pending is None:
            if now < self.next_probe:
                return
            if self.started and self.ks_list and not self.ks_list.identity:
                if now - self.last_progress > 35:
                    self._stop("快手未返回下一页作品，已保留读取结果，请在作品管理页核对。")
                return
            self.request_page = self.list_page if self.started else 0
            expression = lists.expression(self.platform, self.origin, self.request_page, self.list_cursor)
            self.pending = core.CallDevToolsProtocolMethodAsync("Runtime.evaluate", json.dumps(dict(
                expression=expression, awaitPromise=True, returnByValue=True)))
            self.request_time = now
            return
        if not self.pending.IsCompleted:
            if now - self.request_time > 25:
                self._stop(self.name+"读取超时，已保留读取结果。")
            return
        task, self.pending = self.pending, None
        reply = json.loads(str(task.Result)).get("result", {}).get("value") or {}
        before = lists.identity(self.platform, reply.get("before"))
        if not before:
            self.next_probe = now + 5
        if not self._accept_identity(before or {}) or not self.request_page:
            return
        try:
            if self.ks_list:
                body = self.ks_list.consume()
                if body is None:
                    return
            else:
                after = lists.identity(self.platform, reply.get("after"))
                if not after or after["uid"] != before["uid"] or after.get("username") != before.get("username"):
                    self._stop(self.name+"身份发生变化或登录已失效，请重新核对账号。")
                    return
                body = json.loads(reply["list"])
            data = lists.parse_page(self.platform, body, before, self.seen, self.list_page)
        except lists.ListError as exc:
            self._stop(str(exc) or self.name+"作品列表格式变化，已保留此前读取的结果。")
            return
        except (ValueError, KeyError, AttributeError, TypeError):
            self._stop(self.name+"作品列表暂时无法识别，已保留此前读取的结果。")
            return
        self.list_page += 1
        self.list_cursor = data.get("cursor")
        self._capture_page(core, before, data)

    def _tick_xhs(self,core):
        now=time.monotonic()
        observer=self.xhs_identity
        observer.poll_bodies()
        self.posted_notes.poll_bodies()
        if self.fans_probe:
            probe,epoch,serial,begin,identity=self.fans_probe
            if not probe.IsCompleted and now-begin<8:
                return
            self_check=((epoch,serial+1),(*_document(self.reader.MANAGE_URL)[:2],_XHS_SELF_PATH))
            value=None
            if probe.IsCompleted and epoch==observer.epoch and observer.serial==serial+1:
                try:value=json.loads(str(probe.Result)).get('result',{}).get('value')
                except Exception:value=None
            matched=isinstance(value,dict) and value.get('uid')==identity['uid']==self.uid
            if matched and observer.confirmed_response!=self_check and now-begin<8:
                return
            self.fans_probe=None
            if matched and observer.confirmed_response==self_check:
                if self._send_fans(identity,value.get('total')):
                    return
        observer.probe_self(core,self.origin,self.reader.MANAGE_URL,now)
        identity=observer.current()
        if identity is None:
            self.pending=None
            self.button.Enabled=False
            if self.started:
                if self.missing_since is None:
                    self.missing_since=now
                if now-self.missing_since>15:
                    self._stop('小红书账号身份未能再次核验，已读取的笔记已保留')
            else:
                self.uid=None
                self.button.Text='等待确认小红书登录状态'
            return
        self.missing_since=None
        if not self._accept_identity(identity):
            return
        if not self.fans_attempted and observer.probe_path == _XHS_SELF_PATH:
            self.fans_attempted=True
            try:
                probe=core.CallDevToolsProtocolMethodAsync('Runtime.evaluate',json.dumps(dict(
                    expression='('+self.origin+') ? '+_XHS_TOTAL+' : null',awaitPromise=True,returnByValue=True)))
                self.fans_probe=(probe,observer.epoch,observer.serial,now,dict(identity))
                return
            except Exception:
                self.fans_probe=None
        if self.pending is None:
            self.request_time=now
            self.request_serial=observer.serial
            self.pending=core.ExecuteScriptAsync('('+self.origin+') ? '+self._cards_expression()+' : null')
            return
        if not self.pending.IsCompleted:
            if now-self.request_time>20:self._stop('小红书读取超时，可以重新同步')
            return
        task=self.pending
        self.pending=None
        if self.request_serial!=observer.serial:
            return
        data=json.loads(str(task.Result))
        if data is None or not isinstance(data,dict) or data.get('login'):
            self._stop('小红书笔记页面未就绪或登录已失效，已读取的笔记已保留')
            return
        if not data.get('invalid'):
            fresh = [r for r in data['rows'] if r['id'] not in self.seen]
            if not xhs_account_reader.enrich(fresh, self.posted_notes.notes, identity['uid']):
                if now-self.last_progress>20:
                    self._stop('未能核对小红书笔记指标，请稍后重试。')
                return
            if xhs_account_reader.all_notes_loaded(data, self.posted_notes.notes, self.seen):
                data['end'] = True
        self._capture_page(core,identity,data)

    def _tick_douyin(self,core):
        if self.pending is None:
            # Native SDK call scoped to this control; no TCP debugging listener.
            read=self.started
            expression="(async()=>{if(!("+self.origin+"))return {login:true};"+IDENTITY
            expression+="return {...identity,page:"+self._cards_expression()+"};})()" if read else "return identity;})()"
            self.pending=core.CallDevToolsProtocolMethodAsync('Runtime.evaluate',json.dumps(dict(
                expression=expression,awaitPromise=True,returnByValue=True)))
            self.request_time=time.monotonic()
            return
        if not self.pending.IsCompleted:
            if time.monotonic()-self.request_time>20:self._stop('抖音读取超时，可以重新同步')
            return
        reply=json.loads(str(self.pending.Result))
        self.pending=None
        value=reply.get('result',{}).get('value') or {}
        if value.get('invalidIdentity'):
            self._stop('无法准确识别当前抖音账号，请稍后重试')
            return
        if self._accept_identity(value) and value.get('page') is not None:
            if self._send_fans(value,value.get('account_followers')):
                return
            self._capture_page(core,value,value['page'])

    def _send_fans(self,identity,total):
        if self.fans_sent or identity['uid']!=self.uid or not self.started or not isinstance(total,str) or not total or len(total)>32:
            return False
        self.fans_sent=True
        self._event(uid=identity['uid'],nickname=identity['nickname'][:200],account_followers=total,rows=[])
        return True

    def _accept_identity(self,value):
        uid=value.get('uid')
        if not uid:
            if self.started:self._stop('无法核验当前'+self.name+'账号，请重新登录')
            else:
                self.uid=None
                self.button.Enabled=False
                self.button.Text='等待确认'+self.name+'登录状态'
            return False
        if ((self.started and self.uid!=uid) or (self.job['uid'] and self.job['uid']!=uid)
                or (self.job['expected_hash'] and self.job['expected_hash']!=sha256(uid.encode()).hexdigest())):
            self._stop(self.name+'账号与所选账号不一致，请重新选择')
            return False
        if not self.started:
            self.uid=uid
            if self.job.get('automatic'):
                if not (self.job.get('uid') or self.job.get('expected_hash')):
                    self._stop('请先在账号分析确认一次平台账号，之后将自动跟踪。')
                    return False
                self.started=True
                self.last_progress=time.monotonic()
                return False
            self.button.Enabled=True
            self.button.Text='同步「'+value['nickname']+'」的全部可见'+self.works
            return False
        return True

    def _cards_expression(self):
        read='('+self.reader.READ_CARDS+')'+('(true)' if self.platform=='xhs' else '()')
        if self.job.get('automatic') and not self.viewport_checked:
            return '({...'+read+', viewport:[window.innerWidth,window.innerHeight]})'
        return read

    def _capture_page(self,core,value,data):
        viewport=data.get('viewport')
        if self.job.get('automatic') and viewport and not self.viewport_checked:
            self.viewport_checked=True
            # WinForms DeviceDpi and WebView2 CSS pixel density can differ. Use
            # the real viewport without changing the shared site's zoom level.
            width,height=viewport
            if width>0 and height>0:
                grow=min(4.0,max(1280/width,860/height))
                if grow>1.02:
                    w,h=round(self.form.Width*grow),round(self.form.Height*grow)
                    self.form.SetBounds(-w-32,0,w,h)
                    return
        if data.get('invalid'):
            self._stop(self.name+self.works+'页面已变化，请稍后重试')
            return
        fresh={r['id']:r for r in data['rows'] if r['id'] not in self.seen}
        rows=list(fresh.values())[:500]
        more_loaded=len(fresh)>len(rows)
        for row in rows:
            row['title']=row['title'][:1500]
        self.seen.update(r['id'] for r in rows)
        at_end=data['end'] and not more_loaded
        empty=not self.seen and data['total']==0 and data['empty']
        stall_seconds=22
        if self.job.get('automatic'):
            stall_seconds=45 if self.seen else 75
        if rows or empty or at_end:
            self.last_progress=time.monotonic()
            values=dict(uid=value['uid'],nickname=value['nickname'][:200],avatar_url=value.get('avatar_url'),
                        rows=rows,total=data['total'],end=at_end,empty=data['empty'])
            self.button.Text='已读取 '+str(len(self.seen))+' 条'+self.works
            if empty or at_end:
                self._finish(values)
                return
            self._event(**values)
            if more_loaded:return
        elif time.monotonic()-self.last_progress>stall_seconds:
            message=('官方作品列表暂未加载，请稍后重试或在账号分析打开官方页面查看提示。'
                     if not self.seen else '列表未继续加载，已保留读取结果，可重新同步')
            self._stop(message)
            return
        if self.platform in lists.PAGES:
            if self.platform=='kuaishou':
                core.ExecuteScriptAsync('if('+self.origin+') ('+lists.NEXT_KS_PAGE+')()')
            return
        argument=''
        if self.platform=='xhs':
            cursor=data.get('cursor')
            if not cursor or cursor==self.last_advanced_cursor:
                return
            self.last_advanced_cursor=cursor
            argument=json.dumps(cursor)
        core.ExecuteScriptAsync('if('+self.origin+') ('+self.reader.ADVANCE+')('+argument+')')
