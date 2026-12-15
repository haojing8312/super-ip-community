"""Read evaluated public WeChat video metadata; never eval downloaded source text."""
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urlsplit, urlunsplit
from .article_content import public_url


WECHAT_SCRIPT = r'''(() => {
 if(location.hostname!=='mp.weixin.qq.com')return {videos:[],cards:[],published_unix:null,pending:0};
 const ids=new Set(Array.from(source.querySelectorAll('[data-mpvid]')).map(e=>e.getAttribute('data-mpvid')));
 const paths=new Set(Array.from(source.querySelectorAll('video')).map(e=>{try{return new URL(e.currentSrc||e.src).pathname;}catch{return '';}}));
 const info=typeof videoPageInfos!=='undefined'&&Array.isArray(videoPageInfos)?videoPageInfos:[];
 const clean=u=>{try{const p=new URL(String(u).replaceAll('&amp;','&'));return p.hostname==='mpvideo.qpic.cn'&&p.pathname.endsWith('.mp4')&&!p.username&&!p.password? 'https://'+p.host+p.pathname+p.search:'';}catch{return '';}};
 const videos=info.filter(v=>ids.has(v.video_id)||(Array.isArray(v.mp_video_trans_info)?v.mp_video_trans_info:[]).some(x=>{try{return paths.has(new URL(x.url).pathname);}catch{return false;}})).slice(0,300).map(v=>({id:String(v.video_id),
  blocked:!!(Number(v.is_mp_video_delete)||Number(v.is_mp_video_forbid)||Number(v.is_appmsg_unauthorized)),
  variants:(Array.isArray(v.mp_video_trans_info)?v.mp_video_trans_info:[]).slice(0,16).map(x=>({url:clean(x.url),width:Number(x.width)||0,height:Number(x.height)||0,bytes:Number(x.filesize)||0,duration_ms:Number(x.duration_ms)||0,quality:Number(x.video_quality_level)||0,format_id:Number(x.format_id)||0})).filter(x=>x.url)}));
 const selected=videos.filter(v=>!v.blocked).flatMap(v=>v.variants.filter(x=>x.bytes<=134217728).sort((a,b)=>b.quality-a.quality||b.width*b.height-a.width*a.height||a.format_id-b.format_id).slice(0,1).map(x=>x.url));
 for(const e of source.querySelectorAll('img[data-src]')){
  try{const p=new URL(e.getAttribute('data-src'));if(['http:','https:'].includes(p.protocol)&&p.hostname==='mmbiz.qpic.cn'&&!p.username&&!p.password)selected.push(p.href);}catch{}
 }
 // Only explicit public media candidates from this article, never arbitrary
 // page instructions or credentials. Responses are copied by the native host.
 const cards=[];
 for(const e of source.querySelectorAll('mp-common-videosnap[data-url]')){
  try{const p=new URL(e.getAttribute('data-url'));if(p.protocol==='https:'&&p.hostname==='findermp.video.qq.com'&&!p.username&&!p.password){selected.push(p.href);cards.push({id:String(e.getAttribute('data-id')||''),url:p.href});}}catch{}
 }
 const state=window.__superipArticlePublicMedia;
 const work=state&&state.seen instanceof Set?state:(window.__superipArticlePublicMedia={seen:new Set(),pending:0});
 for(const url of selected.slice(0,300))if(!work.seen.has(url)){
  work.seen.add(url);work.pending++;
  const control=new AbortController(),timer=setTimeout(()=>control.abort(),45000);
  fetch(url,{credentials:'omit',cache:'force-cache',signal:control.signal}).then(async response=>{
   const reader=response.body?.getReader();let size=0;
   if(reader)while(true){const part=await reader.read();if(part.done)break;size+=part.value.byteLength;if(size>134217728){await reader.cancel();break;}}
  }).catch(()=>{}).finally(()=>{clearTimeout(timer);work.pending--;});
 }
 return {videos,cards:cards.slice(0,300),published_unix:typeof ct!=='undefined'?Number(ct):null,pending:work.pending};
})()'''


def apply_video_metadata(media, entries):
    by_id = {v.get('id'): v for v in entries[:300] if isinstance(v, dict)} if isinstance(entries, list) else {}
    for item in media:
        video = by_id.get(item.get('video_id'))
        if not video or video.get('blocked') is not False: continue
        choices = []
        variants = video.get('variants', [])
        if not isinstance(variants, list): continue
        for raw in variants[:16]:
            if not isinstance(raw, dict): continue
            try:
                url = public_url(unescape(raw.get('url', '')))
                parsed = urlsplit(url)
                if parsed.scheme != 'https' or parsed.hostname != 'mpvideo.qpic.cn' or not parsed.path.endswith('.mp4'): continue
                values = {k: raw.get(k, 0) for k in ('width', 'height', 'bytes', 'duration_ms', 'quality', 'format_id')}
                if any(type(v) is not int or v < 0 for v in values.values()): continue
                if values['width'] > 16384 or values['height'] > 16384 or values['bytes'] > 128*1024*1024: continue
                choices.append({'url': url, **values})
            except (TypeError, ValueError): continue
        if choices:
            unique = {v['url']: v for v in choices}
            chosen = sorted(unique.values(), key=lambda v: (-v['quality'], -v['width']*v['height'], v['format_id'], urlsplit(v['url']).path))[0]
            item.update(url=chosen['url'], embedded=False, unavailable=False, status='discovered',
                        video_candidates=len(unique), chosen_variant={k: v for k, v in chosen.items() if k != 'url'},
                        selection_reason='公开MP4候选按质量等级、分辨率和格式编号选择；实际类型仍须校验')


def publication_time(value):
    if type(value) not in (int, float) or not 0 < value < 4102444800: return None
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def apply_card_metadata(media, entries):
    if not isinstance(entries, list): return
    cards = {c['id']: c for c in entries[:300] if isinstance(c, dict) and isinstance(c.get('id'), str) and c['id']}
    for item in media:
        if not item.get('card') or item.get('card_id') not in cards: continue
        try:
            url = public_url(cards[item['card_id']].get('url', ''))
            if urlsplit(url).hostname != 'findermp.video.qq.com': continue
            item.update(url=url, unavailable=False, status='discovered', resource_source='current_page_card')
        except (ValueError, TypeError): continue


def public_snapshot(snapshot):
    """Media query strings can contain short-lived signatures; consumers use owned asset IDs."""
    from copy import deepcopy
    result = deepcopy(snapshot)
    for item in result.get('media', []) + result.get('blocks', []):
        for key in ('url', 'poster_url'):
            if item.get(key):
                p = urlsplit(item[key]); item[key] = urlunsplit((p.scheme, p.netloc, p.path, '', ''))
    return result


def original_body(html):
    """Extract only the SSR js_content element, retaining order without executing scripts."""
    from html.parser import HTMLParser
    from .article_content import ArticleParser, MAX_HTML
    class Body(HTMLParser):
        def __init__(self): super().__init__(convert_charrefs=False); self.level=0; self.parts=[]; self.finished=False
        def handle_starttag(self, tag, attrs):
            if self.finished: return
            if not self.level and dict(attrs).get('id')=='js_content': self.level=1; self.parts.append(self.get_starttag_text()); return
            if self.level:
                self.parts.append(self.get_starttag_text())
                if tag not in ArticleParser.void:self.level+=1
        def handle_endtag(self,tag):
            if self.level and tag not in ArticleParser.void:
                self.parts.append('</'+tag+'>');self.level-=1
                if not self.level:self.finished=True
        def handle_startendtag(self,tag,attrs):
            self.handle_starttag(tag,attrs)
            if tag not in ArticleParser.void:self.handle_endtag(tag)
        def handle_data(self,data):
            if self.level:self.parts.append(data)
        def handle_entityref(self,name):
            if self.level:self.parts.append('&'+name+';')
        def handle_charref(self,name):
            if self.level:self.parts.append('&#'+name+';')
    reader=Body();reader.feed(html);body=''.join(reader.parts)
    return body if reader.finished and len(body.encode('utf-8'))<=MAX_HTML else None
