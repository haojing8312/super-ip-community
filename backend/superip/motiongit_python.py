"""One source-pinned Python minor required by the declared kinetic bootstrap.

Prepared only on demand, outside template content and outside the global Python.
The existing 3.12 renderer and frozen jobs retain their runtime.
"""
from pathlib import Path, PurePosixPath
import hashlib,json,os,shutil,tarfile,uuid
import httpx
from .media_runner import MediaFailure
from .motiongit_helper import write

URL='https://github.com/astral-sh/python-build-standalone/releases/download/20251007/cpython-3.13.8%2B20251007-x86_64-pc-windows-msvc-install_only_stripped.tar.gz'
ASSET_URL='https://api.github.com/repos/astral-sh/python-build-standalone/releases/assets/301596738?download=1'
SHA='470ca31c7debaacbb00904f697cf813cc4c033692c4b6119e385aaea69348466'
SIZE=21617476


def download(runtime,root,archive):
    """Small resumable ranges avoid restarting this public 22MB runtime on a slow link."""
    from concurrent.futures import ThreadPoolExecutor
    parts=root/(SHA+'.parts');parts.mkdir(exist_ok=True);chunk=1048576
    with httpx.Client(timeout=30,follow_redirects=True,limits=httpx.Limits(max_connections=2,max_keepalive_connections=2)) as client:
        first=client.get(ASSET_URL,headers={'Accept':'application/octet-stream','Range':'bytes=0-0'})
        first.raise_for_status()
        if first.status_code!=206 or first.headers.get('Content-Range')!=f'bytes 0-0/{SIZE}':
            raise MediaFailure('motion_runtime_download','运行组件下载服务暂时不可用，请稍后继续。')
        direct=str(first.url)
        def fetch(start):
            end=min(SIZE-1,start+chunk-1);path=parts/str(start)
            if path.is_file() and path.stat().st_size==end-start+1:return path
            for attempt in range(3):
                if runtime.stop.is_set():raise MediaFailure('cancelled','剪辑已取消，已有内容已保留。')
                try:
                    response=client.get(direct,headers={'Range':f'bytes={start}-{end}'})
                    response.raise_for_status()
                    if response.status_code!=206 or response.headers.get('Content-Range')!=f'bytes {start}-{end}/{SIZE}' or len(response.content)!=end-start+1:raise ValueError('range mismatch')
                    path.write_bytes(response.content)
                    return path
                except (httpx.HTTPError,ValueError):
                    if attempt==2:raise MediaFailure('motion_runtime_download','运行组件下载中断，已保留下载进度，请稍后继续。') from None
        partial=root/(SHA+'-'+uuid.uuid4().hex[:10]+'.partial');digest=hashlib.sha256();count=0
        with ThreadPoolExecutor(max_workers=2) as pool,partial.open('xb') as output:
            for path in pool.map(fetch,range(0,SIZE,chunk)):
                block=path.read_bytes();count+=len(block);output.write(block);digest.update(block)
                if getattr(runtime,'progress',None):runtime.progress(f'正在准备模板运行组件（已下载 {count//1048576} MB）',18)
        if count!=SIZE or digest.hexdigest()!=SHA:
            if not parts.resolve().is_relative_to(root.resolve()):raise MediaFailure('motion_runtime_changed','运行组件缓存路径不一致。')
            parts.rename(root/(SHA+'.invalid-'+uuid.uuid4().hex[:8]))
            raise MediaFailure('motion_runtime_changed','运行组件下载未通过校验，请重试。')
        partial.replace(archive)


def ensure(runtime):
    if os.name!='nt':raise MediaFailure('motion_python_required','此模板需要 Python 3.13 运行组件。')
    root=runtime.data_dir/'motion-runtime/tools';root.mkdir(parents=True,exist_ok=True)
    target=root/'python-3.13.8';marker=target/'host-runtime.json'
    from .motiongit_toolchain import toolchain_lock
    def checkpoint():
        if runtime.stop.is_set():raise MediaFailure('cancelled','剪辑已取消，已有内容已保留。')
    with toolchain_lock(root/'python313.lock',runtime.stop):
        if marker.is_file():
            record=json.loads(marker.read_text(encoding='utf-8'))
            if record.get('archive_sha256')!=SHA or not (target/'python.exe').is_file():
                raise MediaFailure('motion_runtime_changed','模板运行组件需要重新准备，原任务已保留。')
        else:
            archive=root/(SHA+'.tar.gz')
            if not archive.is_file() or archive.stat().st_size!=SIZE or hashlib.sha256(archive.read_bytes()).hexdigest()!=SHA:
                download(runtime,root,archive)
            stage=root/('python313-'+uuid.uuid4().hex[:10]);stage.mkdir()
            with tarfile.open(archive,'r:gz') as bundle:
                members=bundle.getmembers()
                for member in members:
                    path=PurePosixPath(member.name)
                    if not path.parts or path.parts[0]!='python' or path.is_absolute() or '..' in path.parts or ':' in member.name or '\\' in member.name or not (member.isfile() or member.isdir()):
                        raise MediaFailure('motion_runtime_changed','运行组件文件结构不一致。')
                bundle.extractall(stage,filter='data')
            python=stage/'python'
            if not (python/'python.exe').is_file():raise MediaFailure('motion_runtime_changed','运行组件文件不完整。')
            shutil.copyfile(python/'python.exe',python/'python3.13.exe')
            write(python/'host-runtime.json',{'version':'3.13.8','archive_sha256':SHA})
            if not python.resolve().is_relative_to(root.resolve()) or target.parent.resolve()!=root.resolve():raise MediaFailure('motion_runtime_changed','运行组件缓存路径不一致。')
            python.rename(target)
        from .motiongit_output_commit import install_startup
        install_startup(target, checkpoint=checkpoint)
    runtime.env['PATH']=str(target)+os.pathsep+runtime.env['PATH']
    return target
