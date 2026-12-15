"""Account-owned observations from a user-initiated native creator window."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from heapq import nlargest
import json
import re
import time
from threading import RLock
from urllib.parse import urlsplit, parse_qs
from uuid import uuid4

from pydantic import Field
from .ip_profile import StrictInput
from . import account_tracking, follower_analytics
from .browser_publish_platforms import BrowserPublishError
from .creator_list_reader import channel_work_id
from .douyin_account_reader import LABELS, normalize, safe_douyin_cover


from .manual_publishing_models import NAMES as PLATFORM_NAMES
WORK_NAMES = {'douyin': '作品', 'xhs': '笔记', 'bilibili':'稿件', 'wxSph':'视频', 'kuaishou':'作品'}
WORK_IDS = {key: re.compile(r'[A-Za-z0-9_-]{1,128}') for key in WORK_NAMES}
WORK_IDS['douyin'] = re.compile(r'[0-9]{1,32}')


def _image_url(platform, value):
    if platform == 'douyin':
        return safe_douyin_cover(value)
    if platform != 'xhs':
        return None
    if not isinstance(value,str) or len(value)>8000 or re.search(r'[\\\x00-\x20\x7f]',value):
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ''
        if (url.scheme == 'https' and url.username is None and url.password is None and
                url.port in (None,443) and (host == 'xhscdn.com' or host.endswith('.xhscdn.com'))):
            return value
    except ValueError:
        pass
    return None


def _normalize_work(platform, row):
    data = row.model_dump()
    label = '吸粉量' if '吸粉量' in row.metrics else None
    if platform == 'xhs':
        labels = [k for k in row.metrics if re.fullmatch(r'(笔记涨粉|涨粉|新增关注)(人数|量|数)?',k)]
        if len(labels)==1:
            label=labels[0]
            data['metrics']['吸粉量']=row.metrics[label]
    work = normalize(data)
    if platform == 'bilibili':
        for label, key in (('投币','coin_count'),('弹幕','danmaku_count')):
            raw = row.metrics.get(label)
            if raw is not None:
                work['display'][key] = raw
                work['metrics'][key] = int(raw) if re.fullmatch('[0-9]{1,19}',raw) else None
    if label:
        work['follower_source_label']=label
    if platform != 'douyin':
        work['cover_url'] = _image_url(platform,row.cover_url)
        if work['published_at'] is None and isinstance(row.time,str):
            try:
                published = datetime.fromisoformat(row.time)
                if published.utcoffset() is not None:
                    work['published_at'] = published.astimezone(timezone.utc).isoformat()
                    work['publication_time_verified'] = row.publication_time_verified
            except (ValueError, OverflowError):
                pass
    return work


class Observation(StrictInput):
    id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,128}$')
    title: str = Field(max_length=3000)
    time: int | str | None = None
    publication_time_verified: bool = False
    status: str | None = Field(default=None, max_length=100)
    metrics: dict[str, str | None] = Field(max_length=32)
    cover_url: str | None = Field(default=None,max_length=8000)


class AccountEvent(StrictInput):
    job_id: str
    host_id: str
    token: str
    sequence: int = Field(ge=1)
    uid: str = Field(default='', max_length=256)
    nickname: str = Field(default='', max_length=200)
    account_followers: str | None = Field(default=None,max_length=32)
    avatar_url: str | None = Field(default=None, max_length=8000)
    rows: list[Observation] = Field(default_factory=list, max_length=500)
    total: int | None = Field(default=None, ge=0)
    end: bool = False
    empty: bool = False
    stopped: bool = False
    message: str = Field(default='', max_length=240)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def _sort_value(work, metric):
    if metric in {'follow_rate','follower_count'}:
        from .episode_reviews import measure
        return measure(work.get('metrics') or {},metric)
    exact = work.get('metrics', {}).get(metric)
    if type(exact) is int and exact >= 0:
        return exact
    display = work.get('display', {}).get(metric)
    if isinstance(display, str):
        abbreviated = re.fullmatch(r'([0-9]{1,12}(?:\.[0-9]{1,8})?)\s*([千万亿kmw])', display.strip().lower())
        if abbreviated:
            unit = {'千':1_000,'k':1_000,'万':10_000,'w':10_000,'m':1_000_000,'亿':100_000_000}[abbreviated[2]]
            return Decimal(abbreviated[1]) * unit
    return None


def _rankings(works):
    result = {}
    for metric in LABELS.values():
        scored = ((value, work['work_id'], work) for work in works
                  if (value := _sort_value(work, metric)) is not None)
        result[metric] = [entry[2] for entry in nlargest(5, scored, key=lambda entry: entry[:2])]
    return result


def _daily_changes(db, owner, platform, uid, now, days):
    first = now.date() - timedelta(days=days - 1)
    buckets = {}
    yesterday = {}
    for n in range(days):
        date = first + timedelta(days=n)
        day = date.isoformat()
        yesterday[day] = (date - timedelta(days=1)).isoformat()
        buckets[day] = {'date': day, 'metrics': dict.fromkeys(LABELS.values()),
                        'coverage': dict.fromkeys(LABELS.values(), 0)}

    rows = db.execute("""
        WITH snapshots AS (
          SELECT work,date(observed) AS day,json_extract(value,'$.metrics') AS metrics,
                 ROW_NUMBER() OVER (PARTITION BY work,date(observed) ORDER BY observed DESC,rowid DESC) AS n
          FROM creator_work_observations WHERE owner=? AND platform=? AND uid=? AND observed>=? AND observed<=?
        )
        SELECT work,day,metrics FROM snapshots WHERE n=1 ORDER BY work,day
    """, (owner,platform,uid,(first-timedelta(days=1)).isoformat(),now.isoformat()))
    previous_work, previous_day, previous_values = None, None, {}
    for row in rows:
        work, day = row['work'], row['day']
        values = json.loads(row['metrics'] or '{}')
        if day in buckets and previous_work == work and previous_day == yesterday[day]:
            bucket = buckets[day]
            for metric in LABELS.values():
                before, after = previous_values.get(metric), values.get(metric)
                if type(before) is int and type(after) is int:
                    bucket['coverage'][metric] += 1
                    bucket['metrics'][metric] = (bucket['metrics'][metric] or 0) + after - before
        previous_work, previous_day, previous_values = work, day, values
    return {'start':first.isoformat(),'end':now.date().isoformat(),'timezone':'UTC','points':list(buckets.values())}


def publication_work_id(pub, platform):
    work = str(pub.get('work_id') or '')
    if work and platform == "wxSph":
        return channel_work_id(work)
    if not work:
        try:
            url = urlsplit(pub.get('work_url') or '')
            if platform == 'douyin':
                domains = {'www.douyin.com','douyin.com'}
                pattern = r'/video/([0-9]{1,32})/?'
            elif platform == 'bilibili':
                domains = {'www.bilibili.com','bilibili.com'}
                pattern = r'/video/(BV[A-Za-z0-9]+|[0-9]+)/?'
            elif platform == 'kuaishou':
                domains = {'www.kuaishou.com','kuaishou.com'}
                pattern = r'/short-video/([A-Za-z0-9_-]{1,128})/?'
            elif platform == 'wxSph':
                ids = [channel_work_id(v) for v in parse_qs(url.query).get('objectId', [])]
                if (url.scheme=='https' and url.netloc=='channels.weixin.qq.com'
                        and url.path=='/platform/post/detail' and len(ids)==1 and WORK_IDS[platform].fullmatch(ids[0])):
                    return ids[0]
                return ''
            else:
                domains = {'www.xiaohongshu.com','xiaohongshu.com'}
                pattern = r'/(?:explore|discovery/item)/([A-Za-z0-9_-]{1,128})/?'
            match = re.fullmatch(pattern,url.path)
            if url.scheme=='https' and url.netloc in domains and match:
                work = match[1]
        except ValueError:
            pass
    return work


def _attach_local_content(db, owner, platform, account_id, displayed, uid=None):
    if not account_id or not displayed:
        return
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='content_center_publications'").fetchone():
        return
    handles = {work['work_id'] for work in displayed}
    links = {}
    for row in db.execute("""
        SELECT p.content_id,p.value,json_extract(c.value,'$.cover_url') AS local_cover
        FROM content_center_publications p LEFT JOIN content_center_items c ON c.user_id=p.user_id AND c.id=p.content_id
        WHERE p.user_id=? AND json_extract(p.value,'$.platform') IN (?,?) AND json_extract(p.value,'$.account_id')=?
    """, (owner,platform,"KWAI" if platform=="kuaishou" else platform,account_id)):
        pub = json.loads(row['value'])
        work = publication_work_id(pub,platform)
        if work not in handles:
            continue
        covers = links.setdefault(work,{}).setdefault(row['content_id'],set())
        for path in (pub.get('cover_url'),row['local_cover']):
            if isinstance(path,str) and re.fullmatch(
                r'/api/(?:content-center/covers/[\w:-]+|manual-publishing/plans/[\w:-]+/targets/[\w:-]+/cover)',path):
                covers.add(path)
                break
    for work in displayed:
        choices = links.get(work['work_id'],{})
        if len(choices)==1:
            work['content_id'], covers = next(iter(choices.items()))
            if len(covers)==1:
                work['cover_url'] = next(iter(covers))


    if uid and db.execute("SELECT 1 FROM sqlite_master WHERE name='episode_content_links'").fetchone():
        manual = dict(db.execute("SELECT work,content FROM episode_content_links WHERE owner=? AND platform=? AND uid=?", (owner,platform,uid)))
        for work in displayed:
            if work['work_id'] in manual:
                work['content_id'] = manual[work['work_id']]

def _create_analytics_tables(db):
    # The original four tables held Douyin data exclusively. Preserve rowids
    # for ties in observation times and preserve the old run identifiers.
    db.execute('BEGIN IMMEDIATE')
    db.execute("""CREATE TABLE IF NOT EXISTS creator_account_bindings(
        owner TEXT, profile TEXT, uid TEXT NOT NULL, platform TEXT NOT NULL DEFAULT 'douyin',
        PRIMARY KEY(owner,profile))""")
    db.execute("""CREATE TABLE IF NOT EXISTS creator_sync_runs(
        id TEXT PRIMARY KEY,owner TEXT,profile TEXT,state TEXT,n INTEGER,total INTEGER,
        message TEXT,updated TEXT,platform TEXT NOT NULL DEFAULT 'douyin')""")
    for table in ('creator_account_bindings', 'creator_sync_runs'):
        fields = {r['name'] for r in db.execute(f'PRAGMA table_info({table})')}
        if 'platform' not in fields:
            db.execute(f"ALTER TABLE {table} ADD COLUMN platform TEXT NOT NULL DEFAULT 'douyin'")
    tables = (
        ('creator_account_details', 'owner,uid,display_name,avatar_url', 'owner,platform,uid'),
        ('creator_work_observations', 'owner,uid,work,run,observed,value', 'owner,platform,uid,work,run'),
    )
    for table, columns, primary_key in tables:
        fields = {r['name'] for r in db.execute(f'PRAGMA table_info({table})')}
        if 'platform' in fields:
            continue
        if fields:
            db.execute(f'ALTER TABLE {table} RENAME TO {table}_douyin_v1')
        definitions = ', '.join(f'{name} TEXT' for name in columns.split(','))
        db.execute(f"CREATE TABLE {table}({definitions},platform TEXT NOT NULL DEFAULT 'douyin',PRIMARY KEY({primary_key}))")
        if fields:
            db.execute(f"INSERT INTO {table}(rowid,{columns},platform) SELECT rowid,{columns},'douyin' FROM {table}_douyin_v1")
            db.execute(f'DROP TABLE {table}_douyin_v1')
    db.execute('CREATE INDEX IF NOT EXISTS creator_runs_profile ON creator_sync_runs(owner,profile,updated)')
    db.execute('CREATE INDEX IF NOT EXISTS creator_work_history ON creator_work_observations(owner,platform,uid,work,observed)')


class AccountAnalytics:
    def __init__(self, browser):
        self.browser = browser
        self.store = browser.store
        self.lock = RLock()
        self.active = None
        self.next_check = 0
        self.check_owner = None
        with self.store.transaction() as db:
            _create_analytics_tables(db)
            account_tracking.install(db)
            follower_analytics.install(db)
            for row in db.execute("SELECT owner,profile AS profile_id FROM creator_tracking_accounts WHERE active_run<>''").fetchall():
                account_tracking.result(db,row,datetime.now(timezone.utc),'上次跟踪中断，工作台将自动重试。')
            db.execute("UPDATE creator_sync_runs SET state='partial',message='上次同步中断，可重新同步' WHERE state='reading'")

    def _finish(self, state, message):
        task = self.active
        if task:
            with self.store.transaction() as db:
                db.execute("UPDATE creator_sync_runs SET state=?,message=?,updated=? WHERE id=?",
                           (state, message, stamp(), task['job_id']))
                if task.get('automatic'):
                    account_tracking.result(db,task,datetime.now(timezone.utc),message)
            self.browser.sessions.release(task['profile_id'], task['token'])
            self.active = None

    def _check(self):
        task = self.active
        if task:
            try:
                self.browser.sessions.assert_lease(task['owner'], task['profile_id'], task['token'])
            except BrowserPublishError:
                self._finish('partial', '工作台连接发生变化，可以重新同步')
                return
            if task.get('automatic') and time.monotonic() > task['progress_deadline']:
                self._finish('partial','本次读取等待超时，已保留读到的作品，稍后会自动重试。')

    def start(self, owner, profile, label, *, automatic=False):
        platform = profile['platform']
        if platform not in PLATFORM_NAMES:
            raise BrowserPublishError('unknown_platform','请选择支持账号分析的平台')
        with self.lock:
            self._check()
            if self.active:
                if self.active['owner'] == owner and self.active['profile_id'] == profile['id']:
                    return self.active['job_id']
                raise BrowserPublishError('analytics_busy', '另一个账号正在同步，请完成后再试')
            pid = profile['id']
            directory = self.browser.sessions.profiles.relative_directory(owner,pid)
            expected = self.browser.sessions.profiles.identity_hash(owner,pid)
            bound = self.store.one('SELECT uid FROM creator_account_bindings WHERE owner=? AND platform=? AND profile=?',
                                   (owner,platform,pid))
            token = self.browser.sessions.reserve(owner,pid,'account_analytics_window')
            job_id = str(uuid4())
            try:
                with self.store.transaction() as db:
                    db.execute('INSERT INTO creator_sync_runs(id,owner,profile,state,n,total,message,updated,platform) VALUES(?,?,?,?,?,?,?,?,?)',
                               (job_id,owner,pid,'reading',0,None,'正在后台跟踪作品' if automatic else f'请在{PLATFORM_NAMES[platform]}窗口确认账号并开始同步',stamp(),platform))
                    if automatic:
                        db.execute("""INSERT INTO creator_tracking_accounts(owner,profile,next_scan,retry_after,changed,enabled_at,active_run)
                            VALUES(?,?,?,?,?,?,?) ON CONFLICT(owner,profile) DO UPDATE SET active_run=excluded.active_run""",
                            (owner,pid,stamp(),stamp(),stamp(),stamp(),job_id))
                self.active = dict(job_id=job_id, token=token, host_id=self.browser.sessions.host_id,
                                   owner=owner, profile_id=pid, platform=platform, directory=directory,label=label,
                                   expected_hash=expected,uid=bound['uid'] if bound else '',
                                   sequence=0,seen=set(),automatic=automatic,progress_deadline=time.monotonic()+150)
            except Exception:
                self.browser.sessions.release(pid,token)
                raise
            return job_id

    def command(self, owner, host_id, *, idle=False):
        with self.lock:
            self._check()
            if idle and (self.browser.sessions.host_id!=host_id or self.browser.sessions.owner!=owner):
                return None
            if idle and not self.active and (self.check_owner!=owner or time.monotonic()>=self.next_check):
                self.check_owner,self.next_check=owner,time.monotonic()+30
                with self.store.transaction() as db:
                    profiles=account_tracking.due(db,owner,datetime.now(timezone.utc))
                for profile in profiles:
                    try:
                        self.start(owner,profile,profile['label'],automatic=True)
                        break
                    except BrowserPublishError as exc:
                        if exc.code=='browser_desktop_required':
                            continue
                        notice=('账号页面正在使用，完成当前操作后工作台会再试。'
                                if exc.code in {'browser_account_busy','browser_account_in_use'} else exc.message)
                        with self.store.transaction() as db:
                            account_tracking.result(db,{'owner':owner,'profile_id':profile['id']},datetime.now(timezone.utc),notice)
            task = self.active
            if task and task['owner']==owner and task['host_id']==host_id:
                return {k:v for k,v in task.items() if k not in {'seen','progress_deadline'}}

    def stop(self,owner,pid,platform='douyin'):
        with self.lock:
            if self.active and self.active['owner']==owner and self.active['profile_id']==pid and self.active['platform']==platform:
                self._finish('partial',f'同步已停止，已读取的{WORK_NAMES[platform]}已保留')

    def receive(self, owner, event):
        from hashlib import sha256
        from hmac import compare_digest
        with self.lock:
            self._check()
            task = self.active
            if (not task or task['owner']!=owner or task['host_id']!=event.host_id or
                    task['job_id']!=event.job_id or not compare_digest(task['token'],event.token)):
                raise BrowserPublishError('analytics_expired','这次同步已结束')
            if event.sequence <= task['sequence']:
                return
            platform = task['platform']
            name = WORK_NAMES[platform]
            if event.sequence != task['sequence']+1:
                raise BrowserPublishError('analytics_sequence',f'{name}批次不连续，请重新同步')
            if event.stopped:
                self._finish('partial', event.message or f'同步已暂停，已读取的{name}已保留')
                return
            if (not event.uid.strip() or (task['uid'] and task['uid']!=event.uid) or
                    (task['expected_hash'] and task['expected_hash']!=sha256(event.uid.encode()).hexdigest())):
                mismatch = f'登录的{PLATFORM_NAMES[platform]}账号与所选账号不一致'
                self._finish('partial',mismatch)
                raise BrowserPublishError('account_mismatch',mismatch)
            observed = stamp()
            batch = {}
            for row in event.rows:
                if not WORK_IDS[platform].fullmatch(row.id):
                    self._finish('partial',f'{name}编号格式异常，已保留此前读取的{name}')
                    raise BrowserPublishError('invalid_work_id',f'{name}编号格式异常，请重新同步')
                if row.id not in task['seen'] and row.id not in batch:
                    batch[row.id] = _normalize_work(platform,row)
            seen = task['seen'] | batch.keys()
            if seen:
                complete = event.end and (event.total is None or len(seen)==event.total)
            else:
                complete = event.empty and (event.total==0 or (platform=='xhs' and event.total is None))
            at_end = complete or event.end
            state = 'complete' if complete else 'partial' if event.end else 'reading'
            message = (f'全部可见{name}已同步' if complete else
                       '已到列表末尾，读取数量与平台总数不同' if event.end else f'正在同步{name}')
            with self.store.transaction() as db:
                db.execute('INSERT OR IGNORE INTO creator_account_bindings(owner,profile,uid,platform) VALUES(?,?,?,?)',
                           (owner,task['profile_id'],event.uid,platform))
                follower_analytics.record(db,owner,platform,event.uid,event.job_id,observed,event.account_followers)
                db.execute("""INSERT INTO creator_account_details(owner,platform,uid,display_name,avatar_url)
                              VALUES(?,?,?,?,?) ON CONFLICT(owner,platform,uid) DO UPDATE SET
                              display_name=COALESCE(excluded.display_name,display_name),
                              avatar_url=COALESCE(excluded.avatar_url,avatar_url)""",
                           (owner,platform,event.uid,event.nickname.strip() or None,_image_url(platform,event.avatar_url)))
                db.executemany("""INSERT OR IGNORE INTO creator_work_observations(owner,platform,uid,work,run,observed,value)
                                  VALUES(?,?,?,?,?,?,?)""",
                               [(owner,platform,event.uid,k,event.job_id,observed,json.dumps(w,ensure_ascii=False)) for k,w in batch.items()])
                db.execute('UPDATE creator_sync_runs SET state=?,n=?,total=?,message=?,updated=? WHERE id=?',
                           (state,len(seen),event.total,message,observed,event.job_id))
                account_tracking.remember(db,owner,task['profile_id'],platform,event.uid,batch.values(),observed)
                if at_end:
                    account_tracking.result(db,task,datetime.fromisoformat(observed),'' if complete else message)
            task['progress_deadline']=time.monotonic()+150
            task.update(sequence=event.sequence,uid=event.uid,seen=seen)
            if at_end:
                self.browser.sessions.release(task['profile_id'],task['token'])
                self.active=None

    def tracking_alerts(self,owner):
        now=datetime.now(timezone.utc)
        items=[]
        with self.store.transaction() as db:
            for row in account_tracking.primary_profiles(account_tracking.accounts(db,owner,now)).values():
                state=account_tracking.status(db,owner,row,now)
                if state['notice'] or state['missed']:
                    items.append(dict(profile=row['id'],platform=row['platform'],label=row['label'],**state))
        return {'items':items}

    def summary(self,owner,pid,offset,days,account_id=None,order='published',q='',platform='douyin'):
        with self.lock:
            self._check()
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=days)
        with self.store.transaction() as db:
            profiles=account_tracking.accounts(db,owner,now)
            profile=next((row for row in profiles if row['id']==pid),None)
            tracking={'enabled':False}
            if profile:
                primary=account_tracking.primary_profiles(profiles)[platform,profile['uid']]
                tracking=account_tracking.status(db,owner,primary,now)
            run = db.execute("""SELECT state,n,total,message,updated FROM creator_sync_runs
                                WHERE owner=? AND platform=? AND profile=? ORDER BY rowid DESC LIMIT 1""",(owner,platform,pid)).fetchone()
            binding = db.execute('SELECT uid FROM creator_account_bindings WHERE owner=? AND platform=? AND profile=?',
                                 (owner,platform,pid)).fetchone()
            uid = binding['uid'] if binding else None
            followers = follower_analytics.trend(db,owner,platform,uid,now,days)
            details = db.execute("SELECT display_name,avatar_url FROM creator_account_details WHERE owner=? AND platform=? AND uid=?",
                                 (owner,platform,uid)).fetchone()
            account = {'display_name':details['display_name'] if details else None,
                       'avatar_url':_image_url(platform,details['avatar_url']) if details else None}
            works = []
            for row in db.execute("""
                WITH ranked AS (SELECT observed,value,ROW_NUMBER() OVER
                    (PARTITION BY work ORDER BY observed DESC,rowid DESC) AS rank
                    FROM creator_work_observations WHERE owner=? AND platform=? AND uid=? AND observed<=?)
                SELECT observed,value FROM ranked WHERE rank=1
            """,(owner,platform,uid,now.isoformat())):
                work = json.loads(row['value'])
                work.update(observed_at=row['observed'],cover_url=_image_url(platform,work.get('cover_url')))
                works.append(work)
            if uid and db.execute("SELECT 1 FROM sqlite_master WHERE name='episode_series'").fetchone():
                tags={r['work']:r for r in db.execute("SELECT work,series,version FROM episode_series WHERE owner=? AND platform=? AND uid=?",(owner,platform,uid))}
                for w in works:
                    tag=tags.get(w['work_id'])
                    if tag:w.update(series=tag['series'],series_version=tag['version'])
            rankings = _rankings(works)
            search = q.strip().casefold()
            matched = [w for w in works if search in w['title'].casefold()]
            followers['work_coverage']=sum(type(w.get('metrics',{}).get('follower_count')) is int for w in works)
            followers['rate_coverage']=sum(_sort_value(w,'follow_rate') is not None for w in works)
            if order in LABELS.values() or order in {'follower_count','follow_rate'}:
                def sort_key(work):
                    value = _sort_value(work,order)
                    return value is not None, value or 0, work['work_id']
            else:
                def sort_key(work):
                    return work.get('published_at') or '', work['work_id']
            matched.sort(key=sort_key,reverse=True)
            items = matched[offset:offset+50]
            displayed = {w['work_id']:w for group in [items,*rankings.values()] for w in group}
            _attach_local_content(db,owner,platform,account_id,list(displayed.values()),uid)
            trend = _daily_changes(db,owner,platform,uid,now,days)

            baselines = dict(db.execute("""
                WITH prior AS (SELECT work,json_extract(value,'$.metrics.play_count') AS plays,
                            ROW_NUMBER() OVER (PARTITION BY work ORDER BY observed DESC,rowid DESC) AS rank
                            FROM creator_work_observations WHERE owner=? AND platform=? AND uid=? AND observed BETWEEN ? AND ?)
                SELECT work,plays FROM prior WHERE rank=1
            """,(owner,platform,uid,(start-timedelta(days=1)).isoformat(),start.isoformat())))
            recent = (now-timedelta(days=1)).isoformat()
            deltas = []
            for work in works:
                before,after = baselines.get(work['work_id']),work.get('metrics',{}).get('play_count')
                if work['observed_at']>=recent and type(before) is int and type(after) is int:
                    deltas.append(after-before)
        return dict(followers=followers,tracking=tracking,run=dict(run) if run else None, account=account, items=items, count=len(works), matched_count=len(matched),
                    rankings=rankings, trend=trend, covered=len(deltas), play_growth=sum(deltas) if deltas else None, days=days)

    def history(self,owner,pid,work,platform='douyin'):
        rows=self.store.all("""SELECT observed,value FROM creator_work_observations
            WHERE owner=? AND platform=? AND uid=(SELECT uid FROM creator_account_bindings WHERE owner=? AND platform=? AND profile=?)
            AND work=? ORDER BY observed DESC,rowid DESC LIMIT 100""",(owner,platform,owner,platform,pid,work))
        result = []
        for row in rows:
            data = json.loads(row['value'])
            point = {'observed_at':row['observed'],'display':data['display']}
            if data.get('source'):
                point['source'] = data['source']
            result.append(point)
        return result
