"""Pinned ADu native HTML/Canvas workflow; no Remotion scene translation."""
from __future__ import annotations
from .ai_policies import render_policy
from .task_concurrency import task_key

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import zlib
import struct

from .media_runner import MediaFailure, child_options, probe_media
from .read_verification import file_digest, once_per_read
from .long_edit_engine import segment_context, check_reference, direction as long_direction, stems as long_stems

METHODS = {
    "adu-paper-balance": ("02-A", "纸面天平", {"portrait": "paper-balance@1.1.1-candidate", "landscape": "paper-balance@1.0.0"}),
    "adu-dark-showcase": ("03-A", "多屏展陈", {"portrait": "anim4-showcase-macro@1.3.2-candidate", "landscape": "anim4-showcase-macro@1.3.1-candidate"}),
    "adu-vivid-sticker": ("05-A", "角色与物件接力", {"portrait": "vivid-sticker-performance@0.2.1-candidate", "landscape": "vivid-sticker-performance@0.2.0-candidate"}),
    "adu-vibrant-color": ("06-A", "原生竖屏", {"portrait": "vibrant-color-performance@0.1.1-candidate"}),
}

PYTHON_DEPENDENCY_PROBE = """import numpy,PIL,cv2,scipy,fontTools
from pathlib import Path
import sys
if not hasattr(cv2, 'CascadeClassifier') or not hasattr(cv2, 'data') or not hasattr(cv2.data, 'haarcascades'):
    sys.exit(3)
classifier = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / 'haarcascade_frontalface_default.xml'))
if classifier.empty(): sys.exit(3)
"""


def bundle_root():
    return ((Path(sys._MEIPASS) / "adu-motion-video") if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[2] / "integrations/adu-motion-video")


def _json(path): return json.loads(Path(path).read_text(encoding="utf-8-sig"))
def _sha(path):
    return file_digest(path)
def _write(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


@once_per_read
def _bundle():
    root = bundle_root().resolve()
    lock = _json(root / "bundle-lock.json")
    original = {key: value for key, value in lock.items() if key != "bundle_sha256"}
    digest = hashlib.sha256(json.dumps(original, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if lock.get("schema") != 1 or digest != lock.get("bundle_sha256"):
        raise MediaFailure("adu_component_changed", "剪辑组件校验失败，请重新准备组件")
    for relative, expected in lock["files"].items():
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or not target.is_file() or _sha(target) != expected:
            raise MediaFailure("adu_component_changed", "剪辑组件已变化，请重新准备组件")
    return root, lock


def get_adu_method(identifier, revision=None):
    if identifier not in METHODS:
        raise MediaFailure("invalid_edit_effect", "请选择可用的剪辑效果")
    root, lock = _bundle()
    version = lock["bundle_sha256"][:12]
    if revision is not None and revision != version:
        raise MediaFailure("edit_effect_revision_unavailable", "所选效果版本暂不可用，请保留原结果并重新选择")
    style, name, packs = METHODS[identifier]
    return {"id": identifier, "revision": version, "engine": "adu", "name": name,
            "native_style_id": style, "native_pack_ref": packs["portrait"], "native_pack_refs": deepcopy(packs),
            "native_bundle_digest": lock["bundle_sha256"], "files": deepcopy(lock["files"]),
            "provenance": {"upstream": lock["upstream"], "commit": lock["commit"],
                "skill_version": lock["skill_version"], "license": "MIT; bundled font notices retained",
                "pipeline": "macro-plan -> macro-build -> audio -> mix -> render -> check",
                "adaptation": "Native complete-scene compiler; upstream source bytes preserved"}}


def _runtime(config):
    configured = config.get("adu_runtime_root") or os.environ.get("SUPERIP_ADU_RUNTIME_ROOT")
    if configured:
        root = Path(configured).expanduser().resolve()
    else:
        from .config import Settings
        root = Settings.from_env().data_dir / "components/adu-motion-video"
        development = Path(__file__).resolve().parents[2] / ".local/adu-native-runtime"
        if getattr(sys, "frozen", False):
            from .runtime_paths import component_root
            bundled = component_root("native-edit", Settings.from_env().data_dir)
            if bundled.is_dir(): root = bundled
        elif development.is_dir(): root = development
    portable = root / "python" / ("python.exe" if os.name == "nt" else "bin/python3")
    python = portable if portable.is_file() else root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    env = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
        env.pop(key, None)
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", NODE_PATH=str(root / "node_modules"),
               SUPERIP_ADU_TIMING_HELPER=str(root / "helpers/adu_timing_candidates.pyc"))
    env["PATH"] = str(root / "bin") + os.pathsep + env.get("PATH", "")
    if config.get("adu_chrome"): env["CHROME"] = str(config["adu_chrome"])
    return root, python, env


def ensure_native_node_modules(native_root, config):
    """Materialize only pinned packages beside native ESM scripts, including resumes.

    Node ESM deliberately ignores NODE_PATH. Regular task-local copies avoid
    process-global installs and links into a mutable shared package directory.
    """
    native_root = Path(native_root).resolve()
    if not (native_root / "scripts/pipeline.py").is_file():
        raise MediaFailure("adu_component_changed", "剪辑运行目录不完整，请重新准备剪辑")
    lock = _json(native_root / "bundle-lock.json")
    package_file = native_root / "package-lock.json"
    if _sha(package_file) != lock.get("files", {}).get("package-lock.json"):
        raise MediaFailure("adu_component_changed", "剪辑依赖版本记录已变化，请重新准备剪辑")
    package_lock = _json(package_file)
    runtime, _, _ = _runtime(config)
    module_root = native_root / "node_modules"
    if module_root.is_symlink() or module_root.exists() and module_root.resolve() != module_root:
        raise MediaFailure("adu_dependency_invalid", "剪辑运行依赖位置无效，请重新准备剪辑")
    inventory = {}
    for name in ("acorn", "playwright-core"):
        pinned = package_lock.get("packages", {}).get("node_modules/" + name)
        source = runtime / "node_modules" / name
        if not pinned or not (source / "package.json").is_file():
            raise MediaFailure("adu_dependency_missing", "剪辑浏览器依赖未准备好，请重新准备组件")
        metadata = _json(source / "package.json")
        if metadata.get("name") != name or metadata.get("version") != pinned.get("version"):
            raise MediaFailure("adu_dependency_changed", "剪辑浏览器依赖版本不一致，请重新准备组件")
        destination = module_root / name
        if destination.is_symlink() or destination.exists() and not destination.resolve().is_relative_to(module_root):
            raise MediaFailure("adu_dependency_invalid", "剪辑运行依赖位置无效，请重新准备剪辑")
        for item in source.rglob("*"):
            if item.is_symlink() or not item.resolve().is_relative_to(source.resolve()):
                raise MediaFailure("adu_dependency_invalid", "剪辑组件含外部文件链接，请重新准备组件")
            if not item.is_file(): continue
            relative = item.relative_to(source)
            target = destination / relative
            if target.is_symlink() or not target.resolve().is_relative_to(module_root):
                raise MediaFailure("adu_dependency_invalid", "剪辑运行依赖位置无效，请重新准备剪辑")
            expected = _sha(item)
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.is_file() or _sha(target) != expected:
                shutil.copyfile(item, target)
            if _sha(target) != expected:
                raise MediaFailure("adu_dependency_changed", "剪辑浏览器依赖复制不完整，请重试")
            inventory[(Path(name) / relative).as_posix()] = expected
    _write(module_root / ".adu-native-dependencies.json", {
        "package_lock_sha256": _sha(package_file), "files": inventory,
        "scope": "Task-local regular-file copies for both native CommonJS and ESM imports"})
    return module_root


def adu_readiness(config):
    """Project current files for the picker; execution still runs the full probe."""
    missing = []
    try:
        root, _ = _bundle()
        runtime, python, env = _runtime(config)
        if not python.is_file():
            missing.append("剪辑 Python 环境")
        else:
            sites = (python.parent / 'Lib/site-packages', python.parent.parent / 'Lib/site-packages',
                     *python.parent.parent.glob('lib/python*/site-packages'))
            if any(not any((site / package).is_dir() for site in sites)
                   for package in ('numpy', 'PIL', 'cv2', 'scipy', 'fontTools')):
                missing.append("剪辑 Python 依赖")
        if not shutil.which('node', path=env['PATH']):
            missing.append('Node.js')
        pinned = _json(root / 'package-lock.json').get('packages', {})
        for name in ('acorn', 'playwright-core'):
            package = runtime / 'node_modules' / name / 'package.json'
            if (not package.is_file() or _json(package).get('version') !=
                    pinned.get('node_modules/' + name, {}).get('version')):
                missing.append('剪辑浏览器依赖版本')
                break
        browsers = [config.get('adu_chrome'), config.get('render_browser'), env.get('CHROME'),
                    shutil.which('chrome'), shutil.which('msedge')]
        for base in (env.get('PROGRAMFILES'), env.get('PROGRAMFILES(X86)'), env.get('LOCALAPPDATA')):
            if base:
                browsers.extend(str(Path(base) / suffix) for suffix in
                                ('Google/Chrome/Application/chrome.exe', 'Microsoft/Edge/Application/msedge.exe'))
        if not any(Path(path).is_file() for path in browsers if path):
            missing.append('Chrome 或 Edge')
        if any(not shutil.which(tool, path=env['PATH']) for tool in ('ffmpeg', 'ffprobe')):
            missing.append('FFmpeg 9')
        for record in _json(root / 'assets/fonts/sources.json')['files']:
            file = runtime / 'assets/fonts' / record['file']
            if not file.is_file() or _sha(file) != record['sha256']:
                missing.append('剪辑字体组件')
                break
    except (OSError, ValueError, KeyError, MediaFailure):
        missing.append('剪辑组件')
    return {'available': not missing, 'engine': 'adu', 'max_seconds': 180,
            'execution_verified': False, 'missing': list(dict.fromkeys(missing)),
            'message': '请到环境中心完成剪辑组件准备后重试' if missing else '剪辑工具已找到'}


def adu_capability(config):
    """Read-only checks. Never download, mutate an installation, or run a model."""
    missing = []
    try:
        root, lock = _bundle()
        runtime, python, env = _runtime(config)
        if not python.is_file(): missing.append("剪辑 Python 环境")
        else:
            result = subprocess.run([str(python), "-c", PYTHON_DEPENDENCY_PROBE],
                                    env=env, capture_output=True, timeout=20, **child_options())
            if result.returncode: missing.append("人物取景组件" if result.returncode == 3 else "剪辑 Python 依赖")
        node = shutil.which("node", path=env["PATH"])
        if not node: missing.append("Node.js")
        else:
            pinned = _json(root / "package-lock.json").get("packages", {})
            for name in ("acorn", "playwright-core"):
                installed = runtime / "node_modules" / name / "package.json"
                if not installed.is_file() or _json(installed).get("version") != pinned.get("node_modules/" + name, {}).get("version"):
                    missing.append("剪辑浏览器依赖版本")
                    break
            result = subprocess.run([node, "-e", "require('acorn');require('playwright-core');if(+process.versions.node.split('.')[0]<18)process.exit(2)"],
                                    env=env, capture_output=True, timeout=15, **child_options())
            if result.returncode: missing.append("剪辑浏览器依赖")
            browser = subprocess.run([node, "--input-type=module", "-e", "import {chrome} from './scripts/chrome.mjs';console.log(chrome())"],
                                     cwd=root, env=env, capture_output=True, timeout=15, **child_options())
            if browser.returncode: missing.append("Chrome 或 Edge")
        ffmpeg, ffprobe = shutil.which("ffmpeg", path=env["PATH"]), shutil.which("ffprobe", path=env["PATH"])
        if not ffmpeg or not ffprobe: missing.append("FFmpeg 9")
        else:
            version = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True, timeout=15, **child_options()).stdout
            help_result = subprocess.run([ffmpeg, "-hide_banner", "-h", "filter=scale"], capture_output=True, text=True, timeout=15, **child_options())
            major = re.search(r"ffmpeg version (\d+)", version)
            if not major or int(major[1]) < 9 or any(word not in help_result.stdout + help_result.stderr
                    for word in ("in_transfer", "out_primaries", "perceptual tone mapping")):
                missing.append("FFmpeg 9 色彩转换组件")
        for record in _json(root / "assets/fonts/sources.json")["files"]:
            file = runtime / "assets/fonts" / record["file"]
            if not file.is_file() or _sha(file) != record["sha256"]:
                missing.append("剪辑字体组件"); break
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired, MediaFailure):
        missing.append("剪辑组件")
    return {"available": not missing, "engine": "adu", "max_seconds": 180,
            "missing": list(dict.fromkeys(missing)),
            "message": "请到环境中心完成剪辑组件准备后重试" if missing else "剪辑组件已准备好"}


def _materialize(directory, config):
    from .edit_task_support import safe_path
    source, lock = _bundle()
    runtime, python, env = _runtime(config)
    target = directory / "native-runtime"
    if not safe_path(directory,target):raise MediaFailure('adu_component_changed','剪辑组件目录包含外部链接。')
    target.mkdir(exist_ok=True)
    for relative in lock["files"]:
        output = target / relative
        if not safe_path(target,output):raise MediaFailure('adu_component_changed','剪辑组件目录包含外部链接。')
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            if output.is_symlink() or _sha(output)!=lock['files'][relative]:
                raise MediaFailure('adu_component_changed','已准备的剪辑组件发生变化，原任务已保留。')
        else:shutil.copyfile(source / relative, output)
    for record in _json(source / "assets/fonts/sources.json")["files"]:
        original = runtime / "assets/fonts" / record["file"]
        if not original.is_file() or _sha(original) != record["sha256"]:
            raise MediaFailure("adu_font_changed", "剪辑字体组件校验失败，请重新准备组件")
        destination=target/'assets/fonts'/record['file']
        if not safe_path(target,destination):raise MediaFailure('adu_font_changed','字体目录包含外部链接。')
        if destination.exists():
            if destination.is_symlink() or _sha(destination)!=record['sha256']:
                raise MediaFailure('adu_font_changed','已准备的字体组件发生变化，原任务已保留。')
        else:shutil.copyfile(original,destination)
    marker=target/'bundle-lock.json'
    if marker.exists():
        if marker.is_symlink() or _json(marker)!=lock:raise MediaFailure('adu_component_changed','原任务组件版本无法核验。')
    else:_write(marker,lock)
    ensure_native_node_modules(target, config)
    return target, python, env


def _command(command, directory, env, stop, log, timeout=1800):
    from .production_metadata import _WindowsProcessJob, _reap
    process = owned = None
    started = time.monotonic()
    with Path(log).open("wb") as stream:
        try:
            process = subprocess.Popen([str(arg) for arg in command], cwd=directory, env=env,
                stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT, **child_options())
            if os.name == "nt": owned = _WindowsProcessJob(process)
            while process.poll() is None:
                if stop.wait(.2): raise MediaFailure("cancelled", "剪辑已停止，已有视频与工程已保留")
                if time.monotonic() - started > timeout:
                    raise MediaFailure("adu_timeout", "本次剪辑超时，已有工程已保留，请重试")
            return process.returncode
        finally:
            if process is not None: _reap(process, owned)
            try:
                _write(Path(log).with_suffix('.timing.json'), {
                    'elapsed_seconds': round(time.monotonic() - started, 3),
                    'completed': process is not None and process.returncode == 0})
            except OSError:
                pass  # Optional measurements cannot discard a completed step.


def _structured_result(output):
    from .ai_edit_publishing import _model_json
    found, raw_result = None, None
    for line in output.decode("utf-8", errors="replace").splitlines():
        try: event = json.loads(line)
        except ValueError: continue
        if not isinstance(event, dict): continue
        if event.get("type") == "result" and isinstance(event.get("result"), str): raw_result = event["result"].strip()
        value = event.get("structured_output")
        if isinstance(value, str):
            try: value = json.loads(value)
            except ValueError: value = None
        if isinstance(value, dict): found = value
    if found is not None: return found
    # Some CodeBuddy/DeepSeek combinations return the formatter's DSML instead
    # of executing it. Decode the one whitelisted data envelope, never a tool.
    if raw_result and raw_result.startswith("<｜｜DSML｜｜ calls>"):
        envelope = re.fullmatch(r'<｜｜DSML｜｜ calls>\s*<｜｜DSML｜｜ invoke name="StructuredOutput">\s*(.*?)\s*</｜｜DSML｜｜ invoke>\s*</｜｜DSML｜｜ calls>', raw_result, re.S)
        if not envelope: raise ValueError("Unsupported structured-output envelope")
        body, result, cursor = envelope[1], {}, 0
        for match in re.finditer(r'<｜｜DSML｜｜ parameter name="([a-z_]+)" string="(true|false)">(.*?)</｜｜DSML｜｜ parameter>', body, re.S):
            if body[cursor:match.start()].strip() or match[1] in result or match[1] not in {"status", "reason", "path_id", "scenes"}:
                raise ValueError("Invalid structured-output parameter")
            result[match[1]] = match[3] if match[2] == "true" else json.loads(match[3])
            cursor = match.end()
        if body[cursor:].strip() or set(result) != {"status", "reason", "path_id", "scenes"}:
            raise ValueError("Incomplete structured-output parameters")
        return result
    return _model_json(output)


def _plan_with_model(app, user, job, directory, stop, prompt, attempt, update, *, schema=None):
    from .local_agent import cli_command
    from .production_metadata import _WindowsProcessJob, _reap
    from .editing_agent_slot import reserve_editing_agent
    from .local_model_policy import child_policy
    from .execution_timing import ModelTiming, redact_thinking_file
    # Time paths and native constraints are computed before this call. The model
    # only selects a supported path and fills its labels; it does not engineer
    # animations or decide timing, so this bounded choice uses the fast policy.
    policy = child_policy('fast')
    timing = None
    from .diagnostics.agent_evidence import AgentEvidence
    evidence = AgentEvidence(directory, attempt=attempt, owner=user)
    completed = False
    config = app.state.local_agent_config(user)
    from .ai_policies import model_for
    from types import SimpleNamespace
    config = SimpleNamespace(provider=config.provider, executable=config.executable, model=getattr(prompt, "policy_model", "") or model_for("adu-edit-runtime.instruction.1", config.model))
    if config.provider != "codebuddy": raise MediaFailure("adu_agent_unavailable", "请在本地 AI 设置中选择并测试 WorkBuddy")
    process = owned = None
    reserved = False
    attempt_started, started, reservation_elapsed = time.time(), None, 0.0
    try:
        reserve_editing_agent(app, user, job, stop, lambda stage, message, percent: update(message, percent))
        reservation_elapsed = time.time() - attempt_started
        reserved = True
        command = cli_command(config.provider, config.executable) + ["-p", "--verbose", "--output-format", "stream-json",
            "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--tools", "", "--no-session-persistence",
            "--setting-sources", "", "--settings", json.dumps(policy['settings']), "--effort", "low", "--max-turns", "2",
            "--include-partial-messages",
            "--system-prompt", render_policy('adu-edit-runtime.instruction.1', None)]
        schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":")) if schema is not None else None
        # CLI StructuredOutput internally retries DSML on this configured model,
        # outside --max-turns. JSON text plus our fixed-path validator avoids that
        # hidden loop while retaining the exact schema and no-tool boundary.
        schema_tool = schema is not None and "deepseek" not in str(config.model or "").lower()
        if schema_tool: command += ["--json-schema", schema_text]
        elif schema_text: prompt += render_policy('adu-edit-runtime.-plan-with-model.1', None, {'v0': schema_text})
        _write(directory / f"planner-{attempt}.protocol.json", {"schema_mode": "cli-structured-output" if schema_tool else "json-text-and-server-validation",
            "max_turns": 2, "effort": "low", "model": config.model, "schema": schema})
        if config.model: command += ["--model", config.model]
        prompt_path = directory / f"planner-{attempt}.prompt.txt"
        prompt_path.write_text(prompt, encoding="utf-8")
        output_path = directory / f"planner-{attempt}.jsonl"
        with (directory / f"planner-{attempt}.stderr.log").open("wb") as errors, output_path.open("wb") as output_stream, prompt_path.open("rb") as input_stream:
            started = time.time()
            timing = ModelTiming()
            timing.evidence = evidence
            model_env = {**os.environ, **policy['environment']}
            for key in ('SUPERIP_AGENT_TOKEN', 'SUPERIP_AGENT_SCENE', 'SUPERIP_LOCAL_PORT', '_SUPERIP_MCP_CONFIG'):
                model_env.pop(key, None)
            process = subprocess.Popen(command, cwd=directory, env=model_env, stdin=input_stream, stdout=output_stream,
                                       stderr=errors, **child_options())
            if os.name == "nt": owned = _WindowsProcessJob(process)
            deadline = time.monotonic() + 180
            while process.poll() is None:
                timing.read_path(output_path)
                if stop.is_set(): raise MediaFailure("cancelled", "剪辑已停止，已有工程已保留")
                if time.monotonic() > deadline: raise MediaFailure("adu_plan_timeout", "分镜规划超时，已保留收到的内容，请重试")
                if timing.first_text is None and time.monotonic() - timing.started > 90:
                    raise MediaFailure('adu_plan_timeout', '分镜规划等待较久，已停止并保留原片，请重试')
                if output_path.stat().st_size > 2 * 1024 * 1024:
                    raise MediaFailure("adu_plan_invalid", "分镜规划返回内容过多，已停止并保留记录")
                stop.wait(.2)
            output_stream.flush()
            timing.read_path(output_path)
            output = output_path.read_bytes()
            if process.returncode or len(output) > 2 * 1024 * 1024:
                raise MediaFailure("adu_plan_failed", "分镜规划未完成，请检查本地 AI 连接后重试")
            try:
                result = _structured_result(output)
                completed = True
                return result
            except (ValueError, RuntimeError):
                raise MediaFailure("adu_plan_invalid", "本地 AI 未返回有效分镜，请重新剪辑") from None
    finally:
        if process is not None: _reap(process, owned)
        if reserved: app.state.codebuddy_installer.release_agent(app.state.local_agent_busy, task_key(user, "production", job["id"]))
        models, turns = set(), None
        log = directory / f"planner-{attempt}.jsonl"
        if log.is_file():
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
                try: event_data = json.loads(line)
                except ValueError: continue
                if not isinstance(event_data, dict): continue
                usage = event_data.get("modelUsage")
                if isinstance(usage, dict): models.update(key for key in usage if isinstance(key, str) and 0 < len(key) <= 128)
                if event_data.get("type") == "result": turns = event_data.get("num_turns")
            if timing:
                timing.read_path(log)
                models.update(timing.models)
            redact_thinking_file(log)
        _write(directory / f"planner-{attempt}.execution.json", {
            "provider": config.provider, "requested_model": config.model, "reported_models": sorted(models),
            "model_executed": process is not None, "model_finished": completed,
            "started_at": datetime.fromtimestamp(started, timezone.utc).isoformat() if process is not None else None,
            "finished_at": datetime.now(timezone.utc).isoformat() if process is not None else None,
            "elapsed_seconds": round(time.time() - started, 3) if process is not None else 0.0,
            "attempt_elapsed_seconds": round(time.time() - attempt_started, 3),
            "reservation_elapsed_seconds": round(reservation_elapsed, 3),
            "reported_turns": turns, 'policy': policy['name'],
            'stream_timing': timing.result() if timing else None})
        evidence.finish(exit_code=process.returncode if process is not None else None)


def _execution_metadata(directory):
    calls = [_json(path) for path in sorted(directory.glob("planner-*.execution.json"))]
    return {"mode": "local-native", "provider": "codebuddy", "model_executed": any(call["model_executed"] for call in calls),
            "model_calls": sum(call["model_executed"] for call in calls),
            "requested_model": calls[-1].get("requested_model") if calls else None,
            "reported_models": sorted({model for call in calls for model in call.get("reported_models", [])}),
            "model_elapsed_seconds": round(sum(call["elapsed_seconds"] for call in calls), 3), "calls": calls,
            'tool_timings': [{'operation': path.name.removesuffix('.timing.json'), **_json(path)}
                             for path in sorted(directory.glob('*.timing.json'))]}


def _freeze(asset, destination):
    raw = asset.get("path") or asset.get("_path")
    if not raw or not asset.get("sha256"):
        raise MediaFailure("adu_source_required", "剪辑素材缺少有效的文件信息，请重新选择")
    source = Path(raw).resolve()
    if not source.is_file() or _sha(source) != asset["sha256"]:
        raise MediaFailure("asset_changed", "所选素材已变化，请重新选择")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if destination.is_symlink() or _sha(destination)!=asset['sha256']:
            raise MediaFailure('asset_changed','已保存的原素材发生变化，请保留任务后核对。')
        return destination
    shutil.copyfile(source, destination)
    if _sha(destination) != asset["sha256"]:
        raise MediaFailure("asset_changed", "所选素材复制时发生变化，请重新选择")
    return destination


def _texture(path):
    """Original decorative noise, not borrowed demo media or factual evidence."""
    import random
    rng = random.Random(736)
    rows = b"".join(b"\0" + bytes(rng.randrange(112, 145) for _ in range(128)) for _ in range(128))
    def chunk(kind, data): return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 128, 128, 8, 0, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _source_assets(source, directory, root, python, env, stop, info, *, wide_video=False):
    """Use only real source frames/video, with upstream colour conversion."""
    target = directory / "source-assets"
    from .edit_task_support import safe_path
    if not safe_path(directory,target):raise MediaFailure('asset_changed','画面准备目录包含无效链接。')
    if target.exists():
        import uuid
        target.rename(target.with_name(target.name+'.unfinished-'+uuid.uuid4().hex[:12]))
    for name in ('source-assets.log','source-assets.timing.json'):
        old=directory/name
        if old.exists():
            import uuid
            old.rename(old.with_name(old.name+'.unfinished-'+uuid.uuid4().hex[:12]))
    target.mkdir(exist_ok=False)
    script = r'''
import json,sys,subprocess
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from color_management import image_plan,export_plan,fingerprint_file
source,out,duration,wide=Path(sys.argv[2]),Path(sys.argv[3]),float(sys.argv[4]),sys.argv[5]=='1'
identity=fingerprint_file(source); color=image_plan(source)
items=[]
for index,t in enumerate([min(.5,duration-.02),duration/2,max(0,duration-.2)]):
    file=out/f'presenter-{index+1}.png'
    subprocess.run(['ffmpeg','-y','-v','error','-ss',str(t),'-i',str(source),'-frames:v','1',
                    '-vf',color['filter']+',scale=720:-2','-update','1',str(file)],check=True)
    items.append(dict(id=f'asset:source-frame-{index+1}',file=file.name,kind='image',time=t,
                      purpose='当前原视频的真实完整画面截帧；不是新网页、产品截图、作品或证明材料'))
if wide:
    file=out/'original-video-wide.mp4'
    vf=color['filter']+',fps=30,scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:black,'+export_plan()['filter']
    subprocess.run(['ffmpeg','-y','-v','error','-i',str(source),'-vf',vf,'-an','-c:v','libx264','-preset','fast','-crf','20',
                    '-pix_fmt','yuv420p','-color_range','tv','-colorspace','bt709','-color_trc','bt709','-color_primaries','bt709',
                    '-movflags','+faststart',str(file)],check=True)
    items.append(dict(id='asset:source-video-wide',file=file.name,kind='video',fps=30,
                      purpose='当前原视频的16:9/30fps展示副本，保留全部画面并补黑边；不含新证据、网页、作品或额外音轨'))
if fingerprint_file(source)!=identity:raise ValueError('Frozen source changed during media preparation')
report=dict(source=identity,color=color,items=items)
(out/'source-assets.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
'''
    if _command([python, "-c", script, root / "scripts", source, target, str(info["duration"]), "1" if wide_video else "0"],
                directory, env, stop, directory / "source-assets.log", timeout=max(120, info["duration"] * 10)):
        raise MediaFailure("adu_source_assets_failed", "原视频画面准备未完成，原视频已保留，请重试")
    report = _json(target / "source-assets.json")
    ffprobe = shutil.which("ffprobe", path=env["PATH"])
    assets, descriptions = {}, []
    for item in report["items"]:
        file = target / item["file"]
        if item["kind"] == "image":
            with file.open("rb") as stream: header = stream.read(24)
            if header[:8] != b"\x89PNG\r\n\x1a\n" or len(header) != 24:
                raise MediaFailure("adu_source_assets_failed", "原视频截帧无法读取，请重试")
            width, height = struct.unpack(">II", header[16:24])
            metadata = {"width": width, "height": height}
        else:
            metadata = probe_media(file, ffprobe)
        assets[item["id"]] = file
        descriptions.append({key: item[key] for key in ("id", "kind", "time", "purpose", "fps") if key in item} |
                            {"width": metadata["width"], "height": metadata["height"], "duration": metadata.get("duration"),
                             "source_sha256": report["source"]["sha256"]})
    return assets, descriptions


def _transcript(inputs, source, directory, config, stop):
    from .prepared_speech import prepared_timing
    supplied = prepared_timing(inputs, source=source)
    if supplied is None:
        from .editing_speech_timing import transcribe_timed
        from .video_asr import AsrFailure
        try:
            supplied = transcribe_timed(source, directory / "speech-timing", stop, config)
        except AsrFailure as exc:
            raise MediaFailure(exc.code, exc.message) from None
    if not supplied:
        raise MediaFailure("transcript_required", "没有识别到可用的口播文字，请检查原视频声音")
    rows = []
    for index, row in enumerate(supplied):
        if not str(row.get("text", "")).strip() or not 0 <= row.get("start", -1) < row.get("end", -1):
            raise MediaFailure("transcript_review", "口播文字的时间不完整，请校对后再剪辑")
        rows.append({"id": str(index + 1), "start": float(row["start"]), "end": float(row["end"]),
                     "text": str(row["text"]), "words": deepcopy(row.get("words", []))})
    return rows


def _evidence(rows):
    from .adu_timing_candidates import evidence
    return evidence(rows)


def _pack(root, reference):
    name, version = reference.split("@", 1)
    for file in (root / "packs").rglob("manifest.json"):
        value = _json(file)
        if value.get("id") == name and value.get("version") == version:
            profile = value.get("adaptationProfile")
            if profile is None:
                for candidate in (root / "adaptation-profiles").rglob("*.json"):
                    document = _json(candidate)
                    if document.get("pack", {}).get("id") == name and document.get("pack", {}).get("version") == version:
                        profile = document; break
            if not profile: raise MediaFailure("adu_profile_missing", "此效果的适配说明不完整，请重新准备组件")
            return file.parent, value, profile
    raise MediaFailure("adu_pack_missing", "此效果版本暂不可用，请重新准备组件")


def _planner_contract(manifest, profile):
    scenes = []
    for scene in manifest["scenes"]:
        row = {key: deepcopy(scene[key]) for key in ("id", "role", "minFrames", "maxHoldFrames", "minFollowingFrames",
                   "motionWindows", "cues", "source", "inputExample", "limits") if key in scene}
        row["slots"] = [{key: value for key, value in slot.items() if key not in {"sourceSpans", "sourceCode", "valueTemplate"}}
                        for slot in scene.get("slots", [])]
        scenes.append(row)
    return {"pack": manifest["id"], "version": manifest["version"], "scenes": scenes, "profile": profile}


def _choice_schema(timing, manifest=None):
    schema = {"type": "object", "additionalProperties": False,
        "properties": {"status": {"enum": ["selected", "unsupported"]},
            "reason": {"type": "string", "maxLength": 600},
            "path_id": {"enum": [path["id"] for path in timing["paths"]] + [""]},
            "scenes": {"type": "array", "maxItems": 60, "items": {
                "type": "object", "additionalProperties": False,
                "properties": {"candidate_id": {"enum": [item["id"] for item in timing["candidates"]]},
                    "semantic_fit": {"type": "boolean"}, "reason": {"type": "string", "maxLength": 600},
                    "inputs": {"type": "object", "maxProperties": 48}},
                "required": ["candidate_id", "semantic_fit", "reason", "inputs"]}}},
        "required": ["status", "reason", "path_id", "scenes"]}
    if manifest is not None:
        from .adu_input_contract import scene_schema
        item=schema['properties']['scenes']['items'];branches=[]
        for scene in manifest['scenes']:
            identifiers=[c['id'] for c in timing['candidates'] if c['scene_id']==scene['id']]
            if not identifiers:continue
            branch=deepcopy(item)
            branch['properties']['candidate_id']={'enum':identifiers}
            branch['properties']['inputs']=scene_schema(scene)
            branches.append(branch)
        schema['properties']['scenes']['items']={'oneOf':branches} if branches else False
    return schema


def _validated_cue_frame(record, binding, rows, fps=60):
    """Verify an authored visual point against unchanged measured source data."""
    kind = record.get("anchor_kind", "measured-word-onset")
    row = next((row for row in rows if str(row["id"]) == str(record.get("line"))), None)
    if row is None: raise ValueError("Candidate cue source sentence no longer exists")
    point = record.get("chosen_at", record["start"])
    frame = record.get("chosen_frame", math.floor(point * fps + .5))
    if type(point) not in (int, float) or not math.isfinite(point) or type(frame) is not int:
        raise ValueError("Candidate cue must have a finite visual time and integer frame")
    if binding != {"at": point} or frame != math.floor(point * fps + .5):
        raise ValueError("Candidate cue differs from its recorded chosen frame")
    if kind == "measured-sentence-onset":
        if row.get("words") or point != row["start"] or record["text"] != row["text"]:
            raise ValueError("Sentence-only cue cannot invent a keyword time")
    else:
        matched = any(word["text"] == record["text"] and word["start"] == record["start"] and word["end"] == record["end"]
                      for word in row.get("words", []))
        if not matched: raise ValueError("Candidate cue's measured word interval changed")
        if kind == "measured-word-onset":
            if point != record["start"]: raise ValueError("Word-onset cue changed its measured onset")
        elif kind == "measured-word-end":
            if point != record["end"]: raise ValueError("Word-end cue changed its measured ending")
        elif kind == "within-measured-word":
            if not record["start"] <= point < record["end"] or abs(point - frame / fps) > 1e-9:
                raise ValueError("Visual trigger must remain inside the measured word, without changing its timestamp")
        else: raise ValueError("Unknown visual trigger provenance")
    return frame


def _selected_brief(choice, base, assets, timing, manifest, profile):
    """Materialize a server-verified path; model cannot edit its clock or cues."""
    if not isinstance(choice, dict): raise ValueError("Return one structured path choice")
    if set(choice) != {"status", "reason", "path_id", "scenes"} or not isinstance(choice.get("reason"), str) or len(choice["reason"]) > 600:
        raise ValueError("Choice must contain only status, reason (max 600 characters), path_id and scenes")
    if choice.get("status") == "unsupported":
        raise MediaFailure("adu_semantic_mismatch", "当前可用镜头组合与这段口播的含义不合适，请选择其他模板；原视频未改变")
    path = next((path for path in timing["paths"] if path["id"] == choice.get("path_id")), None)
    if not path or choice.get("status") != "selected": raise ValueError("Select one supplied path_id")
    plans = choice.get("scenes")
    if not isinstance(plans, list) or [item.get("candidate_id") for item in plans if isinstance(item, dict)] != path["candidate_ids"]:
        raise ValueError("Scene entries must exactly match the selected path's candidate_ids, in order")
    edges = {edge["id"]: edge for edge in timing["candidates"]}
    contracts = {contract["sceneId"]: contract for contract in profile["scenes"]}
    sources = {scene["id"]: scene for scene in manifest["scenes"]}
    def resolve(value):
        if isinstance(value, str):
            if value.startswith("asset:"):
                if value not in assets: raise ValueError("Unknown asset reference: " + value)
                return str(assets[value])
            if re.match(r"^(?:[A-Za-z]:[\\/]|/|\\\\|https?://|file:|\.\.[\\/])", value):
                raise ValueError("Use provided asset: references, never arbitrary paths or URLs")
            return value
        if isinstance(value, dict): return {key: resolve(item) for key, item in value.items()}
        if isinstance(value, list): return [resolve(item) for item in value]
        return value
    segments, cue_provenance = [], {}
    for index, proposed in enumerate(plans):
        if set(proposed) != {"candidate_id", "semantic_fit", "reason", "inputs"}:
            raise ValueError("Scene choice may only contain candidate_id, semantic_fit, reason and inputs")
        edge = edges[proposed["candidate_id"]]
        contract, source = contracts[edge["scene_id"]], sources[edge["scene_id"]]
        inputs = proposed.get("inputs")
        if not isinstance(inputs, dict) or len(inputs) > 48 or not isinstance(proposed["reason"], str) or len(proposed["reason"]) > 600:
            raise ValueError("Provide bounded named scene inputs and a concise semantic reason")
        from .adu_input_contract import validate_inputs
        inputs=validate_inputs(source,inputs)
        # A model's self-rating does not prove visual/semantic quality. Keep
        # concrete inputs, asset ownership and timing checks; let users review.
        anchors = {}
        for cue_id, binding in edge["cues"].items():
            role = contract.get("cueRoles", {}).get(cue_id, cue_id)
            chosen = _validated_cue_frame(edge["cue_words"][cue_id], binding, base["transcript"])
            frame = chosen - edge["start_frame"]
            anchors[role] = {"frame": frame}
        counts = {name: len(inputs[name]) if isinstance(inputs.get(name), list) else limits["min"]
                  for name, limits in contract.get("cardinality", {}).items() if limits["min"] == limits["max"]}
        # The model's semantic-fit statement covers the source context. Display
        # references retain that exact owned context; machine code does not claim
        # to prove the factual interpretation of generated display wording.
        supporting = {slot["inputPath"]: edge["ownership_refs"] for slot in source.get("slots", [])
                      if slot.get("inputPath") and slot.get("type") in {"text", "dynamicText", "number"}}
        segments.append({"id": f"seg-{index + 1}", "text": edge["source_text"],
            "intent": contract["intents"][0], "phases": contract.get("requiredPhases", []), "counts": counts,
            "durationFrames": edge["end_frame"] - edge["start_frame"], "ownershipRefs": edge["ownership_refs"],
            "supportingRefs": supporting, "anchors": anchors,
            "candidates": {edge["scene_id"]: {"inputs": resolve(inputs)}}})
        cue_provenance[f"seg-{index + 1}"] = deepcopy(edge["cue_words"])
    all_refs = [ref for segment in segments for ref in segment["ownershipRefs"]]
    if all_refs != [unit["id"] for unit in timing["contentEvidence"]["units"]]:
        raise ValueError("Selected path drops or duplicates original source text")
    if sum(segment["durationFrames"] for segment in segments) != timing["total_frames"]:
        raise ValueError("Selected path does not cover the complete unchanged audio/video clock")
    return {**deepcopy(base), "contentEvidence": deepcopy(timing["contentEvidence"]), "segments": segments,
            "cueProvenance": cue_provenance}


def _focused_feedback(report, brief):
    result = {key: report[key] for key in ("status", "missing", "blocking", "seamRejections", "reason") if report.get(key)}
    requested = {segment["id"]: set(segment.get("candidates", {})) for segment in brief.get("segments", [])}
    result["segments"] = []
    for segment in report.get("segments", []):
        candidates = [candidate for candidate in segment.get("candidates", [])
                      if candidate.get("sceneId") in requested.get(segment.get("segmentId"), set())]
        result["segments"].append({"segmentId": segment.get("segmentId"), "candidates": [
            {key: candidate[key] for key in ("sceneId", "status", "reasons", "missing") if key in candidate}
            for candidate in candidates]})
    return result


def _timing_paths(directory, root, python, env, stop, manifest, profile, rows, duration, *, total_frames=None):
    from . import adu_timing_candidates
    request = directory / "timing-request.json"
    output = directory / "timing-candidates.json"
    if getattr(sys, "frozen", False):
        source = Path(env.get("SUPERIP_ADU_TIMING_HELPER", ""))
        try:
            record = _json(source.with_name("manifest.json"))
            if record.get("python") != "3.12.11" or _sha(source) != record["sha256"]:
                raise ValueError("Timing helper changed")
        except (OSError, ValueError, KeyError):
            raise MediaFailure("adu_component_changed", "剪辑运行文件不完整，请重新准备剪辑组件") from None
        helper = directory / "native-timing-helper.pyc"
    else:
        source = Path(adu_timing_candidates.__file__)
        helper = directory / "native-timing-helper.py"
    shutil.copyfile(source, helper)
    _write(request, {"manifest": manifest, "profile": profile, "rows": rows, "total_frames": total_frames if total_frames is not None else round(duration * 60)})
    code = _command([python, helper, root / "scripts", request, output], directory, env, stop,
                    directory / "native-timing.log", timeout=180)
    if code or not output.is_file(): raise MediaFailure("adu_timing_failed", "原生镜头时间检查未完成，说明已保留，请重试")
    result = _json(output)
    if not result.get("paths"):
        raise MediaFailure("adu_binding_required", "暂未找到覆盖这段口播的原生镜头组合，原视频已保留；请选择其他模板")
    return result


def _canonical_brief(proposal, base, assets):
    """Planner may express semantics, but cannot replace media, clock or source evidence."""
    if not isinstance(proposal, dict): raise ValueError("Return a JSON object with segments")
    proposal = proposal.get("brief", proposal)
    segments = deepcopy(proposal.get("segments"))
    if not isinstance(segments, list) or not 1 <= len(segments) <= 60:
        raise ValueError("Provide 1–60 complete semantic segments")
    units = {unit["id"]: unit for unit in base["contentEvidence"]["units"]}
    ordered_refs = list(units)
    def references(value, label):
        if not isinstance(value, list) or not value:
            raise ValueError(f"{label} must be a nonempty array of source unit numbers (1..{len(units)}) or exact source reference IDs; not asset IDs or cue phrase/line objects")
        result = []
        for reference in value:
            if type(reference) is int and 1 <= reference <= len(ordered_refs):
                result.append(ordered_refs[reference - 1])
            elif isinstance(reference, str) and reference in units:
                result.append(reference)
            else:
                raise ValueError(f"{label}: unknown source reference {reference!r}; use source unit numbers 1..{len(units)} or the provided exact IDs")
        return result
    owned = []
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict): raise ValueError(f"Segment {index + 1} must be an object")
        label = str(segment.get("id", index + 1))
        refs = references(segment.get("ownershipRefs"), label + ".ownershipRefs")
        segment["ownershipRefs"] = refs
        supporting = segment.get("supportingRefs", {})
        if not isinstance(supporting, dict):
            raise ValueError(f"{label}.supportingRefs must map display field names to arrays of original source units, e.g. {{'heading':[1]}}; assets belong in candidates.inputs")
        segment["supportingRefs"] = {field: references(values, label + ".supportingRefs." + str(field))
                                     for field, values in supporting.items()}
        owned += refs
    if owned != list(units): raise ValueError("Ownership must cover all narration exactly once in original order")
    # LLM chooses semantic grouping; measured source time is the only clock.
    total_frames = round(base["narrationDuration"] * 60)
    boundaries = [0] + [round(units[segment["ownershipRefs"][0]]["time"]["start"] * 60)
                         for segment in segments[1:]] + [total_frames]
    if any(left >= right for left, right in zip(boundaries, boundaries[1:])):
        raise ValueError("Source ownership cannot form positive continuous visual intervals")
    for index, segment in enumerate(segments):
        # Content ownership is textual provenance, not an audio cutting EDL.
        # The continuous original voice and subtitles may span visual scenes.
        segment["durationFrames"] = boundaries[index + 1] - boundaries[index]
    cursor = 0
    measured = [row["start"] for row in base["transcript"]]
    measured += [word["start"] for row in base["transcript"] for word in row.get("words", [])]
    word_intervals = [(word["start"], word["end"]) for row in base["transcript"] for word in row.get("words", [])]
    def resolve(value):
        if isinstance(value, str):
            if value.startswith("asset:"):
                if value not in assets: raise ValueError("Unknown asset reference: " + value)
                return str(assets[value])
            if re.match(r"^(?:[A-Za-z]:[\\/]|/|\\\\|https?://|file:|\.\.[\\/])", value):
                raise ValueError("Only provided asset: identifiers may supply media files")
            return value
        if isinstance(value, list): return [resolve(item) for item in value]
        if isinstance(value, dict): return {key: resolve(item) for key, item in value.items()}
        return value
    for segment in segments:
        if not isinstance(segment, dict): raise ValueError("Every segment must be an object")
        refs = segment.get("ownershipRefs")
        if not isinstance(refs, list) or not refs or any(ref not in units for ref in refs):
            raise ValueError("Each segment must own known contiguous source references")
        frames = segment.get("durationFrames")
        if type(frames) is not int or frames <= 0: raise ValueError("durationFrames must be a positive integer")
        segment["text"] = "".join(units[ref]["text"] for ref in refs)
        def check_anchors(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    if key == "anchors" and isinstance(child, dict):
                        for role, anchor in child.items():
                            selectors = {"at", "frame", "line", "phrase"}
                            if not isinstance(anchor, dict) or len(selectors & set(anchor)) != 1:
                                raise ValueError(f"{segment.get('id')}.{role}: use exactly ONE selector: {{'phrase':'actual words'}} OR {{'line':'1'}} OR {{'at':measured_time}} OR {{'frame':measured_frame}}; never phrase+at")
                            if isinstance(anchor, dict) and ("at" in anchor or "frame" in anchor):
                                at = anchor.get("at", anchor.get("frame", 0) / 60) + cursor / 60
                                in_word = any(start <= at < end for start, end in word_intervals)
                                onset = any(abs(at - actual) <= 1e-6 for actual in measured)
                                rounded_onset = "frame" in anchor and any(round(at * 60) == math.floor(actual * 60 + .5) for actual in measured)
                                if not (in_word or onset or rounded_onset):
                                    raise ValueError("Numeric visual cue must use a measured word interval or measured sentence onset; sentence timing cannot invent a keyword time")
                    check_anchors(child)
            elif isinstance(value, list):
                for child in value: check_anchors(child)
        check_anchors(segment)
        cursor += frames
    if cursor != round(base["narrationDuration"] * 60): raise ValueError("Segments must cover the exact original video frame count")
    return {**deepcopy(base), "segments": resolve(segments)}


def _portable_previous(previous, assets):
    """Restore logical media references; never send old absolute paths to the planner."""
    by_hash = {_sha(path): identifier for identifier, path in assets.items()}
    paths = {item["path"]: by_hash.get(item["sha256"], "asset:unavailable")
             for item in previous.get("asset_bindings", {}).values()}
    def visit(value):
        if isinstance(value, str): return paths.get(value, value)
        if isinstance(value, list): return [visit(item) for item in value]
        if isinstance(value, dict): return {key: visit(item) for key, item in value.items()}
        return value
    return visit(previous.get("brief"))


def _subtitle_options(value=None):
    value = deepcopy(value or {})
    if not isinstance(value, dict) or set(value) - {"preset", "style", "position"}:
        raise MediaFailure("adu_subtitle_options", "字幕设置包含不支持的项目")
    preset = value.get("preset", "standard")
    if preset not in {"standard", "large-en"}:
        raise MediaFailure("adu_subtitle_options", "请选择标准字幕或大号英文字幕")
    style = value.get("style", {})
    limits = {"zhSize": (24, 100), "enSize": (18, 72), "gap": (0, 24)}
    if not isinstance(style, dict) or set(style) - set(limits):
        raise MediaFailure("adu_subtitle_options", "当前字幕支持字号、行距和位置调整")
    for key, number in style.items():
        if type(number) not in (int, float) or not math.isfinite(number) or not limits[key][0] <= number <= limits[key][1]:
            raise MediaFailure("adu_subtitle_options", "字幕字号或行距超出可用范围，请使用适中的数值")
    position = value.get("position")
    if position is not None:
        if not isinstance(position, dict) or set(position) != {"bottomRatio", "leftRatio", "rightRatio"}:
            raise MediaFailure("adu_subtitle_options", "字幕位置需要完整的上下与左右留白设置")
        for key, number in position.items():
            maximum = .45 if key == "bottomRatio" else .30
            if type(number) not in (int, float) or not math.isfinite(number) or not .04 <= number <= maximum:
                raise MediaFailure("adu_subtitle_options", "字幕位置超出可用范围，请保留画面边缘空间")
    return {"preset": preset, "style": style, "position": position}


def _subtitle_request(instruction, layout, existing=None):
    """Deterministic, bounded common edits; never silently ignore subtitle requests."""
    if not re.search(r"字幕|subtitle", instruction, re.I): return None
    if re.search(r"第[一二三四五六七八九十\d]+[个段场镜]|\d+\s*秒|颜色|描边|翻译|改字|文字内容|字体名称|字体换|删[掉除]|隐藏", instruction):
        raise MediaFailure("adu_edit_unsupported", "此效果当前支持全片字幕字号与上下位置调整；局部字幕或其他字幕修改暂不支持")
    clean = re.sub(r"[，,；;。]?(其余|其他|其它).*(保持|不变|不动).*", "", instruction)
    if re.search(r"标题|配乐|音效|镜头|场景|素材|换图|换背景", clean):
        raise MediaFailure("adu_edit_unsupported", "请将字幕字号或位置调整单独提交，其他画面修改另行说明")
    options = _subtitle_options(existing)
    before = deepcopy(options)
    style = options["style"]
    zh = style.get("zhSize", 46 if layout == "portrait" else 44)
    en = style.get("enSize", 30 if layout == "portrait" or options["preset"] == "large-en" else 26)
    percentage = re.search(r"(放大|加大|增大|增加|提高|缩小|减小|减少|降低)\s*(?:约|大约)?\s*(\d+(?:\.\d+)?)\s*[%％]", instruction)
    number = re.search(r"(?:字号|字体大小|字幕大小)\D{0,8}(\d{2,3})(?!\d|\s*[%％])", instruction)
    if percentage:
        direction = -1 if percentage[1] in {"缩小", "减小", "减少", "降低"} else 1
        scale = 1 + direction * float(percentage[2]) / 100
        style.update(zhSize=round(zh * scale), enSize=round(en * scale))
    elif number:
        style["zhSize"] = int(number[1])
    elif re.search(r"放大|加大|增大|大一点|更大|larger|bigger", instruction, re.I):
        percentage = re.search(r"(?:放大|加大|增大)\s*(\d+)\s*%", instruction)
        scale = 1 + int(percentage[1]) / 100 if percentage else 1.2
        style.update(zhSize=round(zh * scale), enSize=round(en * scale))
    elif re.search(r"缩小|减小|小一点|更小|smaller", instruction, re.I):
        percentage = re.search(r"(?:缩小|减小)\s*(\d+)\s*%", instruction)
        scale = 1 - int(percentage[1]) / 100 if percentage else .85
        style.update(zhSize=round(zh * scale), enSize=round(en * scale))
    upward = bool(re.search(r"上移|向上|往上|靠上", instruction))
    downward = bool(re.search(r"下移|向下|往下|靠下", instruction))
    bottom = re.search(r"底部(?:留白|留空)?\D{0,6}(\d+(?:\.\d+)?)\s*%", instruction)
    if upward and downward:
        raise MediaFailure("adu_subtitle_options", "字幕移动方向不明确，请指定向上或向下")
    if upward or downward or bottom:
        position = options["position"] or {"bottomRatio": .18, "leftRatio": .15, "rightRatio": .15}
        movement = re.search(r"(?:上移|向上|往上|下移|向下|往下)\D{0,3}(\d+(?:\.\d+)?)\s*%", instruction)
        amount = float(movement[1]) / 100 if movement else .04
        position["bottomRatio"] = float(bottom[1]) / 100 if bottom else round(position["bottomRatio"] + (amount if upward else -amount), 4)
        options["position"] = position
    options = _subtitle_options(options)
    if options == before:
        raise MediaFailure("adu_edit_no_change", "未能确定需要改变的字幕参数，请说明字号或向上、向下移动的要求")
    return options


def _apply_subtitles(project, options):
    options = _subtitle_options(options)
    file = project / "config.js"
    original = file.read_text(encoding="utf-8")
    marker = "\n// superip-native-subtitle-options\n"
    original = original.split(marker, 1)[0]
    suffix = ("CONFIG.subtitlePreset=" + json.dumps(options["preset"]) + ";\n"
              "CONFIG.subtitleStyle=" + json.dumps(options["style"], separators=(",", ":")) + ";\n"
              "CONFIG.subtitlePosition=" + json.dumps(options["position"], separators=(",", ":")) + ";\n")
    file.write_text(original + marker + suffix, encoding="utf-8", newline="\n")


def _reports(directory, method, reference, brief, final, info, *, revision=None):
    out = directory / "out"; out.mkdir(exist_ok=True)
    qa = ["# 成片检查", "", f"模板：{method['native_style_id']} · {method['name']}",
          f"文件：{final.name}；{info['width']} × {info['height']}；{info['duration']:.3f} 秒。", "",
          "本次已完成原生工程导出、完整视频解码，以及音轨响度和峰值读取。",
          "已保存开场、部分镜头交接和片尾的画面供检查。", "",
          "尚未完成：人工连续观看、完整试听，以及独立的内容和画面检查。请预览后决定是否选用。", ""]
    if revision:
        qa += ["本次仅调整全片字幕参数；镜头、素材、字幕文字与时间、原有混音均沿用所选版本。",
               "字幕调整：`" + json.dumps(revision, ensure_ascii=False) + "`。", ""]
    (out / "QA.md").write_text("\n".join(qa), encoding="utf-8")
    plan = _json(directory / "project/macro_plan.json")
    lines = ["# 分镜说明", "", f"模板：{method['native_style_id']} · {method['name']}", "",
             "| 镜头 | 时间（秒） | 原生镜头组 |", "| --- | --- | --- |"]
    fps = plan.get("fps", 60)
    for index, scene in enumerate(plan.get("scenes", [])):
        lines.append(f"| {index + 1} | {scene['output_start_frame'] / fps:.3f}–{scene['output_end_frame'] / fps:.3f} | {scene.get('source_scene_id', '')} |")
    lines += ["", "口播全文：", "", brief.get("contentEvidence", {}).get("text", ""), ""]
    (out / "SHOTBOOK.md").write_text("\n".join(lines), encoding="utf-8")


def _subtitle_revision(directory, previous_project, previous, options, root, python, env, stop, event, ffprobe, *, long_context=None):
    started = time.time()
    project = directory / "project"
    previous_project = previous_project.resolve()
    before = {}
    for file in previous_project.rglob("*"):
        if file.is_symlink() or not file.resolve().is_relative_to(previous_project):
            raise MediaFailure("invalid_edit_reference", "原生工程包含外部文件链接，暂不能继续修改")
        if file.is_file() and "stills" not in file.relative_to(previous_project).parts:
            before[file.relative_to(previous_project).as_posix()] = _sha(file)
    event("正在保留原分镜并调整字幕", 25)
    shutil.copytree(previous_project, project, ignore=shutil.ignore_patterns("stills", "__pycache__"))
    _apply_subtitles(project, options)
    for relative, digest in before.items():
        if relative in {"config.js", "native-input.json"} or "__pycache__" in Path(relative).parts: continue
        if _sha(project / relative) != digest:
            raise MediaFailure("adu_revision_changed", "字幕调整影响了其他工程文件，已停止，请重新修改")
    brief = deepcopy(previous["brief"])
    _write(directory / "brief.json", brief)
    final = directory / "out/final.mp4"; final.parent.mkdir(exist_ok=True)
    plan = _json(project / "macro_plan.json")
    duration = plan["durationSeconds"]
    points = {0, max(0, duration - .1)}
    for scene in plan["scenes"]:
        points.add((scene["output_start_frame"] + scene["output_end_frame"]) / (2 * plan["fps"]))
        boundary = scene["output_end_frame"] / plan["fps"]
        points.update(max(0, min(duration - .05, boundary + delta)) for delta in (-.08, 0, .08))
    selected_times = sorted(points)
    if len(selected_times) > 32:
        selected_times = [selected_times[round(index * (len(selected_times) - 1) / 31)] for index in range(32)]
    times = ",".join(f"{t:.3f}" for t in selected_times)
    for name, arguments, percent in (("stills", [project, times], 45), ("render", [project, final, "1"], 65), ("check", [final], 94)):
        phase(name)
        event("正在导出调整后的字幕" if name == "render" else "正在检查调整后的视频", percent)
        if _command([python, root / "scripts/pipeline.py", name, *arguments], directory, env, stop,
                    directory / ("native-" + name + ".log"), timeout=3600 if name == "render" else 1800):
            raise MediaFailure("adu_native_failed", "字幕调整未完成，原版本已保留，请检查后重试")
    old_execution = previous.get("execution", {})
    source_execution = old_execution if (old_execution.get("model_executed") or old_execution.get("agent_processes")) else old_execution.get("source_model_execution")
    execution = {"mode": "local-native-subtitle-edit", "model_executed": False, "model_calls": 0,
                 "reported_models": [], "source_model_execution": source_execution,
                 "elapsed_seconds": round(time.time() - started, 3)}
    native_input = {**deepcopy(previous), "subtitle_options": options, "execution": execution,
                    "revision": {"kind": "subtitle-options", "previous_config_sha256": before.get("config.js"),
                                 "preserved_files": {key: value for key, value in before.items() if key not in {"config.js", "native-input.json"}}}}
    if long_context: native_input["long_edit_context"] = long_context
    _write(project / "native-input.json", native_input)
    info = probe_media(final, ffprobe)
    long_output = long_stems(long_context, info["duration"],
        {"sfx":project/"sfx.wav", "voice":project/"voice.wav", "show_audio":project/"showaudio.wav"}, ffprobe)
    method, reference = previous["method"], previous["pack_ref"]
    _reports(directory, method, reference, brief, final, info, revision=options)
    _write(directory / "adu-result.json", {"method_id": method["id"], "method_revision": method["revision"],
           "pack_ref": reference, "source_sha256": previous["source_sha256"], "sha256": _sha(final),
           "project": str(project), "path": str(final), "subtitle_options": options,
           "execution": execution,
           "review_scope": "native stills/export/decode/loudness; human audiovisual review pending"})
    (directory / "adu-agent.finished").touch()
    return {"path": str(final), "sha256": _sha(final), "engine": "adu-motion-video", "native_style_id": method["native_style_id"],
            "native_pack_ref": reference, "native_bundle_digest": method["native_bundle_digest"],
            "summary": "已调整字幕并另存新版本，原分镜和声音已保留，请预览后选用。", "project_path": str(project),
            "final_transcript": brief.get("transcript", []), "subtitle_options": options,
            "execution": execution, **long_output,
            "artifact_names": ["QA.md", "SHOTBOOK.md", "brief.json", "adu-result.json"], **info}


from .edit_execution_host import tracked,phase

@tracked('adu')
def render_adu(app, user, job, directory, stop, progress, *, update=None):
    from .adu_execution import render
    return render(app,user,job,directory,stop,progress,update)


def _render_adu_managed(app, user, job, directory, stop, progress, *, update=None, execution_directory, execution_identity):
    """Native pipeline with bounded JSON planning and frozen source/pack identity."""
    directory = Path(directory).resolve()
    started = time.time()
    directory.mkdir(parents=True, exist_ok=True)
    original_stop = stop
    class SessionStop:
        def is_set(self): return original_stop.is_set() or job["_session_stamp"] != app.state.local_agent_session_stamp()
        def wait(self, seconds): return original_stop.wait(seconds) or self.is_set()
    stop = SessionStop()
    config = job["_config"]
    ready = adu_capability(config)
    if not ready["available"]: raise MediaFailure("adu_unavailable", ready["message"])
    selected = job.get("_edit_method", {})
    method = get_adu_method(selected.get("id"), selected.get("revision"))
    if any(selected.get(key) != method[key] for key in ("native_bundle_digest", "native_style_id", "native_pack_ref")):
        raise MediaFailure("effect_changed", "所选效果已变化，请重新选择")
    events = []
    def event(message, percent):
        if stop.is_set(): raise MediaFailure("cancelled", "剪辑已停止，已有视频与工程已保留")
        events.append({"at": time.time(), "message": message})
        if update: update(job["id"], agent_edit={"engine": "adu", "events": events[-60:]})
        progress(message, percent)
    inputs = job["_runner_inputs"]
    event("正在准备所选效果与原视频", 5)
    phase('components')
    root, python, env = _materialize(execution_directory, config)
    ffmpeg, ffprobe = shutil.which("ffmpeg", path=env["PATH"]), shutil.which("ffprobe", path=env["PATH"])
    media_config = {**config, "ffmpeg": ffmpeg, "ffprobe": ffprobe}
    phase('source_preparation')
    source = _freeze(inputs["video"], directory / "source.mp4")
    info = probe_media(source, ffprobe)
    if not info.get("has_video") or not info.get("has_audio") or not .8 <= info["duration"] <= 180:
        raise MediaFailure("invalid_video", "剪辑支持三分钟以内且包含人声的视频")
    long_context = segment_context(job, info["duration"])
    layout = "portrait" if info["height"] > info["width"] else "landscape"
    reference = method["native_pack_refs"].get(layout)
    if not reference: raise MediaFailure("adu_layout_unsupported", "此效果仅支持竖屏，请选择其他模板")
    pack_dir, manifest, profile = _pack(root, reference)
    instruction = str(inputs.get("instruction") or "按所选原生模板完整剪辑当前口播，保留原声与事实。")
    previous = None
    if job.get("_native_previous_project"):
        previous_project = Path(job["_native_previous_project"])
        previous = _json(previous_project / "native-input.json")
        check_reference(long_context, previous.get("long_edit_context"))
        if long_context and previous.get("brief", {}).get("music", {}).get("mode") != "none":
            raise MediaFailure("invalid_edit_reference", "所选分段版本包含独立配乐，请重新剪辑后再修改")
        if previous.get("method") != method or previous.get("source_sha256") != inputs["video"]["sha256"]:
            raise MediaFailure("invalid_edit_reference", "所选修改版本与本次视频或模板不一致")
        subtitle_change = _subtitle_request(instruction, layout, previous.get("subtitle_options"))
        if subtitle_change is not None:
            result = _subtitle_revision(directory, previous_project, previous, subtitle_change,
                                      root, python, env, stop, event, ffprobe, long_context=long_context)
            from .adu_execution import accept_subtitle_result
            accept_subtitle_result(execution_directory,execution_identity,directory,result,env,stop,event)
            return result
    phase('media_preparation')
    preparation=directory/'adu-prepared.json'
    from .motiongit_session import STATE
    checkpoint=_json(execution_directory/STATE)
    if preparation.is_file() and checkpoint.get('artifacts',{}).get('adu-prepared.json')!=_sha(preparation):
        if checkpoint.get('attempts') or checkpoint.get('artifacts'):
            raise MediaFailure('motion_checkpoint_changed','原准备资料无法核验，已保留现有任务。')
        import uuid
        preparation.rename(preparation.with_name(preparation.name+'.uncommitted-'+uuid.uuid4().hex[:12]))
    if preparation.is_file():
        prepared=_json(preparation)
        if prepared.get('identity')!=execution_identity:raise MediaFailure('motion_checkpoint_changed','原剪辑准备资料与本次任务不一致。')
        from .adu_media_clock import probe as probe_clock, reconcile
        clock=probe_clock(source,root,python,env,stop,execution_directory,prepared['rows'])
        if prepared['timing']['total_frames']!=clock['frames']:
            event('正在核对原生视频帧时钟',15)
            prepared=reconcile(directory,execution_directory,execution_identity,prepared,clock,root,python,env,stop,event,manifest,profile)
        base,timing,rows=prepared['base'],prepared['timing'],prepared['rows']
        assets={key:Path(value) for key,value in prepared['assets'].items()}
        asset_info=prepared['asset_info'];subtitle_options=prepared['subtitle_options'];music_input=prepared['music_input']
    else:
        for name in ('native-timing.log','native-timing.timing.json','timing-request.json','timing-candidates.json'):
            old=directory/name
            if old.exists():
                import uuid
                old.rename(old.with_name(old.name+'.unfinished-'+uuid.uuid4().hex[:12]))
        subtitle_options = _subtitle_options(inputs.get("subtitle_options"))
        if previous is None and re.search(r"字幕", instruction) and re.search(r"字号|放大|加大|缩小|上移|下移|向上|向下", instruction):
            subtitle_options = _subtitle_request(instruction, layout, subtitle_options)
        event("正在核对口播文字与时间", 10)
        transcript_inputs = inputs
        if previous and inputs.get("timed_sentences") is None and previous.get("brief", {}).get("transcript"):
            transcript_inputs = {**inputs, "timed_sentences": previous["brief"]["transcript"]}
        phase('speech_timing')
        rows = _transcript(transcript_inputs, source, directory, media_config, stop)
        from .adu_media_clock import probe as probe_clock
        clock=probe_clock(source,root,python,env,stop,execution_directory,rows)
        if inputs.get("materials") is not None:
            from .material_library import rank_materials
            inputs = {**inputs, "visual_candidates": rank_materials(inputs.get("visual_candidates", []), " ".join(row["text"] for row in rows) + " " + inputs.get("instruction", ""))}
            _write(directory / "material-selection.json", {"candidate_ids": [a["id"] for a in inputs["visual_candidates"]], "selected_scope_count": len(inputs["materials"])})
        phase('derived_materials')
        assets_dir = directory / "input-assets"; assets_dir.mkdir(exist_ok=True)
        grain = assets_dir / "grain.png"; _texture(grain)
        assets, asset_info = {"asset:grain": grain}, [{"id": "asset:grain", "purpose": "本期原创装饰纹理，不是事实证据", "kind": "image"}]
        derived, descriptions = _source_assets(source, directory, root, python, env, stop, info,
                                               wide_video=method["native_style_id"] == "03-A")
        assets.update(derived); asset_info.extend(descriptions)
        for index, asset in enumerate(inputs.get("visual_candidates", [])):
            original = Path(asset.get("path") or asset.get("_path") or "")
            identifier = "asset:" + str(index + 1)
            frozen = _freeze(asset, assets_dir / (str(index + 1) + original.suffix.lower()))
            assets[identifier] = frozen
            asset_info.append({"id": identifier, **{key: asset[key] for key in ("name", "kind", "duration", "width", "height", "description", "tags", "segments") if key in asset}})
        # Product contract explicitly defaults to original sound without an added bed.
        music_input = {"mode": "none", "explicit": True} if long_context else inputs.get("music") or {"mode": "none", "explicit": True}
        music = {"mode": "none"}
        if music_input.get("mode") == "track":
            original = Path(music_input.get("path") or music_input.get("_path") or "")
            track = _freeze(music_input, assets_dir / ("music" + original.suffix.lower()))
            music = {"mode": "track", "path": str(track), "offset": music_input.get("offset", 0)}
        elif music_input.get("mode") != "none" or not music_input.get("explicit", False):
            raise MediaFailure("adu_music_required", "请确认保留原声，或选择本次使用的配乐")
        base = {"schema": "adu-adaptation-brief/1", "fps": 60, "layout": layout,
                "brand": str(inputs.get("brand") or "口播"), "presenterLabel": "主讲人",
                "narrationDuration": clock['duration'], "narrationClock": "edited-narration",
                "transcript": rows, "contentEvidence": _evidence(rows), "fontPolicy": "preferred",
                "repairPolicy": {"mode": "off"}, "music": music, "subtitlePreset": "standard"}
        event("正在调整画面节奏", 15)
        phase('timing_paths')
        timing = _timing_paths(directory, root, python, env, stop, manifest, profile, rows, clock['duration'],total_frames=clock['frames'])
        base["contentEvidence"] = timing["contentEvidence"]
        from .motiongit_session import save
        save(preparation,{'identity':execution_identity,'base':base,'timing':timing,'rows':rows,'frame_clock':clock,
            'assets':{key:str(value) for key,value in assets.items()},'asset_info':asset_info,
            'subtitle_options':subtitle_options,'music_input':music_input})
    used_scene_ids = {edge["scene_id"] for edge in timing["candidates"]}
    scene_contracts = []
    by_contract = {item["sceneId"]: item for item in profile["scenes"]}
    for scene in manifest["scenes"]:
        if scene["id"] not in used_scene_ids: continue
        from .adu_input_contract import author_contract
        scene_contracts.append({"scene_id": scene["id"], "role": scene["role"],
            **author_contract(scene),
            "semantic_contract": {key: by_contract[scene["id"]].get(key) for key in ("intents", "requiredPhases", "cardinality")},
            "inputs_shape_example": scene.get("inputExample", {}),
            "slots": [{key: slot[key] for key in ("id", "inputPath", "type", "maxChars", "required") if key in slot}
                      for slot in scene.get("slots", []) if slot.get('inputPath') or slot.get('inputTemplate')],
            "cue_order": [cue["id"] for cue in sorted(scene.get("cues", []), key=lambda cue: cue["at"])]})
    choices = [{key: edge[key] for key in ("id", "scene_id", "start_frame", "end_frame", "source_text", "context_text", "cue_words")}
               for edge in timing["candidates"]]
    prompt = (render_policy('adu-edit-runtime.render-adu.1', None, {'v0': json.dumps({'request': instruction, 'full_narration': timing['contentEvidence']['text'], 'paths': timing['paths'], 'candidates': choices, 'scene_contracts': scene_contracts, 'assets': asset_info, 'previous': _portable_previous(previous, assets).get('segments') if previous else None}, ensure_ascii=False)}))
    prompt += "\n" + long_direction(long_context)
    from .adu_execution import execute
    controller=execute(app,user,job,directory,execution_directory,execution_identity,
        base=base,assets=assets,timing=timing,manifest=manifest,profile=profile,prompt=prompt,
        root=root,python=python,env=env,stop=stop,event=event,reference=reference,source=source,
        subtitle_options=subtitle_options,media_config=media_config,previous=previous)
    brief=controller.state['parameters']['parameters']
    _write(directory/'brief.json',brief)
    project=directory/'project';final=directory/'out/final.mp4'
    from .adu_execution import execution_metadata
    execution = execution_metadata(controller)
    execution["elapsed_seconds"] = round(time.time() - started, 3)
    native_input = {"schema": 1, "method": method, "pack_ref": reference, "source_sha256": inputs["video"]["sha256"],
                    "brief": brief, "music_decision": music_input, "source_guard": inputs.get("source_guard"),
                    "subtitle_options": subtitle_options,
                    "execution": execution,
                    "asset_bindings": {key: {"path": str(path), "sha256": _sha(path)} for key, path in assets.items()},
                    "media_clock":clock}
    if long_context: native_input["long_edit_context"] = long_context
    _write(project / "native-input.json", native_input)
    output_info = probe_media(final, ffprobe)
    long_output = long_stems(long_context, output_info["duration"],
        {"sfx":project/"sfx.wav", "voice":project/"voice.wav", "show_audio":project/"showaudio.wav"}, ffprobe)
    _reports(directory, method, reference, brief, final, output_info)
    with (directory/'out/QA.md').open('a',encoding='utf-8') as report:
        report.write(f"\n原生视频时钟：{clock['frames']} 帧 / {clock['duration']:.6f} 秒；原容器 {clock['container_duration']:.6f} 秒。\n"
                     f"原生音轨尾部量化差：{clock['audio_tail_delta_seconds']:.6f} 秒；全部已记录口播时间均位于视频范围内。\n"
                     "原视频与原音轨输入文件没有改写；本记录不声称成片音频与输入逐样本相同。\n")
    _write(directory / "adu-result.json", {"method_id": method["id"], "method_revision": method["revision"],
                "pack_ref": reference, "source_sha256": inputs["video"]["sha256"], "sha256": _sha(final),
                "project": str(project), "path": str(final), "execution": execution,
                "review_scope": "native pipeline, full decode and loudness checks; human audiovisual review pending"})
    controller.state['host_accepted']=True
    controller.checkpoint()
    (directory / "adu-agent.finished").touch()
    event("剪辑完成，请预览后选用", 98)
    return {"path": str(final), "sha256": _sha(final), "engine": "adu-motion-video", "native_style_id": method["native_style_id"],
            "native_pack_ref": reference, "native_bundle_digest": method["native_bundle_digest"],
            "summary": "已使用所选效果完成剪辑，请预览并试听后选用。", "project_path": str(project),
            "final_transcript": rows, "subtitle_options": subtitle_options, "execution": execution, **long_output,
            "artifact_names": ["QA.md", "SHOTBOOK.md", "brief.json", "adu-result.json"], **output_info}
