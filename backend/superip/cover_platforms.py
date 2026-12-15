"""Purpose-specific cover rules, checked against official creator bundles.

Source URLs, hashes and the distinction between platform rules and our chosen
export resolution live in docs/contracts/platform-cover-rules-v1.md.
Existing jobs/plans keep their frozen inputs; these rules apply to new work.
"""
from copy import deepcopy

RULES_VERSION = "platform-covers-20261102-v1"
CHANNEL_ALIASES = {"wxSph": "wechat_channels", "xhs": "xiaohongshu", "KWAI": "kuaishou"}


def channel_slots(source):
    output = source.get("output") or {}
    landscape = output.get("width", 0) > output.get("height", 0)
    def slot(channel, purpose, name, width, height, hint):
        return {"key": channel + ":" + purpose, "channel": channel, "name": name,
                "width": width, "height": height, "ratio": "3:4" if width < height else "4:3" if width * 3 == height * 4 else "16:9",
                "recommended": True, "rules_version": RULES_VERSION, "upload_hint": hint,
                # Editorial guidance, not a platform rejection/quality gate.
                "safe_margin": .08}
    result = [
        slot("douyin", "main", "抖音竖版封面", 1080, 1440, "在官网竖封面位置选择此图。"),
        slot("douyin", "horizontal", "抖音横版封面", 1440, 1080, "在官网横封面位置选择此图。"),
        slot("xiaohongshu", "main", "小红书笔记封面", 1440 if landscape else 1080, 1080 if landscape else 1440, "在官网封面编辑中上传此图，确认笔记预览。"),
        slot("wechat_channels", "main", "视频号个人主页卡片" if landscape else "视频号主页及分享卡片", 1080, 1440,
             "在官网个人主页卡片中选择此图。" if landscape else "在官网个人主页和分享卡片中选择此图。"),
    ]
    if landscape:
        result.append(slot("wechat_channels", "share", "视频号分享卡片", 1440, 1080, "在官网分享卡片中选择此图。"))
    result.extend([
        slot("bilibili", "list", "B站推荐列表封面", 1440, 1080, "在官网4:3封面位置选择此图。"),
        slot("bilibili", "player", "B站播放页封面", 1920, 1080, "在官网16:9封面位置选择此图，核对与4:3封面分别保存。"),
        slot("kuaishou", "main", "快手发现页封面", 1440 if landscape else 1080, 1080 if landscape else 1440, "在官网发现页封面位置选择此图。"),
        slot("kuaishou", "profile", "快手个人主页封面", 1080, 1440, "在官网个人主页封面位置选择此图。"),
    ])
    return result


def platform_slots(platform, metadata):
    channel = CHANNEL_ALIASES.get(platform, platform)
    return [s for s in channel_slots({"output": metadata}) if s["channel"] == channel]


def layout_snapshot(slots):
    from .cover_composition import VERSION
    return [{**{key: deepcopy(slot[key]) for key in ("key", "name", "ratio", "rules_version", "safe_margin")},
             'composition_version': VERSION} for slot in slots]
