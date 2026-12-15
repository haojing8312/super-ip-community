"""Public media fetches with pinned, globally routable destinations on every hop."""
from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urljoin

from .article_content import public_url
from .media_runner import MediaFailure, run_command


_PROXY_DNS_RANGE = ipaddress.ip_network('198.18.0.0/15')


def _resolve_proxy_dns(host):
    """Recover public DNS for a proxy-synthesized answer without using that IP."""
    import re

    domain = host.rstrip('.').encode('idna').decode('ascii')
    if len(domain) > 253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label, re.I)
                                    for label in domain.split('.')):
        raise ValueError('网页域名无效')
    # Transport sends a DNS name only, with no URL path, user data or cookies.
    # Connect to the resolver bootstrap IP and verify the resolver's TLS name.
    connection = http.client.HTTPConnection('dns.google', 443, timeout=6)
    try:
        connection.sock = socket.create_connection(('8.8.8.8', 443), timeout=6)
        connection.sock = ssl.create_default_context().wrap_socket(connection.sock, server_hostname='dns.google')
        query = urlencode({'name': domain, 'type': 'A', 'edns_client_subnet': '0.0.0.0/0'})
        connection.request('GET', '/resolve?' + query, headers={'Accept': 'application/dns-json', 'Connection': 'close'})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError('公网解析暂不可用')
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError('公网解析结果过大')
        result = json.loads(raw)
        if not isinstance(result, dict) or result.get('Status') != 0 or result.get('TC'):
            raise ValueError('无法确认此网页的公网地址')
        answers = result.get('Answer', [])
        if not isinstance(answers, list):
            raise ValueError('公网解析结果无效')
        return [ipaddress.IPv4Address(item['data']) for item in answers
                if isinstance(item, dict) and item.get('type') == 1 and isinstance(item.get('data'), str)]
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError('当前网络代理提供了虚拟地址，暂时无法核对公网地址') from exc
    finally:
        connection.close()


def public_addresses(host, port):
    resolved = list(dict.fromkeys(ipaddress.ip_address(row[4][0])
                    for row in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    # Mixed answers and explicit IP URLs cannot enter the alternate resolver.
    if resolved and all(address in _PROXY_DNS_RANGE for address in resolved):
        try:
            ipaddress.ip_address(host.rstrip('.'))
        except ValueError:
            resolved = _resolve_proxy_dns(host)
    if not resolved or any(not address.is_global or address.is_multicast for address in resolved):
        raise ValueError('网页资源指向本机或内网，已停止读取')
    return [str(address) for address in sorted(set(resolved), key=lambda address: address.version)]


def fetch_public(url, target: Path, *, referer='', stop, max_bytes=128 * 1024 * 1024):
    started = time.monotonic()
    if referer:
        source = urlsplit(referer)
        referer = source.scheme + '://' + source.netloc + source.path
    for _ in range(6):
        if stop.is_set(): raise MediaFailure('interrupted', '文章读取已停止，已取得的资料保留。')
        url = public_url(url); parsed = urlsplit(url)
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        addresses = public_addresses(parsed.hostname, port)
        connection = http.client.HTTPConnection(parsed.hostname, port, timeout=12)
        try:
            connection.sock = socket.create_connection((addresses[0], port), timeout=12)
            if parsed.scheme == 'https':
                connection.sock = ssl.create_default_context().wrap_socket(connection.sock, server_hostname=parsed.hostname)
            connection.request('GET', parsed.path + ('?' + parsed.query if parsed.query else ''), headers={
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36',
                'Accept': '*/*', 'Accept-Encoding': 'identity', 'Referer': referer})
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                location = response.getheader('Location')
                if not location: raise ValueError('资源重定向缺少地址')
                url = urljoin(url, location); continue
            if response.status != 200: raise ValueError(f'资源暂不可读取（HTTP {response.status}）')
            total = 0
            with target.open('wb') as output:
                while True:
                    if stop.is_set(): raise MediaFailure('interrupted', '文章读取已停止，已取得的资料保留。')
                    if time.monotonic() - started > 90: raise ValueError('资源读取超时，可稍后重试')
                    chunk = response.read1(128 * 1024)
                    if not chunk: break
                    total += len(chunk)
                    if total > max_bytes: raise ValueError('资源超过本次大小限制，可手动补充素材')
                    output.write(chunk)
            if not total: raise ValueError('资源文件为空')
            return {'url': url, 'size': total, 'content_type': response.getheader('Content-Type', '')}
        finally:
            connection.close()
    raise ValueError('资源重定向次数过多')


def prepare_media(path: Path, config, stop):
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(path) as picture:
            if picture.width * picture.height > 40_000_000: raise ValueError('图片尺寸超过本次处理范围')
            format = picture.format
            animated = getattr(picture, 'n_frames', 1) > 1
            duration = 0
            if format == 'GIF' or animated:
                if getattr(picture, 'n_frames', 1) > 5000: raise ValueError('动图帧数超过本次处理范围')
                for index in range(getattr(picture, 'n_frames', 1)):
                    picture.seek(index)
                    duration += max(10, picture.info.get('duration', 100)) / 1000
                if duration > 300: raise ValueError('动图时长超过本次处理范围')
            picture.verify()
    except UnidentifiedImageError:
        with path.open('rb') as source: magic = source.read(16)
        suffix = '.mp4' if magic[4:8] == b'ftyp' else '.webm' if magic.startswith(b'\x1aE\xdf\xa3') else None
        if not suffix: raise ValueError('未取得可用图片或视频文件；播放器链接可手动补充视频')
        target = path.with_suffix(suffix)
        if suffix == '.webm':
            target = path.with_suffix('.mp4')
            run_command([config['ffmpeg'], '-nostdin', '-y', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-i', str(path),
                         '-map', '0:v:0', '-an', '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(target)],
                        cwd=path.parent, env=None, log=path.with_suffix('.log'), stop=stop, timeout=300, owned_tree=True)
        else: path.replace(target)
        return target
    if format == 'GIF' or animated:
        target = path.with_suffix('.mp4')
        run_command([config['ffmpeg'], '-nostdin', '-y', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-i', str(path),
                     '-an', '-vf', f'fps=30,pad=ceil(iw/2)*2:ceil(ih/2)*2,tpad=stop_mode=clone:stop_duration={duration}',
                     '-t', str(duration), '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(target)],
                    cwd=path.parent, env=None, log=path.with_suffix('.log'), stop=stop, timeout=120, owned_tree=True)
        return target
    suffix = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp'}.get(format)
    target = path.with_suffix(suffix or '.png')
    if suffix: path.replace(target)
    else:
        with Image.open(path) as picture: picture.convert('RGB').save(target, format='PNG')
    return target
