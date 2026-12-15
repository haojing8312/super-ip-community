"""Bounded public-content extraction shared by the native browser and business jobs."""
import hashlib
import json
import re
from collections import deque
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .learning_catalog import account_works
from .source_platform_setup import signed_in
from .video_providers.fallbacks import detail_source

ACCESS_SCRIPT = r'''(() => {
 const visible=e=>!!e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden';
 const shown=s=>Array.from(document.querySelectorAll(s)).some(visible);
 const dialogs=Array.from(document.querySelectorAll('[role="dialog"]')).filter(visible).map(e=>e.innerText||'').join('\n');
 return {login_required:/login|passport/i.test(location.pathname)||shown('[data-e2e="login-panel"],.login-panel,.login-mask,.login-container,.login-modal')||/扫码登录|请先登录/.test(dialogs),
  verification_required:shown('#captcha_container,.captcha_verify_container,.secsdk-captcha-drag-wrapper,.captcha-container,iframe[src*="verifycenter"]')||/安全验证|完成验证|验证码/.test(dialogs)};
})()'''

DOM_SCRIPT = r'''(() => {
 const visible=e=>!!e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden';
 const links=Array.from(document.querySelectorAll('a[href]')).filter(visible);
 const items=[], seen=new Set();
 const detail=document.querySelector('#noteContainer')||document.querySelector('.note-detail-mask');
 const detailTitle=detail?.querySelector('#detail-title');
 const currentId=(location.pathname.match(/\/(?:explore|discovery\/item)\/([a-zA-Z0-9]+)/)||location.pathname.match(/^\/user\/profile\/[^/]+\/([a-zA-Z0-9]+)/))?.[1];
 // Read only the current note's public detail, never dump the page's whole state.
 const note=window.__INITIAL_STATE__?.note?.noteDetailMap?.[currentId]?.note;
 const streams=note?.video?.media?.stream||{};
 const secureMedia=u=>{try{const p=new URL(u);return ['http:','https:'].includes(p.protocol)&&!p.username&&!p.password&&(!p.port||p.port==='443')&&/(^|\.)xhscdn\.com$/.test(p.hostname)?'https://'+p.host+p.pathname+p.search:'';}catch{return '';}};
 const mediaCandidates=[...(Array.isArray(streams.h264)?streams.h264:[]),...(Array.isArray(streams.h265)?streams.h265:[])].flatMap(v=>[v.masterUrl||v.master_url,...(v.backupUrls||v.backup_urls||[])]);
 const currentMedia=mediaCandidates.map(secureMedia).find(Boolean)||secureMedia(detail?.querySelector('video')?.currentSrc);
 const cover=note?.imageList?.[0]?.urlDefault||note?.imageList?.[0]?.url||detail?.querySelector('video')?.poster||detail?.querySelector('.note-slider img,.media-container img')?.src||'';
 if(currentId&&detailTitle&&visible(detailTitle)){
  const author=detail.querySelector('.author-container a[href*="/user/profile/"],.author-wrapper a[href*="/user/profile/"]');
  const count=s=>{const t=(detail.querySelector(s)?.innerText||'').trim();return /^\d+$/.test(t)?Number(t):null;};
  items.push({id:currentId,url:location.href,title:detailTitle.innerText.trim(),author:author?.innerText?.trim()||'',
    account_url:author?.href||'',kind:detail.querySelector('video')?'video':'image',source_text:detail.querySelector('#detail-desc')?.innerText||'',cover_url:cover,metrics:{likes:count('.like-wrapper .count'),saves:count('.collect-wrapper .count'),comments:count('.chat-wrapper .count')}});
  seen.add(currentId);
 }
 for(const a of links){
  const u=new URL(a.href), m=u.pathname.match(/\/(?:explore|discovery\/item|search_result|video)\/([a-zA-Z0-9_-]+)/)||u.pathname.match(/^\/user\/profile\/[^/]+\/([a-zA-Z0-9_-]+)/);
  if(!m||seen.has(m[1]))continue;
  seen.add(m[1]);
  const card=a.closest('section.note-item')||a.closest('article')||a.parentElement;
  const title=(card?.querySelector('.title')?.innerText||a.innerText||card?.innerText||'').trim().slice(0,500);
  const author=Array.from(card?.querySelectorAll('a[href]')||[]).find(x=>/^\/user\/profile\/[^/]+\/?$/.test(new URL(x.href).pathname));
  const account=author?new URL(author.href):null;
  const match=!!account&&account.origin===location.origin&&account.pathname.replace(/\/$/,'')===location.pathname.replace(/\/$/,'');
  const likes=(card?.querySelector('.like-wrapper .count')?.innerText||'').trim();
  if(title)items.push({id:m[1],url:a.href,title,author:author?.innerText?.trim()||'',
    account_url:account?account.origin+account.pathname:'',account_match:match,
    cover_url:card?.querySelector('img')?.src||'',metric_display:{likes},
    metrics:{likes:/^\d+$/.test(likes)?Number(likes):null},kind:'work'});
  if(items.length>=30)break;
 }
 const fanEl=[...document.querySelectorAll('.user-info .data-info .user-interactions > *, .user-info .user-interactions > *, .user-page .data-info > *')].find(e=>visible(e)&&/^[\d,]+\s*粉丝$/.test(e.innerText.trim()));
 const fanText=fanEl?.innerText.trim().match(/^([\d,]+)\s*粉丝$/)?.[1]||'';
 const fanCount=/^(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(fanText)?Number(fanText.replaceAll(',','')):null;
 return JSON.stringify({url:location.href,title:document.title,profile_fans:fanCount,
  text:(detailTitle&&visible(detailTitle)?[detailTitle.innerText,detail.querySelector('#detail-desc')?.innerText||''].join('\n'):(document.body?.innerText||'')).slice(0,24000),items,
  video_url:currentMedia,
  public_note:note?{note_id:currentId,title:note.title||'',desc:note.desc||'',user:{user_id:note.user?.userId||note.user?.user_id,nickname:note.user?.nickname},interact_info:note.interactInfo||{},type:note.type,time:note.time}:null,
  access:__SUPERIP_ACCESS__,page_kind:/login|passport/i.test(location.pathname)?'login':'page'});
})()'''.replace('__SUPERIP_ACCESS__', ACCESS_SCRIPT)

HUMAN_SCRIPT = r'''(() => {
 if(window.__superipHumanInstalled)return;
 window.__superipHumanInstalled=true;
 const tell=e=>{if(e.isTrusted)window.chrome?.webview?.postMessage('superip-human-input');};
 document.addEventListener('pointerdown',tell,true);
 document.addEventListener('keydown',tell,true);
})()'''


def identity(platform, path, value):
    if platform=='douyin' and path.rstrip('/').endswith('/user/profile/self'):
        verified=signed_in(value)
        uid=str((value.get('user') or {}).get('uid') or '')
    elif platform=='xiaohongshu' and path.endswith('/user/me'):
        data=value.get('data') or {}
        uid=str(data.get('user_id') or '')
        verified=bool(uid) and data.get('guest') is False and value.get('success') is True
    else:return None
    return {'verified':verified,'identity_hash':hashlib.sha256(uid.encode()).hexdigest() if verified else None}


def integer(value):
    if type(value) is int and 0<=value<=10**15:return value
    if isinstance(value,str) and value.isdigit() and len(value)<=15:return int(value)
    return None


def search_payload(body):
    """Douyin search can return successive JSON objects in one response."""
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        parts = []
        pos = 0
        for attempt,match in enumerate(re.finditer(r'\{(?="(?:data|status_code|aweme_info|type|business_data|aweme_id|log_pb|search_nil_info)")',body)):
            if attempt>=1500:break
            if match.start()<pos:
                continue
            try:
                item,pos=decoder.raw_decode(body,match.start())
            except json.JSONDecodeError:
                continue
            parts.append(item)
            if len(parts)>=100:
                break
        if not parts:
            raise
        return {'parts':parts}


def author_total(platform, url, payload, page_url):
    """Accept totals only from the matching public profile, never a search card."""
    page=canonical_account(platform,page_url)
    if not page or not isinstance(payload,dict):return None
    parsed=urlsplit(url)
    if parsed.scheme!='https':return None
    if platform=='douyin':
        if parsed.hostname not in {'www.douyin.com','douyin.com'} or parsed.path.rstrip('/')!='/aweme/v1/web/user/profile/other':return None
        author=payload.get('user') or {}
        if not isinstance(author,dict) or author.get('sec_uid')!=page.rsplit('/',1)[1]:return None
        return integer(author.get('follower_count'))
    if parsed.hostname not in {'www.xiaohongshu.com','edith.xiaohongshu.com'} or parsed.path.rstrip('/')!='/api/sns/web/v1/user/otherinfo':return None
    data=payload.get('data')
    if not isinstance(data,dict) or not payload.get('success'):return None
    from urllib.parse import parse_qs
    if parse_qs(parsed.query).get('target_user_id')!=[page.rsplit('/',1)[1]]:return None
    for field in data.get('interactions') or []:
        if isinstance(field,dict) and field.get('type')=='fans':
            return integer(field.get('count'))
    return None


def work_id(platform, url):
    pattern = r'/(?:video|note)/(\d+)' if platform == 'douyin' else r'/(?:explore|discovery/item|search_result)/([a-zA-Z0-9_-]+)'
    match = re.search(pattern, urlsplit(url).path)
    if not match and platform=='xiaohongshu':
        match=re.search(r'^/user/profile/[^/]+/([a-zA-Z0-9_-]+)',urlsplit(url).path)
    return match[1] if match else None


def published_time(value):
    if isinstance(value,(int,float)) and not isinstance(value,bool):
        try:return datetime.fromtimestamp(value/1000 if value>10**12 else value,timezone.utc).isoformat()
        except (ValueError,OverflowError,OSError):return None
    return None


def recent_items(items,limit):
    # Dates are platform publication times, never the local observation time.
    def timestamp(item):
        try:return datetime.fromisoformat(item.get('published_at') or '').timestamp()
        except (ValueError,TypeError,OSError):return float('-inf')
    return sorted(items,key=timestamp,reverse=True)[:limit]


def canonical_account(platform,url):
    """An explicit public account identity, never a login, feed or work page."""
    try:
        p=urlsplit(url)
        hosts={'douyin.com','www.douyin.com'} if platform=='douyin' else {'xiaohongshu.com','www.xiaohongshu.com'}
        pattern=r'/user/([A-Za-z0-9_-]{1,200})/?' if platform=='douyin' else r'/user/profile/([A-Za-z0-9_-]{1,200})/?'
        match=re.fullmatch(pattern,p.path)
        if p.scheme!='https' or p.hostname not in hosts or p.username or p.password or p.port not in (None,443) or not match:return None
        if match[1] in {'self','me'}:return None
        return ('https://www.douyin.com/user/' if platform=='douyin' else 'https://www.xiaohongshu.com/user/profile/')+match[1]
    except (ValueError,TypeError):return None


def account_share_url(platform,url):
    try:
        p=urlsplit(url)
        hosts={'v.douyin.com'} if platform=='douyin' else {'xhslink.com','www.xhslink.com','xhslink.cn','www.xhslink.cn'}
        return p.scheme=='https' and p.hostname in hosts and not p.username and not p.password and p.port in (None,443) and bool(re.fullmatch(r'/[A-Za-z0-9/_-]{1,200}/?',p.path))
    except (ValueError,TypeError):return False


def share_account_identity(platform,url):
    if platform!='douyin':return None
    try:
        p=urlsplit(url)
        if p.scheme!='https' or p.hostname not in {'iesdouyin.com','www.iesdouyin.com','www.douyin.com','douyin.com'} or p.username or p.password or p.port not in (None,443):return None
        match=re.fullmatch(r'/share/user/([A-Za-z0-9_-]{1,200})/?',p.path)
        return canonical_account(platform,'https://www.douyin.com/user/'+match[1]) if match else None
    except (ValueError,TypeError):return None


def account_target(platform,job):
    original=job['input'].get('url','')
    return canonical_account(platform,original) or (canonical_account(platform,job.get('_resolved_account_url','')) if account_share_url(platform,original) else None)


class AccountNavigation:
    """Pin identity only from the original URL's verified top-level redirect chain."""
    def __init__(self,platform,original):
        self.platform,self.original=platform,original
        self.target=canonical_account(platform,original)
        self.arm()

    def arm(self):
        self.navigation_id=None;self.valid=False;self.expected=self.target;self.continuation=None

    def started(self,url,navigation_id,redirected,user_initiated=False):
        if not redirected:
            candidate=share_account_identity(self.platform,url) or canonical_account(self.platform,url)
            automatic=(self.valid and not user_initiated and candidate and
                       ((self.continuation and candidate==self.continuation) or (self.target and candidate==self.target)))
            self.navigation_id=navigation_id if url==self.original or automatic else None
            self.valid=self.navigation_id is not None
        elif self.valid:
            from .browser_service import platform_url
            try:platform_url(self.platform,url)
            except ValueError:self.valid=False
            self.valid=self.valid and navigation_id==self.navigation_id
        if self.valid:
            candidate=share_account_identity(self.platform,url) or canonical_account(self.platform,url)
            if candidate:
                if self.expected and candidate!=self.expected:self.valid=False
                else:self.expected=candidate

    def completed(self,url,navigation_id,success):
        if not success:self.valid=False;return None
        if not self.valid or self.navigation_id!=navigation_id:return None
        shared=share_account_identity(self.platform,url)
        if shared and account_share_url(self.platform,self.original):
            if self.expected and shared!=self.expected:self.valid=False;return None
            self.expected=shared;self.continuation=shared;return None
        resolved=canonical_account(self.platform,url)
        if not resolved or (self.target and resolved!=self.target) or (self.expected and resolved!=self.expected):return None
        if not self.target and not account_share_url(self.platform,self.original):return None
        self.target=resolved;self.continuation=None
        return resolved


def extract_response(platform,url,payload,job,page_url):
    parsed=urlsplit(url)
    if not isinstance(payload,dict):return [],None,None
    trusted=(parsed.hostname in {'www.douyin.com','douyin.com'} if platform=='douyin' else
             parsed.hostname in {'www.xiaohongshu.com','xiaohongshu.com','edith.xiaohongshu.com'})
    if not trusted:return [],None,None
    login=identity(platform,parsed.path,payload)
    if login is not None:return [],None,login
    operation=job['input']['operation']; expected_url=job['input'].get('url') or ''
    target=account_target(platform,job) if operation=='account' else None
    if operation=='account' and (not target or canonical_account(platform,page_url)!=target):return [],None,None
    expected_id=work_id(platform,expected_url) or work_id(platform,page_url)
    items={};media=None;todo=deque([payload]);nodes=0
    while todo and nodes<15000 and len(items)<200:
        v=todo.popleft();nodes+=1
        if isinstance(v,list):todo.extend(v[:100])
        elif isinstance(v,dict):
            if platform=='douyin' and v.get('aweme_id'):
                identifier=str(v['aweme_id']);author=v.get('author') or {};uid=author.get('sec_uid')
                if uid and (operation!='work' or expected_id==identifier):
                    account='https://www.douyin.com/user/'+uid
                    if operation!='account' or canonical_account(platform,account)==target:
                        for item in account_works(v,account):
                            item['author']=str(author.get('nickname') or '')[:100]
                            item['description']=str(v.get('desc') or '')[:6000]
                            video=v.get('video') or {}
                            cover=(video.get('cover') or video.get('origin_cover') or {}).get('url_list') or []
                            item['cover_url']=cover[0] if cover else ''
                            item['kind']='image' if v.get('aweme_type')==68 else 'video'
                            if type(v.get('is_top')) in (int,bool) and v['is_top'] in (0,1):
                                item['pinned']=bool(v['is_top'])
                            items[item['id']]=item
                    if operation=='work':media=detail_source({'aweme_detail':v},expected_id) or media
            elif platform=='xiaohongshu':
                note=v.get('note_card') or v.get('noteCard')
                if not note and '/user_posted' in parsed.path and v.get('user') and v.get('note_id'):
                    note=v
                if isinstance(note,dict):
                    identifier=str(note.get('note_id') or v.get('id') or '')
                    author=note.get('user') or {};uid=author.get('user_id') or author.get('userId')
                    actual_account='https://www.xiaohongshu.com/user/profile/'+str(uid) if uid else ''
                    match=operation!='account' or canonical_account(platform,actual_account)==target
                    if identifier and re.fullmatch(r'[a-zA-Z0-9_-]{1,128}',identifier) and match and (operation!='work' or identifier==expected_id):
                        info=note.get('interact_info') or note.get('interactInfo') or {}
                        original=page_url if operation=='work' and work_id(platform,page_url)==identifier else ''
                        pinned=note.get('is_top',note.get('isTop',note.get('is_pinned')))
                        items[identifier]={'id':identifier,'url':original,'title':note.get('display_title') or note.get('title') or '',
                            'pinned':bool(pinned) if type(pinned) in (int,bool) and pinned in (0,1) else None,
                            'author':author.get('nickname'),'account_url':actual_account,'kind':note.get('type') or 'work',
                            'cover_url':(note.get('cover') or {}).get('url_default') or (note.get('cover') or {}).get('urlDefault') or '',
                            'source_text':note.get('desc') or '',
                            'description':note.get('desc') or '',
                            'published_at':published_time(note.get('time')),
                            'metrics':{k:integer(info.get(raw,info.get(camel))) for k,(raw,camel) in {
                                'likes':('liked_count','likedCount'),'comments':('comment_count','commentCount'),
                                'saves':('collected_count','collectedCount'),'shares':('share_count','shareCount')}.items()}}
                        if operation=='work' and identifier==expected_id:
                            streams=((note.get('video') or {}).get('media') or {}).get('stream') or {}
                            urls=[s.get('master_url') or s.get('masterUrl') for k in ('h264','h265') for s in streams.get(k,[]) if isinstance(s,dict)]
                            urls=[safe for u in urls if (safe:=secure_xhs_media_url(u))]
                            if urls:media={'platform':'xiaohongshu','platform_video_id':identifier,'source_url':page_url,
                                'post_caption':note.get('desc') or note.get('title') or '', 'author':author.get('nickname') or '',
                                'media_urls':urls[:4],'_verified_media_only':True,'_http_headers':{'Referer':'https://www.xiaohongshu.com/'}}
            todo.extend(x for x in v.values() if isinstance(x,(dict,list)))
    return list(items.values()),media,None


def xhs_media_url(url):
    if not isinstance(url,str):return False
    try:
        p=urlsplit(url);h=p.hostname or ''
        return p.scheme=='https' and not p.username and not p.password and p.port in (None,443) and (h=='xhscdn.com' or h.endswith('.xhscdn.com'))
    except ValueError:return False


def secure_xhs_media_url(url):
    """Upgrade an explicit public note CDN resource; never downgrade downloads."""
    if not isinstance(url,str):return None
    candidate='https://'+url[7:] if url.startswith('http://') else url
    return candidate if xhs_media_url(candidate) else None
