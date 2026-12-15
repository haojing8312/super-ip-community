"""Capture only observed image/video responses from the task-owned WebView."""
from __future__ import annotations
import hashlib
import threading
import re
from urllib.parse import urlsplit
from pathlib import Path

from .article_content import public_url


class ArticleResponseCache:
    def __init__(self, root, owner, job_id, page_url=''):
        self.root = Path(root).resolve()
        self.directory = self.root / 'article-browser-cache' / hashlib.sha256(str(owner).encode()).hexdigest()[:20] / hashlib.sha256(job_id.encode()).hexdigest()[:20]
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.items = {}; self.pending = set(); self.total = 0
        self.closed = False
        self.page_url = page_url
        self.document = None

    def snapshot(self):
        with self.lock: return {url: dict(item) for url, item in self.items.items()}

    def capture(self, event, delegates):
        try:
            url = public_url(str(event.Request.Uri))
            mime = str(event.Response.Headers.GetHeader('Content-Type')).split(';')[0].lower()
            document = (mime == 'text/html' and url == self.page_url and urlsplit(url).hostname == 'mp.weixin.qq.com')
            status = int(event.Response.StatusCode)
            if status == 206:
                extent = re.fullmatch(r'bytes 0-(\d+)/(\d+)', str(event.Response.Headers.GetHeader('Content-Range')))
                if not extent or int(extent[1])+1 != int(extent[2]): return
            elif status != 200: return
            if not document and not mime.startswith(('image/', 'video/')): return
            with self.lock:
                if self.closed or url in self.items or url in self.pending or self.total >= 512*1024*1024 or len(self.pending) >= 32: return
                self.pending.add(url)
            from System import Action, Array, Byte
            from System.IO import Stream
            from System.Threading.Tasks import Task, TaskScheduler
            def done(task):
                try:
                    stream = task.Result
                    if stream is None:
                        with self.lock: self.pending.discard(url)
                        return
                    def save():
                        target = self.directory / (hashlib.sha256(url.encode()).hexdigest()+'.bin')
                        try:
                            size = 0; digest = hashlib.sha256(); buffer = Array.CreateInstance(Byte, 128*1024)
                            with target.open('wb') as output:
                                while count := stream.Read(buffer, 0, len(buffer)):
                                    if self.closed: return
                                    size += count
                                    if size > (12 if document else 128)*1024*1024: return
                                    with self.lock:
                                        if self.total + count > 512*1024*1024: return
                                        self.total += count
                                    chunk = bytes(buffer)[:count]; output.write(chunk); digest.update(chunk)
                            if size:
                                with self.lock:
                                    record = {'path': target.relative_to(self.root).as_posix(), 'sha256': digest.hexdigest(), 'size': size}
                                    if document: self.document = record
                                    else: self.items[url] = record
                        finally:
                            stream.Dispose()
                            with self.lock: self.pending.discard(url)
                    threading.Thread(target=save, name='article-response-copy', daemon=True).start()
                except Exception:
                    with self.lock: self.pending.discard(url)
                finally:
                    if callback in delegates: delegates.remove(callback)
            callback = Action[Task[Stream]](done); delegates.append(callback)
            event.Response.GetContentAsync().ContinueWith(callback, TaskScheduler.FromCurrentSynchronizationContext())
        except Exception:
            # DOM candidates remain visible and the checked public downloader can retry.
            with self.lock:
                if 'url' in locals(): self.pending.discard(url)


def cached_media(root, record, target, *, owner=None, job_id=None):
    """A host receipt is never authority to read an arbitrary local file."""
    root = Path(root).resolve(); base = root / 'article-browser-cache'
    path = root / str(record.get('path', ''))
    if owner is not None and job_id is not None:
        base = base / hashlib.sha256(str(owner).encode()).hexdigest()[:20] / hashlib.sha256(job_id.encode()).hexdigest()[:20]
    if not path.resolve().is_relative_to(base) or path.is_symlink() or not path.is_file(): return False
    if type(record.get('size')) is not int or not 0 < record['size'] <= 128*1024*1024 or path.stat().st_size != record['size']: return False
    digest = hashlib.sha256()
    size = 0
    with path.open('rb') as source, Path(target).open('wb') as output:
        while chunk := source.read(1024*1024):
            size += len(chunk)
            if size > record['size']: return False
            digest.update(chunk); output.write(chunk)
    return digest.hexdigest() == record.get('sha256')


def captured_document(root, record, owner, job_id):
    if not isinstance(record, dict) or type(record.get('size')) is not int or not 0 < record['size'] <= 12*1024*1024: return None
    root = Path(root).resolve()
    expected = root/'article-browser-cache'/hashlib.sha256(str(owner).encode()).hexdigest()[:20]/hashlib.sha256(job_id.encode()).hexdigest()[:20]
    path = root / str(record.get('path', ''))
    if not path.resolve().is_relative_to(expected) or path.is_symlink() or not path.is_file() or path.stat().st_size != record['size']: return None
    raw=path.read_bytes()
    if len(raw) != record['size'] or hashlib.sha256(raw).hexdigest() != record.get('sha256'): return None
    return raw.decode('utf-8', errors='replace')
