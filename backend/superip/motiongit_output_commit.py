"""Windows sharing-aware finalization, confined to this operation's new output."""
from pathlib import Path
import ast
import hashlib
import json
import os
import re
import time
import uuid

CONTEXT = 'superip-output-commit.json'
MAX_WAIT_SECONDS = 12

# This trusted host code is appended to the managed Python startup shim. Native
# templates and their cached dependency versions are not edited.
STARTUP = r'''
# superip-output-commit/1
def _superip_install_output_commit():
    import functools, json, os, time
    from pathlib import Path
    if os.name != "nt":
        return
    context = Path(os.environ.get("TEMP", os.environ.get("TMPDIR", ""))) / "superip-output-commit.json"
    try:
        if context.is_symlink() or not context.is_file() or context.stat().st_size > 65536:
            return
        cfg = json.loads(context.read_text(encoding="utf-8"))
        if cfg.get("schema") != 1 or cfg.get("enabled") is not True:
            return
        root, target, log = (Path(cfg[k]) for k in ("instance", "output", "log"))
        if not all(p.is_absolute() for p in (root, target, log)):
            return
        root = root.resolve()
        if target.resolve().parent != root or log.resolve().parent != root.parent:
            return
        operation = cfg.get("operation")
        if operation not in {"plan", "prepare", "preview"}:
            return
        forbidden = {"inputs", "input-assets"}
        if operation != "plan":
            forbidden.add("plan")
        if operation == "preview":
            forbidden.add("project")
        if target.name in forbidden or not log.name.startswith("native-output-commit-"):
            return
        existing = cfg["existing_directories"]
        if not isinstance(existing, list) or any(not isinstance(p, str) or Path(p).name != p for p in existing):
            return
        budget = cfg["max_wait_seconds"]
        if type(budget) not in (int, float) or not 0 < budget <= 12:
            return
    except (OSError, ValueError, KeyError, TypeError):
        return

    def scoped(src, dst, args, kwargs):
        if args or any(value is not None for value in kwargs.values()):
            return False
        try:
            source, destination = Path(src), Path(dst)
            if not source.is_absolute() or not destination.is_absolute() or destination.resolve() != target.resolve():
                return False
            relative = source.resolve().relative_to(root)
            if len(relative.parts) < 2 or relative.parts[0] in existing or relative.parts[0] in {"inputs", "input-assets", "plan"}:
                return False
            for path in [source, *source.parents]:
                if path == root:
                    break
                if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                    return False
            return source.is_dir() and not destination.exists() and not destination.is_symlink()
        except (OSError, ValueError, TypeError):
            return False

    def emit(status, attempts, began, error=None):
        try:
            row = {"schema": 1, "status": status, "output": target.name, "attempts": attempts,
                   "elapsed_ms": round((time.monotonic() - began) * 1000),
                   "winerror": getattr(error, "winerror", None)}
            with log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass  # Diagnostics cannot turn a successful OS commit into failure.

    def wrap(original):
        @functools.wraps(original)
        def move(src, dst, *args, **kwargs):
            if not scoped(src, dst, args, kwargs):
                return original(src, dst, *args, **kwargs)
            began = time.monotonic()
            attempts, delay = 0, .05
            while True:
                attempts += 1
                try:
                    result = original(src, dst, *args, **kwargs)
                except OSError as error:
                    remaining = budget - (time.monotonic() - began)
                    if getattr(error, "winerror", None) not in (5, 32, 33) or remaining <= 0 or attempts >= 32 or not scoped(src, dst, args, kwargs):
                        emit("failed", attempts, began, error)
                        raise
                    emit("retrying", attempts, began, error)
                    time.sleep(min(delay, remaining))
                    delay = min(1., delay * 2)
                else:
                    emit("committed", attempts, began)
                    return result
        move._superip_output_commit = True
        return move
    for name in ("rename", "replace"):
        original = getattr(os, name)
        if not getattr(original, "_superip_output_commit", False):
            setattr(os, name, wrap(original))
_superip_install_output_commit()
'''


def install_startup(python, *, base_source=None, legacy_source=None, checkpoint=lambda: None):
    """Upgrade only the exact host-owned legacy startup code, not user Python."""
    from .media_runner import MediaFailure
    python = Path(python).resolve()
    site = python / 'Lib/sitecustomize.py'
    if (site.is_symlink() or not site.parent.resolve().is_relative_to(python)
            or getattr(site.parent, 'is_junction', lambda: False)()):
        raise MediaFailure('motion_toolchain_changed', '运行组件启动配置需要重新核验，原任务已保留。')
    old = site.read_text(encoding='utf-8') if site.is_file() else ''
    base = old[:-len(STARTUP)] if old.endswith(STARTUP) else old
    if base_source is None:
        known = base == ''
    else:
        match = re.search(r'(?m)^os\.environ\.setdefault\("npm_config_cache",(.+)\)$', base)
        try:
            cache = Path(ast.literal_eval(match[1])) if match else None
            known = False
            if cache and cache.is_absolute() and cache.name == 'npm':
                current = base_source(cache.parent)
                known = base == current or (legacy_source is not None and base == legacy_source(cache.parent))
                if known:
                    base = current
        except (ValueError, SyntaxError, TypeError):
            known = False
    if not known:
        raise MediaFailure('motion_toolchain_changed', '运行组件启动配置发生变化，原任务已保留，请重新核验组件。')
    new = base + STARTUP
    if old != new:
        checkpoint()
        temporary = site.with_name(site.name + '.' + uuid.uuid4().hex + '.tmp')
        temporary.write_text(new, encoding='utf-8', newline='\n')
        try:
            for attempt in range(8):
                checkpoint()
                try:
                    temporary.replace(site)
                    break
                except OSError as exc:
                    if getattr(exc, 'winerror', None) not in (5, 32, 33) or attempt == 7:
                        raise MediaFailure('motion_toolchain_busy', '运行组件暂时无法更新，原任务已保留，请稍后继续。') from exc
                    time.sleep(.05 * (attempt + 1))
        finally:
            temporary.unlink(missing_ok=True)
    return hashlib.sha256(site.read_bytes()).hexdigest()


def configure(runtime, operation, args, instance, token):
    """Publish a capability for one absent, direct child output directory."""
    from .motiongit_helper import write
    context = runtime.helper.cwd / 'tmp' / CONTEXT
    value = {'schema': 1, 'enabled': False}
    if operation in {'plan', 'prepare', 'preview'} and instance is not None and '--out' in args:
        root = Path(instance).resolve()
        index = list(args).index('--out') + 1
        if index < len(args):
            output = Path(args[index])
            if not output.is_absolute():
                output = root / output
            forbidden={'inputs','input-assets'}
            if operation!='plan':forbidden.add('plan')
            if operation=='preview':forbidden.add('project')
            if (root.parent == runtime.work.resolve() and root.is_dir()
                    and not Path(instance).is_symlink() and output.resolve().parent == root
                    and output.name not in forbidden
                    and not output.exists() and not output.is_symlink()):
                directories = [p.name for p in root.iterdir() if p.is_dir()]
                if len(directories) <= 1024:
                    value = {'schema': 1, 'enabled': True, 'operation':operation, 'instance': str(root), 'output': str(output),
                             'log': str(runtime.work / ('native-output-commit-' + token + '.jsonl')),
                             'existing_directories': directories, 'max_wait_seconds': MAX_WAIT_SECONDS}
    if len(json.dumps(value).encode()) > 65536:
        value = {'schema': 1, 'enabled': False}
    write(context, value)
    return value


def receipt(scope, operation_log=None):
    """Bounded, path-free diagnostics; never an authority for step success."""
    if not scope.get('enabled'):
        return {}
    path=Path(scope['log'])
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size>65536:
            return {}
        rows=path.read_text(encoding='utf-8').splitlines()
        value=json.loads(rows[-1]) if rows else {}
        if (value.get('status') not in {'retrying','committed','failed'}
                or type(value.get('attempts')) is not int or not 1<=value['attempts']<=32
                or type(value.get('elapsed_ms')) is not int or value['elapsed_ms']<0
                or value.get('winerror') not in (None,5,32,33)):
            return {}
        result={key:value[key] for key in ('status','attempts','elapsed_ms','winerror')}
        if operation_log is not None:
            with Path(operation_log).open('a',encoding='utf-8') as stream:
                stream.write('\nHost output commit: '+json.dumps(result,ensure_ascii=False)+'\n')
        return result
    except (OSError,ValueError,KeyError,TypeError):
        return {}
