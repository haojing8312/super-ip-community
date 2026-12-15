"""Small explicit runtime configuration, outside creator source directories."""
import os
import sys
from dataclasses import dataclass
from pathlib import Path




def load_configuration_environment() -> None:
    """Community startup never reads the commercial installer, OEM or .env."""
    port = int(os.environ.get("SIP_COMMUNITY_PORT", "34720"))
    if port in (33720,33721) or not 1024 <= port <= 65535:
        raise ValueError("请选择社区版独立端口。")
    os.environ["SUPERIP_LOCAL_PORT"] = str(port)
    os.environ["SUPERIP_CONTROL_BASE_URL"] = "https://community.invalid"
    os.environ["SUPERIP_TENANT_ID"] = "0"
    for key in ("SUPERIP_OEM_PROFILE","SUPERIP_TENANT_CONFIG","SUPERIP_FEATURE_RELEASE_URL","SUPERIP_DATA_DIR"):
        os.environ.pop(key, None)


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    control_base_url: str = "https://community.invalid"
    control_timeout: float = 12.0
    static_dir: Path | None = None
    auth_protocol: str = "community"
    tenant_id: int = 0
    feature_updates: bool = False
    feature_release_url: str | None = None

    @staticmethod
    def default_data_dir() -> Path:
        from .community_runtime.storage import data_home
        return data_home() / "SuperIPWorkbench"

    @classmethod
    def from_env(cls):
        load_configuration_environment()
        bundle = Path(sys._MEIPASS)/"web" if getattr(sys,"frozen",False) else Path(__file__).resolve().parents[2]/"frontend"/"dist"
        default = cls.default_data_dir()
        from .installation_lifecycle import cleanup_pending, MESSAGES
        from .workdir import active_data_dir, WorkdirError
        if cleanup_pending(default):
            raise WorkdirError(MESSAGES["cleanup_pending"] + " 请打开社区版继续处理。")
        data_dir = active_data_dir(default)
        if data_dir.resolve().drive.upper()!="E:":
            raise WorkdirError("社区版工作目录必须位于 E 盘。")
        return cls(data_dir, "https://community.invalid", static_dir=bundle,
                   auth_protocol="community", feature_updates=False)
