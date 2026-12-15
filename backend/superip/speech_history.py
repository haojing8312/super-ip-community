"""Read-only access to retired speech installation records. Never load a model."""
import json
from pathlib import Path
from .atomic_json import _read_json

RETIRED_MESSAGE = "本机语音组件已停止支持；历史记录和已生成结果仍可查看。新的语音处理请使用云端服务并确认费用。"


def installation_record(data_dir: Path, owner: str, run_id: str | None = None) -> dict | None:
    value = _read_json(Path(data_dir) / "runtimes/ai-edit-alignment/setup-job.json")
    if not value or value.get("owner_user_id") != owner or (run_id is not None and value.get("id") != run_id):
        return None
    return {**{key: item for key, item in value.items() if key != "owner_user_id"},
            "read_only": True, "execution_supported": False}


def legacy_install_active(data_dir: Path) -> bool:
    """Ignore stale history, but retain protection for a live old model process."""
    import psutil
    root = (Path(data_dir) / "runtimes/ai-edit-alignment").resolve()
    try:
        job = json.loads((root / "setup-job.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    # An unreadable or malformed record is not evidence that an old process
    # has stopped. Preserve the installer/restart guard's fail-closed behavior.
    if not isinstance(job, dict):
        raise ValueError("Invalid legacy speech preparation record")
    if not job or job.get("status") not in {"queued", "running"}:
        return False
    for process in psutil.process_iter(["exe", "cwd", "cmdline"]):
        try:
            values = [process.info.get("exe"), process.info.get("cwd"), *(process.info.get("cmdline") or [])]
            for value in values:
                if not isinstance(value, str) or not value:
                    continue
                path = Path(value.split("=", 1)[-1].strip('"'))
                if path.is_absolute() and path.resolve().is_relative_to(root):
                    return True
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError, ValueError):
            continue
    return False


def preparation_directory(state: dict, data_dir: Path) -> dict:
    if state.get("requires_restart") or state.get("pending_directory"):
        return {"workdir_ready": False, "workdir_message": "新工作目录尚未生效，请先重启完成目录迁移，再准备组件。"}
    if state.get("welcome_needed"):
        return {"workdir_ready": False, "workdir_message": "请先确认工作目录，组件会保存到该目录中。"}
    if state.get("data_dir") and Path(state["data_dir"]).resolve() != Path(data_dir).resolve():
        return {"workdir_ready": False, "workdir_message": "工作目录已改变，请重新打开工作台后准备组件。"}
    return {"workdir_ready": True, "workdir_message": "", "data_dir": str(data_dir)}
