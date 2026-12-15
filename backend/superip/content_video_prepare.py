"""Video-grounded publication candidates; never saves or publishes a work."""
from __future__ import annotations
from .ai_policies import render_policy

import base64
import json
from pathlib import Path
import subprocess
from threading import Event

from pydantic import Field

from .ai_edit_publishing import run_agent_json
from .local_text_results import cached_result, publication_fields
import hashlib
from .content_center import ContentCenterError
from .ip_profile import StrictInput
from .local_agent import cli_command
from .media import load_config
from .media_runner import MediaFailure, probe_media
from .production_cover import render_cover
from .video_asr import AsrFailure, transcribe


class Candidate(StrictInput):
    title: str = Field(min_length=1, max_length=180)
    description: str = Field(min_length=1, max_length=4000)
    tags: list[str] = Field(max_length=10)
    cover_lines: list[str] = Field(max_length=3)


class SessionStop(Event):
    def __init__(self, guard):
        super().__init__()
        self.guard = guard

    def is_set(self):
        self.guard()
        return super().is_set()

    def wait(self, timeout=None):
        self.guard()
        return super().wait(timeout)


def prepare_video(app, user, path: Path, fields, directory: Path, guard, *, progress=lambda stage: None, partial=lambda value: None, agent_config=None):
    """Synchronous bounded worker; the HTTP adapter runs it off the event loop."""
    guard()
    config = load_config(app.state.store, user)
    agent = agent_config or app.state.local_agent_config(user)
    if agent.provider not in ('codebuddy','codex'):
        raise ContentCenterError(409, 'model_unavailable', '请在本地 AI 设置中选择并测试 WorkBuddy 后生成发布信息')
    try:
        cli_command(agent.provider, agent.executable)
    except ValueError:
        raise ContentCenterError(409, 'model_unavailable', '请先在本地 AI 设置中配置并测试 WorkBuddy') from None
    stop = SessionStop(guard)
    warnings, transcript = [], ''
    with path.open('rb') as source:
        source_hash = hashlib.file_digest(source, 'sha256').hexdigest()
    progress('正在检查视频')
    try:
        info = probe_media(path, config.get('ffprobe') or 'ffprobe')
        if not info.get('has_video') or not info.get('duration'):
            raise ContentCenterError(400, 'invalid_video', '文件中没有有效的视频画面')
        if info['duration'] > 1800:
            raise ContentCenterError(400, 'video_too_long', '本次 AI 补全支持 30 分钟以内视频；可手动填写后导入')
        if info.get('has_audio'):
            try:
                progress('正在识别视频语音')
                transcript = cached_result(directory, 'speech', {'source': source_hash, 'python': config.get('asr_python'), 'model': config.get('asr_model_dir')},
                    lambda: transcribe(path, directory / 'asr', stop, config=config, timeout=600), check=guard)['text']
            except AsrFailure as exc:
                if not fields.context.strip():
                    raise ContentCenterError(409, exc.code, exc.message + '；也可展开补充说明，填写视频内容后重试') from exc
                warnings.append('语音转写不可用，本次文案仅依据你补充的内容说明。')
        elif not fields.context.strip():
            raise ContentCenterError(409, 'context_required', '视频没有音轨，请在补充说明中描述画面内容后生成')
        if len(transcript) > 24000:
            raise ContentCenterError(409, 'transcript_too_long', '视频转写超出本次生成长度，请缩短视频或手动填写发布信息')
        platform = {'general': '跨平台通用草稿', 'douyin': '抖音', 'wxSph': '视频号', 'xhs': '小红书', 'bilibili': 'B站'}[fields.platform]
        prompt = (
            render_policy('content-video-prepare.prepare-video.1', None, {'v0': f'{platform}', 'v1': json.dumps({'transcript': transcript, 'user_context': fields.context}, ensure_ascii=False)})
        )
        guard()
        progress('正在生成标题与简介')
        def generate():
            metrics = {}
            raw = run_agent_json(agent, prompt, directory, app=app, user=user, stop=stop, on_metrics=metrics.update)
            candidate, notes = publication_fields(raw, title_limit=180, description_limit=4000)
            return {'candidate': candidate, 'warnings': notes, 'execution': metrics}
        generated = cached_result(directory, 'publication', {'source': source_hash, 'platform': fields.platform,
            'context': fields.context, 'model': agent.model}, generate, check=guard)
        candidate = Candidate.model_validate(generated['candidate'])
        warnings.extend(generated['warnings'])
        partial({'candidate': candidate.model_dump(), 'covers': {}, 'transcript': transcript,
                 'warnings': warnings, 'source': 'speech_transcript' if transcript else 'user_context', 'platform': fields.platform})
        covers = {}
        sizes = {'3:4': (900, 1200), '9:16': (900, 1600), '16:9': (1280, 720), '4:3': (1200, 900)}
        if not candidate.cover_lines:
            warnings.append('未生成合适的封面文字，标题和简介可直接使用，也可手动上传封面。')
        for kind, ratio in [('portrait', fields.portrait_ratio), ('landscape', fields.landscape_ratio)] if candidate.cover_lines else []:
            guard()
            progress('正在准备' + ('竖版' if kind == 'portrait' else '横版') + '封面')
            width, height = sizes[ratio]
            try:
                result = render_cover({'video': {'path': str(path)}, 'width': width, 'height': height,
                    'at': min(1.0, info['duration'] / 3), 'template': 'default',
                    'layers': [{'text': text, 'x': width / 2, 'y': height * .68 + index * height * .09,
                                'font_size': min(width * .065, height * .085), 'color': '#E1C590'}
                               for index, text in enumerate(candidate.cover_lines)]},
                    directory / kind, config, stop, lambda *_: None)
                covers[kind] = {'mime': 'image/png', 'base64': base64.b64encode(Path(result['path']).read_bytes()).decode(),
                                'width': width, 'height': height}
            except (MediaFailure, OSError):
                warnings.append(('竖版' if kind == 'portrait' else '横版') + '封面生成失败，可手动上传；文字草稿已保留。')
        guard()
        return {'candidate': candidate.model_dump(), 'covers': covers, 'transcript': transcript,
                'warnings': warnings, 'source': 'speech_transcript' if transcript else 'user_context',
                'platform': fields.platform, 'execution': generated.get('execution', {})}
    except TimeoutError as exc:
        raise ContentCenterError(409, 'metadata_timeout', str(exc) if getattr(exc, 'category', None) == 'text_timeout'
            else '发布文案等待超时，已识别内容已保留，可稍后继续原任务') from exc
    except MediaFailure as exc:
        raise ContentCenterError(409, exc.code, exc.message) from exc
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        raise ContentCenterError(409, 'generation_failed',
            str(exc) if isinstance(exc, RuntimeError) else '发布信息生成失败，请检查模型连接后重试，或手动填写') from exc
