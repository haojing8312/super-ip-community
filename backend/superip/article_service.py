"""Capture articles and add their media to the current account’s material library."""
from __future__ import annotations

import asyncio
import hashlib
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import Field

from .article_browser_cache import cached_media
from .article_content import public_url
from .article_download import fetch_public, prepare_media
from .browser_service import BrowserRead, now
from .ip_profile import StrictInput, encoded
from .media import load_config
from .media_runner import MediaFailure
from .task_concurrency import TaskExecutor


class ArticleStart(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=1, max_length=4000)


ARTICLE_BYTES = 512 * 1024 * 1024
RESOURCE_BYTES = 128 * 1024 * 1024


class ArticleScript(StrictInput):
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


def public_error(exc, fallback):
    from .diagnostics.error_details import redact_error
    # Unexpected OS/network errors may carry a private filesystem path.
    message = getattr(exc, 'message', None)
    if not message and type(exc) is ValueError:
        message = str(exc)
    return redact_error(message)[:400] if message else fallback


def adopt_material(media, reference, kind):
    only_cover = media.get('kind') == 'video' and kind == 'image'
    media.update(status='cover_only' if only_cover else 'ready', material=reference, kind=kind,
                 error='仅取得封面，未取得视频；可使用封面或补充视频' if only_cover else '')


class ArticleService:
    def __init__(self, app, error):
        self.app, self.error, self.store = app, error, app.state.store
        self.lock = threading.RLock()
        self.pool = TaskExecutor(thread_name_prefix='article-import')
        self.stops = {}
        with self.store.transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS article_sources(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,url TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id))')
            for row in db.execute('SELECT value FROM article_sources').fetchall():
                value = json.loads(row['value'])
                if value['status'] in {'reading', 'downloading'}:
                    value.update(status='interrupted', message='读取已中断，已取得的内容保留，可继续读取素材。')
                    self._save(db, value)

    def _save(self, db, value):
        value['updated_at'] = now()
        db.execute('UPDATE article_sources SET value=? WHERE id=? AND user_id=?', (encoded(value), value['id'], value['user_id']))

    def _read(self, user, identifier):
        row = self.store.one('SELECT value FROM article_sources WHERE id=? AND user_id=?', (identifier, str(user)))
        if not row: raise self.error(404, 'article_not_found', '文章不存在或不属于当前账号')
        return json.loads(row['value'])

    def public(self, value):
        result = {k: deepcopy(v) for k, v in value.items() if k not in {'user_id', 'request_id'} and not k.startswith('_')}
        if result.get('snapshot'):
            from .article_wechat import public_snapshot
            result['snapshot'] = public_snapshot(result['snapshot'])
        return result

    def get(self, user, identifier):
        return self.public(self._read(user, identifier))

    def listing(self, user):
        rows = self.store.all(
            """SELECT value FROM article_sources WHERE user_id=?
               ORDER BY json_extract(value, '$.updated_at') DESC, rowid DESC LIMIT 12""",
            (str(user),),
        )
        keys = ('id', 'url', 'status', 'message', 'updated_at')
        return [{key: item[key] for key in keys} for item in (json.loads(row['value']) for row in rows)]

    def session_stamp(self):
        return self.app.state.local_agent_session_stamp()


    def start(self, user, body):
        try: url = public_url(body.url)
        except ValueError as exc: raise self.error(400, 'article_url_invalid', str(exc)) from None
        with self.lock:
            row = self.store.one('SELECT id,url FROM article_sources WHERE user_id=? AND request_id=?', (str(user), body.request_id))
            if row:
                if row['url'] != url: raise self.error(409, 'idempotency_conflict', '这次读取请求已用于另一个网页')
                return self.get(user, row['id'])
            browser = self.app.state.browser_service.start(str(user), BrowserRead(request_id='article:'+hashlib.sha256(body.request_id.encode()).hexdigest(),
                platform='webpage', operation='article', url=url))
            value = {'id': str(uuid4()), 'user_id': str(user), 'request_id': body.request_id, 'url': url,
                     'browser_job_id': browser['id'], 'status': 'reading', 'message': '正在内置浏览器读取文章',
                     'snapshot': None, 'created_at': now(), 'updated_at': now()}
            with self.store.transaction() as db:
                db.execute('INSERT INTO article_sources VALUES(?,?,?,?,?)', (value['id'], str(user), body.request_id, url, encoded(value)))
            self._launch(value)
            return self.public(value)

    def _launch(self, value):
        stop = threading.Event(); self.stops[value['id']] = stop
        stamp = self.session_stamp()
        self.pool.submit(self._run, value, stop, stamp)

    def _persist(self, value, stop, stamp=None):
        with self.lock:
            if stop.is_set(): raise MediaFailure('interrupted', '读取已停止，已取得的资料保留。')
            if stamp is not None and stamp != self.session_stamp():
                raise MediaFailure('interrupted', '账号已变化，已取得的资料保留。')
            with self.store.transaction() as db: self._save(db, value)

    def _run(self, value, stop, stamp):
        user = value['user_id']
        directory = Path(self.app.state.settings.data_dir) / 'articles' / value['id']
        workspace = None
        try:
            directory.mkdir(parents=True, exist_ok=True)
            workspace = TemporaryDirectory(prefix='import-', dir=directory)
            directory = Path(workspace.name)
            deadline = time.monotonic() + 720
            while not value.get('snapshot'):
                if stop.wait(.25): raise MediaFailure('interrupted', '读取已停止')
                if stamp != self.session_stamp(): raise MediaFailure('interrupted', '账号已变化，读取已停止')
                if time.monotonic() > deadline: raise ValueError('文章读取超时，请在网页完成验证后重新读取')
                job = self.app.state.browser_service.get(user, value['browser_job_id'])
                if job['status'] in {'queued', 'reading', 'waiting_user'}: continue
                if job['status'] not in {'succeeded', 'partial'} or not (job.get('result') or {}).get('sha256'):
                    raise ValueError(job.get('message') or '未取得文章正文')
                value.update(snapshot=self.app.state.browser_service.article_capture(user, value['browser_job_id']),
                             status='downloading', message='正在保存文章素材')
                value['_media_cache'] = self.app.state.browser_service.media.get(value['browser_job_id'], {}).get('article_assets', {})
                self._persist(value, stop, stamp)
            snapshot = value['snapshot']; known = {}
            total = 0
            for media in snapshot['media']:
                if stop.is_set() or stamp != self.session_stamp():
                    raise MediaFailure('interrupted', '读取已停止，已取得的资料保留。')
                if media.get('material'):
                    known[media['url']] = (media['material'], media['kind'], media['status'])
                    continue
                if media['url'] in known:
                    ref, kind, _ = known[media['url']]
                    adopt_material(media, ref, kind); continue
                try:
                    if not media['url'] or media.get('embedded'):
                        raise ValueError('嵌入播放器尚未提供可下载文件，可手动补充对应视频')
                    if total >= ARTICLE_BYTES: raise ValueError('本次素材总量达到512 MB，其余素材可手动补充')
                    path = directory / (media['id'] + '.download')
                    cached = value.get('_media_cache', {}).get(media['url'])
                    if cached and cached_media(self.app.state.settings.data_dir, cached, path, owner=user, job_id=value['browser_job_id']):
                        receipt = {'size': path.stat().st_size}
                    else:
                        receipt = fetch_public(media['url'], path, referer=snapshot['url'], stop=stop, max_bytes=min(RESOURCE_BYTES, ARTICLE_BYTES - total))
                    if receipt['size'] > ARTICLE_BYTES - total:
                        raise ValueError('本次素材总量达到512 MB，其余素材可手动补充')
                    total += receipt['size']
                    config = load_config(self.store, user)
                    prepared = prepare_media(path, config, stop)
                    if stop.is_set() or stamp != self.session_stamp():
                        raise MediaFailure('interrupted', '读取已停止，已取得的资料保留。')
                    description = '\n'.join(filter(None, [media.get('caption'), media.get('before'), media.get('after')]))[:500]
                    imported = asyncio.run(self.app.state.material_import_owned_file(user, prepared,
                        description=description or '文章中的画面素材', request_id=f'article:{value["id"]}:{media["id"]}'))
                    item = imported['item']
                    adopt_material(media, {'id': item['id'], 'version': item['version']}, item.get('kind', media['kind']))
                    known[media['url']] = (media['material'], media['kind'], media['status'])
                except Exception as exc:
                    if stop.is_set() or isinstance(exc, MediaFailure) and exc.code == 'interrupted': raise
                    media.update(status='unavailable', error=public_error(exc, '暂时无法取得此素材，可稍后重试。'))
                self._persist(value, stop, stamp)
            for media in snapshot['media']:
                poster = media.get('poster_url')
                if not poster or media.get('poster_material'): continue
                try:
                    if stop.is_set() or stamp != self.session_stamp(): raise MediaFailure('interrupted', '读取已停止')
                    if poster in known and known[poster][1] == 'image':
                        media.update(poster_material=known[poster][0], poster_status='ready'); continue
                    if total >= ARTICLE_BYTES: raise ValueError('本次素材总量达到512 MB，封面可稍后补充')
                    path = directory / (media['id'] + '-poster.download')
                    cached = value.get('_media_cache', {}).get(poster)
                    if not cached or not cached_media(self.app.state.settings.data_dir, cached, path, owner=user, job_id=value['browser_job_id']):
                        fetch_public(poster, path, referer=snapshot['url'], stop=stop, max_bytes=min(RESOURCE_BYTES, ARTICLE_BYTES - total))
                    size = path.stat().st_size
                    if size > ARTICLE_BYTES - total:
                        raise ValueError('本次素材总量达到512 MB，封面可稍后补充')
                    total += size
                    prepared = prepare_media(path, load_config(self.store, user), stop)
                    if prepared.suffix not in {'.png', '.jpg', '.webp'}: raise ValueError('该封面地址未返回图片')
                    if stop.is_set() or stamp != self.session_stamp(): raise MediaFailure('interrupted', '读取已停止')
                    item = asyncio.run(self.app.state.material_import_owned_file(user, prepared,
                        description='文章视频封面：'+snapshot['title'][:200], request_id=f'article:{value["id"]}:{media["id"]}:poster'))['item']
                    media.update(poster_material={'id':item['id'],'version':item['version']}, poster_status='ready', poster_error='')
                    known[poster] = (media['poster_material'], 'image', 'ready')
                except Exception as exc:
                    if stop.is_set() or isinstance(exc, MediaFailure) and exc.code == 'interrupted': raise
                    media.update(poster_status='unavailable', poster_error=public_error(exc, '暂时无法取得此素材，可稍后重试。'))
                self._persist(value, stop, stamp)
            missing = sum(m['status'] != 'ready' for m in snapshot['media']) + sum(bool(m.get('poster_url')) and m.get('poster_status')!='ready' for m in snapshot['media'])
            available = sum(bool(m.get('material')) for m in snapshot['media'])
            value.update(status='partial' if missing or not snapshot['complete'] else 'ready',
                         message=f'已读取正文与{available}处素材' + (f'，{missing}处内容仍需补充或核对' if missing else ''))
            self._persist(value, stop, stamp)
        except Exception as exc:
            with self.lock:
                current = self._read(user, value['id'])
                if current['status'] != 'cancelled':
                    current.update(status='interrupted' if stop.is_set() or isinstance(exc, MediaFailure) and exc.code == 'interrupted' else 'failed',
                                   message=public_error(exc, '文章读取未完成，请重试。'))
                    with self.store.transaction() as db: self._save(db, current)
        finally:
            try:
                if workspace is not None:
                    workspace.cleanup()
            finally:
                with self.lock:
                    self.stops.pop(value['id'], None)

    def cancel(self, user, identifier):
        with self.lock:
            value = self._read(user, identifier)
            if value['status'] in {'reading', 'downloading'}:
                if identifier in self.stops: self.stops[identifier].set()
                self.app.state.browser_service.cancel(str(user), value['browser_job_id'])
                value.update(status='cancelled', message='读取已停止，已取得的内容保留。')
                with self.store.transaction() as db: self._save(db, value)
            return self.public(value)

    def resume(self, user, identifier):
        with self.lock:
            value = self._read(user, identifier)
            if identifier in self.stops or value['status'] == 'ready':
                return self.public(value)
            if not value.get('snapshot'): raise self.error(409, 'article_capture_required', '尚未读到正文，请重新读取网页')
            value.update(status='downloading', message='正在继续读取缺失素材')
            with self.store.transaction() as db: self._save(db, value)
            self._launch(value)
            return self.public(value)

    def script_origin(self, user, identifier, expected_sha):
        value = self._read(user, identifier)
        snapshot = value.get('snapshot')
        if not snapshot or snapshot['sha256'] != expected_sha:
            raise self.error(409, 'article_changed', '网页正文尚未读取或版本已变化，请重新打开原文。')
        if not snapshot['complete']:
            raise self.error(409, 'article_body_incomplete', '当前仅取得部分正文，请重新读取完整网页后再打开讲解稿。')
        url = urlsplit(snapshot['url'])
        origin = {'id': value['id'], 'sha256': snapshot['sha256'],
                  'url': urlunsplit((url.scheme, url.netloc, url.path, '', ''))}
        return origin, snapshot

    def open_script(self, user, identifier, body):
        origin, snapshot = self.script_origin(user, identifier, body.sha256)
        if len(snapshot['text']) > 30000:
            raise self.error(400, 'article_script_too_long', '完整原文已保留。讲解稿最多支持 30000 字，请复制所需段落到已有稿件。')
        from .video_copy import ManualProjectCreate
        # Reopening or losing the creation response always recovers the same draft.
        request = ManualProjectCreate(request_id=f"article:{origin['id']}:{snapshot['sha256']}",
                                      title=snapshot['title'] or '网页文章', body=snapshot['text'])
        return self.app.state.video_copy_actions.create_manual(str(user), request, article=origin)

    def close(self):
        with self.lock:
            for stop in self.stops.values(): stop.set()
        self.pool.shutdown(wait=True)


def register_articles(app, authenticated):
    router = APIRouter(prefix='/api/articles')

    @router.get('')
    def listing(auth=Depends(authenticated)):
        return {'articles': app.state.article_sources.listing(str(auth['user']['id']))}

    @router.post('')
    def start(body: ArticleStart, auth=Depends(authenticated)):
        return {'article': app.state.article_sources.start(str(auth['user']['id']), body)}

    @router.get('/{identifier}')
    def get(identifier: str, auth=Depends(authenticated)):
        return {'article': app.state.article_sources.get(str(auth['user']['id']), identifier)}

    @router.post('/{identifier}/cancel')
    def cancel(identifier: str, auth=Depends(authenticated)):
        return {'article': app.state.article_sources.cancel(str(auth['user']['id']), identifier)}

    @router.post('/{identifier}/resume')
    def resume(identifier: str, auth=Depends(authenticated)):
        return {'article': app.state.article_sources.resume(str(auth['user']['id']), identifier)}

    @router.post('/{identifier}/script')
    def open_script(identifier: str, body: ArticleScript, auth=Depends(authenticated)):
        return app.state.article_sources.open_script(str(auth['user']['id']), identifier, body)

    app.include_router(router)
