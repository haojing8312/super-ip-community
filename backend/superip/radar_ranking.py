"""Transparent public engagement comparisons and local, profile-based topic ordering."""

from collections import Counter
from datetime import datetime, timedelta, timezone
from statistics import median
from hashlib import sha256
import json
import re

from .browser_extract import canonical_account
from .creator import current_plan, current_profile
from .ip_profile import encoded
from .radar_collection import accounts, checked_time, settings, suggested_keywords


def compare(item, snapshot, config, now):
    stamp = checked_time(snapshot.get("observed_at"))
    published = checked_time(item.get("published_at"))
    likes = (item.get("metrics") or {}).get("likes")
    fans = snapshot.get("followers")
    history = []
    if stamp and published:
        for other in snapshot.get("works", []):
            when = checked_time(other.get("published_at"))
            n = (other.get("metrics") or {}).get("likes")
            if (
                not when
                or when >= published
                or stamp - when < timedelta(hours=72)
                or other.get("pinned") is not False
                or other["id"] == item["id"]
                or other.get("kind") != item.get("kind")
                or type(n) is not int
                or n < 0
            ):
                continue
            history.append(
                dict(
                    title=other.get("title"),
                    url=other["url"],
                    published_at=when.isoformat(),
                    likes=n,
                )
            )
    history = sorted(history, key=lambda h: h["published_at"], reverse=True)[:10]
    base = median(h["likes"] for h in history) if len(history) >= 5 else None
    multiple = likes / base if base and type(likes) is int else None
    bucket = "ordinary"
    if not published or not stamp or not published <= stamp <= now:
        reason = "缺少可核对的发布时间或主页数据"
    elif now - published > timedelta(days=7):
        reason = "发布已超过 7 天"
    elif now - stamp > timedelta(hours=48):
        reason = "主页数据超过 48 小时，请刷新"
    elif item.get("pinned") is not False:
        reason = "已置顶或置顶状态未核实"
    elif item.get("kind") not in {"video", "image", "normal"}:
        reason = "作品形式待核对"
    elif type(fans) is not int or fans <= 0:
        reason = "缺少精确的作者粉丝数"
    elif fans >= config.max_fans:
        reason = "作者粉丝数达到上限"
    elif type(likes) is not int:
        reason = "缺少精确点赞数"
    elif likes < config.min_likes:
        reason = "点赞未达门槛"
    elif base is None or base == 0:
        bucket = "potential"
        reason = "可比历史少于 5 条" if base is None else "历史中位数为零"
    elif multiple < config.multiple:
        reason = "未达到点赞倍数"
    else:
        bucket = "low"
        reason = "粉丝、点赞与历史倍数均达到条件"
    return dict(
        bucket=bucket,
        reason=reason,
        followers=fans,
        median=base,
        multiple=multiple,
        history=history,
    )


def terms(text):
    result = set()
    for word in re.findall(
        r"[a-zA-Z][a-zA-Z0-9+.-]*|[\u4e00-\u9fff]{2,}", text.lower()
    ):
        if word[0].isascii():
            result.add(word.strip(".-"))
        else:
            result.update(word[i : i + 2] for i in range(len(word) - 1))
    return result - {
        "我们",
        "你们",
        "如何",
        "可以",
        "什么",
        "一个",
        "一下",
        "这个",
        "分享",
        "发布",
        "视频",
        "自己",
        "今天",
        "内容",
        "作品",
        "教你",
        "用户",
        "行业",
        "需要",
        "推荐",
        "客户",
        "方法",
        "使用",
        "产品",
        "帮助",
        "我的",
        "实际",
        "经验",
        "专业",
        "问题",
        "关注",
        "服务",
        "做好",
        "怎么",
        "工作",
        "还有",
        "更多",
        "大家",
        "介绍",
        "一下子",
        "人工",
        "提升",
        "就是",
        "已经",
        "对于",
        "个人",
        "技术",
        "知识",
        "领域",
        "通过",
        "案例",
        "解决",
    }


def focus_for(work, keyword):
    raw = re.sub(r"https?://\S+|@[\w\u4e00-\u9fff]+", "", work.get("title") or "")
    # Prefer concrete product / process names to promotional hashtags.
    names = re.findall(
        r"(?i)\b(?:[a-z][a-z0-9.+-]{2,20})\b",
        re.sub(r"([A-Za-z])([一-龥])|([一-龥])([A-Za-z])", r"\1\3 \2\4", raw),
    )
    ignore = {
        "the",
        "skill",
        "skills",
        "github",
        "codex",
        "http",
        "www",
        "chatgpt",
        "agent",
        "mcp",
    }
    name = next((v for v in names if v.lower() not in ignore), None)
    hashtags = re.findall(r"#([^#\s]{2,18})", raw)
    tags = [
        v
        for v in hashtags
        if v.lower()
        not in {
            "推荐",
            "热门",
            "抖音",
            "流量",
            "干货",
            "教程",
            "知识分享",
            "ai",
            "上热门",
            "分享",
            "原创",
            "人工智能",
            "ai工具",
            "ai智能体",
            "ai工作流",
        }
    ]
    main = re.split(r"[。？！!?\n#，,：:]", raw)[0].strip()
    if keyword and len(keyword) > 2:
        return keyword
    if name:
        return name
    if tags:
        return tags[0]
    if 2 <= len(main) <= 17:
        return main
    return keyword or next(
        (x for x in re.split(r"[\s，。！？、：]+", raw) if 2 <= len(x) <= 14),
        "这个话题",
    )


def compose(row, topic, audience):
    text = row["title"].lower()
    if "plc" in text and "mcp" in text:
        return (
            "给 PLC 接入 AI，工程师能省下哪一步？",
            "让 AI 读一段项目说明，能不能先把需要人工确认的问题列出来？",
            f"给{audience}展示如何读懂项目资料和核对需求，比较人工整理与辅助整理的结果。",
        )
    if re.search(r"图纸|建模|solidworks|\bcad\b|三维|blender", text):
        return (
            f"{topic}做出来的模型，改一次尺寸还能用吗？",
            "先看成品，再换一个关键尺寸。最能检验交付质量的，是看这次修改牵动了什么。",
            f"面向{audience}，用一份自己的脱敏图纸，依次演示初稿、变更和复核。",
        )
    if "yolo" in text:
        return (
            f"{topic}怎样处理漏检？从一张错判的照片讲起",
            "先给你看一张被系统放过的照片。人眼能看出的问题，模型为什么没看出来？",
            f"面向{audience}，用一份标注过的样本讲清数据、模型和人工复核各自负责哪一步。",
        )
    if re.search(r"质检|视觉|检测|识别", text):
        return (
            f"{topic}现场实测：同一个样本，换个环境还认得准吗？",
            "把同一个样本放在两种条件下，先请大家猜哪一次更容易出错。",
            f"给{audience}看一次可重复的对照，指出适用边界和需要人工复核的环节。",
        )
    if re.search("教程|步骤|清单|入门|技能|建议|指南|怎么用|skill", text):
        return (
            f"{topic}从哪里开始？先把一项日常任务跑通",
            f"如果只能选一个场景来试{topic}，你希望每天少做哪一步？",
            f"为{audience}整理一份能照着做的清单，列出准备材料、操作顺序和完成标准。",
        )
    if re.search("成本|省钱|收费|预算|价格|报价", text):
        return (
            f"{topic}值不值得投入？先算清三笔账",
            "报价只是第一笔钱，还有两笔成本，往往要到真正用起来才看得见。",
            f"面向{audience}，选一个能核对的项目，列出采购、实施和持续维护成本。",
        )
    if re.search("开发|编程|代码|开源|编写|自动化|plc|电路", text):
        return (
            f"把{topic}放进真实项目，交付前要过哪三关？",
            "演示跑通了，明天就能交给同事用吗？我会先检查这三个地方。",
            f"给{audience}展示输入条件、异常处理和验收结果，选一项最费时间的环节做实测。",
        )
    if row["bucket"] == "potential":
        return (
            f"{topic}值得试吗？先看一个真实场景",
            f"如果你也在考虑{topic}，先拿一个具体任务试一下。",
            f"选择{audience}常遇到的问题，展示原来怎么做、现在怎么做。",
        )
    return (
        f"关于{topic}，做决定前先确认这三个问题",
        f"聊{topic}之前，我想先问一句：你最想解决的具体问题是什么？",
        f"面向{audience}，从自己的业务案例切入，讲清判断条件、选择和局限。",
    )


def advice(row, profile, plan, config):
    fields = profile["fields"] if profile else {}
    audience = (fields.get("audience") or "你的客户").strip()[:30]
    text = row["title"] + " " + row["author"]
    words = terms(text)
    identity = " ".join(
        fields.get(k, "")
        for k in ("business", "audience", "columns", "positioning", "goals")
    )
    keywords = [k for k in config.keywords if k.lower() in text.lower()]
    overlap = sorted(terms(identity) & words, key=lambda k: (-len(k), k))
    topic = focus_for(row, keywords[0] if keywords else "")
    planned = (
        terms(
            " ".join(
                plan["fields"].get(k, "") for k in ("objective", "available_materials")
            )
        )
        & words
        if plan
        else set()
    )
    signal = fields.get("positioning", "").strip()[:38]
    basis = []
    if signal and overlap:
        basis.append("与已确认的定位「" + signal + "」相关")
    if not keywords and row.get("keyword") in config.keywords:
        keywords = [row["keyword"]]
    if keywords:
        basis.append("命中你关注的「" + keywords[0] + "」")
    if row["watched"]:
        basis.append("来自已关注的对标账号")
    if planned:
        basis.append("与当前内容计划中的「" + sorted(planned)[0] + "」相关")
    if row["bucket"] == "low":
        basis.append(f"本条点赞达到作者历史中位数的 {row['multiple']:.1f} 倍")
    elif row["bucket"] == "potential":
        basis.append("点赞已达门槛，历史基准仍不足")
    elif not row["history"]:
        basis.append("历史样本待补充")
    weight = (
        min(len(overlap), 5) * 10
        + 15 * bool(keywords)
        + 15 * bool(planned)
        + 10 * row["watched"]
    )
    weight += (
        min(row["multiple"] or 0, 10) * 2
        if row["bucket"] == "low"
        else 6 * (row["bucket"] == "potential")
    )
    weight += min((row["metrics"].get("likes") or 0) / 500, 5)
    if (not profile and row.get("keyword") not in config.keywords) or not (
        overlap or planned or keywords or row["watched"]
    ):
        weight = 0
    title, hook, angle = compose(row, topic, audience)
    return dict(
        title=title,
        hook=hook,
        angle=angle,
        reason="。".join(basis) or "可自行选择创作角度",
        focus=topic,
    ), weight


def dashboard(db, user, now=None):
    now = now or datetime.now(timezone.utc)
    cfg = settings(db, user)
    sources = accounts(db, user)
    watched = {sources[s]["url"]: sources[s] for s in cfg.source_ids if s in sources}
    profile = current_profile(db, user)
    plan = current_plan(db, user)
    if plan and plan["is_stale"]:
        plan = None
    versions = [profile["version"] if profile else 0, plan["version"] if plan else 0]
    choices = {
        r["work_id"]: json.loads(r["value"])
        for r in db.execute("SELECT * FROM radar_choices WHERE user_id=?", (user,))
    }
    profiles = {}
    since = (now - timedelta(days=30)).isoformat()
    for r in db.execute(
        "SELECT url,value FROM radar_profiles WHERE user_id=? AND observed>=?",
        (user, since),
    ):
        snap = json.loads(r["value"])
        snap["items"] = {w["id"]: w for w in snap["works"]}
        profiles[r["url"]] = snap
    rows = []
    for rec in db.execute(
        """SELECT value FROM topic_works WHERE user_id=? AND json_extract(value,'$.platform') IN ('douyin','xiaohongshu')
        AND json_extract(value,'$.observed_at')>=? ORDER BY json_extract(value,'$.observed_at') DESC""",
        (user, since),
    ):
        work = json.loads(rec[0])
        pf = work["platform"]
        wid = work["work_id"]
        home = canonical_account(pf, work.get("account_url"))
        if (
            work.get("radar_context_only")
            and home not in watched
            and not work.get("favorite")
            and not work.get("discovery_keyword")
        ):
            continue
        snap = profiles.get(home, {})
        verified = snap.get("items", {}).get(wid)
        data = verified or work
        at = snap["observed_at"] if verified else work["observed_at"]
        published = checked_time(data.get("published_at"))
        if published and (published > now or now - published > timedelta(days=7)):
            continue
        if not published and home not in watched:
            continue
        reference = dict(data, id=wid)
        row = compare(reference, snap if verified else {}, cfg, now)
        source = watched.get(home)
        row.update(
            id=work["id"],
            work_id=wid,
            platform=pf,
            author=data.get("author") or work.get("author") or "未识别作者",
            account_url=home,
            watched=bool(source),
            title=data.get("title") or work.get("title") or "无标题作品",
            observed_at=at,
            published_at=published.isoformat() if published else None,
            metrics=data.get("metrics") or {},
            display=data.get("metric_display") or {},
            url=data["url"],
            cover_url=data.get("cover_url") or work.get("cover_url"),
            keyword=work.get("discovery_keyword"),
            verified=bool(verified),
            kind=data.get("kind"),
        )
        choice = choices.get(work["id"], {})
        row["idea"], score = advice(row, profile, plan, cfg)
        row["fingerprint"] = sha256(
            encoded(
                [
                    versions,
                    source and [source["source_id"], source["source_version"]],
                    row,
                ]
            ).encode()
        ).hexdigest()
        row["score"] = (
            score
            if published
            and not choice.get("ignored")
            and checked_time(at)
            and now - checked_time(at) <= timedelta(hours=48)
            else 0
        )
        row["ignored"] = bool(choice.get("ignored"))
        row["saved"] = bool(choice.get("saved"))
        rows.append(row)
    rows.sort(key=lambda r: (r["published_at"] or "", r["id"]), reverse=True)
    picks = []
    authors = Counter()
    seen = {r["idea"]["focus"].lower() for r in rows if r["ignored"]}
    for row in sorted(rows, key=lambda r: -r["score"]):
        author = row["account_url"] or row["author"]
        focus = row["idea"]["focus"].lower()
        if not row["score"] or authors[author] >= 2 or focus in seen:
            continue
        picks.append(row["id"])
        authors[author] += 1
        seen.add(focus)
        if len(picks) == 5:
            break
    job = db.execute(
        "SELECT value FROM topic_jobs WHERE user_id=? AND kind='refresh' ORDER BY rowid DESC LIMIT 1",
        (user,),
    ).fetchone()
    saved = [v["saved"] for v in choices.values() if v.get("saved")]
    saved.sort(key=lambda v: v["saved_at"], reverse=True)
    for card in saved:
        card["stale"] = card["versions"] != versions or (
            card.get("source_id")
            and sources.get(card["source_id"], {}).get("source_version")
            != card["source_version"]
        )
    return dict(
        config=cfg.model_dump(),
        suggested_keywords=suggested_keywords(profile),
        keywords_from_ip=bool(cfg.keywords)
        and not db.execute(
            "SELECT 1 FROM radar_settings WHERE user_id=?", (user,)
        ).fetchone(),
        sources=list(sources.values()),
        profile=profile and profile["fields"]["positioning"],
        versions=versions,
        items=rows,
        picks=picks,
        saved=saved,
        job=json.loads(job[0]) if job else None,
    )
