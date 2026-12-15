"""A private FFmpeg argument adapter for native SDKs with clean environments.

Uses the Windows GUI launcher already in the verified Python bootstrap wheel.
It forwards actual binary pipes/exit status and never changes ffprobe output.
"""
from pathlib import Path
import hashlib,io,json,os,zipfile
from .media_runner import MediaFailure
from .feature_updates import _process_lock

SCRIPT=r'''import sys,subprocess,re,os,_winapi,msvcrt,json
from pathlib import Path
def inherited(which,mode):
    handle=_winapi.GetStdHandle(which)
    if handle in (None,0,-1):return open(os.devnull,mode)
    duplicate=_winapi.DuplicateHandle(_winapi.GetCurrentProcess(),handle,_winapi.GetCurrentProcess(),0,False,_winapi.DUPLICATE_SAME_ACCESS)
    return os.fdopen(msvcrt.open_osfhandle(duplicate,os.O_BINARY|(os.O_RDONLY if mode=='rb' else os.O_WRONLY)),mode,buffering=0)
def arguments(args):
    result=list(args);fields=[];codec=None
    for index,arg in enumerate(result[:-1]):
        if arg in ('-c','-codec','-c:v','-codec:v','-vcodec','-c:v:0'):codec=result[index+1]
    if codec=='copy' or '-filter_complex' in result or '-lavfi' in result:return result
    if piped_encoder(args):
        # The SDK starts several segment encoders. Bound both PNG decoding
        # and H.264 encoding even when it launches with a clean environment.
        if not any(x.startswith('-threads') for x in result):
            result[0:0]=['-threads:v','2']
            result[-1:-1]=['-threads:v','2']
        if '-filter_threads' not in result:result[0:0]=['-filter_threads','2']
    for key in ('color_primaries','color_trc'):
        if '-'+key in result:
            value=result[result.index('-'+key)+1]
            if re.fullmatch('[a-zA-Z0-9_-]+',value):fields.append(key+'='+value)
    if fields:
        setting='setparams='+':'.join(fields)
        if '-vf' in result:
            index=result.index('-vf')
            if not re.search(r'setparams=[^,]*(?:color_primaries|color_trc)',result[index+1]):result[index+1]+=','+setting
        else:result[-1:-1]=['-vf',setting]
    return result
def piped_encoder(args):
    return ('image2pipe' in args and 'libx264' in args and
            any(a=='-i' and b in ('pipe:0','pipe:','-') for a,b in zip(args,args[1:])))
def encoder_log():
    # The host's task-specific dependency context is available even to native
    # processes that reset NODE_OPTIONS. Keep actual encoder stderr in the job.
    context=Path(os.environ.get('TEMP',os.environ.get('TMPDIR','')))/'superip-dependencies.json'
    try:
        if context.is_file() and context.stat().st_size<16384:
            cfg=json.loads(context.read_bytes());folder=Path(cfg.get('render_worker_log',''))
            if folder.is_absolute() and folder.is_dir() and re.fullmatch('[a-fA-F0-9-]{36}',folder.name):
                return (folder/('encoder-'+str(os.getpid())+'.log')).open('xb')
    except (OSError,ValueError,TypeError):pass
    return None
with inherited(-10,'rb') as inp,inherited(-11,'wb') as out,inherited(-12,'wb') as err:
    log=encoder_log() if piped_encoder(sys.argv[1:]) else None
    try:
        command=[REAL_FFMPEG,*arguments(sys.argv[1:])]
        if log is None:code=subprocess.call(command,stdin=inp,stdout=out,stderr=err,creationflags=0x08000000)
        else:
            with log,subprocess.Popen(command,stdin=inp,stdout=out,stderr=subprocess.PIPE,creationflags=0x08000000) as child:
                for block in iter(lambda:child.stderr.read(8192),b''):
                    log.write(block)
                    try:err.write(block)
                    except OSError:pass
                code=child.wait()
    except OSError:
        err.write(b'Unable to start the configured media encoder.\n');code=1
    raise SystemExit(code)
'''

def ensure(runtime,bootstrap):
    if os.name!='nt':return None
    from .read_verification import file_digest
    python=runtime.python.with_name('pythonw.exe');original=runtime.native_root/'python/pythonw.exe'
    if not python.is_file() or file_digest(python)!=file_digest(original):raise MediaFailure('motion_toolchain_changed','剪辑组件需要重新准备。')
    wheels=list((Path(bootstrap)/'Lib/ensurepip/_bundled').glob('pip-*.whl'))
    if len(wheels)!=1:raise MediaFailure('motion_toolchain_changed','剪辑组件的启动文件不完整。')
    with zipfile.ZipFile(wheels[0]) as wheel:
        launcher=wheel.read('pip/_vendor/distlib/w64.exe')
    notice=Path(__file__).with_name('motiongit_media_proxy_LICENSE.txt').read_bytes()
    script='REAL_FFMPEG='+repr(str(Path(runtime.config['ffmpeg']).resolve()))+'\n'+SCRIPT
    archive=io.BytesIO()
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_STORED) as package:
        package.writestr(zipfile.ZipInfo('__main__.py',(2026,1,1,0,0,0)),script.encode('utf-8'))
    command=str(python.resolve());command='"'+command+'"' if ' ' in command else command
    raw=launcher+b'#!'+command.encode('utf-8')+b'\n'+archive.getvalue();sha=hashlib.sha256(raw).hexdigest()
    root=runtime.data_dir/'motion-runtime/tools';target=root/('media-'+sha[:20]);target.mkdir(parents=True,exist_ok=True)
    executable=target/'ffmpeg.exe'
    with _process_lock(target/'prepare.lock'):
        if executable.exists():
            if executable.is_symlink() or file_digest(executable)!=sha:raise MediaFailure('motion_toolchain_changed','剪辑编码组件的文件已变化，请重新准备。')
        else:executable.write_bytes(raw)
        (target/'DISTLIB-LICENSE.txt').write_bytes(notice)
        (target/'manifest.json').write_text(json.dumps({'schema':1,'sha256':sha,'real_ffmpeg':str(Path(runtime.config['ffmpeg']).resolve()),'binary_pipes':True,'probe_unmodified':True}),encoding='utf-8')
    runtime.env['PATH']=os.pathsep.join([str(target),runtime.env['PATH']])
    return executable
