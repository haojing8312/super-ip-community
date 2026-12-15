"""Read works from the signed-in Xiaohongshu creator's note-management page."""
from datetime import datetime, timedelta, timezone

MANAGE_URL = 'https://creator.xiaohongshu.com/new/note-manager'

NOTE_COUNTS = {'view_count':'播放', 'likes':'点赞', 'comments_count':'评论',
               'collected_count':'收藏', 'shared_count':'分享'}


def enrich(rows, notes, uid):
    """Join only visible cards to the same document's official posted-note list."""
    for row in rows:
        note = notes.get(row['id'])
        if note:
            owner = note.get('user_id', note.get('userId'))
            if note.get('id') != row['id'] or (owner is not None and str(owner) != uid):
                return False
            for field, label in NOTE_COUNTS.items():
                value = note.get(field)
                if type(value) is int and 0 <= value < 10**18:
                    row['metrics'][label] = str(value)
            # visible_time can be minutes after the publication time on the
            # card. Verify the site's displayed minute against its time field.
            # Same verified rejection code as publishing_moderation.xhs_list_observation.
            if note.get('tab_status') == 3:
                row.update(status='审核未通过', publication_time_verified=False)
            elif note.get('tab_status') == 1 and row.get('time') and row.get('status') in (None,'已发布','公开','仅自己可见'):
                local = datetime.fromtimestamp(row['time'], timezone(timedelta(hours=8)))
                if note.get('time') == local.strftime('%Y-%m-%d %H:%M'):
                    row.update(publication_time_verified=True, status=row.get('status') or '已发布')
        if not row['metrics'] and row.get('status') not in {
            '审核中','审核未通过','定时发布','笔记未通过','未发布','草稿','已删除','仅自己可见'
        }:
            return False
    return True


def all_notes_loaded(data, notes, seen):
    total = data.get('activeTotal')
    if not total or data.get('total') != total or len(notes) != total:
        return False
    cards = {row['id'] for row in data['rows']}
    return len(cards) == len(data['rows']) == total and cards == notes.keys() and seen <= cards

# Both operations resolve exactly the same list, note IDs and pagination controls.
_LIST = r"""
  const officialPage = location.origin === 'https://creator.xiaohongshu.com' &&
    location.pathname.replace(/\/$/, '') === '/new/note-manager';
  if (!officialPage) return {invalid:true};
  const shown = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const text = el => (el?.innerText || '').trim();
  const cardSelector = '.note-card, .note-item[data-impression]';
  const unrelated = 'aside,header,[role="banner"],[role="complementary"],[class*="sidebar"],[class*="side-bar"]';
  const cards = [...document.querySelectorAll(cardSelector)].filter(el => shown(el) && !el.closest(unrelated));
  const layout = cards[0]?.closest('main,[role="main"]') ||
    document.querySelector('main,[role="main"]') || document.body;
  const listSelector = '.note-list,.note-manager__list,.note-manager-list,#note-list,' +
    '[data-testid="note-list"],[aria-label="笔记列表"]';
  const managerSelector = '.note-manager,#note-manager,.note-manager-container,' +
    '[data-testid="note-manager"],[role="region"][aria-label="笔记管理"]';
  const inNotes = el => !!el.closest(listSelector + ',' + managerSelector);
  const controls = selector => [...(layout?.querySelectorAll(selector) || [])]
    .filter(el => shown(el) && !el.closest(cardSelector) && !el.closest(unrelated));
  const validId = id => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,128}$/.test(id);
  function noteId(card) {
    const ids = new Set();
    try {
      const id = JSON.parse(card.getAttribute('data-impression'))?.noteTarget?.value?.noteId;
      if (validId(id)) ids.add(id);
    } catch {}
    for (const link of card.querySelectorAll('a[href]')) {
      let url;
      try { url = new URL(link.href, location.href); } catch { continue; }
      if (url.username || url.password ||
          !['https://www.xiaohongshu.com','https://xiaohongshu.com'].includes(url.origin)) continue;
      const match = /^\/(?:explore|discovery\/item)\/([\w-]+)\/?$/.exec(url.pathname);
      if (match && validId(match[1])) ids.add(match[1]);
    }
    return ids.size === 1 ? [...ids][0] : null;
  }
  const ids = cards.map(noteId);
  const pagers = controls('nav[aria-label], [class*="pagination"], [class*="pager"]');
  const currentPage = pagers.flatMap(p => [...p.querySelectorAll('[aria-current="page"],.active,.is-active')])
    .map(text).find(t => /^\d+$/.test(t)) || '';
  const cursor = cards.length && ids.every(Boolean) ? JSON.stringify([currentPage,ids]) : '';
  function isNext(e) {
    const pager = e.closest('nav,[class*="pagination"],[class*="pager"]');
    const rowParent = cards[0]?.parentElement;
    if (!inNotes(e) && (!pager || !rowParent ||
        (pager.parentElement !== rowParent && pager.parentElement !== rowParent.parentElement))) return false;
    if (e.matches('a[href]')) {
      try {
        const u = new URL(e.href);
        if (u.origin!==location.origin || u.pathname.replace(/\/$/,'')!=='/new/note-manager' ||
            u.username || u.password) return false;
      } catch { return false; }
    }
    return /^(?:下一页|next page|next)$/i.test((e.getAttribute('aria-label') ||
      e.getAttribute('title') || text(e)).trim()) || /(?:^|\s)(?:btn-next|[\w-]*pagination-next|next-page)(?:\s|$)/i.test(e.className);
  }
  const nextButtons = controls('button,[role="button"],a').filter(isNext);
  const disabled = e => e.matches(':disabled,[disabled],[aria-disabled="true"]') ||
    !!e.closest('[aria-disabled="true"],.is-disabled,.disabled') || /(?:^|[-_\s])disabled(?:$|[-_\s])/.test(e.className);
"""

READ_CARDS = r"""(withPostedList=false) => {""" + _LIST + r"""
  if (nextButtons.length > 1) return {invalid:true};

  const labels = [
    ['吸粉量', /(?:^|\s)(?:笔记涨粉|新增关注|涨粉)(?:人数|数|量)?(?=\s|[0-9：:\-—]|$)/, null],
    ['播放', /浏览|观看|阅读|播放/i, /(?:^|[^a-z])(view|views|eye|read|browse|play)(?:$|[^a-z])/i],
    ['点赞', /点赞|获赞|喜欢/i, /(?:^|[^a-z])(like|likes|heart|thumbs?-up)(?:$|[^a-z])/i],
    ['评论', /评论|留言/i, /(?:^|[^a-z])(comment|comments|chat|reply)(?:$|[^a-z])/i],
    ['收藏', /收藏/i, /(?:^|[^a-z])(collect|collection|favorite|favourite|bookmark|star|save)(?:$|[^a-z])/i],
    ['分享', /分享|转发/i, /(?:^|[^a-z])(share|repost|forward)(?:$|[^a-z])/i],
  ];
  const numberOrDash = /^(?:\d+(?:,\d{3})*(?:\.\d+)?\s*(?:千|万|亿|[kmw])?\+?|[-—–]{1,2})$/i;
  function readMetrics(card) {
    const values = {};
    let followerLabel = null;
    for (const field of [...card.querySelectorAll('.note-card__stat')].filter(shown)) {
      const visible = text(field);
      const descriptors = [visible, field.title, field.className, field.getAttribute('data-key'),
        field.getAttribute('aria-label')];
      for (const id of (field.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean)) {
        descriptors.push(document.getElementById(id)?.textContent);
      }
      for (const el of field.querySelectorAll('svg,use,img[alt],[title],[aria-label],[data-icon]')) {
        descriptors.push(el.getAttribute('title'), el.getAttribute('aria-label'), el.getAttribute('data-icon'),
          el.getAttribute('alt'), el.getAttribute('class'), el.querySelector('title')?.textContent,
          (el.getAttribute('href') || el.getAttribute('xlink:href') || '').split('#')[1]);
      }
      const hints = descriptors.filter(Boolean).join(' ').replace(/([a-z])([A-Z])/g,'$1-$2');
      const keys = labels.filter(([,zh,icon]) => zh.test(hints) || icon?.test(hints));
      if (keys.length > 1) {
        if(keys.some(([key])=>key==='吸粉量'))continue;
        return null;
      }
      if (!keys.length) continue;
      const name = keys[0][0]==='吸粉量' ? hints.match(keys[0][1])[0].trim() : keys[0][0];
      if(keys[0][0]==='吸粉量'){
        if(followerLabel!==null){delete values[followerLabel];continue;}
        followerLabel=name;
      }
      if (name in values) return null;
      // Match only the displayed count, including the abbreviation or the dash.
      const stripped = visible.replace(/(?:笔记涨粉|新增关注|涨粉|浏览|观看|阅读|播放|点赞|获赞|喜欢|评论|留言|收藏|分享|转发)(?:次数|人数|量|数)?/g,'')
        .replace(/^[\s:：]+|[\s:：]+$/g,'');
      values[name] = numberOrDash.test(stripped) ? stripped : null;
    }
    return values;
  }

  function publishedAt(card) {
    const nodes = [...card.querySelectorAll('time,[class*="time"],[class*="date"],span,p')]
      .filter(el => shown(el) && !el.closest('.note-card__title,.note-card__stat'));
    for (const node of nodes) {
      const value = text(node);
      const m = /^(?:(?:发布于|发布时间|发布)[：:\s]*)?(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?\s+(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(value);
      if (!m) continue;
      const [year,month,day,hour,minute,second] = m.slice(1).map(v=>Number(v || 0));
      const wallTime = new Date(Date.UTC(year,month-1,day,hour,minute,second));
      if (wallTime.getUTCMonth()===month-1 && wallTime.getUTCDate()===day &&
          hour<24 && minute<60 && second<60) return wallTime.getTime()/1000-8*3600;
    }
    return null;
  }
  function coverUrl(card) {
    const el = card.querySelector('img.note-card__cover,.note-card__cover img,img[class*="cover"],[class*="cover"] img');
    const source = el?.currentSrc || el?.getAttribute('src') || '';
    if (!source || source.length > 8000) return null;
    try {
      const u = new URL(source,location.href);
      if (u.protocol==='https:' && !u.username && !u.password && (!u.port || u.port==='443') &&
          /(?:^|\.)xhscdn\.com$/.test(u.hostname)) return u.href;
    } catch {}
    return null;
  }
  const rows = [];
  for (const [i,card] of cards.entries()) {
    const title = text(card.querySelector('.note-card__title,.note-item__title'));
    if (!ids[i] || !title) return {invalid:true};
    const states = [...card.querySelectorAll('[class*="status"],[class*="state"],[class*="badge"],[class*="tag"]')]
      .filter(el => shown(el) && !el.closest('.note-card__title,.note-card__stat'));
    const status = states.map(text).find(t => /^(?:已发布|公开|仅自己可见|审核中|审核未通过|定时发布|笔记未通过|未发布|草稿|已删除)$/.test(t)) || null;
    const metrics = readMetrics(card);
    const pending = /^(?:审核中|审核未通过|定时发布|笔记未通过|未发布|草稿|已删除|仅自己可见)$/.test(status || '');
    if (!metrics || (!withPostedList && !pending && !Object.keys(metrics).length)) return {invalid:true};
    const published = publishedAt(card);
    rows.push({id:ids[i], title:title.slice(0,1500), time:published, publication_time_verified: !!published && ['已发布','公开','仅自己可见'].includes(status), status, metrics, cover_url:coverUrl(card)});
  }
  const totals = new Set();
  const active = controls('.tab-item.tab-item--active')
    .map(el=>/^全部\s+([\d,]+)$/.exec(text(el))).filter(Boolean);
  const activeTotal = active.length===1 ? Number(active[0][1].replaceAll(',','')) : null;
  if (Number.isSafeInteger(activeTotal)) totals.add(activeTotal);
  for (const el of controls('[role="tab"],button,[class*="tab-item"],[class*="total"],[class*="pagination"]')) {
    const caption = text(el);
    if (!inNotes(el) && !caption.includes('笔记')) continue;
    const match = /^(?:共\s*([\d,]+)\s*(?:条|篇)(?:笔记)?|全部(?:笔记)?\s*[（(]?\s*([\d,]+)\s*[)）]?)$/.exec(caption);
    if (match) {
      const count = Number((match[1] || match[2]).replaceAll(',',''));
      if (Number.isSafeInteger(count)) totals.add(count);
    }
  }
  if (totals.size>1) return {invalid:true};
  const total = totals.size===1 ? [...totals][0] : null;
  const hints = controls('[role="status"],[class*="empty"],[class*="footer"],[class*="load"],[class*="no-more"],[class*="bottom"]');
  const empty = !rows.length && (total===null || total===0) && hints.some(el=>{
    const caption = text(el);
    if (/^(?:暂无笔记|还没有发布笔记)[。.！!]*$/.test(caption)) return true;
    return (total===0 || !!el.closest(listSelector)) && /^(?:还没有发布|暂无内容|暂无数据)[。.！!]*$/.test(caption);
  });
  const positiveEnd = hints.some(el=>{
    const caption = text(el);
    if (/^(?:没有更多|暂无更多)笔记了?[～~。.！!]*$/.test(caption)) return true;
    return inNotes(el) && /^(?:(?:没有更多|暂无更多)(?:内容)?了?|已全部加载(?:完成)?|已经到底|已到底)[～~。.！!]*$/.test(caption);
  });
  const end = (rows.length>0 || empty) && (nextButtons.length ? disabled(nextButtons[0]) : positiveEnd || empty);
  return {rows, total:empty && totals.size===0 ? 0 : total, empty, end, cursor,
    ...(activeTotal && !nextButtons.length ? {activeTotal} : {})};
}"""

ADVANCE = r"""expected => {""" + _LIST + r"""
  if (!cursor || cursor!==expected) return;
  if (nextButtons.length) {
    if (nextButtons.length===1 && !disabled(nextButtons[0])) nextButtons[0].click();
    return;
  }
  for (let parent=cards[0]?.parentElement; parent; parent=parent.parentElement) {
    if (parent.scrollHeight > parent.clientHeight+1 && /auto|scroll|overlay/.test(getComputedStyle(parent).overflowY)) {
      parent.scrollTop=parent.scrollHeight;
      return;
    }
  }
  const documentScroll = document.scrollingElement;
  if (documentScroll) documentScroll.scrollTop=documentScroll.scrollHeight;
}"""
