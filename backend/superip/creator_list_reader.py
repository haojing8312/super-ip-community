"""Read-only creator lists for the desktop analytics session.

Large platform IDs must cross the WebView boundary as JSON text, never JS numbers.
"""
import json
import re
from hashlib import sha256
from urllib.parse import urlencode

from .browser_publish_platforms import PLATFORMS, identity_from_response

PAGES = {
    "bilibili": "https://member.bilibili.com/platform/upload-manager/article",
    "wxSph": "https://channels.weixin.qq.com/platform/post/list",
    "kuaishou": "https://cp.kuaishou.com/article/manage/video",
}
KS_LIST = "https://cp.kuaishou.com/rest/cp/works/v2/video/pc/photo/list"
SIZE = 50
FIELDS = {
    "bilibili": ("view", "like", "reply", "favorite", "share", "coin", "danmaku"),
    "wxSph": ("readCount", "likeCount", "commentCount", "favCount", "forwardCount"),
    "kuaishou": ("viewCount", "likeCount", "commentCount", "collectCount", "shareCount"),
}
LABELS = ("播放", "点赞", "评论", "收藏", "分享", "投币", "弹幕")


class ListError(ValueError):
    pass


def channel_work_id(value):
    """Keep existing IDs, give opaque slash-bearing objectIds a single path segment."""
    if isinstance(value, str) and "/" in value and re.fullmatch(r"[A-Za-z0-9_/-]{1,1024}", value):
        return "wxv_" + sha256(value.encode("ascii")).hexdigest()
    return value


def _number(value):
    if type(value) in (int, str) and re.fullmatch(r"[0-9]{1,19}", str(value)):
        return int(value)
    return None


def _row(platform, item, uid):
    if not isinstance(item, dict):
        raise ListError
    if platform == "bilibili":
        row = item.get("Archive") or item.get("archive") or {}
        stats = item.get("stat") or item.get("Stat") or row.get("stat") or {}
        author = row.get("mid")
        wid = row.get("bvid") or row.get("aid")
        title, published = row.get("title"), row.get("pubdate")
        # The creator list uses ptime. ctime is submission time and dtime
        # can refer to a scheduled release that has not happened.
        if not _number(published) and type(row.get("state")) is int and row["state"] == 0:
            published = row.get("ptime")
        status = row.get("state_desc") or ("已发布" if row.get("state") == 0 else None)
    elif platform == "wxSph":
        row = item
        author = None  # finderUser.uniqId and username are distinct namespaces
        wid = channel_work_id(row.get("objectId"))
        desc = row.get("desc")
        title = (desc.get("description") if isinstance(desc, dict) else desc) or row.get("description")
        published, status = row.get("createTime"), row.get("statusDesc")
        stats = row
    else:
        row = item
        author = row.get("userId")
        if author is None:
            raise ListError("快手作品未返回作者编号，无法确认归属。")
        wid = row.get("photoId") or row.get("photo_id") or row.get("workId")
        title = row.get("caption") or row.get("photoCaption") or row.get("title")
        published, status = row.get("createTime"), row.get("statusDesc")
        # Only the published manager variant displayed this date alongside
        # 已发布. Never infer a release from uploadTime alone.
        if row.get("workId") and row.get("publishStatus") == 4 and not status:
            status = "已发布"
            published = published or row.get("uploadTime")
        stats = row
    if author is not None and str(author) != uid:
        raise ListError("作品所属账号与当前账号不一致，已停止同步。")
    if (type(wid) not in (str, int) or str(wid) in ("0", "null", "undefined")
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", str(wid))):
        raise ListError
    metrics = {}
    for label, key in zip(LABELS, FIELDS[platform]):
        value = stats.get(key)
        if platform == "kuaishou" and key == "viewCount" and value is None:
            value = stats.get("playCount")
        if _number(value) is not None:
            metrics[label] = str(value)
        elif isinstance(value, str) and re.fullmatch(r"\d{1,12}(?:\.\d{1,2})?[万亿千]", value):
            metrics[label] = value
    stamp = _number(published)
    if stamp and stamp >= 10**12:
        stamp //= 1000
    if not stamp or not 946684800 <= stamp < 4102444800:
        stamp = None
    return dict(id=str(wid), title=title[:1500] if isinstance(title, str) and title else str(wid),
                status=status[:100] if isinstance(status, str) else None, metrics=metrics,
                time=stamp, publication_time_verified=bool(stamp))


def parse_page(platform, body, identity, seen, page):
    code, ok = {"bilibili": ("code", 0), "wxSph": ("errCode", 0), "kuaishou": ("result", 1)}[platform]
    if type(body.get(code)) is not int or body[code] != ok:
        raise ListError("平台暂未返回作品，请在账号分析打开官方页面核对登录和权限。")
    data = body["data"]
    meta = data.get("page") if isinstance(data.get("page"), dict) else data
    total = _number(meta.get("count" if platform == "bilibili" else "totalCount", meta.get("total")))
    if total is None:
        total = _number(data.get("totalNum"))
    items = data.get("arc_audits") if platform == "bilibili" else data.get("list", data.get("photoList"))
    if not isinstance(items, list) or len(items) > 500:
        raise ListError
    if platform == "wxSph":
        # Compare like identifiers only. Fail closed on a mixed creator list.
        for item in items:
            if item.get("username") and item["username"] != identity.get("username"):
                raise ListError("作品所属视频号未通过核验，已停止同步。")
    rows = [_row(platform, item, identity["uid"]) for item in items]
    ids = {r["id"] for r in rows}
    if len(ids) != len(rows) or ids & seen:
        raise ListError("列表在翻页时发生变化，已保留此前读取的作品，稍后将重新核对。")
    if rows and not any(row["metrics"] for row in rows):
        raise ListError("作品列表没有可识别的指标，请核对官方页面的数据权限。")
    more = data.get("hasMore", data.get("hasNext", data.get("continueFlag")))
    count = len(ids) + len(seen)
    end = (total is not None and count >= total) or more is False or more == 0
    if not items and not end:
        raise ListError("平台未提供完整列表或总数，已保留本次读取的作品。")
    if not items and not count and total != 0:
        raise ListError
    if more is True and end:
        raise ListError
    if not end and page >= 200:
        raise ListError("本次读取已达分页上限，已保留此前读取的作品。")
    page_data = dict(rows=rows, total=total, end=end, empty=not count and total == 0)
    if platform == "wxSph" and not end and data.get("lastBuff"):
        cursor = data["lastBuff"]
        if not isinstance(cursor,str) or len(cursor)>8192:
            raise ListError
        page_data["cursor"] = cursor
    return page_data


def identity(platform, raw):
    try:
        body = json.loads(raw)
        result = identity_from_response(platform, body)
        if result and platform == "wxSph":
            result["username"] = body["data"]["finderUser"].get("username")
        return result
    except (ValueError, TypeError, AttributeError, KeyError):
        return None


def expression(platform, origin, page, cursor=None):
    """Only fixed identity and list requests. Never accept a URL from a job."""
    spec = PLATFORMS[platform]
    me = [spec["identity"], {} if platform != "bilibili" else None]
    query = None
    if page and platform == "bilibili":
        query = ["https://member.bilibili.com/x/web/archives?" + urlencode(
            dict(status="is_pubing,pubed,not_pubed", pn=page, ps=SIZE)), None]
    elif page and platform == "wxSph":
        query = ["https://channels.weixin.qq.com/cgi-bin/mmfinderassistant-bin/post/post_list",
                 dict(pageSize=SIZE, currentPage=page, scene=7, reqScene=7)]
        if cursor:
            query[1]["lastBuff"] = cursor
    return """(async()=>{
      const current=()=>(""" + origin + """);
      const read=async ([url,body])=>{
        if(!current())throw Error();
        const r=await fetch(url,{credentials:'include',redirect:'error',cache:'no-store',
          signal:AbortSignal.timeout(6500),...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
        if(!r.ok||!current()||r.url!==url)throw Error();
        const text=await r.text();
        if(text.length>4194304)throw Error();
        return text;
      };
      const me=""" + json.dumps(me) + """, query=""" + json.dumps(query) + """;
      const before=await read(me);
      if(!query)return {before};
      const list=await read(query);
      return {before,list,after:await read(me)};
    })()"""

# Only the visible pagination control in the read-only works manager is eligible.
NEXT_KS_PAGE = """()=>{
 const buttons=[...document.querySelectorAll(
   '.el-pagination .btn-next,.ant-pagination .ant-pagination-next button,.pagination [aria-label="下一页"]'
 )].filter(b=>b.getClientRects().length && !b.disabled && !b.closest('[aria-disabled="true"],.disabled,.ant-pagination-disabled,form'));
 if(buttons.length===1)buttons[0].click();
}"""
