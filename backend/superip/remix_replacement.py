"""Simple person/product replacement over the shared confirmed generation service."""
from .ai_policies import render_policy
from copy import deepcopy
import json
import math
from pathlib import Path
import uuid

from fastapi import APIRouter, Depends

from .cloud_media import CloudMediaError
from .ip_profile import encoded
from .media import load_config
from .remix_replacement_contract import EDIT_MODELS, MODES, ReplacementQuote
from .remix_replacement_media import (copy_checked, cut_video, failure, inspect_video, owned_asset, picture, segments, sha)


def replacement_models(generation, user):
    models = {m["modelCode"]: m for m in generation.models(user)["models"] if m["modelCode"] in EDIT_MODELS}
    result = []
    for mode, label in MODES.items():
        # Live Wan2.2 trial followed the portrait's scene/aspect. Reference edits
        # must use a video editor; motion transfer is retained only in history.
        candidates = ["rh-wan27-video-edit", "rh-kling-o3-pro-video-edit"]
        selected = next((models[c] for c in candidates if c in models and models[c].get("enabled")), None)
        result.append({"mode": mode, "label": label, "enabled": selected is not None,
            "model_code": selected["modelCode"] if selected else candidates[0],
            "unavailable_reason": None if selected else "这项替换尚未开放，请联系管理员"})
    return result, models


def completed_piece(generation, user, jid, batch, shot_id):
    """Repairs may reuse already-paid pieces through their explicit parent chain."""
    source = batch["_replacement"]
    visited = set()
    for _ in range(20):
        if batch["id"] in visited:
            break
        visited.add(batch["id"])
        context = batch.get("_replacement") or {}
        if any(context.get(key) != source.get(key) for key in ("selection", "windows", "source", "selected_sources")):
            raise failure("replacement_changed", "先前片段与本次素材不一致，请重新选择")
        shot = next((s for s in batch["shots"] if s["id"] == shot_id and s["status"] == "succeeded"), None)
        if shot:
            generation._result_file(user, batch, shot)
            return batch, shot
        if not context.get("reuse_parent"):
            return None
        batch = generation._load(user, jid, context["reuse_parent"])
    raise failure("replacement_history_invalid", "片段记录需要核对，请联系管理员")


class Replacement:
    def __init__(self, app):
        self.app = app

    @property
    def generation(self):
        return self.app.state.remix_generation

    @property
    def store(self):
        store = self.generation.store
        with store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS remix_replacement_preparations(user_id TEXT NOT NULL,request_id TEXT NOT NULL,job_id TEXT NOT NULL,payload TEXT NOT NULL,value TEXT NOT NULL,PRIMARY KEY(user_id,request_id))")
        return store

    def assets(self, user):
        media = [json.loads(r["value"]) for r in self.store.all("SELECT value FROM media_assets WHERE user_id=?", (user,))]
        exists = self.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='production_assets'")
        products = [json.loads(r["value"]) for r in self.store.all("SELECT value FROM production_assets WHERE user_id=?", (user,))] if exists else []
        safe = lambda a: {k: a[k] for k in ("id", "name", "kind", "version", "width", "height") if k in a}
        modes, _ = replacement_models(self.generation, user)
        return {"people": [safe(a) for a in media if a["kind"] in {"avatar", "avatar_image"}],
                "products": [safe(a) for a in products if a["kind"] == "image"], "modes": modes,
                "max_duration_seconds": 180, "keeps_original_sound": True}

    def quote(self, user, jid, body):
        generation = self.generation
        with generation._lock(user, jid):
            job = generation._owned(user, jid)
            generation._editable(job)
            generation._workflow_guard(user, jid)
            request = body.model_dump(exclude={"expected_version"})
            payload = encoded(request)
            row = self.store.one("SELECT job_id,payload,value FROM remix_replacement_preparations WHERE user_id=? AND request_id=?", (user, body.request_id))
            if row:
                if row["job_id"] != jid or row["payload"] != payload:
                    raise failure("idempotency_conflict", "此请求已用于其他素材，请先查看原任务")
                prepared = json.loads(row["value"])
            else:
                if job["version"] != body.expected_version:
                    raise failure("version_conflict", "任务已变化，请重新读取后生成")
                if generation.pending(user, jid):
                    raise failure("generation_pending", "已有视频正在处理，请先查看原任务")
                modes, models = replacement_models(generation, user)
                route = next(m for m in modes if m["mode"] == body.mode)
                if not route["enabled"]:
                    raise failure("model_unavailable", route["unavailable_reason"])
                model = models[route["model_code"]]
                if body.retry_batch_id:
                    original = generation._load(user, jid, body.retry_batch_id)
                    if original["model_code"] == "rh-wan22-character-replace":
                        raise failure("replacement_method_changed", "原方式不能保留参考视频画面，请重新选择素材开始替换；原结果会保留")
                    model = models.get(original["model_code"])
                    if not model or not model.get("enabled"):
                        raise failure("model_unavailable", "原任务所用方式暂不可用，请联系管理员后补全")
                config = load_config(self.store, user)
                source = generation.remix.root / jid / "reference.mp4"
                info = inspect_video(source, config)
                if "aspectRatio" in model["parameterSchema"]["properties"]:
                    ratio = info["width"] / info["height"]
                    choices = [16/9, 9/16, 1, 4/3, 3/4]
                    if min(abs(math.log(ratio / choice)) for choice in choices) > .04:
                        raise failure("unsupported_reference_aspect", "请选择16:9、9:16、1:1、4:3或3:4画幅的视频")
                info["sha256"] = sha(source)
                if job["reference"].get("sha256") and job["reference"]["sha256"] != info["sha256"]:
                    raise failure("reference_changed", "参考文件已变化，请重新导入")
                directory = generation.remix.root / jid / "replacement-inputs" / uuid.uuid5(uuid.NAMESPACE_URL, user+"/"+body.request_id).hex
                directory.mkdir(parents=True, exist_ok=True)
                selection = {"mode": body.mode, "person_asset_id": body.person_asset_id, "product_asset_id": body.product_asset_id}
                references, selected_sources = [], []
                if body.person_asset_id:
                    asset = owned_asset(self.store, user, body.person_asset_id)
                    selected_sources.append({**{k: asset[k] for k in ("id", "version", "sha256")}, "product": False})
                    references.append(picture(self.store, user, asset, directory, config))
                if body.product_asset_id:
                    asset = owned_asset(self.store, user, body.product_asset_id, product=True)
                    selected_sources.append({**{k: asset[k] for k in ("id", "version", "sha256")}, "product": True})
                    references.append(picture(self.store, user, asset, directory, config))
                video_slot = next(s for s in model["assetSlots"] if s["kind"] == "video")
                windows = segments(source, info, config, minimum=video_slot.get("min_duration_seconds", 2), maximum=video_slot.get("max_duration_seconds", 10))
                prepared = {"prompt": str(replacement_prompt(body.mode)), "selection": selection, "source": info, "windows": windows, "mode": body.mode,
                            "assets": references, "selected_sources": selected_sources, "model": model, "version": job["version"], "directory": str(directory), "assembly": {"status": "queued"}}
                if body.retry_batch_id:
                    parent = generation._load(user, jid, body.retry_batch_id)
                    old = parent.get("_replacement") or {}
                    if not parent.get("confirmed_at") or parent["status"] not in {"failed", "partial"} or any(
                            old.get(k) != prepared[k] for k in ("selection", "source", "windows", "selected_sources")):
                        raise failure("replacement_changed", "先前片段与所选素材不一致，请先查看原记录")
                    prepared["reuse_parent"] = parent["id"]
                with self.store.transaction() as db:
                    db.execute("INSERT INTO remix_replacement_preparations VALUES(?,?,?,?,?)", (user, body.request_id, jid, payload, encoded(prepared)))
            source = generation.remix.root / jid / "reference.mp4"
            if sha(source) != prepared["source"]["sha256"]:
                raise failure("reference_changed", "参考视频已变化，请重新选择")
            model = prepared["model"]
            references = prepared["assets"]
            if "prompt" in prepared:
                prompt = prepared["prompt"]
            else:
                from .ai_policies import scope
                with scope(None):
                    prompt = replacement_prompt(prepared["mode"])
            shots = []
            config = load_config(self.store, user)
            for index, window in enumerate(prepared["windows"]):
                if prepared.get("reuse_parent"):
                    parent = generation._load(user, jid, prepared["reuse_parent"])
                    if completed_piece(generation, user, jid, parent, f"replace-{index+1}"):
                        continue
                clip = cut_video(self.store, user, source, prepared["directory"], window, index, config)
                person = model["modelCode"] == "rh-wan22-character-replace"
                assets = [{"slot": "video" if person else "videoUrl", "asset_id": clip["id"]}]
                assets += [{"slot": "image" if person else "imageUrls", "asset_id": a["id"]} for a in references]
                parameters = {}
                if "aspectRatio" in model["parameterSchema"]["properties"]:
                    ratio = prepared["source"]["width"] / prepared["source"]["height"]
                    parameters["aspectRatio"] = min(["16:9", "9:16", "1:1", "4:3", "3:4"], key=lambda r: abs(math.log(ratio / (int(r.split(':')[0])/int(r.split(':')[1])))))
                shots.append({"id": f"replace-{index+1}", "prompt": prompt, "duration_seconds": window["duration"], "parameters": parameters, "assets": assets})
            if not shots:
                raise failure("replacement_already_generated", "片段均已生成，请查看原记录或重试合成")
            descriptor = {k: deepcopy(prepared[k]) for k in ("selection", "source", "windows", "mode", "assembly", "selected_sources")}
            if prepared.get("reuse_parent"):
                descriptor["reuse_parent"] = prepared["reuse_parent"]
            return generation.prepare_quote(user, jid, {"expected_version": prepared["version"], "request_id": body.request_id,
                "model_code": model["modelCode"], "shots": shots}, replacement=descriptor)


def create_remix_replacement_router(app, authenticated, error):
    router = APIRouter(prefix="/api/remix")
    service = Replacement(app)
    app.state.remix_replacement = service

    def run(fn):
        try:
            return fn()
        except CloudMediaError as exc:
            raise error(exc.status, exc.code, exc.message) from None

    @router.get("/replacement/assets")
    def assets(auth=Depends(authenticated)):
        return run(lambda: service.assets(str(auth["user"]["id"])))

    @router.post("/jobs/{jid}/replacement/quotes")
    def quote(jid: str, body: ReplacementQuote, auth=Depends(authenticated)):
        return run(lambda: service.quote(str(auth["user"]["id"]), jid, body))

    return router


def replacement_prompt(mode):
    return {"person": render_policy('remix-replacement.instruction.1', None),
            "product": render_policy('remix-replacement.instruction.2', None),
            "both": render_policy('remix-replacement.instruction.3', None)}[mode]
