"""Local project records. No tenant sessions, remote sync or billing tables."""

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import win32crypt

SERVICES = {
    "runninghub": ("RunningHub", "IndexTTS2 配音 · 需参考音频"),
    "workbuddy": ("超级 IP API", "WorkBuddy 资源站 · 声音克隆、普通配音和口型合成"),
    "aihotbear": ("火爆熊", "普通配音 · 需本人账户下的声音 ID"),
    "volcengine": ("火山语音", "极速转写 · 需单独开通识别资源"),
    "mixtoken": ("MixToken", "口播形象图片"),
}
CHANNELS = ("codebuddy", "codex")


class Notice(Exception):
    """Safe for displaying without logging the source exception."""


def seal(text):
    return win32crypt.CryptProtectData(text.encode(), None, b"sip-community-v1", None, None, 1)


def unseal(blob):
    try:
        return win32crypt.CryptUnprotectData(blob, b"sip-community-v1", None, None, 1)[1].decode()
    except Exception:
        raise Notice("无法解密，请使用原 Windows 用户打开。") from None


def data_home():
    path = Path(os.getenv("SIP_COMMUNITY_HOME", "E:/super-ip-community-data"))
    if not path.is_absolute() or path.drive.upper() != "E:" or path.resolve().drive.upper() != "E:":
        raise Notice("社区版数据目录必须位于 E 盘。")
    return path.resolve()


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS direct_services(service TEXT PRIMARY KEY,revision TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS connections(service TEXT PRIMARY KEY, revision TEXT, value BLOB);
                CREATE TABLE IF NOT EXISTS settings(channel TEXT PRIMARY KEY, model TEXT, selected INTEGER);
                CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT, channel TEXT, revision TEXT,
                    state TEXT, context BLOB, handle TEXT, link BLOB, created TEXT DEFAULT CURRENT_TIMESTAMP);
            """)

    @contextmanager
    def db(self):
        con = sqlite3.connect(self.root / "workbench.sqlite", timeout=5)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def select(self, channel, model):
        if (
            channel not in CHANNELS
            or len(model) > 150
            or any(c.isspace() for c in model)
            or model.startswith("-")
        ):
            raise Notice("请检查 AI 渠道和模型名称。")
        with self.db() as db:
            db.execute("UPDATE settings SET selected=0")
            db.execute("INSERT OR REPLACE INTO settings VALUES(?,?,1)", (channel, model))

    def settings(self):
        with self.db() as db:
            rows = db.execute("SELECT * FROM settings").fetchall()
        return next((r["channel"] for r in rows if r["selected"]), CHANNELS[0]), {
            r["channel"]: r["model"] for r in rows
        }

    def put(self, service, key):
        if service == "workbuddy":
            from .workbuddy import validate_key

            validate_key(key)
        elif key and key.startswith("wb_"):
            raise Notice("请把资源站密钥填写到超级 IP API。")
        if (
            service not in SERVICES
            or not key
            or len(key) > 4096
            or set(key) == {"*"}
            or not key.isascii()
            or not key.isprintable()
            or " " in key
        ):
            raise Notice("请输入有效的 API Key，不要输入掩码或空格。")
        with self.db() as db:
            record = db.execute("SELECT * FROM connections WHERE service=?", (service,)).fetchone()
            if record and unseal(record["value"]) == key:
                return
            revision = uuid4().hex
            db.execute("INSERT OR REPLACE INTO connections VALUES(?,?,?)", (service, revision, seal(key)))
            db.execute("UPDATE direct_services SET revision=? WHERE service=?", (revision, service))

    def remove(self, service):
        with self.db() as db:
            db.execute("DELETE FROM connections WHERE service=?", (service,))
            db.execute("DELETE FROM direct_services WHERE service=?", (service,))

    def route(self, service):
        """Read both revisions and the user's explicit preference in one snapshot."""
        with self.db() as db:
            rows = db.execute(
                """SELECT c.service,c.revision,d.revision AS direct FROM connections c
              LEFT JOIN direct_services d ON c.service=d.service AND c.revision=d.revision
              WHERE c.service IN (?, 'workbuddy')""",
                (service,),
            ).fetchall()
        result = {r["service"]: r["revision"] for r in rows}
        if service != "workbuddy" and "workbuddy" in result and not any(r["direct"] for r in rows):
            return "workbuddy", result["workbuddy"]
        return service, result.get(service)

    def direct(self, service, revision, enabled):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if (
                service not in SERVICES
                or service == "workbuddy"
                or not db.execute(
                    "SELECT 1 FROM connections WHERE service=? AND revision=?", (service, revision)
                ).fetchone()
            ):
                raise Notice("请先保存对应的第三方密钥。")
            db.execute("DELETE FROM direct_services WHERE service=?", (service,))
            if enabled:
                db.execute("INSERT INTO direct_services VALUES(?,?)", (service, revision))

    def overrides(self):
        with self.db() as db:
            return {
                r[0]
                for r in db.execute(
                    "SELECT service FROM direct_services JOIN connections USING(service,revision)"
                )
            }

    def revision(self, service):
        with self.db() as db:
            row = db.execute("SELECT revision FROM connections WHERE service=?", (service,)).fetchone()
        return row[0] if row else None

    def secret(self, service, revision):
        with self.db() as db:
            row = db.execute(
                "SELECT value FROM connections WHERE service=? AND revision=?", (service, revision)
            ).fetchone()
        if not row:
            raise Notice("原连接已更换或移除。为避免跨账号调用，请到原服务核对任务。")
        return unseal(row[0])

    def create(self, kind, channel, context, revision=None):
        uid = uuid4().hex
        with self.db() as db:
            db.execute(
                "INSERT INTO jobs(id,kind,channel,revision,state,context) VALUES(?,?,?,?,?,?)",
                (uid, kind, channel, revision, "ready", seal(json.dumps(context, ensure_ascii=False))),
            )
        return uid

    def history(self):
        with self.db() as db:
            return db.execute(
                "SELECT id,kind,channel,state,created,handle FROM jobs ORDER BY rowid DESC"
            ).fetchall()

    def job(self, uid):
        with self.db() as db:
            row = dict(db.execute("SELECT * FROM jobs WHERE id=?", (uid,)).fetchone())
        row["context"] = json.loads(unseal(row["context"]))
        if row["link"]:
            row["link"] = unseal(row["link"])
        return row

    def move(self, uid, old, new, handle=None, link=None):
        with self.db() as db:
            changed = db.execute(
                """UPDATE jobs SET state=?,handle=COALESCE(?,handle),link=COALESCE(?,link)
                                    WHERE id=? AND state=?""",
                (new, handle, seal(link) if link else None, uid, old),
            )
            if not changed.rowcount:
                raise Notice("任务状态已变化，请刷新记录。")

    def folder(self, uid):
        if len(uid) != 32 or not uid.isalnum():
            raise Notice("无效任务。")
        p = self.root / "works" / uid
        p.mkdir(parents=True, exist_ok=True)
        return p
