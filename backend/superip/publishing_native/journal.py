"""Account/media-bound encrypted checkpoints, isolated from public task JSON."""
from __future__ import annotations

import hashlib
import json
import time

from ..browser_publish_accounts import BrowserSessionProtector
from ..browser_publish_platforms import BrowserPublishError
from ..session_secrets import SessionCodec


class UploadJournal:
    def __init__(self, store, *, codec=None):
        self.store = store
        self.codec = codec or SessionCodec(BrowserSessionProtector())
        with store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS publishing_upload_checkpoints ("
                       "id TEXT PRIMARY KEY,user_id TEXT NOT NULL,secret TEXT NOT NULL,updated REAL NOT NULL)")

    @staticmethod
    def key(user_id, platform, uid, file_sha256, purpose, revision):
        return hashlib.sha256(json.dumps([str(user_id), platform, str(uid), file_sha256, purpose, revision],
                                        separators=(",", ":")).encode()).hexdigest()

    def load(self, user_id, key):
        row = self.store.one("SELECT secret FROM publishing_upload_checkpoints WHERE id=? AND user_id=?", (key, user_id))
        if not row:
            return {}
        value, legacy = self.codec.decode(row["secret"])
        if legacy:
            raise BrowserPublishError("upload_checkpoint_invalid", "无法读取上传进度，请重新准备此账号")
        return value

    def save(self, user_id, key, value):
        secret = self.codec.encode(value)
        with self.store.transaction() as db:
            db.execute("INSERT INTO publishing_upload_checkpoints(id,user_id,secret,updated) VALUES(?,?,?,?) "
                       "ON CONFLICT(id) DO UPDATE SET secret=excluded.secret,updated=excluded.updated WHERE user_id=excluded.user_id",
                       (key, user_id, secret, time.time()))
