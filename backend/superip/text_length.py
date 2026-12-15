"""Shared, deterministic length limits for generated copy."""
from __future__ import annotations


def count_text(text: str) -> int:
    """Count Unicode code points other than whitespace, including punctuation."""
    return sum(not char.isspace() for char in text)


def custom_target_words(words=None, seconds=None):
    """Convert duration into an approximate writing target."""
    if words is not None:
        return words
    if seconds is None:
        raise ValueError("请填写本次字数或时长")
    return max(1, round(seconds * 4))


def length_policy(target: int) -> dict:
    """Return inclusive integer limits within ten percent of the target."""
    if isinstance(target, bool) or not isinstance(target, int) or target <= 0:
        raise ValueError("目标字数必须为正整数")
    return {"target": target, "min": (target * 9 + 9) // 10, "max": target * 11 // 10,
            "counting": "non_whitespace_codepoints", "tolerance": 0.1}


def length_violation(text: str, target: int) -> dict | None:
    policy = length_policy(target)
    actual = count_text(text)
    if policy["min"] <= actual <= policy["max"]:
        return None
    return {"actual": actual, "min": policy["min"], "max": policy["max"], "target": target}
