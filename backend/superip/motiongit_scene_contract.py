"""Early parameter checks for declared native briefs and canvas scene engines."""
import hashlib
import json
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from uuid import uuid4
import zipfile

from .media_runner import MediaFailure, run_command
from .motiongit_helper import write

CANVAS_ENGINE = 'ai-office-kit-canvas'


def declared_scene_assets(groups, preset):
    """Only bind a relative asset declared by the slot and used by the shipped candidate."""
    candidates={}
    for segment in (preset.get('brief') or {}).get('segments',[]):
        if isinstance(segment,dict):
            for scene,row in (segment.get('candidates') or {}).items():
                if isinstance(row,dict):candidates.setdefault(scene,[]).append(row.get('inputs',{}))
    result={}
    for group in groups if isinstance(groups,list) else []:
        if not isinstance(group,dict):continue
        key=group.get('id')
        for field in group.get('slots',[]):
            if not isinstance(field,dict) or field.get('type')!='image' or not field.get('required'):continue
            name,path=field.get('inputPath'),field.get('sourceAsset')
            if not isinstance(name,str) or not name.isidentifier() or not isinstance(path,str):continue
            parts=PurePosixPath(path)
            if not path.startswith('assets/') or '..' in parts.parts or ':' in path or '\\' in path:continue
            if any(isinstance(v,dict) and v.get(name)==path for v in candidates.get(key,[])):
                result.setdefault(key,{})[name]=path
    return result

def scene_cue_clocks(groups, fps):
    """Only project declared native animation times. Speech timings remain separate."""
    import math
    result={}
    for group in groups if isinstance(groups,list) else []:
        if not isinstance(group,dict) or not isinstance(group.get('id'),str):continue
        start=(group.get('source') or {}).get('start')
        if type(start) not in (float,int) or not math.isfinite(start):continue
        cues=[]
        for cue in group.get('cues',[]):
            if not isinstance(cue,dict) or not cue.get('required') or not isinstance(cue.get('id'),str):continue
            at=cue.get('at')
            if type(at) in (float,int) and math.isfinite(at) and at>=start:
                cues.append({'cue':cue['id'],'nativeFrame':math.floor((at-start)*fps+.5)})
        if cues:result[group['id']]=cues
    return result


def viable_brief_scenes(brief,index):
    """Filter only definite incompatibilities; native planning has final say."""
    from jsonschema.exceptions import ValidationError
    groups=(index or {}).get('choices',[])
    if not groups:
        return
    for n,segment in enumerate(brief['segments']):
        blocked=[]
        for group in groups:
            key=group['id']
            interpretations=segment.get('candidateInterpretations',{})
            if not isinstance(interpretations,dict):
                raise ValidationError('candidateInterpretations must be an object',
                                      path=['brief','segments',n,'candidateInterpretations'])
            override=interpretations.get(key,{})
            intent=override.get('intent',segment.get('intent')) if isinstance(override,dict) else None
            if group.get('style') and brief.get('allowedStyles') and group['style'] not in brief['allowedStyles']:
                blocked.append((key,'style'));continue
            if group.get('intents') and intent and intent not in group['intents']:
                blocked.append((key,'intent'));continue
            duration=group.get('duration') or {}
            frames=segment.get('durationFrames')
            minimum=duration.get('minFrames')
            if type(frames) is int and type(minimum) is int and frames<minimum:
                blocked.append((key,f'needs {minimum} frames, got {frames}'));continue
            seconds=duration.get('sourceSeconds')
            fps=index.get('fps')
            if type(frames) is int and seconds and fps:
                natural=round(seconds*fps)
                maximum=natural if group.get('continuous_motion') else (
                    natural+duration['maxHoldFrames'] if type(duration.get('maxHoldFrames')) is int else None)
                if maximum is not None and frames>maximum:
                    blocked.append((key,f'fits at most {maximum} frames, got {frames}'));continue
            required=group.get('requiredPhases') or []
            phases=iter(override.get('phases',segment.get('phases',[])) or []) if isinstance(override,dict) else iter(())
            if any(phase not in phases for phase in required):
                blocked.append((key,'requires phases '+', '.join(required)));continue
            counts=override.get('counts',segment.get('counts',{})) if isinstance(override,dict) else {}
            count_error=None
            for name,limits in (group.get('counts') or {}).items():
                if not isinstance(limits,dict):continue
                value=counts.get(name) if isinstance(counts,dict) else None
                if type(value) is not int or not limits.get('min',0)<=value<=limits.get('max',float('inf')):
                    count_error=f'{name} count must meet {limits}'
                    break
            if count_error:
                blocked.append((key,count_error));continue
            break
        else:
            raise ValidationError('No declared scene accepts this segment. '
                                  'Choose a documented intent, count and duration together, or split at a measured pause. '
                                  + ', '.join(f'{k}: {why}' for k,why in blocked[:16]),
                                  path=['brief','segments',n,'intent'])


def complete_brief_schema(schema):
    """The native adu-auto-brief planner consumes nonblank id, intent and text.

    Text can be host-derived from ownership ranges; its check stays in the planner.
    """
    brief = schema.get('properties', {}).get('brief', {})
    props = brief.get('properties', {})
    if props.get('schema', {}).get('const') != 'adu-auto-brief/1':
        return
    segments = props.get('segments', {})
    if segments.get('type') != 'array':
        return
    item = segments.setdefault('items', {'type': 'object'})
    for field in ('id', 'intent'):
        rule = item.setdefault('properties', {}).setdefault(field, {})
        rule.setdefault('type','string')
        rule.setdefault('pattern',r'\S')
        if field not in item.setdefault('required', []):
            item['required'].append(field)
    return True


def validate_brief_segments(values):
    """Name the affected segment and all missing authored fields in one repair."""
    from jsonschema.exceptions import ValidationError
    brief = values.get('brief')
    if not isinstance(brief, dict) or not isinstance(brief.get('segments'), list):
        return
    for index, segment in enumerate(brief['segments']):
        if not isinstance(segment, dict):
            continue  # The normal schema reports the object type.
        missing = [field for field in ('id','intent') if not isinstance(segment.get(field), str)
                   or not segment[field].strip()]
        if missing:
            reason = f"brief.segments[{index}] requires nonblank " + " and ".join(missing)
            raise ValidationError(reason, path=['brief','segments',index,missing[0]])


def canvas_contract(spec, schema):
    if spec.get('engine') != CANVAS_ENGINE:
        return None
    mapping = schema.get('properties', {}).get('sentenceTypeMap', {}).get('additionalProperties')
    types = mapping.get('enum') if isinstance(mapping, dict) else None
    if not isinstance(types, list) or not types or not all(isinstance(name, str) and name for name in types):
        raise MediaFailure('motion_content_invalid', '模板缺少可核对的原生镜头清单。')
    return {'native_types': types,
            'rule': 'Use a native type directly, or set sentenceTypeMap[alias] to a native type. '
                    'Supply the fields consumed by the mapped scene. For light_type and dark_title_cups '
                    'supply title, numeric typeStart and positive cps. The host checks the actual scene and sound events.'}


def validate_canvas(runtime, values, contract):
    if not contract:
        return
    identity = hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    if getattr(runtime, '_checked_canvas_parameters', None) == identity:
        return
    entry = PurePosixPath(runtime.meta['runtime']['entry'])
    with zipfile.ZipFile(runtime.root/'content.zip') as archive:
        resources = {name: archive.read(name).decode('utf-8') for name in archive.namelist()
                     if PurePosixPath(name).parent == entry.parent and
                     (name == str(entry) or name.endswith('.js'))}
    stem = runtime.work/('scene-check-' + uuid4().hex)
    receipt = stem.with_suffix('.result.json')
    with TemporaryDirectory(dir=runtime.helper.cwd, prefix='scene-contract-') as scratch:
        cfg = Path(scratch)/'request.json'
        write(cfg, {'entry': str(entry), 'resources': resources, 'parameters': values,
                    'profile': str(Path(scratch)/'browser-profile'),
                    'nativeTypes': contract['native_types'], 'receipt': str(receipt),
                    'playwright': str(runtime.playwright_module), 'browser': str(runtime.helper.browser)})
        run_command([str(runtime.helper.node), str(Path(__file__).with_name('motiongit_scene_check.cjs')), str(cfg)],
                    cwd=runtime.helper.cwd, env=runtime.env, log=stem.with_suffix('.log'),
                    stop=runtime.stop, timeout=90, owned_tree=True)
    result = json.loads(receipt.read_text(encoding='utf-8'))
    if not result['ok']:
        if result.get('contractMismatch'):
            raise MediaFailure('motion_content_invalid', '模板声明的镜头清单与实际渲染器不一致。')
        raise MediaFailure('motion_parameters_invalid', '剪辑方案需要调整，原素材已保留。',
                           details={'validation': result['reason'], 'path': result['path'], 'tool': 'submit_parameters'})
    runtime._checked_canvas_parameters = identity
