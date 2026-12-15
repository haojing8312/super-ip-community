"""Prepare video scene inputs, reusing owned assets and shared scene media."""
from copy import deepcopy
import math

from .replica_contract import ROLES, compile_prompt, fail
from . import replica_media as media
from .video_scene_contract import WALKING_DEFAULT_PROMPT
from .ai_policies import render_policy


def prepare(service, user, job, draft, request_id, model, directory):
    generation = service.generation
    references, sources = [], []
    for role in ROLES:
        for index, identifier in enumerate(getattr(draft.roles, role)):
            asset = media.source(generation, user, identifier)
            kind = "audio" if role in {"audio", "narration"} else "video" if role == "videos" else "image"
            if asset["kind"] != kind and not (role == "people" and asset["original_kind"] == "avatar"):
                raise fail("invalid_asset", "请为每个位置选择对应类型的素材")
            if role == "narration" and asset["original_kind"] != "reference_audio":
                raise fail("invalid_asset", "请选择完整配音，不要使用声音克隆样本")
            sources.append({k: asset[k] for k in ("id", "version", "sha256")})
            if kind == "image":
                asset = media.image(generation, user, asset, directory / (role + "-" + str(index)))
            references.append({"role": role, "kind": kind, "asset_id": asset["id"], "duration": asset.get("duration", 0)})
    def items(role):
        return [r for r in references if r["role"] == role]
    assets = []
    def bind(slot, rows):
        assets.extend({"slot": slot, "asset_id": r.get("asset_id", r.get("id"))} for r in rows)
    context = {"schema_version": 1, "revision": job.get("replica_revision", 1),
        "scenario": job["replica"]["scenario"], "recipe": draft.recipe,
        "draft": draft.model_dump(), "sources": sources, "reference_path": None}
    duration = draft.duration_seconds
    if draft.recipe == "walking_presenter":
        duration = items("narration")[0]["duration"]
        if not math.isfinite(duration) or not 0 < duration <= 60:
            raise fail("invalid_duration", "走路口播请使用60秒以内的完整配音，较长配音请先分段")
        bind("bgImage", items("store"))
        bind("personImage", items("people"))
        bind("audio", items("narration"))
        prompt = draft.instructions.strip() or render_policy("video-scene.walking", None)
        context["narration_duration"] = duration
    elif draft.recipe == "dance_imitation":
        reference = media.clip(generation, user, job, draft, directory)
        bind("image", items("people"))
        bind("video", [reference])
        prompt = render_policy("video-scene.dance", None)
        original = generation.remix.root / job["id"] / "reference.mp4"
        context.update(reference_path=str(directory / "reference.mp4"), original_path=str(original), original_sha256=media.sha(original))
    else:
        bind("imageUrls", [r for r in references if r["kind"] == "image"])
        if draft.recipe != "image_reference":
            bind("audioUrls", items("audio"))
            bind("videoUrl" if draft.recipe == "multimodal_creation" else "videoUrls", items("videos"))
        prompt = compile_prompt(draft, references)
    parameters = deepcopy(draft.parameters)
    instance = model.get("parameterSchema", {}).get("properties", {}).get("instanceType")
    if instance and "default" in instance and "instanceType" not in parameters:
        parameters["instanceType"] = instance["default"]
    return {"context": context, "model_code": model["modelCode"], "shots": [{"id": "scene-video", "prompt": prompt,
        "duration_seconds": duration, "parameters": parameters, "assets": assets}]}
