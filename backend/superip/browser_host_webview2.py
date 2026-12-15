"""Native, same-window WebView2 host. Websites never receive DesktopBridge."""
from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .browser_service import BrowserRead, PLATFORMS, platform_url
from .browser_extract import ACCESS_SCRIPT, DOM_SCRIPT, HUMAN_SCRIPT, AccountNavigation, account_target, canonical_account, extract_response, work_id, recent_items, xhs_media_url
from .diagnostics.error_details import redact_error


class NativeBrowserHost:
    def __init__(self, window, root, origin):
        self.window,self.root,self.origin=window,Path(root),origin
        self.host_id=uuid.uuid4().hex
        self.stop=threading.Event()
        self.updates=queue.Queue()
        self.job=None
        self.owner=None
        self.controls={}
        self.verified={}
        self.delegates=[]
        self.manual=False
        self.terminal=False
        self.final_status=None
        self.pending_read=False
        self.items={}
        self.errors=[]
        self.media=None
        self.epoch=0
        self.load_done=0
        self.last_content=0
        self.rounds=0
        self.last_identity_probe=0
        self.last_access_probe=0
        self.pending_access=False
        self.last_human_input=0
        self.require_login=False
        self.started=0
        self.remaining=120
        self.last_tick=time.monotonic()
        self.attached=False
        self.last_transport_error=0
        self.pending_event=None
        self.deferred=False
        self.account_view=False
        self.account_navigation=None;self.account_responses=[];self.account_response_bytes=0
        self.radar_panel=None
        self.radar_control=None
        self.author_followers=None
        self.action_buttons=[]
        from .native_browser_controls import NativeAccountControls
        self.account_controls=NativeAccountControls(self)
        self.article_cache = None
        self.article_proxy = None
        from .browser_manual_workspace import ManualWorkspaceHost
        self.manual_workspace=ManualWorkspaceHost(self)
        from .native_account_analytics import NativeAccountAnalytics
        self.account_analytics=NativeAccountAnalytics(self)

    def attach(self):
        if self.attached:return
        try:
            from System import Action
            self.Action=Action
            self.window.native.Invoke(Action(self._mount))
            self.attached=True
            threading.Thread(target=self._transport,name='platform-browser-host',daemon=True).start()
        except Exception as exc:
            self._startup_failure('host_mount',exc)

    def _startup_failure(self,stage,exc):
        from .atomic_json import _atomic_json
        from .browser_service import now
        value={'stage':stage,'code':type(exc).__name__,'message':redact_error(exc),'at':now()}
        logging.getLogger(__name__).error('Platform host %s: %s',stage,value['message'])
        try:_atomic_json(self.root/'browser-host-failure.json',value)
        except OSError:logging.getLogger(__name__).error('Platform host diagnostic storage failed')

    def close(self):
        self.stop.set()
        if self.article_cache: self.article_cache.closed = True
        if self.article_proxy:
            self.article_proxy.close()
            self.article_proxy = None

    def article_browser_arguments(self):
        from .article_web_proxy import ArticleProxy
        if self.article_proxy is None:
            self.article_proxy = ArticleProxy()
        return self.article_proxy.browser_arguments()

    def _transport(self):
        with httpx.Client(base_url=self.origin,trust_env=False,timeout=8) as client:
            while not self.stop.is_set():
                try:
                    token=(self.root/'browser-host.key').read_text(encoding='utf-8')
                    from .runtime import service_data_dir_identity
                    health=client.get('/api/health').json()
                    if health.get('data_dir_identity')!=service_data_dir_identity(self.root):
                        raise ValueError('Platform host service directory mismatch')
                    headers={'x-browser-host':token}
                    for _ in range(10):
                        if self.pending_event is None:
                            try:self.pending_event=self.updates.get_nowait()
                            except queue.Empty:break
                        event=self.pending_event
                        try:
                            profile_event=event.get('_profile_event') is True
                            manual_event=event.get('_manual_surface_event') is True
                            analytics_event=event.get('_analytics_event') is True
                            payload={k:v for k,v in event.items() if not k.startswith('_')}
                            endpoint='account-analytics' if analytics_event else 'manual-surface' if manual_event else 'profile' if profile_event else 'event'
                            response=client.post('/api/browser/host/'+endpoint,json=payload,headers=headers)
                            if response.status_code>=500:
                                self._invoke(lambda:setattr(self.label,'Text','读取结果暂未保存，正在重新连接；请保留工作台窗口。'))
                                break
                            if response.status_code in (400,422):
                                self._startup_failure('result_save',ValueError('Browser result rejected: '+str(response.status_code)))
                                if analytics_event:
                                    self.pending_event={k:payload[k] for k in ('host_id','job_id','token','sequence')}
                                    self.pending_event.update(_analytics_event=True,stopped=True,message='作品数据格式异常，请重新同步')
                                    continue
                                if profile_event or manual_event:
                                    self.pending_event=None
                                    continue
                                self.pending_event={**event,'state':'failed','stage':'result_save',
                                    'message':'读取结果未能保存，请在帮助与诊断中导出故障资料。',
                                    'result':{'errors':[{'stage':'result_save','code':str(response.status_code),'message':'Browser result validation failed'}]}}
                                break
                            if response.is_success and event.get('_notify_return'):
                                try:self.window.evaluate_js("window.dispatchEvent(new Event('superip-platform-returned'))")
                                except Exception:pass
                            self.pending_event=None
                        except httpx.HTTPError:break
                    response=client.get('/api/browser/host/next',params={'host_id':self.host_id},headers=headers)
                    if response.status_code in (401,403):
                        self._invoke(lambda:self._receive({'owner':None,'job':None}))
                    elif response.is_success:
                        packet=response.json()
                        self._invoke(lambda value=packet:self._receive(value))
                except (OSError,ValueError,httpx.HTTPError) as exc:
                    if time.monotonic()-self.last_transport_error>30:
                        logging.getLogger(__name__).warning('Platform host connection failed: %s',type(exc).__name__)
                        self.last_transport_error=time.monotonic()
                self.stop.wait(1)

    def _invoke(self,fn):
        if not self.stop.is_set():
            try:self.window.native.BeginInvoke(self.Action(fn))
            except Exception as exc:
                self._startup_failure('host_dispatch',exc);self.stop.set()

    def _mount(self):
        from System.Drawing import Point, Size, Font, Color
        from System.Windows.Forms import Panel, Button, Label, Timer, DockStyle, FlatStyle
        self.Point,self.Size=Point,Size
        self.form=self.window.native
        self.form.BackColor=Color.FromArgb(27,30,31)
        self.pane=Panel();self.pane.Visible=False
        self.form.Controls.Add(self.pane)
        self.toolbar=Panel();self.toolbar.Dock=DockStyle.Top;self.toolbar.Height=76
        self.toolbar.BackColor=Color.FromArgb(27,30,31)
        self.content=Panel();self.content.Dock=DockStyle.Fill
        self.pane.Controls.Add(self.content);self.pane.Controls.Add(self.toolbar)
        self.label=Label();self.label.AutoSize=False;self.label.Font=Font('Microsoft YaHei',10)
        self.label.ForeColor=Color.FromArgb(238,239,235)
        self.label.Location=Point(12,7);self.label.Size=Size(850,27)
        self.toolbar.Controls.Add(self.label)
        buttons=[('返回工作台',self._hide)]
        buttons += [('网页全宽', lambda: self.manual_workspace.mode('wide')),
                    ('显示素材', lambda: self.manual_workspace.mode('split' if self.form.ClientSize.Width >= round(1280 * self.manual_workspace.layout.scale()) else 'materials')),
                    ('结束页面', lambda: self.manual_workspace.end_current())]
        self.action_buttons=[]
        for i,(title,fn) in enumerate(buttons):
            button=Button();button.Text=title;button.Font=Font('Microsoft YaHei',10)
            button.FlatStyle=FlatStyle.Flat;button.BackColor=Color.FromArgb(36,40,41);button.ForeColor=Color.FromArgb(222,194,141)
            button.Location=Point(12+i*142,37);button.Size=Size(134,32)
            button.Visible = i == 0
            def click(s,e,action=fn):action()
            button.Click+=click;self.delegates.append(click);self.toolbar.Controls.Add(button)
            self.action_buttons.append(button)
        last_scale = [None]
        def layout(*_):
            scale = self.manual_workspace.layout.scale()
            last_scale[0] = scale
            self.toolbar.Height = round(76 * scale)
            self.label.Location = Point(round(12 * scale), round(7 * scale))
            self.label.Height = round(27 * scale)
            for i, button in enumerate(self.action_buttons):
                button.Location = Point(round((12 + i * 142) * scale), round(37 * scale))
                button.Size = Size(round(134 * scale), round(32 * scale))
            if self.manual_workspace.layout.active:
                self.manual_workspace.layout.apply()
                return
            # Coordinates use the native Form's actual client pixels, including DPI.
            self.pane.Location=Point(0,0);self.pane.Size=self.form.ClientSize
            self.label.Width=max(round(300 * scale),self.form.ClientSize.Width-round(24 * scale))
        self.form.Resize+=layout
        # Reapply after WinForms finishes its own DPI layout. No page navigation
        # or control recreation: forms, uploads and login sessions remain alive.
        def dpi_changed(*_):
            if not self.form.IsDisposed and self.form.IsHandleCreated:
                self.form.BeginInvoke(self.Action(layout))
        self.form.DpiChanged+=dpi_changed
        self.delegates.extend([layout,dpi_changed]);layout()
        # Older .NET Framework hosts may not emit DpiChanged after an RDP
        # reconnect. Reuse the existing UI timer; only relayout when DPI changes.
        def refresh_dpi(*_):
            if last_scale[0] != self.manual_workspace.layout.scale():
                layout()
        self.delegates.append(refresh_dpi)
        timer=Timer();timer.Interval=500;timer.Tick+=refresh_dpi;timer.Tick+=self._tick;timer.Start()
        self.timer=timer
        def closing(s,e):
            # The application's close confirmation can cancel this first event.
            pass
        def closed(s,e):
            self.close();timer.Stop()
            self.account_controls.reset()
        self.form.FormClosed+=closed;self.delegates.append(closed)

    def show(self):
        self._invoke(self._show)
        return {'shown':True}

    def _show(self):
        self._restore_radar_control()
        if self.job and self.manual and not self.terminal:
            profile=(self.job.get('_profile') or {}).get('profile_id')
            entry=self.account_controls.views.get(profile)
            if entry:
                # Restore the paused read surface without navigating or replacing
                # whatever the user has entered into the platform page.
                self.account_controls.show(entry)
                self.account_view=False
                for button in self.action_buttons:button.Enabled=True
        self.pane.Visible=True;self.pane.BringToFront()
        if not self.account_view and self.job and self.manual and not self.terminal:
            self._publish('waiting_user','请完成登录或验证，完成后会自动继续。',stage='foreground_takeover')

    def _hide(self):
        if self.manual_workspace.current:
            self.manual_workspace.hide()
            return
        self.pane.Visible=False
        self.account_controls.hide()
        if self.job and self.manual and not self.terminal:
            self._publish('waiting_user','平台操作已暂放，其他更新可以继续。')
        if self.deferred and self.job and not self.terminal:
            self.deferred=False;self.manual=False
            try:self._ensure(self.job['input']['platform'])
            except Exception as exc:self._failure('browser_initialization',exc)

    def _restore_radar_control(self):
        panel=getattr(self,'radar_panel',None)
        if panel is None:return
        ctrl=self.radar_control
        self.radar_panel=None
        self.radar_control=None
        if not ctrl.IsDisposed and ctrl.Parent==panel:
            ctrl.Visible=False
            self.content.Controls.Add(ctrl)
        panel.Dispose()

    def _receive(self,packet):
        incoming=packet.get('job')
        if (not incoming or not self.job or self.job.get('lease')!=incoming.get('lease')
                or packet.get('owner')!=self.owner or packet.get('standby')):
            self._restore_radar_control()
        if packet.get('standby'):
            self.account_analytics.close()
            return
        owner=packet.get('owner')
        if owner!=self.owner:
            if self.article_cache: self.article_cache.closed = True
            self.article_cache = None
            self.manual_workspace.reset()
            self.epoch+=1;self.job=None;self.owner=owner
            self.account_navigation=None;self.account_responses=[];self.account_response_bytes=0
            self.controls.clear();self.verified.clear();self.account_controls.reset();self._hide()
        self.account_controls.receive(packet.get('profiles', []))
        self.manual_workspace.receive(packet.get('manual_surfaces', []))
        self.account_analytics.receive(packet.get('account_analytics'))
        job=packet.get('job')
        if not job:
            if self.job:
                self.epoch+=1;self.job=None;self.terminal=True
                self.account_navigation=None;self.account_responses=[];self.account_response_bytes=0
                # Keep the native surface stable while the user is pointing at it.
                # Auto-hiding here can send a late click to a different business button.
                self.label.Text='本次读取已结束，点击“返回工作台”查看结果；需要再次读取可从原入口发起。'
            return
        if self.job and self.job['id']==job['id'] and self.job.get('lease')==job.get('lease'):return
        self.epoch+=1;self.job=job;self.terminal=False;self.deferred=False;self.items={};self.errors=[];self.media=None
        self.author_followers=None
        self.account_navigation=AccountNavigation(job['input']['platform'],job['input'].get('url','')) if job['input']['operation']=='account' else None
        self.account_responses=[];self.account_response_bytes=0
        self.article_last_html = None
        self.article_last_data = None
        if self.article_cache: self.article_cache.closed = True
        if job['input']['platform'] == 'webpage':
            from .article_browser_cache import ArticleResponseCache
            self.article_cache = ArticleResponseCache(self.root, owner, job['id'], job['input']['url'])
        else: self.article_cache = None
        self.verified.pop(job['input']['platform'],None)
        self.final_status=None
        self.manual=bool(job['input'].get('start_paused'));self.pending_read=False;self.load_done=0;self.rounds=0
        self.lead_identity=None
        self.last_identity_probe=0;self.last_access_probe=0;self.pending_access=False
        self.last_human_input=0;self.require_login=False
        self.remaining=180 if job['input']['platform']=='webpage' else 120;self.last_tick=time.monotonic();self.started=self.last_tick
        self.label.Text=('正在连接' if job['input']['operation']=='connect' else '正在读取')+PLATFORMS[job['input']['platform']]+'；登录或验证完成后会自动继续。'
        self._publish('waiting_user' if self.manual else 'reading','正在准备平台窗口',stage='host_connected')
        if job['input'].get('background') and self.pane.Visible:
            self.deferred=True;self.manual=True
            self._publish('waiting_user','平台页面正在使用，返回工作台后继续后台更新。')
            return
        try:self._ensure(job['input']['platform'])
        except Exception as exc:self._failure('browser_initialization',exc)

    def _ensure(self,platform):
        self.account_controls.hide()
        self.account_view=False
        for button in self.action_buttons: button.Enabled=True
        profile=self.job.get('_profile')
        if not profile:raise ValueError('Read profile is missing')
        entry=self.account_controls.views.get(profile['profile_id'])
        if not entry:
            self.account_controls.receive([{**profile,'owner':self.owner,'visible':False,
                'request_token':'read:'+self.job['id']+':'+str(self.job.get('lease'))}])
            return
        ctrl=entry['control']
        if profile.get('native_read') and not self.pane.Visible:
            from .native_account_analytics import background_panel
            self.radar_panel=background_panel(self.form)
            self.radar_control=ctrl
            self.radar_panel.Controls.Add(ctrl)
        for value in self.account_controls.views.values():value['control'].Visible=value is entry
        self.controls[platform]=ctrl;ctrl.BringToFront()
        if entry.get('read_bound'):
            self._navigate();return
        entry['read_bound']=True
        def initialized(sender,event):
            if not event.IsSuccess:
                self._failure('browser_initialization',event.InitializationException);return
            core=ctrl.CoreWebView2;core.IsMuted=True
            core.Settings.AreHostObjectsAllowed=False
            core.Settings.AreDevToolsEnabled=False
            # Only a pause signal is accepted. No host objects or business commands.
            core.Settings.IsWebMessageEnabled=platform != 'webpage'
            if platform != 'webpage':
                core.AddScriptToExecuteOnDocumentCreatedAsync(HUMAN_SCRIPT)
            def message(s,e):
                try:
                    if e.TryGetWebMessageAsString()=='superip-human-input' and self._active(platform,ctrl):
                        if self.account_navigation:self.account_navigation.arm()
                        self.last_human_input=time.monotonic();self._pause()
                except Exception:pass
            def navigation(s,e):
                if self._active(platform,ctrl):
                    if platform == 'webpage':
                        if self.load_done and bool(e.IsUserInitiated):
                            e.Cancel = True
                            self._failure('article_navigation_changed', '文章页面已切换，请重新读取目标文章')
                            return
                        self.epoch += 1; self.pending_read = False; self.article_last_html = None
                    self.load_done=0
                    if self.account_navigation:self.account_navigation.started(str(e.Uri),int(e.NavigationId),bool(e.IsRedirected),bool(e.IsUserInitiated))
            def navigated(s,e):
                if not self._active(platform,ctrl):return
                if e.IsSuccess:
                    if self.account_navigation:
                        resolved=self.account_navigation.completed(str(ctrl.Source),int(e.NavigationId),True)
                        if resolved:
                            self.job['_resolved_account_url']=resolved
                            pending=self.account_responses;self.account_responses=[];self.account_response_bytes=0
                            for url,value in pending:self._consume_response(platform,url,value,resolved)
                    self.load_done=time.monotonic();self.last_content=self.load_done
                    if not self.manual:self._publish('reading','页面已打开，正在读取内容',stage='navigation_complete')
                else:self._failure('navigation',str(e.WebErrorStatus))
            def download(s,e):e.Cancel=True
            def response(s,e):self._response(platform,ctrl,e)
            def process_failed(s,e):
                if self._active(platform,ctrl):self._failure('browser_process',str(e.ProcessFailedKind))
            core.WebMessageReceived+=message;core.NavigationStarting+=navigation
            core.NavigationCompleted+=navigated
            core.DownloadStarting+=download;core.WebResourceResponseReceived+=response
            core.ProcessFailed+=process_failed
            self.delegates.extend([message,navigation,navigated,download,response,process_failed])
            if self._active(platform) and not self.manual:self._publish('reading','平台窗口已准备，正在打开页面',stage='control_ready')
            self._navigate()
        from types import SimpleNamespace
        initialized(None,SimpleNamespace(IsSuccess=True))

    def _profile_ready(self, identifier):
        self.manual_workspace.ready(identifier)
        if self.job and not self.terminal and not self.deferred and (self.job.get('_profile') or {}).get('profile_id')==identifier:
            self._ensure(self.job['input']['platform'])

    def _active(self,platform,ctrl=None):
        return self.job is not None and not self.terminal and self.job['input']['platform']==platform and (ctrl is None or self.controls.get(platform) is ctrl)

    def _navigate(self):
        if not self.job:return
        body=BrowserRead(request_id='native-host',**self.job['input'])
        ctrl=self.controls[body.platform]
        if not ctrl.CoreWebView2:return
        if not body.background:self._show()
        if body.operation=='connect':self.verified.pop(body.platform,None)
        if self.account_navigation:self.account_navigation.arm()
        if self.manual:
            self.label.Text='请完成登录或验证；登录成功后会自动确认，可返回工作台。'
            self._publish('waiting_user','请完成登录或验证，完成后会自动继续。',stage='human_takeover')
        else:self._publish('reading','正在打开'+PLATFORMS[body.platform]+'页面',stage='navigation_start')
        ctrl.CoreWebView2.Navigate(body.target())

    def _pause(self,reveal=True):
        if not self.job or self.terminal or self.manual:return
        self.manual=True;self.last_access_probe=0
        self.label.Text='请完成登录或验证；完成后会自动继续，可返回工作台。'
        if reveal:self._show()
        self._publish('waiting_user','需要完成平台登录或验证；完成后自动继续，已取得的资料保留。',
                                 {'items':list(self.items.values()),'errors':self.errors[-20:]},stage='human_takeover')

    def _resume(self):
        if not self.job or self.terminal:self._hide();return
        self.manual=False;self.last_tick=time.monotonic();self.remaining=max(45,self.remaining)
        self.label.Text='正在继续读取'+PLATFORMS[self.job['input']['platform']]
        self._publish('reading','正在继续读取平台页面')
        if self.job['input']['operation']=='connect':self.load_done=time.monotonic()-3
        elif self.job['input']['platform'] == 'webpage' and self.load_done:
            self.last_content = 0
        else:self._navigate()

    def _cancel(self):
        if self.job and not self.terminal:
            self._complete('cancelled','已停止本次读取，已取得的资料保留。')
        self._hide()

    def _observe_login(self,platform,login):
        expected=(self.job.get('_profile') or {}).get('expected_identity_hash')
        if login['verified'] and expected and login.get('identity_hash')!=expected:
            self._complete('failed','当前登录账号与所选账号不一致，请在原账号页面重新登录。')
            return
        self.lead_identity=login.get('identity_hash') if login['verified'] else None
        self.verified[platform]=login['verified']
        if login['verified'] and self.job['input']['operation']=='connect':
            # The official identity response confirms login even during manual input.
            # Keep the visible surface stable until the user returns to the workbench.
            self._complete('succeeded','已连接'+PLATFORMS[platform])
        elif login['verified'] and not self.manual:
            self._publish('reading','已确认平台登录，正在读取',stage='login_verified')

    def _probe_login(self,ctrl,tick):
        if tick-self.last_identity_probe<5:return
        self.last_identity_probe=tick
        if self.job['input']['platform']=='douyin':
            # Only a same-origin identity GET; never navigate, click or expose cookies.
            ctrl.CoreWebView2.ExecuteScriptAsync("fetch('/aweme/v1/web/user/profile/self/?aid=6383',{credentials:'include',cache:'no-store'}).catch(()=>null)")
        # Xiaohongshu's signed identity requests are observed from the page itself.

    def _probe_access(self,ctrl,tick):
        if self.pending_access or tick-self.last_access_probe<2 or tick-self.last_human_input<3:return
        from System import Action,String
        from System.Threading.Tasks import Task,TaskScheduler
        self.pending_access=True;self.last_access_probe=tick;epoch=self.epoch;loaded=self.load_done
        def done(task):
            if epoch!=self.epoch:return
            self.pending_access=False
            if not self.job or self.terminal or not self.manual or self.account_view:return
            if not self.load_done or self.load_done!=loaded:return
            if time.monotonic()-self.last_human_input<3:return
            try:
                self._access_observed(json.loads(str(task.Result)))
            except Exception as exc:
                self.errors.append({'stage':'access_check','code':type(exc).__name__,'message':redact_error(exc)[:400]})
        def finished(task):
            try:done(task)
            finally:
                if callback in self.delegates:self.delegates.remove(callback)
        callback=Action[Task[String]](finished);self.delegates.append(callback)
        ctrl.CoreWebView2.ExecuteScriptAsync(ACCESS_SCRIPT).ContinueWith(callback,TaskScheduler.FromCurrentSynchronizationContext())

    def _access_observed(self,access):
        if access.get('login_required'):
            if not self.require_login:self.verified.pop(self.job['input']['platform'],None)
            self.require_login=True;return
        if access.get('verification_required'):return
        if self.require_login and not self.verified.get(self.job['input']['platform']):return
        self._resume()

    def _publish(self,status,message,result=None,stage=''):
        if self.job:
            self.updates.put({'job_id':self.job['id'],'lease':self.job['lease'],
                              'state':status,'message':message,'result':result or {},'stage':stage,
                              'ui_owned':bool(self.manual and getattr(getattr(self,'pane',None),'Visible',False)),
                              'elapsed_ms':max(0,int((time.monotonic()-self.started)*1000))})

    def _failure(self,stage,message):
        inner=message.GetBaseException() if hasattr(message,'GetBaseException') else message
        self.errors.append({'stage':stage,'code':str(getattr(inner,'HResult',type(inner).__name__)),
                            'message':redact_error(getattr(inner,'Message',inner))[:400]})
        messages={'browser_initialization':'平台窗口启动失败，请在帮助与诊断中导出故障资料。',
                  'navigation':'平台页面未能打开，请检查网络后重试。',
                  'browser_process':'平台窗口意外退出，已取得的资料保留，请重新读取。'}
        self._complete('failed',messages.get(stage,'平台页面读取未完成，请重试或在平台页面检查。'))

    def _response(self,platform,ctrl,event):
        if not self._active(platform,ctrl) or str(event.Request.Method).upper() in {'OPTIONS','HEAD'}:return
        if platform == 'webpage':
            if self.article_cache: self.article_cache.capture(event, self.delegates)
            return
        url=str(event.Request.Uri);p=urlsplit(url)
        if int(event.Response.StatusCode)!=200:return
        if not any(marker in p.path for marker in ('/aweme/post','/aweme/detail','/user/profile/self','/user/profile/other','/user/otherinfo','/user/me','/user_posted','/sns/web/v1/feed','/sns/web/v2/feed','/search/notes','/general/search')):return
        from System import Action
        from System.IO import Stream,StreamReader
        from System.Threading.Tasks import Task,TaskScheduler
        epoch=self.epoch;scheduler=TaskScheduler.FromCurrentSynchronizationContext()
        def done(task):
            if epoch!=self.epoch or not self._active(platform):return
            try:
                stream=task.Result
                if stream is None:return
                reader=StreamReader(stream);body=str(reader.ReadToEnd());reader.Dispose()
                if len(body)>4_000_000:return
                from .browser_extract import search_payload
                value=search_payload(body) if '/general/search' in p.path else json.loads(body)
                self._consume_response(platform,url,value,str(ctrl.Source),len(body.encode('utf-8')))
            except Exception as exc:
                inner=exc.GetBaseException() if hasattr(exc,'GetBaseException') else exc
                self.errors.append({'stage':'response','code':str(getattr(inner,'HResult',type(exc).__name__)),
                    'message':redact_error(getattr(inner,'Message',inner))[:400],'method':str(event.Request.Method)})
        def finished(task):
            try:done(task)
            finally:
                if callback in self.delegates:self.delegates.remove(callback)
        callback=Action[Task[Stream]](finished);self.delegates.append(callback)
        event.Response.GetContentAsync().ContinueWith(callback,scheduler)

    def _consume_response(self,platform,url,value,page_url,size=0):
        items,media,login=extract_response(platform,url,value,self.job,page_url)
        if login is not None:
            self._observe_login(platform,login)
            return
        if self.account_navigation and not account_target(platform,self.job):
            # Initial work responses can arrive before NavigationCompleted. Keep
            # a bounded in-memory queue and recheck every author after resolution.
            if size and len(self.account_responses)<4 and self.account_response_bytes+size<=8_000_000:
                self.account_responses.append((url,value));self.account_response_bytes+=size
            return
        if self.account_navigation and account_target(platform,self.job)==canonical_account(platform,page_url):
            from .browser_extract import author_total
            followers=author_total(platform,url,value,page_url)
            if followers is not None:self.author_followers=followers
        for item in items:self.items[item['id']]=item
        if items:self.last_content=time.monotonic()
        if media:self.media=media

    def _tick(self,sender,event):
        tick=time.monotonic();delta=tick-self.last_tick;self.last_tick=tick
        if not self.job or self.terminal or self.deferred or self.account_view:return
        platform=self.job['input']['platform'];ctrl=self.controls.get(platform)
        if self.manual:
            if platform != 'webpage' and ctrl is not None and self.load_done and tick-self.load_done>=3:
                self._probe_login(ctrl,tick)
                if self.job['input']['operation']!='connect':self._probe_access(ctrl,tick)
            return
        self.remaining-=delta
        if self.remaining<=0:
            if platform == 'webpage' and self.article_last_data:
                self.article_last_data['complete'] = False
                self._complete('partial', '读取时间已到，已保存当前正文，请核对完整性', self.article_last_data);return
            self._complete('partial' if self.items else 'failed','本次读取时间已到，已取得的资料保留。');return
        if not self.load_done or tick-self.load_done<3 or self.pending_read:return
        ctrl=self.controls[platform]
        if ((self.job.get('_profile') or {}).get('native_read') or (self.job.get('_profile') or {}).get('lead_read')) and not self.verified.get(platform):
            self._probe_login(ctrl,tick)
            if tick-self.load_done>18:
                self.require_login=True
                self._pause(reveal=False)
            return
        if self.job['input']['operation']=='connect':
            if self.verified.get(platform):self._complete('succeeded','已连接'+PLATFORMS[platform])
            else:
                self._probe_login(ctrl,tick)
                if tick-self.load_done>=15:self._pause(reveal=not self.job['input'].get('background'))
            return
        if self.account_navigation and self.account_navigation.valid and self.account_navigation.continuation and not account_target(platform,self.job):return
        if tick-self.last_content<2:return
        self._read_dom(ctrl)

    def _read_dom(self,ctrl):
        from System import Action,String
        from System.Threading.Tasks import Task,TaskScheduler
        self.pending_read=True;epoch=self.epoch
        def done(task):
            if epoch!=self.epoch:return
            self.pending_read=False
            if self.manual or self.terminal:return
            try:
                data=json.loads(json.loads(str(task.Result)))
                platform=self.job['input']['platform']
                if platform == 'webpage':
                    if data.get('access', {}).get('verification_required'):
                        self._pause(); return
                    html = data.get('html', '')
                    if len(html.encode('utf-8')) > 2_000_000:
                        self._failure('article_size', '正文超过本次读取范围'); return
                    self.rounds += 1
                    stable = self.article_last_html == html
                    self.article_last_html = html
                    self.article_last_data = None if data.get('article_missing') else data
                    self.last_content = time.monotonic()
                    if data.get('article_missing'):
                        if stable and self.rounds >= 3:
                            self._complete('failed', '未读取到公众号正文，请核对链接或完成网页验证后重试。')
                        return
                    if data.get('complete') and stable and not data.get('media_pending') and not (self.article_cache and self.article_cache.pending):
                        self._complete('succeeded', '文章读取完成', data)
                    elif self.rounds >= 60:
                        data['complete'] = False
                        self._complete('partial', '已保存当前正文，页面可能仍有未加载内容', data)
                    return
                text=data.get('text','')
                if platform=='xiaohongshu' and self.job['input']['operation']=='work':
                    expected=work_id(platform,self.job['input']['url'])
                    if expected and work_id(platform,data.get('url',''))==expected:
                        note=data.get('public_note')
                        if isinstance(note,dict) and note.get('note_id')==expected:
                            found,_,_=extract_response(platform,'https://edith.xiaohongshu.com/api/sns/web/v1/feed',{'note_card':note},self.job,data['url'])
                            for item in found:self.items[item['id']]=item
                            if note.get('desc'):data['text']=str(note.get('title',''))+'\n'+str(note['desc'])
                        if xhs_media_url(data.get('video_url')):
                            item=self.items.get(expected) or {}
                            self.media={'platform':'xiaohongshu','platform_video_id':expected,'source_url':data['url'],
                                'post_caption':item.get('source_text') or item.get('title') or '', 'author':item.get('author') or '',
                                'media_urls':[data['video_url']],'_verified_media_only':True,'_http_headers':{'Referer':'https://www.xiaohongshu.com/'}}
                access=data.get('access') or {}
                if access.get('login_required') or access.get('verification_required') or data.get('page_kind')=='login' or ('扫码登录' in text and not self.verified.get(platform)):
                    self.require_login=bool(access.get('login_required') or data.get('page_kind')=='login' or not self.verified.get(platform))
                    if self.require_login:self.verified.pop(platform,None)
                    self._pause(reveal=not self.job['input'].get('background'));return
                if self.job['input']['operation']=='account' and (not account_target(platform,self.job) or canonical_account(platform,data.get('url',''))!=account_target(platform,self.job)):
                    self._complete('failed','链接未能确认到目标账号主页，请使用该账号的完整主页链接重试。',data);return
                if platform=='xiaohongshu' and self.job['input']['operation']=='account' and self.author_followers is None:
                    self.author_followers=data.get('profile_fans')
                for item in data.get('items',[]):
                    if self.job['input']['operation']=='work' and item['id']!=(
                        work_id(platform,self.job['input'].get('url','')) or work_id(platform,data.get('url',''))):continue
                    # Structured network observations take precedence over DOM summaries.
                    if item['id'] in self.items:
                        if not self.items[item['id']].get('url'):self.items[item['id']]['url']=item['url']
                        for field in ('cover_url','source_text','author','account_url'):
                            if not self.items[item['id']].get(field) and item.get(field):self.items[item['id']][field]=item[field]
                        for metric,value in item.get('metrics',{}).items():
                            if self.items[item['id']].setdefault('metrics',{}).get(metric) is None and value is not None:
                                self.items[item['id']]['metrics'][metric]=value
                    elif self.job['input']['operation']!='account' or (
                        platform=='xiaohongshu' and item.get('account_match') is True and
                        canonical_account(platform,data.get('url',''))==account_target(platform,self.job) and
                        canonical_account(platform,item.get('account_url',''))==account_target(platform,self.job)):
                        self.items[item['id']]=item
                if (self.job.get('_profile') or {}).get('lead_read') and self.job['input']['operation']=='work':
                    if not data.get('lead_comments') and self.rounds < 3:
                        self.rounds+=1
                        self.last_content=time.monotonic()
                        return
                    self._complete('succeeded','已核对作品页面',data)
                    return
                limit=self.job['input']['limit']
                if self.job['input']['operation'] in {'account','search'} and len(self.items)<limit and self.rounds<2:
                    self.rounds+=1;self.last_content=time.monotonic()
                    ctrl.CoreWebView2.ExecuteScriptAsync("""(()=>{
                        const box=[...document.querySelectorAll('main,section,div')].filter(n=>
                            n.clientHeight>350 && n.scrollHeight>n.clientHeight+450 &&
                            /auto|scroll/.test(getComputedStyle(n).overflowY)).sort((a,b)=>b.clientWidth-a.clientWidth)[0];
                        if(box)box.scrollTop=box.scrollHeight;else window.scrollBy(0,800);
                    })()""");return
                if self.job['input']['operation'] in {'account','search'} and not self.items:
                    # NavigationCompleted does not mean the SPA's work request
                    # has finished. Keep observing within the existing budget.
                    self.last_content=time.monotonic();return
                self._complete('succeeded' if self.items else 'partial' if text.strip() else 'failed',
                               '已读取平台内容' if self.items else '已读取页面文字，部分作品指标暂不可用。',data)
            except Exception as exc:self._failure('page_text',str(exc))
        def finished(task):
            try:done(task)
            finally:
                if callback in self.delegates:self.delegates.remove(callback)
        callback=Action[Task[String]](finished);self.delegates.append(callback)
        from .article_content import capture_script
        script = capture_script() if self.job['input']['platform'] == 'webpage' else DOM_SCRIPT
        if (self.job.get('_profile') or {}).get('lead_read') and self.job['input']['operation']=='work':
            from .community_runtime.lead_browser import comment_script
            script=comment_script(script,self.job['input']['url'])
        ctrl.CoreWebView2.ExecuteScriptAsync(script).ContinueWith(callback,TaskScheduler.FromCurrentSynchronizationContext())

    def _complete(self,status,message,data=None):
        if not self.job or self.terminal:return
        data=dict(data or {})
        platform=self.job['input']['platform']
        if platform == 'webpage':
            if self.article_cache:
                data['_media'] = {'article_assets': self.article_cache.snapshot()}
                if self.article_cache.document and data.get('html'):
                    from .article_browser_cache import captured_document
                    from .article_wechat import original_body
                    original = captured_document(self.root, self.article_cache.document, self.owner, self.job['id'])
                    body = original_body(original) if original else None
                    if body:
                        data['html'] = body
                        data['body_source'] = 'browser_original_document'
            self._publish(status, message, data, stage='read_complete')
            self.terminal=True; self.final_status=status; self.label.Text=message+'；返回工作台查看结果。'
            return
        selected=recent_items(self.items.values(),self.job['input']['limit'])
        if (self.job.get('_profile') or {}).get('native_read'):
            if not self.verified.get(platform):
                selected=[]
                if status in ('partial','succeeded'):status='failed';message='请核对平台登录后重试。'
            self._restore_radar_control()
        if self.job['input']['operation']=='account' and getattr(self,'author_followers',None) is not None:
            data['author_followers']=self.author_followers
        if self.job['input']['operation'] in {'account','search'}:
            # Footer hot links and background recommendations are not author evidence.
            data['text']='\n'.join(i.get('title','') for i in selected)
            if not selected and status in {'partial','succeeded'}:
                status='failed';message='已确认登录，但未读取到该账号的作品资料，请稍后重试。' if self.verified.get(platform) else '未取得本次目标的作品资料，请检查页面是否需要登录或验证。'
        data.update(items=selected,errors=self.errors[-20:],
                    login_verified=bool(self.verified.get(platform)))
        if (self.job.get('_profile') or {}).get('lead_read'):
            data['lead_identity']=self.lead_identity
        elif self.media:data['_media']=self.media
        if not data.get('url'):
            ctrl=self.controls.get(platform)
            data['url']=str(ctrl.Source) if ctrl is not None and ctrl.Source is not None else BrowserRead(request_id='result',**self.job['input']).target()
        # A failed navigation can leave WebView2 at about:blank or an internal
        # error page. Never send that as the source of a work or mask the error.
        if status in {'failed','cancelled'}:
            try:platform_url(platform,data['url'])
            except ValueError:data['url']=''
        self._publish(status,message,data,stage='read_complete' if status in {'partial','succeeded'} else status)
        self.terminal=True;self.final_status=status;self.label.Text='正在保存读取结果：'+message
        self.account_responses=[];self.account_response_bytes=0
        if status=='failed' and not self.job['input'].get('background'):self._show()
