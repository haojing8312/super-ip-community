"""Rules for preparing human-operated publishing snapshots."""
import json
import re
import unicodedata

from .publishing_rules import body_length, canonical, length, rule_for


TITLE_PROMPT = (
    "在同一个 JSON 对象中返回 title、description、tags、cover_lines，并可增加 manual_titles 对象。"
    "manual_titles.douyin 是1至30个UTF-16单位的完整抖音标题，manual_titles.wechat_channels 是6至16个UTF-16单位的"
    "完整视频号短标题，只用汉字、英文字母、数字和空格。保留主题对象、主要看点、否定及限定条件。"
    "数字、人名、品牌和时长必须有本次作品原文依据；不能只用封面短句，不确定则省略相应字段。"
    "tags 按与作品相关性排序，优先主题、具体对象和内容类型。"
)
TAG_LIMITS = {"douyin": 5, "kuaishou": 4, "wechat_channels": None}
EDITABLE_STATES = {"pending", "deferred"}

# Match standalone topics, including those immediately after Chinese punctuation.
# An embedded # (for example C#) is part of the original text.
INLINE_TOPIC = re.compile(r"(?<![^\s，。；、：！？（【,;:!?\[(])[#＃]([^\s#＃，。；、：！？（）【】,;:!?()\[\]]+)")
RESTRICTION = re.compile(r"不|未|没|别|只|仅|除非|如果|前提|必须|才能|取决于|但|\b(?:not|only|unless|without|if|except)\b", re.I)
TEASER = re.compile(r"(?:看完就[懂会]|一起[来看看了解]+|(?:建议|记得)收藏|新手必看)[！!。]?$")
DANGLING = re.compile(r"(?:[和与及或等]|\b(?:and|or|with|from|to|etc))$", re.I)
ENUMERATION = re.compile(r"[A-Za-z][\w+.#-]*(?:[、，,]\s*[A-Za-z][\w+.#-]*)+\s*等\s*(?=\d+\s*[个种项类])")
PARENTHETICAL = re.compile(r"\s*(?:（([^（）]+)）|\(([^()]+)\))\s*$")
RANGE_EXAMPLE = re.compile(r"从[\w\s]+到[\w\s]+$")
INTRO = re.compile(r"^(?:大家好|今天[我想要来给和跟]|这[篇期次](?:我们|视频)|首先[我们要]|hello\b)", re.I)


def tag_key(tag):
    return tag.lower() if tag.isascii() else tag


def normalized_tags(tags):
    result = {}
    for value in tags or ():
        tag = value.strip().lstrip("#＃").strip()
        if tag:
            result.setdefault(tag_key(tag), tag)
    return list(result.values())


def inline_topics(body):
    return normalized_tags(INLINE_TOPIC.findall(body))


def valid_title(channel, value):
    if not value.strip():
        return False
    rule = rule_for(channel)
    if channel == "douyin":
        return length(value) <= rule["title_max"]
    return (rule["short_title_min"] <= length(value) <= rule["short_title_max"]
            and bool(re.fullmatch(rule["short_title_pattern"], value)))


def generated_titles(raw, *, facts=None):
    from .text_script import simplified

    values = raw.get("manual_titles")
    if not isinstance(values, dict):
        return {}
    def numbers(text):
        return set(re.findall(r"\d+(?:\.\d+)*", unicodedata.normalize("NFKC", text)))

    source_numbers = numbers(facts) if facts is not None else None
    result = {}
    for channel in ("douyin", "wechat_channels"):
        value = values.get(channel)
        if isinstance(value, str) and len(value) <= 100:
            value = simplified(value).strip()
            if (valid_title(channel, value) and not re.search(r"[\r\n\t]", value) and re.search(r"[^\W\d_]", value)
                    and (source_numbers is None or numbers(value) <= source_numbers)
                    and not DANGLING.search(value) and not TEASER.fullmatch(value) and not INTRO.match(value)):
                result[channel] = value
    return result


def _shorten_title(channel, title, body):
    # Work with complete phrases. Exact slicing would drop qualifiers or split
    # words, so an uncertain result stays empty for the editor.
    def phrases(line):
        line = line.strip().rstrip("。！!，,、；;：:").rstrip()
        yield line
        prefix = PARENTHETICAL.search(line)
        if prefix and not RESTRICTION.search(prefix.group(0)):
            line = line[:prefix.start()].rstrip()
            yield line
        yield ENUMERATION.sub("", line)
        base, *suffix = re.split(r"[，,；;｜|]", line)
        if suffix and all(TEASER.fullmatch(part.strip()) for part in suffix):
            yield ENUMERATION.sub("", base).strip()
        elif len(suffix) == 1 and ENUMERATION.search(base) and RANGE_EXAMPLE.fullmatch(suffix[0].strip()):
            yield ENUMERATION.sub("", base).strip()

    if RESTRICTION.search(title):
        lines = [title]
    else:
        # A standalone opening sentence can supply a short topic for an empty
        # or unhelpful title. A later clause is never cut out of that sentence.
        opening = re.split(r"[。！？!\n]", body.strip(), maxsplit=1)[0]
        lines = [title, opening] if not RESTRICTION.search(body) else [title]
    for line in lines:
        for phrase in phrases(line):
            if (not (RESTRICTION.search(line) and phrase != line.strip().rstrip("。！!，,、；;：:").rstrip())
                    and length(phrase) >= 6 and not DANGLING.search(phrase)
                    and not TEASER.fullmatch(phrase) and not INTRO.match(phrase) and re.search(r"[^\W\d_]", phrase)
                    and valid_title(channel, phrase)):
                return phrase
    return ""


def prepare_copy(platform, copy, *, explicit=(), candidates=None):
    channel = canonical(platform)
    result = dict(copy)
    if channel not in TAG_LIMITS:
        return result
    limit = TAG_LIMITS[channel]
    if "tags" not in explicit:
        result["tags"] = normalized_tags(copy["tags"])[:limit]
    if channel == "kuaishou":
        return result
    field = "title" if channel == "douyin" else "short_title"
    if field in explicit:
        return result
    original = copy[field] or copy["title"]
    candidate = (candidates or {}).get(channel, "")
    result[field] = (original if valid_title(channel, original) else candidate if valid_title(channel, candidate)
                     else _shorten_title(channel, original, copy["body"]))
    return result


def copy_guidance(platform, copy, *, prepared=False):
    channel = canonical(platform)
    if channel not in TAG_LIMITS:
        return None
    rule = rule_for(channel)
    inline = inline_topics(copy["body"])
    tags = normalized_tags(copy["tags"])
    inline_keys = {tag_key(tag) for tag in inline}
    missing = [tag for tag in tags if tag_key(tag) not in inline_keys]
    combined = inline + missing
    limit = TAG_LIMITS[channel]
    issues = []
    field = "title" if channel == "douyin" else "short_title"
    title = copy[field]
    count = length(title)
    maximum = rule["title_max"] if channel == "douyin" else rule.get("short_title_max")
    minimum = 1 if channel == "douyin" else rule.get("short_title_min")
    if maximum:
        if not title.strip():
            issues.append("需补标题" if channel == "douyin" else "短标题可补充")
        elif count > maximum:
            issues.append(f"{'标题' if field == 'title' else '短标题'}超出 {count - maximum} 个字符")
        elif minimum and count < minimum:
            issues.append(f"短标题还差 {minimum - count} 个字符，也可留空")
        elif not valid_title(channel, title):
            issues.append("标题含不支持的字符，请调整")
    if limit is not None and len(combined) > limit:
        issues.append(f"正文和标签合计多出 {len(combined) - limit} 个话题")
    if any(re.search(r"[#＃\s]", tag) for tag in tags):
        issues.append("话题请使用不含空格或井号的独立文字")
    if body_max := rule.get("body_max"):
        body = copy["body"]
        if missing:
            body += ("\n\n" if body else "") + " ".join("#" + tag for tag in missing)
        count_body = body_length(channel, body)
        if count_body > body_max:
            issues.append(f"正文和话题合计超出 {count_body - body_max:g} 个字符")
    return {"title_count": count if maximum else None, "title_min": minimum, "title_max": maximum,
            "tag_count": len(tags), "tag_max": limit, "issues": issues,
            **({"copy_tags": tags} if prepared else {})}


def adopt_titles(workspace, creation, source_id, job_id, output):
    titles = generated_titles(output)
    if titles and source_id:
        workspace["_manual_titles"] = {"source_id": source_id, "job_id": job_id, "creation_id": creation["id"],
                                        "revision": creation["revision"], "titles": titles}
    else:
        workspace.pop("_manual_titles", None)


def invalidate_titles(workspace, before, after):
    if any(before.get(key) != after.get(key) for key in ("title", "description")):
        workspace.pop("_manual_titles", None)


def adopted_copy(workspace, creation, source_id, title, body):
    saved = workspace.get("_manual_titles") or {}
    metadata = workspace.get("metadata", {})
    if (saved.get("source_id") == source_id and saved.get("creation_id") == creation["id"]
            and saved.get("revision") == creation["revision"]
            and (metadata.get("title"), metadata.get("description")) == (title, body)):
        return saved
    return {}


def resolve_titles(db, owner, source, media_job_id, media_sha, title, body, preparation=None):
    """Resolve a reference to adopted copy from the current owned workspace."""
    if not source:
        return {}
    if source.kind == "preparation":
        from .app import ApiError

        if preparation is None or not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='publish_preparation_workspaces'").fetchone():
            return {}
        try:
            record = preparation.checked_record(db, owner, source.project_id)
        except ApiError as exc:
            if exc.status not in {404, 409}:
                raise
            return {}
        if (record["media_job_id"] != media_job_id
                or record["video"].get("sha256", media_sha) != media_sha):
            return {}
        saved = adopted_copy(record["workspace"], {"id": record["id"], "revision": record["content_version"]},
                             media_job_id, title, body)
        return saved["titles"] if saved.get("job_id") == source.job_id else {}

    from .production import _current, _stale, _workspace
    from .publishing import PublishingError

    def error(status, code, message):
        return PublishingError(code, message, status)

    try:
        creation = _current(db, owner, source.project_id, error, require=True)
        workspace = _workspace(db, owner, source.project_id)
        source_id = workspace["selected"].get("edit")
        saved = adopted_copy(workspace, creation, source_id, title, body)
        if saved.get("job_id") != source.job_id:
            return {}
        row = db.execute("SELECT value FROM production_jobs WHERE user_id=? AND id=?", (owner, source_id)).fetchone()
        if row:
            edit = json.loads(row["value"])
            if (edit["status"] == "succeeded" and edit["output"].get("media_job_id") == media_job_id
                    and edit["output"].get("sha256") == media_sha
                    and not _stale(db, owner, edit, error)):
                return saved["titles"]
    except PublishingError as exc:
        if exc.status not in {404, 409}:
            raise
    return {}
