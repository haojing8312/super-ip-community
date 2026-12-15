"""Prepare private, reusable installers for locked template dependencies only."""
import hashlib,json,os,shutil,uuid
from pathlib import Path
from types import SimpleNamespace
from .media_runner import MediaFailure,run_command
from .feature_updates import _process_lock


def bootstrap_source(cache, *, legacy=False):
    """Render managed startup code and recognize the exact previous revision."""
    node_options = (
        '  os.environ["NODE_OPTIONS"]="--require "+json.dumps(cfg["node_shim"])\n'
        if legacy else
        r"""  os.environ["NODE_OPTIONS"]='--require "'+cfg["node_shim"].replace("\\","\\\\").replace('"','\\"')+'"'""" + '\n'
    )
    return ('import os,sys\nfrom pathlib import Path\n'
                'p=Path(sys.prefix).resolve()\n'
                'owned=p.name==".venv" and p.parent.parent.name=="dependencies"\n'
                'os.environ["PIP_CACHE_DIR"]=str(p.parent.parent.parent/"pip-downloads"/p.parent.name) if owned else '+repr(str(cache/'pip'))+'\n'
                'if owned:\n'
                ' w=p.parent.parent.parent/"verified-wheels"/p.parent.name.split("-")[0]\n'
                ' if w.is_dir(): os.environ["PIP_FIND_LINKS"]=w.as_uri()\n'
                'os.environ.setdefault("npm_config_cache",'+repr(str(cache/'npm'))+')\n'
                'os.environ["PIP_CONFIG_FILE"]=os.devnull\n'
                'os.environ.setdefault("PIP_INDEX_URL","https://pypi.org/simple")\n'
                'os.environ.setdefault("PIP_DISABLE_PIP_VERSION_CHECK","1")\n'
                'os.environ.setdefault("PIP_NO_INPUT","1")\n'
                'import json,re\n'
                'context=Path(os.environ.get("TEMP",os.environ.get("TMPDIR","")))/"superip-dependencies.json"\n'
                'if context.is_file():\n'
                ' try:\n'
                '  if context.stat().st_size>16384: raise ValueError("context size")\n'
                '  cfg=json.loads(context.read_text(encoding="utf-8"))\n'
                '  if cfg.get("schema")!=1 or not re.fullmatch(r"http://127\\.0\\.0\\.1:\\d+/[a-f0-9]{64}",cfg.get("base","")): raise ValueError("context identity")\n'
                '  os.environ["PIP_INDEX_URL"]=cfg["base"]+"/python/simple/"\n'
                '  os.environ.pop("PIP_EXTRA_INDEX_URL",None)\n'
                '  os.environ["PIP_CACHE_DIR"]=cfg["pip_cache"]\n'
                '  os.environ["PIP_RETRIES"]="0"\n'
                '  os.environ["PIP_TIMEOUT"]="900"\n'
                +node_options+
                '  os.environ["npm_config_cache"]=cfg["npm_cache"]\n'
                ' except Exception:\n'
                '  os.environ["PIP_NO_INDEX"]="1"\n'
                '  os.environ["npm_config_offline"]="true"\n')


def toolchain_lock(path, stop, timeout=120):
    """Short first-use preparation is shared; concurrent jobs wait cancellably."""
    from contextlib import contextmanager
    from .feature_trust import FeatureError
    import time
    @contextmanager
    def acquire():
        deadline=time.monotonic()+timeout
        while True:
            if stop.is_set():raise MediaFailure('cancelled','剪辑已取消，已有内容已保留。')
            lock=_process_lock(path)
            try:lock.__enter__();break
            except FeatureError:
                if time.monotonic()>=deadline:raise MediaFailure('motion_prepare_busy','其他任务正在准备剪辑组件，请稍后继续。原任务已保留。') from None
                time.sleep(.25)
        try:yield
        finally:lock.__exit__(None,None,None)
    return acquire()

def ensure(runtime):
    root=runtime.data_dir/'motion-runtime/tools';root.mkdir(parents=True,exist_ok=True)
    source=runtime.native_root/'tools/python-bootstrap'
    try:
        manifest=json.loads((source/'manifest.json').read_text());identity=hashlib.sha256((source/'manifest.json').read_bytes()+b'\nmotion-dependency-cache-v4').hexdigest()
        if manifest['python']!='3.12.11' or not manifest['files']:raise ValueError()
        for relative,digest in manifest['files'].items():
            p=(source/relative).resolve()
            if not p.is_relative_to(source.resolve()) or p.is_symlink() or hashlib.sha256(p.read_bytes()).hexdigest()!=digest:raise ValueError()
    except (OSError,ValueError,KeyError):raise MediaFailure('motion_runtime_missing','请先更新并准备剪辑组件，再使用此模板。') from None
    def check(_):
        if runtime.stop.is_set():raise MediaFailure('cancelled','剪辑已取消，已有内容已保留。')
    with toolchain_lock(root/'prepare.lock',runtime.stop):
        python=root/('python-'+identity[:16]);marker=python/'host-bootstrap.json'
        if not marker.exists():
            stage=root/('building-'+uuid.uuid4().hex);check(None)
            shutil.copytree(runtime.native_root/'python',stage)
            shutil.copytree(source/'Lib/ensurepip',stage/'Lib/ensurepip')
            cache=root/'package-cache';cache.mkdir(exist_ok=True)
            site=stage/'Lib/sitecustomize.py'
            if site.exists():raise MediaFailure('motion_toolchain_changed','模板准备环境的启动配置发生变化。')
            site.write_text(bootstrap_source(cache), encoding='utf-8')
            (stage/'host-bootstrap.json').write_text(json.dumps({'python':'3.12.11','bootstrap_sha256':identity}),encoding='utf-8');check(None)
            # Use the same cancellable atomic promotion as installed components.
            # Windows may briefly retain file handles after copying executables;
            # only sharing/access failures receive a bounded retry, never a copy
            # over the active runtime or a model re-plan.
            from .runtime_components import _rename_component
            from .component_sources import SourceCancelled
            from .dependency_registry import request_failure
            try:
                _rename_component(stage, python, runtime.stop)
            except (OSError, SourceCancelled) as exc:
                raise request_failure(exc) from exc
        if json.loads(marker.read_text()).get('bootstrap_sha256')!=identity:raise MediaFailure('motion_toolchain_changed','模板准备环境需要重新核验。')
        from .motiongit_output_commit import install_startup
        site_sha = install_startup(
            python, base_source=bootstrap_source,
            legacy_source=lambda cache: bootstrap_source(cache, legacy=True),
            checkpoint=lambda: check(None),
        )
        record = json.loads(marker.read_text())
        if record.get('output_commit_site_sha256') != site_sha:
            from .motiongit_helper import write
            write(marker, {**record, 'output_commit_revision': 1, 'output_commit_site_sha256': site_sha})
        from .hypit_runtime import HypitEnvironment
        # Keep vendor npm byte-for-byte; a task-private facade survives author
        # runtimes that sanitize NODE_OPTIONS before calling npm-cli.js directly.
        vendor=root/'npm-source-11.6.2';vendor.mkdir(exist_ok=True)
        npm=HypitEnvironment.install_npm(SimpleNamespace(checkpoint=check,dependency_broker=getattr(runtime,'dependency_broker',None)),'template-runtime',vendor)
        commands=runtime.helper.cwd/'toolbin';commands.mkdir(parents=True,exist_ok=True)
        node_sha=hashlib.sha256(Path(runtime.helper.node).read_bytes()).hexdigest()
        shared=root/'nodes'/node_sha;shared.mkdir(parents=True,exist_ok=True)
        shared_node=shared/('node.exe' if os.name=='nt' else 'node')
        if not shared_node.exists():shutil.copyfile(runtime.helper.node,shared_node)
        if hashlib.sha256(shared_node.read_bytes()).hexdigest()!=node_sha:raise MediaFailure('motion_toolchain_changed','模板准备工具版本不一致。')
        node=commands/shared_node.name
        if not node.exists():
            try:os.link(shared_node,node)
            except OSError:shutil.copyfile(shared_node,node)
        if os.name!='nt':node.chmod(0o700)
        facade=commands/'node_modules/npm/bin/npm-cli.js';facade.parent.mkdir(parents=True,exist_ok=True)
        context=runtime.helper.cwd/'tmp/superip-dependencies.json'
        shim=Path(__file__).with_name('dependency_node.cjs').resolve()
        facade.write_text('require('+json.dumps(str(shim))+').install('+json.dumps(str(context))+');\nrequire('+json.dumps(str(npm))+');\n',encoding='utf-8')
        if os.name=='nt':
            (commands/'npm.cmd').write_bytes(
                b'@echo off\r\n"%~dp0node.exe" "%~dp0node_modules\\npm\\bin\\npm-cli.js" %*\r\n'
            )
        else:
            import shlex
            entry=commands/'npm';entry.write_text('#!/bin/sh\nexec '+shlex.quote(str(node))+' '+shlex.quote(str(facade))+' "$@"\n',encoding='utf-8');entry.chmod(0o700)
    runtime.python=python/'python.exe' if os.name=='nt' else python/'bin/python'
    if os.name=='nt':
        alias=python/'python3.exe'
        if not alias.exists():shutil.copyfile(runtime.python,alias)
        if hashlib.sha256(alias.read_bytes()).digest()!=hashlib.sha256(runtime.python.read_bytes()).digest():raise MediaFailure('motion_toolchain_changed','模板 Python 工具版本不一致。')
    runtime.env['PATH']=os.pathsep.join([str(runtime.python.parent),str(commands),runtime.env['PATH']])
    runtime.env.update(PIP_CACHE_DIR=str(root/'package-cache/pip'),npm_config_cache=str(root/'package-cache/npm'),PIP_DISABLE_PIP_VERSION_CHECK='1',PIP_NO_INPUT='1')
    from .motiongit_media_proxy import ensure as ensure_media_proxy
    ensure_media_proxy(runtime,source)
    return {'python':str(runtime.python),'npm':str(npm),'bootstrap_sha256':identity}
