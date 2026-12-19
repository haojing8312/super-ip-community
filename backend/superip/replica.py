"""Scene entries sharing the existing remix quote/submission lifecycle."""
from copy import deepcopy
import hashlib
import json
import uuid

from fastapi import APIRouter, Depends

from .cloud_media import CloudMediaError
from .ip_profile import encoded
from .media import now
from .media_runner import MediaFailure
from .replica_contract import RECIPES, ROLES, DraftSave, ScenarioDraft, ScenarioQuote, SelectResult, compile_prompt, draft_rules, fail
from . import replica_media as media
from .viral_contract import VIRAL_RECIPES, ViralDirection
from .video_scene_contract import VIDEO_RECIPES, DEFAULT_RECIPES


def initial(scenario, recipe=None):
    recipe = recipe or DEFAULT_RECIPES.get(scenario) or {
        "store_visit": "reference_remake", "viral": "viral_edit",
    }.get(scenario, "motion_replica")
    if recipe not in RECIPES:
        raise ValueError("请选择可用的制作方式")
    if scenario not in RECIPES[recipe]["scenes"]:
        raise ValueError("请选择当前页面支持的制作方式")
    draft = ScenarioDraft(recipe=recipe, sound=RECIPES[recipe]["sound"][0],
                          direction=ViralDirection() if scenario == "viral" else None)
    draft_rules(scenario, draft)
    return {"schema_version": 1, "scenario": scenario, "draft": draft.model_dump(), "selected_batch_id": None}


class Replica:
    def __init__(self, app):
        self.app = app
        self._schema_store = None

    @property
    def store(self):
        store = self.generation.store
        with self.generation._guard:
            if self._schema_store is not store:
                with store.transaction() as db:
                    db.execute("CREATE TABLE IF NOT EXISTS replica_preparations(user_id TEXT NOT NULL,request_id TEXT NOT NULL,job_id TEXT NOT NULL,payload TEXT NOT NULL,value TEXT NOT NULL,PRIMARY KEY(user_id,request_id))")
                self._schema_store = store
        return store

    @property
    def generation(self):
        return self.app.state.remix_generation

    def owned(self, user, jid):
        job = self.generation._owned(user, jid)
        if not job.get("replica") or job.get("workflow_mode") != "scenario":
            raise fail("not_found", "这项制作任务不存在", 404)
        return job

    def capabilities(self, user):
        models = {m["modelCode"]: m for m in self.generation.models(user)["models"]}
        recipes = []
        for key, spec in RECIPES.items():
            model = deepcopy(models.get(spec["model"]))
            instance = ((model or {}).get("parameterSchema") or {}).get("properties", {}).get("instanceType")
            if instance and instance.get("enum"):
                instance["default"] = next((choice for choice in ("ultra", "plus", "default") if choice in instance["enum"]), instance.get("default"))
            recipes.append({"id": key, **{k: deepcopy(v) for k, v in spec.items() if k != "model"},
                            "enabled": bool(model and model.get("enabled")), "model": deepcopy(model),
                            "unavailable_reason": "" if model and model.get("enabled") else "当前制作方式尚未开放，请联系管理员配置后使用"})
        from .ai_policies import render_policy
        for recipe in recipes:
            if recipe["id"] == "walking_presenter":
                recipe["default_instructions"] = render_policy("video-scene.walking", None)
        return {"recipes": recipes}

    def save(self, user, jid, body):
        with self.generation._lock(user, jid):
            job = self.owned(user, jid)
            draft_rules(job["replica"]["scenario"], body.draft)
            if body.draft.recipe in VIRAL_RECIPES and (
                bool(job.get("reference", {}).get("id")) != VIRAL_RECIPES[body.draft.recipe]["reference"]
            ):
                raise fail("reference_mismatch", "视频复刻和多图成片使用的素材不同，请新建任务")
            if job["version"] != body.expected_version:
                raise fail("version_conflict", "任务已变化，请重新读取后保存")
            if self.generation.pending(user, jid):
                raise fail("generation_pending", "视频正在生成或核对，请完成后再修改")
            # Replays of an unchanged save do not create another version.
            if job["replica"]["draft"] == body.draft.model_dump():
                return job
            job["replica"] = {**job["replica"], "draft": body.draft.model_dump(), "selected_batch_id": None}
            job["replica_revision"] = job.get("replica_revision", 1) + 1
            job.update(version=job["version"] + 1, own_script=body.draft.script, status="ready", stage="制作设置已保存", updated_at=now())
            with self.generation.store.transaction() as db:
                db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?", (encoded(job), jid, user))
            return job

    def verify(self, user, context):
        for expected in context.get("sources", []):
            actual = media.source(self.generation, user, expected["id"])
            if any(actual.get(k) != expected[k] for k in ("id", "version", "sha256")):
                raise fail("asset_changed", "所选素材已变化，请重新确认")
        path = context.get("original_path")
        if path and media.sha(path) != context["original_sha256"]:
            raise fail("reference_changed", "参考视频已变化，请重新导入")

    def _prepare(self, user, job, draft, request_id):
        recipe = draft_rules(job["replica"]["scenario"], draft, complete=True)
        model = next((r["model"] for r in self.capabilities(user)["recipes"] if r["id"] == draft.recipe and r["enabled"]), None)
        if not model:
            raise fail("model_unavailable", "当前制作方式尚未开放，请联系管理员")
        root = self.generation.remix.root / job["id"] / "scenario-inputs" / uuid.uuid5(uuid.NAMESPACE_URL, user + "/" + request_id).hex
        if draft.recipe in VIDEO_RECIPES:
            from .video_scene_inputs import prepare
            return prepare(self, user, job, draft, request_id, model, root)
        references, sources = [], []
        # The editor presents people, clothing, products and scenery in this order.
        ordered_roles = recipe["roles"] if draft.recipe in VIRAL_RECIPES else ROLES
        for role in ordered_roles:
            for index, identifier in enumerate(getattr(draft.roles, role)):
                asset = media.source(self.generation, user, identifier)
                kind = "audio" if role == "audio" else "video" if role == "videos" else "image"
                if asset["kind"] != kind and not (role == "people" and asset["original_kind"] == "avatar"):
                    raise fail("invalid_asset", "请为每个位置选择对应类型的素材")
                sources.append({k: asset[k] for k in ("id", "version", "sha256")})
                if kind == "image":
                    asset = media.image(self.generation, user, asset, root / (role + "-" + str(index)))
                references.append({"role": role, "kind": kind, "asset_id": asset["id"]})
        reference = None
        if recipe["reference"]:
            if not job.get("reference", {}).get("id"):
                raise fail("reference_required", "请先添加参考视频")
            reference = media.clip(self.generation, user, job, draft, root)
        def items(role):
            return [r for r in references if r["role"] == role]
        assets = []
        def bind(slot, rows):
            assets.extend({"slot": slot, "asset_id": r["asset_id"] if "asset_id" in r else r["id"]} for r in rows)
        if draft.recipe in VIRAL_RECIPES or draft.recipe in {"reference_remake", "multiref_extended"}:
            bind("imageUrls", [r for r in references if r["kind"] == "image"])
            bind("audioUrls", items("audio"))
            if reference:
                slot = "videoUrl" if draft.recipe in {"reference_remake", "viral_edit"} else "videoUrls"
                bind(slot, [reference])
            if draft.recipe == "multiref_extended":
                bind("videoUrls", items("videos"))
        elif draft.recipe == "product_presenter":
            for slot, role in (("bgImage", "store"), ("personImage", "people"), ("productImage", "products")):
                bind(slot, items(role))
        else:
            bind("video", [reference])
            if draft.recipe == "motion_replica":
                bind("image", items("target"))
            elif draft.recipe == "person_swap":
                bind("role1Image", items("people")[:1])
                bind("role2Image", items("people")[1:])
            elif draft.recipe == "person_replace":
                bind("personImage", items("people"))
        parameters = deepcopy(draft.parameters)
        instance = model.get("parameterSchema", {}).get("properties", {}).get("instanceType")
        if instance and "instanceType" not in parameters:
            parameters["instanceType"] = instance["default"]
        if draft.recipe == "person_swap":
            parameters["personCount"] = len(items("people"))
        prompt = compile_prompt(draft, references)
        context = {"schema_version": 1, "revision": job.get("replica_revision", 1), "scenario": job["replica"]["scenario"], "recipe": draft.recipe,
                   "draft": draft.model_dump(), "sources": sources,
                   "reference_path": str(root / "reference.mp4") if reference else None}
        if reference:
            original = self.generation.remix.root / job["id"] / "reference.mp4"
            context.update(original_path=str(original), original_sha256=media.sha(original))
        return {"context": context, "model_code": model["modelCode"], "shots": [{"id": "replica-video", "prompt": prompt,
                "duration_seconds": draft.duration_seconds, "parameters": parameters, "assets": assets}]}

    def quote(self, user, jid, body):
        with self.generation._lock(user, jid):
            store = self.store
            job = self.owned(user, jid)
            payload = encoded(body.model_dump())
            row = store.one("SELECT job_id,payload,value FROM replica_preparations WHERE user_id=? AND request_id=?", (user, body.request_id))
            if row:
                if row["job_id"] != jid or row["payload"] != payload:
                    raise fail("idempotency_conflict", "此请求已用于其他制作设置，请先查询原任务")
                prepared = json.loads(row["value"])
            else:
                if job["version"] != body.expected_version:
                    raise fail("version_conflict", "任务已变化，请重新读取后生成")
                if self.generation.pending(user, jid):
                    raise fail("generation_pending", "已有任务正在处理，请先查看进度")
                prepared = self._prepare(user, job, ScenarioDraft.model_validate(job["replica"]["draft"]), body.request_id)
                with store.transaction() as db:
                    db.execute("INSERT INTO replica_preparations VALUES(?,?,?,?,?)", (user, body.request_id, jid, payload, encoded(prepared)))
            self.verify(user, prepared["context"])
            return self.generation.prepare_quote(user, jid, {"expected_version": body.expected_version, "request_id": body.request_id,
                "model_code": prepared["model_code"], "shots": prepared["shots"]}, scenario=prepared["context"])

    def select(self, user, jid, body):
        with self.generation._lock(user, jid):
            job = self.owned(user, jid)
            if job["replica"].get("selected_batch_id") == body.batch_id:
                return job
            if job["version"] != body.expected_version:
                raise fail("version_conflict", "任务已变化，请重新读取后选用结果")
            if self.generation.pending(user, jid):
                raise fail("generation_pending", "已有任务尚未完成，请先查询进度")
            batch = self.generation._load(user, jid, body.batch_id)
            if not batch.get("_scenario"):
                raise fail("invalid_result", "请选择当前场景制作的视频")
            if batch["_scenario"].get("revision") != job.get("replica_revision", 1):
                raise fail("version_conflict", "制作设置已修改，请选择与当前设置一致的视频")
            self.verify(user, batch["_scenario"])
            return media.adopt(self.generation, user, job, batch)


def create_replica_router(app, authenticated, error):
    from .remix import public
    router = APIRouter(prefix="/api/remix")
    service = Replica(app)
    app.state.replica = service
    def run(action):
        try:
            return action()
        except (CloudMediaError, MediaFailure) as exc:
            raise error(getattr(exc, "status", 400), exc.code, exc.message) from None
    @router.get("/scenarios/capabilities")
    def capabilities(auth=Depends(authenticated)):
        return run(lambda: service.capabilities(str(auth["user"]["id"])))
    @router.put("/jobs/{jid}/scenario")
    def save(jid: str, body: DraftSave, auth=Depends(authenticated)):
        return run(lambda: {"job": public(service.save(str(auth["user"]["id"]), jid, body))})
    @router.post("/jobs/{jid}/scenario/quotes")
    def quote(jid: str, body: ScenarioQuote, auth=Depends(authenticated)):
        return run(lambda: service.quote(str(auth["user"]["id"]), jid, body))
    @router.post("/jobs/{jid}/scenario/select")
    def select(jid: str, body: SelectResult, auth=Depends(authenticated)):
        return run(lambda: {"job": public(service.select(str(auth["user"]["id"]), jid, body))})
    @router.post("/jobs/{jid}/scenario/source")
    def reference_source(jid: str, auth=Depends(authenticated)):
        from .replica_reference import prepare_source
        return run(lambda: {"source": prepare_source(service, str(auth["user"]["id"]), jid)})
    return router
