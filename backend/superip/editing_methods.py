"""Independent, versioned editing methods; legacy recipes retain their identity."""
from __future__ import annotations

import json
from pathlib import Path
import sys

from .editing_files import _safe, _sha
from .editing_retirement import RETIRED_IDS, NAMES as RETIRED_NAMES, require_supported, history_fields
from .media_runner import MediaFailure
from .edit_harness import PROFILES, WITHDRAWN, require_entry, require_package
from .read_verification import once_per_read, read_projection, reading
from .read_timing import measured

LEGACY_IDS = ("01", "02", "03", "04", "05")
ADU_IDS = ("adu-paper-balance", "adu-dark-showcase", "adu-vivid-sticker", "adu-vibrant-color")
METHOD_IDS = ADU_IDS
# 2026-11-16: built-in ADu methods are withdrawn from new tasks; existing tasks keep resuming.
VISIBLE_IDS = ()
WITHDRAWN_IDS = frozenset(ADU_IDS)
WITHDRAWN_MESSAGE = '此剪辑模板已下架，原任务和已有结果保留。请选择其他模板。'
MAX_METHODS = 8
DEFAULT_INSTRUCTION = '按所选模板制作视频，保留原声、事实与完整表达。'
NAMES = {"adu-paper-balance": "纸面天平", "adu-dark-showcase": "多屏展陈",
         "adu-vivid-sticker": "角色接力", "adu-vibrant-color": "简洁图文",
         "video-talkcraft": "智能口播剪辑", "01": "纸面拼贴", "02": "科技多屏",
         "03": "卡通图解", "04": "亮色大字", "05": "素材讲解"}


def definitions_root():
    return Path(sys._MEIPASS) / "edit-methods" if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2] / "integrations/edit-methods"


def engine_for(identifier):
    from .editing_retirement import retired_selection
    if retired_selection(identifier):
        return 'talkcraft'  # Parse immutable old requests; admission always rejects execution.
    if isinstance(identifier, str) and identifier.startswith(('tpl.kinetic-', 'tpl.motiongit-')):
        return 'kinetic'
    if identifier in ADU_IDS:
        return 'adu'
    raise MediaFailure('invalid_edit_effect', '请选择有效的剪辑模板')


@once_per_read
def resolve_effect(identifier, revision=None, data_dir=None):
    require_supported(identifier)
    if identifier.startswith('tpl.'):
        from .edit_template_library import effect
        return effect(identifier, revision, data_dir)
    engine_for(identifier)
    from .adu_edit_runtime import get_adu_method
    try:
        return {'schema': 1, **get_adu_method(identifier, revision)}
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise MediaFailure('edit_effect_unavailable', '剪辑文件不完整，请到环境中心重新准备视频组件') from exc


@once_per_read
def _sample_spec(identifier, revision):
    try:
        item = json.loads((definitions_root() / f"{identifier}.json").read_text(encoding="utf-8"))
        if item["id"] != identifier or item["revision"] != revision or item["sample"]["kind"] != "native":
            raise ValueError("Preview belongs to another method version")
        return item["sample"]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise MediaFailure("edit_effect_sample_unavailable", "此效果暂不可用，请选择其他剪辑效果") from exc


def execution_limitation(identifier):
    if identifier not in ADU_IDS:
        return None
    try:
        item = json.loads((definitions_root() / f"{identifier}.json").read_text(encoding="utf-8"))
        if item.get("id") == identifier and item.get("execution_ready") is False:
            return "此效果暂不可用，请选择其他剪辑效果。"
    except (OSError, ValueError, TypeError):
        pass
    return None


@once_per_read
def effect_sample_path(identifier, kind="video", data_dir=None, revision=None, *, download=False):
    if identifier.startswith("tpl."):
        from .edit_template_library import sample_path
        return sample_path(identifier, kind, data_dir, revision, fetch=download)
    require_supported(identifier)
    item = resolve_effect(identifier, revision, data_dir)
    if kind not in {"video", "poster"}:
        raise MediaFailure("invalid_edit_sample", "请选择视频或封面")
    spec = _sample_spec(identifier, item["revision"])[kind]
    roots = ([Path(data_dir) / "edit-method-assets"] if data_dir else [])
    roots.append(Path(sys._MEIPASS) / "edit-method-assets" if getattr(sys, "frozen", False)
                 else Path(__file__).resolve().parents[2] / ".local/edit-method-assets")
    for root in roots:
        try:
            path = _safe(root, f"{identifier}/{item['revision']}/{spec['file']}")
            if path.stat().st_size == spec["bytes"] and _sha(path) == spec["sha256"]:
                return path
        except (OSError, ValueError):
            continue
    if kind == "video":
        from .preview_assets import preview_path
        return preview_path(spec, data_dir, download=download)
    raise MediaFailure("edit_effect_sample_unavailable", "效果预览无法读取，请到环境中心检查视频组件")


@measured('catalog_directory')
def list_effects(data_dir=None, *, include_legacy=False, metadata_only=False):
    from .community_runtime.templates import community_dir, catalog
    from .community_runtime.motion_packages import catalog as imported
    rows = [*imported(data_dir),*catalog()] if community_dir(data_dir) else []
    # Built-ins have no separately signed directory: expose them only after the
    # background read verifies their actual bundled packs and approved samples.
    for identifier in (() if metadata_only else VISIBLE_IDS):
        row = {'id': identifier, 'name': NAMES[identifier], 'family': 'adu', 'family_label': '',
               'revision': '', 'available': False, 'unavailable_reason': '', 'sample': {'available': False},
               'sample_kind': 'native', 'capabilities': {'revise': True, 'retry': True}}
        try:
            method = resolve_effect(identifier, data_dir=data_dir)
            row['revision'] = method['revision']
            # Derive display/admission metadata from the actual immutable native packs.
            aspects = [name for name in ('portrait', 'landscape') if name in method.get('native_pack_refs', {})]
            row['aspects'] = aspects
            if len(aspects) == 1:
                row['aspect'] = aspects[0]
            spec = _sample_spec(identifier, method['revision'])
            from .preview_assets import preview_url
            preview_url(spec['video'])
            effect_sample_path(identifier, 'poster', data_dir, method['revision'])
            row.update(available=True, sample={'available': True, 'duration': spec['duration']})
        except MediaFailure as exc:
            row['unavailable_reason'] = str(exc)
        limitation = execution_limitation(identifier)
        if limitation:
            row.update(available=False, unavailable_reason=limitation, capabilities={'revise': False, 'retry': False})
        row['catalog_ready'] = bool(row['available'] and row['sample'].get('available'))
        rows.append(row)
    from .edit_template_library import library
    remote = library(data_dir).state() if data_dir is not None else {"items": []}
    import time
    for item in remote.get("items", []) if remote.get("expires", 0) > time.time() else []:
        try:
            require_entry(item)
        except MediaFailure:
            continue
        if metadata_only:
            ready, reason = False, "正在检查模板，请稍候。"
        else:
            try:
                from .motiongit_content import descriptor
                require_package(descriptor(library(data_dir).package(item), item))
                ready, reason = True, ""
            except MediaFailure:
                ready, reason = False, "请先准备此模板。"
        rows.append({**item, "family": "remote", "available": ready, "catalog_ready": True,
                     "unavailable_reason": reason, "verification_pending": metadata_only, "sample_kind": "native", "capabilities": {"revise": False, "retry": True},
                     "sample": {"available": True, "duration": item["duration"]}})

    return rows


def resolve_harness_effect(identifier, revision, data_dir, *, new_task=True):
    from .edit_template_library import effect
    from .motiongit_content import descriptor
    if (not isinstance(identifier, str) or not identifier.startswith('tpl.motiongit-')
            or identifier.startswith('tpl.motiongit-615.')):
        raise MediaFailure('edit_template_unavailable', WITHDRAWN)
    item = effect(identifier, revision, data_dir, new_task=new_task)
    if item.get("profile") in ("community-native-v1","motiongit-personal-v1"):
        return item
    require_entry(item)
    require_package(descriptor(item['root'], item))
    return item


@measured('catalog_readiness')
def method_capability(app, user, identifier, *, require_transcription=True):
    return _harness_capability(app, user, identifier)


def resume_method_capability(app, user, identifier, *, revision=None):
    return _harness_capability(app, user, identifier, revision, new_task=False)


def _harness_capability(app, user, identifier, revision=None, *, new_task=True):
    from .local_agent import cli_command
    from .media import load_config
    from .motiongit_content import capability as content_capability
    if (not isinstance(identifier, str) or not identifier.startswith('tpl.motiongit-')
            or identifier.startswith('tpl.motiongit-615.')):
        return {'available': False, 'message': WITHDRAWN, 'supports_segmentation': False}
    try:
        data_dir = app.state.settings.data_dir
        item = resolve_harness_effect(identifier, revision, data_dir, new_task=new_task)
        agent = app.state.local_agent_config(user)
        if agent.provider not in ('codebuddy','codex'):
            raise ValueError()
        cli_command(agent.provider, agent.executable)
        if item.get("profile")=="motiongit-personal-v1":
            from .community_runtime.motion_packages import readiness
            return readiness(item,load_config(app.state.store,user))
        if item.get("profile")=="community-native-v1":
            import shutil
            config = load_config(app.state.store, user)
            ok = all(shutil.which(config.get(k) or k) for k in ("ffmpeg","ffprobe"))
            return {"available":ok, "message":"" if ok else "请先准备 FFmpeg 和 FFprobe。","max_seconds":600,"supports_segmentation":False}
        return content_capability(data_dir, user, item, load_config(app.state.store, user))
    except MediaFailure as exc:
        return {'available': False, 'message': exc.message, 'supports_segmentation': False}
    except ValueError:
        return {'available': False, 'message': '请先完成 AI 剪辑准备。', 'supports_segmentation': False}


@read_projection
@measured('editing_environment')
def capability(app, user):
    from .edit_template_library import library
    from .community_runtime.templates import community_dir, catalog
    if community_dir(app.state.settings.data_dir):
        ready=method_capability(app,user,next(catalog())["id"])
        if ready["available"]:
            return {**ready,"methods":{"templates":ready,"kinetic":ready}}
    data = library(app.state.settings.data_dir).state()
    for item in data.get('items', []):
        if item.get('profile') in PROFILES:
            ready = method_capability(app, user, item['id'])
            if ready['available']:
                return {**ready, 'methods': {'templates': ready, 'kinetic': ready}}
    return {'available': False, 'message': '请先准备目录中的剪辑模板。', 'supports_segmentation': False}


def describe_job(job):
    retired = history_fields(job)
    if retired:
        identifier = job.get('effect_id') or job.get('inputs', {}).get('options', {}).get('effect_id')
        job.update(retired, effect_name=RETIRED_NAMES.get(identifier, '历史剪辑'), effect_family='retired')
        return job
    identifier = job.get("effect_id") or job.get("inputs", {}).get("options", {}).get("effect_id")
    if identifier:
        if identifier.startswith("tpl."):
            name = job.get("template_name") or job.get("_runner_inputs", {}).get("template_metadata", {}).get("name", "AI剪辑模板")
            job.update(effect_name=name, effect_family="remote", effect_capabilities={"revise": not identifier.startswith(("tpl.kinetic-", "tpl.motiongit-")), "retry": True})
            return job
        job.update(effect_name=NAMES.get(identifier, "历史剪辑 " + identifier),
                   effect_family="adu" if identifier in ADU_IDS else "video-talkcraft" if identifier == "video-talkcraft" else "legacy",
                   effect_capabilities={"revise": False, "retry": False})
    return job


from .edit_execution_host import tracked

@tracked('editing-dispatch')
def render_method(app, user, job, directory, stop, progress, *, update=None):
    from .video_asr import AsrFailure
    from .ai_edit_alignment import AlignmentFailure
    from .ai_edit import AiEditFailure
    stamp = job.get("_session_stamp")
    session_changed = lambda: stamp is not None and stamp != app.state.local_agent_session_stamp()
    original_stop = stop
    if stamp is not None:
        class SessionStop:
            def is_set(self): return original_stop.is_set() or session_changed()
            def wait(self, seconds): return original_stop.wait(seconds) or session_changed()
        stop = SessionStop()
    try:
        return _render_method(app, user, job, directory, stop, progress, update=update)
    except (AsrFailure, AlignmentFailure, AiEditFailure) as exc:
        raise MediaFailure(exc.code, exc.message) from None
    except MediaFailure as exc:
        if session_changed():
            raise MediaFailure("session_changed", "登录状态已变化，剪辑已停止，请重新登录后继续") from None
        from .edit_execution_errors import failure_facts
        exc.details.setdefault('execution_error',failure_facts('edit',exc))
        raise


def _render_method(app, user, job, directory, stop, progress, *, update=None):
    from .edit_recovery import is_recoverable_local_edit
    from .motiongit_content import render

    inputs = job['_runner_inputs']
    if not is_recoverable_local_edit(job, directory):
        raise MediaFailure('editing_engine_retired', '原剪辑方式已停止使用，请选择当前模板新建剪辑。')
    if inputs.get('engine') not in (None, 'kinetic'):
        raise MediaFailure('input_changed', '剪辑执行配置与原任务不一致，请重新选择。')
    method = resolve_harness_effect(inputs.get('effect_id'), inputs.get('effect_revision'),
                                    app.state.settings.data_dir, new_task=False)
    expected = job.get('_edit_method_snapshot') or job.get('_effect')
    if expected and any(method.get(key) != value for key, value in expected.items()):
        raise MediaFailure('effect_changed', '所选剪辑方式已变化，请重新选择')
    if inputs.get('article_long'):
        from pathlib import Path
        from .article_short import REVISION, TEMPLATE
        from .edit_execution_host import lease
        from .feature_trust import FeatureError
        from .long_edit import render_long_edit
        from .motiongit_native import runtime, runtime_config
        if (method['id'], method['revision']) != (TEMPLATE, REVISION) or inputs.get('presenter_mode') != 'narration' or not inputs.get('article_source'):
            raise MediaFailure('input_changed', '文章长片的模板或配音来源已变化，请重新选择。')
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        native, _, _ = runtime(app.state.settings.data_dir)
        job = {**job, '_config': runtime_config(native, job['_config'])}
        def render_segment(app, user, child, attempt, stop, progress, *, update=None):
            return render(app, user, child, attempt, stop, progress, method)
        try:
            with lease(directory / 'article-long-execution.lock'):
                return render_long_edit(app, user, job, directory, stop, progress,
                                        update=update, render_segment=render_segment, article=True)
        except FeatureError as exc:
            raise MediaFailure('motion_prepare_busy', '原任务正在制作或核对，请等待当前操作结束。') from exc
    return render(app, user, job, directory, stop, progress, method)
