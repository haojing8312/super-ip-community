"""Versioned, signed data policies. No network or executable payloads in reads."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from functools import lru_cache, wraps
import hashlib
import inspect
import json
from pathlib import Path
import re
import threading
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .feature_updates import _atomic, _process_lock

PURPOSE = b'superip-ai-policy-v1\n'
PREVIEW_PURPOSE = b'superip-ai-policy-preview-v1\n'
ABI = 'ai-policy-v1'
MAX_BYTES = 4 * 1024 * 1024
_context = ContextVar('ai_policy_snapshot', default=None)
_slots = re.compile(r'\{\{(v[0-9]+)\}\}')


class PolicyText(str):
    """Carry an explicitly selected model alongside an assembled prompt."""
    def __new__(cls, value, model=''):
        obj = super().__new__(cls, value)
        obj.policy_model = model
        return obj

    def __add__(self, other):
        return PolicyText(super().__add__(other), self.policy_model or getattr(other, 'policy_model', ''))

    def __radd__(self, other):
        return PolicyText(other + str(self), self.policy_model)

    def replace(self, old, new, count=-1):
        return PolicyText(super().replace(old, new, count), self.policy_model)


class PolicyError(ValueError):
    pass


@lru_cache(maxsize=1)
def defaults():
    value = json.loads(Path(__file__).with_name('ai_policy_defaults.json').read_text(encoding='utf-8'))
    return {entry['id']: entry for entry in value['entries']}


@lru_cache(maxsize=1)
def model_policies():
    value = json.loads(Path(__file__).with_name('ai_policy_defaults.json').read_text(encoding='utf-8'))
    return frozenset(value['modelPolicies'])


@lru_cache(maxsize=1)
def readonly_policies():
    value = json.loads(Path(__file__).with_name('ai_policy_defaults.json').read_text(encoding='utf-8'))
    return frozenset(value.get('readonlyPolicies', {}))


def capabilities():
    return {key: capability_descriptor(entry) for key, entry in defaults().items() if key not in readonly_policies()}


def capability_descriptor(entry):
    slots_hash = hashlib.sha256('\n'.join(entry['slots']).encode('utf-8')).hexdigest()
    return entry['contract'] + '@' + slots_hash


def capability_identity(supported):
    return hashlib.sha256(''.join(key + '\t' + supported[key] + '\n' for key in sorted(supported)).encode('utf-8')).hexdigest()


def validate_entry(entry):
    if not isinstance(entry, dict) or set(entry) != {'id', 'name', 'kind', 'contract', 'content', 'model', 'parameters', 'slots', 'version'}:
        raise PolicyError('AI配置字段不完整或包含不支持的内容。')
    baseline = defaults().get(entry['id'])
    if baseline is None or any(entry[k] != baseline[k] for k in ('kind', 'contract', 'slots')):
        raise PolicyError('此AI配置需要兼容的客户端。')
    if type(entry['version']) is not int or entry['version'] < 0:
        raise PolicyError('AI配置版本无效。')
    if entry['version'] > 0 and entry['id'] in readonly_policies():
        raise PolicyError('历史任务会保留原有模板，不使用新配置。')
    if not isinstance(entry['name'], str) or not 1 <= len(entry['name']) <= 200:
        raise PolicyError('AI配置名称无效。')
    content = entry['content']
    if not isinstance(content, str) or not content.strip() or len(content.encode('utf-8')) > 524288 or '\x00' in content:
        raise PolicyError('AI配置内容无效。')
    if entry['kind'] == 'prompt' and sorted(_slots.findall(content)) != sorted(baseline['slots']):
        raise PolicyError('AI配置必须完整保留本场景的输入变量。')
    model = entry['model']
    if not isinstance(model, str) or model and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}', model):
        raise PolicyError('AI模型标识无效。')
    if model and entry['id'] not in model_policies():
        raise PolicyError('此项只管理文字规则，请在对应调用场景配置模型。')
    parameters = entry['parameters']
    if not isinstance(parameters, dict):
        raise PolicyError('AI配置参数无效。')
    if entry['id'] == 'material-analysis.analyze-frames.1':
        bounds = {'max_frames': (3, 24), 'frame_width': (384, 1536), 'sample_interval': (1, 60)}
        if set(parameters) - bounds.keys():
            raise PolicyError('素材采样参数不受支持。')
        for k, v in parameters.items():
            if type(v) is not int or not bounds[k][0] <= v <= bounds[k][1]:
                raise PolicyError('素材采样参数超出客户端允许范围。')
    elif entry['id'] == 'motiongit-harness.run.1':
        allowed = {'enabled', 'report_enabled', 'stall_seconds', 'max_turns', 'templates', 'exclude_templates'}
        if set(parameters) - allowed:
            raise PolicyError('剪辑执行参数不受支持。')
        for key, value in parameters.items():
            if key in {'enabled', 'report_enabled'}:
                valid = type(value) is bool
            elif key in ('stall_seconds', 'max_turns'):
                low, high = (60, 86400) if key == 'stall_seconds' else (1, 100000)
                valid = type(value) is int and low <= value <= high
            else:
                valid = (isinstance(value, list) and len(value) <= 500
                         and all(isinstance(item, str) and re.fullmatch(r'[A-Za-z0-9._-]{1,200}', item)
                                 for item in value) and len(set(value)) == len(value))
            if not valid:
                raise PolicyError('剪辑执行参数超出客户端允许范围。')
    elif parameters:
        raise PolicyError('此场景不支持执行参数覆盖。')
    return deepcopy(entry)


def baseline_snapshot():
    return {'abi': ABI, 'revision': 0, 'entries': deepcopy(defaults())}


def builtin_text(identifier):
    return defaults()[identifier]['content']


def policy_version(identifier):
    return ((_context.get() or {}).get('entries', {}).get(identifier) or {}).get('version', 0)


def capture(*prefixes):
    value = _context.get() or baseline_snapshot()
    value = {**value, 'entries': {key: entry for key, entry in value['entries'].items()
             if entry['kind'] != 'skill' or entry.get('version', 0) > 0}}
    if prefixes:
        value = {**value, 'entries': {key: entry for key, entry in value['entries'].items()
                 if any(key.startswith(prefix) or defaults().get(key, entry)['name'].startswith(prefix) for prefix in prefixes)}}
    return deepcopy(value)


def job_scope(position):
    def decorate(function):
        signature = inspect.signature(function)
        name = list(signature.parameters)[position]
        @wraps(function)
        def wrapped(*args, **kwargs):
            job = signature.bind(*args, **kwargs).arguments[name]
            with scope(job.get('_ai_policy_snapshot')):
                return function(*args, **kwargs)
        return wrapped
    return decorate


def async_job_scope(position):
    def decorate(function):
        signature = inspect.signature(function)
        name = list(signature.parameters)[position]
        @wraps(function)
        async def wrapped(*args, **kwargs):
            job = signature.bind(*args, **kwargs).arguments[name]
            with scope(job.get('_ai_policy_snapshot')):
                return await function(*args, **kwargs)
        return wrapped
    return decorate


def stored_scope(table):
    if table not in {'learning_runs', 'copy_review_runs'}:
        raise ValueError('Unsupported policy task table')
    def decorate(function):
        signature = inspect.signature(function)
        names = list(signature.parameters)
        @wraps(function)
        async def wrapped(*args, **kwargs):
            bound = signature.bind(*args, **kwargs).arguments
            manager, identifier, user = (bound[name] for name in names[:3])
            row = manager.app.state.store.one('SELECT value FROM ' + table + ' WHERE id=? AND user_id=?', (identifier, user))
            record = json.loads(row['value']) if row else {}
            with scope(record.get('_ai_policy_snapshot')):
                return await function(*args, **kwargs)
        return wrapped
    return decorate


def project_scope(function):
    @wraps(function)
    def wrapped(project, *args, **kwargs):
        with scope(getattr(project, 'manifest', {}).get('ai_policy_snapshot')):
            return function(project, *args, **kwargs)
    return wrapped


@contextmanager
def scope(snapshot):
    # Missing snapshots are historical tasks: use the original embedded behavior.
    token = _context.set(deepcopy(snapshot) if snapshot is not None else {'abi': ABI, 'revision': 0, 'entries': {}})
    try:
        yield
    finally:
        _context.reset(token)


def render_policy(identifier, fallback, values=None):
    entry = (_context.get() or {}).get('entries', {}).get(identifier)
    template = entry['content'] if entry else defaults()[identifier]['content'] if fallback is None else fallback
    values = values or {}
    # One-pass substitution: user text containing another token stays user text.
    text = _slots.sub(lambda match: str(values[match.group(1)]) if match.group(1) in values else match.group(0), template)
    return PolicyText(text, entry.get('model', '') if entry else '')


def model_for(identifier, fallback):
    return ((_context.get() or {}).get('entries', {}).get(identifier) or {}).get('model') or fallback


def parameters_for(identifier):
    return deepcopy(((_context.get() or {}).get('entries', {}).get(identifier) or {}).get('parameters', {}))


def skill_text(relative, fallback):
    identifier = 'skill.' + hashlib.sha256(relative.replace('\\', '/').encode()).hexdigest()[:20]
    entry = (_context.get() or {}).get('entries', {}).get(identifier)
    # A bundled component can have its own pinned Skill revision. Only an
    # explicitly published policy replaces it; version zero is an inventory.
    return entry['content'] if entry and entry.get('version', 0) > 0 else fallback


def skill_bundle_text(relative, fallback):
    result = skill_text(relative, fallback)
    prefix = relative.rsplit('/', 1)[0] + '/references/'
    for entry in (_context.get() or {}).get('entries', {}).values():
        source_name = defaults().get(entry['id'], {}).get('name', '')
        if entry['kind'] == 'skill' and entry.get('version', 0) > 0 and source_name.startswith(prefix):
            result += '\n\n<reference name=' + json.dumps(source_name[len(prefix):]) + '>\n' + entry['content'] + '\n</reference>'
    return result


def freeze_call(directory, task, prompt, payload, model):
    """A retry of one text call keeps its prompt/model even after catalog updates."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', task):
        raise PolicyError('文字任务标识无效。')
    root = Path(directory) / 'policy-calls'
    root.mkdir(parents=True, exist_ok=True)
    fingerprint = hashlib.sha256(payload.encode('utf-8')).hexdigest()
    # A workflow may legitimately make a second call with repair feedback.
    # Business task ownership/version checks remain in the calling service.
    identity = task[:32] + '-' + fingerprint
    path = root / (identity + '.json')
    with _process_lock(root / (identity + '.lock')):
        if path.exists():
            if path.is_symlink() or path.stat().st_size > MAX_BYTES:
                raise PolicyError('原文字任务配置不可读取。')
            saved = json.loads(path.read_bytes())
            if saved.get('input_sha256') != fingerprint:
                raise PolicyError('原文字任务输入已变化，请创建新任务。')
            return PolicyText(saved['prompt'], saved['model']), saved['model']
        _atomic(path, {'schema': 1, 'input_sha256': fingerprint, 'prompt': str(prompt), 'model': model})
        return prompt, model


class PolicyStore:
    def __init__(self, root, keys, clock=time.time, *, supported=None):
        self.supported = dict(capabilities() if supported is None else supported)
        self.profile = capability_identity(self.supported)
        self.base = Path(root) / 'ai-policies'
        self.root = self.base / 'profiles' / self.profile
        self.keys, self.clock = keys, clock
        self.lock = threading.RLock()
        self.error = None

    def verify(self, envelope, *, installed=False, preview=False):
        try:
            if not isinstance(envelope, dict) or set(envelope) != {'keyId', 'payload', 'signature'}:
                raise ValueError()
            raw = base64.b64decode(envelope['payload'], validate=True)
            if len(raw) > MAX_BYTES:
                raise ValueError()
            key = self.keys[envelope['keyId']]
            Ed25519PublicKey.from_public_bytes(key).verify(base64.b64decode(envelope['signature'], validate=True), (PREVIEW_PURPOSE if preview else PURPOSE) + raw)
            value = json.loads(raw)
            if set(value) != {'schema', 'abi', 'profile', 'revision', 'expires', 'entries'} or type(value['schema']) is not int or value['schema'] != 1 or value['abi'] != ABI:
                raise ValueError()
            if not preview and value['profile'] != self.profile:
                raise ValueError()
            if preview and value['profile'] != 'preview':
                raise ValueError()
            if type(value['revision']) is not int or value['revision'] < 1 or type(value['expires']) is not int or (not installed and value['expires'] <= self.clock()):
                raise ValueError()
            if not isinstance(value['entries'], list) or len(value['entries']) > 500:
                raise ValueError()
            entries = [validate_entry(e) for e in value['entries']]
            if any(self.supported.get(e['id']) != capability_descriptor(e) for e in entries):
                raise ValueError()
            if len({e['id'] for e in entries}) != len(entries):
                raise ValueError()
            return {**value, 'entries': entries}
        except Exception as exc:
            raise PolicyError('AI配置未通过签名、版本或兼容检查，继续使用已验证版本。') from exc

    def preview(self, envelope):
        release = self.verify(envelope, preview=True)
        value = self.snapshot()
        value['entries'].update({entry['id']: entry for entry in release['entries']})
        value['preview'] = True
        return value

    def _read(self, name):
        path = self.root / name
        try:
            if path.is_symlink() or path.stat().st_size > MAX_BYTES * 2:
                raise ValueError()
            return json.loads(path.read_bytes())
        except (ValueError, OSError) as exc:
            raise PolicyError('AI配置缓存不可用。') from exc

    def snapshot(self):
        result = baseline_snapshot()
        with self.lock:
            if not (self.root / 'state.json').exists():
                return result
            try:
                state = self._read('state.json')
                if not isinstance(state, dict) or type(state.get('active')) is not int or state['active'] < 1:
                    raise PolicyError('AI配置缓存版本无效。')
                for number in (state['active'], state.get('previous')):
                    if type(number) is not int or number < 1:
                        continue
                    try:
                        release = self.verify(self._read(f'receipts/{number}.json'), installed=True)
                        if release['revision'] != number:
                            raise PolicyError('AI配置缓存版本不一致。')
                        result['revision'] = number
                        result['entries'].update({e['id']: e for e in release['entries']})
                        return result
                    except (ValueError, OSError):
                        self.error = 'AI配置缓存损坏，已回退到可用版本。'
            except (ValueError, OSError, KeyError):
                self.error = 'AI配置缓存不可用，已使用内置版本。'
        return result

    def sync(self, envelope):
        release = self.verify(envelope)
        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock, _process_lock(self.base / 'update.lock'):
            state = self._read('state.json') if (self.root / 'state.json').exists() else {'active': 0}
            if not isinstance(state, dict) or type(state.get('active')) is not int:
                raise PolicyError('AI配置缓存版本无效。')
            current = state['active']
            water = current
            water_path = self.base / 'high-water.json'
            if water_path.exists():
                try:
                    value = json.loads(water_path.read_bytes())
                    if water_path.is_symlink() or type(value.get('revision')) is not int or value['revision'] < 1:
                        raise ValueError()
                    water = max(water, value['revision'])
                except (ValueError, OSError, AttributeError) as exc:
                    raise PolicyError('AI配置版本记录不可读取，未采用新配置。') from exc
            if type(current) is not int or release['revision'] < water:
                raise PolicyError('拒绝过期的AI配置目录。')
            entry_hash = hashlib.sha256(json.dumps(release['entries'], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if release['revision'] == current:
                expected = state.get('entries_sha256')
                if expected is None:
                    old = self.verify(self._read(f'receipts/{current}.json'), installed=True)
                    expected = hashlib.sha256(json.dumps(old['entries'], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if expected != entry_hash:
                    raise PolicyError('同一AI配置版本不能改变内容。')
                _atomic(self.root / f'receipts/{current}.json', envelope)
                self.error = None
                return release
            _atomic(self.root / f"receipts/{release['revision']}.json", envelope)
            _atomic(water_path, {'revision': max(water, release['revision'])})
            _atomic(self.root / 'state.json', {'active': release['revision'], 'previous': current, 'entries_sha256': entry_hash})
            self.error = None
        return release


class PolicySync:
    """Backend refresh shared by desktop, CLI and MCP; never submits AI work."""
    def __init__(self, app, service, *, interval=300):
        self.app, self.service, self.interval = app, service, interval
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.last_check = None

    def status(self):
        value = self.service.snapshot()
        return {'revision': value['revision'], 'count': len(value['entries']),
                'error': self.service.error, 'checking': self.lock.locked(), 'last_check': self.last_check}

    def refresh(self, user):
        if getattr(self.app.state.settings, "auth_protocol", None)=="community":
            return self.status()
        from .cloud_media import CloudMediaError
        if not self.lock.acquire(blocking=False):
            return self.status()
        try:
            if self.stop.is_set():
                raise PolicyError('配置同步已停止，当前版本保持可用。')
            stamp = self.app.state.local_agent_session_stamp()
            envelope = self.app.state.cloud_media._json_request(str(user), 'POST', '/api/v1/ai-policies/catalog',
                json={'abi': ABI, 'supported': self.service.supported})
            if self.stop.is_set() or stamp != self.app.state.local_agent_session_stamp():
                raise PolicyError('登录或运行状态已变化，本次配置同步未采用。')
            release = self.service.sync(envelope)
            self.last_check = time.time()
            return {'revision': release['revision'], 'count': len(release['entries'])}
        except (CloudMediaError, PolicyError) as exc:
            self.service.error = getattr(exc, 'message', None) or str(exc)
            raise
        finally:
            self.lock.release()

    def start(self, *, enabled=True):
        if self.thread and self.thread.is_alive():
            return
        self.stop.clear()
        if not enabled:
            return
        def run():
            while not self.stop.is_set():
                try:
                    session = self.app.state.store.get_session()
                    user = (session or {}).get('user', {}).get('id')
                    if user is not None:
                        self.refresh(user)
                except Exception:
                    # Auth and response failures are reported through the existing
                    # services; background checks never fabricate a new session.
                    if not self.service.error:
                        self.service.error = 'AI配置同步未完成，已保留当前版本。'
                self.stop.wait(self.interval)
        self.thread = threading.Thread(target=run, name='ai-policy-sync', daemon=True)
        self.thread.start()

    def close(self, timeout=30):
        deadline = time.monotonic() + timeout
        self.stop.set()
        if self.thread:
            self.thread.join(timeout)
        if self.thread and self.thread.is_alive():
            return False
        if not self.lock.acquire(timeout=max(0, deadline-time.monotonic())):
            return False
        self.lock.release()
        return True


def install(app, authenticated, error):
    from fastapi import APIRouter, Depends
    from .edit_template_library import library
    from .cloud_media import CloudMediaError
    service = PolicyStore(app.state.settings.data_dir, library(app.state.settings.data_dir).keys)
    app.state.ai_policies = service
    refresher = app.state.ai_policy_sync = PolicySync(app, service)
    router = APIRouter(prefix='/api/ai-policies')

    @router.get('/status')
    def status(auth=Depends(authenticated)):
        return refresher.status()

    @router.post('/sync')
    def sync(auth=Depends(authenticated)):
        try:
            return refresher.refresh(auth['user']['id'])
        except CloudMediaError as exc:
            service.error = exc.message
            raise error(exc.status, exc.code, exc.message) from None
        except PolicyError as exc:
            service.error = str(exc)
            raise error(409, 'ai_policy_invalid', str(exc)) from None

    @app.middleware('http')
    async def policy_context(request, call_next):
        snapshot = service.snapshot() if request.url.path.startswith('/api/') else None
        with scope(snapshot):
            return await call_next(request)

    app.include_router(router)
