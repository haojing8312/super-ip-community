"""Local file arguments for the FFmpeg/FFprobe validation boundary."""
import os
from pathlib import Path


def media_input_path(path) -> str:
    """Keep short paths unchanged; make long Windows paths usable by FFmpeg.

    Changing a subprocess working directory is not sufficient: Windows rejects
    a long cwd before FFmpeg even starts. This does not rewrite CLI options,
    URLs, output paths, or paths stored in the user's database.
    """
    resolved = str(Path(path).resolve())
    if os.name != "nt" or len(resolved.encode("utf-16-le")) // 2 < 260 or resolved.startswith("\\\\?\\"):
        return resolved
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved
