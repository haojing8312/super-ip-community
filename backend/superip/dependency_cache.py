"""Shared immutable public dependency bytes and digest-pinned self-hosted exports."""
from __future__ import annotations
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import threading
import time
import uuid
from urllib.parse import urljoin, urlsplit

import httpx

from .component_sources import DownloadSource, SourceCancelled, SourceDownloadTimeout, SourcePolicyError, SourceSlow, stream_download
from .dependency_source_policy import address, hosts
from .feature_updates import _process_lock
from .feature_trust import FeatureError
from .media_runner import MediaFailure
from .motiongit_session import save

MAX_FILE = 512 * 1024 * 1024
MAX_METADATA = 16 * 1024 * 1024
# Package indexes can be several MiB. Give progressing reads a separate total
# budget while retaining the socket timeout, rolling stall bound and size cap.
METADATA_TOTAL_SECONDS = 600
METADATA_SLOW_WINDOW_SECONDS = 30
METADATA_MIN_SPEED_BYTES = 1024


def diagnostic_projection(value):
    events=[]
    for row in value.get('events',[])[-200:] if isinstance(value,dict) and isinstance(value.get('events'),list) else []:
        if not isinstance(row,dict):continue
        item={}
        for key in ('event','source','reason','algorithm'):
            if isinstance(row.get(key),str) and re.fullmatch('[A-Za-z0-9_-]{1,80}',row[key]):item[key]=row[key]
        if isinstance(row.get('host'),str) and re.fullmatch('[a-zA-Z0-9.-]{1,253}',row['host']):item['host']=row['host']
        if isinstance(row.get('authority_path'),str) and re.fullmatch(r'/[A-Za-z0-9@_./%+-]{0,499}',row['authority_path']):item['authority_path']=row['authority_path']
        if isinstance(row.get('browser_version'),str) and re.fullmatch(r'\d+(?:\.\d+){1,3}',row['browser_version']):item['browser_version']=row['browser_version']
        if isinstance(row.get('filename'),str) and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.+!-]{0,239}',row['filename']):item['filename']=row['filename']
        if isinstance(row.get('digest'),str) and re.fullmatch('[a-f0-9]{40}|[a-f0-9]{64}|[a-f0-9]{128}',row['digest']):item['digest']=row['digest']
        for key in ('bytes','attempt','duration_ms','process_count','routed_requests','browser_uses','count'):
            if type(row.get(key)) is int and 0<=row[key]<=MAX_FILE:item[key]=row[key]
        if type(row.get('at')) in (int,float) and 0<row['at']<100000000000:item['at']=row['at']
        events.append(item)
    return {'schema':1,'events':events}


def digest(path, algorithm='sha256'):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, algorithm).hexdigest()


def safe(root, relative):
    from .edit_task_support import safe_path
    target = Path(root) / relative
    if not safe_path(root, target):
        raise MediaFailure('dependency_cache_invalid', '依赖缓存路径校验未通过。')
    return target


@contextmanager
def locked(path, stop, seconds=600):
    deadline = time.monotonic() + seconds
    while True:
        if stop.is_set():
            raise MediaFailure('cancelled', '准备已停止，已校验的依赖会保留。')
        guard = _process_lock(path)
        try:
            guard.__enter__()
            break
        except FeatureError:
            if time.monotonic() >= deadline:
                raise MediaFailure('dependency_cache_busy', '其他任务仍在下载相同依赖，请稍后继续。') from None
            stop.wait(.1)
    try:
        yield
    finally:
        guard.__exit__(None, None, None)


class Cache:
    def __init__(self, data_dir, work, stop, *, progress=None, client_factory=None):
        self.root = Path(data_dir) / 'dependency-cache-v1'
        self.root.mkdir(parents=True, exist_ok=True)
        self.work, self.stop, self.progress = Path(work), stop, progress
        self.client_factory = client_factory or (lambda: httpx.Client(timeout=httpx.Timeout(30, connect=10), trust_env=False, follow_redirects=False))
        self.events, self.event_lock = [], threading.Lock()
        self.progress_lock, self.progress_at = threading.Lock(), 0.0
        previous=self.work/'dependency-downloads.json'
        try:
            if not previous.is_symlink() and previous.stat().st_size<=512*1024:
                self.events=diagnostic_projection(json.loads(previous.read_bytes()))['events']
        except (OSError,ValueError):pass

    def event(self, **value):
        # Addresses and credentials never enter this technical event projection.
        with self.event_lock:
            self.events.append({'at': time.time(), **value})
            self.events = self.events[-200:]
            try:save(self.work / 'dependency-downloads.json', diagnostic_projection({'events':self.events}))
            except OSError:pass

    def path(self, algorithm, expected):
        lengths = {'sha256': 64, 'sha512': 128, 'sha1': 40}
        if algorithm not in lengths or not re.fullmatch('[a-f0-9]{' + str(lengths[algorithm]) + '}', expected):
            raise ValueError('Invalid dependency digest')
        key=expected if len(expected)<=64 else hashlib.sha256((algorithm+':'+expected).encode()).hexdigest()
        target = safe(self.root, f'objects/{algorithm}/{key}')
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def cached(self, algorithm, expected, *, size=None, filename=''):
        path=self.path(algorithm,expected)
        try:
            if path.is_file() and (size is None or path.stat().st_size==size) and digest(path,algorithm)==expected:
                self.event(event='cache_hit',filename=filename,algorithm=algorithm,digest=expected,bytes=path.stat().st_size)
                return path
        except OSError:pass
        return None

    def fetch(self, algorithm, expected, sources, *, size=None, filename='', limit=MAX_FILE):
        target = self.path(algorithm, expected)
        with locked(target.with_suffix('.lock'), self.stop):
            if target.is_file():
                if (size is None or target.stat().st_size == size) and digest(target, algorithm) == expected:
                    self.event(event='cache_hit', filename=filename, algorithm=algorithm, digest=expected, bytes=target.stat().st_size)
                    return target
                target.rename(target.with_name(target.name + '.invalid-' + uuid.uuid4().hex))
            failures = []
            for index, source in enumerate(sources):
                if self.stop.is_set():
                    raise MediaFailure('cancelled', '准备已停止，已校验的依赖会保留。')
                partial = target.with_name(target.name + '.partial-' + uuid.uuid4().hex)
                total, received = 0, hashlib.new(algorithm)
                started = time.monotonic()
                try:
                    with self.client_factory() as client, partial.open('xb') as output:
                        def on_response(response):
                            response.raise_for_status()
                            if response.status_code != 200:
                                raise ValueError('Unexpected dependency response')
                            length = response.headers.get('Content-Length')
                            if length and (not length.isdigit() or int(length) > limit or size is not None and int(length) != size):
                                raise ValueError('Dependency size mismatch')
                        def on_chunk(chunk):
                            nonlocal total
                            total += len(chunk)
                            if total > limit or size is not None and total > size:
                                raise ValueError('Dependency too large')
                            output.write(chunk); received.update(chunk)
                            if self.progress and filename and filename!='manifest.json' and not filename.endswith('.metadata'):
                                with self.progress_lock:
                                    now=time.monotonic()
                                    if now-self.progress_at>=.5 or size is not None and total>=size:
                                        self.progress(f'正在下载模板依赖（{total / 1048576:.1f}' + (f'/{size / 1048576:.1f}' if size else '') + ' MB）', 18)
                                        self.progress_at=now
                        stream_download(client, source, on_response=on_response, on_chunk=on_chunk,
                                        deadline=started + 600, cancel_event=self.stop,
                                        slow_window_seconds=30)
                    if size is not None and total != size or received.hexdigest() != expected:
                        raise ValueError('Dependency integrity mismatch')
                    if self.stop.is_set():
                        raise SourceCancelled()
                    from .atomic_json import replace_with_retry
                    replace_with_retry(partial, target)
                    save(target.with_suffix('.json'), {'algorithm': algorithm, 'digest': expected, 'sha256': digest(target),
                                                       'size': total, 'filename': filename})
                    self.event(event='download_verified', source=source.source_id, filename=filename, algorithm=algorithm,
                               digest=expected, bytes=total, attempt=index+1, host=urlsplit(source.url).hostname,duration_ms=round((time.monotonic()-started)*1000))
                    return target
                except (SourceCancelled, MediaFailure):
                    raise MediaFailure('cancelled', '准备已停止，已校验的依赖会保留。') from None
                except OSError as exc:
                    category='dependency_disk_full' if getattr(exc,'errno',None)==28 or getattr(exc,'winerror',None)==112 else 'dependency_permission_failed'
                    self.event(event='cache_write_failed',filename=filename,reason=category)
                    raise MediaFailure('motion_'+category,'依赖缓存暂时无法写入，请检查工作目录权限和可用空间后继续。',
                                       details={'dependency':{'category':category,'retryable':False}}) from exc
                except (httpx.HTTPError, SourceDownloadTimeout, SourceSlow, SourcePolicyError, ValueError) as exc:
                    reason = ('http_'+str(exc.response.status_code) if isinstance(exc,httpx.HTTPStatusError) else
                              'integrity_mismatch' if isinstance(exc,ValueError) and 'integrity' in str(exc).lower() else
                              'size_mismatch' if isinstance(exc,ValueError) and 'size' in str(exc).lower() else type(exc).__name__)
                    failures.append(reason)
                    self.event(event='source_failed', source=source.source_id, filename=filename, algorithm=algorithm,
                               digest=expected, bytes=total, attempt=index+1, host=urlsplit(source.url).hostname,reason=reason)
            raise MediaFailure('dependency_sources_exhausted', '模板依赖的下载源暂时都未通过检查，已保留原版本和下载记录，可稍后继续。',
                               details={'dependency': {'category': 'dependency_download_failed', 'retryable': True}, 'attempts': len(failures)})

    def metadata(self, url, *, accept='application/json'):
        for attempt in range(2):
            try:return self._metadata_once(url,accept=accept)
            except (httpx.HTTPError,SourceDownloadTimeout,SourceSlow) as exc:
                if (attempt or isinstance(exc,httpx.HTTPStatusError) and exc.response.status_code not in {429,500,502,503,504}
                        or 'CERTIFICATE_VERIFY_FAILED' in str(exc)):
                    raise
                self.event(event='metadata_retry',host=urlsplit(url).hostname,attempt=attempt+1,reason=type(exc).__name__)
                if self.stop.wait(.5):raise MediaFailure('cancelled','准备已停止。') from None

    def _metadata_once(self, url, *, accept='application/json'):
        # Only fixed authority origins may establish package identities.
        parsed = urlsplit(address(url))
        if parsed.hostname not in {'pypi.org', 'registry.npmjs.org'}:
            raise ValueError('Untrusted metadata authority')
        self.event(event='metadata_request',host=parsed.hostname,authority_path=parsed.path)
        raw=bytearray()
        with self.client_factory() as client:
            def on_response(response):
                response.raise_for_status()
                if response.status_code!=200:raise ValueError('Invalid metadata response')
            def on_chunk(chunk):
                if len(raw)+len(chunk)>MAX_METADATA:raise ValueError('Metadata too large')
                raw.extend(chunk)
                if self.progress:
                    with self.progress_lock:
                        now=time.monotonic()
                        if now-self.progress_at>=.5:
                            self.progress(f'正在准备剪辑工具（已读取 {len(raw) / 1048576:.1f} MB）',18)
                            self.progress_at=now
            stream_download(client,DownloadSource('authority','版本校验记录',url,frozenset({parsed.hostname})),
                            headers={'Accept':accept},on_response=on_response,on_chunk=on_chunk,
                            deadline=time.monotonic()+METADATA_TOTAL_SECONDS,cancel_event=self.stop,
                            slow_window_seconds=METADATA_SLOW_WINDOW_SECONDS,min_speed_bytes=METADATA_MIN_SPEED_BYTES,
                            accept_encoding='gzip')
        value = json.loads(raw)
        if not isinstance(value, dict):raise ValueError('Metadata object required')
        return value


class OwnedCache:
    def __init__(self, policy, cache):
        self.url, self.expected = policy['owned_cache_manifest'], policy['owned_cache_sha256']
        self.cache, self.value, self.loaded = cache, None, False
        self.lock=threading.RLock()

    def load(self):
        with self.lock:return self._load()

    def _load(self):
        if not self.url or self.loaded:return self.value
        self.loaded = True
        try:
            source = DownloadSource('owned-manifest', '自有依赖缓存', self.url, hosts(self.url))
            path = self.cache.fetch('sha256', self.expected, [source], filename='manifest.json', limit=MAX_METADATA)
            value = json.loads(path.read_bytes())
            if not isinstance(value,dict) or value.get('profile') != 'superip-dependency-cache/1' or not isinstance(value.get('artifacts'), dict) or not isinstance(value.get('metadata'), dict):
                raise ValueError('Invalid owned manifest')
            self.value = value
        except MediaFailure as exc:
            if exc.code == 'cancelled' or exc.details.get('dependency',{}).get('retryable') is False:raise
            self.cache.event(event='owned_manifest_unavailable', reason=exc.code)
        except (ValueError, OSError):
            self.cache.event(event='owned_manifest_invalid', reason='manifest_invalid')
        return self.value

    def entry(self, table, key):
        value = self.load()
        if not value or not isinstance(value.get(table, {}).get(key), dict):return None
        row = value[table][key]
        if not re.fullmatch('[a-f0-9]{64}', str(row.get('sha256', ''))) or type(row.get('size')) is not int or not 0 < row['size'] <= MAX_FILE:
            return None
        try:
            if 'url' in row:url = address(row['url'])
            else:
                relative = row.get('path', '')
                if not isinstance(relative, str) or not relative or PurePosixPath(relative).is_absolute() or '..' in PurePosixPath(relative).parts or '\\' in relative:
                    return None
                url = address(urljoin(self.url, relative))
        except ValueError:return None
        return row, DownloadSource('owned-cache', '自有依赖缓存', url, hosts(url))

    def metadata(self, url, namespace):
        entry = self.entry('metadata', namespace + ':' + url)
        if not entry:return None
        row, source = entry
        try:
            path = self.cache.fetch('sha256', row['sha256'], [source], size=row['size'], limit=MAX_METADATA)
            return json.loads(path.read_bytes())
        except MediaFailure as exc:
            if exc.code == 'cancelled' or exc.details.get('dependency',{}).get('retryable') is False:raise
            return None
        except (ValueError,OSError):
            self.cache.event(event='owned_metadata_invalid',reason='metadata_format')
            return None


def export_cache(data_dir, destination, *, url_map=None):
    """Prepare files for the existing file service/CDN; never upload or publish."""
    root = Path(data_dir) / 'dependency-cache-v1'
    if not root.is_dir() or not any((root/'objects').glob('*/*.json')):
        raise ValueError('本机还没有可导出的已校验依赖。')
    if url_map is not None and (not isinstance(url_map,dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in url_map.items())):
        raise ValueError('公开URL映射须为文件相对路径到HTTPS地址的JSON对象。')
    out = Path(destination).resolve()
    if out.is_relative_to(root.resolve()):raise ValueError('缓存导出目录不能位于正在使用的缓存内。')
    if out.exists():raise ValueError('请选择尚不存在的缓存导出目录。')
    out.mkdir(parents=True)
    manifest = {'profile': 'superip-dependency-cache/1', 'artifacts': {}, 'metadata': {}}
    mapping = url_map or {}
    def copy(path, filename=''):
        sha = digest(path);relative = 'objects/' + sha
        target = out / relative;target.parent.mkdir(exist_ok=True)
        if not target.exists():shutil.copyfile(path, target)
        if digest(target)!=sha:raise ValueError('Cache changed during export')
        row = {'path': relative, 'sha256': sha, 'size': path.stat().st_size}
        if filename:row['filename'] = filename
        if relative in mapping:row = {**row, 'url': address(mapping[relative])}
        return row
    for record in (root/'objects').glob('*/*.json'):
        if record.is_symlink():raise ValueError('Invalid cache record')
        item = json.loads(record.read_bytes());path = safe(root, str(record.with_suffix('').relative_to(root)))
        if not item.get('filename') or item['filename']=='manifest.json':continue
        algorithm, expected = item['algorithm'], item['digest']
        if algorithm not in {'sha256','sha512','sha1'} or not path.is_file() or digest(path, algorithm) != expected:
            continue
        manifest['artifacts'][algorithm + ':' + expected] = copy(path, item.get('filename',''))
    for record in (root/'registries').glob('*/*.json'):
        safe(root,record.relative_to(root))
        item = json.loads(record.read_bytes());raw = json.dumps(item['value'], separators=(',',':'), ensure_ascii=False).encode()
        if hashlib.sha256(raw).hexdigest() != item.get('sha256'):raise ValueError('Metadata changed')
        parsed = urlsplit(item['url'])
        if parsed.hostname not in {'pypi.org','registry.npmjs.org'}:raise ValueError('Invalid metadata authority')
        sha=hashlib.sha256(raw).hexdigest();relative='objects/'+sha;target=out/relative;target.parent.mkdir(exist_ok=True);target.write_bytes(raw)
        row={'path':relative,'sha256':sha,'size':len(raw)}
        if relative in mapping:row['url']=address(mapping[relative])
        # Namespace records may contain different historical catalogs; keep one
        # only when identical. Do not silently merge conflicting resolutions.
        namespace=item.get('catalog_namespace',record.parent.name)
        if not re.fullmatch('[a-f0-9]{64}',namespace):raise ValueError('Invalid catalog namespace')
        key=namespace+':'+item['url']
        old=manifest['metadata'].get(key)
        if old and old['sha256']!=sha:raise ValueError('Conflicting frozen metadata; export a selected namespace separately')
        manifest['metadata'][key]=row
    save(out/'manifest.json',manifest)
    receipt={'manifest':str(out/'manifest.json'),'sha256':digest(out/'manifest.json'),
             'artifact_count':len(manifest['artifacts']),'metadata_count':len(manifest['metadata']),'uploaded':False}
    save(out/'receipt.json',receipt)
    return receipt
