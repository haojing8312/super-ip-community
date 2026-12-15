"""Immutable text-policy overlays for the existing explicit Skill installation flow."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import uuid

from .ai_policies import capture, defaults, PolicyError
from .feature_updates import _process_lock


def managed_bundle(source, data):
    source, data = Path(source), Path(data)
    changes = {}
    prefix = 'integrations/workbuddy/'
    for key, entry in capture('integrations/workbuddy/')['entries'].items():
        if not entry.get('version') or entry['kind'] != 'skill':
            continue
        # Display names are editable. File identities come only from the host.
        original = defaults()[key]['name']
        if not original.startswith(prefix):
            continue
        relative = original[len(prefix):]
        if (source / relative).is_file():
            from .connector_skill_routes import routed
            changes[relative] = routed(relative, entry['content']).encode('utf-8')
    if not changes or not (source/'skill-manifest.json').is_file():
        return source
    files = {}
    for folder, directories, names in os.walk(source/'skills', followlinks=False):
        for name in [*directories, *names]:
            item = Path(folder)/name
            if item.is_symlink() or getattr(item, 'is_junction', lambda:False)():
                raise PolicyError('配套Skill源目录含链接，无法创建受管理版本。')
        for name in names:
            item = Path(folder)/name
            relative = item.relative_to(source).as_posix()
            files[relative] = changes.get(relative, item.read_bytes())
            if len(files) > 5000:
                raise PolicyError('配套Skill文件数量超过受管理范围。')
    for name in ('skill-manifest.json', 'legacy-fingerprints.json'):
        if (source/name).is_file():
            files[name] = (source/name).read_bytes()
    if sum(map(len, files.values())) > 64 * 1024 * 1024:
        raise PolicyError('配套Skill大小超过受管理范围。')
    proof = {name: hashlib.sha256(raw).hexdigest() for name, raw in sorted(files.items())}
    identity = hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()
    root = data/'managed-bundles'
    root.mkdir(parents=True, exist_ok=True)
    target = root/identity
    with _process_lock(root/'update.lock'):
        if target.exists():
            actual = set()
            for folder, directories, names in os.walk(target, followlinks=False):
                for name in [*directories, *names]:
                    item = Path(folder)/name
                    if item.is_symlink() or getattr(item, 'is_junction', lambda:False)():
                        raise PolicyError('受管理Skill缓存包含链接，原安装保持不变。')
                actual.update((Path(folder)/name).relative_to(target).as_posix() for name in names)
            if actual != set(proof) | {'policy-proof.json'}:
                raise PolicyError('受管理Skill缓存文件清单不一致，原安装保持不变。')
            for name, digest in proof.items():
                path = target/name
                if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    raise PolicyError('受管理Skill缓存未通过校验，原安装保持不变。')
            return target
        stage = root/('staging-'+uuid.uuid4().hex)
        stage.mkdir()
        for name, raw in files.items():
            path = stage/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        (stage/'policy-proof.json').write_text(json.dumps(proof, sort_keys=True), encoding='utf-8')
        stage.rename(target)
    return target
