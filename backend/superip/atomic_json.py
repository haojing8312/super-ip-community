"""Atomic JSON persistence shared by desktop preparation and browser state."""
import json
from pathlib import Path
import time
import uuid

def replace_with_retry(temporary: Path, path: Path) -> None:
    """Commit complete bytes atomically, tolerating only brief Windows sharing."""
    delays = (.05, .1, .2, .4, .4, .4)
    for attempt in range(len(delays) + 1):
        try:
            temporary.replace(path)
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == len(delays):
                raise
            time.sleep(delays[attempt])


def _atomic_json(path: Path, value: dict) -> None:
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.new")
    operation = "state_write"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        operation = "state_replace"
        # Windows readers and antivirus may briefly open the destination
        # without FILE_SHARE_DELETE. Keep the complete old JSON visible and
        # retry only these transient sharing/access errors for at most 1.55 s.
        replace_with_retry(temporary, path)
    except OSError as exc:
        # Do not persist a raw exception, which can contain a private path.
        # Explicit safe context distinguishes state persistence from assets.
        exc.setup_file = path.name
        exc.setup_operation = operation
        raise
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass

def _read_json(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None
