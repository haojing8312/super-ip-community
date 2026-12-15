"""Disposable local code cache; installed sources, DLLs and weights remain unchanged."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
from uuid import uuid4
from .media_runner import MediaFailure

_lock = threading.RLock()
_prepared = set()
PACKAGES = ("torch", "numpy", "sympy", "mpmath", "networkx", "filelock", "typing_extensions.py", "torchgen", "functorch", "transformers", "tokenizers", "accelerate", "huggingface_hub", "safetensors", "einops", "omegaconf", "yaml", "tqdm", "sentencepiece", "librosa", "scipy", "soundfile.py", "numba", "llvmlite", "pandas", "jieba", "pypinyin", "cn2an", "timm", "torchaudio", "torchvision")


def _replace_ready(source, destination, stop):
    # Windows can deny a tree rename while a child file is temporarily open.
    # Preserve atomic promotion, cancellation and persistent permission failures.
    for attempt in range(6):
        if stop.is_set():
            raise MediaFailure("cancelled", "准备已停止，原有资料仍保留")
        try:
            return source.replace(destination)
        except PermissionError as error:
            if os.name != "nt" or getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 5:
                raise
            if stop.wait(0.1 * 2 ** attempt):
                raise MediaFailure("cancelled", "准备已停止，原有资料仍保留") from error


def cache_ready(root, key, dependencies):
    try:
        marker = json.loads((root / "prepared.json").read_text(encoding="utf-8"))
        if marker.get("source_identity") != key or not marker.get("prepared"):
            return False
        for package in dependencies:
            source = package / "__init__.py" if package.is_dir() else package
            if source.is_file():
                copied = root / "site" / package.name / "__init__.py" if package.is_dir() else root / "site" / package.name
                if not copied.is_file() or copied.stat().st_size != source.stat().st_size:
                    return False
        for file in marker.get("native_files", []):
            if not (root / "site" / file).is_file():
                return False
        return True
    except (OSError, ValueError, TypeError):
        return False


def prepare_python_cache(python, environment, directory, stop, progress):
    if os.name != "nt":
        return environment
    executable = Path(python).resolve()
    site = executable.parent.parent / "Lib" / "site-packages"
    if not (site / "torch" / "__init__.py").is_file():
        return environment
    dependencies = [site / name for name in PACKAGES if (site / name).exists()]
    identity = [str(executable), executable.stat().st_mtime_ns]
    for package in dependencies:
        for path in dict.fromkeys((package / "__init__.py" if package.is_dir() else package, package / "version.py" if package.is_dir() else package)):
            if path.is_file():
                stat = path.stat()
                identity.append((str(path), stat.st_size, stat.st_mtime_ns))
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
    override = os.environ.get("SUPERIP_PYTHON_CACHE_DIR")
    base = (Path(override) if override else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SuperIPWorkbench" / "cache" / "python-code").expanduser().resolve()
    if base == site or base.is_relative_to(site):
        raise MediaFailure("invalid_cache_path", "运行缓存目录不能放在模型依赖目录中")
    root = base / key
    pointer = base / (key + ".json")
    try:
        selected = base / json.loads(pointer.read_text(encoding="utf-8"))["directory"]
        if selected.resolve().parent == base and selected.name.startswith(key + "-"):
            root = selected
    except (OSError, ValueError, KeyError, TypeError):
        pass
    cache_key = (key, str(base))
    with _lock:
        if not cache_ready(root, key, dependencies):
            from _winapi import CreateJunction
            base.mkdir(parents=True, exist_ok=True)
            stage = base / (".preparing-" + key + "-" + uuid4().hex)
            # A damaged disposable cache is never recursively removed: it may
            # contain junctions to the original native libraries.
            if root.exists():
                root = base / (key + "-" + uuid4().hex)
            if stage.resolve().parent != base or root.resolve().parent != base:
                raise MediaFailure("invalid_cache_path", "运行缓存位置不可用，请检查目录设置")
            stage_site = stage / "site"
            stage_site.mkdir(parents=True)
            progress("正在准备本机语音运行文件", 8)
            def copy_file(source, target):
                if stop.is_set():
                    raise MediaFailure("cancelled", "准备已停止，原有资料仍保留")
                return shutil.copy2(source, target)
            def ignore(folder, names):
                excluded = {name for name in names if name in {"__pycache__", ".env", "direct_url.json"} or Path(name).suffix.lower() in {".sqlite", ".sqlite3", ".db", ".safetensors", ".pth", ".pt", ".onnx"}}
                if Path(folder).resolve() == (site / "torch").resolve():
                    excluded.update({"lib", "include", "share"})
                return excluded.intersection(names)
            for package in dependencies:
                if stop.is_set():
                    raise MediaFailure("cancelled", "准备已停止，原有资料仍保留")
                target = stage_site / package.name
                if package.is_dir():
                    shutil.copytree(package, target, copy_function=copy_file, ignore=ignore)
                else:
                    copy_file(package, target)
            for part in ("lib", "include", "share"):
                source = site / "torch" / part
                if source.is_dir():
                    CreateJunction(str(source), str(stage_site / "torch" / part))
            names = {p.name for p in dependencies}
            metadata_names = {p.stem.replace("_", "-") for p in dependencies}
            for source in site.iterdir():
                if source.is_dir() and source.name.endswith(".libs") and source.name.split(".")[0] in names:
                    CreateJunction(str(source.resolve()), str(stage_site / source.name))
                if source.is_dir() and source.name.endswith(".dist-info") and source.name.split("-")[0].replace("_", "-") in metadata_names:
                    shutil.copytree(source, stage_site / source.name, copy_function=copy_file, ignore=ignore)
            native_files = [str(file.relative_to(stage_site)) for file in (stage_site / "torch").glob("_C*.pyd")]
            native_files += [str(file.relative_to(stage_site)) for file in (stage_site / "torch" / "lib").glob("*.dll")]
            (stage / "prepared.json").write_text(json.dumps({"prepared": True, "interpreter": str(executable), "source_identity": key, "native_files": native_files}), encoding="utf-8")
            _replace_ready(stage, root, stop)
            pointer_stage = base / (key + "." + uuid4().hex + ".tmp")
            pointer_stage.write_text(json.dumps({"directory": root.name}), encoding="utf-8")
            _replace_ready(pointer_stage, pointer, stop)
            _prepared.add(cache_key)
        else:
            _prepared.add(cache_key)
    return {**environment, "PYTHONPATH": str(root / "site") + os.pathsep + environment.get("PYTHONPATH", "")}
