"""Read the signed-in creator's Douyin works using an account-owned native page."""
from datetime import datetime, timezone
import re
from urllib.parse import urlsplit

from .browser_publish_platforms import BrowserPublishError, open_creator, read_identity
from .follower_analytics import count as exact_follower_count

MANAGE_URL = 'https://creator.douyin.com/creator-micro/content/manage'
LABELS = {'播放': 'play_count', '点赞': 'like_count', '评论': 'comment_count',
          '收藏': 'collect_count', '分享': 'share_count'}
DOUYIN_IMAGE_DOMAINS = ('douyinpic.com', 'douyincdn.com', 'byteimg.com', 'ibytedtos.com', 'bytecdn.cn')

# Use rendered labels for counts. The platform may put zero in its model
# while deliberately showing a dash on a work with no available statistics.
READ_CARDS = r"""() => {
  const rows = [];
  for (const card of document.querySelectorAll('[class*="video-card-info"],article [class*="creator-work-card__body-"]')) {
    const title = card.querySelector('[class*="info-title-text"],[class*="creator-work-card__title-"]')?.innerText?.trim();
    const key = Object.keys(card).find(key => key.startsWith('__reactFiber'));
    let model;
    for (let node = card[key], level = 0; node && level < 25; node = node.return, level++) {
      model = Object.values(node.memoizedProps || {}).find(value =>
        value && typeof value === 'object' && typeof value.aweme_id === 'string'
        && /^\d+$/.test(value.aweme_id) && typeof value.desc === 'string');
      if (model) break;
    }
    if (!model || !title) return {invalid: true};
    const metrics = {};
    for (const item of card.querySelectorAll('[class*="metric-item-container"]')) {
      const name = item.querySelector('[class*="metric-label"]')?.innerText?.trim();
      if (name) metrics[name] = item.querySelector('[class*="metric-value"]')?.innerText?.trim() ?? null;
    }
    const thumbnail = card.parentElement?.querySelector('[class*="cover"] img, img[class*="cover"]');
    const cover = model.video?.cover?.url_list?.[0] || model.video?.origin_cover?.url_list?.[0] || thumbnail?.currentSrc;
    const publish = card.querySelector('[class*="creator-work-card__publish-"]');
    const state = card.querySelector('[class*="info-status"],[class*="__status-"]')?.innerText?.trim() || null;
    const time = model.publish_time || model.create_time;
    const dt = new Date(Number(time) * 1000);
    const pad = value => String(value).padStart(2, '0');
    const rendered = dt.getFullYear()+'年'+pad(dt.getMonth()+1)+'月'+pad(dt.getDate())+'日 '+pad(dt.getHours())+':'+pad(dt.getMinutes());
    const confirmed = publish?.innerText?.trim() === rendered && model.status_value === 102
      && model.status?.in_reviewing === false && (!state || ['已发布','公开','流量减少','仅自己可见'].includes(state));
    rows.push({id: model.aweme_id, title: model.item_title || title, time,
      publication_time_verified: dt.getTime()<=Date.now() && (confirmed === true || (['已发布','流量减少','公开','仅自己可见'].includes(state) && Number(model.publish_time)>0 && !model.status?.in_reviewing)),
      status: state || (confirmed ? '已发布' : null), metrics,
      cover_url: typeof cover === 'string' && cover.length <= 8000 && cover.startsWith('https://') ? cover : null});
  }
  const count = [...document.querySelectorAll('button,[role="button"]')].map(b=>b.innerText?.trim())
    .map(t=>/^作品\s*[（(]([\d,]+)[)）]$/.exec(t || '')).find(Boolean);
  const scroller = document.querySelector('[class*="list-scroll"]');
  const tail = (scroller?.innerText || '').trim().split('\n').at(-1)?.trim();
  const end = /^(没有更多(?:作品)?|暂无更多(?:作品)?|全部加载完成|到底了)[～~。.！!]*$/.test(tail || '');
  const empty = [...document.querySelectorAll('[class*="empty"]')].some(element =>
    ['暂无作品','暂无视频','还没有作品'].includes(element.innerText?.trim()));
  return {rows, total: count ? Number(count[1].replaceAll(',', '')) : null, end, empty};
}"""

ADVANCE = """() => {
  const box = document.querySelector('[class*="list-scroll"]');
  if (box) {
    box.scrollIntoView({block:'nearest', inline:'nearest'});
    const bottom = Math.max(0, box.scrollHeight - box.clientHeight);
    // If the lazy list has stayed at its old end, re-enter the threshold
    // on the next reader tick. The visible footer can precede bottom padding.
    box.scrollTop = Math.abs(box.scrollTop-bottom)<2
      ? Math.max(0,bottom-Math.min(200,box.clientHeight)) : bottom;
    return;
  }
  const next = document.querySelector('[aria-label="下一页"],[title="下一页"]');
  if (next && !next.disabled && next.getAttribute('aria-disabled') !== 'true') next.click();
}"""


def creator_identity(page):
    identity = read_identity(page, 'douyin')
    if not identity:
        raise BrowserPublishError('platform_login_required', '请先在内置浏览器登录抖音创作者账号')
    return str(identity['uid'])


def require_manage_page(page):
    url = urlsplit(page.url)
    if (url.scheme != 'https' or url.netloc != 'creator.douyin.com'
            or url.path.rstrip('/') != '/creator-micro/content/manage'):
        raise BrowserPublishError('platform_login_required', '请先在抖音创作者中心完成登录')


def require_account(page, uid, guard):
    guard()
    require_manage_page(page)
    if creator_identity(page) != uid:
        raise BrowserPublishError('account_mismatch', '抖音账号已切换，请重新选择账号')


def safe_douyin_cover(value):
    if not isinstance(value, str) or len(value) > 8000 or re.search(r'[\\\x00-\x20\x7f]', value):
        return None
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ''
        if (parsed.scheme == 'https' and parsed.username is None and parsed.password is None
                and parsed.port in (None, 443) and any(host == domain or host.endswith('.' + domain)
                                                       for domain in DOUYIN_IMAGE_DOMAINS)):
            return value
    except ValueError:
        pass
    return None


def normalize(row):
    raw = {field: row['metrics'].get(label) for label, field in LABELS.items()}
    if '吸粉量' in row['metrics']:
        raw['follower_count'] = row['metrics']['吸粉量']
    metrics = {}
    for field, value in raw.items():
        if field == 'follower_count':
            metrics[field] = exact_follower_count(value)
            continue
        exact = isinstance(value, str) and re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', value)
        metrics[field] = int(value.replace(',', '')) if exact and len(value) <= 20 else None
    try:
        published = datetime.fromtimestamp(int(row['time']), timezone.utc).isoformat() if int(row['time']) > 0 else None
    except (ValueError, TypeError, OverflowError, OSError):
        published = None
    return {'work_id': row['id'], 'title': row['title'][:1500], 'published_at': published,
            'publication_time_verified': bool(published and row.get('publication_time_verified') is True),
            'status': row['status'], 'metrics': metrics, 'display': raw, 'cover_url': safe_douyin_cover(row.get('cover_url'))}


def read_batches(page, uid, guard, *, batch_limit=500):
    """Yield newly seen cards, a coverage total and an explicit completion flag."""
    guard()
    open_creator(page, MANAGE_URL)
    require_account(page, uid, guard)
    seen = set()
    for batch in range(batch_limit):
        for _ in range(20):
            guard()
            require_manage_page(page)
            result = page.evaluate(READ_CARDS)
            if result.get('invalid'):
                raise BrowserPublishError('work_format_changed', '作品列表格式已变化，请稍后重试')
            rows = result['rows']
            new = []
            in_batch = set()
            for row in rows:
                if row['id'] not in seen and row['id'] not in in_batch:
                    new.append(normalize(row))
                    in_batch.add(row['id'])
            total = result['total']
            count = len(seen | in_batch)
            if count:
                complete = count == total if total is not None else result['end']
            else:
                complete = total == 0 and result.get('empty') is True
            if new or complete:
                break
            page.wait_for_timeout(500)
        else:
            raise BrowserPublishError('work_list_stalled', '作品列表未继续加载，已读取的记录可保留')
        require_account(page, uid, guard)
        seen.update(in_batch)
        yield {'works': new, 'seen': len(seen), 'total': total, 'complete': bool(complete),
               'observed_at': datetime.now(timezone.utc).isoformat()}
        if complete or batch + 1 == batch_limit:
            return
        guard()
        page.evaluate(ADVANCE)


def preview_account(browser, owner, account_id, session_guard):
    """First two loads only. This endpoint never publishes or changes content records."""
    profiles = browser.sessions.profiles
    profile = profiles.for_reading(owner, 'douyin', account_id)
    binding = next((item for item in profiles.accounts(owner, 'douyin')
                    if item['account_id'] == account_id and item['profile_id'] == profile['id']), None)
    if not binding:
        raise BrowserPublishError('account_mismatch', '请重新连接所选抖音账号')
    from playwright.sync_api import Error as PageError
    try:
        with browser.sessions.page(owner, profile, operation='account_analytics') as (_, page, lease_guard):
            return _preview_batches(page, binding['uid'], account_id, session_guard, lease_guard)
    except PageError:
        raise BrowserPublishError('work_page_unavailable', '作品页面已断开，请在工作台重新打开后再试') from None


def _preview_batches(page, uid, account_id, session_guard, lease_guard):
    def guard():
        session_guard()
        lease_guard()

    batches = []
    issue = None
    try:
        for batch in read_batches(page, uid, guard, batch_limit=2):
            batches.append(batch)
    except BrowserPublishError as exc:
        if not batches or exc.code != 'work_list_stalled':
            raise
        require_account(page, uid, guard)
        issue = exc.message
    guard()
    return {'account_id': account_id, 'batches': batches, 'issue': issue}
