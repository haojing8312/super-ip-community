"""Immutable source-clock windows and owned bindings for long transcription."""
from decimal import Decimal, ROUND_HALF_UP, ROUND_CEILING,InvalidOperation
import hashlib
import json
import re

from .media_runner import MediaFailure

SCHEMA='speech-segments-v1'
SAMPLE_RATE=16000
SEGMENT_SECONDS=1800
CONTEXT_SECONDS=2
MAX_SOURCE_SECONDS=86400
MAX_TRANSCRIPT_CHARS=1000000
MAX_TRANSCRIPT_ROWS=100000


def analysis_key(sha):
    return hashlib.sha256(json.dumps([sha,None,'speech-audio-v1'],ensure_ascii=False).encode()).hexdigest()


def plan(sha,duration):
    seconds=Decimal(str(duration))
    if (not re.fullmatch(r'[0-9a-f]{64}',sha) or not seconds.is_finite()
            or not 0<seconds<=MAX_SOURCE_SECONDS):
        raise MediaFailure('invalid_audio','本次转写支持24小时以内且含音轨的素材')
    total=int((seconds*SAMPLE_RATE).quantize(Decimal(1),rounding=ROUND_HALF_UP))
    if total<1:
        raise MediaFailure('invalid_audio','原音轨过短，无法转写')
    width=SEGMENT_SECONDS*SAMPLE_RATE
    context=CONTEXT_SECONDS*SAMPLE_RATE
    parts=[]
    for index,start in enumerate(range(0,total,width)):
        end=min(total,start+width)
        a=max(0,start-context);b=min(total,end+context)
        parts.append({'index':index,'core_start_sample':start,'core_end_sample':end,
                      'start_sample':a,'end_sample':b,'duration_seconds':float(Decimal(b-a)/SAMPLE_RATE)})
    value={'schema':SCHEMA,'source_sha256':sha,'samples':total,'sample_rate':SAMPLE_RATE,'parts':parts}
    value['id']=hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return value


def initialize(store):
    with store.transaction() as db:
        db.execute('CREATE TABLE IF NOT EXISTS cloud_speech_batches(owner TEXT,id TEXT,value TEXT NOT NULL,PRIMARY KEY(owner,id))')


def has_batch(service,user,sha):
    if not service.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_speech_batches'"):
        return False
    return bool(service.store.one('SELECT 1 FROM cloud_speech_batches WHERE owner=? AND id=?',(str(user),analysis_key(sha))))


def completed_parts(service,user,source_plan):
    if not service.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_speech_batches'"):
        return set()
    row=service.store.one('SELECT value FROM cloud_speech_batches WHERE owner=? AND id=?',
                          (str(user),analysis_key(source_plan['source_sha256'])))
    if not row:
        return set()
    batch=json.loads(row['value'])
    if batch.get('plan',{}).get('id')!=source_plan['id']:
        return set()
    return {int(n) for n,v in batch.get('parts',{}).items() if v.get('status')=='completed'}


def source_plan(service,user,sha,duration):
    generated=plan(sha,duration)
    if not service.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_speech_batches'"):
        return generated
    row=service.store.one('SELECT value FROM cloud_speech_batches WHERE owner=? AND id=?',(str(user),analysis_key(sha)))
    if not row:return generated
    frozen=json.loads(row['value']).get('plan',{})
    body={k:v for k,v in frozen.items() if k!='id'}
    checksum=hashlib.sha256(json.dumps(body,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    if (frozen.get('schema')!=SCHEMA or frozen.get('source_sha256')!=sha
            or frozen.get('samples')!=generated['samples'] or frozen.get('id')!=checksum):
        raise MediaFailure('speech_plan_changed','原分段计划不完整或与当前素材不一致，已有结果保留')
    return frozen


def rounded_points(duration,rate):
    return (Decimal(str(duration))*Decimal(str(rate))/60).quantize(Decimal('.01'),rounding=ROUND_CEILING)


def quote_duration_bound(duration):
    # FFprobe versions can round a sub-sample fraction differently when
    # printing six decimal places. Reserve an upper bound, never a charge.
    return Decimal(str(duration)).quantize(Decimal('.000001'),rounding=ROUND_CEILING)


def sample_count(duration):
    try:
        value=Decimal(str(duration))
        if not value.is_finite() or value<=0:return None
        return int((value*SAMPLE_RATE).quantize(Decimal(1),rounding=ROUND_HALF_UP))
    except (InvalidOperation,TypeError,ValueError,OverflowError):return None


def validate_binding(service,user,value,config):
    """Private configuration is insufficient: verify the durable owned child."""
    binding=config.get('_speech_segment_binding')
    if not isinstance(binding,dict):
        return None
    row=service.store.one('SELECT value FROM cloud_speech_batches WHERE owner=? AND id=?',
                          (str(user),binding.get('parent_id')))
    batch=json.loads(row['value']) if row else {}
    source_plan=batch.get('plan',{})
    part=batch.get('parts',{}).get(str(binding.get('index')), {})
    index=binding.get('index')
    windows=source_plan.get('parts',[])
    window=windows[index] if type(index) is int and 0<=index<len(windows) else {}
    expected_samples=window.get('end_sample',0)-window.get('start_sample',0)
    if (source_plan.get('schema')!=SCHEMA or source_plan.get('id')!=binding.get('plan_id')
            or binding.get('parent_id')!=analysis_key(str(binding.get('parent_sha256')))
            or source_plan.get('source_sha256')!=binding.get('parent_sha256')
            or part.get('source_sha256')!=value.get('source_sha256')
            or part.get('analysis_id')!=value.get('id') or value.get('operation')!='speech_transcribe'
            or sample_count(part.get('duration_seconds'))!=expected_samples
            or sample_count(value.get('duration_seconds'))!=expected_samples):
        raise MediaFailure('speech_scope_changed','分段语音与原素材或原任务不一致，已停止提交')
    return binding
