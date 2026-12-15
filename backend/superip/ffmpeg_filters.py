"""Portable filter graphs, including FFmpeg 9 and Windows command-line limits."""
from functools import lru_cache
from pathlib import Path
import re
import shutil
import subprocess

from .media_runner import MediaFailure, child_options


@lru_cache(maxsize=16)
def _file_option(executable, size, modified):
    # Capability is tied to the actual executable identity, not a global PATH
    # result. Old developer builds may have no numeric version at all.
    result = subprocess.run([executable, '-hide_banner', '-h', 'full'], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=30, **child_options())
    help_text = (result.stdout + result.stderr).decode('utf8', errors='replace')
    if result.returncode or '-filter_complex' not in help_text:
        raise MediaFailure('runtime_unavailable', '无法核对视频组件的滤镜支持，请检查视频组件后继续原任务。')
    return '-filter_complex_script' if re.search(r'(?m)^-filter_complex_script\s', help_text) else '-/filter_complex'


def filter_graph_args(ffmpeg, filename, graph):
    # Leave room for source/output paths and encoding options. Ordinary graphs
    # use the universal option, with no extra process or version detection.
    if len(graph.encode('utf-16-le')) // 2 <= 20000:
        return ['-filter_complex', graph]
    executable = Path(shutil.which(str(ffmpeg)) or str(ffmpeg)).resolve()
    try:
        stat = executable.stat()
        option = _file_option(str(executable), stat.st_size, stat.st_mtime_ns)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MediaFailure('runtime_unavailable', '视频组件暂不可用，已有工程保留，请检查后继续。') from exc
    return [option, str(filename)]
