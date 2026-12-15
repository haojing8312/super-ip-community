"""Video-only recipes extending the shared scene execution lifecycle."""



WALKING_DEFAULT_PROMPT = (
    "写实手机拍摄风格，单人、一镜到底。人物参考图仅用于确定人物身份、五官、发型和服装，"
    "不沿用人物照片中的房间、家具或其他背景。将人物自然融入上传的背景参考图："
    "从第一帧起，人物就以自然站立姿态位于该场景中，背景的主体建筑、地标和环境特征清晰可辨。"
    "人物比例、地面接触、光源方向、色温、阴影和透视与背景一致，呈现真实现场拍摄的质感。\n\n"
    "人物面向镜头缓慢、匀速向前行走，边走边按照输入配音自然说话。"
    "镜头平稳向后移动跟拍，保持中景，人物头部、上半身和双手清晰入镜，同时保留可辨认的场景背景。"
    "口型跟随配音，表情放松，眼神自然看向镜头，步态真实，手势适度流畅，保持人物外貌和服装一致。\n\n"
    "全程保持同一人物、同一场景和连续镜头，直到最后一帧仍是该场景中的人物自然说话或收尾停留。"
    "不切换到其他地点，不插入片尾、转场、火焰、爆炸、闪光或其他特效画面。"
    "口播台词只通过声音表达，不将台词内容变成额外画面或文字。"
    "不新增字幕、标题、文字、标识、水印、贴纸或图形叠加，人物胸前及画面中央、底部保持干净。"
)

SCENE_NAMES = {"walking": "走路口播数字人", "dance": "模仿跳舞", "omni_reference": "全能参考视频"}
DEFAULT_RECIPES = {"walking": "walking_presenter", "dance": "dance_imitation", "omni_reference": "image_reference"}
VIDEO_RECIPES = {
    "walking_presenter": {"name": "走路口播", "model": "rh-walking-avatar", "scenes": ["walking"],
        "roles": ["store", "people", "narration"], "script": False, "reference": False,
        "max_seconds": 60, "duration_source": "audio", "sound": ["generated"],
        "default_instructions": WALKING_DEFAULT_PROMPT},
    "dance_imitation": {"name": "模仿跳舞", "model": "rh-dance", "scenes": ["dance"],
        "roles": ["people"], "script": False, "reference": True,
        "max_seconds": 30, "sound": ["original", "silent"]},
    "image_reference": {"name": "图片参考", "model": "rh-multiref-video", "scenes": ["omni_reference"],
        "roles": ["people", "store", "products", "images"], "script": True, "reference": False,
        "max_seconds": 60, "sound": ["generated", "silent"]},
    "multimodal_creation": {"name": "多素材参考", "model": "rh-multimodal-video", "scenes": ["omni_reference"],
        "roles": ["people", "store", "products", "images", "audio", "videos"], "script": True, "reference": False,
        "max_seconds": 30, "sound": ["generated", "silent"]},
    "multiref_creation": {"name": "更多参考素材", "model": "rh-shortdrama-reference", "scenes": ["omni_reference"],
        "roles": ["people", "store", "products", "images", "audio", "videos"], "script": True, "reference": False,
        "max_seconds": 60, "sound": ["generated", "silent"]},
}


def validate_draft(draft, complete, fail):
    counts = {role: len(values) for role, values in draft.roles.model_dump().items()}
    if draft.recipe == "walking_presenter":
        if draft.start_seconds != 0 or draft.duration_seconds != 5:
            raise fail("unsupported_duration", "走路口播按所选配音的完整时长制作，无需另设起点或秒数")
        if complete and any(counts[role] != 1 for role in ("store", "people", "narration")):
            raise fail("assets_required", "走路口播需要背景、人物和配音各一份")
    elif draft.recipe == "dance_imitation":
        if draft.instructions.strip():
            raise fail("unsupported_instructions", "模仿跳舞根据参考视频动作制作，不支持额外画面提示词")
        if complete and counts["people"] != 1:
            raise fail("assets_required", "请选择一个要模仿动作的人物")
    elif complete:
        visual = sum(counts[r] for r in ("store", "people", "products", "images", "videos"))
        if not visual:
            raise fail("assets_required", "请至少添加一张参考图片或一段参考视频")
