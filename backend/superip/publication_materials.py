"""Read existing, source-matched publication copy. Never initializes or runs jobs."""
import json
from pathlib import Path
from fastapi import Depends


def existing_copy(service, user, media_id):
    from .publishing import PublishingError
    service._auth(user)
    store=service.store
    row=store.one("SELECT value FROM media_jobs WHERE user_id=? AND id=?",(user,media_id))
    if not row: raise PublishingError("not_found","视频不存在或不属于当前会员",404)
    media=json.loads(row['value'])
    if media.get('status')!='succeeded': return {'metadata':None}
    path=Path(media.get('output_path') or '')
    if not path.is_file(): return {'metadata':None}
    stat=path.stat()
    tables={row['name'] for row in store.all("SELECT name FROM sqlite_master WHERE type='table'")}
    def material(project, key, workspace):
        metadata=workspace.get('metadata') or {}
        if not metadata.get('title'): return None
        state={}
        if 'production_title_cover' in tables:
            row=store.one('SELECT value FROM production_title_cover WHERE user_id=? AND project_id=? AND source_key=?',(user,project,key))
            if row: state=json.loads(row['value'])
        return {'title':metadata['title'],'body':metadata.get('description',''),'tags':metadata.get('tags',[]),
                'channelMetadata':state.get('channel_metadata',{}),'sourceKey':f'{key}:{workspace.get("metadata_version",1)}:{state.get("version",0)}'}
    if 'publish_preparation_workspaces' in tables:
        for row in store.all("SELECT value FROM publish_preparation_workspaces WHERE user_id=? AND json_extract(value,'$.media_job_id')=? ORDER BY rowid DESC LIMIT 20",(user,media_id)):
            value=json.loads(row['value']);video=value.get('video') or {};workspace=value.get('workspace') or {}
            if (value.get('media_job_id')!=media_id or Path(video.get('path') or '').resolve()!=path.resolve()
                    or video.get('size')!=stat.st_size or video.get('mtime_ns')!=stat.st_mtime_ns
                    or workspace.get('metadata_source')!={'creation_id':value['id'],'revision':value.get('content_version',1)}): continue
            result=material(value['id'],f"{value['id']}:{value.get('content_version',1)}",workspace)
            if result:return {'metadata':result}
    if {'production_jobs','production_workspaces'} <= tables:
        row=store.one('SELECT value FROM production_jobs WHERE user_id=? AND id=?',(user,media_id))
        job=json.loads(row['value']) if row else {}
        if job.get('kind')=='edit' and job.get('status')=='succeeded':
            row=store.one('SELECT value FROM production_workspaces WHERE user_id=? AND project_id=?',(user,job['project_id']))
            workspace=json.loads(row['value']) if row else {}
            if (workspace.get('selected',{}).get('edit')==media_id and workspace.get('metadata_source')=={'creation_id':job['creation_id'],'revision':job['revision']}):
                result=material(job['project_id'],f"{job['creation_id']}:{job['revision']}",workspace)
                if result:return {'metadata':result}
    return {'metadata':None}


def register_materials(router, app, authenticated, invoke):
    @router.get('/media/{media_id}/copy')
    def read(media_id: str, auth=Depends(authenticated)):
        return invoke(lambda user:existing_copy(app.state.publishing,user,media_id),auth)
