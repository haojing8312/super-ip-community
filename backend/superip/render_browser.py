"""Resolve only the renderer's pinned component browser; never download at runtime."""
import hashlib
import json
from pathlib import Path

from .media_runner import MediaFailure


def pinned_browser(runtime):
    runtime = Path(runtime).resolve()
    try:
        pin = json.loads((runtime / "browser-pin.json").read_text(encoding="utf-8"))
        if pin["schema"] != 1 or pin["mode"] != "headless-shell" or pin["platform"] != "win64":
            raise ValueError("Unsupported render browser identity")
        relative = pin["executable"]
        if relative != "browser/chrome-headless-shell-win64/chrome-headless-shell.exe":
            raise ValueError("Unexpected render browser path")
        executable = runtime / relative
        for path in (executable, executable.parent, executable.parent.parent):
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                raise ValueError("Linked render browser")
        if not executable.resolve().is_relative_to(runtime):
            raise ValueError("Render browser escaped component")
        with executable.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != pin["executable_sha256"]:
            raise ValueError("Render browser checksum differs")
        return str(executable)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise MediaFailure("render_browser_unavailable", "剪辑组件的无头浏览器缺失或损坏，请在组件与依赖中重新准备剪辑组件。") from exc
