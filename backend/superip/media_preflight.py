"""Explicit, read-only checks for the configured local media runtime."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess

from fastapi import APIRouter, Depends

from .media import load_config
from .media_runner import child_options


PROCESS_TIMEOUT = 8
DH_CHECK_TIMEOUT = 15


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def check(key, label, status, detail, required=True):
    return {"key": key, "label": label, "required": required, "status": status, "detail": detail}


def path_check(key, label, value, kind="dir", *, nonempty=False):
    if not value:
        return check(key, label, "missing", "尚未配置")
    path = Path(value).expanduser()
    exists = path.is_file() if kind == "file" else path.is_dir()
    if not exists:
        return check(key, label, "missing", f"路径不存在：{path}")
    if nonempty and kind == "dir":
        try:
            if next(path.iterdir(), None) is None:
                return check(key, label, "missing", f"目录为空：{path}")
        except OSError:
            return check(key, label, "error", f"无法读取目录：{path}")
    return check(key, label, "ok", f"已找到：{path}")


def manifest_check(key, label, root_value, required_files, required_dirs=()):
    if not root_value:
        return check(key, label, "missing", "尚未配置")
    root = Path(root_value).expanduser()
    if not root.is_dir():
        return check(key, label, "missing", f"目录不存在：{root}")
    missing = []
    for relative in required_files:
        path = root / relative
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                missing.append(relative)
        except OSError:
            missing.append(relative)
    for relative in required_dirs:
        path = root / relative
        try:
            if not path.is_dir() or next(path.iterdir(), None) is None:
                missing.append(relative + "/")
        except OSError:
            missing.append(relative + "/")
    if missing:
        return check(key, label, "missing", "缺少必需资源：" + "、".join(missing))
    return check(key, label, "ok", f"已核对 {len(required_files)} 个文件和 {len(required_dirs)} 个目录（未读取权重内容）")




def dh_contract_check(skill_root_value, runtime_root_value):
    if not skill_root_value or not runtime_root_value:
        return check("dh_contract", "HeyGem Windows ONNX 入口与模型", "missing", "尚未配置 Skill 或数字人引擎目录")
    skill_scripts = Path(skill_root_value).expanduser() / "scripts"
    runtime = Path(runtime_root_value).expanduser()
    required = [
        skill_scripts / "heygem_win_onnx_bridge.py", skill_scripts / "heygem_win_onnx_runner.py",
        skill_scripts / "win_onnx_workspace.py", skill_scripts / "win_process_job.py",
        skill_scripts / "win_onnx_native.py", skill_scripts / "win_onnx_media.py",
        runtime / "py39" / "python.exe", runtime / "service" / "trans_dh_service.cp310-win_amd64.pyd",
    ]
    model_dir = runtime / "landmark2face_wy" / "checkpoints" / "anylang"
    models = [model_dir / "dinet_v1_20240131_wrapped_fp16.onnx", model_dir / "dinet_v1_20240131_wrapped.onnx"]
    missing = [str(path) for path in required if not path.is_file()]
    if not any(path.is_file() for path in models):
        missing.append("DINet: " + " 或 ".join(str(path) for path in models))
    if missing:
        return check("dh_contract", "HeyGem Windows ONNX 入口与模型", "missing", "缺少实际运行入口：" + "；".join(missing))
    return check("dh_contract", "HeyGem Windows ONNX 入口与模型", "ok",
        "已核对 Easegen bridge/runner、原生服务、Python 3.10 与 DINet ONNX（未读取权重内容）")


def executable(value):
    if not value:
        return None
    path = Path(value).expanduser()
    if path.is_absolute():
        return str(path) if path.is_file() else None
    return shutil.which(value)


def command_check(key, label, command, interpret=None, timeout=PROCESS_TIMEOUT):
    if not command or not command[0]:
        return check(key, label, "missing", "未找到可执行文件")
    try:
        result = subprocess.run([str(item) for item in command], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            check=False, shell=False, **child_options())
        output = (result.stdout or result.stderr or "").strip()
        if result.returncode:
            return check(key, label, "error", f"命令返回 {result.returncode}" + (f"：{output[:300]}" if output else ""))
        if interpret:
            ok, detail = interpret(output)
            return check(key, label, "ok" if ok else "error", detail)
        return check(key, label, "ok", output.splitlines()[0][:300] if output else "命令可运行")
    except subprocess.TimeoutExpired:
        return check(key, label, "timeout", f"检查超过 {timeout} 秒，已停止等待")
    except OSError:
        return check(key, label, "error", "无法启动配置的可执行文件")


def json_line(output):
    try:
        return json.loads(output.splitlines()[-1])
    except (ValueError, IndexError):
        return None




def dh_official_result(output):
    value = json_line(output)
    runtime = value.get("runtime", {}) if isinstance(value, dict) else {}
    if not isinstance(value, dict) or value.get("success") is not True or runtime.get("status") != "ok":
        return False, "Easegen HeyGem 官方只读检查未返回成功结果"
    providers = runtime.get("providers") or []
    return True, f"Python {runtime.get('pythonVersion')} · ONNX Runtime {runtime.get('onnxruntimeVersion')} · {', '.join(providers)} · 未执行推理"


def run_preflight(config):
    skill_root = config.get("skill_root") or ""
    dh_root = config.get("dh_engine_root") or ""
    dh_python = str(Path(dh_root) / "py39" / "python.exe") if dh_root else ""
    checks = [
        path_check("skill_root", "Easegen Skill 目录", config.get("skill_root"), nonempty=True),
        path_check("python_executable", "Easegen Python", config.get("python_executable"), "file"),
        path_check("dh_engine_root", "数字人引擎目录", config.get("dh_engine_root"), nonempty=True),
        path_check("dh_python", "数字人引擎 Python", dh_python, "file"),
        dh_contract_check(config.get("skill_root"), config.get("dh_engine_root")),
    ]
    main_python = executable(config.get("python_executable"))
    dh_python_exec = executable(dh_python)
    dh_bridge = str(Path(skill_root) / "scripts" / "heygem_win_onnx_bridge.py") if skill_root else ""
    ffmpeg = executable(config.get("ffmpeg") or "ffmpeg")
    ffprobe = executable(config.get("ffprobe") or "ffprobe")
    commands = [
        ("python_runtime", "Easegen Python 可运行", [main_python, "--version"], None),
        ("dh_runtime", "Easegen HeyGem 官方只读检查", [main_python, dh_bridge, "--runtime-root", dh_root,
            "--runtime-python", dh_python_exec, "--gpu", "0", "--batch-size", "1", "--check",
            "--timeout", "10"], dh_official_result, DH_CHECK_TIMEOUT),
        ("ffmpeg", "ffmpeg 可运行", [ffmpeg, "-version"], None),
        ("ffprobe", "ffprobe 可运行", [ffprobe, "-version"], None),
    ]
    with ThreadPoolExecutor(max_workers=len(commands), thread_name_prefix="media-preflight") as pool:
        futures = [pool.submit(command_check, *item) for item in commands]
        checks.extend(future.result() for future in futures)
    return {"ready": all(item["status"] == "ok" for item in checks if item["required"]),
            "checked_at": timestamp(), "checks": checks,
            "boundary": "此检查只确认本机组件和文件是否就绪，不会生成视频。首次使用建议先制作一段短片，确认配音和画面正常。"}


def create_media_preflight_router(app, authenticated):
    router = APIRouter(prefix="/api/media/preflight")

    @router.post("")
    def preflight(auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        return {"preflight": run_preflight(load_config(app.state.store, user))}

    return router
