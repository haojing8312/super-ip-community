"""Do not hand a source checkout to an installer."""
from .update_trust import UpdateError

def windows_open(data_dir):
    raise UpdateError("source_checkout","社区版请从项目仓库获取新版本。")

def registered_target(target):
    raise UpdateError("source_checkout","源码工作区不是安装目标。")
