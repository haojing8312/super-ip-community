"""Per-account routing settings; a task freezes routing independently of versions."""
from __future__ import annotations
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from urllib.parse import unquote, urlsplit, urlunsplit

DEFAULTS = {
    'python_primary': 'https://pypi.tuna.tsinghua.edu.cn/simple/',
    'python_backup': 'https://pypi.org/simple/',
    'npm_primary': 'https://registry.npmmirror.com/',
    'npm_backup': 'https://registry.npmjs.org/',
    'owned_cache_manifest': '',
    'owned_cache_sha256': '',
    'download_hosts': '',
}
KNOWN_HOSTS = {
    'pypi.tuna.tsinghua.edu.cn': {'pypi.tuna.tsinghua.edu.cn', 'mirrors.tuna.tsinghua.edu.cn'},
    'mirrors.tuna.tsinghua.edu.cn': {'pypi.tuna.tsinghua.edu.cn', 'mirrors.tuna.tsinghua.edu.cn'},
    'registry.npmmirror.com': {'registry.npmmirror.com', 'cdn.npmmirror.com'},
    'pypi.org': {'pypi.org', 'files.pythonhosted.org'},
    'registry.npmjs.org': {'registry.npmjs.org'},
}


def defaults():
    return deepcopy(DEFAULTS)


def address(value, *, root=False):
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError('依赖源地址格式不正确。')
    value = value.strip()
    try:parsed = urlsplit(value)
    except ValueError:raise ValueError('依赖源地址格式不正确。') from None
    try:
        valid = (parsed.scheme == 'https' and bool(parsed.hostname) and parsed.port in (None, 443)
                 and parsed.username is None and parsed.password is None and not parsed.query and not parsed.fragment
                 and not any(ord(c) < 33 for c in value) and '\\' not in value
                 and '..' not in PurePosixPath(unquote(parsed.path)).parts)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError('依赖源需使用 HTTPS 地址，不含账号、密码、查询参数或跳转片段。')
    return urlunsplit(('https', parsed.netloc.lower(), parsed.path.rstrip('/') + '/' if root else parsed.path, '', ''))


def validate(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError('依赖下载配置包含不支持的字段。')
    result = {**defaults(), **value}
    if any(not isinstance(item,str) for item in result.values()):
        raise ValueError('依赖下载配置必须为文本。')
    for key in ('python_primary', 'python_backup', 'npm_primary', 'npm_backup'):
        if key.endswith('backup') and result[key] == '':
            continue
        result[key] = address(result[key], root=True)
    for key in ('python_primary', 'python_backup'):
        if result[key] and not urlsplit(result[key]).path.endswith('/simple/'):
            raise ValueError('Python 源地址应以 /simple/ 结尾。')
    manifest, digest = result['owned_cache_manifest'], result['owned_cache_sha256']
    if bool(manifest) != bool(digest):
        raise ValueError('自有缓存清单地址和 SHA256 需要一起填写。')
    if manifest:
        result['owned_cache_manifest'] = address(manifest)
        if not isinstance(digest, str) or not re.fullmatch('[a-fA-F0-9]{64}', digest):
            raise ValueError('自有缓存清单的 SHA256 应为 64 位十六进制字符。')
        result['owned_cache_sha256'] = digest.lower()
    value=result['download_hosts']
    if not isinstance(value,str) or len(value)>1500:raise ValueError('额外下载域名格式不正确。')
    domains=list(dict.fromkeys(p.strip().lower() for p in value.split(',') if p.strip()))
    if len(domains)>8 or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?',host) or '..' in host for host in domains):
        raise ValueError('请填写最多8个下载域名，用英文逗号分隔，不包含路径。')
    result['download_hosts']=','.join(domains)
    return result


def freeze(work, config):
    from .motiongit_session import save
    path = Path(work) / 'dependency-sources.json'
    if path.exists():
        if path.is_symlink() or path.stat().st_size > 16384:
            raise ValueError('原任务的依赖源记录无效。')
        record = json.loads(path.read_text(encoding='utf-8'))
        if record.get('schema')!=1:raise ValueError('原依赖源记录版本不受支持。')
        policy = validate(record['policy'])
        if record.get('sha256') != identity(policy):
            raise ValueError('原任务的依赖源记录校验未通过。')
        return policy
    # Pre-feature saved tasks did not authorize a new routing policy.
    legacy = {**defaults(), 'python_primary':'https://pypi.org/simple/', 'python_backup':'',
              'npm_primary':'https://registry.npmjs.org/', 'npm_backup':''}
    policy = validate(config.get('dependency_sources') if 'dependency_sources' in config else legacy)
    save(path, {'schema': 1, 'policy': policy, 'sha256': identity(policy)})
    return policy


def identity(policy):
    return hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def hosts(url, policy=None):
    hostname = urlsplit(url).hostname
    return frozenset(KNOWN_HOSTS.get(hostname, {hostname})) | frozenset(filter(None,(policy or {}).get('download_hosts','').split(',')))


def ordered(policy, ecosystem):
    official = 'https://pypi.org/simple/' if ecosystem == 'python' else 'https://registry.npmjs.org/'
    return list(dict.fromkeys(url for url in (policy[ecosystem + '_primary'], policy[ecosystem + '_backup'], official) if url))
