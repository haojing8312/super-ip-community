"""Capabilities of connected speech adapters; provider documentation alone is not support."""
from __future__ import annotations

import math
import re
from copy import deepcopy
from decimal import Decimal

from .media_runner import MediaFailure

CONTROL_REVISION = "speech-controls-v1"
# Existing local quote request bound, not a RunningHub/IndexTTS2 model limit.
# One 4303-character request produced complete 724-second audio on 2026-10-22.
DEFAULT_CLOUD_TEXT_LIMIT = 12000
ORDINARY_SPEECH_MODEL = "aihotbear-tts"
EMOTIONS = ["neutral", "normal", "happy", "angry", "sad"]
SPEECH_DEFAULTS = {
    "model_code": "provider-default", "speed": 1, "emotion": "neutral",
    "pitch": 0, "volume": 1, "emotion_audio_asset_id": None,
    "emotion_prompt": None, "emotion_strength": None, "dialect": None,
    "model_parameters": {},
}
MODEL_PARAMETERS = frozenset({"accuracy", "model", "need_noise_reduction", "need_volume_normalization", "language_boost"})
# Reserved synthesis markup must not fall through to a plain-text engine.
MARKUP = re.compile(r"<#|</?(?:speak|break|prosody|emphasis|phoneme|say-as)\b|\[\[(?:pause|停顿)(?=[:= \]])|\[(?:停顿|暂停|pause)\s*[:=]?\s*\d+(?:\.\d+)?\s*(?:ms|毫秒|s|秒)\]", re.IGNORECASE)


def speech_values(values: dict) -> dict:
    """Canonical controls bound to the quote, including default compatibility."""
    result = {key: deepcopy(values.get(key, default)) for key, default in SPEECH_DEFAULTS.items()}
    result["model_code"] = result["model_code"] or "provider-default"
    if result["emotion"] == "normal":
        result["emotion"] = "neutral"
    return result


def generation_speech_profile(model: dict) -> dict | None:
    """Use only explicit adapter capabilities, never infer support from a name."""
    declared = model.get("speechControls")
    if (model.get("operation") != "audio_generate" or not isinstance(declared, dict)
            or declared.get("voiceReference", {}).get("slot") != "audio"):
        return None
    profile = speech_profile("cloud", provider="runninghub")
    profile.update(model_id=model["modelCode"], label=model.get("name", model["modelCode"]),
                   revision="runninghub-speech-v1", max_text_length=declared.get("text", {}).get("maxLength", 2000))
    schema = model.get("parameterSchema") or {}
    properties = schema.get("properties", schema)
    public_fields = {"type", "minimum", "maximum", "multipleOf", "minLength", "maxLength", "enum", "default", "title"}
    profile["controls"]["parameters"] = {
        key: {field: deepcopy(value) for field, value in properties[key].items() if field in public_fields}
        for key in MODEL_PARAMETERS
        if key in properties and declared.get(key, {}).get("supported") is True
        and declared[key].get("parameter") == key
    }
    for source, target in (("speed", "speed"), ("pitch", "pitch"), ("volume", "volume"),
                           ("emotion", "emotion"), ("emotionAudio", "emotion_reference"),
                           ("emotionPrompt", "emotion_prompt"), ("emotionStrength", "emotion_strength"),
                           ("dialect", "dialect")):
        rule = declared.get(source) or {}
        if rule.get("supported") is not True:
            continue
        control = {key: rule[key] for key in ("supported", "parameter", "slot", "method", "default", "step", "required") if key in rule}
        for external, internal in (("minimum", "min"), ("maximum", "max"), ("maxLength", "max_length")):
            if external in rule:
                control[internal] = rule[external]
        if isinstance(rule.get("options"), list):
            control["choices"] = [item["value"] for item in rule["options"]]
            control["options"] = rule["options"]
        if target == "speed":
            control["detail"] = "音频生成后调整语速，保持音高。" if rule.get("method") == "postprocess" else ""
        profile["controls"][target] = control
    return profile


def speech_profile(execution: str, capability: dict | None = None, provider: str = "") -> dict:
    local = execution == "local"
    capability = capability or {}
    speed = capability.get("speed") or {}
    emotion = capability.get("emotion") or {}
    supports_emotion = local and emotion.get("supported") is True
    return {
        "revision": CONTROL_REVISION, "execution": execution,
        "provider": capability.get("engine", "indextts2-cli") if local else provider or "configured-cloud",
        "model_id": capability.get("model", "IndexTTS2") if local else "provider-default",
        "label": capability.get("model", "IndexTTS2") if local else "云端声音模型",
        **({"max_text_length": DEFAULT_CLOUD_TEXT_LIMIT} if not local else {}),
        "controls": {
            "speed": {"supported": local and speed.get("supported") is True, "default": 1,
                      "min": speed.get("min", .5) if local else 1, "max": speed.get("max", 2) if local else 1,
                      "step": .05, "method": "postprocess" if local and speed.get("supported") else "fixed",
                      "detail": "音频生成后调整语速，保持音高。" if local else "当前声音仅支持标准语速。"},
            "emotion": {"supported": supports_emotion, "default": "neutral", "choices": EMOTIONS if supports_emotion else ["neutral", "normal"],
                        "method": "native" if supports_emotion else "fixed", "detail": "使用已安装的文本情绪组件。" if supports_emotion else "当前模型使用自然表达。"},
            "pitch": {"supported": False, "default": 0, "unit": "semitones", "method": "unsupported", "detail": "当前声音暂不支持调整音高。"},
            "prosody": {"supported": False, "method": "unsupported", "detail": "当前声音暂不支持调整语调和说话方式。"},
            "pauses": {"supported": False, "unit": "milliseconds", "method": "unsupported", "syntaxes": [], "detail": "暂不支持指定停顿时长；可用标点和换行自然断句。"},
        },
    }


def ordinary_speech_profile() -> dict:
    """An explicit provider choice, never a reinterpretation of historical defaults."""
    profile = speech_profile("cloud", provider="aihotbear")
    profile.update(model_id=ORDINARY_SPEECH_MODEL, label="普通版", revision="ordinary-speech-v1", max_text_length=10000)
    return profile


def validate_speech_controls(profile: dict, *, text: str, speed: float = 1, emotion: str = "neutral",
                             pitch: float = 0, volume: float = 1,
                             emotion_audio_asset_id: str | None = None,
                             emotion_prompt: str | None = None,
                             emotion_strength: float | None = None, dialect: str | None = None,
                             model_parameters: dict | None = None) -> None:
    controls = profile["controls"]
    if len(text) > profile.get("max_text_length", 12000):
        raise MediaFailure("invalid_text", "配音文本超出当前可提交长度，请缩短后重试")
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed):
        raise MediaFailure("invalid_speed", "语速必须是有效数字")
    rate = controls["speed"]
    if not rate["supported"] and speed != rate["default"]:
        raise MediaFailure("unsupported_speed", "当前模型不支持所选语速，请明确改用标准语速或切换模型")
    if rate["supported"] and not rate["min"] <= speed <= rate["max"]:
        raise MediaFailure("invalid_speed", "所选语速超出当前模型支持范围")
    tone = controls["emotion"]
    if not tone["supported"] and emotion not in {"neutral", "normal", "natural", "自然", "默认", ""}:
        raise MediaFailure("unsupported_emotion", "当前模型不支持所选表达情绪，请明确改用自然表达或切换模型")
    if profile.get("execution") == "cloud" and tone["supported"] and emotion not in tone.get("choices", []):
        raise MediaFailure("unsupported_emotion", "当前模型不支持所选表达情绪，请重新选择")
    for key, value, default, label in (("pitch", pitch, 0, "音高"), ("volume", volume, 1, "音量"),
                                        ("emotion_strength", emotion_strength, None, "情绪强度")):
        rule = controls.get(key) or {"supported": False}
        if value is None and default is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise MediaFailure("invalid_" + key, label + "必须是有效数字")
        if not rule.get("supported") and value != default:
            raise MediaFailure("unsupported_" + key, "当前模型不支持调整" + label)
        if rule.get("supported") and not rule["min"] <= value <= rule["max"]:
            raise MediaFailure("invalid_" + key, label + "超出当前模型支持范围")
    for key, value, label in (("emotion_audio", emotion_audio_asset_id, "情绪参考音频"),
                              ("emotion_prompt", emotion_prompt, "情绪描述")):
        if value is not None:
            rule = controls.get("emotion_reference" if key == "emotion_audio" else key) or {}
            if not rule.get("supported"):
                raise MediaFailure("unsupported_" + key, "当前模型不支持" + label)
            if not isinstance(value, str) or not value.strip() or len(value) > rule.get("max_length", 2000):
                raise MediaFailure("invalid_" + key, label + "内容无效")
    if dialect is not None:
        rule = controls.get("dialect") or {}
        if not rule.get("supported") or dialect not in rule.get("choices", []):
            raise MediaFailure("unsupported_dialect", "当前模型不支持所选方言")
    validate_model_parameters(profile, model_parameters or {})
    if MARKUP.search(text) and not controls["pauses"]["supported"]:
        raise MediaFailure("unsupported_speech_markup", "稿件包含不支持的语音控制标记，请移除这些标记后生成")


def validate_model_parameters(profile: dict, parameters: dict) -> None:
    """Check explicit model settings before any quote or reference upload."""
    available = profile.get("controls", {}).get("parameters", {})
    if not isinstance(parameters, dict) or set(parameters) - set(available) or set(parameters) - MODEL_PARAMETERS:
        raise MediaFailure("unsupported_model_parameter", "当前模型不支持所选声音设置，请重新选择")
    for key, value in parameters.items():
        rule = available[key]
        kind = rule.get("type")
        valid = (type(value) is bool if kind == "boolean" else
                 isinstance(value, str) if kind == "string" else
                 type(value) is int if kind == "integer" else
                 type(value) in {int, float} and math.isfinite(value) if kind == "number" else False)
        if valid and isinstance(value, str):
            valid = rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", 1000)
        if valid and type(value) in {int, float}:
            valid = rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf)
            if valid and rule.get("multipleOf"):
                valid = Decimal(str(value)) % Decimal(str(rule["multipleOf"])) == 0
        if valid and "enum" in rule:
            valid = value in rule["enum"]
        if not valid:
            raise MediaFailure("invalid_model_parameter", "声音设置超出当前模型支持范围，请重新选择")
