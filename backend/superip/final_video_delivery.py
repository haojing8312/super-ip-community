"""Explicit, local-only paired delivery; never submits generation or publishing."""
import hashlib
import json
from pathlib import Path
import threading
import zipfile

from fastapi import Depends, Request
from fastapi.responses import FileResponse
from pydantic import Field

from .ip_profile import encoded
from .local_files import file_route
from .media import load_config
from .media_runner import MediaFailure, probe_media
from .production import StrictInput, Identifier, _sha256
from .production_edit import _run
from .final_video_frames import VideoFrames


class DeliveryChoice(StrictInput):
    expected_version: int = Field(ge=1)
    source_job_id: Identifier
    cover_job_id: Identifier
    intro_seconds: float = Field(default=0, ge=0, le=2, allow_inf_nan=False)


class FinalCoverChoice(StrictInput):
    expected_version: int = Field(ge=1)
    source_job_id: Identifier
    cover_job_id: Identifier


def register(router, app, authenticated, error, service, video_source, foreground):
    frames = VideoFrames(service, video_source, error)
    uid = lambda auth: str(auth['user']['id'])

    @router.get('/projects/{project}/title-cover/frames')
    def timeline(project: str, source_job_id: str, at: float = 0, frame_index: int | None = None, auth=Depends(authenticated)):
        try:
            import math
            if not math.isfinite(at) or at < 0: raise error(400, 'invalid_frame', '请选择有效的视频时间')
            directory, value, config = frames.index(uid(auth), project, source_job_id)
            index = frame_index if frame_index is not None else frames.position(value, at)
            if not 0 <= index < len(value['times']): raise error(400, 'invalid_frame', '所选画面不在视频范围内')
            samples = sorted({frames.position(value, value['times'][-1]*i/15) for i in range(16)})
            adjacent = range(max(0, index-3), min(len(value['times']), index+4))
            frames.prepare_previews(directory, value, config, [*samples,*adjacent])
            return {'source_job_id': source_job_id, 'source_sha256': value['sha256'], 'duration': value['duration'],
                'count': len(value['times']), 'index': index, 'at': value['times'][index],
                'global': frames.choices(project, source_job_id, value, samples, router.prefix),
                'nearby': frames.choices(project, source_job_id, value, adjacent, router.prefix)}
        except MediaFailure as exc: raise error(400, exc.code, exc.message) from exc

    @file_route(router, app, '/projects/{project}/title-cover/frame-previews/{source_job_id}/{frame_index}')
    def preview(project: str, source_job_id: str, frame_index: int, auth=Depends(authenticated)):
        try:
            directory, value, config = frames.index(uid(auth), project, source_job_id)
            return FileResponse(frames.image(directory, value, config, frame_index, preview=True), media_type='image/png')
        except MediaFailure as exc: raise error(400, exc.code, exc.message) from exc

    # Existing main and standalone workspaces share the exact same confirmed frame.
    service.video_frames = frames
    lock = threading.RLock()

    @router.post('/projects/{project}/title-cover/final-select')
    def select_final(project: str, body: FinalCoverChoice, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth)
        with app.state.store.transaction() as db:
            from .workflow_execution_control import require_control
            require_control(db, user, project, error)
            value = service.view(db, user, project)
            if value['version'] != body.expected_version or value['source_job_id'] != body.source_job_id:
                raise error(409, 'input_changed', '视频或封面设置已变化，生成结果仍保留，请重新核对')
            job = service.backend.read_job(db, user, body.cover_job_id)
            if (job['kind'] != 'cover' or job['project_id'] != project or job['source_job_id'] != body.source_job_id
                or job['status'] != 'succeeded' or job.get('_runner_inputs', {}).get('channel_slots') != ['general:final']
                or service.backend.stale(db, user, job)):
                raise error(409, 'invalid_cover', '生成结果与当前封面设置不一致，已有结果仍保留')
            service.backend.checked_cover(db, user, job['id'])
            workspace = service.backend.workspace(db, user, project)
            service.backend.select(db, user, workspace, job)
            service.backend.save_workspace(db, user, workspace)
            return service.view(db, user, project)

    @router.post('/projects/{project}/title-cover/delivery')
    def prepare_delivery(project: str, body: DeliveryChoice, request: Request, auth=Depends(authenticated)):
        foreground(request); user = uid(auth)
        exports = service.backend.root / 'final-video-exports'
        if body.intro_seconds not in (0, .5, 1, 2): raise error(400, 'invalid_intro', '请选择支持的片头时长')
        def inputs():
            with app.state.store.transaction() as db:
                from .workflow_execution_control import require_control
                require_control(db, user, project, error)
                value = service.view(db, user, project)
                source, video = video_source(db, user, project)
                if value['version'] != body.expected_version or source['id'] != body.source_job_id:
                    raise error(409, 'input_changed', '视频或封面已更新，请核对后再导出')
                cover = service.backend.read_job(db, user, body.cover_job_id)
                if (cover['kind'] != 'cover' or cover['project_id'] != project or cover['status'] != 'succeeded'
                    or cover['source_job_id'] != source['id'] or service.backend.stale(db, user, cover)):
                    raise error(409, 'invalid_cover', '此封面不属于当前视频，请重新选择')
                if cover.get('_runner_inputs', {}).get('video', {}).get('sha256') != video['sha256']:
                    raise error(409, 'input_changed', '视频已更新，请重新核对封面后导出')
                cover_bytes = service.backend.checked_cover(db, user, body.cover_job_id)
                return value, source, video, cover_bytes, cover['output']['sha256']
        value, source, video, cover_bytes, cover_sha = inputs()
        digest = hashlib.sha256(encoded([user, project, service.backend.__class__.__name__, video['sha256'],
            cover_sha, body.model_dump(), value['metadata']]).encode()).hexdigest()
        directory = exports / digest; directory.mkdir(parents=True, exist_ok=True)
        target, receipt = directory/'成品.zip', directory/'receipt.json'
        config = load_config(app.state.store, user)
        try:
            with lock:
                if not receipt.is_file():
                    from PIL import Image
                    import io
                    with Image.open(io.BytesIO(cover_bytes)) as image: image.convert('RGB').save(directory/'封面.jpg', quality=95)
                    export_video = Path(video['path'])
                    if body.intro_seconds:
                        info = probe_media(export_video, config.get('ffprobe') or 'ffprobe')
                        frame_dir, indexed, _ = frames.index(user, project, body.source_job_id)
                        first = frames.image(frame_dir, indexed, config, 0, preview=False)
                        with Image.open(first) as image: width, height = image.size
                        width, height = width//2*2, height//2*2
                        seconds = body.intro_seconds; export_video = directory/'含封面片头.mp4'
                        filters = (f'[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,'
                            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,trim=duration={seconds},setpts=PTS-STARTPTS[c];'
                            f'[1:v]scale={width}:{height},setsar=1,setpts=PTS-STARTPTS[o];[c][o]concat=n=2:v=1:a=0[v]')
                        args = [config.get('ffmpeg') or 'ffmpeg', '-y', '-v', 'error', '-loop', '1', '-framerate', '30',
                            '-i', str(directory/'封面.jpg'), '-i', video['path']]
                        if info['has_audio']: filters += f';[1:a]asetpts=PTS-STARTPTS,adelay={int(seconds*1000)}:all=1[a]'
                        args += ['-filter_complex', filters, '-map', '[v]']
                        if info['has_audio']: args += ['-map', '[a]', '-c:a', 'aac']
                        args += ['-c:v', 'libx264', '-preset', 'fast', '-pix_fmt', 'yuv420p', '-t', str(info['duration']+seconds), '-movflags', '+faststart', str(export_video)]
                        _run(args, directory, config, threading.Event(), timeout=max(300, info['duration']*8))
                        rendered = probe_media(export_video, config.get('ffprobe') or 'ffprobe')
                        if abs(rendered['duration']-info['duration']-seconds) > .15:
                            raise MediaFailure('invalid_output', '片头导出时长不一致，原成片仍保留')
                    # Recheck inputs after rendering and before sealing a deliverable.
                    fresh = inputs()
                    if fresh[2]['sha256'] != video['sha256'] or fresh[4] != cover_sha:
                        raise error(409, 'input_changed', '视频或封面已更新，原成品仍保留')
                    with zipfile.ZipFile(target, 'w', zipfile.ZIP_STORED) as archive:
                        archive.write(export_video, '成品视频.mp4');archive.write(directory/'封面.jpg', '封面.jpg')
                        archive.writestr('发布文案.txt', value['metadata']['title']+'\n\n'+value['metadata']['description'])
                    inputs()
                    data = {'user': user, 'project': project, 'sha256': _sha256(target, threading.Event()),
                        'preview_sha256': _sha256(export_video, threading.Event()) if body.intro_seconds else None,
                        'source_sha256': video['sha256'], 'cover_sha256': cover_sha, 'intro_seconds': body.intro_seconds}
                    receipt.write_text(encoded(data), encoding='utf-8')
                data = json.loads(receipt.read_text(encoding='utf-8'))
                if _sha256(target, threading.Event()) != data['sha256']:
                    raise error(409, 'asset_changed', '已保存成品发生变化，请重新导出')
            return {'file_url': f'{router.prefix}/projects/{project}/title-cover/deliveries/{digest}',
                    'preview_url': f'{router.prefix}/projects/{project}/title-cover/delivery-previews/{digest}' if body.intro_seconds else None,
                    'sha256': data['sha256'], 'intro_seconds': data['intro_seconds']}
        except MediaFailure as exc: raise error(400, exc.code, exc.message) from exc

    @file_route(router, app, '/projects/{project}/title-cover/deliveries/{identifier}')
    def download(project: str, identifier: str, auth=Depends(authenticated)):
        import re
        if not re.fullmatch('[0-9a-f]{64}', identifier): raise error(404, 'not_found', '成品不存在')
        directory = service.backend.root/'final-video-exports'/identifier; receipt = directory/'receipt.json'; target = directory/'成品.zip'
        if not receipt.is_file() or not target.is_file(): raise error(404, 'not_found', '成品尚未准备完成')
        value = json.loads(receipt.read_text(encoding='utf-8'))
        if value['user'] != uid(auth) or value['project'] != project: raise error(404, 'not_found', '成品不存在')
        with app.state.store.transaction() as db: service.backend.current(db, uid(auth), project)
        if _sha256(target, threading.Event()) != value['sha256']: raise error(409, 'asset_changed', '已保存成品发生变化，请重新导出')
        return FileResponse(target, media_type='application/zip', filename='视频与封面.zip')

    @file_route(router, app, '/projects/{project}/title-cover/delivery-previews/{identifier}')
    def delivery_preview(project: str, identifier: str, auth=Depends(authenticated)):
        import re
        if not re.fullmatch('[0-9a-f]{64}', identifier): raise error(404, 'not_found', '成品不存在')
        directory = service.backend.root/'final-video-exports'/identifier; receipt = directory/'receipt.json'
        if not receipt.is_file(): raise error(404, 'not_found', '成品尚未准备完成')
        data = json.loads(receipt.read_text(encoding='utf-8')); target = directory/'含封面片头.mp4'
        if data['user'] != uid(auth) or data['project'] != project or not data.get('preview_sha256'):
            raise error(404, 'not_found', '成品不存在')
        with app.state.store.transaction() as db: service.backend.current(db, uid(auth), project)
        if not target.is_file() or _sha256(target, threading.Event()) != data['preview_sha256']:
            raise error(409, 'asset_changed', '成品视频已变化，请重新导出')
        return FileResponse(target, media_type='video/mp4')
