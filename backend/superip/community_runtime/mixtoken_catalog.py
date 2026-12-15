"""Server-owned portrait profile. Registration never enables a tenant."""
from .rh_catalog import string, slot
MODEL = "mt-sunburst-2k-edit"
UPSTREAM = "gpt-image-2.5-sunburst"
SIZES = {"9:16": "1440x2560", "16:9": "2560x1440"}
MODELS = {MODEL: {
    "model_code": MODEL, "provider_code": "mixtoken", "operation": "image_edit",
    "display_name": "GPT Image 2.5 Sunburst · 口播形象", "contract_version": "mixtoken-edit-v1",
    "parameter_schema": {"type": "object", "additionalProperties": False,
        "required": ["prompt"], "properties": {"prompt": string(20000),
        "aspectRatio": string(5, "16:9", list(SIZES))}},
    "asset_slots": [{**slot("imageUrls", "image", 1, 3), "max_size": 10*1024*1024}],
    "output_kinds": ["image"], "enabled": False, "legacy": False, "live_verified": False,
    "source_validation_status": "isolated_adapter_verification",
    "default_enabled": False, "implementation_status": "implemented",
    "notes": ["普通版单张2K；每次提交前核价，价格上涨或不明时拒绝付费。会员可采用已授权固定单张售价，供应商实际成本另行核对。"],
}}
