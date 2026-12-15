"""Photo-avatar business API: model selection and provider parameters stay on Admin."""
from decimal import Decimal
import json

from .cloud_media import CloudMediaError, _encoded, _identifier, _points, _sha
from .cloud_generation import _invalid, public_billing

_RATIOS = {"9:16", "16:9", "3:4", "4:3", "1:1", "2:3", "3:2"}
_BASE = "/api/v1/media/avatar-scenes"


def _request(service, user, method, path, **kwargs):
    try:
        return service._json_request(user, method, _BASE + path, **kwargs)
    except CloudMediaError as exc:
        if exc.status == 404 and method == "GET" and path == "/capabilities":
            raise CloudMediaError("avatar_scene_server_upgrade_required",
                                  "服务端尚未支持照片形象生成接口，请联系管理员更新服务后重试", 409) from None
        raise


def capabilities(service, user):
    value = _request(service, user, "GET", "/capabilities")
    if not isinstance(value, dict) or type(value.get("enabled")) is not bool:
        raise _invalid()
    ratios, limit = value.get("aspectRatios"), value.get("maxReferenceBytes")
    name = value.get("displayName")
    if (not isinstance(ratios, list) or len(ratios) > len(_RATIOS)
            or any(not isinstance(ratio, str) or ratio not in _RATIOS for ratio in ratios)
            or len(set(ratios)) != len(ratios) or type(limit) is not int or not 0 <= limit <= 20 * 1024 * 1024
            or not isinstance(name, str) or not name.strip() or len(name) > 200
            or value["enabled"] and (not ratios or not limit)):
        raise _invalid()
    result = {"enabled": value["enabled"], "model_name": name, "aspect_ratios": ratios,
              "max_reference_bytes": limit}
    version = value.get("photoStudioVersion", 0)
    if type(version) is not int or version not in {0, 1}:
        raise _invalid()
    if version:
        result["photo_studio_version"] = version
    if not value["enabled"]:
        result["unavailable_reason"] = "场景生图服务尚未就绪，请联系管理员检查模型和预计费用配置"
    return result


def quote(service, user, reference_asset_id, prompt, aspect_ratio, request_id, *, style=None):
    request_id = _identifier(request_id, "请求编号")
    reference_asset_id = _identifier(reference_asset_id, "人物照片编号")
    if (not isinstance(prompt, str) or not prompt.strip() and style is None or len(prompt) > (2000 if style is not None else 20000)
            or aspect_ratio not in _RATIOS or style is not None and not isinstance(style, dict)):
        raise CloudMediaError("invalid_request", "请提供人物照片、场景描述和画幅")
    payload = {"requestId": request_id, "referenceAssetId": reference_asset_id,
               "prompt": prompt, "aspectRatio": aspect_ratio}
    if style is not None:
        payload["style"] = style
    try:
        payload = json.loads(_encoded(payload))
    except (ValueError, TypeError):
        raise CloudMediaError("invalid_request", "场景内容不合法") from None
    if len(_encoded(payload).encode()) > 256 * 1024:
        raise CloudMediaError("invalid_request", "场景内容过长，请缩短后重试")
    with service._request_lock(user, "avatar-scene-quote", request_id):
        raw = service._object(_request(service, user, "POST", "/quotes", json=payload),
                              ("id", "operation", "points", "expiresAt", "inputDigest", "billing"))
        if raw["operation"] != "image_edit" or not isinstance(raw["expiresAt"], str):
            raise _invalid()
        value = {"id": _identifier(raw["id"], "报价编号"), "operation": raw["operation"],
                 "points": _points(raw["points"]), "expiresAt": raw["expiresAt"],
                 "inputDigest": _sha(raw["inputDigest"]), "billing": public_billing(raw["billing"])}
        if Decimal(value["points"]) > 1_000_000:
            raise _invalid()
        if value["billing"].get("reservationMode") == "initial_hold_v1":
            raise CloudMediaError("avatar_style_pricing_unconfigured", "场景生图尚未配置预计总费用，请联系管理员配置后重新确认", 409)
        with service._db(write=True) as db:
            db.execute("INSERT INTO cloud_media_quotes VALUES(?,?,?,?) ON CONFLICT(user_key,quote_id) DO UPDATE SET payload=excluded.payload,value=excluded.value",
                       (user, value["id"], _encoded(payload), _encoded(value)))
        return value
