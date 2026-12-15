"""Bounded local planning and deterministic execution of managed template content."""
from __future__ import annotations
import copy,hashlib,json,math,re,shlex,threading,uuid
from pathlib import Path
from jsonschema.validators import validator_for
from .motiongit_content import document,invalid
from .motiongit_helper import write
from .media_runner import MediaFailure,run_command,probe_media,verify_video_decode
from .edit_media_clock import narration_mix

STAGES={'setup':'setup','checkParams':'check-params','plan':'plan','prepare':'prepare','preview':'preview','render':'render','capabilities':'capabilities'}

def native_clock_arguments(instance,args,parameters,guide):
    """Use the declared native caption clock without rewriting saved inputs.

    The legacy ADu evidence includes an optional edited-clock declaration.
    Native caption ownership instead binds the measured caption file itself.
    Validate that the optional numbers agree with that immutable source, then
    omit only the redundant declaration in a separate SDK input document.
    """
    if (guide.get('nativeOwnershipClock') or {}).get('profile')!='motiongit.native-caption-ownership/1':return args
    brief=parameters.get('brief') or {};record=brief.get('contentEvidence') or {}
    if brief.get('schema')!='adu-auto-brief/1' or record.get('schema')!='adu-content-evidence/1':return args
    units=record.get('units')
    native_face_default=bool((parameters.get('media') or {}).get('talk')) and 'faceTracking' not in brief
    if not isinstance(units,list) or not (native_face_default or any(isinstance(u,dict) and 'time' in u for u in units)):return args
    instance=Path(instance);original=instance/'parameters.json'
    positions=[i for i,arg in enumerate(args) if str(arg)=='parameters.json' or Path(str(arg))==original]
    if not positions:return args
    from .edit_task_support import safe_path
    from .adu_timing_candidates import evidence
    import math
    try:
        if not safe_path(instance,original) or json.loads(original.read_text(encoding='utf-8'))!=parameters:raise ValueError()
        caption_name=(parameters.get('media') or {}).get('captions')
        if not isinstance(caption_name,str):raise ValueError()
        captions_path=instance/'inputs'/caption_name
        if not safe_path(instance/'inputs',captions_path):raise ValueError()
        data=json.loads(captions_path.read_text(encoding='utf-8'))
        rows=[{'text':r['zh'],'start':r['t0'],'end':r['t1'],'words':r['highlight']['units']} for r in data]
        expected=evidence(rows)
        if record.get('text')!=expected['text'] or record.get('textSha256')!=expected['textSha256']:raise ValueError()
        by_id={u['id']:u for u in expected['units']}
        for unit in units:
            if 'time' not in unit:continue
            bound=by_id.get(unit.get('id'))
            if not bound or any(unit.get(k)!=bound[k] for k in ('start','end','text')):raise ValueError()
            for key in ('start','end'):
                value=unit['time'][key]
                if type(value) not in (int,float) or not math.isfinite(value) or value!=bound['time'][key]:raise ValueError()
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        raise MediaFailure('motion_inputs_changed','规划中的语音时间与原字幕不一致，已保留原任务，请检查原始计时资料。') from None
    projected=copy.deepcopy(parameters)
    for unit in projected['brief']['contentEvidence']['units']:unit.pop('time',None)
    # Reuse the native local detector rather than its unmeasured centre-crop
    # fallback. Explicit original auto/fixed/none choices remain untouched.
    if native_face_default:projected['brief']['faceTracking']={'mode':'auto'}
    raw=json.dumps(projected,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')
    target=instance/('native-params-'+hashlib.sha256(raw).hexdigest()[:20]+'.json')
    if not safe_path(instance,target) or target.exists() and target.read_bytes()!=raw:
        raise MediaFailure('motion_checkpoint_changed','模板规划资料发生变化，已有内容已保留。')
    if not target.exists():target.write_bytes(raw)
    result=list(args)
    for index in positions:result[index]=str(target)
    return result

def narration_is_bound(parameters):
    def scan(value,bound=False,key=''):
        if key.lower() in {'music','bgm','sfx','soundeffects','title','text','label','body','description'}:return False
        bound=bound or bool(re.search(r'voice|narrat|speaker|presenter|presentation|speech|talk|^audio$',key,re.I))
        if isinstance(value,str):return bound and Path(value).name in {'voice.wav','source.mp4','source-contained.mp4','source-tail-aligned.mp4'}
        if isinstance(value,list):return any(scan(x,bound,key) for x in value)
        if isinstance(value,dict):
            if value.get('enabled') is False or value.get('mode') in ('none','off'):return False
            if key.lower() in {'speaker','presenter','presentation'} and (value.get('audio')=='mute' or value.get('mute') is True):return False
            return any(scan(v,bound,k) for k,v in value.items())
        return False
    return scan(parameters)

def commands(contract):
    result={}
    for stage,source in (contract.get('commands') or {}).items():
        stage={'check':'checkParams','check-params':'checkParams'}.get(stage,stage)
        if stage not in STAGES:continue
        args=list(source) if isinstance(source,list) else shlex.split(source)
        if any(not isinstance(arg,str) or arg in {'&&','||',';','|','>','<'} for arg in args):raise invalid()
        if args[:2]==['node','assistant/motion.mjs']:args=args[2:]
        elif args[:1]==['motion']:args=args[1:]
        else:raise invalid('模板没有声明可识别的运行命令。')
        if len(args)<4 or args[0]!='run' or args[1].startswith('--'):raise invalid()
        args=args[2:]
        while args and args[0] in {'--instance','--cache'}:
            if len(args)<2:raise invalid()
            args=args[2:]
        if not args or args[0]!=STAGES[stage]:raise invalid('模板没有声明可识别的运行命令。')
        result[stage]=args[1:]
    return result

def arguments(tokens,instance,duration):
    times=[0,duration/2,max(0,duration-1/30)];csv=','.join(f'{t:.3f}' for t in times)
    slots={'<params.json>':instance/'parameters.json','PARAMETERS':instance/'parameters.json','parameters.json':instance/'parameters.json',
           '<inputs>':instance/'inputs','<input-root>':instance/'inputs','INPUTS':instance/'inputs','materials':instance/'inputs','<current-input-folder>':instance/'inputs','<input-directory>':instance/'inputs',
           '<instance/plan>':instance/'plan','<new-plan>':instance/'plan','<reviewed-plan>':instance/'plan','INSTANCE/plan':instance/'plan','plan':instance/'plan','plan/plan.json':instance/'plan/plan.json',
           '<instance/project>':instance/'project','<new-project>':instance/'project','<reviewed-project>':instance/'project','<project>':instance/'project','INSTANCE/project':instance/'project','project':instance/'project',
           '<new-stills>':instance/'stills','stills':instance/'stills','<instance/video.mp4>':instance/'output.mp4','<new-video.mp4>':instance/'output.mp4','INSTANCE/video.mp4':instance/'output.mp4','movie.mp4':instance/'output.mp4',
           '<times>':csv,'<actual-times>':csv,'<comma-separated-output-times>':csv,'<zh|en>':'zh'}
    slots.update({'INSTANCE/extension-plan':instance/'plan','INSTANCE/extension-project':instance/'project',
                  'INSTANCE/extension-preview':instance/'stills','INSTANCE/extension-film.mp4':instance/'output.mp4'})
    result=[]
    for index,token in enumerate(tokens):
        if index and tokens[index-1] in {'--times','--time'} and token not in slots:
            result.append(json.dumps(times) if token.startswith('[') else csv);continue
        if token in slots:result.append(str(slots[token]))
        elif '<' in token or '>' in token:raise invalid('此模板运行合同包含尚未绑定的输入。')
        else:result.append(token)
    return result

def route(runtime,has_video,capability_v2=False):
    manifest=document(runtime.root,'motion.json');guide=document(runtime.root,manifest.get('ai',{}).get('guide','guide.json'))
    declared=guide.get('extensionLibrary',{}).get('workflow');components=[]
    if isinstance(declared,str) and re.fullmatch('[a-z][a-z0-9-]{1,40}',declared):components.append(declared)
    if capability_v2:
        audio_route=guide.get('inputRoutingContract',{}).get('audioWithoutPresenter',{}).get('workflow')
        if isinstance(audio_route,str) and re.fullmatch('[a-z][a-z0-9-]{1,40}',audio_route):components.insert(0,audio_route)
    if manifest.get('extensions',{}).get('motiongit.com:poster-kit'):components.append('poster-kit')
    choices=list(dict.fromkeys((['native',*components] if has_video else [*components,'native'])))
    for workflow in choices:
        try:
            value=runtime.call('contract',workflow=workflow,timeout=90)
            compiled=commands(value)
            required={'plan','prepare','render'} if capability_v2 else {'checkParams','plan','prepare','render'}
            if required<=set(compiled):return workflow,value,compiled
        except MediaFailure:pass
    return None,None,None

def runtime_constraints(runtime,stages,instance,duration,layout):
    args=arguments(stages.get('capabilities',[]),instance,duration)
    value=runtime.call('capabilities',*args,instance=instance,timeout=90)
    if value.get('layout') and value['layout']!=layout and '--layout' not in args:
        value=runtime.call('capabilities',*args,'--layout',layout,instance=instance,timeout=90)
    if value.get('layout') and value['layout']!=layout:raise invalid('模板当前画幅的运行合同不一致，请重新配置此版本。')
    return value


def native_scene_index(guide):
    """Expose every declared choice before a model commits a native proposal.

    Full groups contain choreography and field detail spread across many pages.
    This small index keeps those details available by path without letting an
    early page of a large catalog look like the whole set of choices.
    """
    source='runtime_constraints'
    groups=(guide.get(source) or {}).get('groups')
    if not isinstance(groups,list):
        source='public_contract'
        groups=(guide.get(source) or {}).get('groups')
    if not isinstance(groups,list):return None
    choices=[]
    for index,group in enumerate(groups):
        if not isinstance(group,dict) or not isinstance(group.get('id'),str):continue
        fields=[]
        for field in group.get('fields',group.get('slots',[])):
            if isinstance(field,dict) and field.get('required') and isinstance(field.get('inputPath'),str):
                fields.append({key:copy.deepcopy(field[key]) for key in ('inputPath','type','maxChars','mustChange') if key in field})
        choice={key:copy.deepcopy(group[key]) for key in ('id','style','status','intents','counts','duration') if key in group}
        if group.get('exit',{}).get('requiresNext'):
            choice['requires_next']=group['exit']['requiresNext']
        if group.get('duration',{}).get('followingFrames'):
            choice['following_frames']=group['duration']['followingFrames']
        windows=group.get('motionWindows') or []
        seconds=group.get('duration',{}).get('sourceSeconds')
        if len(windows)==1 and isinstance(windows[0],dict) and isinstance(seconds,(float,int)):
            start,end=windows[0].get('start'),windows[0].get('end')
            if isinstance(start,(float,int)) and isinstance(end,(float,int)) and abs(end-start-seconds)<.001:
                choice['continuous_motion']=True
        cue_clock=guide.get('scene_cue_clocks',{}).get(group['id'])
        if cue_clock:
            roles=group.get('cueRoles') or group.get('profile',{}).get('cueRoles',{})
            choice['required_anchors']=[{**cue,'role':roles.get(cue['cue'],cue['cue'])} for cue in cue_clock]
        if group.get('phases'):
            choice['requiredPhases']=copy.deepcopy(group['phases'])
        if source=='public_contract':
            profile=group.get('profile') or {}
            for key in ('intents','requiredPhases'):
                if key in profile:choice[key]=copy.deepcopy(profile[key])
            if 'cardinality' in profile:choice.setdefault('counts',copy.deepcopy(profile['cardinality']))
            if 'minFrames' in group:choice.setdefault('duration',{'minFrames':group['minFrames']})
        choices.append({**choice,'required_fields':fields,'details_path':[source,'groups',str(index)]})
    native=guide.get('runtime_constraints') or {}
    complete=native.get('schema')=='adu-auto-capabilities/1' and native.get('availableGroups')==len(choices)
    return {'choices':choices,'complete_native_catalog':complete,'details_section':'template_guide',
            'rule':'Use these declared choices as capability data and author only the documented parameter schema. '
                   'Read the selected group details for its counts, fields and cue order. Do not invent scene intents or replace measured source timing. '
                   'The native planner still decides whether a choice fits this input.'} if choices else None


def expand_native_ownership(values):
    """Expand authored inclusive endpoints against immutable measured unit IDs.

    The model chooses each scene's span. The host only copies the exact existing
    IDs between those endpoints; coverage, order and native timing still have
    to pass the normal validators. Legacy explicit ID arrays remain supported.
    """
    from jsonschema.exceptions import ValidationError
    brief=values.get('brief') or {}
    if not isinstance(brief,dict) or not isinstance(brief.get('segments'),list):return False
    modes=[isinstance(segment,dict) and isinstance(segment.get('ownershipRefs'),dict) for segment in brief['segments']]
    if any(modes) and not all(modes):
        raise ValidationError('Use compact ownershipRefs ranges for every segment, or explicit legacy arrays for every segment.',path=['brief','segments'])
    proof=brief.get('contentEvidence') or {}
    ids=[unit['id'] for unit in proof.get('units',[])]
    positions={identifier:index for index,identifier in enumerate(ids)}
    for index,segment in enumerate(brief['segments']):
        refs=segment.get('ownershipRefs') if isinstance(segment,dict) else None
        if not isinstance(refs,dict):continue
        first,last=refs.get('first'),refs.get('last')
        if (not {'first','last'}<=set(refs)<={'first','last','endFrame'} or not isinstance(first,str) or not isinstance(last,str)
                or first not in positions or last not in positions or positions[first]>positions[last]):
                raise ValidationError('ownershipRefs requires first and last measured IDs in order, and may include an exact endFrame.',
                                  path=['brief','segments',index,'ownershipRefs'])
        segment['ownershipRefs']=ids[positions[first]:positions[last]+1]
    return bool(modes and all(modes))


def bind_native_ownership(values,fps,duration,end_frames=None):
    """Bind exact source text and frame cuts for the model's chosen ranges.

    A cut must fit between measured words at the actual output frame rate.
    No word time, media speed or selection is changed to make a scene fit.
    """
    import math
    from jsonschema.exceptions import ValidationError
    brief=values['brief'];proof=brief['contentEvidence'];segments=brief['segments']
    units={u['id']:u for u in proof['units']};expected=proof.get('scopeRefs',list(units))
    actual=[ref for segment in segments for ref in segment['ownershipRefs']]
    if actual!=expected:raise ValidationError(ownership_error(expected,actual),path=['brief','segments'])
    if not segments or not math.isfinite(fps) or not math.isfinite(duration) or fps<=0 or duration<=0:
        raise ValidationError('Measured narration duration and output FPS are required.',path=['brief','segments'])
    bounds=[]
    for index,segment in enumerate(segments):
        owned=[units[ref] for ref in segment['ownershipRefs']]
        times=[u.get('time') for u in owned]
        if not times or any(not isinstance(t,dict) or t.get('clock')!='edited-narration'
            or any(type(t.get(k)) not in (int,float) or not math.isfinite(t[k]) for k in ('start','end'))
            or not 0<=t['start']<t['end']<=duration+1e-7 for t in times):
            raise ValidationError('Owned source units require intact measured narration times.',path=['brief','segments',index,'ownershipRefs'])
        bounds.append((min(t['start'] for t in times),max(t['end'] for t in times)))
    # The final frame interval must cover the complete source. Nearest rounding
    # can discard a partial frame (25fps -> 60fps was 1707 vs 1706).
    total=math.ceil(duration*fps-1e-7);cuts=[0]
    for index,(left,right) in enumerate(zip(bounds,bounds[1:]),1):
        low,high=math.ceil(left[1]*fps-1e-7),math.floor(right[0]*fps+1e-7)
        if low>high:
            raise ValidationError(f'Merge or resegment scenes {index-1} and {index}: no output-frame boundary fits the measured pause [{left[1]}, {right[0]}] at {fps} FPS.',path=['brief','segments',index,'ownershipRefs'])
        selected=end_frames[index-1] if end_frames else None
        if selected is not None and (type(selected) is not int or not low<=selected<=high):
            raise ValidationError(f'Cut after this range must fall between frames {low} and {high}.',path=['brief','segments',index-1,'ownershipRefs'])
        cuts.append(selected if selected is not None else max(low,min(high,math.floor((left[1]+right[0])*fps/2+.5))))
    if end_frames and end_frames[-1] is not None and (type(end_frames[-1]) is not int or end_frames[-1]!=total):
        raise ValidationError(f'Final range must end on frame {total}.',path=['brief','segments',len(segments)-1,'ownershipRefs'])
    cuts.append(total)
    for index,segment in enumerate(segments):
        if cuts[index+1]<=cuts[index] or bounds[index][0]+1e-7<cuts[index]/fps or bounds[index][1]>cuts[index+1]/fps+1e-7:
            raise ValidationError('Selected source words do not fit the complete measured output clock.',path=['brief','segments',index,'ownershipRefs'])
        owned=[units[ref] for ref in segment['ownershipRefs']]
        segment['text']=proof['text'][owned[0]['start']:owned[-1]['end']]
        segment['durationFrames']=cuts[index+1]-cuts[index]


def ownership_error(expected,actual):
    from collections import Counter
    counts=Counter(actual)
    mismatch=next(({'position':i,'expected':expected[i] if i<len(expected) else None,
                   'actual':actual[i] if i<len(actual) else None}
                   for i in range(max(len(expected),len(actual)))
                   if i>=len(expected) or i>=len(actual) or expected[i]!=actual[i]),None)
    missing=[identifier for identifier in expected if identifier not in counts]
    duplicates=[identifier for identifier,count in counts.items() if count>1]
    detail={'expected_units':len(expected),'received_units':len(actual),'missing_count':len(missing),
            'duplicate_count':len(duplicates),'first_mismatch':mismatch,'missing_sample':missing[:8],
            'duplicate_sample':duplicates[:8],'expected_last':expected[-1] if expected else None}
    return ('Narration ownership must retain all selected source units exactly once and in order. '
            'Use inclusive ownershipRefs {first,last} ranges to avoid retyping every unit ID. '+json.dumps(detail,ensure_ascii=False))

def prepare_template(app, user, item):
    if item.get("profile") not in ("community-native-v1", "motiongit-personal-v1"):
        raise invalid()


def input_files(job,directory,runtime,stop):
    from .production_edit import _freeze
    from .read_verification import file_digest
    inputs=job['_runner_inputs'];root=directory/'inputs';root.mkdir(parents=True,exist_ok=True)
    identities=[]
    for asset in [inputs['video'],*(inputs.get('visual_candidates') or []),*(inputs.get('template_inputs') or [])]:
        path=Path(asset.get('path') or asset.get('_path') or '')
        if not path.is_absolute() or not path.is_file():raise invalid('本次模板素材不可读取，请重新选择。')
        identities.append({'path':str(path.resolve()),'sha256':file_digest(path)})
    binding=directory/'frozen-inputs.json'
    if binding.is_file() and json.loads(binding.read_text(encoding='utf-8'))!=identities:raise MediaFailure('motion_inputs_changed','原任务素材已变化，请新建任务；原规划和成片保持。')
    source,_=_freeze(inputs['video'],root,'source',stop);info=probe_media(source,runtime.config['ffprobe'])
    if not info.get('has_audio'):raise MediaFailure('motion_voice_required','请提供本次制作的配音或带声音的视频。')
    from .edit_media_clock import probe as probe_clock
    clock=probe_clock(source,runtime.config['ffprobe'])
    voice=root/'voice.wav'
    from .edit_execution_host import derived_file
    def make_voice(target):
        run_command([runtime.config['ffmpeg'],'-v','error','-n','-i',str(source),'-vn','-af','aresample=async=1:first_pts=0','-c:a','pcm_s16le',str(target)],cwd=directory,env=runtime.env,log=directory/'voice.log',stop=stop,timeout=180,owned_tree=True)
    def check_voice(target):
        actual=probe_clock(target,runtime.config['ffprobe'])
        required=clock['tracks']['audio']['end']-clock['origin']
        if actual['tracks'].get('audio',{}).get('duration',0)+.02<required:
            raise MediaFailure('edit_audio_coverage','准备的声音未覆盖原口播，原声音已保留。')
    derived_file(voice,{'source':file_digest(source),'operation':'pcm-voice/1'},make_voice,check_voice,directory/'prepared-materials')
    rows=inputs.get('timed_sentences') or []
    if rows:
        from .prepared_speech import validate_rows
        rows=validate_rows(rows,info['duration'])
    files=[{'path':'voice.wav','role':'audio.primary','duration':info['duration'],'sha256':file_digest(voice)}]
    if info.get('has_video') and inputs.get('presenter_mode')!='narration':
        if source.name!='source.mp4':
            normalized=root/'source.mp4'
            if not normalized.exists():run_command([runtime.config['ffmpeg'],'-v','error','-n','-i',str(source),'-c:v','libx264','-crf','18','-pix_fmt','yuv420p','-c:a','aac','-movflags','+faststart',str(normalized)],cwd=directory,env=runtime.env,log=directory/'presenter-input.log',stop=stop,timeout=1800,owned_tree=True)
        files.append({'path':'source.mp4','role':'video.presenter','duration':info['duration']})
    for index,asset in enumerate(inputs.get('visual_candidates') or []):
        old=Path(asset.get('path') or asset.get('_path') or '')
        frozen,_=_freeze({**asset,'path':str(old)},root,f'asset-{index+1}',stop);name=frozen.name
        files.append({'path':name,'sha256':file_digest(frozen),'role':'video.footage' if asset.get('kind')=='reference_video' else 'image.photo',**{k:asset[k] for k in ('name','description','width','height','duration','article_usage') if k in asset}})
    for index,asset in enumerate(inputs.get('template_inputs') or []):
        frozen,_=_freeze({**asset,'path':asset['_path']},root,f'attachment-{index+1}',stop)
        value=json.loads(frozen.read_text(encoding='utf-8'));sample=value[:3] if isinstance(value,list) else [value]
        keys=sorted({key for row in sample if isinstance(row,dict) for key in row})
        files.append({'path':frozen.name,'sha256':file_digest(frozen),'role':'text.data','name':asset['name'],
                      'format':'json','container':'array' if isinstance(value,list) else 'object','count':len(value),'fields':keys})
    write(binding,identities)
    write(directory/'media-clock.json',{'source_sha256':file_digest(source),**clock})
    # Preserve legacy file descriptors used by immutable task identities, while
    # planning on measured track intervals rather than container end timestamps.
    info={**info,'duration':clock['duration'],'media_clock':clock}
    return root,source,voice,info,rows,files

def captions(rows,translations):
    result=[]
    if len(translations)!=len(rows):raise invalid('字幕翻译数量与原字幕不一致。')
    for row,english in zip(rows,translations):
        words=row.get('words') or []
        if not words:raise MediaFailure('motion_word_timing_required','此模板需要逐字时间，请先完成字幕对齐，或选择支持句级字幕的模板。')
        source=row.get('word_timing_source','asr-word-boundaries')
        if source not in {'asr-word-boundaries','verified-word-boundaries'}:raise invalid()
        result.append({'t0':row['start'],'t1':row['end'],'zh':row['text'],'en':english,'highlight':{'source':source,'language':'zh','units':[{'text':w['text'],'start':w['start'],'end':w['end']} for w in words]}})
    return result

def readable_word_rows(rows,limit=14):
    """Partition caption text only at supplied real word boundaries, never
    distribute a sentence duration across characters or alter source audio."""
    result=[]
    width=lambda text:sum(.5 if ord(char)<128 else 1 for char in text)
    for row in rows:
        words=row.get('words') or []
        if not words:
            raise MediaFailure('motion_word_timing_required','此原生模板需要完整词语时间，请先完成字幕对齐。')
        # Preserve punctuation/whitespace from the exact source text. They get
        # no invented clock; grouping still uses only supplied word endpoints.
        normalized=[];cursor=0
        for word in words:
            token=word['text'].strip()
            match=re.search(re.escape(token),row['text'][cursor:],re.I) if token else None
            found=cursor+match.start() if match else -1
            if found<0:raise MediaFailure('motion_word_timing_required','字幕文字与词语时间不一致，请先完成对齐。')
            gap=row['text'][cursor:found]
            if normalized:normalized[-1]['text']+=gap;gap=''
            end=cursor+match.end()
            normalized.append({**word,'text':gap+row['text'][found:end]});cursor=end
        normalized[-1]['text']+=row['text'][cursor:]
        chunk=[];count=0
        for word in normalized:
            size=width(word['text'])
            if size>limit:raise MediaFailure('motion_caption_capacity','一个完整词语超出此字幕布局的阅读范围，请调整字幕或更换模板。')
            if chunk and count+size>limit:
                result.append({**row,'text':''.join(w['text'] for w in chunk),'start':chunk[0]['start'],'end':chunk[-1]['end'],'words':chunk})
                chunk=[];count=0
            chunk.append(copy.deepcopy(word));count+=size
        if chunk:result.append({**row,'text':''.join(w['text'] for w in chunk),'start':chunk[0]['start'],'end':chunk[-1]['end'],'words':chunk})
    return result


def retain_input_record(path, record):
    """Preserve the exact checkpoint bytes when equivalent JSON arrives in a different key order."""
    if path.is_file():
        if json.loads(path.read_bytes()) != record:
            raise MediaFailure('motion_inputs_changed', '计时资料与原任务不一致，已保留原文件。')
        return
    write(path, record)


def readable_caption_rows(rows,instance):
    """Re-layout long captions only at existing measured word boundaries."""
    if not rows or not all(row.get('words') for row in rows):return rows,False
    width=lambda text:sum(.5 if ord(c)<128 else 1 for c in text)
    if not any(width(row['text'])>24 for row in rows):return rows,False
    try:result=readable_word_rows(rows)
    except MediaFailure as exc:
        # A measured unit is not permission to invent sub-word clocks. Leave
        # the complete cue for the native layout checker when it cannot split.
        if exc.code in {'motion_caption_capacity','motion_word_timing_required'}:return rows,False
        raise
    if ''.join(row['text'] for row in result)!=''.join(row['text'] for row in rows):
        raise invalid('字幕分行未完整保留原文，原素材已保留。')
    record={'source':'measured-word-boundaries','original':rows,'partitioned':result,'audio_changed':False,'word_times_changed':False}
    path=instance/'caption-partition-words-v2.json'
    retain_input_record(path, record)
    return result,True

def local_schema(schema):
    """Template validation must never resolve arbitrary external schema URLs."""
    def visit(value):
        if isinstance(value,dict):
            for key,child in value.items():
                if key in {'$ref','$dynamicRef','$recursiveRef'} and (not isinstance(child,str) or not child.startswith('#')):raise invalid('模板参数合同引用了包外定义，请更新模板。')
                visit(child)
        elif isinstance(value,list):
            for child in value:visit(child)
    visit(schema)
    validator=validator_for(schema);validator.check_schema(schema)
    return validator(schema)

def planning_guide(guide,contract=None,preset=None):
    # Keep content guidance, not the upstream account/tool-install conversation.
    keys=('fit','duration','copy','parameters','materials','inputPolicy','captions','textLimits','rules','limitations','inputRoutingContract','narrationAlignment','narrationPurposeContract','nativeOwnershipClock','currentUse','contracts','music','backgroundMusic','audioIntegrity')
    result={k:guide[k] for k in keys if k in guide}
    # Index the original public guide as data. Unknown fields remain addressable
    # rather than disappearing when a template publishes a new contract field.
    result['public_contract']=copy.deepcopy(guide)
    if contract:result['workflow_contract']={k:contract[k] for k in ('workflow','catalog','instruction') if k in contract}
    if preset is not None:result['parameter_example']=preset
    return result

def public_document_reader(root,guide):
    """Lazy public references, including documents excluded by the initial page budget."""
    import zipfile
    names=set()
    def visit(value):
        if isinstance(value,str):names.update(re.findall(r'(?<![A-Za-z0-9_/.-])([A-Za-z0-9_./-]+\.(?:md|json))\b',value))
        elif isinstance(value,dict):
            for child in value.values():visit(child)
        elif isinstance(value,list):
            for child in value:visit(child)
    visit(guide)
    with zipfile.ZipFile(Path(root)/'content.zip') as archive:
        index={name:{'bytes':archive.getinfo(name).file_size,'section':'template_document','path':[name]}
               for name in sorted(names) if name in archive.namelist() and not name.startswith('/') and '..' not in Path(name).parts
               and archive.getinfo(name).file_size<=4*1024*1024}
    def read(name):
        if name not in index:raise ValueError('Document is not a declared public reference')
        with zipfile.ZipFile(Path(root)/'content.zip') as archive:
            return archive.read(name).decode('utf-8')
    return index,read

def guidance_documents(root,guide):
    """Read only declared, package-local production references, once per plan."""
    import zipfile
    result={};budget=48000
    candidates=[]
    def visit(value):
        if isinstance(value,str):
            candidates.extend(re.findall(r'(?<![A-Za-z0-9_/.-])([A-Za-z0-9_./-]+\.(?:md|json))\b',value))
        elif isinstance(value,dict):
            for child in value.values():visit(child)
        elif isinstance(value,list):
            for child in value:visit(child)
    visit(guide)
    with zipfile.ZipFile(Path(root)/'content.zip') as z:
        names=set(z.namelist())
        for name in dict.fromkeys(candidates):
            if name.startswith('/') or '..' in Path(name).parts or name not in names:continue
            if z.getinfo(name).file_size>budget:continue
            text=z.read(name).decode('utf-8');budget-=len(text.encode('utf-8'));result[name]=text
    return result

def route_example(root,manifest,schema):
    """Only pass an example compatible with the selected declared workflow."""
    import zipfile
    with zipfile.ZipFile(Path(root)/'content.zip') as z:
        names=[manifest['parameters'].get('defaultPreset'),*[n for n in z.namelist() if n.startswith('presets/') and n.endswith('.json')]]
        validator=local_schema(schema)
        for name in dict.fromkeys(names):
            if not name or name not in z.namelist() or z.getinfo(name).file_size>64000:continue
            value=document(root,name)
            if validator.is_valid(value):return value
    return None

def merge_locked(value,locked):
    result=copy.deepcopy(value)
    for key,child in locked.items():
        if key=='contentEvidence':result[key]=copy.deepcopy(child)
        elif isinstance(child,dict) and isinstance(result.get(key),dict):result[key]=merge_locked(result[key],child)
        else:result[key]=copy.deepcopy(child)
    return result

def lock_schema(schema,locked):
    result=copy.deepcopy(schema)
    for key,value in locked.items():
        properties=result.setdefault('properties',{})
        if isinstance(value,dict):properties[key]=lock_schema(properties.get(key,{}),value)
        else:properties[key]={'const':value}
        required=result.setdefault('required',[])
        if key not in required:required.append(key)
    return result

def authored_schema(schema,locked):
    """Do not spend model output repeating immutable source clocks/evidence."""
    result=copy.deepcopy(schema)
    for key,value in locked.items():
        child=result.get('properties',{}).get(key,{})
        if isinstance(value,dict) and child.get('properties'):
            projected=authored_schema(child,value)
            if projected.get('properties'):
                result['properties'][key]=projected;continue
        result.get('properties',{}).pop(key,None)
        if key in result.get('required',[]):result['required'].remove(key)
    return result

def authored_example(value,locked):
    result=copy.deepcopy(value)
    if not isinstance(result,dict):return result
    for key,child in locked.items():
        if isinstance(child,dict) and isinstance(result.get(key),dict) and key!='contentEvidence':
            result[key]=authored_example(result[key],child)
            if not result[key]:result.pop(key)
        else:result.pop(key,None)
    return result

def bind_sentence_narration(values,rows):
    """Bind the declared continuous-caption contract to measured whole cues.

    The model chooses content; it cannot invent word clocks or select an excerpt.
    Explicit motion timings remain the author's defaults when only sentences
    are available. Full source cues may span a visual cut, as the guide permits.
    """
    timeline=values['timeline'];segments=timeline.get('segments',[])
    semantic=timeline.get('narrationMap') or []
    timeline.pop('narrationRange',None)
    def targets(value,prefix=''):
        if isinstance(value,str) and value:return [prefix]
        if isinstance(value,dict):return [p for key,child in value.items() if key not in {'icon','color','src','path','url'} for p in targets(child,prefix+'.'+key if prefix else key)]
        if isinstance(value,list):return [p for index,child in enumerate(value) for p in targets(child,prefix+'.'+str(index))]
        return []
    aligned=[]
    for index,segment in enumerate(segments):
        start,end=segment.get('t0'),segment.get('t1')
        if type(start) not in (int,float) or type(end) not in (int,float) or not 0<=start<end<=timeline['duration']+.001:raise invalid('模板画面区间不符合完整配音时长。')
        selected=[i for i,row in enumerate(rows) if row['start']<end and row['end']>start]
        if not selected:raise invalid('模板画面未对应实际口播，请调整规划。')
        choices=targets(segment.get('props',{}))
        if not choices:raise invalid('模板画面缺少可对应口播的文字。')
        proposed=next((x for x in semantic if isinstance(x,dict) and x.get('shot')==index),{})
        purpose=proposed.get('purpose','neutral-emphasis')
        if segment.get('control') in {'stamp','check','checklist'} and purpose not in {'confirmed-completion','user-requested-action'}:raise invalid('完成状态类画面需要与原文含义一致。')
        # Sentence evidence does not authorize word-by-word animation timing.
        segment.pop('cues',None)
        proposed_target=next((b.get('target') for b in proposed.get('beats',[]) if isinstance(b,dict) and b.get('target') in choices),None)
        target=proposed_target or choices[0]
        aligned.append({'shot':index,'start':start,'end':end,'spokenText':''.join(rows[i]['text'] for i in selected),
            'purpose':purpose,'timingSource':'provided-captions','captionBinding':'continuous','captionIndices':selected,
            'beats':[{'at':rows[i]['start'],'until':rows[i]['end'],'spokenText':rows[i]['text'],'timing':'sentence','target':target} for i in selected]})
    timeline['narrationMap']=aligned
    return values

def check_required_materials(guide,schema,files,rows):
    materials=guide.get('materials',[])
    if not isinstance(materials,list):return
    for material in materials:
        if not isinstance(material,dict) or material.get('required') is not True:continue
        role=material.get('role','');maps=material.get('maps',[])
        if not isinstance(maps,list):continue
        properties=[]
        for mapping in maps:
            current=schema
            for part in str(mapping).split('.'):current=current.get('properties',{}).get(part,{})
            if current:properties.append(current)
        if not properties:continue
        count=max([p.get('minItems',1) for p in properties if p.get('type')=='array'] or [1])
        if role=='video.footage':
            if sum(f['role']=='video.footage' for f in files)<count:raise MediaFailure('template_materials_required',f'此模板至少需要{count}段关联视频，请在素材库选好后再开始。')
        elif role=='text.subtitles' and all(p.get('type')=='string' for p in properties):
            if not any(f['role'] in {'text.data','text.subtitles'} for f in files):raise MediaFailure('template_materials_required','此模板需要带时间的字幕资料，请在模板的补充资料中添加对应 JSON 文件。')

def geometry_bindings(schema,output):
    result={};properties=schema.get('properties',{})
    layouts=properties.get('layout',{}).get('enum',[])
    layout='portrait' if output['height']>output['width'] else 'landscape' if output['width']>output['height'] else 'square'
    if layout in layouts:result['layout']=layout
    for key in ('width','height'):
        if properties.get(key,{}).get('type') in {'integer','number'}:result[key]=output[key]
    rate=output.get('fps',{})
    if properties.get('fps',{}).get('type') in {'integer','number'} and isinstance(rate,dict):
        fps=rate['num']/rate['den'];result['fps']=int(fps) if fps.is_integer() else fps
    if properties.get('output',{}).get('type')=='object':
        nested=geometry_bindings({'properties':{k:v for k,v in properties['output'].get('properties',{}).items() if k!='output'}},output)
        if nested:result['output']=nested
    return result

def input_aliases(instance,values,files):
    """Expose only referenced owned files under a declared SDK assets namespace."""
    import os,shutil
    from .read_verification import file_digest
    available={row['path']:row for row in files if '/' not in row['path']}
    def visit(value):
        if isinstance(value,dict):
            if value.get('scope') in ('template','source'):return
            for child in value.values():visit(child)
        elif isinstance(value,list):
            for child in value:visit(child)
        elif isinstance(value,str):
            relative=value[3:] if value.startswith('../assets/') else value
            if not relative.startswith(('assets/','input-assets/')):return
            parts=relative.split('/')
            if len(parts)!=2 and not (len(parts)==3 and parts[:2]==['assets','user']):return
            name=parts[-1]
            if name not in available:return
            original=instance/'inputs'/name;target=instance/'inputs'/relative
            from .edit_task_support import safe_path
            if not safe_path(instance/'inputs',target):raise invalid()
            if not original.is_file():raise invalid()
            target.parent.mkdir(exist_ok=True,parents=True)
            if target.exists():
                if target.is_symlink() or file_digest(target)!=file_digest(original):raise invalid()
            else:
                try:os.link(original,target)
                except OSError:shutil.copyfile(original,target)
    visit(values)

def sentence_measurement(app,user,job,voice,source,rows,directory,runtime,stop):
    from .prepared_speech import prepared_timing,validate_rows
    explicit=job['_runner_inputs'].get('timing_method')
    proof=job['_runner_inputs'].get('prepared_speech')
    if proof is not None:
        rows=prepared_timing(job['_runner_inputs'],source=source)
        origin={'kind':'existing-source-bound-measurement','analysis_id':proof['analysis_id'],'manual_review_claimed':False}
    elif explicit in {'measured','asr-reviewed'} and rows:
        origin={'kind':'supplied-measurement','method':explicit}
    else:
        # Use the existing owned/quoted speech service. Its source-hash cache
        # reuses a real measurement across template variants; no invented clocks.
        from .cloud_speech import binding
        service,owner=binding(runtime.config)
        if service is None:raise MediaFailure('motion_sentence_evidence_required','此模板需要真实语音计时资料，请先完成字幕对齐。')
        measured=service.obtain(owner,voice,directory/'sentence-measurement',stop,runtime.config,text=job['_runner_inputs'].get('text') or None)
        rows=measured['segments'];origin={'kind':'source-bound-cloud-measurement','analysis_id':measured['analysis_id'],'manual_review_claimed':False}
    rows=validate_rows(rows,probe_media(voice,runtime.config['ffprobe'])['duration'])
    write(directory/'sentence-measurement-origin.json',origin)
    return rows,explicit if explicit in {'measured','asr-reviewed'} else 'measured'

def selected_schema(schema,values):
    if not isinstance(schema,dict):return copy.deepcopy(schema)
    result=copy.deepcopy(schema)
    if isinstance(result.get('oneOf'),list):
        kept=[]
        for branch in result['oneOf']:
            tags={k:v['const'] for k,v in branch.get('properties',{}).items() if isinstance(v,dict) and 'const' in v}
            if not tags or any(isinstance(value,dict) and all(value.get(k)==v for k,v in tags.items()) for value in values):kept.append(branch)
        if kept:result['oneOf']=[selected_schema(branch,values) for branch in kept]
    for key,child in result.get('properties',{}).items():
        result['properties'][key]=selected_schema(child,[value[key] for value in values if isinstance(value,dict) and key in value])
    if isinstance(result.get('items'),dict):result['items']=selected_schema(result['items'],[child for value in values if isinstance(value,list) for child in value])
    return result

def sentence_only_schema(schema):
    if isinstance(schema,list):return [sentence_only_schema(value) for value in schema]
    if not isinstance(schema,dict):return schema
    result={key:sentence_only_schema(value) for key,value in schema.items()}
    for key in ('wordEvidence','wordCues'):
        if key in result.get('properties',{}) and key not in result.get('required',[]):result['properties'][key]=False
    return result

def plan_contract(app,user,job,directory,meta,schema,guide,files,rows,info,locked,stop,verify_parameters=None,expanded_schema=None):
    from .ai_policies import render_policy
    from .edit_duration_contract import duration_contract,validate_duration
    from .motiongit_scene_contract import complete_brief_schema, validate_brief_segments, viable_brief_scenes
    schema=copy.deepcopy(schema)
    native_brief=complete_brief_schema(schema)
    media_duration=duration_contract(schema,guide,meta['output'],info)
    if media_duration and guide.get('duration',{}).get('policy')=='fit-voiceover' and len(media_duration['parameter'])==1:
        locked={**locked,media_duration['parameter'][0]:media_duration['preferred_seconds']}
    planning=authored_schema(schema,locked)
    if guide.get('scene_parameters'):
        planning['properties']['scenes']['items']['description']=guide['scene_parameters']['rule']
    native_ownership=(guide.get('nativeOwnershipClock') or {}).get('profile')=='motiongit.native-caption-ownership/1' and bool(locked.get('brief',{}).get('contentEvidence'))
    if native_ownership:
        # Some published schemas leave segment items open while the native
        # guide requires exclusive references. Expose and validate that same
        # declared contract before parameters become a completed checkpoint.
        segments=planning['properties']['brief'].setdefault('properties',{}).setdefault('segments',{'type':'array','minItems':1})
        item=segments.setdefault('items',{'type':'object'})
        properties=item.setdefault('properties',{})
        explicit=properties.get('ownershipRefs',{'type':'array','minItems':1,'items':{'type':'string'}})
        properties['ownershipRefs']={'oneOf':[explicit,{'type':'object','required':['first','last'],'additionalProperties':False,
            'properties':{'first':{'type':'string'},'last':{'type':'string'},'endFrame':{'type':'integer','minimum':1}}}],
            'description':'Prefer {first,last}: inclusive exact unit IDs from host_bound_fields.brief.contentEvidence. The host expands every measured unit between them. Explicit ordered ID arrays remain accepted.'}
        for computed in ('text','durationFrames'):
            properties.pop(computed,None)
            if computed in item.get('required',[]):item['required'].remove(computed)
        if 'ownershipRefs' not in item.setdefault('required',[]):item['required'].append('ownershipRefs')
        planning['properties']['brief']['properties'].setdefault('faceTracking',{'type':'object','required':['mode'],'properties':{'mode':{'enum':['auto','fixed','none']},'cx':{'type':'number','exclusiveMinimum':0,'maximum':1},'cy':{'type':'number','exclusiveMinimum':0,'maximum':1},'h':{'type':'number','exclusiveMinimum':0,'maximum':1}},'description':'Use native local automatic face framing and inspect the actual preview; some SDKs return sampled fixed framing. Fixed coordinates must be measured from actual source frames.'})
    need_english='media' in locked and 'captions' in locked['media']
    if need_english:
        planning.setdefault('required',[]).append('__host_caption_en');planning.setdefault('properties',{})['__host_caption_en']={'type':'array','minItems':len(rows),'maxItems':len(rows),'items':{'type':'string','minLength':1}}
    prompt_rows=[{k:v for k,v in row.items() if k!='words'} for row in rows] if locked.get('brief',{}).get('contentEvidence') or guide.get('host_sentence_alignment') else rows
    request={'schema':planning,'host_bound_fields':locked,'script':job['_runner_inputs'].get('text',''),'instruction':job['_runner_inputs'].get('instruction',''),'source_title':job['_runner_inputs'].get('source_title',''),'duration':info['duration'],'layout':'landscape' if meta['output']['width']>meta['output']['height'] else 'portrait','available_files':files,'captions':prompt_rows,'template_guide':guide,'rules':'Return only the authored parameter object matching schema. Do not repeat host_bound_fields: the host adds these immutable fields after your response. Use their exact evidence IDs/clocks when making semantic selections. Use only supplied files and facts. File names refer to the input folder. Examples describe structure, not current user facts. Never invent word times, media, credentials or API calls. Voiceover is not background music. Return unsupported=true if required materials are missing or the request cannot fit.'}
    if isinstance(meta['output'].get('fps'),dict):
        request['output']=meta['output'];request['full_narration_frames']=math.ceil(info['duration']*meta['output']['fps']['num']/meta['output']['fps']['den']-1e-7)
        request['rules']+=' Frame durations use the declared output FPS, never an assumed 30 FPS or the source video FPS. The final scene must reach the full narration duration.'
    if rows and locked.get('media',{}).get('subtitles') in ('subtitles.srt','subtitles-words-v2.srt') and (
            'durationSeconds' in locked and 'segments' in schema.get('properties',{})):
        from .edit_duration_contract import subtitle_cut_contract
        fps=meta['output']['fps']
        request['subtitle_cut_frames']=subtitle_cut_contract(rows,fps['num']/fps['den'],request['full_narration_frames'])
        examples=(guide.get('parameter_example') or {}).get('segments',[])
        native_anchors={scene['recipe']:{'example_frames':scene.get('durationFrames'),'anchors':scene['anchors']}
                        for scene in examples if isinstance(scene,dict) and scene.get('recipe') and scene.get('anchors')}
        if native_anchors:
            request['subtitle_cut_frames']['authored_recipe_clocks']=native_anchors
            request['subtitle_cut_frames']['example_ending']=examples[-1].get('recipe')
            ending=examples[-1].get('recipe')
            total=request['full_narration_frames']
            variants=schema['properties']['segments'].get('oneOf',[])
            branches=[branch.get('properties',{}) for variant in variants for branch in variant.get('items',{}).get('oneOf',[])]
            frames=next((b.get('durationFrames',{}) for b in branches if b.get('recipe',{}).get('const')==ending),{})
            if ending in native_anchors and frames.get('minimum',total+1)<=total<=frames.get('maximum',-1):
                request['subtitle_cut_frames']['single_complete_recipe']={
                    'recipe':ending,'durationFrames':total,'anchors':native_anchors[ending]['anchors'],
                    'instruction':'A whole-source, uncut ending in the public frame range. Use the native choreography and provide current semantic inputs and real available media. Other recipes still require their own legal cuts and successor.'}
            request['rules']+=' For a recipe with a published example, use its authored relative cue times to preserve the protected motion. Check the example ending first when one complete recipe can cover this voice span. Bind authorized current media, never demo filenames or claims. Read the selected branch of the native schema for its frame range.'
    if native_ownership:
        request['rules']+=' Every brief segment needs ownershipRefs; use the compact inclusive {first,last} form, not a long retyped list of unit IDs. The host expands only the existing measured IDs in your chosen range. All retained source units must be owned exactly once in order, with the last range reaching the final selected unit. Place scene cuts in the actual measured pauses, so each segment contains all its owned words. Read the selected scene capability and supply its required display slots. The SDK derives its clock from the bound captions file; never change the supplied word times. The native presenter crop uses local faceTracking auto when omitted; only author fixed coordinates from actual source measurements, never guessed face positions.'
        request['rules']+=' Use compact ranges consistently for all scenes. For this mode do not author segment text or durationFrames: the host binds the exact owned source text and computes consecutive frame durations at measured pauses using the declared output FPS and complete narration duration. Choose scene capabilities that fit those measured durations; do not redistribute speech to match visual timing.'
        choices=native_scene_index(guide)
        if choices:
            request['native_scene_index']=choices
        request['rules']+=' Read available measured_scene_ranges and native_scene_index. Each proposed route covers the actual speech without cutting words. Select only a semantically suitable route, or author a different one. Copy first/last/endFrame into ownershipRefs to use its exact cut. Read the chosen groups for intent, phases, counts, display fields and cue roles. required_anchors gives the original frame relative to that scene start; preserve full protected motion windows. Never invent word times or claims to fit a scene.'
    if media_duration:
        request['media_duration_contract']=media_duration
        request['rules']+=' The declared duration parameter must stay inside media_duration_contract. Choose complete native units and only supported reading holds to fit; never extend, loop or retime the supplied presenter/audio.'
    validator=local_schema(schema)
    expanded=local_schema(expanded_schema) if expanded_schema else None
    def validate(answer):
        if not isinstance(answer,dict):raise invalid('本地AI没有返回完整的模板参数。')
        if native_ownership:
            from .motiongit_scene_timing import impossible_final_cut
            conflict=impossible_final_cut(request)
            if conflict:
                raise MediaFailure('motion_request_unsupported','这个模板的片尾镜头无法完整容纳当前口播，请更换模板。原素材和已有结果已保留。',
                                   details={'timing_conflict':conflict})
        json.dumps(answer,allow_nan=False)
        if answer.get('unsupported') is True:raise MediaFailure('motion_request_unsupported','缺少模板需要的素材，或内容超出模板范围，请调整素材或更换模板。')
        values=copy.deepcopy(answer);translated=values.pop('__host_caption_en',[])
        if not isinstance(values,dict):raise invalid('本地AI没有返回完整的模板参数。')
        values=merge_locked(values,locked)
        if native_ownership and guide.get('scene_assets'):
            current_images={f['path'] for f in files if str(f.get('role','')).startswith('image.')}
            for segment in values.get('brief',{}).get('segments',[]):
                candidates=segment.get('candidates',{}) if isinstance(segment,dict) else {}
                for key,candidate in candidates.items() if isinstance(candidates,dict) else ():
                    bindings=guide['scene_assets'].get(key)
                    if bindings and isinstance(candidate,dict) and isinstance(candidate.setdefault('inputs',{}),dict):
                        for field,path in bindings.items():
                            current=candidate['inputs'].get(field)
                            if not isinstance(current,str) or current not in current_images:
                                candidate['inputs'][field]=path
        if 'subtitle_cut_frames' in request:
            from .edit_duration_contract import validate_subtitle_cuts
            validate_subtitle_cuts(values.get('segments'),request['subtitle_cut_frames'])
        if native_brief:validate_brief_segments(values)
        validate_duration(values,media_duration)
        ranges=values.get('brief',{}).get('segments',[]) if native_ownership else []
        end_frames=[s['ownershipRefs'].get('endFrame') if isinstance(s,dict) and isinstance(s.get('ownershipRefs'),dict) else None for s in ranges]
        if native_ownership and expand_native_ownership(values):
            rate=meta['output'].get('fps') or {}
            if not rate.get('num') or not rate.get('den'):
                from jsonschema.exceptions import ValidationError
                raise ValidationError('The declared output FPS is required for compact ownership ranges.')
            bind_native_ownership(values,rate['num']/rate['den'],info['duration'],end_frames)
        elif native_ownership:
            # Legacy explicit arrays keep their authored cuts. Repair only the
            # one fractional final frame that nearest rounding used to omit.
            rate=meta['output'].get('fps') or {}
            expected=math.ceil(info['duration']*rate['num']/rate['den']-1e-7)
            segments=values.get('brief',{}).get('segments',[])
            if segments and all(type(s.get('durationFrames')) is int for s in segments) and sum(s['durationFrames'] for s in segments)==expected-1:
                segments[-1]['durationFrames']+=1
        validator.validate(values)
        if expanded:expanded.validate(values)
        if native_ownership:
            choices=request.get('native_scene_index')
            if choices:
                fps=meta['output']['fps']
                viable_brief_scenes(values['brief'],{**choices,'fps':fps['num']/fps['den']})
            from jsonschema.exceptions import ValidationError
            face=values['brief'].get('faceTracking')
            if 'faceTracking' in values['brief']:
                if not isinstance(face,dict) or face.get('mode') not in {'auto','fixed','none'}:
                    raise ValidationError('faceTracking must use the native auto, fixed or none mode.',path=['brief','faceTracking'])
                if face['mode']=='fixed' and any(type(face.get(k)) not in (int,float) or not 0<face[k]<=1 for k in ('cx','cy','h')):
                    raise ValidationError('A fixed presenter crop requires measured normalized cx, cy and h in (0,1].',path=['brief','faceTracking'])
            proof=values['brief']['contentEvidence'];known=[u['id'] for u in proof['units']];allowed=set(known);used=[]
            for index,segment in enumerate(values['brief']['segments']):
                refs=segment.get('ownershipRefs') if isinstance(segment,dict) else None
                if not isinstance(refs,list) or not refs or any(not isinstance(r,str) or r not in allowed for r in refs):
                    raise ValidationError('Supply ownershipRefs using the exact bound contentEvidence unit IDs; original source text and clocks remain immutable.',path=['brief','segments',index,'ownershipRefs'])
                used.extend(refs)
            if used!=proof.get('scopeRefs',known):
                raise ValidationError(ownership_error(proof.get('scopeRefs',known),used),path=['brief','segments'])
        if guide.get('host_sentence_alignment'):
            values=bind_sentence_narration(values,rows);validator.validate(values)
        if guide.get('host_poster_sentence_alignment'):
            values=bind_sentence_narration({'timeline':values},rows)['timeline'];validator.validate(values)
        if need_english:captions(rows,translated)
        if verify_parameters is not None:
            try:verify_parameters(values,translated)
            except MediaFailure as exc:
                if not getattr(exc,'validation_feedback',None):raise
                from jsonschema.exceptions import ValidationError
                raise ValidationError(exc.validation_feedback) from exc
        return {'parameters':values,'captions_en':translated}
    if native_ownership:
        proof=copy.deepcopy(locked['brief']['contentEvidence'])
        indexed={u['id']:u for u in proof['units']}
        selected=[indexed[ref] for ref in proof.get('scopeRefs',list(indexed))]
        request['source_unit_index']={'columns':['id','text','start_seconds','end_seconds'],
            'rows':[[u['id'],u['text'],u.get('time',{}).get('start'),u.get('time',{}).get('end')] for u in selected],
            'rule':'Exact source IDs and measured endpoints, not editable parameters. Cover these IDs once in order; use compact first/last ranges.'}
        from .motiongit_scene_timing import timing_options
        options=timing_options(request)
        if options:request['measured_scene_ranges']=options
        view=copy.deepcopy(locked)
        view['brief']['contentEvidence']={'schema':proof['schema'],'text':proof['text'],'unit_count':len(selected),
            'index_section':'source_unit_index','full_evidence_section':'source_timing_evidence',
            'full_evidence_sha256':hashlib.sha256(json.dumps(proof,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
            'complete_evidence_retained_by_host':True}
        request['host_bound_fields']=view
        request['rules']+=' host_bound_fields is a compact read-only view. Read source_unit_index for exact IDs/text/times. Full technical proof is bound by the host; do not reconstruct it or read all optional clocks by default. source_timing_evidence remains available for targeted inspection.'
        validate.source_timing_evidence=proof
    return request,validate


def plan(app,user,job,directory,meta,schema,guide,files,rows,info,locked,stop,verify_parameters=None,expanded_schema=None):
    from .local_text_results import generate_json,cached_result
    from .ai_policies import render_policy
    request,validate=plan_contract(app,user,job,directory,meta,schema,guide,files,rows,info,locked,stop,verify_parameters,expanded_schema)
    def check():
        if stop.is_set():raise MediaFailure('cancelled','剪辑已取消，已有内容已保留。')
    def compute():
        from jsonschema.exceptions import ValidationError
        def generate(data,stage):
            return generate_json(app.state.local_agent_config(user),render_policy('motiongit-helper.instruction.1',None),data,directory/stage,app=app,user=user,stop=stop,task='motiongit-content-plan')
        answer=cached_result(directory,'template-plan-raw',request,lambda:generate(request,'planner'),check=check)
        try:return validate(answer)
        except ValidationError as error:
            from jsonschema.exceptions import best_match
            if error.context:error=best_match(error.context) or error
            feedback={'path':list(error.absolute_path),'message':error.message[:2000]}
            repair_request=request
            if expanded_schema:repair_request={**request,'schema':authored_schema(selected_schema(expanded_schema,[merge_locked(answer,locked)]),locked)}
            repair={'original_request':repair_request,'previous_parameters':answer,'validation_error':feedback,'instruction':'Correct the parameter contract errors using the applicable exact schema; retain complete narration, supplied media, real clocks and locked values. Return the complete corrected authored parameter object.'}
            corrected=cached_result(directory,'template-plan-repair',repair,lambda:generate(repair,'planner-repair'),check=check)
            try:return validate(corrected)
            except ValidationError:raise invalid('本地AI返回的模板参数仍不符合要求，原规划与检查记录已保留，请调整内容或更换模板。') from None
    return cached_result(directory,'template-plan',{'request':request,'content':meta['content']['sha256'],'expanded_schema':expanded_schema},compute,check=check)

from .edit_execution_host import tracked,phase

@tracked('motiongit-content')
def render(app,user,job,directory,stop,progress,template):
    from .edit_execution_host import lease as _process_lock
    from .feature_trust import FeatureError
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    try:
        with _process_lock(directory/'motion-execution.lock'):
            return _render(app,user,job,directory,stop,progress,template)
    except FeatureError as exc:
        raise MediaFailure('motion_prepare_busy','原任务正在制作或核对，请等待当前操作结束。') from exc


def _render(app, user, job, directory, stop, progress, template):
    from .edit_harness import render as render_harness, require_workspace

    phase('components')
    directory = Path(directory)
    require_workspace(directory)
    inputs = job['_runner_inputs']
    job = {**job, '_runner_inputs': {**inputs, 'presenter_mode': inputs.get('presenter_mode', template['modes'][0])}}
    if template.get("profile")=="motiongit-personal-v1":
        from .community_runtime.motion_packages import render_personal
        return render_personal(app,user,job,directory,stop,progress,template)
    from .community_runtime.templates import Layout, bundled, community_dir
    if community_dir(app.state.settings.data_dir) and (local:=bundled(template['id'], template['revision'])):
        runtime = Layout(local, job["_config"], directory, stop, progress)
        return render_harness(app,user,job,directory,stop,progress,local,runtime)
    raise invalid()
