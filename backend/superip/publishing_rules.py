"""Shared generation/editor/publisher contracts for the five supported channels."""
from .ai_policies import render_policy
from copy import deepcopy
import re

REVISION = "channel-copy-v2-20261024"
ALIASES = {"xhs": "xiaohongshu", "wxSph": "wechat_channels"}
PLATFORM_IDS = {"xiaohongshu": "xhs", "wechat_channels": "wxSph"}
SHORT_TITLE_PATTERN = r'^[\u2103\u4e00-\u9fa5A-Za-z0-9《》"“”:：+?？%\s]+$'
RULES = {
    "douyin": {"name": "抖音", "title_max": 30, "body_max": None, "title_field": True, "tag_max": None, "tag_mode": "inline"},
    "xiaohongshu": {"name": "小红书", "title_max": 20, "body_max": 1000, "title_field": True, "tag_max": None, "tag_mode": "inline"},
    "wechat_channels": {"name": "视频号", "title_max": 0, "body_max": 1000, "title_field": False, "tag_max": None, "tag_mode": "inline",
                        "body_length_unit": "wechat-weighted",
                        "short_title_min": 6, "short_title_max": 16, "short_title_required": False, "short_title_pattern": SHORT_TITLE_PATTERN},
    "bilibili": {"name": "B站", "title_max": 80, "body_max": 2000, "title_field": True, "tag_min": 1, "tag_max": 10, "tag_text_max":200, "tag_mode": "separate"},
    "kuaishou": {"name": "快手", "title_max": 0, "body_max": 500, "title_field": False, "tag_max": None, "tag_mode": "inline"},
}


def canonical(channel):
    return ALIASES.get(channel, channel)


def public_rules():
    return {channel: {**deepcopy(rule), "revision": REVISION, "length_unit": "utf16"} for channel, rule in RULES.items()}


def rule_for(channel):
    return public_rules().get(canonical(channel))


def length(text):
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def body_length(channel, text):
    if canonical(channel) != "wechat_channels": return length(text)
    # Official helper: text.replace(/[^\x00-\xff]/g, "aa").length / 2.
    words = text.encode("utf-16-le", errors="surrogatepass")
    return sum(1 if int.from_bytes(words[index:index+2], "little") <= 255 else 2 for index in range(0, len(words), 2)) / 2


def tags_from_body(body):
    from .publishing_native.bilibili_defaults import topic_tags
    return topic_tags(body)


def inline_body(description, tags):
    missing = ["#" + tag for tag in tags if not re.search(r"(?:^|\s)[#＃]" + re.escape(tag) + r"(?=\s|$)", description)]
    return description + ("\n\n" if description and missing else "") + " ".join(missing)


def copy_issues(channel, copy, rules=None):
    rule = (rules or public_rules()).get(canonical(channel))
    if not rule: return ["不支持的发布渠道"]
    issues = []
    title, description, short = (copy.get(key, "") for key in ("title", "description", "short_title"))
    tags = copy.get("tags", [])
    if not all(isinstance(text, str) for text in (title, description, short)) or not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        return ["发布文案字段格式不正确"]
    tags = list(dict.fromkeys(tags))
    if rule["title_field"] and (not title.strip() or length(title) > rule["title_max"]):
        issues.append(f"标题须为1至{rule['title_max']}个字符")
    if rule.get("short_title_max") and short:
        if not rule["short_title_min"] <= length(short) <= rule["short_title_max"]:
            issues.append("短标题填写时须为6至16个字符，也可留空")
        if not re.fullmatch(rule["short_title_pattern"], short):
            issues.append("短标题包含官方不支持的字符，请调整符号或留空")
    if any(not tag.strip() or tag != tag.strip() or any(char in tag for char in "#＃\r\n\t") for tag in tags):
        issues.append("标签须为不带话题标记的独立文字")
    if rule["tag_mode"] == "inline" and any(re.search(r"\s", tag) for tag in tags):
        issues.append("此渠道话题内不能含空格，请单独调整话题文字")
    if rule.get("tag_max") is not None and len(tags) > rule["tag_max"]:
        issues.append(f"标签最多{rule['tag_max']}个")
    if rule.get("tag_text_max") and length(" ".join("#" + tag for tag in tags)) > rule["tag_text_max"]:
        issues.append(f"标签文字合计最多{rule['tag_text_max']}个字符")
    if len(tags) < rule.get("tag_min", 0): issues.append("请至少填写一个投稿标签")
    body = inline_body(description, tags) if rule["tag_mode"] == "inline" else description
    if rule.get("body_max") is not None and body_length(channel, body) > rule["body_max"]:
        issues.append(f"简介和附带话题合计最多{rule['body_max']}个字符")
    return issues


def freeze_channels(channels=None):
    selected = list(dict.fromkeys(canonical(channel) for channel in (channels or RULES)))
    if any(channel not in RULES for channel in selected): raise ValueError("请选择已支持的发布渠道")
    snapshot = {"revision": REVISION, "channels": selected, "rules": {key: rule_for(key) for key in selected}}
    snapshot["prompt"] = generation_prompt(snapshot)
    return snapshot


def generation_prompt(snapshot):
    import json
    if snapshot.get("prompt"): return snapshot["prompt"]
    return (render_policy('publishing-rules.generation-prompt.1', None, {'v0': json.dumps(snapshot, ensure_ascii=False)}))


def generated_copies(raw, snapshot):
    """Preserve recoverable generated text, including over-limit text, for editing."""
    source = raw.get("channel_metadata", {})
    copies, warnings = {}, []
    for channel in snapshot["channels"]:
        value = source.get(channel) if isinstance(source, dict) else None
        if not isinstance(value, dict):
            warnings.append(f"{RULES[channel]['name']}文案尚未返回，已有结果保留，可单独补齐")
            continue
        copy = {key: (value.get(key) if value.get(key) is not None else []) if key == "tags" else (value.get(key) if value.get(key) is not None else "")
                for key in ("title", "description", "short_title", "tags")}
        if (not all(isinstance(copy[key], str) and length(copy[key]) <= 10000 for key in ("title", "description", "short_title"))
                or not isinstance(copy["tags"], list) or len(copy["tags"]) > 30
                or not all(isinstance(tag, str) and length(tag) <= 200 for tag in copy["tags"])):
            warnings.append(f"{RULES[channel]['name']}返回格式不完整，其他结果保留")
            continue
        copy["tags"] = list(dict.fromkeys(tag.strip().lstrip("#＃").strip() for tag in copy["tags"]))
        copies[channel] = copy
        warnings.extend(f"{RULES[channel]['name']}：{issue}" for issue in copy_issues(channel, copy, snapshot["rules"]))
    return copies, warnings


def channel_output(output, inputs):
    snapshot = inputs.get("_publishing_channels")
    if not snapshot: return {}
    base = preserved_base(inputs)
    if not isinstance(output.get("channel_metadata"), dict): return base
    copies, _ = generated_copies(output, snapshot)
    return {"channel_metadata": copies, "channel_rules_revision": snapshot["revision"], **base}


def preserved_base(inputs):
    base = inputs.get("_base_metadata")
    if not inputs.get("_publishing_channels") or not isinstance(base, dict): return {}
    return {key: deepcopy(base[key]) for key in ("title", "description", "tags", "cover_lines") if key in base}


def apply_generated(db, user, project, creation, output):
    """Automatic workflow adoption fills absent channel copies, preserving edits."""
    from .production_title_cover import saved_state, save_state
    state = saved_state(db, user, project, creation)
    current = dict(state.get("channel_metadata") or {})
    for channel, copy in (output.get("channel_metadata") or {}).items():
        if channel not in current: current[channel] = deepcopy(copy)
    if current != state.get("channel_metadata", {}):
        state["channel_metadata"] = current
        save_state(db, user, project, creation, state)
