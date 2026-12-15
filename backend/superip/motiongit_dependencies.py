"""Diagnose template installers and recover only verified, exact wheel bytes."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .media_runner import MediaFailure

WHEEL = re.compile(r'\b([A-Za-z0-9][A-Za-z0-9_.+!-]*\.whl)\b')
HASH = re.compile(r'Expected sha256\s+([a-f0-9]{64})\s+Got\s+([a-f0-9]{64})', re.I)
MAX_WHEEL_BYTES = 256 * 1024 * 1024


def diagnose(text):
    """Only return technical fields, never command lines, paths or credentials."""
    match = HASH.search(text)
    wheels = list(dict.fromkeys(WHEEL.findall(text)))
    result = {'category': 'runtime_error', 'retryable': False, 'wheels': wheels[-24:]}
    if match:
        result.update(category='dependency_hash_mismatch', retryable=True,
                      expected_sha256=match[1].lower(), actual_sha256=match[2].lower())
    elif 'Persistent dependency cache contains unexpected source files' in text:
        result.update(category='dependency_cache_invalid', retryable=True)
    elif re.search(r'(?i)(ReadTimeoutError|ConnectTimeout|ConnectionResetError|ConnectionError|'
                   r'connection (?:reset|broken|aborted)|incomplete.?read|Temporary failure in name resolution|'
                   r'getaddrinfo failed|ETIMEDOUT|ECONNRESET|EAI_AGAIN|HTTP error 502|502 Server Error|E502)', text):
        result.update(category='dependency_download_failed', retryable=True)
    elif re.search(r'(?i)(CERTIFICATE_VERIFY_FAILED|certificate verify failed|SSLCertVerificationError)', text):
        result['category'] = 'dependency_certificate_failed'
    elif re.search(r'(?i)(PermissionError|Access is denied|EACCES|Permission denied)', text):
        result['category'] = 'dependency_permission_failed'
    elif re.search(r'(?i)(No space left|not enough space|ENOSPC|disk full)', text):
        result['category'] = 'dependency_disk_full'
    return result


def message(detail):
    return {
        'dependency_hash_mismatch': '模板依赖下载不完整或校验未通过，已有素材与工程已保留。',
        'dependency_download_failed': '模板依赖下载连接异常，已有素材与工程已保留。',
        'dependency_cache_invalid': '模板依赖缓存未通过检查，已有素材与工程已保留。',
        'dependency_certificate_failed': '模板依赖下载的安全连接校验未通过，请检查网络后继续原任务。',
        'dependency_permission_failed': '模板运行目录暂时无法写入，请检查目录权限后继续原任务。',
        'dependency_disk_full': '模板运行目录空间不足，请释放空间后继续原任务。',
    }.get(detail.get('category'), '模板运行步骤未完成，已有素材与工程已保留，请查看故障资料。')


def wheelhouse(runtime):
    return runtime.data_dir / 'motion-runtime/verified-wheels' / runtime.meta['content']['sha256'][:20]


def check(stop):
    if stop.is_set():
        raise MediaFailure('cancelled', '剪辑已停止，已有工程与素材保留。')


def recover(runtime, detail, *, client=None):
    """Find the wheel by expected hash in official metadata; never change versions.

    A fresh setup cache handles transient transport errors. For a hash mismatch,
    repair the exact file from its official URL and atomically seed pip find-links.
    The caller owns and persists the finite recovery budget.
    """
    check(runtime.stop)
    if not detail.get('retryable'):
        raise MediaFailure('motion_dependency_not_retryable', message(detail), details={'dependency': detail})
    if detail['category'] == 'dependency_cache_invalid':
        from .feature_updates import _process_lock
        from .motiongit_session import save
        with _process_lock(runtime.cache_pointer.with_suffix('.lock')):
            try:
                current = json.loads(runtime.cache_pointer.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                current = {}
            if current.get('root') == runtime.runtime_cache.name:
                save(runtime.cache_pointer, {'ready': False, 'root': runtime.runtime_cache.name,
                                             'content': runtime.meta['content']['sha256']})
        return {'strategy': 'fresh_runtime_cache', 'previous_cache_preserved': True}
    if detail['category'] != 'dependency_hash_mismatch':
        return {'strategy': 'fresh_download_cache', 'verified_wheel': False}
    expected = detail.get('expected_sha256', '')
    if not re.fullmatch('[a-f0-9]{64}', expected):
        raise MediaFailure('motion_dependency_identity_missing', '无法确认失败依赖的版本，已有工程保留。')
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(30, connect=10), follow_redirects=False, trust_env=False)
    try:
        candidate = None
        for filename in detail.get('wheels', [])[-24:]:
            check(runtime.stop)
            if not WHEEL.fullmatch(filename):
                continue
            parts = filename[:-4].split('-')
            if len(parts) < 5:
                continue
            package, version = parts[:2]
            response = client.get(f'https://pypi.org/pypi/{package}/{version}/json')
            if response.status_code == 404:
                continue  # An unused resolver candidate is not the failed wheel.
            response.raise_for_status()
            if len(response.content) > 4 * 1024 * 1024:
                raise ValueError('metadata too large')
            for item in response.json().get('urls', []):
                if item.get('filename') == filename and item.get('digests', {}).get('sha256') == expected:
                    candidate = item
                    break
            if candidate:
                break
        if not candidate:
            raise MediaFailure('motion_dependency_identity_missing', '官方记录未能确认失败依赖，已有工程保留，请查看故障资料。')
        url = urlparse(candidate['url'])
        size = candidate.get('size')
        if (url.scheme != 'https' or url.hostname != 'files.pythonhosted.org' or url.port not in (None, 443)
                or url.username or url.password or url.query or url.fragment
                or type(size) is not int or not 0 < size <= MAX_WHEEL_BYTES):
            raise ValueError('invalid dependency source')
        folder = wheelhouse(runtime)
        folder.mkdir(parents=True, exist_ok=True)
        if folder.is_symlink() or not folder.resolve().is_relative_to(runtime.data_dir.resolve()):
            raise ValueError('invalid wheel cache')
        target = folder / candidate['filename']
        if target.exists():
            if target.is_symlink():
                raise ValueError('invalid wheel file')
            if target.stat().st_size == size and hashlib.sha256(target.read_bytes()).hexdigest() == expected:
                return {'strategy': 'verified_wheel_cache', 'filename': target.name, 'bytes': size, 'sha256': expected}
            # Preserve the failed file without deleting other jobs' caches.
            target.rename(target.with_name(target.name + '.invalid-' + uuid.uuid4().hex))
        partial = folder / ('.download-' + uuid.uuid4().hex)
        total, digest = 0, hashlib.sha256()
        try:
            with client.stream('GET', candidate['url']) as response:
                response.raise_for_status()
                with partial.open('xb') as output:
                    for chunk in response.iter_bytes(256 * 1024):
                        check(runtime.stop)
                        total += len(chunk)
                        if total > size:
                            raise ValueError('dependency exceeds expected size')
                        output.write(chunk)
                        digest.update(chunk)
                        callback = getattr(runtime, 'progress', None)
                        if callback:
                            callback(f'正在重新下载模板依赖（{total / 1048576:.1f}/{size / 1048576:.1f} MB）', 18)
            if total != size or digest.hexdigest() != expected:
                raise MediaFailure('motion_dependency_download_incomplete', '模板依赖重新下载后仍不完整，已有工程保留，可稍后继续原任务。',
                                   details={'dependency': {'category': 'dependency_hash_mismatch', 'retryable': True,
                                            'expected_bytes': size, 'received_bytes': total,
                                            'expected_sha256': expected, 'actual_sha256': digest.hexdigest(),
                                            'wheels': [candidate['filename']]}})
            check(runtime.stop)
            partial.replace(target)
            return {'strategy': 'official_verified_download', 'filename': target.name, 'bytes': total, 'sha256': expected}
        finally:
            # Incomplete bytes stay available for diagnosis, never become .whl.
            pass
    except (httpx.HTTPError, OSError, ValueError, KeyError) as exc:
        raise MediaFailure('motion_dependency_recovery_failed', '模板依赖下载暂未恢复，已有工程保留，请稍后继续原任务。',
                           details={'dependency': detail, 'error_type': type(exc).__name__}) from exc
    finally:
        if own:
            client.close()


class DownloadProgress:
    def __init__(self, callback):
        self.callback, self.tail, self.last = callback, '', None

    def __call__(self, text):
        if not self.callback:
            return
        self.tail = (self.tail + text)[-16000:]
        updates = []
        for match in re.finditer(r'(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)\s*(kB|MB|GB)', self.tail):
            current, total, unit = match.groups()
            updates.append((match.end(), f'正在下载模板依赖（{current}/{total} {unit}）'))
        for match in re.finditer(r'(\d{1,3})%\s+of\s+(\d{1,6}(?:\.\d{1,3})?)\s*(KiB|MiB|GiB)', self.tail):
            percent, total, unit = match.groups()
            if int(percent) <= 100 and float(total) > 0:
                updates.append((match.end(), f'正在下载模板依赖（{percent}%，共 {total} {unit}）'))
        for match in re.finditer(r'Downloading|Collecting|npm http fetch|Installing collected packages', self.tail):
            updates.append((match.end(), '正在安装已下载的模板依赖' if match.group() == 'Installing collected packages' else '正在下载模板依赖，请稍候'))
        if not updates:
            return
        value = max(updates, key=lambda update: update[0])[1]
        if value != self.last:
            self.callback(value, 18)
            self.last = value
