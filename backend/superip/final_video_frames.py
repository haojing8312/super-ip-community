"""Source-bound frame browsing. All candidates are real decoded video frames."""
from bisect import bisect_left
import hashlib
import json
import math
from pathlib import Path
import subprocess
import threading
from functools import lru_cache
import shutil
from uuid import uuid4

from .ip_profile import encoded
from .media import load_config
from .media_runner import MediaFailure, child_options, probe_media
from .production import _sha256
from .production_edit import _freeze, _run


@lru_cache(maxsize=8)
def _sync_option(executable, size, modified):
    result = subprocess.run([executable, '-hide_banner', '-h', 'full'], capture_output=True, timeout=30, **child_options())
    help_text = (result.stdout+result.stderr).decode('utf-8', errors='replace')
    if '-fps_mode' in help_text: return ['-fps_mode', 'passthrough']
    if '-vsync' in help_text: return ['-vsync', '0']
    raise MediaFailure('runtime_unavailable', '视频组件不支持准确取帧，请检查视频组件')


def frame_sync(ffmpeg):
    executable = Path(shutil.which(str(ffmpeg)) or str(ffmpeg)).resolve();stat = executable.stat()
    return _sync_option(str(executable), stat.st_size, stat.st_mtime_ns)


def require_final_frame(inputs, source_job_id, error):
    if inputs.get('channel_slots') != ['general:final']: return
    frame = inputs.get('person_reference') or inputs.get('background') or {}
    if (frame.get('source_job_id') != source_job_id
        or not frame.get('source_sha256')
        or frame['source_sha256'] != inputs.get('video', {}).get('sha256')):
        raise error(409, 'frame_source_changed', '视频已更新，请重新选择并确认封面画面')


class VideoFrames:
    def __init__(self, service, video_source, error):
        self.service, self.video_source, self.error = service, video_source, error
        self.lock = threading.RLock()

    def source(self, user, project, expected_source):
        with self.service.app.state.store.transaction() as db:
            job, asset = self.video_source(db, user, project)
            if job['id'] != expected_source:
                raise self.error(409, 'input_changed', '视频已更新，请重新选择画面')
        return job, asset

    def index(self, user, project, expected_source):
        job, asset = self.source(user, project, expected_source)
        key = hashlib.sha256(encoded([self.service.backend.__class__.__name__, user, project,
            job['id'], asset['sha256'], 'decoded-frames-v1']).encode()).hexdigest()
        directory = self.service.backend.root / 'final-video-frames' / key
        config = load_config(self.service.app.state.store, user)
        with self.lock:
            manifest = directory / 'index.json'
            if manifest.is_file():
                value = json.loads(manifest.read_text(encoding='utf-8'))
                if _sha256(Path(value['video']), threading.Event()) != asset['sha256']:
                    raise self.error(409, 'asset_changed', '视频画面缓存已变化，请重新读取')
                return directory, value, config
            directory.mkdir(parents=True, exist_ok=True)
            video, _ = _freeze(asset, directory, 'source', threading.Event())
            info = probe_media(video, config.get('ffprobe') or 'ffprobe')
            proc = subprocess.run([config.get('ffprobe') or 'ffprobe', '-v', 'error',
                '-select_streams', 'v:0', '-show_entries', 'frame=best_effort_timestamp_time',
                '-of', 'json', str(video)], capture_output=True, timeout=180, **child_options())
            if proc.returncode:
                raise MediaFailure('frame_index_failed', '视频画面暂时无法读取，已有封面仍保留')
            rows = json.loads(proc.stdout).get('frames', [])
            times = [float(row['best_effort_timestamp_time']) for row in rows if 'best_effort_timestamp_time' in row]
            if not times or len(times) != len(rows) or not all(math.isfinite(t) for t in times) or any(b < a for a, b in zip(times, times[1:])):
                raise MediaFailure('frame_index_failed', '无法确定视频画面的实际时间，请重新读取')
            first = times[0]
            times = [round(t-first, 9) for t in times]
            value = {'video': str(video), 'sha256': asset['sha256'], 'source_job_id': job['id'],
                     'times': times, 'duration': max(info['duration'], times[-1]+.001),
                     'width': info['width'], 'height': info['height'], 'has_audio': info['has_audio']}
            # An immutable frozen source is checked again before sealing the index.
            if _sha256(video, threading.Event()) != asset['sha256']:
                raise self.error(409, 'asset_changed', '视频已变化，请重新读取')
            manifest.write_text(encoded(value), encoding='utf-8')
            return directory, value, config

    @staticmethod
    def position(value, at):
        if at >= value['duration']:
            raise MediaFailure('invalid_frame', '请选择视频时长范围内的画面')
        return min(bisect_left(value['times'], at), len(value['times'])-1)

    def image(self, directory, value, config, index, *, preview):
        if not 0 <= index < len(value['times']):
            raise self.error(400, 'invalid_frame', '所选画面不在视频范围内')
        target = directory / f'{"preview" if preview else "frame"}-{index}.png'
        with self.lock:
            if not preview or not target.is_file():
                filters = f'select=eq(n\\,{index}),scale=iw*sar:ih,setsar=1'
                if preview: filters += ',scale=256:256:force_original_aspect_ratio=decrease'
                _run([config.get('ffmpeg') or 'ffmpeg', '-y', '-v', 'error', '-i', value['video'],
                    '-vf', filters, '-frames:v', '1', *frame_sync(config.get('ffmpeg') or 'ffmpeg'), '-update', '1', str(target)],
                    directory, config, threading.Event(), timeout=180)
            from PIL import Image
            with Image.open(target) as image: image.verify()
        return target

    def choices(self, project, source, value, indices, prefix):
        return [{'index': i, 'at': value['times'][i],
                 'file_url': f'{prefix}/projects/{project}/title-cover/frame-previews/{source}/{i}'} for i in indices]

    def prepare_previews(self, directory, value, config, indices):
        indices = sorted(set(indices))
        with self.lock:
            missing = [i for i in indices if not (directory/f'preview-{i}.png').is_file()]
            if not missing: return
            # Decode each range only once, rather than opening the whole video per thumbnail.
            filters = 'select='+ '+'.join(f'eq(n\\,{i})' for i in missing)
            filters += ',scale=iw*sar:ih,setsar=1,scale=256:256:force_original_aspect_ratio=decrease'
            _run([config.get('ffmpeg') or 'ffmpeg','-y','-v','error','-i',value['video'],
                '-vf',filters,*frame_sync(config.get('ffmpeg') or 'ffmpeg'),'-frames:v',str(len(missing)),
                '-start_number','0',str(directory/'batch-%d.png')],directory,config,threading.Event(),timeout=180)
            for number,index in enumerate(missing):
                shutil.copyfile(directory/f'batch-{number}.png',directory/f'preview-{index}.png')

    def confirm(self, user, project, body):
        with self.service.app.state.store.transaction() as db:
            from .workflow_execution_control import require_control
            require_control(db, user, project, self.error)
            current = self.service.view(db, user, project)
            if current['version'] != body.expected_version or current['source_job_id'] != body.source_job_id:
                raise self.error(409, 'input_changed', '当前视频或封面设置已变化，请重新选择画面')
        directory, value, config = self.index(user, project, body.source_job_id)
        index = body.frame_index if body.frame_index is not None else self.position(value, body.at)
        target = self.image(directory, value, config, index, preview=False)
        if _sha256(Path(value['video']), threading.Event()) != value['sha256']:
            raise self.error(409, 'asset_changed', '视频画面缓存已变化，请重新读取')
        self.source(user, project, body.source_job_id)
        identifier = str(uuid4())
        import shutil
        asset_dir = self.service.app.state.production.root/'assets'/identifier
        asset_dir.mkdir(parents=True)
        shutil.copyfile(target, asset_dir/'asset.png')
        target = asset_dir/'asset.png'
        # Keep a source-bound asset instead of trusting a browser canvas or requested seconds.
        from PIL import Image
        with Image.open(target) as image: width, height = image.size
        stat = target.stat()
        asset = {'id': identifier, 'kind': 'image', 'name': f'视频画面 {value["times"][index]:.3f}秒',
            'version': 1, 'path': str(target), 'sha256': _sha256(target, threading.Event()),
            'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns, 'width': width, 'height': height,
            'source_job_id': body.source_job_id, 'source_sha256': value['sha256'],
            'frame_index': index, 'at': value['times'][index]}
        with self.service.app.state.store.transaction() as db:
            current = self.service.view(db, user, project)
            if current['source_job_id'] != body.source_job_id or current['version'] != body.expected_version:
                raise self.error(409, 'input_changed', '当前视频或封面设置已变化，请重新选择画面')
            db.execute('INSERT INTO production_assets VALUES(?,?,?)', (identifier, user, encoded(asset)))
        return {'asset': {k: v for k, v in asset.items() if k not in {'path', 'mtime_ns'}}}
