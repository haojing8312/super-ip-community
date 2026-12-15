"""Declared runtime families and inspectable legacy CLI grammars; no template IDs."""
from pathlib import Path
import ast,copy,json,math,shutil,uuid,zipfile,re
from .motiongit_content import document,invalid
from .media_runner import run_command,probe_media,MediaFailure
from .motiongit_helper import json_result,write
from .edit_media_clock import narration_mix

def provided_html_renderer(runtime):
    with zipfile.ZipFile(runtime.root/'content.zip') as z:
        names=set(z.namelist());entry_parent=Path(runtime.meta['runtime']['entry']).parent
        for name in sorted(names):
            if Path(name).name not in {'README.md','SKILL.md'} or z.getinfo(name).file_size>2*1024*1024:continue
            text=z.read(name).decode('utf-8',errors='replace')
            for match in re.finditer(r'\bnode\s+([A-Za-z0-9_./-]+\.(?:mjs|js))\s+',text):
                for candidate in (match[1],(entry_parent/match[1]).as_posix()):
                    if candidate not in names or z.getinfo(candidate).file_size>2*1024*1024:continue
                    source=z.read(candidate).decode('utf-8',errors='replace')
                    if 'playwright' in source and 'process.argv[2]' in source and 'process.argv[3]' in source:return candidate
    return None

def official_html(runtime):
    if runtime.meta['output'].get('durationPolicy')!='fixed' or provided_html_renderer(runtime):return False
    with zipfile.ZipFile(runtime.root/'content.zip') as z:source=z.read(runtime.meta['runtime']['entry']).decode('utf-8',errors='replace')
    return '__timelines' not in source

def kind(runtime):
    spec=runtime.meta['runtime'];profile=spec.get('hostProfile',spec.get('profile'))
    if profile=='html-canvas/1' and provided_html_renderer(runtime):return 'html-node-renderer'
    if profile=='kinetic-user-core/1':
        with zipfile.ZipFile(runtime.root/'content.zip') as z:source=z.read(spec['entry']).decode('utf-8')
        tree=ast.parse(source)
        flags={node.args[0].value for node in ast.walk(tree) if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr=='add_argument' and node.args and isinstance(node.args[0],ast.Constant)}
        if {'--input','--instance','--time'}<=flags:return 'kinetic-bootstrap'
    if profile in ('html-canvas/1','remotion-project/1','python-ffmpeg/1','node-playwright-render/1','kinetic-user-core/1'):return profile
    entry=spec['entry']
    if profile=='native-python-node/1' and entry.endswith(('.js','.mjs')):return 'native-js-flags'
    if profile=='native-python-node/1' and entry.endswith('.py'):
        with zipfile.ZipFile(runtime.root/'content.zip') as z:source=z.read(entry).decode('utf-8')
        tree=ast.parse(source);arguments=[]
        for node in ast.walk(tree):
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr=='add_argument' and node.args and isinstance(node.args[0],ast.Constant):arguments.append(node.args[0].value)
        if '--inputs' in arguments and '--out' in arguments:return 'python-plan-render-flags'
        if 'inputs' in arguments and 'instance' in arguments:return 'python-plan-render-positionals'
    raise invalid('此模板的命令合同尚未通过通用运行检查。')

def prepare(runtime,instance):
    driver=kind(runtime)
    if driver in ('kinetic-user-core/1','kinetic-bootstrap'):runtime.call('capabilities',instance=instance,timeout=90)
    # Other families need their real production inputs for a render; merely
    # selecting a template does not invent media or run an author's demo.
    return {'ready':True,'driver':driver}

def setup_kinetic(runtime,instance):
    driver=kind(runtime)
    if driver=='kinetic-bootstrap':return runtime.call('setup',instance=instance,allow_plain=True)
    if driver=='kinetic-user-core/1':return runtime.call('setup','--language','zh',instance=instance,allow_plain=True)
    raise invalid('此模板没有声明兼容的准备命令。')


def check_kinetic(runtime,instance,parameters):
    """Use the same native grammar as render, before accepting any plan."""
    path=instance/'legacy-parameters.json'
    write(path,_rebase(copy.deepcopy(parameters),instance/'inputs'))
    driver=kind(runtime)
    if driver=='kinetic-bootstrap':return runtime.call('check-params','--input',path,instance=instance,allow_plain=True)
    if driver=='kinetic-user-core/1':return runtime.call('check-params',path,'--inputs',instance/'inputs','--language','zh',instance=instance,allow_plain=True)
    raise invalid('此模板没有声明兼容的参数检查命令。')

def _source_soundtrack(runtime,source,params,params_file,output,duration,env):
    if isinstance(params.get('sfx'),dict) and params['sfx'].get('enabled') is False:return None
    manifest=document(runtime.root,'motion.json');asset_file=manifest.get('assets',{}).get('manifest','asset-manifest.json')
    try:assets=document(runtime.root,asset_file)
    except (KeyError,ValueError,MediaFailure):return None
    generators=[x.get('generator') for x in assets.get('sounds',[]) if isinstance(x,dict) and isinstance(x.get('generator'),str)]
    events=[params_file.parent/'sfx_events.json',output/'sfx_events.json',output/'output.work/sfx_events.json']
    event=next((p for p in events if p.is_file()),None)
    if len(generators)==1 and event is not None:
        generator=(source/generators[0]).resolve()
        if not generator.is_relative_to(source.resolve()) or generator.suffix!='.py' or not generator.is_file():raise invalid()
        from .motiongit_toolchain import ensure
        ensure(runtime);env.update(runtime.env)
        track=output/'host-sfx.wav'
        run_command([str(runtime.python),str(generator),str(event),str(track),str(duration)],cwd=output,env=env,log=output/'host-sfx.log',stop=runtime.stop,timeout=180,owned_tree=True)
        return track
    tracks=[]
    for row in assets.get('assets',[]):
        if not isinstance(row,dict):continue
        name=row.get('path','');purpose=str(row.get('role',''))+' '+str(row.get('use',''))
        if Path(name).suffix.lower() not in {'.wav','.mp3','.ogg','.m4a'} or not re.search(r'音效|sound.?effect|\bsfx\b',purpose,re.I):continue
        p=(source/name).resolve()
        if not p.is_relative_to(source.resolve()) or not p.is_file():raise invalid()
        info=probe_media(p,runtime.config['ffprobe'])
        if abs(info['duration']-duration)<=.1:tracks.append(p)
    return tracks[0] if len(tracks)==1 else None

def _extract(runtime):
    target=runtime.work/('content-source-'+uuid.uuid4().hex[:8]);target.mkdir()
    with zipfile.ZipFile(runtime.root/'content.zip') as z:z.extractall(target)
    return target

def _rebase(value,inputs,key=''):
    if isinstance(value,str) and key not in ('text','title','label','body','description') and (inputs/value).is_file() and Path(value).name==value:return 'inputs/'+value
    if isinstance(value,list):return [_rebase(v,inputs,key) for v in value]
    if isinstance(value,dict):
        if value.get('scope') in ('template','source'):return value
        return {k:_rebase(v,inputs,k) for k,v in value.items()}
    return value

def _duration(runtime,values,info):
    manifest=document(runtime.root,'motion.json');guide=document(runtime.root,manifest.get('ai',{}).get('guide','guide.json'));out=runtime.meta['output'];spec=guide.get('duration',{})
    policy=out.get('durationPolicy',spec.get('policy','fixed'))
    value=values
    for part in str(spec.get('param','duration')).split('.'):
        value=value.get(part) if isinstance(value,dict) else None
    duration=out.get('durationSeconds',spec.get('default')) if policy=='fixed' else value if isinstance(value,(int,float)) else info['duration']
    if type(duration) not in (int,float) or not math.isfinite(duration) or not spec.get('min',.25)<=duration<=min(spec.get('max',600),1200):raise invalid('内容时长不符合此模板的范围。')
    fps=out['fps']['num']/out['fps']['den'];frames=round(duration*fps)
    if frames<1 or frames>36000:raise invalid('此模板的帧数超过运行范围。')
    return {**{k:out[k] for k in ('width','height','fps')},'frames':frames,'duration':frames/fps}

def _movie(folder,runtime,minimum,log=None):
    def complete(path):
        if not path.resolve().is_relative_to(folder.resolve()) or not path.is_file():return False
        info=probe_media(path,runtime.config['ffprobe'])
        return info.get('has_video') and info['duration']+.1>=minimum and [info['width'],info['height']]==[runtime.meta['output']['width'],runtime.meta['output']['height']]
    if log is not None and log.is_file():
        # Some declared legacy entries print their final file while retaining
        # complete intermediate movies. Honor that result only inside this job.
        for line in reversed(log.read_text(encoding='utf-8',errors='replace').splitlines()):
            match=re.fullmatch(r'(?:成片|output|output file|rendered)\s*[:：]\s*["\']?(.+\.mp4)["\']?',line.strip(),re.I)
            if match:
                path=Path(match[1]);path=path if path.is_absolute() else folder/path
                if not complete(path):raise invalid('模板报告的成片未通过路径、画幅或时长检查。')
                return path
    candidates=[]
    for p in folder.rglob('*.mp4'):
        if p.stat().st_size<1000:continue
        try:
            info=probe_media(p,runtime.config['ffprobe'])
            if info.get('has_video') and info['duration']+.1>=minimum and [info['width'],info['height']]==[runtime.meta['output']['width'],runtime.meta['output']['height']]:candidates.append(p)
        except MediaFailure:pass
    for name in ('output.mp4','final.mp4','video.mp4'):
        exact=[p for p in candidates if p.name==name]
        if len(exact)==1:return exact[0]
    if len(candidates)!=1:raise invalid('模板没有返回唯一且完整的成片。')
    return candidates[0]

def render(runtime,instance,parameters,voice,info,progress):
    from .node_options import require_option
    from .render_runtime import render_root
    from .motiongit_content_render import narration_is_bound
    driver=kind(runtime);source=_extract(runtime);entry=source/runtime.meta['runtime']['entry'];output=instance/('render-'+uuid.uuid4().hex[:8])
    from .edit_preparation_cache import mutable_outputs
    mutable_outputs(instance,['legacy-parameters.json'])
    params=instance/'legacy-parameters.json';values=_rebase(copy.deepcopy(parameters),instance/'inputs');write(params,values)
    vendor=render_root()/'runtime';module=runtime.playwright_module
    env={**runtime.env,'PLAYWRIGHT_PATH':str(module),'FFMPEG_PATH':str(runtime.config['ffmpeg']),'FFPROBE_PATH':str(runtime.config['ffprobe']),
         'NODE_OPTIONS':require_option(Path(__file__).with_name('motiongit_content_browser.cjs'))}
    def report(stage):
        message={'setup':'正在准备剪辑组件','check-params':'正在核对剪辑内容','plan':'正在规划剪辑画面',
                 'prepare':'正在准备画面素材','template-sfx-mix':'正在合成视频音效','host-voice-mix':'正在合成配音'}.get(stage,'正在渲染视频')
        progress(message,55)
    def run(command,name):
        report(name.removeprefix('native-'))
        run_command([str(x) for x in command],cwd=instance,env=env,log=instance/(name+'.log'),stop=runtime.stop,timeout=3600,owned_tree=True)
    def stage_call(stage,args,call):
        from .motiongit_session import preserve_partial_output,digest
        if stage in {'plan','prepare'} and '--out' in args:
            from .edit_preparation_cache import prepared_stage
            state=json.loads((runtime.work/'motion-agent-state.json').read_text(encoding='utf-8'))
            target=Path(args[args.index('--out')+1]);target=target if target.is_absolute() else instance/target
            identity={'task':state['identity'],'template':runtime.meta['content']['sha256'],'parameters':digest(params)}
            return prepared_stage(instance,driver.replace('/','-')+'-'+stage,target,identity,call,state.get('artifacts',{}),state)
        if stage=='render':
            for name in ('legacy-output.mp4','legacy-output.mp4.json','legacy-output-with-audio.mp4','legacy-output-with-audio.mp4.json'):
                preserve_partial_output(instance,['--out',str(instance/name)])
        return call()
    audio_bound=False
    if driver=='html-node-renderer':
        from .motiongit_toolchain import ensure
        ensure(runtime);env.update(runtime.env);output.mkdir()
        entry=source/provided_html_renderer(runtime);silent=output/'output.mp4'
        run([runtime.helper.node,entry,params,silent],'template-render')
        audio_bound=narration_is_bound(parameters)
    elif driver in ('html-canvas/1','remotion-project/1'):
        output.mkdir();config={'driver':'html' if driver=='html-canvas/1' else 'remotion','root':str(source),'entry':runtime.meta['runtime']['entry'],'inputs':str(instance/'inputs'),'work':str(output),'parameters':parameters,'runtime':str(vendor),'playwright':str(module),'browser':str(runtime.helper.browser),'ffmpeg':str(runtime.config['ffmpeg']),'out':str(output/'silent.mp4'),'receipt':str(output/'render.json')}
        if driver=='html-canvas/1':config['geometry']=_duration(runtime,parameters,info)
        cfg=output/'config.json';write(cfg,config)
        command=[runtime.helper.node]
        import os
        if os.name=='nt':command+=['--require',Path(__file__).with_name('motiongit_content_browser.cjs')]
        run([*command,Path(__file__).with_name('motiongit_content_render.mjs'),cfg],'host-render')
        silent=output/'silent.mp4'
        proof=json.loads((output/'render.json').read_text())
        if driver=='html-canvas/1':
            from .motiongit_frames import verify
            verify(silent,proof,instance,runtime.helper,proof['geometry'])
    elif driver=='python-plan-render-flags':
        run([runtime.python,entry,'render','--inputs',params,'--out',output,'--playwright-module',module,'--browser',runtime.helper.browser],'native-render')
        silent=_movie(output,runtime,info['duration']);audio_bound=narration_is_bound(parameters)
    elif driver=='python-plan-render-positionals':
        run([runtime.python,entry,'plan',params,output],'native-plan')
        run([runtime.python,entry,'render',output,'--playwright-module',module,'--browser',runtime.helper.browser],'native-render')
        silent=_movie(output,runtime,info['duration']);audio_bound=narration_is_bound(parameters)
    elif driver=='python-ffmpeg/1':
        values['ffmpeg']=str(runtime.config['ffmpeg']);values['ffprobe']=str(runtime.config['ffprobe']);write(params,values)
        run([runtime.python,entry,params,output],'native-render');silent=_movie(output,runtime,info['duration'],instance/'native-render.log');audio_bound=True
    elif driver=='node-playwright-render/1':
        three=source/'node_modules/three';three.parent.mkdir(exist_ok=True)
        if not three.exists():shutil.copytree(vendor/'node_modules/three',three)
        run([runtime.helper.node,entry,params,'--out',output,'--workers','2'],'native-render');silent=_movie(output,runtime,info['duration'],instance/'native-render.log')
    elif driver=='native-js-flags':
        # This declared family uses its own relative instance paths, including
        # for the plan. The instance and original source remain separate.
        for stage,args in [('check-params',['--inputs','parameters.json']),('plan',['--inputs','parameters.json','--out','legacy-plan.json']),('prepare',['--plan','legacy-plan.json','--out','legacy-checks']),('render',['--plan','legacy-plan.json','--out','legacy-output.mp4'])]:
            # The legacy adapter explicitly requires relative arguments. The
            # newer helper canonicalizes these to absolute paths, so invoke the
            # unchanged declared entry with its own grammar after content checks.
            stage_call(stage,args,lambda:run([runtime.helper.node,entry,'--instance',instance,stage,*args],'native-'+stage))
        silent=instance/'legacy-output.mp4';output=instance
    elif driver=='kinetic-bootstrap':
        from .motiongit_python import ensure as ensure_python
        ensure_python(runtime)
        # This public bootstrap declares --input, not the older positional API.
        # Keep the unchanged template and its exact dependency/version checks.
        for stage,args in [('setup',[]),('check-params',['--input',params]),('plan',['--input',params,'--out',instance/'legacy-plan.json']),('prepare',['--input',params,'--out',instance/'legacy-project']),('render',[instance/'legacy-project','--out',instance/'legacy-output.mp4'])]:
            report(stage)
            response=stage_call(stage,args,lambda:runtime.call(stage,*args,instance=instance,allow_plain=True))
        silent=Path(response.get('video') or response.get('output') or instance/'legacy-output.mp4').resolve()
        if not silent.is_relative_to(instance.resolve()) or silent.is_relative_to((instance/'inputs').resolve()) or not silent.is_file():raise invalid('模板返回的成片路径不属于本次制作。')
        output=instance;audio_bound=narration_is_bound(parameters)
    elif driver=='kinetic-user-core/1':
        for stage,args in [('setup',['--language','zh']),('check-params',[params,'--inputs',instance/'inputs','--language','zh']),('plan',[params,'--inputs',instance/'inputs','--out',instance/'legacy-plan','--language','zh']),('prepare',['@vault','--inputs','@vault','--plan',instance/'legacy-plan','--out',instance/'legacy-project','--language','zh']),('render',[instance/'legacy-project','--out',instance/'legacy-output.mp4','--language','zh'])]:
            report(stage)
            stage_call(stage,args,lambda:runtime.call(stage,*args,instance=instance,allow_plain=True))
        silent=instance/'legacy-output.mp4';output=instance;audio_bound=narration_is_bound(parameters)
    else:raise invalid()
    produced=probe_media(silent,runtime.config['ffprobe'])
    if not produced.get('has_audio'):
        track=_source_soundtrack(runtime,source,parameters,params,output,produced['duration'],env)
        if track:
            soundtracked=output/'soundtracked.mp4'
            run([runtime.config['ffmpeg'],'-v','error','-n','-i',silent,'-i',track,'-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac','-t',str(produced['duration']),soundtracked],'template-sfx-mix')
            silent=soundtracked;produced=probe_media(silent,runtime.config['ffprobe'])
    if audio_bound:
        if not produced.get('has_audio'):raise invalid('模板未保留应有的原声音轨。')
        return silent
    final=output/'final.mp4'
    from .motiongit_session import preserve_partial_output
    preserve_partial_output(instance,['--out',str(final)])
    audio_filter=narration_mix(produced.get('has_audio'))
    run([runtime.config['ffmpeg'],'-v','error','-n','-i',silent,'-i',voice,'-filter_complex',audio_filter,'-map','0:v:0','-map','[a]','-c:v','copy','-c:a','aac','-t',str(max(info['duration'],produced['duration'])),'-movflags','+faststart',final],'host-voice-mix')
    return final
