"""Public generation contracts for the authenticated Admin media client."""
from decimal import Decimal
import json
import math
import re

from .cloud_media import CloudMediaError, CloudUnavailableError, _encoded, _identifier, _points, _sha

GENERATION_OPERATIONS = frozenset({
    "image_generate", "image_edit", "audio_generate", "audio_transform",
    "video_generate", "video_transform", "media_analyze",
})


def _invalid():
    return CloudUnavailableError("cloud_response_invalid", "生成服务返回的信息不完整，请稍后重试", 502)


def public_speech_controls(value):
    """Only semantic controls cross the member boundary, never provider state."""
    if not isinstance(value, dict):
        return {}
    allowed = {"voiceReference", "text", "dialect", "speed", "emotionAudio", "emotion", "pitch", "volume", "prosody", "pauses",
               "accuracy", "model", "need_noise_reduction", "need_volume_normalization", "language_boost"}
    fields = {"supported", "required", "parameter", "slot", "method", "minimum", "maximum", "min", "max",
              "default", "step", "unit", "label", "description", "maxLength", "choices", "enum", "options"}
    output = {}
    for name in allowed:
        control = value.get(name)
        if not isinstance(control, dict):
            continue
        clean = {}
        for key in fields & control.keys():
            item = control[key]
            if type(item) is bool or item is None or isinstance(item, str) and len(item) <= 1024:
                clean[key] = item
            elif type(item) in {int, float} and math.isfinite(item):
                clean[key] = item
            elif key in {"choices", "enum"} and isinstance(item, list) and len(item) <= 128 and all(
                    isinstance(entry, str) and len(entry) <= 256 for entry in item):
                clean[key] = item
            elif key == "options" and isinstance(item, list) and len(item) <= 128 and all(
                    isinstance(entry, dict) and isinstance(entry.get("value"), str) and isinstance(entry.get("label"), str)
                    and len(entry["value"]) <= 256 and len(entry["label"]) <= 256 for entry in item):
                clean[key] = [{"value": entry["value"], "label": entry["label"]} for entry in item]
        output[name] = clean
    return output


def public_billing(value):
    if not isinstance(value, dict) or value.get("mode") != "actual_cost_v1":
        raise _invalid()
    result = {"mode": "actual_cost_v1"}
    if "reservationMode" in value:
        if value["reservationMode"] != "initial_hold_v1":
            raise _invalid()
        result["reservationMode"] = value["reservationMode"]
    status = value.get("status")
    if status is not None:
        if status not in {"reserved", "captured", "awaiting_cost", "awaiting_funds"}:
            raise _invalid()
        result["status"] = status
    for key in ("reservedPoints", "finalPoints", "additionalPoints"):
        if key in value:
            result[key] = _points(value[key])
            if Decimal(result[key]) > 1_000_000:
                raise _invalid()
    if status in {"captured", "awaiting_funds"} and "finalPoints" not in result:
        raise _invalid()
    return result


def public_result(value):
    if not isinstance(value, dict):
        raise _invalid()
    result = {}
    if "modelCode" in value:
        result["modelCode"] = _identifier(value["modelCode"], "模型编号")
    if "assetId" in value:
        result["assetId"] = _identifier(value["assetId"], "结果编号")
    if "items" in value:
        items = value["items"]
        if not isinstance(items, list) or len(items) > 64:
            raise _invalid()
        result["items"] = []
        seen = set()
        for item in items:
            if (not isinstance(item, dict) or type(item.get("index")) is not int
                    or not 0 <= item["index"] < 64 or item["index"] in seen
                    or item.get("kind") not in {"image", "audio", "video", "text"}
                    or type(item.get("size")) is not int or item["size"] < 1
                    or not isinstance(item.get("mime"), str) or len(item["mime"]) > 128):
                raise _invalid()
            seen.add(item["index"])
            clean = {"index": item["index"], "assetId": _identifier(item.get("assetId"), "结果编号"),
                     "kind": item["kind"], "mime": item["mime"], "size": item["size"],
                     "sha256": _sha(item.get("sha256"))}
            for key in ("width", "height"):
                if key in item:
                    if type(item[key]) is not int or not 0 < item[key] <= 100_000:
                        raise _invalid()
                    clean[key] = item[key]
            if "durationSeconds" in item:
                duration = Decimal(_points(item["durationSeconds"]))
                if duration > 86400:
                    raise _invalid()
                clean["durationSeconds"] = float(duration)
            result["items"].append(clean)
        if result.get("assetId") and items and result["assetId"] not in {i["assetId"] for i in result["items"]}:
            raise _invalid()
    if value.get("billing") is not None:
        result["billing"] = public_billing(value["billing"])
    return result


def generation_models(service, user_key):
    try:
        value = service._json_request(user_key, "GET", "/api/v1/media/generation/models")
    except CloudMediaError as exc:
        if exc.status == 404:
            # Older Admin deployments have no generation catalog yet. History
            # stays readable while new submissions remain unavailable.
            return {"models": []}
        raise
    if not isinstance(value, dict) or not isinstance(value.get("models"), list) or len(value["models"]) > 256:
        raise _invalid()
    models, seen = [], set()
    for model in value["models"]:
        if (not isinstance(model, dict) or model.get("operation") not in GENERATION_OPERATIONS
                or type(model.get("enabled")) is not bool
                or not isinstance(model.get("parameterSchema"), dict)
                or not isinstance(model.get("assetSlots"), list)
                or not isinstance(model.get("outputKinds"), list)):
            raise _invalid()
        code = _identifier(model.get("modelCode"), "模型编号")
        if code in seen:
            raise _invalid()
        seen.add(code)
        clean = {key: model[key] for key in ("modelCode", "operation", "enabled", "parameterSchema", "assetSlots", "outputKinds")}
        clean["name"] = str(model.get("name") or code)[:160]
        clean["billingMode"] = "actual_cost_v1"
        if isinstance(model.get("speechControls"), dict):
            clean["speechControls"] = public_speech_controls(model["speechControls"])
        if not clean["enabled"]:
            clean["unavailableReason"] = "当前模型尚未开放，请联系管理员配置后重试。"
        models.append(clean)
    return {"models": models}


def generation_quote(service, user_key, model_code, parameters, assets, request_id):
    model_code = _identifier(model_code, "模型编号")
    request_id = _identifier(request_id, "请求编号")
    if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", model_code) or not isinstance(parameters, dict)
            or not isinstance(assets, list) or len(assets) > 20):
        raise CloudMediaError("invalid_request", "生成参数不完整，请检查后重试")
    for item in assets:
        if not isinstance(item, dict) or set(item) != {"slot", "assetId"}:
            raise CloudMediaError("invalid_request", "请选择已上传的参考素材")
        _identifier(item["slot"], "参考位置")
        _identifier(item["assetId"], "素材编号")
    try:
        payload = json.loads(_encoded({"requestId": request_id, "modelCode": model_code,
                                      "parameters": parameters, "assets": assets}))
    except (ValueError, TypeError):
        raise CloudMediaError("invalid_request", "生成参数不合法") from None
    if len(_encoded(payload).encode()) > 256 * 1024:
        raise CloudMediaError("invalid_request", "生成内容过长，请缩短后重试")
    with service._request_lock(user_key, "generation-quote", request_id):
        raw = service._object(service._json_request(user_key, "POST", "/api/v1/media/generation/quotes", json=payload),
                              ("id", "operation", "points", "expiresAt", "inputDigest", "billing"))
        if raw["operation"] not in GENERATION_OPERATIONS:
            raise _invalid()
        value = {"id": _identifier(raw["id"], "报价编号"), "operation": raw["operation"],
                 "points": _points(raw["points"]), "expiresAt": raw["expiresAt"],
                 "inputDigest": _sha(raw["inputDigest"]), "billing": public_billing(raw["billing"])}
        if Decimal(value["points"]) > 1_000_000:
            raise _invalid()
        with service._db(write=True) as db:
            db.execute("INSERT INTO cloud_media_quotes VALUES(?,?,?,?) ON CONFLICT(user_key,quote_id) DO UPDATE SET payload=excluded.payload,value=excluded.value",
                       (user_key, value["id"], _encoded(payload), _encoded(value)))
        return value
