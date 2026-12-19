"""Versioned scene drafts steer existing RunningHub workflows through their text and media slots."""

from typing import Literal

from pydantic import Field

from .ip_profile import StrictInput


IMAGE_LABELS = {
    "people": "人物形象",
    "images": "要穿着的服装",
    "products": "要展示的商品",
    "store": "场景背景",
}
IMAGE_LIMITS = {"viral_edit": 6, "viral_story": 9, "viral_max": 9}
VIRAL_RECIPES = {
    "viral_edit": {
        "name": "深度复刻",
        "model": "rh-multimodal-video",
        "scenes": ["viral"],
        "roles": [*IMAGE_LABELS, "audio"],
        "script": True,
        "reference": True,
        "max_seconds": 30,
        "sound": ["generated", "silent"],
    },
    "viral_story": {
        "name": "短剧带货",
        "model": "rh-shortdrama-reference",
        "scenes": ["viral"],
        "roles": [*IMAGE_LABELS, "audio"],
        "script": True,
        "reference": True,
        "max_seconds": 60,
        "sound": ["generated", "silent"],
    },
    "viral_max": {
        "name": "多图成片",
        "model": "rh-multiref-video",
        "scenes": ["viral"],
        "roles": list(IMAGE_LABELS),
        "script": True,
        "reference": False,
        "max_seconds": 30,
        "sound": ["generated", "silent"],
    },
}


class Mark(StrictInput):
    # Absolute time in the source. The provider sees only the selected clip.
    time: float = Field(ge=0, allow_inf_nan=False)
    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)
    role: Literal["people", "images", "products", "store", "keep"]
    description: str = Field(default="", max_length=160)


class Beat(StrictInput):
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(ge=0, allow_inf_nan=False)
    visual: str = Field(default="", max_length=600)
    line: str = Field(default="", max_length=600)


class ViralDirection(StrictInput):
    marks: list[Mark] = Field(default_factory=list, max_length=12)
    beats: list[Beat] = Field(default_factory=list, max_length=12)
    preserve: str = Field(default="", max_length=1000)
    goal: str = Field(default="", max_length=300)
    cta: str = Field(default="", max_length=300)
    authorized: bool = False


def validate_direction(draft, fail):
    direction = draft.direction
    if direction is None or not direction.authorized:
        raise fail("authorization_required", "请先确认有权使用参考视频、图片及声音素材")
    count = sum(len(getattr(draft.roles, role)) for role in IMAGE_LABELS)
    limit = IMAGE_LIMITS[draft.recipe]
    if not 1 <= count <= limit:
        raise fail("invalid_asset_count", f"当前方式需要 1 至 {limit} 张图片，请检查各类图片的总数")
    if draft.recipe == "viral_story" and not draft.roles.products:
        raise fail("assets_required", "短剧带货需要单独选择要展示的商品图")
    if draft.recipe == "viral_max" and direction.marks:
        raise fail("unsupported_mark", "多图成片不使用原片标记，请清除标记或改用视频复刻")
    for index, mark in enumerate(direction.marks, 1):
        if not draft.start_seconds <= mark.time <= draft.start_seconds + draft.duration_seconds:
            raise fail("invalid_mark_time", f"标记 {index} 超出所选视频片段，请重新标记或调整片段")
        if mark.role != "keep" and not getattr(draft.roles, mark.role):
            raise fail("mark_missing_asset", f"标记 {index} 缺少对应的{IMAGE_LABELS[mark.role]}图片")
    previous = 0
    for index, beat in enumerate(direction.beats, 1):
        if not previous <= beat.start < beat.end <= draft.duration_seconds:
            raise fail("invalid_beat_time", f"分镜 {index} 时段无效，请按顺序排列，避免重叠或超出片长")
        if not (beat.visual.strip() or beat.line.strip()):
            raise fail("empty_beat", f"请填写分镜 {index} 的画面或台词")
        previous = beat.end
    if not (
        draft.instructions.strip()
        or draft.script.strip()
        or direction.goal.strip()
        or direction.beats
        or direction.marks
    ):
        raise fail("script_required", "请至少填写创作目标、台词或画面要求，也可以添加分镜或标记")


def compile_direction(draft, references, fail):
    """Use RH input order for image numbers, including one file used in two roles."""
    direction = draft.direction
    parts = [
        {
            "viral_edit": "参考视频的动作、镜头节奏和构图。按指定位置和参考图片修改目标，保留其他人物和未指定的物品。",
            "viral_story": "借鉴参考片的叙事节奏，用自己的场景、商品与对白演绎原创短剧。保持商品外观前后一致。",
            "viral_max": "围绕以下图片组织连贯的原创镜头，保持人物和商品外观一致。",
        }[draft.recipe]
    ]
    for label, value in (
        ("目标", direction.goal),
        ("业务事实", draft.facts),
        ("画面要求", draft.instructions),
        ("请保留", direction.preserve),
    ):
        if value.strip():
            parts.append(f"{label}：{value.strip()}")
    numbers = {role: [] for role in IMAGE_LABELS}
    images = [r for r in references if r["kind"] == "image"]
    for index, image in enumerate(images, 1):
        role = image["role"]
        numbers[role].append(f"图{index}")
        parts.append(f"图{index}：{IMAGE_LABELS[role]}。")
    for i in range(len(draft.roles.audio)):
        parts.append(f"音频{i + 1}：声音和节奏参考。")
    if direction.marks:
        parts.append("标记以本片段开头为零秒，位置从画面左上角向右、向下计算。")
    for i, mark in enumerate(direction.marks, 1):
        role = mark.role
        action = (
            "保留此处主体"
            if role == "keep"
            else f"按{'、'.join(numbers[role])}替换此处的{IMAGE_LABELS[role]}"
        )
        note = f"（{mark.description.strip()}）" if mark.description.strip() else ""
        parts.append(
            f"标记{i}：{mark.time - draft.start_seconds:.3f}秒，"
            f"横向{mark.x:.2%}，纵向{mark.y:.2%}，{action}{note}。"
        )
    if draft.script.strip():
        parts.append(f"台词：{draft.script.strip()}")
    for i, beat in enumerate(direction.beats, 1):
        parts.append(
            f"分镜{i} [{beat.start:g}–{beat.end:g}秒] {beat.visual.strip()}"
            + (f" 对白：{beat.line.strip()}" if beat.line.strip() else "")
        )
    if direction.cta.strip():
        parts.append(f"结尾引导：{direction.cta.strip()}")
    prompt = "\n".join(parts)
    limit = 12000 if draft.recipe == "viral_story" else 8000
    if len(prompt) > limit:
        raise fail("text_too_long", f"合并后的画面、台词与标记超过 {limit} 字，请缩短后再生成")
    return prompt
