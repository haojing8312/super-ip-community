"""Attempt-specific results prevent delayed helpers altering newer upgrades."""
import hashlib
import json
import os
import uuid


# A one-file helper can spend tens of seconds unpacking before Python starts.
# This limit covers startup only; the mapped window supervises installation.
HELPER_STARTUP_TIMEOUT = 120
INSTALL_REQUEST_TIMEOUT = HELPER_STARTUP_TIMEOUT + 120


def result_file(root, handoff_id=None):
    if handoff_id:
        digest = hashlib.sha256(handoff_id.encode("utf-8")).hexdigest()
        return root / f"result-{digest}.json"
    return root / "result.json"


def read_result(root):
    try:
        request = json.loads((root / "install.json").read_text(encoding="utf-8"))
        handoff_id = request.get("handoff_id")
    except FileNotFoundError:
        handoff_id = None
    return json.loads(result_file(root, handoff_id).read_text(encoding="utf-8"))


def write_result(root, status, version, message, *, handoff_id=None):
    path = result_file(root, handoff_id)
    temporary = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    value = {"status": status, "version": version, "message": message}
    if handoff_id:
        value["handoff_id"] = handoff_id
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)
