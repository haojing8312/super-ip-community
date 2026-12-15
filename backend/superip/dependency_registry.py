"""Frozen authority metadata; mirrors may only serve the exact selected artifact."""
from __future__ import annotations
from contextlib import contextmanager
from copy import deepcopy
import base64
import hashlib
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import platform
import re
import secrets
import ssl
import sys
import threading
from urllib.parse import quote, unquote, urljoin, urlsplit
from html.parser import HTMLParser

import httpx

from .component_sources import DownloadSource, SourceCancelled, SourceDownloadTimeout, SourcePolicyError, SourceSlow
from .dependency_cache import Cache, OwnedCache, MAX_METADATA, digest, locked, safe
from .dependency_source_policy import address, freeze, hosts, ordered
from .media_runner import MediaFailure
from .motiongit_session import save
from .node_options import require_option

PYTHON_INDEX = 'https://pypi.org/simple/'
NPM_INDEX = 'https://registry.npmjs.org/'
NPM_BOOTSTRAP_VERSION = '11.6.2'
NPM_BOOTSTRAP_INTEGRITY = 'sha512-7iKzNfy8lWYs3zq4oFPa8EXZz5xt9gQNKJZau3B1ErLBb6bF7sBJ00x09485DOvRT2l5Gerbl3VlZNT57MxJVA=='


def request_failure(exc):
    """Keep retry decisions about the failure, independent of template identity."""
    if isinstance(exc, MediaFailure):
        return exc
    if isinstance(exc, SourceCancelled):
        return MediaFailure('cancelled', '准备已停止，已有素材与工程保留。')
    cause, visited, certificate = exc, set(), False
    while cause is not None and id(cause) not in visited:
        visited.add(id(cause))
        certificate = certificate or isinstance(cause, ssl.SSLCertVerificationError) or 'CERTIFICATE_VERIFY_FAILED' in str(cause)
        cause = cause.__cause__ or cause.__context__
    status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
    retryable = False
    if certificate:
        category = 'dependency_certificate_failed'
    elif status is not None:
        retryable = status in {429, 500, 502, 503, 504}
        category = 'dependency_download_failed' if retryable else 'dependency_metadata_rejected'
    elif isinstance(exc, (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError,
                          SourceDownloadTimeout, SourceSlow)):
        category, retryable = 'dependency_download_failed', True
    elif isinstance(exc, OSError):
        category = ('dependency_disk_full' if exc.errno == 28 or getattr(exc, 'winerror', None) == 112 else
                    'dependency_permission_failed' if isinstance(exc, PermissionError) or exc.errno in {1, 13}
                    or getattr(exc, 'winerror', None) == 5 else 'dependency_cache_failed')
    elif isinstance(exc, (ValueError, KeyError, TypeError)):
        category = 'dependency_metadata_invalid'
    else:
        category = 'runtime_error'
    messages = {
        'dependency_download_failed': '依赖版本或下载记录暂时不可用，已保留原任务。',
        'dependency_certificate_failed': '模板所需文件的安全连接校验未通过，请检查网络后继续原任务。',
        'dependency_permission_failed': '模板运行目录暂时无法写入，请检查目录权限后继续原任务。',
        'dependency_disk_full': '模板运行目录空间不足，请释放空间后继续原任务。',
    }
    details = {'dependency': {'category': category, 'retryable': retryable}}
    if status is not None:
        details['http_status'] = status
    code = 'dependency_metadata_unavailable' if retryable else category
    return MediaFailure(code, messages.get(category, '模板所需文件准备失败，已有素材与工程已保留，请查看故障详情。'),
                        details=details)


def package_name(value, ecosystem):
    if not isinstance(value,str):raise ValueError('Invalid package name')
    if ecosystem == 'python':
        if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,200}', value):raise ValueError('Invalid package')
        return re.sub('[-_.]+', '-', value).lower()
    if not re.fullmatch(r'(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]{0,200}', value):raise ValueError('Invalid npm package')
    return value


def integrity(dist):
    for algorithm in ('sha512', 'sha256', 'sha1'):
        for value in str(dist.get('integrity', '')).split():
            if value.startswith(algorithm + '-'):
                raw = base64.b64decode(value.split('-', 1)[1], validate=True)
                if len(raw) != hashlib.new(algorithm).digest_size:raise ValueError('Invalid integrity')
                return algorithm, raw.hex()
    if re.fullmatch('[a-f0-9]{40}', str(dist.get('shasum', ''))):return 'sha1', dist['shasum']
    raise ValueError('npm dependency has no verifiable integrity')


class Registry:
    def __init__(self, data_dir, work, config, content_sha, stop, *, progress=None, client_factory=None):
        self.policy = freeze(work, config)
        self.stop, self.work = stop, Path(work)
        self.cache = Cache(data_dir, work, stop, progress=progress, client_factory=client_factory)
        self.owned = OwnedCache(self.policy, self.cache)
        self.namespace = hashlib.sha256(json.dumps([content_sha, 'cpython-3.12', sys.platform, platform.machine(), 1]).encode()).hexdigest()
        self.storage_namespace = hashlib.sha256((self.namespace + ':' + (self.policy['owned_cache_sha256'] or 'official')).encode()).hexdigest()
        self.root = self.cache.root / 'registries' / self.storage_namespace
        self.root.mkdir(parents=True, exist_ok=True)
        self.files, self.lock = {}, threading.RLock()
        self.last_failure=None

    def validate_metadata(self,url,value):
        if not isinstance(value,dict):raise ValueError('Invalid metadata')
        path=unquote(urlsplit(url).path)
        if url.startswith(PYTHON_INDEX):
            if not isinstance(value.get('files'),list) or package_name(value.get('name',''),'python')!=path.strip('/').split('/')[-1]:raise ValueError('Invalid Python package metadata')
        else:
            parts=path.strip('/').split('/');count=2 if path.startswith('/@') else 1
            package='/'.join(parts[:count]);version='/'.join(parts[count:])
            if value.get('name')!=package:raise ValueError('Invalid npm metadata identity')
            if version:
                if value.get('version')!=version or not isinstance(value.get('dist'),dict):raise ValueError('Invalid npm release')
            elif not isinstance(value.get('versions'),dict):raise ValueError('Invalid npm versions')
        return value

    def metadata(self, url, *, accept='application/json'):
        path = safe(self.root, hashlib.sha256(url.encode()).hexdigest() + '.json')
        with locked(path.with_suffix('.lock'), self.stop):
            if path.is_file():
                record = json.loads(path.read_bytes())
                raw = json.dumps(record['value'], separators=(',', ':'), ensure_ascii=False).encode()
                if record.get('url') != url or hashlib.sha256(raw).hexdigest() != record.get('sha256'):
                    raise MediaFailure('dependency_metadata_changed', '原依赖版本记录发生变化，已停止准备。')
                return self.validate_metadata(url,record['value'])
            value = self.owned.metadata(url, self.namespace)
            if value is not None:
                try:self.validate_metadata(url,value)
                except ValueError:value=None;self.cache.event(event='owned_metadata_invalid',reason='metadata_identity')
            if value is None:value = self.cache.metadata(url, accept=accept)
            self.validate_metadata(url,value)
            raw = json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode()
            save(path, {'url': url, 'catalog_namespace': self.namespace, 'sha256': hashlib.sha256(raw).hexdigest(), 'value': value})
            return value

    def register(self, record):
        key = hashlib.sha256(json.dumps(record, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        with self.lock:self.files[key] = record
        return key

    def python_index(self, package, base):
        package = package_name(package, 'python')
        doc = self.metadata(PYTHON_INDEX + package + '/', accept='application/vnd.pypi.simple.v1+json')
        links = []
        for item in doc.get('files', []):
            name, expected = item.get('filename', ''), item.get('hashes', {}).get('sha256')
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+!-]{0,239}', name) or not re.fullmatch('[a-f0-9]{64}', str(expected)):
                continue
            original = address(item['url'])
            if urlsplit(original).hostname != 'files.pythonhosted.org':continue
            size = item.get('size') if type(item.get('size')) is int and item['size'] > 0 else None
            record = {'ecosystem': 'python', 'package': package, 'filename': name, 'url': original,
                      'algorithm': 'sha256', 'digest': expected, 'size': size}
            key = self.register(record)
            attrs = ''
            if item.get('requires-python'):
                attrs += ' data-requires-python="' + html.escape(item['requires-python'], quote=True) + '"'
            if item.get('yanked') is True or isinstance(item.get('yanked'), str):
                attrs += ' data-yanked="' + html.escape(str(item.get('yanked') or ''), quote=True) + '"'
            meta = item.get('core-metadata', item.get('dist-info-metadata'))
            if isinstance(meta, dict) and re.fullmatch('[a-f0-9]{64}', str(meta.get('sha256', ''))):
                self.files[key + '.metadata'] = {**record, 'filename': name + '.metadata', 'url': original + '.metadata',
                                                'digest': meta['sha256'], 'size': None}
                attrs += ' data-core-metadata="sha256=' + meta['sha256'] + '"'
            links.append('<a href="' + base + '/python-files/' + key + '/' + quote(name) + '#sha256=' + expected + '"' + attrs + '>' + html.escape(name) + '</a>')
        return '<!doctype html><html><head><meta name="pypi:repository-version" content="1.0"></head><body>' + '\n'.join(links) + '</body></html>'

    def npm_metadata(self, package, version=None):
        package = package_name(package, 'npm')
        suffix = quote(package, safe='@')
        if version:
            if not re.fullmatch('[A-Za-z0-9.+_-]{1,120}', version):raise ValueError('Invalid npm version')
            suffix += '/' + quote(version, safe='')
        # The abbreviated install index is supported by the package endpoint;
        # the official fixed-version endpoint requires the full JSON document.
        accept = 'application/json' if version else 'application/vnd.npm.install-v1+json'
        return self.metadata(NPM_INDEX + suffix, accept=accept)

    def npm_record(self, package, version):
        doc = self.npm_metadata(package, version)
        if doc.get('name') != package or doc.get('version') != version:raise ValueError('npm version mismatch')
        dist = doc['dist'];algorithm, expected = integrity(dist)
        original = address(dist['tarball'])
        if urlsplit(original).hostname != 'registry.npmjs.org':raise ValueError('Unrecognized npm distribution origin')
        return {'ecosystem':'npm','package':package,'version':version,'filename':unquote(urlsplit(original).path.rsplit('/',1)[-1]),
                'url':original,'algorithm':algorithm,'digest':expected,'size':None}

    def npm_tarball(self, path):
        package, filename = path.split('/-/', 1)
        package = package_name(package, 'npm')
        prefix = package.rsplit('/',1)[-1] + '-'
        if not filename.startswith(prefix) or not filename.endswith('.tgz'):raise ValueError('Invalid npm archive')
        version = filename[len(prefix):-4]
        record = self.npm_record(package, version)
        if unquote(urlsplit(record['url']).path).lstrip('/') != path:raise ValueError('Archive identity mismatch')
        return self.obtain(record)

    def mirror_sources(self, record):
        # Resolve routing only when earlier sources fail; a warm/owned hit
        # must not contact backup indexes or wait for their network timeouts.
        ecosystem = record['ecosystem']
        for index, root in enumerate(ordered(self.policy, ecosystem)):
            if root in {PYTHON_INDEX, NPM_INDEX}:
                url = record['url']
                allowed = frozenset({'files.pythonhosted.org'}) if ecosystem=='python' else hosts(root)
            elif ecosystem == 'python':
                # Standard PyPI mirrors retain the canonical /packages/... path.
                # TUNA's /pypi/web/simple and its standalone /simple are both supported.
                prefix = root[:-len('simple/')]
                url = urljoin(prefix, urlsplit(record['url']).path.lstrip('/'))
                allowed = hosts(root,self.policy)
            else:
                # Fetch only this frozen version's routing hint. Its digest may
                # not replace the authority digest, even if the mirror disagrees.
                url = urljoin(root, urlsplit(record['url']).path.lstrip('/'))
                allowed = hosts(root,self.policy)
            if urlsplit(root).hostname not in {'pypi.org','registry.npmjs.org','pypi.tuna.tsinghua.edu.cn','mirrors.tuna.tsinghua.edu.cn','registry.npmmirror.com'}:
                try:url=self.routing_hint(root,record,allowed)
                except SourceCancelled:
                    raise MediaFailure('cancelled','准备已停止。') from None
                except (httpx.HTTPError,OSError,ValueError,SourceDownloadTimeout,SourceSlow,SourcePolicyError):
                    self.cache.event(event='source_metadata_failed',source=ecosystem+'-'+str(index+1),reason='routing_unavailable')
                    continue
            yield DownloadSource(ecosystem+'-'+str(index+1), '主依赖源' if index==0 else '备用依赖源', url, allowed)

    def routing_hint(self, root, record, allowed):
        from .component_sources import stream_download
        import time
        metadata_url=root+quote(record['package'],safe='@')+('/'+quote(record['version'],safe='') if record['ecosystem']=='npm' else '/')
        raw=bytearray()
        def on_response(response):response.raise_for_status()
        def on_chunk(chunk):
            if len(raw)+len(chunk)>MAX_METADATA:raise ValueError('Mirror metadata too large')
            raw.extend(chunk)
        with self.cache.client_factory() as client:
            stream_download(client,DownloadSource('mirror-hint','依赖下载地址',metadata_url,allowed),headers={'Accept':'application/json' if record['ecosystem']=='npm' else 'application/vnd.pypi.simple.v1+json'},
                            on_response=on_response,on_chunk=on_chunk,deadline=time.monotonic()+10,cancel_event=self.stop,slow_window_seconds=None,accept_encoding='gzip')
        if record['ecosystem']=='npm':
            value=json.loads(raw)
            if not isinstance(value,dict) or value.get('name')!=record['package'] or value.get('version')!=record['version'] or not isinstance(value.get('dist'),dict):raise ValueError('Mirror changed version')
            algorithm,expected=integrity(value['dist'])
            if algorithm==record['algorithm'] and expected!=record['digest']:raise ValueError('Mirror changed integrity')
            url=value['dist']['tarball']
        else:
            name=record['filename'].removesuffix('.metadata')
            try:
                value=json.loads(raw)
                if not isinstance(value,dict) or not isinstance(value.get('files'),list):raise ValueError('Invalid mirror index')
                links=[(item.get('filename'),item.get('url')) for item in value['files'] if isinstance(item,dict)]
            except (ValueError,KeyError):
                links=[]
                class Parser(HTMLParser):
                    def handle_starttag(self,tag,attrs):
                        href=dict(attrs).get('href')
                        if tag=='a' and href:links.append((unquote(urlsplit(href).path.rsplit('/',1)[-1]),href))
                Parser().feed(raw.decode('utf-8'))
            url=next((urljoin(metadata_url,url.split('#',1)[0]) for filename,url in links if filename==name and isinstance(url,str)),None)
            if not url:raise ValueError('Mirror does not contain frozen filename')
            if record['filename'].endswith('.metadata'):url+='.metadata'
        url=address(url)
        if urlsplit(url).hostname not in allowed:raise ValueError('Unapproved mirror download host')
        return url

    def obtain(self, record):
        cached=self.cache.cached(record['algorithm'],record['digest'],size=record.get('size'),filename=record['filename'])
        if cached:return cached
        sources = []
        own = self.owned.entry('artifacts', record['algorithm'] + ':' + record['digest'])
        if own:
            row, source = own
            # The signed/pinned cache index is a routing hint, never a new hash.
            if record.get('size') is None or row['size'] == record['size']:sources.append(source)
        from itertools import chain
        return self.cache.fetch(record['algorithm'], record['digest'], chain(sources,self.mirror_sources(record)), size=record.get('size'), filename=record['filename'],
                                limit=MAX_METADATA if record['filename'].endswith('.metadata') else 512*1024*1024)

    def npm_bootstrap(self, version):
        if version!=NPM_BOOTSTRAP_VERSION:raise ValueError('Unpinned npm bootstrap version')
        dist={'tarball':NPM_INDEX+f'npm/-/npm-{version}.tgz','integrity':NPM_BOOTSTRAP_INTEGRITY}
        algorithm,expected=integrity(dist)
        record={'ecosystem':'npm','package':'npm','version':version,'filename':f'npm-{version}.tgz',
                'url':dist['tarball'],'algorithm':algorithm,'digest':expected,'size':None}
        return self.obtain(record), dist


class CombinedStop:
    def __init__(self, parent):self.parent, self.local = parent, threading.Event()
    def is_set(self):return self.local.is_set() or self.parent.is_set()
    def wait(self, seconds):return self.local.wait(seconds) or self.is_set()


@contextmanager
def gateway(runtime, *, client_factory=None):
    stop = CombinedStop(runtime.stop)
    registry = Registry(runtime.data_dir, runtime.work, runtime.config, runtime.meta['content']['sha256'], stop,
                        progress=getattr(runtime,'progress',None), client_factory=client_factory)
    token = secrets.token_hex(32)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            prefix = '/' + token + '/'
            parsed = urlsplit(self.path)
            if not parsed.path.startswith(prefix):self.send_error(403);return
            path = unquote(parsed.path[len(prefix):])
            try:
                if path.startswith('python/simple/'):
                    package=path[len('python/simple/'):].strip('/')
                    raw=registry.python_index(package,base).encode();kind='text/html; charset=utf-8';file=None
                elif path.startswith('python-files/'):
                    key,name=path[len('python-files/'):].split('/',1)
                    if name.endswith('.metadata'):key+='.metadata'
                    record=registry.files.get(key)
                    if not record or record['filename']!=name:raise ValueError('Unknown artifact')
                    file=registry.obtain(record);raw=None;kind='application/octet-stream'
                elif path.startswith('npm/'):
                    tail=path[4:].rstrip('/')
                    if '/-/' in tail and tail.endswith('.tgz'):
                        file=registry.npm_tarball(tail);raw=None;kind='application/octet-stream'
                    else:
                        parts=tail.split('/');count=2 if tail.startswith('@') else 1
                        package='/'.join(parts[:count]);version='/'.join(parts[count:]) or None
                        raw=json.dumps(registry.npm_metadata(package,version),ensure_ascii=False).encode();file=None;kind='application/json'
                else:self.send_error(404);return
                self.send_response(200);self.send_header('Content-Type',kind)
                self.send_header('Content-Length',str(file.stat().st_size if file else len(raw)));self.end_headers()
                if file:
                    with file.open('rb') as stream:
                        for chunk in iter(lambda:stream.read(256*1024),b''):self.wfile.write(chunk)
                else:self.wfile.write(raw)
            except (BrokenPipeError,ConnectionResetError):pass
            except Exception as exc:
                registry.last_failure=request_failure(exc)
                reason='http_'+str(exc.response.status_code) if isinstance(exc,httpx.HTTPStatusError) else getattr(exc,'code',type(exc).__name__)
                registry.cache.event(event='request_failed', reason=reason)
                try:self.send_error(502,'Dependency source request failed; frozen identity retained')
                except (BrokenPipeError,ConnectionResetError):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.daemon_threads=True
    base=f'http://127.0.0.1:{server.server_port}/{token}'
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    context=runtime.helper.cwd/'tmp/superip-dependencies.json'
    shim=Path(__file__).with_name('dependency_node.cjs').resolve()
    client_cache=registry.cache.root/'clients'/registry.storage_namespace;client_cache.mkdir(parents=True,exist_ok=True)
    from .motiongit_helper import browser_cache
    value={'schema':1,'base':base,'node_shim':str(shim),'npm_cache':str(client_cache/'npm'), 'pip_cache':str(client_cache/'pip'),
           'playwright_cache':str(browser_cache(runtime.data_dir)),
           'runtime_cache_root':str((runtime.data_dir/'motion-runtime/dependencies').resolve())}
    if getattr(runtime.helper, 'browser_identity', None):
        value['managed_browser'] = runtime.helper.browser_identity
    if getattr(runtime,'render_worker_log',None):
        value['render_worker_log']=str(runtime.work.resolve())
    prior=runtime.env.get('NODE_OPTIONS');previous=getattr(runtime,'dependency_broker',None)
    try:
        save(context,value)
        runtime.dependency_broker=registry
        runtime.env['NODE_OPTIONS']=require_option(shim)
        yield registry
    finally:
        if prior is None:runtime.env.pop('NODE_OPTIONS',None)
        else:runtime.env['NODE_OPTIONS']=prior
        runtime.dependency_broker=previous
        stop.local.set();server.shutdown();server.server_close();thread.join(timeout=3)
        probe=Path(str(context)+'.node.jsonl')
        try:
            if probe.is_file() and probe.stat().st_size<128*1024:
                records=[json.loads(line) for line in probe.read_text(encoding='utf-8').splitlines()]
                events=[row.get('event') for row in records]
                registry.cache.event(event='npm_transport_observed',process_count=events.count('npm_transport_ready'),routed_requests=events.count('npm_request_routed'))
                for event in ('dependency_context_ready', 'managed_preload_loaded', 'browser_api_bound', 'managed_browser_path_resolved',
                              'managed_browser_install_probe', 'managed_browser_install_reused', 'managed_browser_install_native'):
                    if event in events:
                        registry.cache.event(event=event, count=events.count(event))
                for row in records:
                    if row.get('event') == 'managed_browser_failed' and row.get('reason') in {'launch_timeout','protocol_incompatible','browser_closed','launch_failed'}:
                        registry.cache.event(event='managed_browser_failed', reason=row['reason'])
                for source, event in [('managed', 'managed_browser_used'), ('sdk', 'sdk_browser_used')]:
                    versions = {row.get('version') for row in records if row.get('event') == event
                                and isinstance(row.get('version'), str) and re.fullmatch(r'\d+(?:\.\d+){1,3}', row['version'])}
                    for version in versions:
                        registry.cache.event(event='browser_runtime_used', source=source, browser_version=version,
                                             browser_uses=sum(row.get('event') == event and row.get('version') == version for row in records))
                probe.unlink()
        except (OSError,ValueError):pass
        context.unlink(missing_ok=True)
