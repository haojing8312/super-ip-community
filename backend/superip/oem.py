"""Single local identity for the community desktop."""
from pathlib import Path
PROFILE_FILE = "community.json"
def profile(directory=None):
    return None
def installation_id():
    return None
def app_name():
    return "超级 IP 工作台 · 社区版"
def app_id(value=None):
    return "SuperIP.Community"
def app_user_model_id():
    return "TaoOfAGI.SuperIPCommunity"
def mutex_name(name):
    return name.replace("SuperIPWorkbench", "SuperIPCommunity")
def icon_path(fallback):
    return Path(fallback)
def apply_environment():
    return None
def brand():
    return None
def connector_name():
    return "super-ip-community"
def matches_update_source(request, current_version):
    return False
