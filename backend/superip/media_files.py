"""Resolve only server-managed media files, including preserved old versions."""
from pathlib import Path
import re


def media_output_path(root, job):
    root = Path(root).resolve()
    directory = root / str(job["id"])
    if directory.parent != root or directory.resolve() != directory:
        return None
    digest = job.get("_archived_sha256")
    if digest:
        if not re.fullmatch(r"[0-9a-f]{64}", str(digest)) or digest != job.get("output_metadata", {}).get("sha256"):
            return None
        expected = directory / "history" / (digest + ".mp4")
    else:
        expected = directory / "final.mp4"
    if (not job.get("output_path") or expected.resolve() != expected
            or Path(job["output_path"]).resolve() != expected or not expected.is_file()):
        return None
    return expected
