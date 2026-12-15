"""Explicit replacement of remaining edits; old jobs and paid sources stay frozen."""
from copy import deepcopy
from .creator import timestamp


def source_aspect(run, mode, info):
    options = run.get("preset_snapshot", {}).get("options", {})
    requested = options.get("video_aspect")
    if mode == "narration" and requested:
        return requested
    geometry = info if mode == "presenter" else options.get("cover", {})
    width, height = geometry.get("width"), geometry.get("height")
    if not width or not height or width == height:
        return None
    actual = "landscape" if width > height else "portrait"
    return actual if not requested or requested == actual else None


def prepare(service,user,run,editing,context):
    if run.get('stage')!='edit' or len(editing.effect_ids)!=1:
        raise service.error(409,'edit_replacement_unavailable','请在剪辑未完成时选择一个新模板继续。')
    service.manager._production_busy(context,set())
    mode=run['preset_snapshot']['options']['avatar'].get('mode','presenter')
    source_kind='narration' if mode=='narration' else 'avatar'
    source_id=context['workspace']['selected'].get(source_kind)
    if not source_id:raise service.error(409,'source_not_current','请先选用当前已有的声音或人物视频。')
    source=service.app.state.production_actions.validate_edit_source(user,run['project_id'],source_id,presenter_mode=mode)['source']
    snapshots=service.app.state.production_edit_batches._catalog(editing.effect_ids,user=user)
    from .editing_methods import method_capability
    data_dir=service.app.state.settings.data_dir
    info=source.get('output') or {};duration=info.get('duration',0)
    aspect=source_aspect(run,mode,info)
    if not aspect:raise service.error(409,'source_not_current','暂时无法核对当前视频画幅，请重新读取原任务。')
    for snapshot in snapshots:
        identifier=snapshot['id'];ready=method_capability(service.app,user,identifier)
        if identifier.startswith('tpl.'):
            from .edit_template_library import library
            template=library(data_dir).resolve(identifier,snapshot['revision'],new_task=True)
            aspects=template.get('aspects') or [template['aspect']]
            if mode not in template['modes'] or aspect not in aspects:
                raise service.error(409,'template_input_mismatch','新模板与已选人物方式或实际视频画幅不一致。')
            low=template.get('limits',{}).get('min_seconds',.8)
        else:
            if mode!='presenter' or aspect not in snapshot.get('native_pack_refs',{}):
                raise service.error(409,'template_input_mismatch','新模板不支持当前素材方式或画幅，请保留原素材并另选模板。')
            low=.8
        if duration<low-.001 or duration>ready.get('max_seconds',180)+.001 and not ready.get('supports_segmentation'):
            raise service.error(409,'template_duration_unsupported','新模板不支持当前来源时长，已有声音和人物视频已保留。')
    return {'editing':editing.model_dump(),'snapshots':snapshots,'source_job_id':source_id}


def apply(service,run,replacement):
    commands=deepcopy(run.get('_commands',{}))
    run.setdefault('_editing_history',[]).append({'at':timestamp(),'configuration':deepcopy(run['configuration']['editing']),
        'snapshots':deepcopy(run.get('_editing_template_snapshots',[])),'command':deepcopy(commands.get('edit-batch'))})
    for name in ('edit-batch','channel-covers','metadata'):
        previous=commands.pop(name,None)
        if previous:run.setdefault('_command_history',[]).append({'name':name,**previous})
    run['_commands']=commands;run['_command_generation']=run.get('_command_generation',1)+1
    run['_editing_template_snapshots']=replacement['snapshots'];run['_resume_native']=False
    run.pop('_channels_configured',None)
    for part in run['steps']:
        if part['kind'] in {'edit','cover'}:service.manager._reset_step(run,part)
    run['stage']='edit'
