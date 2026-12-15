"""Business inputs for source-timed person/product replacement."""
from copy import deepcopy
from typing import Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from pydantic import Field, model_validator

from .cloud_media import CloudMediaError
from .ip_profile import StrictInput


EDIT_MODELS = frozenset({"rh-wan22-character-replace", "rh-wan27-video-edit", "rh-kling-o3-pro-video-edit"})
MODES = {"person": "换成我", "product": "替换商品", "both": "同时替换"}


class ReplacementQuote(StrictInput):
    expected_version: int = Field(ge=1)
    request_id: str = Field(min_length=1, max_length=128, pattern=r"\S")
    mode: Literal["person", "product", "both"]
    person_asset_id: str | None = Field(default=None, min_length=1, max_length=128)
    product_asset_id: str | None = Field(default=None, min_length=1, max_length=128)
    retry_batch_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def selected_assets(self):
        if (self.mode in {"person", "both"}) != bool(self.person_asset_id):
            raise ValueError("请选择自己的形象")
        if (self.mode in {"product", "both"}) != bool(self.product_asset_id):
            raise ValueError("请选择商品图片")
        return self


def edit_parameters(model, shot):
    """An edit uses the input's duration; duration=0 must never become a crop."""
    schema = model.get("parameterSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise CloudMediaError("model_unavailable", "视频替换设置尚未准备好，请联系管理员", 409)
    try:
        def local_refs(value):
            if isinstance(value, dict):
                if "$ref" in value and (not isinstance(value["$ref"], str) or not value["$ref"].startswith("#")):
                    raise ValueError()
                for item in value.values():
                    local_refs(item)
            elif isinstance(value, list):
                for item in value:
                    local_refs(item)
        local_refs(schema)
        Draft202012Validator.check_schema(schema)
        values = deepcopy(shot.parameters)
        properties = schema["properties"]
        if "prompt" in properties:
            if "prompt" in values and values["prompt"] != shot.prompt:
                raise ValueError()
            values["prompt"] = shot.prompt
        for key, definition in properties.items():
            if key not in values and "default" in definition:
                values[key] = deepcopy(definition["default"])
        Draft202012Validator(schema).validate(values)
        if "duration" in values and values["duration"] != "0":
            raise ValueError()
        return values
    except (SchemaError, ValidationError, ValueError, KeyError, TypeError):
        raise CloudMediaError("invalid_parameters", "替换设置已变化，请重新选择素材后生成", 409) from None
