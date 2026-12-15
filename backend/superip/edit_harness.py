"""Full-harness MotionGit executor (docs/contracts/ai-edit-full-harness-v1-proposal-20261116.md).

The host prepares a ready-to-use workspace and verifies the delivered film.
CodeBuddy reads the template's own guide, runs its native commands, reads the
complete errors and corrects itself. The host contains no template-specific rules.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile

from .media_runner import MediaFailure, probe_media, run_command, verify_video_decode
from .motiongit_helper import write

POLICY = 'motiongit-harness.run.1'
STATE = 'harness-state.json'
WORKSPACE = 'harness'
DEFAULT_MODEL = 'deepseek-v4.1-flash'
STALL_SECONDS = 1200
TRANSIENT_RESUMES = 6
EMPTY_RESUMES = 3
ACCEPTANCE_RESUMES = 4
DOC_SUFFIXES = {'.md', '.json', '.txt', '.yaml', '.yml', '.schema', '.csv', '.srt', '.html', '.css', '.svg'}
DOC_SKIP = ('content/objects/', 'brand/', 'vendor/', 'node_modules/', 'core/', 'locales/')
# File tools stay inside the workspace; everything else (web, sub-agents,
# paid media, messaging, interactive questions) is not part of editing.
ALLOWED_BUILTINS = 'Bash,PowerShell,Read,Write,Edit,MultiEdit,Glob,Grep,LS,TodoWrite,ToolSearch,DeferExecuteTool'
DENIED_BUILTINS = ','.join((
    'WebFetch', 'WebSearch', 'Task', 'Agent', 'Skill', 'SkillManage', 'NotebookEdit', 'REPL', 'ComputerUse',
    'ImageGen', 'VideoGen', 'Artifact', 'ArtifactControl', 'EnterWorktree', 'LeaveWorktree', 'TaskCreate', 'TaskGet',
    'TaskUpdate', 'TaskList', 'TaskStop', 'TaskOutput', 'TeamCreate', 'TeamDelete', 'SendMessage', 'SendUserMessage',
    'WeChatReply', 'WeComReply', 'PushNotification', 'CronCreate', 'CronDelete', 'CronList', 'Workflow', 'Monitor',
    'A2AGetAgentCard', 'A2ASendMessage', 'A2AGetTask', 'A2ACancelTask', 'MessageColleague', 'SpeakInChannel',
    'AskUserQuestion', 'AskUserForStructuredInput', 'EnterPlanMode', 'ExitPlanMode',
))
ENVIRONMENT_CODES = re.compile(r'^(?:runtime_unavailable|runtime_startup_timeout|motion_(?:download|hash|certificate|permission|space|cache|dependency|network|source)\w*|'
                               r'motion_prepare_busy|motion_output_save_failed|render_encoder_disconnected|disk_full|access_denied)$')

FRIENDLY = {
    'harness_disk_space': '磁盘空间不足：{detail}。请清理磁盘后点「继续剪辑」，已完成的部分会保留。',
    'harness_login_required': 'AI 剪辑需要连接所选 AI 工具。请在设置中心登录 后点「继续剪辑」。',
    'studio_auth_required': 'AI 工具登录已失效。请在设置中心重新登录后点「继续剪辑」，已完成的部分会保留。',
    'studio_quota_required': '当前 AI 工具额度不足，AI 剪辑已暂停。恢复后点「继续剪辑」，已完成的部分会保留。',
    'studio_rate_limited': 'AI 服务持续繁忙，已多次等待重试仍未恢复。请稍后点「继续剪辑」，已完成的部分会保留。',
    'agent_connection_lost': 'AI 服务连接多次中断。请检查网络后点「继续剪辑」，已完成的部分会保留。',
    'harness_environment': '剪辑组件未准备好：{detail}。请到设置中心检查剪辑组件后继续原任务。',
    'studio_tools_timeout': '等待剪辑工具连接超时。已完成的片段已保留，请检测剪辑连接后继续原任务。',
    'studio_tools_unavailable': '剪辑工具连接未建立。已完成的片段已保留，请检测剪辑连接后继续原任务。',
    'harness_cannot_complete': '这个模板无法完成本次素材：{detail}。建议更换模板；完整制作过程可在「查看制作过程」中查看。',
    'harness_stalled': 'AI 剪辑长时间没有进展，已暂停：{detail}。已完成的部分已保存，可点「继续剪辑」，或查看制作过程。',
    'harness_acceptance': '成片多次未通过完整性检查：{detail}。已完成的部分已保存，可点「继续剪辑」，或查看制作过程。',
    'harness_agent_failed': 'AI 剪辑未完成：{detail}。完整制作过程已保存，可点「查看制作过程」或导出故障资料。',
}


def friendly(code, detail=''):
    template = FRIENDLY.get(code, FRIENDLY['harness_agent_failed'])
    return template.format(detail=(detail or '原因见制作过程').strip().rstrip('。'))


# ---------------------------------------------------------------- selection

def settings():
    from .ai_policies import parameters_for
    try:
        return parameters_for('motiongit-harness.run.1') or {}
    except Exception:
        return {}


PROFILES = frozenset({'motiongit-content-v1', 'motiongit-content-v2'})
EXECUTOR = 'harness-v1'
WITHDRAWN = '此剪辑模板当前不可用于新任务，已有结果保留。请选择目录中的其他模板。'


def require_entry(item):
    if item.get("profile")=="community-native-v1":
        from .community_runtime.templates import bundled
        if bundled(item.get("id"),item.get("revision")):
            return
    if (item.get('profile') not in PROFILES or not item.get('id', '').startswith('tpl.motiongit-')
            or item['id'].startswith('tpl.motiongit-615.')):
        raise MediaFailure('edit_template_unavailable', WITHDRAWN)


def supports_package(meta):
    runtime = meta['runtime']
    return runtime.get('hostProfile', runtime.get('profile')) == 'native-python-node/1' and isinstance(runtime.get('splitRoot'), dict) and runtime['splitRoot'].get('schema') == 'motiongit-split-root/1'


def require_package(meta):
    if not supports_package(meta):
        raise MediaFailure('edit_template_unavailable', WITHDRAWN)


def require_duration(template, seconds):
    limits = template.get('limits', {})
    low, high = limits.get('min_seconds', .25), min(limits.get('max_seconds', 600), 600)
    if not low - .05 <= seconds <= high + .05:
        raise MediaFailure('template_duration_unsupported',
                           f'此模板支持{low:g}至{high:g}秒的素材，请选择匹配的模板。')


def verified_cached_path(directory, result):
    from .read_verification import file_digest
    directory = Path(directory).resolve()
    path = Path(result.get('result', {}).get('path', ''))
    if (path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(directory)
            or file_digest(path) != result.get('output_sha256')):
        raise MediaFailure('edit_cache_changed', '原成片文件校验未通过，原任务和记录已保留。')
    return path


def require_workspace(directory):
    directory = Path(directory)
    if not (directory / STATE).is_file() and (
        any((directory / name).exists() for name in ('motion-agent-state.json', 'content-result.json', 'long-edit.json'))
        or any(directory.glob('instance-*'))
    ):
        raise MediaFailure('editing_engine_retired', '原剪辑方式已停止使用，已有结果保留。请选择当前模板新建剪辑。')


# ---------------------------------------------------------------- executor

class Executor:
    def __init__(self, app, user, job, directory, stop, progress, template, runtime):
        self.app, self.user, self.job, self.stop, self.progress_cb = app, user, job, stop, progress
        self.template, self.runtime = template, runtime
        self.directory = Path(directory)
        self.workspace = self.directory / WORKSPACE
        self.instance = self.workspace / 'instance'
        self.inputs = self.instance / 'inputs'
        self.output_dir = self.workspace / 'output'
        self.logs = self.workspace / 'logs'
        self.state_path = self.directory / STATE
        self.events_path = self.workspace / 'events.jsonl'
        self.options = settings()
        self.state = self._load_state()
        self.voice = None
        self.source = None
        self.info = None
        self.transcript_failure = None
        self._percent = 20
        self._events_lock = threading.Lock()

    # -- persistence ------------------------------------------------------
    def _load_state(self):
        if self.state_path.is_file():
            state = json.loads(self.state_path.read_text(encoding='utf-8'))
            if state.get('template_revision') != self.template['revision']:
                raise MediaFailure('motion_checkpoint_changed', '原任务使用的模板版本已变化，原工作区和已有结果已保留。请新建任务。')
            return state
        return {'schema': 'superip-edit-harness/1', 'executor': 'harness-v1', 'template_id': self.template.get('id'),
                'template_revision': self.template['revision'], 'created_at': time.time(), 'sessions': [],
                'attempts': 0, 'resumes': {}, 'usage': {}, 'result': None, 'last_failure': None}

    def store(self):
        write(self.state_path, self.state)

    def journal(self, kind, value):
        row = {'t': time.time(), 'kind': kind, **value}
        with self._events_lock:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with self.events_path.open('a', encoding='utf-8') as file:
                file.write(json.dumps(row, ensure_ascii=False, default=str) + '\n')

    def host_event(self, kind, message, data=None):
        self.journal('host', {'event': kind, 'message': message, **({'data': data} if data else {})})
        if kind in {'command_failed', 'acceptance_failed'}:
            counters = self.state.setdefault('report_counts', {})
            counters[kind] = counters.get(kind, 0) + 1
            self.store()
        if kind in {'command'}:
            self.progress(message, None)

    def progress(self, message, percent):
        if isinstance(percent, (int, float)):
            self._percent = max(self._percent, min(92, int(percent)))
        else:
            self._percent = min(90, self._percent + 1)
        try:
            self.progress_cb(message, self._percent)
        except Exception:
            pass

    def agent_progress(self, message, percent):
        self.journal('progress', {'message': message, 'percent': percent})
        self.progress(message, percent)

    def command_timeout(self, operation):
        return 7200 if operation in {'render', 'prepare', 'setup'} else 1800

    @staticmethod
    def environment_code(code):
        return bool(ENVIRONMENT_CODES.match(code or ''))

    # -- workspace -----------------------------------------------------
    def prepare(self):
        from .edit_execution_host import phase
        phase('source_preparation')
        self.progress('正在准备素材', 8)
        from .motiongit_content_render import input_files
        source_root, source, voice, info, rows, files = input_files(self.job, self.directory, self.runtime, self.stop)
        self.source, self.voice, self.info, self.rows, self.files = source, voice, info, rows, files
        self.precheck()
        phase('template_preparation')
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.logs.mkdir(exist_ok=True)
        self.output_dir.mkdir(exist_ok=True)
        if not self.instance.is_dir():
            self.progress('正在创建剪辑工程', 10)
            self.runtime.call('new', instance=self.instance)
        self.inputs.mkdir(parents=True, exist_ok=True)
        self.extract_documents()
        self.normalize_inputs(source_root)
        self.prepare_environment()
        self.write_task()
        self.store()

    def precheck(self):
        options = self.options
        size = sum(Path(p).stat().st_size for p in [self.source] if p and Path(p).is_file())
        required = int(options.get('min_free_bytes') or 0) or max(3 * 1024**3, size * 8)
        try:
            free = shutil.disk_usage(self.directory).free
        except OSError:
            free = None
        if free is not None and free < required:
            drive = Path(self.directory).anchor or str(self.directory)
            raise MediaFailure('harness_disk_space', friendly('harness_disk_space',
                               f'{drive} 剩余 {free / 1024**3:.1f} GB，本次剪辑约需 {required / 1024**3:.1f} GB'),
                               details={'free_bytes': free, 'required_bytes': required})
        config = self._channel()
        if getattr(config, 'provider', '') not in ('codebuddy','codex'):
            raise MediaFailure('harness_login_required', friendly('harness_login_required'))
        from .local_agent import cli_command
        try:
            cli_command(config.provider, getattr(config, 'executable', ''))
        except ValueError:
            raise MediaFailure('harness_login_required', friendly('harness_login_required')) from None

    def extract_documents(self):
        """Public guide, schemas and notes as plain files the agent can Read/Grep."""
        target = self.workspace / 'template'
        marker = target / '.revision'
        if marker.is_file() and marker.read_text(encoding='utf-8') == self.template['revision']:
            return
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
        with zipfile.ZipFile(Path(self.runtime.root) / 'content.zip') as archive:
            for info in archive.infolist():
                name = info.filename
                path = PurePosixPath(name)
                if info.is_dir() or path.is_absolute() or '..' in path.parts or name.startswith(DOC_SKIP):
                    continue
                if path.suffix.lower() not in DOC_SUFFIXES or info.file_size > 2 * 1024 * 1024:
                    continue
                destination = target.joinpath(*path.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(info))
        marker.write_text(self.template['revision'], encoding='utf-8')

    def normalize_inputs(self, source_root):
        """One media clock for everything: template fps, video covers the complete narration."""
        from .read_verification import file_digest
        from .edit_media_clock import probe as probe_clock
        ffmpeg, ffprobe = self.runtime.config['ffmpeg'], self.runtime.config['ffprobe']
        voice = self.inputs / 'voice.wav'
        if not voice.is_file() or file_digest(voice) != file_digest(self.voice):
            _link(self.voice, voice)
        audio = probe_clock(voice, ffprobe)['tracks']['audio']['duration']
        rate = self.runtime.meta['output'].get('fps') or {'num': 30, 'den': 1}
        fps = rate['num'] / rate['den']
        frames = math.ceil(audio * fps - 1e-7)
        self.narration_seconds = audio
        output = self.runtime.meta['output']
        self.state.update(narration_seconds=audio,
                          aspect='landscape' if output['width'] > output['height'] else 'portrait')
        self.store()
        self.fps = fps
        manifest = {'narration': {'path': 'inputs/voice.wav', 'seconds': round(audio, 6), 'frames_at_template_fps': frames},
                    'fps': rate, 'files': []}
        presenter = None
        if self.info.get('has_video') and self.job['_runner_inputs'].get('presenter_mode') != 'narration':
            presenter = self.inputs / 'presenter.mp4'
            if not presenter.is_file():
                self.progress('正在对齐人物画面与口播', 9)
                temporary = presenter.with_name('presenter.partial.mp4')
                temporary.unlink(missing_ok=True)
                run_command([ffmpeg, '-v', 'error', '-y', '-i', str(self.source), '-i', str(voice),
                             '-map', '0:v:0', '-map', '1:a:0',
                             '-vf', f'fps={rate["num"]}/{rate["den"]},tpad=stop_mode=clone:stop_duration=5',
                             '-frames:v', str(frames), '-c:v', 'libx264', '-crf', '17', '-preset', 'medium',
                             '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', str(temporary)],
                            cwd=self.directory, env=self.runtime.env, log=self.logs / 'normalize-presenter.log',
                            stop=self.stop, timeout=3600, owned_tree=True)
                os.replace(temporary, presenter)
            clock = probe_clock(presenter, ffprobe)
            manifest['presenter'] = {'path': 'inputs/presenter.mp4', 'video_seconds': round(clock['tracks']['video']['duration'], 6),
                                     'frames': frames, 'fps': rate,
                                     'note': '人物画面已按模板帧率重采样，并补齐到不短于口播的精确帧数。'}
        for item in self.files:
            role = item.get('role', '')
            if role in {'audio.primary', 'video.presenter'} or item.get('host_bound'):
                continue
            original = Path(source_root) / item['path']
            if not original.is_file():
                continue
            target = self.inputs / original.name
            if not target.exists():
                _link(original, target)
            row = {'path': 'inputs/' + original.name, 'role': role}
            row.update({k: item[k] for k in ('name', 'description', 'width', 'height', 'duration', 'format', 'count', 'fields', 'article_usage') if k in item})
            manifest['files'].append(row)
        script = str(self.job['_runner_inputs'].get('text') or self.job['_runner_inputs'].get('script') or '').strip()
        if script:
            (self.inputs / 'script.txt').write_text(script, encoding='utf-8')
            manifest['script'] = 'inputs/script.txt'
        if self.rows:
            write(self.inputs / 'transcript.json', {'source': 'task', 'sentences': self.rows})
            manifest['transcript'] = 'inputs/transcript.json'
        write(self.inputs / 'manifest.json', manifest)
        self.manifest = manifest

    def prepare_environment(self, force=False):
        """D5: dependencies are the host's job, done before the model starts."""
        if not force and self.state.get('environment_ready'):
            if not self.runtime.needs_local_setup():
                return
        self.progress('正在准备剪辑组件', 12)
        self.journal('host', {'event': 'environment', 'message': '准备模板运行环境'})
        commands = self._guide_commands()
        if 'setup' in commands or self.runtime.needs_local_setup():
            from .edit_harness_tools import split_command, resolve_args
            args = []
            if 'setup' in commands:
                _, _, args = split_command(commands['setup'])
                args = resolve_args(args, self.workspace, self.instance)
            self.runtime.call('setup', *args, instance=self.instance, timeout=7200)
        self.state['environment_ready'] = True
        self.store()

    def _guide_commands(self):
        from .motiongit_content import document
        try:
            manifest = document(self.runtime.root, 'motion.json')
            guide = document(self.runtime.root, manifest.get('ai', {}).get('guide', 'guide.json'))
        except MediaFailure:
            return {}
        commands = guide.get('commandsWindows') if os.name == 'nt' and isinstance(guide.get('commandsWindows'), dict) else None
        commands = commands or guide.get('commands') or {}
        return {key: value for key, value in commands.items() if isinstance(value, (str, list))}

    def write_task(self):
        meta = self.runtime.meta
        output = meta['output']
        inputs = self.job['_runner_inputs']
        layout = '横屏' if output['width'] > output['height'] else '竖屏'
        lines = [
            '# 本次剪辑任务', '',
            f'- 模板：{self.template.get("name", self.template.get("id"))}（版本 {self.template["revision"][:12]}）',
            f'- 画幅：{layout} {output["width"]}×{output["height"]}，模板帧率 {self.fps:g} fps',
            f'- 制作模式：{"保留人物出镜" if "presenter" in self.manifest else "无人物（纯口播配画面）"}',
            f'- 口播总时长：{self.narration_seconds:.3f} 秒（成片必须完整覆盖，误差不超过 1 帧）', '',
            '## 目录', '',
            '- `template/`：模板的公开说明、指南（guide.json）、参数 schema 和参考文档。只读，先从这里的 README / guide.json 开始读。',
            '- `instance/`：本次制作实例（已创建好，不要再运行 `new`）。参数、规划、工程都写在这里。',
            '- `instance/inputs/`：本次输入素材（已规整），清单见 `instance/inputs/manifest.json`。模板命令里的 `<inputs>` / `@vault` 指这里。',
            ('- 请把本次模板 render 的原始输出路径直接交给 finish，保留该文件，不移动或另存。'
             if hasattr(self.runtime, 'verify_delivery') else '- `output/`：最终成片放这里（推荐 `output/final.mp4`）。'),
            '- `logs/`：宿主日志。', '',
            '## 输入素材', '',
            '```json', json.dumps(self.manifest, ensure_ascii=False, indent=2), '```', '',
        ]
        article = inputs.get("article_source")
        if article:
            lines += ['## 文章来源', '', json.dumps(article, ensure_ascii=False), '',
                      '原文候选可按正文选择。article_usage 为 required 的每张图必须清楚出现在最终成片，不能用文字或其他图替代。', '']
        if self.job.get('_long_edit_context'):
            from .long_edit_engine import direction
            lines += ['## 全片与本段的关系', '', direction(self.job['_long_edit_context']), '']
        request = str(inputs.get('instruction') or inputs.get('requirement') or inputs.get('note') or '').strip()
        if request:
            lines += ['## 用户要求', '', request, '']
        commands = self._guide_commands()
        if commands:
            lines += ['## 模板命令（来自模板指南）', '',
                      '用 `motion` 工具运行，参数照抄下面的写法即可，`<personal.motion>`、`--instance` 会自动绑定；',
                      '`<instance>` 写 `instance`，`<inputs>` 写 `instance/inputs`，`<params.json>` 写 `instance/parameters.json`。', '']
            lines += [f'- {key}: `{value if isinstance(value, str) else " ".join(map(str, value))}`' for key, value in commands.items()]
            lines.append('')
        lines += ['## 交付要求', '',
                  '1. 原稿内容、事实、人物不能改；口播使用 `instance/inputs/voice.wav`（或人物视频自带的同一段原声），完整保留，不加速、不裁剪。',
                  '2. 成片画幅与上面一致，时长覆盖完整口播；口播结束后不要再播模板示例、宣传或演示内容。',
                  '3. 渲染完成后调用 `finish(status="completed", output=..., narration_included=...)`。',
                  '4. 运行环境问题（命令找不到、依赖/浏览器装不上、磁盘写不进）不要自己修系统，调用 `finish(status="environment_error")`。',
                  '5. 确认模板无法完成本次素材时，调用 `finish(status="cannot_complete")` 并说明原因。', '']
        (self.workspace / 'TASK.md').write_text('\n'.join(lines), encoding='utf-8')

    # -- tools callbacks -------------------------------------------------
    def transcript(self):
        target = self.inputs / 'transcript.json'
        if target.is_file():
            value = json.loads(target.read_text(encoding='utf-8'))
            self.transcript_failure = None
            return {'ok': True, 'path': 'instance/inputs/transcript.json', 'sentences': len(value.get('sentences', []))}
        if self.transcript_failure is not None:
            failure = self.transcript_failure
            return {'ok': False, 'code': failure.code, 'error': failure.message}
        self.progress('正在识别口播文字', None)
        from .adu_edit_runtime import _transcript
        try:
            rows = _transcript(self.job['_runner_inputs'], self.source, self.directory, self.runtime.config, self.stop)
        except MediaFailure as failure:
            if failure.code not in {'transcript_required', 'cancelled'}:
                self.transcript_failure = failure
            return {'ok': False, 'code': failure.code, 'error': failure.message}
        self.transcript_failure = None
        write(target, {'source': 'asr', 'sentences': rows})
        return {'ok': True, 'path': 'instance/inputs/transcript.json', 'sentences': len(rows)}

    def inspect_media(self, relative):
        path = (self.workspace / relative).resolve()
        if not path.is_relative_to(self.workspace.resolve()) or not path.is_file():
            return {'ok': False, 'error': '文件不在工作区内或不存在'}
        from .edit_media_clock import probe as probe_clock
        try:
            clock = probe_clock(path, self.runtime.config['ffprobe'])
            basic = probe_media(path, self.runtime.config['ffprobe'])
        except (MediaFailure, ValueError) as exc:
            return {'ok': False, 'error': str(exc)}
        return {'ok': True, 'width': basic['width'], 'height': basic['height'], 'duration': clock['duration'],
                'tracks': {k: {f: v.get(f) for f in ('start', 'duration', 'rate', 'frames', 'codec', 'sample_rate')}
                           for k, v in clock['tracks'].items()}}

    def output_path(self, value):
        path = (self.workspace / value).resolve() if value else None
        if not path or not path.is_relative_to(self.workspace.resolve()) or not path.is_file():
            raise ValueError('output 必须是工作区内已存在的成片文件（例如 output/final.mp4）')
        return path

    # -- the session loop -------------------------------------------------
    def run(self):
        if self.state.get('result'):
            cached = self._cached_result()
            if cached:
                return cached
        note = self._continuation_note()
        if self.state.get('last_failure'):
            # A new attempt is running: keep the history, clear the current failure.
            self.state.setdefault('previous_failures', []).append(self.state['last_failure'])
            self.state['last_failure'] = None
            self.store()
        try:
            self.prepare()
            return self._loop(note)
        except MediaFailure as exc:
            if not self.state.get('last_failure'):
                self.state['last_failure'] = {'code': exc.code, 'detail': '', 'message': exc.message, 'at': time.time()}
                self.store()
                self.journal('host', {'event': 'failed', 'message': exc.message, 'data': {'code': exc.code}})
            raise

    def _loop(self, note):
        empty = transient = acceptance = environment = fresh = 0
        while True:
            self.check_stop()
            outcome = self.session(note)
            finished, failure = outcome['finished'], outcome['failure']
            if self.transcript_failure is not None and (not finished or finished['status'] != 'completed'):
                raise self.transcript_failure
            if failure == 'resume_missing':
                # The saved conversation is gone (profile change, cleanup): start fresh with full instructions.
                fresh += 1
                if fresh > 1:
                    self.fail('harness_agent_failed', '无法恢复 AI 会话')
                self.state['force_new_session'] = True
                note = note or '这是「继续剪辑」。请先查看 instance/ 与 output/ 的现状，从中断处继续。'
                continue
            if failure in {'studio_rate_limited', 'agent_connection_lost'}:
                transient += 1
                if transient > TRANSIENT_RESUMES:
                    self.fail(failure, '')
                self.progress('AI 服务繁忙，正在等待后继续', None)
                if self.stop.wait(min(300, 20 * 2 ** transient)):
                    self.check_stop()
                note = '上次会话因 AI 服务繁忙或网络中断而停止。请先查看工作区现状（instance/ 下已有文件），从中断处继续，不要重做已完成的步骤。'
                continue
            if failure:
                self.fail(failure, outcome.get('detail', ''))
            if outcome.get('stuck'):
                self.fail('harness_stalled', outcome['stuck'])
            if not finished:
                empty += 1
                if empty > EMPTY_RESUMES:
                    self.fail('harness_stalled', 'AI 多次结束会话但没有交付成片')
                note = '你结束了会话，但还没有调用 finish。请检查工作区现状，继续完成剪辑并渲染成片，然后调用 finish。'
                continue
            empty = 0
            status = finished['status']
            if status == 'cannot_complete':
                self.fail('harness_cannot_complete', finished.get('summary', ''))
            if status == 'environment_error':
                environment += 1
                if environment > 2:
                    self.fail('harness_environment', finished.get('summary', ''))
                self.progress('正在修复剪辑组件', None)
                try:
                    self.prepare_environment(force=True)
                except MediaFailure as exc:
                    self.fail('harness_environment', exc.message)
                note = f'宿主已重新准备运行环境（你上次报告：{finished.get("summary", "")}）。请从中断处继续。'
                continue
            try:
                return self.accept(finished)
            except MediaFailure as exc:
                acceptance += 1
                self.host_event('acceptance_failed', exc.message, exc.details)
                if acceptance > ACCEPTANCE_RESUMES:
                    self.fail('harness_acceptance', exc.message)
                self.progress('成片未通过检查，AI 正在修正', None)
                note = ('宿主检查成片未通过：' + exc.message + '\n详情：' + json.dumps(exc.details, ensure_ascii=False, default=str)[:3000] +
                        '\n请修正后重新渲染，并再次调用 finish。')

    def check_stop(self):
        if self.stop.is_set():
            raise MediaFailure('cancelled', '剪辑已停止，已完成的部分已保存。')
        if self.job.get('_session_stamp') is not None and self.job['_session_stamp'] != self.app.state.local_agent_session_stamp():
            raise MediaFailure('session_changed', '登录状态已变化，剪辑已停止，请重新登录后继续。')

    def fail(self, code, detail):
        message = friendly(code, detail)
        self.state['last_failure'] = {'code': code, 'detail': detail, 'message': message, 'at': time.time()}
        self.store()
        self.journal('host', {'event': 'failed', 'message': message, 'data': {'code': code}})
        raise MediaFailure(code, message, details={'executor': 'harness-v1', 'detail': detail,
                                                   'session_log': 'harness/logs', 'workspace': WORKSPACE})

    def _continuation_note(self):
        failure = self.state.get('last_failure')
        if not self.state['sessions']:
            return None
        if failure:
            return (f'这是「继续剪辑」。上次停止原因：{failure.get("message")}。环境可能已经变化（例如已充值、已登录、已清理磁盘）。'
                    '请先查看 instance/ 与 output/ 的现状，从中断处继续，不要重做已完成的步骤。')
        return '这是「继续剪辑」。请先查看 instance/ 与 output/ 的现状，从中断处继续，不要重做已完成的步骤。'

    def _channel(self):
        from types import SimpleNamespace
        if not self.state.get("agent_channel"):
            current = self.app.state.local_agent_config(self.user)
            self.state["agent_channel"] = {"provider":current.provider, "model":current.model,
                                           "executable":current.executable}
        return SimpleNamespace(**self.state["agent_channel"])

    def _command(self, model, port, token, server, resume):
        from .local_agent import cli_command
        from .editing_agent_protocol import mcp_environment
        config = self._channel()
        cmd = cli_command(config.provider, config.executable)
        if config.provider == 'codex':
            from .channel_protocol import codex_harness
            from .edit_connection_check import tool_config
            conf = tool_config(server,port,token)['mcpServers'][server]
            return codex_harness(cmd,model,server,conf,resume, community_layout=self.template.get('profile') == 'community-native-v1')
        from .edit_connection_check import tool_config
        mcp = self.directory / ('harness-mcp-' + uuid.uuid4().hex[:12] + '.json')
        spec = tool_config(server, port, token)
        spec["mcpServers"][server]["defer_loading"] = False
        mcp.write_text(json.dumps(spec), encoding='utf-8')
        cmd += ['-p', '--agent', 'cli', '--verbose', '--output-format', 'stream-json', '--tools', ALLOWED_BUILTINS+f',NoDefer(mcp__{server}__*)',
                '--allowedTools', f'{ALLOWED_BUILTINS},mcp__{server}__*', '--disallowedTools', DENIED_BUILTINS,
                '--permission-mode', 'dontAsk', '--strict-mcp-config', '--mcp-config', str(mcp),
                '--setting-sources', 'project,local', '--settings', '{"disableAllHooks":true}',
                '--model', model, '--max-turns', str(int(self.options.get('max_turns') or 5000))]
        cmd += ['--resume', resume] if resume else ['--session-id', self.state['session_id']]
        # The template runtime isolates HOME/USERPROFILE/LOCALAPPDATA in a scratch
        # folder; CodeBuddy must keep the user's own profile (its login lives there).
        # Only the verified toolchain directories are added to PATH.
        tool_path = (self.runtime.env or {}).get('PATH', '')
        env = {**os.environ, **mcp_environment(), 'DISABLE_AUTOUPDATER': '1',
               'CODEBUDDY_REPL_ENABLED': '0', 'CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS': '1',
               'MCP_TOOL_TIMEOUT': str((300 + 60) * 1000), 'CODEBUDDY_DISABLE_MCP_LARGE_OUTPUT_FILES': '1',
               'BASH_DEFAULT_TIMEOUT_MS': '600000', 'BASH_MAX_TIMEOUT_MS': '3600000'}
        if tool_path:
            env['PATH'] = tool_path + os.pathsep + os.environ.get('PATH', '')
        return cmd, env, mcp

    def _prompt(self, note, resume):
        if self.template.get('profile') == 'community-native-v1' and self._channel().provider == 'codex':
            from .community_runtime.templates import layout_prompt
            return layout_prompt(self, note)
        if resume:
            return note or '请继续完成剪辑：先查看 instance/ 与 output/ 的现状，从中断处继续，完成后调用 finish。'
        from .ai_policies import render_policy
        prompt = str(render_policy('motiongit-harness.run.1', None, {})) + '\n\n本次任务说明在工作区的 TASK.md，请先阅读。'
        return prompt + ('\n\n' + note if note else '')

    def session(self, note):
        from .ai_policies import model_for
        from .diagnostics.agent_evidence import AgentEvidence
        from .editing_agent_protocol import EditingAgentProtocol
        from .editing_agent_slot import reserve_editing_agent
        from .local_agent import task_key
        from .local_process import _reap, _WindowsProcessJob
        from .media_runner import child_options
        from .edit_harness_tools import HarnessTools, serve
        from .edit_execution_host import phase
        phase('agent_editing')
        selected = self._channel()
        model = selected.model if selected.provider=='codex' else model_for('motiongit-harness.run.1', getattr(selected, 'model', '') or DEFAULT_MODEL)
        resume = None
        if (self.state['sessions'] and self.state['sessions'][-1].get('provider','codebuddy')==selected.provider and self.state.get('session_id') and self.state['sessions'][-1].get('model') == model
                and not self.state.pop('force_new_session', False)):
            resume = self.state['session_id']
        else:
            self.state['session_id'] = None if selected.provider=='codex' else str(uuid.uuid4())
        self.state['attempts'] += 1
        attempt = self.state['attempts']
        record = {'attempt': attempt, 'provider': selected.provider, 'session_id': self.state['session_id'], 'model': model, 'resumed': bool(resume),
                  'started_at': time.time(), 'log': f'logs/session-{attempt}.jsonl'}
        self.state['sessions'].append(record)
        self.store()
        prompt = self._prompt(note, resume)
        self.journal('host', {'event': 'session_start', 'message': '继续 AI 剪辑会话' if resume else '开始 AI 剪辑会话',
                              'data': {'attempt': attempt, 'model': model}})
        tools = HarnessTools(self)
        protocol = EditingAgentProtocol('harness_' + uuid.uuid4().hex[:12])
        evidence = AgentEvidence(self.directory, provider=selected.provider, attempt=attempt, model=model, tools_expected=True, owner=self.user)
        process = owned = reader = mcp = None
        reserved = False
        finished_reading = threading.Event()
        usage = {'input_tokens': 0, 'output_tokens': 0, 'cache_read_input_tokens': 0, 'turns': 0}
        outcome = {'finished': None, 'failure': None, 'stuck': None}
        missing = []
        stall = float(self.options.get('stall_seconds') or STALL_SECONDS)
        try:
            reserve_editing_agent(self.app, self.user, self.job, self.stop, lambda _s, message, percent: self.progress(message, percent))
            reserved = True
            with serve(tools) as (port, token):
                cmd, env, mcp = self._command(model, port, token, protocol.server, resume)
                errors = (self.logs / f'session-{attempt}.stderr.log').open('wb')
                try:
                    process = subprocess.Popen(cmd, cwd=self.workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                               stderr=errors, **child_options())
                    if os.name == 'nt':
                        owned = _WindowsProcessJob(process)
                    process.stdin.write(prompt.encode('utf-8'))
                    process.stdin.close()

                    def read():
                        try:
                            with (self.logs / f'session-{attempt}.jsonl').open('ab') as log:
                                for line in process.stdout:
                                    log.write(line)
                                    log.flush()
                                    tools.touch()
                                    try:
                                        value = json.loads(line)
                                    except ValueError:
                                        evidence.invalid_record()
                                        continue
                                    evidence.feed(value)
                                    if selected.provider=='codex' and value.get("type")=="thread.started":
                                        from uuid import UUID
                                        try:
                                            self.state["session_id"] = record["session_id"] = str(UUID(value["thread_id"]))
                                        except (KeyError, ValueError, TypeError):
                                            pass
                                    protocol.feed(value)
                                    before_turn = usage['turns']
                                    _count_usage(value, usage)
                                    if usage['turns'] > before_turn:
                                        from .motiongit_session import save
                                        save(self.logs / f'session-{attempt}.usage.json', usage)
                                    if resume and value.get('type') == 'error' and 'No conversation found' in str(value.get('error', '')):
                                        missing.append(True)
                        finally:
                            finished_reading.set()
                    reader = threading.Thread(target=read, daemon=True)
                    reader.start()
                    while not finished_reading.wait(.5):
                        self.check_stop()
                        if tools.finished:
                            # Handed in: allow a clean exit, then reclaim the process.
                            finished_reading.wait(20)
                            break
                        error = protocol.failure()
                        if error in {'studio_auth_required', 'studio_quota_required', 'studio_rate_limited', 'studio_tools_unavailable', 'studio_tools_timeout'}:
                            outcome['failure'] = error
                            break
                        if not tools.busy() and time.monotonic() - tools.last_activity > stall:
                            outcome['stuck'] = f'{int(stall // 60)} 分钟没有任何进展'
                            break
                    if process.poll() is None and not tools.finished and not outcome['failure'] and not outcome['stuck']:
                        process.wait(timeout=30)
                finally:
                    errors.close()
        finally:
            if process is not None:
                _reap(process, owned)
            if reader:
                reader.join(timeout=5)
            tools.close()
            if mcp:
                mcp.unlink(missing_ok=True)
            if reserved:
                self.app.state.codebuddy_installer.release_agent(self.app.state.local_agent_busy, task_key(self.user, 'production', self.job['id']))
            error = sys.exc_info()[1]
            evidence.finish(exit_code=process.returncode if process else None, error=error)
            record.update(finished_at=time.time(), exit_code=process.returncode if process else None, usage=usage,
                          finished=tools.finished, stuck=outcome.get('stuck') or tools.stuck)
            total = self.state.setdefault('usage', {})
            for key, value in usage.items():
                total[key] = total.get(key, 0) + value
            self.store()
        outcome['finished'] = tools.finished
        if missing and not tools.finished:
            outcome['failure'] = 'resume_missing'
            self.journal('host', {'event': 'session_missing', 'message': '原会话记录不存在，改为新开会话继续'})
            return outcome
        if not outcome['failure'] and not tools.finished:
            failure = protocol.failure(finished=True, exit_code=process.returncode if process else None)
            if failure in {'studio_auth_required', 'studio_quota_required', 'studio_rate_limited', 'agent_connection_lost', 'studio_tools_unavailable'}:
                outcome['failure'] = failure
            elif failure == 'studio_tools_timeout':
                outcome['failure'] = failure
        if not outcome['stuck'] and tools.stuck and not tools.finished:
            outcome['stuck'] = f'同一步骤以相同错误反复失败 {tools.stuck["repeated"]} 次：{tools.stuck["error"][:200]}'
        self.journal('host', {'event': 'session_end', 'message': 'AI 剪辑会话结束', 'data': {'attempt': attempt, 'usage': usage,
                              'finished': bool(tools.finished), 'failure': outcome['failure']}})
        return outcome

    # -- acceptance ------------------------------------------------------
    def accept(self, finished):
        from .edit_execution_host import phase
        from .edit_media_clock import narration_mix, verify_output, probe as probe_clock
        from .read_verification import file_digest
        phase('acceptance')
        self.progress('正在核对完整成片', 94)
        ffmpeg, ffprobe = self.runtime.config['ffmpeg'], self.runtime.config['ffprobe']
        video = Path(finished['output'])
        if not video.resolve().is_relative_to(self.workspace.resolve()) or video.is_symlink():
            raise MediaFailure('invalid_output', '成片不在本次工作区内。', details={'output': str(video)})
        if hasattr(self.runtime, 'verify_delivery'):
            self.runtime.verify_delivery(video)
        rendered = probe_media(video, ffprobe)
        _decode_picture(video, ffmpeg)
        expected = self.runtime.meta['output']
        if not rendered.get('has_video'):
            raise MediaFailure('invalid_output', '成片没有画面轨。', details={'output': video.name})
        if [rendered['width'], rendered['height']] != [expected['width'], expected['height']]:
            raise MediaFailure('invalid_output', f'成片分辨率 {rendered["width"]}×{rendered["height"]} 与要求的 {expected["width"]}×{expected["height"]} 不一致。',
                               details={'actual': [rendered['width'], rendered['height']], 'expected': [expected['width'], expected['height']]})
        narration = self.narration_seconds
        clock = probe_clock(video, ffprobe)
        video_seconds = clock['tracks']['video']['duration']
        if video_seconds + 1 / self.fps + .02 < narration:
            raise MediaFailure('edit_output_coverage', f'成片画面只有 {video_seconds:.3f} 秒，短于口播 {narration:.3f} 秒。',
                               details={'video_seconds': video_seconds, 'narration_seconds': narration})
        delivery = self.output_dir / 'delivered.mp4'
        final = self.output_dir / 'pending-delivery.mp4'
        final.unlink(missing_ok=True)
        include = finished.get('narration_included')
        if include is not True or not rendered.get('has_audio'):
            # Host mixes the complete original narration over any template audio.
            self.progress('正在合成完整口播', 96)
            run_command([ffmpeg, '-v', 'error', '-y', '-i', str(video), '-i', str(self.inputs / 'voice.wav'),
                         '-filter_complex', narration_mix(rendered.get('has_audio')), '-map', '0:v:0', '-map', '[a]',
                         '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-t', f'{narration:.6f}', '-movflags', '+faststart', str(final)],
                        cwd=self.directory, env=self.runtime.env, log=self.logs / 'deliver-mix.log', stop=self.stop, timeout=1800, owned_tree=True)
        elif video_seconds > narration + .5:
            # Nothing may play after the narration ends (template demo/promo tails).
            self.progress('正在去除口播结束后的多余片尾', 96)
            run_command([ffmpeg, '-v', 'error', '-y', '-i', str(video), '-t', f'{narration + 1 / self.fps:.6f}',
                         '-c:v', 'libx264', '-crf', '16', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k',
                         '-movflags', '+faststart', str(final)],
                        cwd=self.directory, env=self.runtime.env, log=self.logs / 'deliver-trim.log', stop=self.stop, timeout=3600, owned_tree=True)
        else:
            shutil.copyfile(video, final)
        verify_video_decode(final, ffmpeg)
        verify_output(final, ffprobe, narration, fps=self.fps)
        info = probe_media(final, ffprobe)
        final.replace(delivery)
        final = delivery
        result = {'path': str(final), 'engine': 'motiongit-harness', 'executor': 'harness-v1', 'effect_id': self.template['id'],
                  'effect_revision': self.template['revision'], 'template_profile': self.template.get('profile'),
                  'content_sha256': self.runtime.meta['content']['sha256'], 'workflow': None,
                  'source_sha256': file_digest(self.source), 'summary': finished.get('summary', ''), **info}
        from .edit_delivery_reports import save_reports
        picture_review = '指定画面的呈现效果请预览成片确认。\n\n' if self.job['_runner_inputs'].get('required_article_images') else ''
        result.update(save_reports(self.directory, {"QA.md": f"# 模板剪辑检查\n\n模板：{self.template.get('name', self.template['id'])}\n\n版本：{self.template['revision']}\n\n"
                          f"成片：{info['width']} × {info['height']}，{info['duration']:.3f} 秒。\n\n已通过画幅、完整口播覆盖与完整解码检查。\n\n"
                          f"{picture_review}AI 说明：{finished.get('summary', '')}\n"}))
        self.state['result'] = {'result': result, 'output_sha256': file_digest(final), 'accepted_at': time.time()}
        # Keep the successful attempt's private track bindings for local timeline editing.
        if include is not True or not rendered.get('has_audio'):
            voice = self.inputs / 'voice.wav'
            try:
                self.state['result']['studio_tracks'] = {
                    'picture': {'file': video.resolve().relative_to(self.directory.resolve()).as_posix(), 'sha256': file_digest(video)},
                    'voice': {'file': voice.relative_to(self.directory).as_posix(), 'sha256': file_digest(voice)},
                    'template_audio': bool(rendered.get('has_audio')), 'duration': narration,
                }
            except (OSError, ValueError) as exc:
                # Optional tracks may disappear after mixing. The verified master remains deliverable.
                self.state['result']['studio_tracks_error'] = type(exc).__name__
        self.state['last_failure'] = None
        self.store()
        self.journal('host', {'event': 'delivered', 'message': f'成片已通过检查（{info["duration"]:.1f} 秒）'})
        self.progress('剪辑完成', 99)
        return result

    def _cached_result(self):
        record = self.state['result']
        path = verified_cached_path(self.directory, record)
        self.progress('正在核对已完成的剪辑视频', 95)
        verify_video_decode(path, self.runtime.config['ffmpeg'])
        return record['result']


def _decode_picture(path, ffmpeg):
    """Template renders are often silent (the host mixes narration), so check the picture alone first."""
    from .media_paths import media_input_path
    from .media_runner import child_options
    result = subprocess.run([ffmpeg, '-v', 'error', '-xerror', '-err_detect', 'explode', '-i', media_input_path(path),
                             '-map', '0:v:0', '-f', 'null', '-'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=600, check=False, **child_options())
    if result.returncode:
        detail = result.stderr.decode('utf-8', 'replace').strip().splitlines()[-3:]
        raise MediaFailure('invalid_output', '成片画面无法完整解码，文件可能损坏或尚未渲染完。', details={'ffmpeg': detail})


def _link(source, target):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def _count_usage(value, usage):
    if not isinstance(value, dict):
        return
    if value.get('type') == 'assistant':
        usage['turns'] += 1
    if value.get('type') == 'result' and isinstance(value.get('usage'), dict):
        for key in ('input_tokens', 'output_tokens', 'cache_read_input_tokens'):
            number = value['usage'].get(key)
            if isinstance(number, (int, float)):
                usage[key] += int(number)


def render(app, user, job, directory, stop, progress, template, runtime):
    return Executor(app, user, job, directory, stop, progress, template, runtime).run()
