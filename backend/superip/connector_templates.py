"""Validate the same frozen template and source mode used by automatic workflows."""
from .media_runner import MediaFailure


def snapshot(app, owner, effect_id, preset, error):
    from .editing_methods import resolve_effect, method_capability
    try:
        if effect_id.startswith('tpl.'):
            from .edit_template_library import library
            library(app.state.settings.data_dir).resolve(effect_id, new_task=True)
        method = resolve_effect(effect_id, data_dir=app.state.settings.data_dir)
        mode = preset['options']['avatar'].get('mode', 'presenter')
        from .production_presets import preset_video_aspect
        aspect = preset_video_aspect(preset['options'])
        if mode not in method.get('modes', ['presenter']):
            raise error(409, 'template_mode_mismatch', '此模板与方案的人物或纯配音方式不一致，请重新选择')
        aspects = method.get('aspects') or ([method['aspect']] if method.get('aspect') else [])
        if aspects and aspect not in aspects:
            raise error(409, 'template_aspect_mismatch', '此模板与方案的画幅不一致，请重新选择')
        ready = method_capability(app, owner, effect_id)
        if not ready.get('available'):
            raise error(409, 'edit_method_unavailable', ready.get('message') or '所选模板尚未准备好，请在模板库完成准备')
        return {key: method[key] for key in ('id','revision','schema','files','sample','provenance','engine','native_pack_ref','native_pack_refs','native_style_id','native_bundle_digest') if key in method}
    except MediaFailure as exc:
        raise error(409, exc.code, exc.message) from None
