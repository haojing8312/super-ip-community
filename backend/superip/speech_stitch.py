"""Merge measured overlapping transcription windows without inventing word times."""
from copy import deepcopy
from difflib import SequenceMatcher
import hashlib

from .media_runner import MediaFailure
from .prepared_speech import validate_rows
from .speech_segments import SAMPLE_RATE,MAX_TRANSCRIPT_CHARS,MAX_TRANSCRIPT_ROWS


def _plain(value):
    return ''.join(c.casefold() for c in value if c.isalnum())


def _flatten(rows,lower,upper):
    words=[w for r in rows for w in r.get('words',[]) if w['end']>=lower and w['start']<=upper]
    text=[];ends={}
    for index,word in enumerate(words):
        text.extend(_plain(word['text']))
        if text:ends[len(text)]=(index,word)
    return ''.join(text),ends,words


def _anchor(left,right,boundary,context):
    a,ae,aw=_flatten(left,boundary-context-.5,boundary+context+.5)
    b,be,bw=_flatten(right,boundary-context-.5,boundary+context+.5)
    choices=[]
    for block in SequenceMatcher(None,a,b,autojunk=False).get_matching_blocks():
        if block.size<1:continue
        for offset in range(1,block.size+1):
            x,y=block.a+offset,block.b+offset
            if x not in ae or y not in be:continue
            ai,worda=ae[x];bi,wordb=be[y]
            if block.size<2 and abs(worda['start']-wordb['start'])>.05:continue
            if abs(worda['end']-wordb['end'])>.4:continue
            if bi+1<len(bw) and bw[bi+1]['start']<worda['end']-.001:continue
            midpoint=(worda['end']+wordb['end'])/2
            if abs(midpoint-boundary)>context+.25:continue
            choices.append((abs(midpoint-boundary)+abs(worda['end']-wordb['end'])*2,
                            -block.size,worda['end'],wordb['end']))
    if not choices:return None
    _,_,a,b=min(choices)
    return a,b


def _trim(rows,lower,upper):
    selected=[]
    for row in rows:
        words=row.get('words',[])
        if words:
            kept=[w for w in words if (lower is None or w['start']>=lower-.001)
                  and (upper is None or w['end']<=upper+.001)]
            if not kept:continue
            value=deepcopy(row)
            if len(kept)!=len(words):
                value.update(text=''.join(w['text'] for w in kept),start=kept[0]['start'],end=kept[-1]['end'],words=deepcopy(kept))
            selected.append(value)
        elif (lower is None or row['end']>lower) and (upper is None or row['start']<upper):
            selected.append(deepcopy(row))
    return selected


def _join(rows):
    """Ambiguous overlap preserves text and falls back to measured sentence bounds."""
    output=[];review=False
    for incoming in rows:
        current=deepcopy(incoming)
        while output and current['start']<output[-1]['end']-.001:
            previous=output.pop()
            same=(_plain(previous['text'])==_plain(current['text'])
                  and abs(previous['start']-current['start'])<=.1 and abs(previous['end']-current['end'])<=.1)
            text=previous['text'] if same else previous['text']+'\n'+current['text']
            identity=hashlib.sha256((previous['id']+'\0'+current['id']).encode()).hexdigest()[:24]
            current={'id':'seam-'+identity,'text':text,
                     'start':min(previous['start'],current['start']),'end':max(previous['end'],current['end']),
                     'words':[],'timing_source':'measured_sentence_union'}
            review=review or not same
        output.append(current)
    return output,review


def merge(source_plan,parts):
    expected=source_plan['parts']
    if len(parts)!=len(expected) or [p.get('index') for p in parts]!=list(range(len(expected))):
        raise MediaFailure('speech_parts_incomplete','分段文字尚未全部完成，已完成结果保留，请继续原任务')
    shifted=[];identities=[]
    for window,part in zip(expected,parts):
        result=part.get('result') or {}
        if part.get('status')!='completed':
            raise MediaFailure('speech_parts_incomplete','分段文字尚未全部完成，已完成结果保留')
        if (result.get('source_sha256')!=part.get('source_sha256')
                or abs(result.get('duration_seconds',-1)-window['duration_seconds'])>.1):
            raise MediaFailure('speech_result_invalid','分段结果与原音轨不一致，原任务已保留')
        rows=result.get('segments')
        if not rows and part.get('silence_verified') is True:
            rows=[]
        else:
            rows=validate_rows(rows,window['duration_seconds'])
        offset=window['start_sample']/SAMPLE_RATE
        current=[]
        for index,row in enumerate(rows):
            value=deepcopy(row);value['id']=f"part-{window['index']}-{row.get('id',index)}"
            value['start']+=offset;value['end']+=offset
            for word in value.get('words',[]):word['start']+=offset;word['end']+=offset
            current.append(value)
        shifted.append(current)
        identities.append({'index':window['index'],'analysis_id':part.get('analysis_id'),
                           'source_sha256':part['source_sha256'],'start_sample':window['start_sample'],
                           'end_sample':window['end_sample'],'silence_verified':bool(part.get('silence_verified'))})
    lower=[None]*len(expected);upper=[None]*len(expected)
    for index in range(len(expected)-1):
        boundary=expected[index]['core_end_sample']/SAMPLE_RATE
        context=(expected[index]['end_sample']-expected[index]['core_end_sample'])/SAMPLE_RATE
        anchor=_anchor(shifted[index],shifted[index+1],boundary,context)
        if anchor:upper[index],lower[index+1]=anchor
    selected=[]
    for rows,a,b in zip(shifted,lower,upper):selected.extend(_trim(rows,a,b))
    combined,review=_join(selected)
    if not combined:
        raise MediaFailure('empty_transcript','原音轨没有识别到可用文字，已保留分段记录')
    text='\n'.join(row['text'] for row in combined)
    if len(text)>MAX_TRANSCRIPT_CHARS or len(combined)>MAX_TRANSCRIPT_ROWS:
        raise MediaFailure('transcript_too_large','完整稿超过本机显示上限，已保留所有分段结果')
    duration=source_plan['samples']/SAMPLE_RATE
    validate_rows(combined,duration)
    result={'schema':'speech-analysis-v1','source_sha256':source_plan['source_sha256'],
            'duration_seconds':duration,'text':text,'segments':combined,
            'segmentation':{'schema':source_plan['schema'],'plan_id':source_plan['id'],
                            'parts':identities,'seam_review_required':review}}
    if review:
        result['proofreading_warning']='分段交界的识别文字存在差异，已保留完整上下文；请核对接缝文字。'
    return result
