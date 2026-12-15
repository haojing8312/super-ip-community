"""Narrow native-engine contract for an externally owned long-film timeline.

long_edit_audio contains genuine files only. Each named stem (sfx, voice,
show_audio) has *_sha256, *_duration and *_start=0. Durations are measured,
including native SFX tails; no stem is truncated or extracted from a mix.
"""
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path

from .media_runner import MediaFailure, probe_media

IDENTITY = ('schema','segment_id','index','count','global_start','global_end','source_total_duration')


def segment_context(job, duration):
    value = job.get('_long_edit_context')
    if value is None: return None
    valid = isinstance(value, dict) and value.get('schema') == 1
    valid = valid and isinstance(value.get('segment_id'),str) and bool(value['segment_id'])
    valid = valid and type(value.get('index')) is int and type(value.get('count')) is int and 0 <= value['index'] < value['count']
    if valid:
        valid = all(type(value.get(k)) in (int,float) and math.isfinite(value[k]) for k in ('global_start','global_end','source_total_duration'))
    if valid:
        # The coordinator rounds the whole timeline to native output frames.
        # Keep the measured source duration for saved-reference identity, but
        # validate its ending against that same bounded frame clock.
        timeline_end = value['source_total_duration']
        fps = value.get('timeline_fps')
        if 'timeline_fps' in value:
            valid = type(fps) is int and fps in (30,60)
            if valid:
                timeline_end = round(timeline_end*fps)/fps
        valid = valid and 0 <= value['global_start'] < value['global_end'] <= timeline_end + .001
        valid = valid and abs(value['global_end']-value['global_start']-duration) <= .1
        role = 'whole' if value['count']==1 else 'opening' if value['index']==0 else 'ending' if value['index']==value['count']-1 else 'middle'
        valid = valid and value.get('role') == role and isinstance(value.get('global_outline'),list) and isinstance(value.get('style'),dict)
    try: valid = valid and len(json.dumps(value,ensure_ascii=False,allow_nan=False)) <= 100000
    except (TypeError,ValueError): valid = False
    if not valid: raise MediaFailure('long_edit_context_invalid','长视频分段信息与原视频不一致，请重新剪辑')
    return deepcopy(value)


def check_reference(current, previous):
    if (previous is not None and not isinstance(previous,dict)
            or bool(current) != bool(previous)
            or current and any(current.get(k) != previous.get(k) for k in IDENTITY)):
        raise MediaFailure('invalid_edit_reference','所选版本属于另一段视频，请重新选择要修改的版本')


def direction(context):
    if not context: return ''
    return ('本任务是完整长片的一段，以下全片约定优先：global_outline是全片叙事顺序，style是全片统一视觉约定，必须在实际分镜和画面中落实。'
            '当前role只有opening或whole允许全片开场，只有ending或whole允许全片总结与结尾；middle直接承接本段台词，不重复自我介绍、片名开场、感谢观看或预告下集。'
            '不新增、删除、重排或变速任何原声，不切静音，不改变段时长；仅视觉镜头可切换。时间均用本段本地0起点。'
            '本段不生成或加入背景音乐，配乐由全片统一处理；可保留与实际动作对应的音效。'
            '用户的全片修改要求与本段要求一起执行，不为局部修改重置整体风格。\n'
            + json.dumps(context,ensure_ascii=False,allow_nan=False))


def stems(context, duration, paths, ffprobe):
    if not context: return {}
    if abs(duration-(context['global_end']-context['global_start'])) > .1:
        raise MediaFailure('long_edit_duration_changed','分段成片时长与原视频不同，已保留工程，请重新剪辑')
    result = {'schema':1,'clock':'segment-local','duration':duration,'music_policy':'global-only'}
    for key, path in paths.items():
        path=Path(path)
        if not path.is_file(): continue
        info=probe_media(path,ffprobe)
        if not info.get('has_audio'): raise MediaFailure('long_edit_stem_invalid','分段音效文件无有效声音，请重新剪辑')
        with path.open('rb') as stream: digest=hashlib.file_digest(stream,'sha256').hexdigest()
        result.update({key:str(path.resolve()),key+'_sha256':digest,key+'_duration':info['duration'],key+'_start':0})
    if 'sfx' not in result: raise MediaFailure('long_edit_stem_missing','分段音效文件未保存完整，请重新剪辑')
    return {'long_edit_audio':result}
