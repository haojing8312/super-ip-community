"""Owned sequential transcription batches with persistent successful children."""
from pathlib import Path
from copy import deepcopy
import hashlib
import json

from .media_runner import MediaFailure,probe_media
from .prepared_speech import digest_file,manifest
from .speech_segments import initialize,analysis_key,source_plan as prepare_plan,SCHEMA


def _save(service,user,key,value):
    with service.store.transaction() as db:
        db.execute('INSERT INTO cloud_speech_batches VALUES(?,?,?) ON CONFLICT(owner,id) DO UPDATE SET value=excluded.value',
                   (str(user),key,json.dumps(value,ensure_ascii=False,allow_nan=False)))


def _authorize(service,user,source_plan,config):
    key=config.get('_speech_task_key')
    if key:
        from .task_speech_fees import initialize as initialize_fees
        initialize_fees(service.store)
        row=service.store.one('SELECT value FROM task_speech_fees WHERE owner=? AND key=?',(str(user),key))
        grant=json.loads(row['value']) if row else {}
        if (grant.get('accepted') and grant.get('source_sha256')==source_plan['source_sha256']
                and 'speech_transcribe' in grant.get('operations',[])
                and grant.get('segment_plan',{}).get('id')==source_plan['id']):
            return
        raise MediaFailure('task_fee_required','长视频需要先确认本次全部分段的积分，尚未提交识别')
    if config.get('_speech_production_job'):
        from .workflow_speech import require_batch_scope
        require_batch_scope(service,user,source_plan['source_sha256'],config)
        return  # Each child also rechecks this control before its paid submission.
    raise MediaFailure('task_fee_required','请从原功能确认长视频的全部分段积分后开始')


def _result(value):
    result=deepcopy(value['result'])
    return {**result,'backend':'volcengine_cloud','analysis_id':value['remote_id'],
            'prepared_speech':manifest(result['segments'],value['source_sha256'],value['source_duration'],analysis_id=value['remote_id'])}


def obtain(service,user,source,directory,stop,config,*,progress=None):
    source=Path(source)
    fingerprint=(source.stat().st_size,source.stat().st_mtime_ns)
    sha=digest_file(source);key=analysis_key(sha)
    if (source.stat().st_size,source.stat().st_mtime_ns)!=fingerprint:
        raise MediaFailure('speech_source_changed','原素材在读取时发生变化，尚未提交分段识别')
    lock=service._decision(user,'speech-batch:'+key)
    while not lock.acquire(timeout=.25):
        if stop.is_set() or service.closing.is_set():raise MediaFailure('cancelled','长视频转写已停止，已有结果保留')
    try:
        try:
            cached=service._read(user,key)
            if cached['status']=='completed':return _result(cached)
        except MediaFailure as exc:
            if exc.code!='speech_not_found':raise
        info=probe_media(source,config.get('ffprobe') or 'ffprobe')
        if not info['has_audio']:raise MediaFailure('invalid_audio','原视频没有可用音轨')
        source_plan=prepare_plan(service,user,sha,info['duration'])
        from .task_speech_fees import authorize_mcp_start
        authorize_mcp_start(service, user, config)
        _authorize(service,user,source_plan,config)
        initialize(service.store)
        row=service.store.one('SELECT value FROM cloud_speech_batches WHERE owner=? AND id=?',(str(user),key))
        batch=json.loads(row['value']) if row else {'id':key,'schema':SCHEMA,'plan':source_plan,'parts':{},'status':'preparing'}
        if batch['plan']!=source_plan:
            raise MediaFailure('speech_plan_changed','原分段计划与当前输入不一致，已完成结果保留，请核对后继续')
        root=service.root/'batches'/hashlib.sha256(str(user).encode()).hexdigest()[:32]/key
        root.mkdir(parents=True,exist_ok=True)
        count=len(source_plan['parts'])
        def check():
            if stop.is_set() or service.closing.is_set():raise MediaFailure('cancelled','长视频转写已停止，已完成分段与原请求保留')
            if (source.stat().st_size,source.stat().st_mtime_ns)!=fingerprint:
                raise MediaFailure('speech_source_changed','原素材发生变化，已停止后续分段提交')
        try:
            for window in source_plan['parts']:
                check();index=window['index'];part=batch['parts'].get(str(index))
                if part and part['status']=='completed':continue
                done=sum(p['status']=='completed' for p in batch['parts'].values())
                if progress:progress({'stage':f'正在转写第 {index+1}/{count} 段，已完成 {done} 段','segment_index':index,'segment_count':count,'completed_segments':done})
                if part:
                    audio=Path(part['audio_path'])
                    if (audio.is_symlink() or not audio.resolve().is_relative_to(service.root.resolve())
                            or not audio.is_file() or digest_file(audio)!=part['source_sha256']):
                        raise MediaFailure('speech_source_changed','已准备的分段音轨发生变化，原结果和请求保留')
                else:
                    from .speech_audio import prepare
                    part=prepare(source,window,root/f'part-{index:04d}',stop,config)
                    batch['parts'][str(index)]=part
                    _save(service,user,key,batch)
                check()
                if part.get('silence_verified'):
                    result={'schema':'speech-analysis-v1','source_sha256':part['source_sha256'],
                            'duration_seconds':part['duration_seconds'],'text':'','segments':[]}
                else:
                    binding={'parent_id':key,'parent_sha256':sha,'plan_id':source_plan['id'],'index':index}
                    child_config={**config,'_speech_task_transformed':True,'_speech_segment_binding':binding}
                    result=service._obtain_single(user,Path(part['audio_path']),root/f'part-{index:04d}',
                                                 stop,child_config,prepared_audio=True)
                # Persist a completed dependency even if cancellation arrived
                # after its result. Resuming must never pay for it again.
                part.update(status='completed',result={k:deepcopy(result[k]) for k in
                            ('schema','source_sha256','duration_seconds','text','segments') if k in result})
                _save(service,user,key,batch)
                check()
            if digest_file(source)!=sha:
                raise MediaFailure('speech_source_changed','原素材校验值发生变化，未合并为成功稿件')
            if progress:progress({'stage':f'全部 {count} 段已完成，正在合并完整文字稿','segment_count':count,'completed_segments':count})
            from .speech_stitch import merge
            parts=[{'index':w['index'],**batch['parts'][str(w['index'])]} for w in source_plan['parts']]
            result=merge(source_plan,parts)
            check()
            value={'id':key,'status':'completed','operation':'speech_transcribe','name':source.name[:100],
                   'source_sha256':sha,'audio_sha256':sha,'duration_seconds':result['duration_seconds'],
                   'source_duration':info['duration'],'remote_id':'segments-'+key,'confirmed':True,
                   'result':result,'segmentation':result['segmentation'],'error':None}
            Path(directory).mkdir(parents=True,exist_ok=True)
            output=Path(directory)/'complete-transcript.txt'
            output.write_text(result['text'],encoding='utf-8')
            batch.update(status='completed',error=None)
            with service.store.transaction() as db:
                db.execute('INSERT INTO cloud_speech_batches VALUES(?,?,?) ON CONFLICT(owner,id) DO UPDATE SET value=excluded.value',
                           (str(user),key,json.dumps(batch,ensure_ascii=False,allow_nan=False)))
                db.execute('INSERT INTO cloud_speech_analysis VALUES(?,?,?) ON CONFLICT(owner,key) DO UPDATE SET value=excluded.value',
                           (str(user),key,json.dumps(value,ensure_ascii=False,allow_nan=False)))
            return _result(value)
        except BaseException as exc:
            batch.update(status='interrupted' if stop.is_set() or service.closing.is_set() else 'needs_attention',
                         error={'code':getattr(exc,'code','speech_batch_failed'),
                                'message':getattr(exc,'message','分段处理未完成，已有结果保留，请在原任务中继续')})
            _save(service,user,key,batch)
            raise
    finally:
        lock.release()
