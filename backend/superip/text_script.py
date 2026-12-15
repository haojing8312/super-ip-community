"""Simplified Chinese for new generated copy; never applied by history readers."""
from copy import deepcopy
from functools import lru_cache
import re
from threading import RLock

from opencc import OpenCC

TEXT_POLICY = "zh-Hans-v1"
SIMPLIFIED_PROMPT = (
    "生成的中文正文、标题、简介、话题和封面文字统一使用简体中文，即使参考资料为繁体或简繁混排。"
    "风格模板不能覆盖此要求。英文、数字、链接与技术标识保持原样；必须逐字引用的原文证据保持原文。"
)
_PROTECTED = re.compile(
    r"```[\s\S]*?```|`[^`\n]+`|(?:https?://|www\.)[^\s<>\"，。！？；、）】]+"
    r"|[A-Za-z]:[\\/][^\s<>\"，。！？；、）】]+"
    r"|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", re.IGNORECASE)
_LOCK = RLock()


@lru_cache(maxsize=1)
def _converter():
    return OpenCC("t2s")


def simplified(text: str) -> str:
    if not text or text.isascii():
        return text
    with _LOCK:
        converter = _converter()
        parts, offset = [], 0
        for match in _PROTECTED.finditer(text):
            parts.extend((converter.convert(text[offset:match.start()]), match.group()))
            offset = match.end()
        parts.append(converter.convert(text[offset:]))
        return "".join(parts)


def fields(value: dict, *, strings=(), lists=()) -> dict:
    """Copy before converting only named prose fields; IDs/evidence stay exact."""
    result = deepcopy(value)
    for key in strings:
        if isinstance(result.get(key), str):
            result[key] = simplified(result[key])
    for key in lists:
        if isinstance(result.get(key), list):
            result[key] = [simplified(item) if isinstance(item, str) else item for item in result[key]]
    return result


def publication(value: dict) -> dict:
    result = fields(value, strings=("title", "description", "short_title"), lists=("tags", "cover_lines"))
    if isinstance(result.get("channel_metadata"), dict):
        result["channel_metadata"] = {key: fields(copy, strings=("title", "description", "short_title"), lists=("tags",))
                                      if isinstance(copy, dict) else copy for key, copy in result["channel_metadata"].items()}
    return result


def transcript(value: dict) -> dict:
    if not isinstance(value, dict):
        return deepcopy(value)  # Let the existing transcript validator report it.
    result = fields(value, strings=("text",))
    if isinstance(result.get("segments"), list):
        result["segments"] = []
        for item in value["segments"]:
            if not isinstance(item, dict):
                result["segments"].append(deepcopy(item))
                continue
            segment = fields(item, strings=("text",))
            words = item.get("words")
            if isinstance(words, list) and all(isinstance(word, dict) and isinstance(word.get("text"), str) for word in words):
                joined = "".join(word["text"] for word in words)
                converted, offset = simplified(joined), 0
                if len(converted) == len(joined):
                    segment["words"] = []
                    for word in words:
                        end = offset + len(word["text"])
                        segment["words"].append({**word, "text": converted[offset:end]})
                        offset = end
                else:
                    # Keep sentence timing; character anchors cannot be invented.
                    segment["words"] = []
            result["segments"].append(segment)
    return result


def learning(value: dict) -> dict:
    result = fields(value, strings=("opportunity", "style_analysis"), lists=("limitations",))
    for key, names in (("topics", ("title", "hook", "angle")), ("candidates", ("title", "body", "notes")),
                       ("findings", ("observation",))):
        result[key] = [fields(item, strings=names) for item in result.get(key, [])]
    if isinstance(result.get("account_profile"), dict):
        result["account_profile"] = {key: fields(item, strings=("conclusion",))
                                     for key, item in result["account_profile"].items()}
    return result


def review(value: dict) -> dict:
    result = fields(value, strings=("optimized_text", "explanation"))
    result["risks"] = [fields(item, strings=("reason", "suggestion")) for item in result.get("risks", [])]
    return result


def create_text_script_router(authenticated):
    """Explicit editor action only; no database writes or model calls."""
    from fastapi import APIRouter, Depends
    from pydantic import BaseModel, Field, model_validator
    router = APIRouter(prefix="/api/text-script")

    class TextInput(BaseModel):
        texts: list[str] = Field(min_length=1, max_length=32)

        @model_validator(mode="after")
        def bounded(self):
            if sum(len(text) for text in self.texts) > 120000:
                raise ValueError("本次转换文字过长，请分段处理")
            return self

    @router.post("/simplify")
    def convert(body: TextInput, auth=Depends(authenticated)):
        return {"texts": [simplified(text) for text in body.texts], "text_policy": TEXT_POLICY}

    return router
