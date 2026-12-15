"""Bounded article extraction. Page content is data, never a desktop command."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote


MAX_HTML = 2_000_000
MAX_TEXT = 200_000
MAX_MEDIA = 300


def public_url(value: str, base: str = '') -> str:
    if not isinstance(value, str) or any(ord(c) < 32 or c == '\\' for c in value):
        raise ValueError('请使用公开网站的 HTTP 或 HTTPS 链接')
    url = urljoin(base, value.strip())
    p = urlsplit(url)
    host = p.hostname or ''
    if (p.scheme not in {'http', 'https'} or not host or p.username is not None or p.password is not None
            or p.port not in (None, 80, 443) or len(url) > 8000
            or any(c.isspace() or ord(c) < 32 for c in url)
            or host.lower().rstrip('.').endswith(('.localhost', '.local', '.internal'))
            or host.lower().rstrip('.') == 'localhost'):
        raise ValueError('请使用公开网站的 HTTP 或 HTTPS 链接')
    try:
        address = ipaddress.ip_address(host.rstrip('.'))
    except ValueError:
        if '.' not in host or '%' in host or '\\' in host:
            raise ValueError('请使用公开网站链接') from None
    else:
        if not address.is_global:
            raise ValueError('不能读取本机或内网地址')
    return urlunsplit((p.scheme, p.netloc, p.path or '/', p.query, ''))


# The clone is sanitized before transport and never rendered as HTML in the app.
# Bounded scrolling lets lazy media load; extraction is retried until the bottom.
ARTICLE_SCRIPT = r'''(() => {
 const article=document.querySelector('#js_content');
 const source=article||document.querySelector('article')||document.querySelector('main,[role="main"]')||document.body;
 if(!source)return JSON.stringify({url:location.href,title:document.title,html:'',complete:false});
 const copy=source.cloneNode(true);
 const originals=source.querySelectorAll('*'), copies=copy.querySelectorAll('*');
 copies.forEach((e,i)=>{
  const live=originals[i];
  if(e.tagName==='IMG'){
   const loaded=live.naturalWidth>1&&/^https?:/.test(live.currentSrc||'')?live.currentSrc:'';
   const src=loaded||live.getAttribute('data-src')||live.getAttribute('data-original')||live.getAttribute('data-lazy-src')||live.getAttribute('src');
   if(src)e.setAttribute('data-src',src);
  }
  if(e.tagName==='VIDEO'&&live.currentSrc)e.setAttribute('src',live.currentSrc);
  if(!['IMG','VIDEO','SOURCE','SCRIPT','STYLE'].includes(e.tagName)){
   const match=getComputedStyle(live).backgroundImage.match(/^url\(["']?(.*?)["']?\)$/);
   if(match&&match[1]){const img=document.createElement('img');img.setAttribute('data-src',match[1]);img.alt=live.getAttribute('aria-label')||'';e.prepend(img);}
  }
 });
 copy.querySelectorAll('script,style,noscript,nav,footer,form,button,input,textarea,select,svg,[aria-hidden="true"],[hidden]').forEach(e=>e.remove());
 copy.querySelectorAll('*').forEach(e=>{
  for(const a of Array.from(e.attributes))if(/^on/i.test(a.name)||['srcdoc','nonce','integrity'].includes(a.name))e.removeAttribute(a.name);
  for(const key of ['src','data-src','poster'])if(e.getAttribute(key)){try{e.setAttribute(key,new URL(e.getAttribute(key),document.baseURI).href);}catch{e.removeAttribute(key);}}
 });
 const complete=window.scrollY+window.innerHeight>=document.documentElement.scrollHeight-12;
 const wechat=__WECHAT_METADATA__;
 const value={url:location.href,title:(document.querySelector('#activity-name,h1')?.textContent||document.title).trim(),
 author:document.querySelector('#js_name,meta[name="author"]')?.getAttribute('content')||document.querySelector('#js_name')?.textContent||'',
 html:copy.outerHTML,complete,article_missing:location.hostname==='mp.weixin.qq.com'&&!article,videos:wechat.videos,cards:wechat.cards,published_unix:wechat.published_unix,media_pending:wechat.pending,
 access:{verification_required:!!document.querySelector('#captcha_container,.captcha-container,iframe[src*="verifycenter"]')||/环境异常|完成验证后即可继续访问|当前环境异常|请在微信客户端打开/.test(document.body.innerText.slice(0,2000)),login_required:false}};
 if(!complete)window.scrollBy(0,Math.max(600,window.innerHeight*.85));
 return JSON.stringify(value);
})()'''


def capture_script():
    from .article_wechat import WECHAT_SCRIPT
    return ARTICLE_SCRIPT.replace('__WECHAT_METADATA__', WECHAT_SCRIPT)


class ArticleParser(HTMLParser):
    skip = {'script', 'style', 'noscript', 'nav', 'footer', 'form', 'button', 'svg', 'head'}
    void = {'img', 'br', 'hr', 'input', 'meta', 'link', 'source', 'wbr', 'area', 'base', 'col', 'embed', 'param', 'track'}
    boundaries = {'p', 'div', 'section', 'article', 'main', 'h1', 'h2', 'h3', 'h4', 'h5', 'li', 'blockquote', 'figcaption', 'tr'}

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.stack, self.blocks, self.pending = base, [], [], []

    def flush(self):
        value = re.sub(r'\s+', ' ', ''.join(self.pending)).strip()
        self.pending = []
        if value:
            self.blocks.append({'kind': 'text', 'text': value})

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        ignored = any(x[1] for x in self.stack) or tag in self.skip or 'hidden' in attr or attr.get('aria-hidden') == 'true'
        if not ignored:
            if tag in self.boundaries or tag == 'br': self.flush()
            kind = 'image' if tag == 'img' else 'video' if tag in {'video', 'iframe', 'mp-video', 'mp-common-videosnap', 'mp-common-videoplayer'} else None
            if tag == 'source' and any(t == 'video' for t, _ in self.stack):
                video = next((b for b in reversed(self.blocks) if b['kind'] == 'video'), None)
                if video is not None and not video['url']:
                    try: video['url'] = public_url(attr.get('src') or '', self.base) if attr.get('src') else ''
                    except ValueError: pass
                    video['unavailable'] = not bool(video['url'])
            if kind:
                self.flush()
                card = tag == 'mp-common-videosnap'
                raw = (attr.get('data-url') if card else None) or attr.get('data-src') or attr.get('src') or ''
                # Empty/lazy players are retained as missing media, never silently dropped.
                try: url = public_url(raw, self.base) if raw else ''
                except ValueError: url = ''
                try:
                    poster = public_url(unquote(attr.get('data-cover') or attr.get('poster') or ''), self.base) if attr.get('data-cover') or attr.get('poster') else ''
                    if poster.startswith('http://mmbiz.qpic.cn/'): poster = 'https://' + poster[7:]
                except ValueError: poster = ''
                self.blocks.append({'kind': kind, 'url': url, 'caption': (attr.get('alt') or attr.get('title') or '')[:2000],
                                    'embedded': tag in {'iframe', 'mp-video', 'mp-common-videoplayer'},
                                    'video_id': attr.get('data-mpvid', '')[:100], 'card': card,
                                    'card_id': attr.get('data-id', '')[:512] if card else '',
                                    'poster_url': poster,
                                    'unavailable': not bool(url), 'format_hint': attr.get('data-type', '')[:20]})
        if tag not in self.void: self.stack.append((tag, ignored))

    def handle_endtag(self, tag):
        if not any(x[1] for x in self.stack) and tag in self.boundaries: self.flush()
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, value):
        if not any(x[1] for x in self.stack): self.pending.append(value)


def extract_article(data: dict) -> dict:
    url = public_url(str(data.get('url') or ''))
    html = data.get('html', '')
    if not isinstance(html, str) or len(html.encode('utf-8')) > MAX_HTML:
        raise ValueError('页面内容过大，请选择正文区域或导入文章文件')
    parser = ArticleParser(url)
    parser.feed(html); parser.flush()
    blocks = parser.blocks
    text = '\n\n'.join(b['text'] for b in blocks if b['kind'] == 'text')
    if not text.strip(): raise ValueError('尚未读取到正文，请完成验证或打开文章正文页')
    if len(text) > MAX_TEXT or len(blocks) > 6000:
        raise ValueError('正文超过本次读取范围，请分篇读取；没有截断原文')
    media = []
    for i, block in enumerate(blocks): block['id'] = f'b{i+1}'
    for i, block in enumerate(blocks):
        if block['kind'] == 'text': continue
        before = next((b for b in reversed(blocks[:i]) if b['kind'] == 'text'), {})
        after = next((b for b in blocks[i+1:] if b['kind'] == 'text'), {})
        block['media_id'] = f'm{len(media)+1}'
        media.append({**block, 'id': block['media_id'], 'block_id': block['id'],
                      'before': before.get('text', '')[-2000:], 'after': after.get('text', '')[:2000],
                      'before_block_id': before.get('id'), 'after_block_id': after.get('id'),
                      'context_excerpt': len(before.get('text', '')) > 2000 or len(after.get('text', '')) > 2000,
                      'status': 'unavailable' if block['unavailable'] else 'discovered'})
    if len(media) > MAX_MEDIA: raise ValueError('页面素材超过300处，请分篇读取；没有省略素材')
    from .article_wechat import apply_video_metadata, apply_card_metadata, publication_time
    if urlsplit(url).hostname == 'mp.weixin.qq.com':
        apply_video_metadata(media, data.get('videos', []))
        apply_card_metadata(media, data.get('cards', []))
    snapshot = {'url': url, 'title': str(data.get('title') or '网页文章').strip()[:300],
                'author': str(data.get('author') or '').strip()[:200], 'text': text, 'blocks': blocks, 'media': media,
                'complete': data.get('complete') is True, 'published_at': publication_time(data.get('published_unix')),
                'body_source': 'browser_original_document' if data.get('body_source') == 'browser_original_document' else 'rendered_dom'}
    snapshot['sha256'] = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return snapshot
