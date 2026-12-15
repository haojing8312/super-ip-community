"""Public document reader and local-only dispatch. No hosted content runtimes."""
import json
import zipfile
from pathlib import Path, PurePosixPath
from .media_runner import MediaFailure


def invalid(message="社区版仅支持内置模板和本人导入的兼容原包。"):
    return MediaFailure("motion_content_invalid", message)


def descriptor(root, item=None):
    raise invalid()


def capability(data_dir, user, item, config):
    return {"available": False, "message": invalid().message, "supports_segmentation": False}


def document(root,relative):
    if not isinstance(relative,str) or not relative:raise invalid()
    p=PurePosixPath(relative)
    if p.is_absolute() or '..' in p.parts or '\\' in relative or ':' in relative:raise invalid()
    with zipfile.ZipFile(Path(root)/'content.zip') as z:
        if z.getinfo(relative).file_size>2*1024*1024:raise invalid()
        return json.loads(z.read(relative))

def render(app,user,job,directory,stop,progress,template):
    from .motiongit_content_render import render as render_content
    return render_content(app,user,job,directory,stop,progress,template)
