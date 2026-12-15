"""Account-bound persistent profiles shared by native reading and publishing.

Only opaque profile identities cross the UI boundary. Existing publishing IDs
remain the identity of historical tasks; directory names never contain cookies.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from .browser_publish_platforms import BrowserPublishError


PLATFORMS = {'douyin', 'xhs', 'wxSph', 'bilibili', 'kuaishou', 'webpage'}


def platform_key(value):
    value = {'xiaohongshu': 'xhs', 'wechat_channels': 'wxSph'}.get(value, value)
    if value not in PLATFORMS:
        raise BrowserPublishError('unknown_platform', '请选择支持的平台')
    return value


class BrowserProfiles:
    def __init__(self, store, root):
        self.store, self.root = store, Path(root).resolve()
        with store.transaction() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS native_browser_profiles (
                    id TEXT PRIMARY KEY,user_id TEXT NOT NULL,platform TEXT NOT NULL,
                    legacy INTEGER NOT NULL DEFAULT 0,initialized INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS native_browser_bindings (
                    user_id TEXT NOT NULL,platform TEXT NOT NULL,account_id TEXT NOT NULL,
                    uid TEXT NOT NULL,profile_id TEXT NOT NULL,
                    PRIMARY KEY(user_id,platform,account_id),UNIQUE(profile_id));
                CREATE TABLE IF NOT EXISTS native_browser_defaults (
                    user_id TEXT NOT NULL,platform TEXT NOT NULL,profile_id TEXT NOT NULL,
                    PRIMARY KEY(user_id,platform));
            ''')

    def _profile(self, db, owner, identifier):
        row = db.execute('SELECT * FROM native_browser_profiles WHERE id=? AND user_id=?',
                         (identifier, str(owner))).fetchone()
        if not row:
            raise BrowserPublishError('account_not_found', '浏览器账号资料不存在')
        return dict(row)

    def get(self, owner, identifier):
        with self.store.transaction() as db:
            return self._profile(db, owner, identifier)

    def _new(self, db, owner, platform, legacy=False):
        identifier = uuid.uuid4().hex
        db.execute('INSERT INTO native_browser_profiles VALUES(?,?,?,?,0)',
                   (identifier, str(owner), platform, int(legacy)))
        return self._profile(db, owner, identifier)

    def for_reading(self, owner, platform, account_id=None):
        platform = platform_key(platform)
        with self.store.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            if account_id:
                bound = db.execute('SELECT profile_id FROM native_browser_bindings WHERE user_id=? AND platform=? AND account_id=?',
                                   (str(owner), platform, account_id)).fetchone()
                if not bound:
                    raise BrowserPublishError('platform_login_required', '请先在工作台连接这个平台账号')
                profile = self._profile(db, owner, bound['profile_id'])
                if profile['initialized'] < 2:
                    raise BrowserPublishError('platform_login_required', '请先核验这个平台账号的登录')
                return profile
            selected = db.execute('SELECT profile_id FROM native_browser_defaults WHERE user_id=? AND platform=?',
                                  (str(owner), platform)).fetchone()
            if selected:
                return self._profile(db, owner, selected['profile_id'])
            profile = self._new(db, owner, platform, legacy=platform in {'douyin', 'xhs'})
            db.execute('INSERT INTO native_browser_defaults VALUES(?,?,?)', (str(owner), platform, profile['id']))
            return profile

    def for_radar(self,owner,platform):
        platform=platform_key(platform)
        with self.store.transaction() as db:
            rows=db.execute("""SELECT p.*,d.profile_id AS preferred FROM native_browser_profiles p
                JOIN native_browser_bindings b ON p.id=b.profile_id AND p.platform=b.platform AND p.user_id=b.user_id
                JOIN publishing_browser_accounts a ON a.id=b.account_id AND a.uid=b.uid AND a.platform=p.platform AND a.user_id=p.user_id
                LEFT JOIN native_browser_defaults d ON d.user_id=p.user_id AND d.platform=p.platform AND d.profile_id=p.id
                WHERE p.user_id=? AND p.platform=? AND p.initialized>=1 ORDER BY preferred IS NULL""",(str(owner),platform)).fetchall()
        if len(rows)==1 or (rows and rows[0]['preferred']):
            return dict(rows[0])
        if rows:
            raise BrowserPublishError('account_required','请先在对标分析选择用于读取的平台账号。')
        return self.for_reading(owner,platform)

    def for_account(self, owner, account_id):
        with self.store.transaction() as db:
            row = db.execute('SELECT platform,uid FROM publishing_browser_accounts WHERE user_id=? AND id=?',
                             (str(owner), account_id)).fetchone()
            if not row:
                raise BrowserPublishError('account_not_found', '发布账号不存在，请先授权登录')
            bound = db.execute('SELECT profile_id FROM native_browser_bindings WHERE user_id=? AND platform=? AND account_id=?',
                               (str(owner), row['platform'], account_id)).fetchone()
            if bound:
                return self._profile(db, owner, bound['profile_id'])
            # Reserving an isolated directory does not certify current login.
            db.execute('BEGIN IMMEDIATE')
            profile = self._new(db, owner, platform_key(row['platform']))
            db.execute('INSERT INTO native_browser_bindings VALUES(?,?,?,?,?)',
                       (str(owner), row['platform'], account_id, row['uid'], profile['id']))
            return profile

    def new_login(self, owner, platform):
        with self.store.transaction() as db:
            return self._new(db, owner, platform_key(platform))

    def initialized(self, owner, identifier):
        with self.store.transaction() as db:
            self._profile(db, owner, identifier)
            db.execute('UPDATE native_browser_profiles SET initialized=1 WHERE id=? AND user_id=? AND initialized=0', (identifier, str(owner)))

    def bind_verified(self, owner, identifier, account_id, uid):
        """Bind only after caller checks the live creator identity, never nickname."""
        with self.store.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            profile = self._profile(db, owner, identifier)
            account = db.execute('SELECT platform,uid FROM publishing_browser_accounts WHERE user_id=? AND id=?',
                                 (str(owner), account_id)).fetchone()
            if not account or account['platform'] != profile['platform'] or account['uid'] != str(uid):
                raise BrowserPublishError('account_mismatch', '当前登录账号与任务账号不一致，请登录原账号')
            occupied = db.execute('SELECT account_id,uid FROM native_browser_bindings WHERE profile_id=?', (identifier,)).fetchone()
            if occupied and (occupied['account_id'] != account_id or occupied['uid'] != str(uid)):
                raise BrowserPublishError('account_mismatch', '这个浏览器资料属于其他账号，请使用独立账号登录')
            previous = db.execute('SELECT profile_id FROM native_browser_bindings WHERE user_id=? AND platform=? AND account_id=?',
                                  (str(owner), profile['platform'], account_id)).fetchone()
            if previous and previous['profile_id'] != identifier:
                # Rebinding an active profile must be coordinated by the session
                # service, not by quietly replacing another profile's cookies.
                raise BrowserPublishError('account_profile_exists', '该账号已有浏览器资料，请在原账号页面重新登录')
            db.execute('INSERT OR IGNORE INTO native_browser_bindings VALUES(?,?,?,?,?)',
                       (str(owner), profile['platform'], account_id, str(uid), identifier))
            db.execute('UPDATE native_browser_profiles SET initialized=2 WHERE id=?', (identifier,))
            default = db.execute('SELECT p.initialized FROM native_browser_defaults d JOIN native_browser_profiles p ON p.id=d.profile_id WHERE d.user_id=? AND d.platform=?',
                                 (str(owner), profile['platform'])).fetchone()
            if not default or default['initialized'] < 2:
                db.execute('INSERT INTO native_browser_defaults VALUES(?,?,?) ON CONFLICT(user_id,platform) DO UPDATE SET profile_id=excluded.profile_id',
                           (str(owner), profile['platform'], identifier))

    def select(self, owner, platform, account_id):
        profile = self.for_reading(owner, platform, account_id)
        with self.store.transaction() as db:
            db.execute('INSERT INTO native_browser_defaults VALUES(?,?,?) ON CONFLICT(user_id,platform) DO UPDATE SET profile_id=excluded.profile_id',
                       (str(owner), platform_key(platform), profile['id']))
        return profile

    def relative_directory(self, owner, identifier):
        profile = self.get(owner, identifier)
        scope = hashlib.sha256(str(owner).encode()).hexdigest()[:32]
        if profile['legacy']:
            name = 'xiaohongshu' if profile['platform'] == 'xhs' else profile['platform']
            relative = Path('platform-browser') / scope / name
        else:
            relative = Path('platform-browser') / scope / 'accounts' / identifier
        resolved = (self.root / relative).resolve()
        if not resolved.is_relative_to(self.root):
            raise BrowserPublishError('invalid_profile', '浏览器资料目录不可用')
        return relative.as_posix()

    def identity_hash(self, owner, identifier):
        self.get(owner, identifier)
        with self.store.transaction() as db:
            row=db.execute('SELECT uid FROM native_browser_bindings WHERE user_id=? AND profile_id=?',(str(owner),identifier)).fetchone()
        return hashlib.sha256(str(row['uid']).encode()).hexdigest() if row else None

    def accounts(self, owner, platform):
        with self.store.transaction() as db:
            return [dict(r) for r in db.execute('SELECT b.account_id,b.profile_id,b.uid,p.initialized FROM native_browser_bindings b JOIN native_browser_profiles p ON p.id=b.profile_id WHERE b.user_id=? AND b.platform=?',
                                              (str(owner), platform_key(platform)))]
