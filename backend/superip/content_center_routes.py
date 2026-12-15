"""Authenticated GUI/CLI/MCP endpoints for the local content asset loop."""
import json
import re
from pathlib import Path
import shutil
import uuid
from threading import Lock
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from .local_files import file_route

from fastapi.responses import FileResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as FormError
from starlette.requests import ClientDisconnect

from .content_center import ContentCenterError, ContentCenterService
from .manual_publishing_models import Platform as AnalyticsPlatform
from .channel_observations import ChannelCSV, import_channel
from .episode_reviews import EpisodeReviews, SeriesEdit, BatchSeries, Freeze, Adopt, Followup, Metric
from .content_center_inputs import (
    ActionInput, CommentInput, ContentInput, SavePreparationInput, LocalImportInput, MetricInput,
    PatchInput, PublicationInput, ReviewInput, SelectMediaInput, UploadInput, PrepareVideoInput, LocalPrepareVideoInput,
)
from .publishing import MAX_COVER_BYTES
from .video_import import MAX_IMPORT_BYTES


def create_content_center_router(app, authenticated, error):
    router = APIRouter(prefix='/api/content-center')
    prepare_lock = Lock()

    def preparations():
        with app.state.store.lock:
            current = getattr(app.state, 'content_prepare_runs', None)
            if current is None:
                from .content_prepare_runs import PrepareRuns
                current = PrepareRuns(app)
                app.state.content_prepare_runs = current
            return current

    def service():
        # Router registration precedes the application's lifespan Store setup.
        with app.state.store.lock:
            current = getattr(app.state, 'content_center', None)
            if current is None or current.store is not app.state.store:
                current = ContentCenterService(app.state.store, app.state.media)
                app.state.content_center = current
            return current

    def user(auth):
        return str(auth['user']['id'])

    def invoke(method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except ContentCenterError as exc:
            raise error(exc.status, exc.code, exc.message) from exc
        except ValidationError:
            raise error(422, 'invalid_request', '内容字段或数值类型无效，请检查输入') from None

    def session_guard(auth):
        stamp_fn = getattr(app.state, 'local_agent_session_stamp', None)
        stamp = stamp_fn() if stamp_fn else None

        def guard():
            if stamp_fn and stamp_fn() != stamp:
                raise ContentCenterError(401, 'session_changed', '账号会话已变化，请重新登录后导入')
            # Lightweight identity recheck also covers independent router tests.
            current = app.state.store.get_session()
            if stamp_fn and (not current or str(current.get('user', {}).get('id', '')) != user(auth)):
                raise ContentCenterError(401, 'session_changed', '当前账号已退出或切换')
        return guard

    @router.get('/items')
    def listing(q: str = Query('', max_length=1000), stage: str | None = None, source: str | None = None,
                limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), auth=Depends(authenticated)):
        return invoke(service().list_items, user(auth), q=q, stage=stage, source=source, limit=limit, offset=offset)

    @router.post('/sync')
    def sync(auth=Depends(authenticated)):
        return invoke(service().sync, user(auth))

    @router.post('/account-analytics/douyin/{account_id}/preview')
    def preview_douyin(account_id: str, auth=Depends(authenticated)):
        from .browser_publish_platforms import BrowserPublishError
        from .douyin_account_reader import preview_account
        try:
            return invoke(preview_account, app.state.browser_service, user(auth), account_id, session_guard(auth))
        except BrowserPublishError as exc:
            raise error(409, exc.code, exc.message) from None

    def analytics_profile(auth, account_id, platform):
        from .publishing import PublishingError
        from .browser_publish_platforms import BrowserPublishError
        try:
            return app.state.manual_publishing.account(user(auth),account_id,platform)
        except (PublishingError,BrowserPublishError) as exc:
            raise error(exc.status,exc.code,exc.message) from None

    @router.get('/account-tracking/alerts')
    def tracking_alerts(auth=Depends(authenticated)):
        return app.state.browser_service.analytics.tracking_alerts(user(auth))

    @router.post('/account-analytics/wxSph/{account_id}/import')
    def import_channel_csv(account_id:str, body:ChannelCSV, auth=Depends(authenticated)):
        profile,_,_=analytics_profile(auth,account_id,'wxSph')
        try:
            return import_channel(app.state.browser_service.analytics,user(auth),profile,body.text)
        except ValueError as exc:
            raise error(422,'invalid_channel_data',str(exc)) from None

    @router.post('/account-analytics/{platform}/{account_id}/sync')
    def sync_creator_account(platform:AnalyticsPlatform,account_id:str,auth=Depends(authenticated)):
        from .browser_publish_platforms import BrowserPublishError
        profile,label,_=analytics_profile(auth,account_id,platform)
        try:
            return {'job_id':app.state.browser_service.analytics.start(user(auth),profile,label)}
        except BrowserPublishError as exc:
            raise error(409,exc.code,exc.message) from None

    @router.post('/account-analytics/{platform}/{account_id}/stop')
    def stop_creator_account(platform:AnalyticsPlatform,account_id:str,auth=Depends(authenticated)):
        profile,_,_=analytics_profile(auth,account_id,platform)
        app.state.browser_service.analytics.stop(user(auth),profile['id'],platform=platform)
        return {'stopped':True}

    @router.get('/account-analytics/{platform}/{account_id}')
    def creator_works(platform:AnalyticsPlatform,account_id:str,offset:int=Query(0,ge=0),days:int=Query(7,ge=1,le=365),
                    order:str=Query('published',pattern='^(published|play_count|like_count|comment_count|collect_count|share_count|follower_count|follow_rate)$'),
                    q:str=Query('',max_length=1000),
                    auth=Depends(authenticated)):
        profile,_,_=analytics_profile(auth,account_id,platform)
        return app.state.browser_service.analytics.summary(user(auth),profile['id'],offset,days,account_id,order,q,platform=platform)

    @router.get('/account-analytics/{platform}/{account_id}/works/{work_id}')
    def creator_history(platform:AnalyticsPlatform,account_id:str,work_id:str,auth=Depends(authenticated)):
        profile,_,_=analytics_profile(auth,account_id,platform)
        return {'items':app.state.browser_service.analytics.history(user(auth),profile['id'],work_id,platform=platform)}

    @router.post('/items')
    def create(body: ContentInput, auth=Depends(authenticated)):
        return {'item': invoke(service().create_item, user(auth), body.model_dump())}

    def episode_method(auth, platform, account_id, method, *args):
        profile, _, _ = analytics_profile(auth, account_id, platform)
        return invoke(getattr(EpisodeReviews(service()), method), user(auth), platform, profile['id'], *args)

    @router.get('/account-analytics/{platform}/{account_id}/episode-overview')
    def current_episode(platform:AnalyticsPlatform,account_id:str,work_id:str|None=None,auth=Depends(authenticated)):
        return episode_method(auth,platform,account_id,'overview',account_id,work_id)

    @router.patch('/account-analytics/{platform}/{account_id}/series')
    def group_series(platform:AnalyticsPlatform,account_id:str,body:BatchSeries,auth=Depends(authenticated)):
        return episode_method(auth,platform,account_id,'group',body)

    @router.patch('/account-analytics/{platform}/{account_id}/works/{work_id}/series')
    def set_series(platform:AnalyticsPlatform,account_id:str,work_id:str,body:SeriesEdit,auth=Depends(authenticated)):
        return episode_method(auth,platform,account_id,'assign',work_id,body,account_id)

    @router.get('/account-analytics/{platform}/{account_id}/works/{work_id}/review')
    def work_review(platform:AnalyticsPlatform,account_id:str,work_id:str,hours:int=72,metric:Metric='save_rate',auth=Depends(authenticated)):
        if hours not in (24,72,168):raise error(422,'invalid_age','请选择第 1、3 或 7 天')
        return episode_method(auth,platform,account_id,'preview',work_id,hours,metric,account_id)

    @router.post('/account-analytics/{platform}/{account_id}/works/{work_id}/review')
    def save_work_review(platform:AnalyticsPlatform,account_id:str,work_id:str,body:Freeze,auth=Depends(authenticated)):
        return episode_method(auth,platform,account_id,'freeze',work_id,body,account_id)

    @router.get('/episode-reviews')
    def saved_work_reviews(auth=Depends(authenticated)):
        return {'items':invoke(EpisodeReviews(service()).reports,user(auth))}

    @router.get('/episode-reviews/{rid}')
    def saved_work_review(rid:str,auth=Depends(authenticated)):
        return invoke(EpisodeReviews(service()).detail,user(auth),rid)

    @router.post('/episode-reviews/{rid}/actions')
    def adopt_work_review(rid:str,body:Adopt,auth=Depends(authenticated)):
        return invoke(EpisodeReviews(service()).adopt,user(auth),rid,body)

    @router.get('/account-analytics/{platform}/{account_id}/experiments')
    def account_experiments(platform:AnalyticsPlatform,account_id:str,auth=Depends(authenticated)):
        return {'items':episode_method(auth,platform,account_id,'experiments')}

    @router.get('/episode-experiments')
    def work_experiments(auth=Depends(authenticated)):
        return {'items':invoke(EpisodeReviews(service()).experiments,user(auth))}

    @router.post('/episode-experiments/{eid}/confirm')
    def confirm_work_experiment(eid:str,version:int=Query(ge=1),observation_id:str=Query(min_length=1,max_length=128),auth=Depends(authenticated)):
        return invoke(EpisodeReviews(service()).confirm,user(auth),eid,version,observation_id)

    @router.put('/account-analytics/{platform}/{account_id}/experiments/{eid}/followup')
    def link_followup(platform:AnalyticsPlatform,account_id:str,eid:str,body:Followup,auth=Depends(authenticated)):
        return episode_method(auth,platform,account_id,'link_followup',eid,body)

    @router.get('/creations/{creation_id}/recording')
    def recording(creation_id:str,version:int=Query(ge=1),revision:int=Query(ge=1),auth=Depends(authenticated)):
        return {'item':invoke(service().recording_source,user(auth),creation_id,version,revision)}

    @router.post('/items/local-import')
    def local_import(body: LocalImportInput, auth=Depends(authenticated)):
        return {'item': invoke(service().import_file, user(auth), body.model_dump(), guard=session_guard(auth))}

    async def form_files(request, auth, *, cover_only=False, prepare=False):
        center = service()
        directory = center.root / '_staging' / str(uuid.uuid4())
        directory.mkdir(parents=True, exist_ok=False)
        if directory.resolve() != directory:
            raise error(409, 'invalid_storage', '导入目录无法使用，请检查工作目录')
        saved = {}
        guard = session_guard(auth)
        maximum = MAX_COVER_BYTES + 128 * 1024 if cover_only else MAX_IMPORT_BYTES + 3 * MAX_COVER_BYTES + 128 * 1024
        count = 0
        receive = request.receive

        async def bounded_receive():
            nonlocal count
            message = await receive()
            if message['type'] == 'http.request':
                count += len(message.get('body', b''))
                if count > maximum:
                    raise ContentCenterError(413, 'file_too_large', '导入文件超过大小限制')
                guard()
            return message

        limited = Request(request.scope, bounded_receive)
        try:
            async with limited.form(max_files=1 if cover_only or prepare else 4, max_fields=12, max_part_size=64 * 1024) as form:
                allowed = ({'file', 'platform', 'context', 'portrait_ratio', 'landscape_ratio'} if prepare else
                           {'file', 'expected_version', 'kind'} if cover_only else
                           {'file', 'cover', 'portrait_cover', 'landscape_cover', 'request_id', 'title', 'body', 'topic', 'direction', 'tags', 'content_id', 'archive_only','recording_version','recording_revision'})
                if set(form) - allowed or any(len(form.getlist(key)) != 1 for key in form):
                    raise ContentCenterError(400, 'invalid_request', '上传字段重复或包含未知字段')
                if not isinstance(form.get('file'), UploadFile):
                    raise ContentCenterError(400, 'file_required', '请选择本机视频或封面文件')
                fields = {}
                for key, value in form.items():
                    if key in ('file', 'cover', 'portrait_cover', 'landscape_cover'):
                        if not isinstance(value, UploadFile):
                            raise ContentCenterError(400, 'invalid_file', '上传文件字段无效')
                        filename = (value.filename or '').replace('\\', '/').rsplit('/', 1)[-1]
                        suffix = Path(filename).suffix.lower()
                        is_cover = cover_only or key != 'file'
                        if suffix not in (('.jpg', '.jpeg', '.png') if is_cover else ('.mp4',)):
                            raise ContentCenterError(400, 'invalid_file', '请选择 MP4 视频或 JPG/PNG 封面')
                        # Keep the original display name while never using it as
                        # a parent path or sharing another request's directory.
                        safe_stem = ''.join('_' if ord(c) < 32 or c in '<>:"/\\|?*' else c for c in Path(filename).stem).strip(' .')[:150]
                        safe_name = (safe_stem or 'upload') + suffix
                        target = directory / (key + '-' + (safe_name or ('upload' + suffix)))
                        file_size = 0
                        with target.open('xb') as stream:
                            while chunk := await value.read(1024 * 1024):
                                file_size += len(chunk)
                                if file_size > (MAX_COVER_BYTES if is_cover else MAX_IMPORT_BYTES):
                                    raise ContentCenterError(413, 'file_too_large', '导入文件超过大小限制')
                                stream.write(chunk)
                        if not file_size:
                            raise ContentCenterError(400, 'invalid_size', '上传文件内容为空')
                        saved[key] = target
                    else:
                        if not isinstance(value, str):
                            raise ContentCenterError(400, 'invalid_request', '表单字段必须是文本')
                        fields[key] = value
                if prepare:
                    fields = PrepareVideoInput.model_validate(fields)
                elif cover_only:
                    try:
                        fields['expected_version'] = int(fields['expected_version'])
                        if fields['expected_version'] < 1:
                            raise ValueError()
                    except (KeyError, ValueError):
                        raise ContentCenterError(400, 'invalid_request', '封面保存需要有效的内容版本') from None
                else:
                    try:
                        fields['tags'] = json.loads(fields.get('tags', '[]'))
                    except ValueError:
                        raise ContentCenterError(400, 'invalid_request', '标签必须是 JSON 字符串数组') from None
                    if fields.get('content_id') == '':
                        fields['content_id'] = None
                    if 'archive_only' in fields:
                        if fields['archive_only'] not in ('true', 'false'):
                            raise ContentCenterError(400, 'invalid_request', '导入选项无效，请重新选择视频')
                        fields['archive_only'] = fields['archive_only'] == 'true'
                    for key in ('recording_version','recording_revision'):
                        if key in fields:
                            if not re.fullmatch(r'[1-9][0-9]{0,9}',fields[key]):
                                raise ContentCenterError(422,'invalid_revision','稿件版本无效')
                            fields[key]=int(fields[key])
                    fields = UploadInput.model_validate(fields).model_dump()
                guard()
                return directory, saved, fields, guard
        except BaseException:
            if directory.parent == center.root / '_staging' and directory.resolve() == directory:
                shutil.rmtree(directory, ignore_errors=True)
            raise

    @router.post('/items/import')
    async def upload(request: Request, auth=Depends(authenticated)):
        directory = None
        try:
            directory, saved, fields, guard = await form_files(request, auth)
            item = await run_in_threadpool(invoke, service().import_file, user(auth), fields, saved['file'], cover_path=saved.get('cover'),
                cover_paths={kind: saved[kind + '_cover'] for kind in ('portrait', 'landscape') if kind + '_cover' in saved}, guard=guard, uploaded=True)
            return {'item': item}
        except ContentCenterError as exc:
            raise error(exc.status, exc.code, exc.message) from exc
        except ValidationError:
            raise error(422, 'invalid_request', '导入字段无效，请检查标题、标签和请求编号') from None
        except ClientDisconnect:
            raise error(400, 'upload_cancelled', '文件上传已取消') from None
        except FormError as exc:
            raise error(exc.status_code, 'invalid_upload', '上传表单无效，请检查文件和字段格式') from exc
        except OSError:
            raise error(400, 'import_failed', '无法保存导入文件，请检查磁盘空间') from None
        finally:
            if directory and directory.parent == service().root / '_staging' and directory.resolve() == directory:
                shutil.rmtree(directory, ignore_errors=True)

    @router.get('/items/{content_id}')
    def detail(content_id: str, auth=Depends(authenticated)):
        return invoke(service().get_item, user(auth), content_id)

    @router.post('/imports/prepare')
    async def prepare(request: Request, auth=Depends(authenticated)):
        from .content_video_prepare import prepare_video
        if not prepare_lock.acquire(blocking=False):
            raise error(409, 'generation_running', '已有视频正在生成发布信息，请等待完成后重试')
        directory = None
        try:
            directory, saved, fields, guard = await form_files(request, auth, prepare=True)
            return await run_in_threadpool(invoke, prepare_video, app, user(auth), saved['file'], fields, directory, guard)
        except ContentCenterError as exc:
            raise error(exc.status, exc.code, exc.message) from exc
        except ValidationError:
            raise error(422, 'invalid_request', '请检查生成平台、封面比例和补充说明') from None
        except (ClientDisconnect, FormError):
            raise error(400, 'invalid_upload', '视频上传已取消或表单无效') from None
        except OSError:
            raise error(400, 'import_failed', '无法保存临时视频，请检查磁盘空间') from None
        finally:
            if directory and directory.parent == service().root / '_staging' and directory.resolve() == directory:
                shutil.rmtree(directory, ignore_errors=True)
            prepare_lock.release()

    @router.post('/imports/preparations', status_code=202)
    async def prepare_start(request: Request, request_id: str = Query(min_length=1, max_length=128), auth=Depends(authenticated)):
        directory = None
        retained = False
        try:
            directory, saved, fields, guard = await form_files(request, auth, prepare=True)
            guard()
            value, retained = preparations().start(user(auth), request_id, saved['file'], fields, directory)
            return {'job': value}
        except ContentCenterError as exc:
            raise error(exc.status, exc.code, exc.message) from exc
        except (ValidationError, FormError, ClientDisconnect):
            raise error(400, 'invalid_upload', '视频上传已取消或生成设置无效') from None
        finally:
            if directory and not retained and directory.parent == service().root / '_staging' and directory.resolve() == directory:
                shutil.rmtree(directory, ignore_errors=True)

    @router.get('/imports/preparations/{identifier}')
    def prepare_status(identifier: str, auth=Depends(authenticated)):
        return {'job': invoke(preparations().read, user(auth), identifier)}

    @router.get('/imports/preparations')
    def prepare_list(auth=Depends(authenticated)):
        preparations()
        rows = app.state.store.all("""SELECT json_object('id',id,'business_number',json_extract(value,'$.business_number'),
            'status',json_extract(value,'$.status'),'stage',json_extract(value,'$.stage'),
            'created_at',json_extract(value,'$.created_at'),'title',json_extract(value,'$.title')) AS summary
            FROM content_prepare_runs WHERE user_id=? ORDER BY rowid DESC LIMIT 100""", (user(auth),))
        return {'items': [json.loads(row['summary']) for row in rows]}

    @router.post('/imports/preparations/{identifier}/resume')
    def prepare_resume(identifier: str, auth=Depends(authenticated)):
        return {'job': invoke(preparations().resume, user(auth), identifier)}

    @router.post('/imports/preparations/{identifier}/cancel')
    def prepare_cancel(identifier: str, auth=Depends(authenticated)):
        return {'job': invoke(preparations().cancel, user(auth), identifier)}

    @router.post('/imports/preparations/{identifier}/save')
    def save_preparation(identifier: str, body: SavePreparationInput, auth=Depends(authenticated)):
        job = invoke(preparations().read, user(auth), identifier, public=False)
        if job['status'] in {'queued', 'running'}:
            raise error(409, 'preparation_running', '原任务还在处理，请等待完成或先停止')
        source = Path(job['_path']).resolve()
        if not source.is_relative_to(service().root / '_staging') or not source.is_file():
            raise error(404, 'not_found', '原视频暂不可用，请重新选择视频')
        candidate = (job.get('result') or {}).get('candidate') or {}
        fields = {'request_id': body.request_id, 'title': candidate.get('title') or source.stem.removeprefix('file-'),
                  'body': candidate.get('description', ''), 'tags': candidate.get('tags', []),
                  'topic': '', 'direction': '', 'archive_only': not bool(candidate)}
        covers = {}
        folder = Path(job['_directory']).resolve()
        for kind in ('portrait', 'landscape'):
            cover = folder / kind / 'cover.png'
            if cover.is_file() and not cover.is_symlink():
                covers[kind] = cover
        item = invoke(service().import_file, user(auth), fields, source, cover_paths=covers, uploaded=True, guard=session_guard(auth))
        return {'item': item}

    @file_route(router, app, '/imports/preparations/{identifier}/file')
    def prepare_file(identifier: str, auth=Depends(authenticated)):
        job = invoke(preparations().read, user(auth), identifier, public=False)
        path = Path(job['_path']).resolve()
        if not path.is_relative_to(service().root / '_staging') or not path.is_file():
            raise error(404, 'not_found', '原视频无法读取，请重新选择视频')
        return FileResponse(path, media_type='video/mp4', headers={'Cache-Control': 'private, no-store'})

    @router.post('/imports/local-prepare')
    def local_prepare(body: LocalPrepareVideoInput, auth=Depends(authenticated)):
        from .content_video_prepare import prepare_video
        if not prepare_lock.acquire(blocking=False):
            raise error(409, 'generation_running', '已有视频正在生成发布信息，请等待完成后重试')
        center = service()
        directory = center.root / '_staging' / str(uuid.uuid4())
        guard = session_guard(auth)
        try:
            source = invoke(center._source_file, user(auth), body.output_path)
            directory.mkdir(parents=True, exist_ok=False)
            if directory.resolve() != directory:
                raise error(409, 'invalid_storage', '临时目录无法使用，请检查工作目录')
            copied = directory / 'source.mp4'
            before = source.stat()
            shutil.copyfile(source, copied)
            after = source.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise error(409, 'file_changed', '视频在读取期间变化，请稍后重试')
            fields = PrepareVideoInput.model_validate(body.model_dump(exclude={'output_path'}))
            return invoke(prepare_video, app, user(auth), copied, fields, directory, guard)
        except OSError:
            raise error(400, 'import_failed', '无法读取视频或写入临时目录') from None
        finally:
            if directory.parent == center.root / '_staging' and directory.resolve() == directory:
                shutil.rmtree(directory, ignore_errors=True)
            prepare_lock.release()

    @router.patch('/items/{content_id}')
    def update(content_id: str, body: PatchInput, auth=Depends(authenticated)):
        return {'item': invoke(service().patch_item, user(auth), content_id, body.model_dump(exclude_unset=True))}

    @router.post('/items/{content_id}/select-media')
    def select(content_id: str, body: SelectMediaInput, auth=Depends(authenticated)):
        return {'item': invoke(service().select_media, user(auth), content_id, body.model_dump())}

    @router.post('/items/{content_id}/cover')
    async def cover(content_id: str, request: Request, auth=Depends(authenticated)):
        directory = None
        try:
            directory, saved, fields, guard = await form_files(request, auth, cover_only=True)
            item = await run_in_threadpool(invoke, service().set_cover, user(auth), content_id, saved['file'], fields['expected_version'], guard=guard, kind=fields.get('kind', 'default'))
            return {'item': item}
        except ContentCenterError as exc:
            raise error(exc.status, exc.code, exc.message) from exc
        except ClientDisconnect:
            raise error(400, 'upload_cancelled', '封面上传已取消') from None
        except FormError as exc:
            raise error(exc.status_code, 'invalid_upload', '上传表单无效，请检查封面和字段格式') from exc
        except OSError:
            raise error(400, 'import_failed', '无法保存封面，请检查磁盘空间') from None
        finally:
            if directory and directory.parent == service().root / '_staging' and directory.resolve() == directory:
                shutil.rmtree(directory, ignore_errors=True)

    @file_route(router, app, '/covers/{cover_id}')
    def cover_read(cover_id: str, auth=Depends(authenticated)):
        path, mime = invoke(service().cover_file, user(auth), cover_id)
        return FileResponse(path, media_type=mime, headers={'Cache-Control': 'private, no-store'})

    @router.post('/items/{content_id}/publications')
    def publication(content_id: str, body: PublicationInput, auth=Depends(authenticated)):
        return {'publication': invoke(service().add_publication, user(auth), content_id, body.model_dump())}

    @router.post('/publications/{publication_id}/metrics')
    def metrics(publication_id: str, body: MetricInput, auth=Depends(authenticated)):
        return {'snapshot': invoke(service().add_metrics, user(auth), publication_id, body.model_dump())}

    @router.post('/publications/{publication_id}/comments')
    def comments(publication_id: str, body: CommentInput, auth=Depends(authenticated)):
        return {'comment': invoke(service().add_comment, user(auth), publication_id, body.model_dump())}

    @router.get('/reviews')
    def reviews(auth=Depends(authenticated)):
        return {'items': invoke(service().list_reviews, user(auth))}

    @router.post('/reviews')
    def review(body: ReviewInput, auth=Depends(authenticated)):
        return {'review': invoke(service().create_review, user(auth), body.model_dump())}

    @router.get('/reviews/{review_id}')
    def review_detail(review_id: str, auth=Depends(authenticated)):
        return {'review': invoke(service().get_review, user(auth), review_id)}

    @router.post('/reviews/{review_id}/actions')
    def action(review_id: str, body: ActionInput, auth=Depends(authenticated)):
        return {'action': invoke(service().adopt_action, user(auth), review_id, body.model_dump())}

    return router
