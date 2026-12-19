"""Scene recipes compose owned assets; provider nodes remain server-only."""
from copy import deepcopy
from .ai_policies import render_policy
from typing import Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from pydantic import Field, model_serializer, model_validator

from .cloud_media import CloudMediaError
from .ip_profile import StrictInput

from .viral_contract import VIRAL_RECIPES, ViralDirection, compile_direction, validate_direction
from .video_scene_contract import VIDEO_RECIPES, validate_draft as validate_video_draft

Scenario = Literal["store_visit", "commerce", "walking", "dance", "omni_reference", "viral"]
Recipe = Literal["reference_remake", "motion_replica", "product_presenter", "person_swap", "person_replace", "background_edit", "visual_edit", "multiref_extended", "walking_presenter", "dance_imitation", "image_reference", "multimodal_creation", "multiref_creation", "viral_edit", "viral_story", "viral_max"]
ROLES = ("store", "people", "products", "target", "images", "audio", "videos", "narration")
RECIPES = {
    "reference_remake": {"name": "参考重制", "model": "rh-multimodal-video", "scenes": ["store_visit", "commerce"], "roles": ["store", "people", "products", "images", "audio"], "script": True, "reference": True, "max_seconds": 30, "sound": ["generated", "silent"]},
    "motion_replica": {"name": "按动作复刻", "model": "rh-ecommerce-replica", "scenes": ["commerce"], "roles": ["target"], "script": False, "reference": True, "max_seconds": 60, "sound": ["original", "silent"]},
    "product_presenter": {"name": "商品讲解", "model": "rh-product-avatar", "scenes": ["commerce"], "roles": ["store", "people", "products"], "script": True, "reference": False, "max_seconds": 30, "sound": ["generated", "silent"]},
    "person_swap": {"name": "替换人物", "model": "rh-video-swap", "scenes": ["store_visit", "commerce"], "roles": ["people"], "script": False, "reference": True, "max_seconds": 35, "sound": ["original", "silent"]},
    "person_replace": {"name": "人物替换", "model": "rh-person-replace-workflow", "scenes": ["store_visit", "commerce"], "roles": ["people"], "script": False, "reference": True, "max_seconds": 10, "sound": ["original", "silent"]},
    "background_edit": {"name": "修改场景", "model": "rh-background-replace", "scenes": ["store_visit", "commerce"], "roles": [], "script": False, "reference": True, "max_seconds": 10, "sound": ["original", "silent"]},
    "visual_edit": {"name": "编辑画面", "model": "rh-bernini-video-edit", "scenes": ["store_visit", "commerce"], "roles": [], "script": False, "reference": True, "max_seconds": 10, "sound": ["original", "silent"]},
    "multiref_extended": {"name": "更多参考素材", "model": "rh-shortdrama-reference", "scenes": ["store_visit", "commerce"], "roles": ["store", "people", "products", "images", "audio", "videos"], "script": True, "reference": True, "max_seconds": 60, "sound": ["generated", "silent"]},
}
RECIPES.update(VIDEO_RECIPES)
RECIPES.update(VIRAL_RECIPES)
MODEL_CODES = frozenset(r["model"] for r in RECIPES.values())


def fail(code, message, status=409):
    return CloudMediaError(code, message, status)


class RoleAssets(StrictInput):
    narration: list[str] = Field(default_factory=list, max_length=1)
    store: list[str] = Field(default_factory=list, max_length=9)
    people: list[str] = Field(default_factory=list, max_length=2)
    products: list[str] = Field(default_factory=list, max_length=9)
    target: list[str] = Field(default_factory=list, max_length=1)
    images: list[str] = Field(default_factory=list, max_length=9)
    audio: list[str] = Field(default_factory=list, max_length=3)
    videos: list[str] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def identifiers(self):
        for values in self.model_dump().values():
            if any(not value.strip() or len(value) > 256 for value in values) or len(values) != len(set(values)):
                raise ValueError("素材编号无效或重复")
        return self


class ScenarioDraft(StrictInput):
    recipe: Recipe
    roles: RoleAssets = Field(default_factory=RoleAssets)
    start_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    duration_seconds: int = Field(default=5, ge=1, le=60)
    script: str = Field(default="", max_length=12000)
    instructions: str = Field(default="", max_length=12000)
    facts: str = Field(default="", max_length=5000)
    sound: Literal["generated", "original", "silent"] = "silent"
    parameters: dict = Field(default_factory=dict)
    direction: ViralDirection | None = None

    @model_serializer(mode="wrap")
    def serialize_draft(self, handler):
        # Existing jobs hash their exact saved draft; never inject a missing key.
        data = handler(self)
        if self.direction is None:
            data.pop("direction", None)
        return data


class DraftSave(StrictInput):
    expected_version: int = Field(ge=1)
    draft: ScenarioDraft


class ScenarioQuote(StrictInput):
    expected_version: int = Field(ge=1)
    request_id: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class SelectResult(StrictInput):
    expected_version: int = Field(ge=1)
    batch_id: str = Field(min_length=1, max_length=128)


def draft_rules(scenario, draft, *, complete=False):
    recipe = RECIPES[draft.recipe]
    if scenario not in recipe["scenes"]:
        raise fail("unsupported_recipe", "请选择当前页面支持的制作方式")
    if draft.direction is not None and draft.recipe not in VIRAL_RECIPES:
        raise fail("unsupported_direction", "只有爆款视频复刻支持标记和分镜设置")
    if draft.sound not in recipe["sound"]:
        raise fail("unsupported_sound", "这项制作方式不支持所选声音处理，请重新选择")
    if draft.script.strip() and not recipe["script"]:
        raise fail("unsupported_script", "当前方式只修改画面；使用新台词请选择参考重制或商品讲解")
    if draft.facts.strip() and not recipe["script"]:
        raise fail("unsupported_facts", "当前方式不使用业务资料，请选择参考重制或商品讲解")
    if draft.instructions.strip() and draft.recipe in {"motion_replica", "person_swap"}:
        raise fail("unsupported_instructions", "当前方式只支持替换主体设置，不支持额外画面要求")
    roles = draft.roles.model_dump()
    if draft.recipe in VIDEO_RECIPES:
        validate_video_draft(draft, complete, fail)
    if any(values for role, values in roles.items() if role not in recipe["roles"]):
        raise fail("unsupported_role", "包含当前方式不使用的素材，请重新选择制作方式")
    if draft.duration_seconds > recipe["max_seconds"]:
        raise fail("invalid_duration", "本次时长超过当前方式支持范围，请选择较短片段")
    if draft.recipe in VIRAL_RECIPES:
        if draft.recipe == "viral_max" and draft.start_seconds:
            raise fail("invalid_start", "多图成片不使用参考片段起点，请设为零")
        if complete:
            validate_direction(draft, fail)
        return recipe
    if not recipe["reference"] and draft.start_seconds:
        raise fail("invalid_start", "商品讲解不使用参考片段起点，请设为零")
    if complete:
        required = {"motion_replica": {"target": 1}, "product_presenter": {"store": 1, "people": 1, "products": 1},
                    "person_swap": {"people": 1}, "person_replace": {"people": 1}}.get(draft.recipe, {})
        if draft.recipe in {"reference_remake", "multiref_extended"}:
            required["store" if scenario == "store_visit" else "products"] = 1
        if any(len(roles[role]) < count for role, count in required.items()):
            raise fail("assets_required", "请先添加本次制作需要的素材")
        if draft.recipe == "product_presenter" and any(len(roles[r]) != 1 for r in ("store", "people", "products")):
            raise fail("invalid_asset_count", "商品讲解需要背景、人物和商品各一张图片")
        if draft.recipe == "person_replace" and len(roles["people"]) != 1:
            raise fail("invalid_asset_count", "人物替换每次请选择一个人物")
        if recipe["script"] and not (draft.script.strip() or draft.instructions.strip()):
            raise fail("script_required", "请填写台词或画面要求")
        if draft.recipe in {"background_edit", "visual_edit"} and not draft.instructions.strip():
            raise fail("instructions_required", "请填写你希望怎样修改画面")
    return recipe


def compile_prompt(draft, references):
    if draft.recipe in VIRAL_RECIPES:
        return compile_direction(draft, references, fail)
    parts = [draft.instructions.strip()]
    images = [item for item in references if item["kind"] == "image"]
    if draft.recipe == "product_presenter":
        images.sort(key=lambda item: ("people", "products", "store").index(item["role"]))
    labels = {"store": "自己的门店或背景", "people": "自己的人物", "products": "自己的商品或菜品", "images": "补充参考画面"}
    for index, item in enumerate(images, 1):
        parts.append(render_policy("replica.reference", None, {"v0": index, "v1": labels.get(item["role"], "目标画面")}))
    if draft.script.strip():
        parts.append("本次台词：\n" + draft.script.strip())
    if draft.facts.strip():
        parts.append("本次提供的业务资料：\n" + draft.facts.strip())
    return "\n".join(part for part in parts if part) or render_policy("replica.default", None)


def parameters(model, shot):
    """Specialized workflows have seconds/subject, unlike standard model APIs."""
    schema = deepcopy(model["parameterSchema"])
    props = schema.get("properties", {})
    values = deepcopy(shot.parameters)
    if set(values) - set(props):
        raise fail("invalid_parameters", "包含当前方式不支持的制作设置")
    duration_key = next((key for key in ("seconds", "durationSeconds", "duration") if key in props), None)
    audio_driven = model["modelCode"] == "rh-walking-avatar"
    if duration_key is None and not audio_driven:
        raise fail("model_unavailable", "当前方式缺少时长设置，请联系管理员")
    if audio_driven and duration_key in values:
        raise fail("unsupported_duration", "走路口播按所选配音长度制作，请不要另外设置秒数")
    if "prompt" in props:
        if "prompt" in values and values["prompt"] != shot.prompt:
            raise fail("invalid_parameters", "画面要求与本次制作设置不一致")
        values["prompt"] = shot.prompt
    if not audio_driven:
        value = shot.duration_seconds
        normalized = str(int(value)) if props[duration_key].get("type") == "string" else int(value) if float(value).is_integer() else value
        if duration_key in values and str(values[duration_key]) != str(normalized):
            raise fail("invalid_duration", "所选片段时长与制作设置不一致")
        values[duration_key] = normalized
    for key, spec in props.items():
        if audio_driven and key == duration_key:
            continue
        if key not in values and "default" in spec:
            values[key] = deepcopy(spec["default"])
    try:
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(values)
    except ValidationError as exc:
        if exc.validator == "maxLength":
            raise fail("text_too_long", "台词与画面要求合计超过所选模型文字上限，请缩短或分段") from None
        raise fail("invalid_parameters", "素材或参数不符合当前方式要求，请调整后重试") from None
    except (SchemaError, ValueError, TypeError):
        raise fail("invalid_parameters", "素材或参数不符合当前方式要求，请调整后重试") from None
    return values
