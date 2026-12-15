"""Bind declared presenter inputs to the frozen source, never to example media.

Shapes come from the package's public schema/material contract, not template IDs.
V1 jobs retain their original behavior; only capability-v2 jobs opt into this binder.
"""
from __future__ import annotations
import copy
import json
import math
from pathlib import Path

from .media_runner import MediaFailure, run_command
from .read_verification import file_digest
from .motiongit_helper import write


def properties(schema):
    if not isinstance(schema,dict):return {}
    result = dict(schema.get('properties', {}))
    for key in ('oneOf', 'anyOf', 'allOf'):
        for branch in schema.get(key, []):
            result.update(properties(branch))
    return result


def input_kind(schema, guide):
    """An unrelated presenter name string is not a video contract."""
    materials = guide.get('materials', [])
    if not isinstance(materials,list):return None
    declared = any(isinstance(row, dict) and row.get('role') == 'video.presenter'
                   for row in materials)
    if not declared:
        return None
    p = properties(schema)
    media = properties(p.get('media', {}))
    if {'talk', 'captions'} <= media.keys():
        return 'talk-captions'
    if {'talk', 'subtitles'} <= media.keys():
        return 'talk-subtitles'
    if {'presenter', 'voice'} <= media.keys():
        return 'media-presenter'
    presenter = p.get('presenter', {})
    fields = properties(presenter)
    if 'videos' in properties(p.get('presentation', {})) and 'source' in properties(p.get('narration', {})):
        return 'editorial-video'
    if 'source' in fields:
        return 'scoped-source'
    if 'circle' in fields and 'introEnd' in fields:
        return 'intro-circle'
    if 'path' in fields and 'mode' in fields:
        return 'file-mode'
    if presenter.get('type') == 'string':
        return 'path'
    if 'video' in properties(p.get('speaker', {})):
        return 'speaker-video'
    if 'framePattern' in properties(p.get('host', {})):
        return 'frame-sequence'
    return None


def frame_sequence(runtime, instance, source, duration, fps, contain_canvas=False):
    """Small, reusable derivatives; incomplete attempts never replace accepted files."""
    from .edit_media_clock import probe,frame_grid
    clock=probe(source,runtime.config.get('ffprobe') or 'ffprobe')
    grid=frame_grid(clock,duration,fps)
    count=grid['frames']
    identity = {'source': file_digest(source), 'duration': duration, 'fps': fps, 'max_edge': 640, 'contain_canvas':contain_canvas,'clock_contract':2}
    receipt = instance / 'presenter-frames.json'
    if receipt.is_file():
        saved = json.loads(receipt.read_text(encoding='utf-8'))
        if saved.get('identity') == identity and all(
            (instance / row['path']).is_file() and file_digest(instance / row['path']) == row['sha256']
            for row in saved.get('files', [])
        ) and len(saved.get('files', [])) == count:
            return saved
    import uuid
    folder = instance / 'inputs' / ('presenter-frames-' + uuid.uuid4().hex[:10])
    folder.mkdir(parents=True)
    fit='scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2:color=black@0,format=rgba' if contain_canvas else 'scale=640:640:force_original_aspect_ratio=decrease'
    run_command([runtime.config['ffmpeg'], '-v', 'error', '-n', '-i', str(source),
                 '-t', str(grid['output_duration']), '-an', '-vf', f'setpts=PTS-STARTPTS+{grid["video_offset_seconds"]}/TB,fps={fps}:start_time=0,tpad=stop_mode=clone:stop_duration={grid["max_tail_hold_seconds"]},' + fit,
                 '-frames:v', str(count), str(folder / '%05d.png')],
                cwd=instance, env=runtime.env, log=folder / 'extract.log', stop=runtime.stop,
                timeout=1800, owned_tree=True)
    files = sorted(folder.glob('*.png'))
    if len(files) != count:
        raise MediaFailure('motion_presenter_frames', '人物画面准备未达到已核对的帧数，原素材和结果已保留。',details={'expected_frames':count,'actual_frames':len(files),'clock':grid})
    if receipt.exists():
        receipt.rename(receipt.with_name(receipt.name+'.preserved-'+uuid.uuid4().hex[:10]))
    saved = {'identity': identity, 'clock':grid, 'pattern': folder.as_uri() + '/%05d.png',
             'files': [{'path': p.relative_to(instance).as_posix(), 'sha256': file_digest(p)} for p in files]}
    write(receipt, saved)
    return saved


def face_hint(runtime,instance,*,required=True):
    source=instance/'inputs/source.mp4';digest=file_digest(source);receipt=instance/'presenter-face.json'
    saved=json.loads(receipt.read_text(encoding='utf-8')) if receipt.is_file() else {}
    if saved.get('source_sha256')!=digest:
        import uuid
        output=instance/('presenter-face-'+uuid.uuid4().hex[:10]+'.json')
        run_command([str(runtime.python),str(Path(__file__).with_name('motiongit_presenter_face.py')),str(source),str(output)],
                    cwd=instance,env=runtime.env,log=instance/'presenter-face.log',stop=runtime.stop,timeout=120,owned_tree=True)
        saved={**json.loads(output.read_text(encoding='utf-8')),'source_sha256':digest};write(receipt,saved)
    if not saved.get('ready'):
        if not required:return None
        raise MediaFailure('motion_presenter_framing','未能确定人物在画面中的位置，请选择清晰的单人正面视频。原素材保持不变。')
    return saved['face']


def contained_video(runtime,instance,info):
    """Preserve portrait pixels for native fixed-width landscape video carriers."""
    if abs(info['width']/info['height']-16/9)<.01:return 'source.mp4'
    source=instance/'inputs/source.mp4';target=instance/'inputs/source-contained.mp4';receipt=instance/'presenter-contained.json'
    digest=file_digest(source)
    if receipt.is_file():
        record=json.loads(receipt.read_text(encoding='utf-8'))
        if record.get('source_sha256')!=digest or not target.is_file() or target.is_symlink() or file_digest(target)!=record.get('sha256'):
            raise MediaFailure('motion_inputs_changed','原任务的人物素材已变化，请新建任务；原结果已保留。')
        return target.name
    if target.exists():
        import uuid
        if not target.resolve().is_relative_to((instance/'inputs').resolve()):raise MediaFailure('motion_inputs_changed','人物素材路径已变化。')
        target.rename(target.with_name(target.name+'.incomplete-'+uuid.uuid4().hex[:8]))
    run_command([runtime.config['ffmpeg'],'-v','error','-n','-i',str(source),'-map','0:v:0','-map','0:a:0',
                 '-vf','scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1',
                 '-c:v','libx264','-threads','2','-crf','20','-pix_fmt','yuv420p','-c:a','copy','-movflags','+faststart',str(target)],
                cwd=instance,env=runtime.env,log=instance/'presenter-contained.log',stop=runtime.stop,timeout=1800,owned_tree=True)
    from .media_runner import probe_media,verify_video_decode
    actual=probe_media(target,runtime.config['ffprobe']);verify_video_decode(target,runtime.config['ffmpeg'])
    if not actual.get('has_audio') or abs(actual['duration']-info['duration'])>.1:raise MediaFailure('motion_inputs_changed','人物素材的时长或声音不完整。')
    write(receipt,{'source_sha256':digest,'sha256':file_digest(target),'audio_copied':True,'retimed':False})
    return target.name


def normalized_presenter(runtime,instance,info):
    """Fit a private derivative to declared geometry; avoid native frame SAR rounding.

    Original media and measured speech remain immutable. Audio packets are copied.
    This is a runtime-family contract, never a template-ID workaround.
    """
    meta=getattr(runtime,'meta',{})
    if meta.get('runtime',{}).get('profile')!='kinetic-user-core/1':return 'source.mp4'
    output=meta['output'];width,height=output['width'],output['height']
    from .media_runner import probe_media,verify_video_decode
    source=instance/'inputs/source.mp4';measured=probe_media(source,runtime.config['ffprobe'],geometry=True)
    if (measured.get('sample_aspect_ratio') in {'1:1','0:1','N/A',None}
            and info['width']*height==info['height']*width):return source.name
    target=instance/'inputs/source-normalized.mp4';receipt=instance/'presenter-normalized.json'
    source_sha=file_digest(source)
    if receipt.exists():
        record=json.loads(receipt.read_text(encoding='utf-8'))
        if (record.get('source_sha256')!=source_sha or record.get('geometry')!=[width,height]
                or not target.is_file() or target.is_symlink() or file_digest(target)!=record.get('sha256')):
            raise MediaFailure('motion_inputs_changed','人物素材的准备记录与原任务不一致。')
        return target.name
    if target.exists():
        import uuid
        target.rename(target.with_name(target.name+'.unfinished-'+uuid.uuid4().hex[:8]))
    filters=f"scale=trunc(iw*sar/2)*2:ih,setsar=1,scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    run_command([runtime.config['ffmpeg'],'-v','error','-n','-i',str(source),'-map','0:v:0','-map','0:a:0',
                 '-vf',filters,'-c:v','libx264','-threads','2','-preset','fast','-crf','20','-pix_fmt','yuv420p',
                 '-c:a','copy','-movflags','+faststart',str(target)],cwd=instance,env=runtime.env,
                log=instance/'presenter-normalized.log',stop=runtime.stop,timeout=1800,owned_tree=True)
    actual=probe_media(target,runtime.config['ffprobe'],geometry=True);verify_video_decode(target,runtime.config['ffmpeg'])
    if (not actual.get('has_audio') or abs(actual['duration']-info['duration'])>.1
            or [actual['width'],actual['height']]!=[width,height] or actual.get('sample_aspect_ratio')!='1:1'):
        raise MediaFailure('motion_inputs_changed','人物素材的画面或声音准备不完整，原素材已保留。')
    write(receipt,{'source_sha256':source_sha,'sha256':file_digest(target),'geometry':[width,height],
                   'audio_copied':True,'retimed':False,'fit':'contain'})
    return target.name


def caption_evidence(inputs,source,voice,folder,runtime,stop,duration,wants_video,presenter_file='source.mp4',partition_captions=False):
    """Bind unchanged, source-verified prepared speech; never invent a listening review."""
    from .prepared_speech import prepared_timing,validate_rows,SCHEMA
    proof=inputs.get('prepared_speech')
    if proof is not None:
        rows=prepared_timing(inputs,source=source)
        origin={k:proof[k] for k in ('analysis_id','adapter_version','source_sha256')}
    else:
        from .cloud_speech import binding
        service,owner=binding(runtime.config)
        if service is None:raise MediaFailure('motion_sentence_evidence_required','此模板需要真实语音计时资料，请先完成字幕对齐。')
        measured=service.obtain(owner,voice,runtime.work/'sentence-measurement',stop,runtime.config,text=inputs.get('text') or None)
        rows=measured['segments'];origin=measured['prepared_speech']
    rows=validate_rows(rows,duration);partitioned=False
    if partition_captions:
        from .motiongit_content_render import readable_caption_rows
        rows,partitioned=readable_caption_rows(rows,folder.parent)
    path=folder/('prepared-caption-evidence-words-v2.json' if partitioned else 'prepared-caption-evidence.json')
    if partitioned:origin['caption_partition']='measured-word-boundaries'
    write(path,{'segments':rows,'origin':origin})
    bound=folder/presenter_file if wants_video else voice
    return rows,{'file':path.name,'sha256':file_digest(path),'sourceMediaSha256':file_digest(bound),
        'method':'asr-sentence','clock':'bound-narration-seconds','tool':{'name':'SuperIP prepared speech adapter','version':SCHEMA}}


def bind(schema, guide, wants_video, info, instance, runtime, rows=None,*,subtitle_name='subtitles.srt'):
    """Return a narrowed schema and immutable media bindings for this input mode."""
    schema = copy.deepcopy(schema)
    p = schema.setdefault('properties', {})
    kind = input_kind(schema, guide)
    if wants_video and (not kind or not info.get('has_video')):
        raise MediaFailure('motion_presenter_unsupported', '此模板尚未验证人物视频接入，请选择其他模板。')
    if not kind:
        return schema, {}
    source = 'source.mp4'
    def subtitles():
        if not rows:raise MediaFailure('motion_subtitles_required','此人物模板需要对应字幕时间，请先完成字幕对齐。')
        def clock(seconds):
            milliseconds=round(seconds*1000)
            return f'{milliseconds//3600000:02}:{milliseconds//60000%60:02}:{milliseconds//1000%60:02},{milliseconds%1000:03}'
        text='\n\n'.join(f"{i}\n{clock(row['start'])} --> {clock(row['end'])}\n{row['text']}" for i,row in enumerate(rows,1))+'\n'
        (instance/'inputs'/subtitle_name).write_text(text,encoding='utf-8')
        return subtitle_name
    if kind == 'talk-captions':
        # The native route additionally binds measured subtitle timing in the caller.
        return schema, {}
    if kind == 'talk-subtitles':
        if not wants_video or not rows:
            raise MediaFailure('motion_subtitles_required', '此人物模板需要对应字幕时间，请先完成字幕对齐。')
        bindings={'media': {'talk':source,'subtitles':subtitles()}}
        crop=p.get('presenterCrop',{})
        if {'cx','cy','h'}<=set(crop.get('properties',{})) and 'imported 720x1280' in crop.get('description',''):
            # The native importer contains the oriented source in a centered
            # 720x1280 box. Express the observed face in that coordinate system.
            measured=face_hint(runtime,instance,required='presenterCrop' in schema.get('required',[]))
            if measured is None:
                p['presenterCrop']=False
                return schema,bindings
            width,height=info['width'],info['height']
            scale=min(720/width,1280/height)
            bindings['presenterCrop']={'cx':.5+(measured['cx']-.5)*width*scale/720,
                                       'cy':.5+(measured['cy']-.5)*height*scale/1280,
                                       'h':measured['h']*height*scale/1280}
        return schema,bindings
    if kind == 'media-presenter':
        if wants_video:source=normalized_presenter(runtime,instance,info)
        return schema, {'media': {'presenter': {'mode': 'video', 'file': source} if wants_video else {'mode': 'none'},
                                 'voice': {'mode': 'presenter'} if wants_video else {'mode': 'file', 'file': 'voice.wav'}}}
    if kind == 'file-mode':
        return schema, {'presenter': {'mode': 'file', 'path': source, 'offsetSeconds': 0} if wants_video else {'mode': 'none'},
                        'audio': {'voiceover': {'mode': 'file', 'path': 'voice.wav'}}}
    if kind == 'intro-circle':
        return schema, {'presenter': {'mode': 'intro-circle', 'path': source, 'sourceStart': 0,
                                     'introEnd': min(3, info['duration'] / 2), 'transitionSeconds': .5,
                                     'face':face_hint(runtime,instance),
                                     'circle': {'position': 'auto'}} if wants_video else {'mode': 'none'}}
    if kind == 'path':
        if wants_video and set(p.get('presenterLayout',{}).get('enum',[]))=={'classic','sidebar'}:
            source=contained_video(runtime,instance,info)
        locked={'presenter': source if wants_video else ''}
        if p.get('voiceover',{}).get('type')=='string':
            locked['voiceover']=source if wants_video else 'voice.wav'
            if 'voiceover' in p.get('mode',{}).get('enum',[]):locked['mode']='voiceover'
        if p.get('captions',{}).get('type')=='string':locked['captions']=subtitles()
        return schema, locked
    if kind == 'editorial-video':
        p['presenter']=False
        from .edit_media_clock import probe
        audio_seconds=probe(instance/'inputs/voice.wav',runtime.config['ffprobe'])['tracks']['audio']['duration']
        source_tracks=info.get('media_clock',{}).get('tracks',{})
        video_seconds=source_tracks.get('video',{}).get('duration',info['duration'])
        video={'source':{'scope':'instance','path':'inputs/'+source},'at':0,'offset':0,'sourceDuration':video_seconds,'crop':'auto'}
        narration={'source':{'scope':'instance','path':'inputs/voice.wav'},'offset':0,'sourceDuration':audio_seconds}
        srt=p.get('narration',{}).get('properties',{}).get('srt',{})
        if rows and {'scope','path'}<=set(srt.get('properties',{})):
            narration['srt']={'scope':'instance','path':'inputs/'+subtitles()}
        return schema, {'presentation':{'mode':'editorial-card','resolution':'1080p','videos':[video] if wants_video else []},
                        'narration':narration}
    if kind == 'scoped-source':
        # Two mutually exclusive native presentation routes; bind only the video route.
        if 'presentation' in p:
            p['presentation'] = False
        if not wants_video:
            p['presenter'] = False
            return schema, {}
        return schema, {'presenter': {'source': {'scope': 'instance', 'path': 'inputs/' + source},
                                     'offset': 0, 'sourceDuration': info['duration']}}
    if kind == 'speaker-video':
        if wants_video:
            return schema, {'speaker': {'video': source, 'fps': 30}}
        p['speaker']['properties']['video'] = False
        return schema, {}
    if kind == 'frame-sequence':
        if not wants_video:
            p['host'] = False
            return schema, {}
        fps = min(30, float(info.get('fps') or 30))
        fields = properties(p['host'])
        # Whole-frame host stages size their carrier from width; contain tall
        # footage in the landscape carrier instead of cutting its head off.
        record = frame_sequence(runtime, instance, instance / 'inputs' / source, info['duration'], fps, 'frameCount' in fields)
        host = {'framePattern': record['pattern'], 'fps': fps}
        if 'frameCount' in fields:
            host['frameCount'] = len(record['files'])
        if 'alpha' in fields:
            host['alpha'] = False
        return schema, {'host': host}
    raise AssertionError(kind)
