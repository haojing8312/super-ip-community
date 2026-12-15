"""Stream preview media immediately; executable template downloads stay unchanged."""
from contextlib import ExitStack
import hashlib
from pathlib import Path
import re
import threading
import uuid

import anyio
import httpx
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, Response, StreamingResponse

from .edit_template_library import library, _asset, MAX_PACKAGE
from .media_runner import MediaFailure
from .read_verification import file_digest, read_verification

_writers=set()
_lock=threading.Lock()


def byte_range(header, size):
    if header is None:return 0,size-1
    match=re.fullmatch(r'bytes=(\d*)-(\d*)',header) if len(header)<=100 else None
    if not match or not any(match.groups()):raise ValueError('invalid_range')
    left,right=match.groups()
    if not left:
        length=int(right)
        if length<1:raise ValueError('invalid_range')
        return max(0,size-length),size-1
    start=int(left);end=min(int(right),size-1) if right else size-1
    if start>=size or end<start:raise ValueError('invalid_range')
    return start,end


class PreviewResponse(StreamingResponse):
    def __init__(self, owner, **kwargs):
        self.owner=owner
        super().__init__(owner.chunks(), **kwargs)

    async def __call__(self, scope, receive, send):
        try:await super().__call__(scope,receive,send)
        finally:
            # Close even if ASGI send fails while the iterator is suspended.
            with anyio.CancelScope(shield=True):await run_in_threadpool(self.owner.close)


class PreviewStream:
    def __init__(self, response, stack, path, spec, start, end):
        self.response,self.stack,self.path,self.spec=response,stack,path,spec
        self.expected=end-start+1;self.count=0;self.hasher=hashlib.sha256();self.closed=False;self.temp=None;self.file=None;self.writer=False
        self.key=(str(path),spec['sha256'])
        if start==0 and end==spec['size']-1:
            with _lock:
                if self.key not in _writers:_writers.add(self.key);self.writer=True
            if self.writer:
                try:
                    path.parent.mkdir(parents=True,exist_ok=True)
                    self.temp=path.with_name('.preview-'+uuid.uuid4().hex+'.part');self.file=self.temp.open('xb')
                except Exception:
                    self.close();raise

    def chunks(self):
        try:
            for chunk in self.response.iter_raw(64*1024):
                self.count+=len(chunk)
                if self.count>self.expected:raise MediaFailure('edit_preview_changed','预览文件发生变化，请到模板库检查更新。')
                if self.file:self.file.write(chunk);self.hasher.update(chunk)
                yield chunk
            if self.count!=self.expected:raise MediaFailure('edit_preview_incomplete','预览加载中断，请重试。')
            if self.file:
                self.file.close();self.file=None
                if self.hasher.hexdigest()!=self.spec['sha256']:raise MediaFailure('edit_preview_changed','预览文件校验未通过，请到模板库检查更新。')
                self.temp.replace(self.path);self.temp=None
        finally:self.close()

    def close(self):
        if self.closed:return
        self.closed=True
        try:
            if self.file:self.file.close();self.file=None
            if self.temp:self.temp.unlink(missing_ok=True);self.temp=None
        finally:
            self.stack.close()
            if self.writer:
                with _lock:_writers.discard(self.key)


def preview_response(app,user,identifier,revision,request):
    service=library(app.state.settings.data_dir);item=service.resolve(identifier,revision);spec=item['video'];_asset(spec,MAX_PACKAGE)
    return response_for_spec(app,user,spec,service.root/'samples'/spec['sha256'],request)


def builtin_preview_response(app,user,identifier,revision,request):
    from .editing_methods import resolve_effect,_sample_spec
    from .preview_assets import preview_url
    with read_verification():
        item=resolve_effect(identifier,revision,app.state.settings.data_dir)
        original=_sample_spec(identifier,item['revision'])['video']
    spec={'url':preview_url(original),'sha256':original['sha256'],'size':original['bytes']}
    return response_for_spec(app,user,spec,Path(app.state.settings.data_dir)/'previews'/(spec['sha256']+'.mp4'),request)


def response_for_spec(app,user,spec,path,request):
    _asset(spec,MAX_PACKAGE);size=spec['size']
    headers={'Cache-Control':'private, max-age=3600','Accept-Ranges':'bytes','ETag':'"'+spec['sha256']+'"'}
    try:start,end=byte_range(request.headers.get('range'),size)
    except ValueError:return Response(status_code=416,headers={**headers,'Content-Range':f'bytes */{size}'})
    if request.method=='HEAD':return Response(headers={**headers,'Content-Length':str(size),'X-Preview-Cache':'metadata'},media_type='video/mp4')
    try:
        with read_verification():
            cached=path.is_file() and not path.is_symlink() and path.stat().st_size==size and file_digest(path)==spec['sha256']
    except OSError:cached=False
    if cached:return FileResponse(path,media_type='video/mp4',headers={**headers,'X-Preview-Cache':'hit'})
    upstream_headers={'Accept-Encoding':'identity'}
    partial=request.headers.get('range') is not None
    if partial:upstream_headers['Range']=f'bytes={start}-{end}'
    stack=ExitStack()
    try:
        from urllib.parse import urlsplit
        url=urlsplit(spec['url']);private='/api/v1/editing-templates/assets/'
        if url.path.startswith(private):
            if url.path!=private+spec['sha256'] or url.query:raise MediaFailure('edit_template_invalid','模板预览地址无效，请重新同步。')
            response=stack.enter_context(app.state.cloud_media._request_stream(str(user),'GET',url.path,byte_range_headers=upstream_headers,range_request=True,timeout=20))
        else:response=stack.enter_context(httpx.stream('GET',spec['url'],headers=upstream_headers,follow_redirects=False,trust_env=False,timeout=20))
        response.raise_for_status()
        if response.headers.get('content-encoding','identity') not in ('','identity'):raise ValueError('encoded_preview')
        if response.status_code==206:
            if response.headers.get('content-range')!=f'bytes {start}-{end}/{size}':raise ValueError('invalid_content_range')
        elif response.status_code!=200 or start!=0 or end!=size-1:raise ValueError('range_unsupported')
        length=response.headers.get('content-length')
        if length is not None and int(length)!=end-start+1:raise ValueError('invalid_content_length')
        headers.update({'Content-Length':str(end-start+1),'X-Preview-Cache':'stream'})
        if partial:headers['Content-Range']=f'bytes {start}-{end}/{size}'
        owner=PreviewStream(response,stack,path,spec,start,end)
        return PreviewResponse(owner,status_code=206 if partial else 200,headers=headers,media_type='video/mp4')
    except Exception as exc:
        stack.close()
        from .cloud_media import CloudMediaError
        if isinstance(exc,(MediaFailure,CloudMediaError)):raise
        raise MediaFailure('edit_preview_download_failed','预览暂时无法加载，请稍后重试。') from None
