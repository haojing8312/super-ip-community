"""Only derive absent tags from this video's own hashtag text."""
import re

from .bilibili import split_tags


def topic_tags(body):
    tags = []
    for line in body.splitlines():
        match = re.search(r"(?:^|\s)[#＃]", line)
        if match:
            suffix = re.split(r"[。！？!?；;]", line[match.start():].strip(), maxsplit=1)[0]
            tags.extend(split_tags(suffix))
    return list(dict.fromkeys(tags))


def with_tags(platform, account_id, option, body):
    result = dict(option)
    if platform == "bilibili" and account_id.startswith("browser:") and "tags" not in result:
        result["tags"] = " ".join("#" + tag for tag in topic_tags(body))
    return result
