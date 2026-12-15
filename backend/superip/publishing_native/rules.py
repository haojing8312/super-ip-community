"""Versioned creator contracts with signed, atomic local activation and rollback.

Only data is updated. Signature algorithms and executable bridges remain reviewed
client code. An active batch pins one immutable rule snapshot.
"""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .. import __version__
from ..browser_publish_platforms import BrowserPublishError
from ..update_trust import PUBLIC_KEYS, canonical, version_tuple


from .defaults import BUILTIN


def validate_rules(envelope, *, keys=None, now=None, allow_expired=False):
    try:
        if set(envelope) != {"manifest", "key_id", "signature"}:
            raise ValueError()
        value = envelope["manifest"]
        key = (PUBLIC_KEYS if keys is None else keys)[envelope["key_id"]]
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key, validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(value))
        if set(value) != {"kind", "schema", "revision", "minimum_client", "issued_at", "expires_at", "platforms"} or value["kind"] != "superip-publishing-rules" or value["schema"] != 1:
            raise ValueError()
        if type(value["revision"]) is not int or value["revision"] < 2 or version_tuple(value["minimum_client"]) > version_tuple(__version__):
            raise ValueError()
        issued = datetime.fromisoformat(value["issued_at"].replace("Z", "+00:00"))
        expires = datetime.fromisoformat(value["expires_at"].replace("Z", "+00:00"))
        current_time = now or datetime.now(timezone.utc)
        if issued.tzinfo is None or expires.tzinfo is None or not issued < expires or issued > current_time or (not allow_expired and current_time >= expires):
            raise ValueError()
        if set(value["platforms"]) != set(BUILTIN["platforms"]):
            raise ValueError()
        for platform, rule in value["platforms"].items():
            base = BUILTIN["platforms"][platform]
            if set(rule) != set(base) or rule["request_export"] != base["request_export"]:
                raise ValueError()
            if type(rule["request_module"]) is not int or not 1 <= rule["request_module"] <= 999999999:
                raise ValueError()
            if platform == "xhs" and (type(rule["permit_module"]) is not int or not 1 <= rule["permit_module"] <= 999999999):
                raise ValueError()
            allowed = {base["submit_path"]}
            if platform == "wxSph":
                allowed.add("/cgi-bin/mmfinderassistant-bin/post/post_create")
            if rule["submit_path"] not in allowed or type(rule["chunk_bytes"]) is not int or not 1024 * 1024 <= rule["chunk_bytes"] <= 64 * 1024 * 1024:
                raise ValueError()
        return deepcopy(value)
    except Exception:
        raise BrowserPublishError("publishing_rules_invalid", "发布更新校验失败，原有配置已保留") from None


class RulesRepository:
    def __init__(self, root, *, keys=None):
        self.root, self.keys = Path(root), keys
        self.lock = threading.RLock()

    def snapshot(self):
        with self.lock:
            path = self.root / "active.json"
            if not path.exists():
                return deepcopy(BUILTIN)
            try:
                value = json.loads(path.read_text("utf-8"))
            except (ValueError, OSError):
                raise BrowserPublishError("publishing_rules_invalid", "发布连接配置暂不可用，请检查平台连接更新或联系支持") from None
            # Expired/tampered active rules never silently fall back to stale code.
            return validate_rules(value, keys=self.keys)

    def activate(self, envelope):
        value = validate_rules(envelope, keys=self.keys)
        with self.lock:
            highest = 1
            # A newer signed update must be able to replace expired rules. Keep
            # the high-water mark even after an explicit local rollback.
            for archive in self.root.glob("revision-*.json"):
                previous = validate_rules(json.loads(archive.read_text("utf-8")), keys=self.keys, allow_expired=True)
                highest = max(highest, previous["revision"])
            if value["revision"] <= highest:
                raise BrowserPublishError("publishing_rules_older", "发布更新版本较旧，当前配置已保留")
            self.root.mkdir(parents=True, exist_ok=True)
            archive = self.root / f"revision-{value['revision']}.json"
            serialized = json.dumps(envelope, ensure_ascii=False)
            if archive.exists() and archive.read_text("utf-8") != serialized:
                raise BrowserPublishError("publishing_rules_conflict", "发布更新版本冲突，当前配置已保留")
            if not archive.exists():
                archive.write_text(serialized, encoding="utf-8")
            temporary = self.root / f"active-{uuid.uuid4().hex}.tmp"
            temporary.write_text(serialized, encoding="utf-8")
            os.replace(temporary, self.root / "active.json")
        return value["revision"]

    def rollback(self, revision):
        # Explicit operator action, not an automatic downgrade from the network.
        if type(revision) is not int or revision < 1:
            raise ValueError("invalid revision")
        with self.lock:
            if revision == 1:
                active = self.root / "active.json"
                if active.exists():
                    os.replace(active, self.root / f"deactivated-{uuid.uuid4().hex}.json")
                return
            envelope = json.loads((self.root / f"revision-{revision}.json").read_text("utf-8"))
            validate_rules(envelope, keys=self.keys)
            temporary = self.root / f"active-{uuid.uuid4().hex}.tmp"
            temporary.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, self.root / "active.json")
