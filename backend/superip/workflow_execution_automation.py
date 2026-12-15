"""Durable v2 workflow commands over the existing owner-scoped services.

No generated progress or media is manufactured here. Every reference is a real
download, manuscript, production job, native variant or publishing batch.
"""
from __future__ import annotations
from .ai_policies import capture as capture_policy, async_job_scope as async_policy_job_scope

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import threading
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator

from .business_number_store import assign_number
from .creator import timestamp
from .ip_profile import StrictInput, encoded
from .media_runner import MediaFailure
from .production_runs import RunApproval, _guard, _new_step, _safe, _step, _unresolved_remote
from .workflow_execution import STAGES, execution_stages, public_problem
from .workflow_execution_config import WorkflowAutomationCreate, WorkflowAutomationResume
from .workflow_drafts import DraftCreate, reserve


def instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class SourcePreparationInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    source_input: str = Field(min_length=1, max_length=10000)

    @field_validator("request_id", "source_input", mode="before")
    @classmethod
    def nonblank(cls, value, info):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("请填写视频链接或分享内容")
        if len(value) > (10000 if info.field_name == "source_input" else 128):
            raise ValueError("分享内容不能超过10000字" if info.field_name == "source_input" else "解析请求编号过长，请重新解析")
        return value.strip()


class WorkflowAutomationService:
    def __init__(self, app, error):
        self.app, self.error = app, error
        self.task = None
        self.stopping = False
        self._estimate_service = None
        self._estimate_lock = threading.RLock()
        self._draft_locks = {}
        self._inflight = {}
        self._scan_cursor = 0
        self._batch_recovery = None

    @property
    def estimates(self):
        with self._estimate_lock:
            if self._estimate_service is None:
                from .workflow_execution_estimates import WorkflowEstimates
                self._estimate_service = WorkflowEstimates(self)
            return self._estimate_service

    @staticmethod
    def _configuration(body):
        value = body.model_dump(exclude={"request_id", "estimate_id"})
        if value.get("submission_limit_points") is None:
            value.pop("submission_limit_points", None)
        if value.get("task_title") is None:
            value.pop("task_title", None)
        if value.get("schedule") is None:
            value.pop("schedule", None)
        if value.get("draft_id") is None:
            value.pop("draft_id", None)
        if value["source"].get("manuscript") is None:
            value["source"].pop("manuscript", None)
        if value["source"].get("article") is None:
            value["source"].pop("article", None)
        for key in ("rewrite_mode", "expected_profile_version", "product", "selling_points", "audience"):
            if value["direction"].get(key) in (None, ""):
                value["direction"].pop(key, None)
        if body.fee_policy == "confirm_each":
            value.pop("fee_policy", None)
        if value["direction"].get("length_mode") == "legacy":
            value["direction"].pop("length_mode", None)
            value["direction"].pop("target_words", None)
        return value

    @property
    def manager(self):
        return self.app.state.production_runs

    @property
    def store(self):
        return self.manager.store

    def initialize(self):
        with self.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS workflow_budget_reservations(user_id TEXT NOT NULL,run_id TEXT NOT NULL,request_id TEXT NOT NULL,points TEXT NOT NULL,PRIMARY KEY(user_id,run_id,request_id))")
        if hasattr(self, 'workspace'):
            self.workspace.initialize()

    def _authorization(self, body):
        from .editing_retirement import require_supported
        for identifier in body.editing.effect_ids:
            try: require_supported(identifier)
            except MediaFailure as exc: raise self.error(410, exc.code, exc.message) from None
        authorization = body.authorization
        if authorization is None:
            raise self.error(409, "estimate_required", "请先查看本次预计积分并确认制作")
        if not authorization.adopt_generated:
            raise self.error(409, "adoption_required", "请先确认本次自动采用生成内容的范围")
        if instant(authorization.expires_at) <= datetime.now(timezone.utc):
            raise self.error(409, "authorization_expired", "本次授权已到期，请重新确认")
        if body.publishing.mode != "generate_only" and not authorization.publish_scope:
            raise self.error(409, "publication_authorization_required", "请确认本次作品、发布账号与发布方式")

    def _avatar_operation(self, user, preset):
        if preset["options"]["avatar"].get("mode") == "narration":
            return None
        avatar = preset["asset_refs"]["avatar"]
        settings = preset["options"]["avatar"]
        capabilities = self.app.state.cloud_media.capabilities(user)
        enabled = lambda name: capabilities.get("enabled") and capabilities.get("operations", {}).get(name, {}).get("enabled")
        if avatar["kind"] == "avatar_image":
            operation = "photo_avatar" if settings.get("quality") == "advanced" else "economy_avatar" if settings.get("quality") == "economy" or enabled("economy_avatar") else "photo_avatar"
        else:
            operation = "economy_avatar" if enabled("economy_avatar") else "lip_sync"
        if not enabled(operation):
            raise self.error(409, "avatar_unavailable", "当前数字人生成方式尚未开放，请更换方式")
        return operation

    def preflight(self, user, body):
        body = body if isinstance(body, WorkflowAutomationCreate) else WorkflowAutomationCreate.model_validate(body)
        if body.estimate_id:
            resolver = self.estimates.resolve_planned if body.schedule is not None and body.fee_policy == "automatic" else self.estimates.resolve
            body, _ = resolver(user, body)
        from .workflow_schedule import validate_new_schedule
        validate_new_schedule(body, self.error)
        issues = []
        preset = None
        field = "authorization"
        try:
            self.app.state.production_actions.authorize(user)
            if body.draft_id:
                from .workflow_drafts import require_available
                with self.store.transaction() as db:
                    require_available(db, user, body.draft_id, self.error)
            from .editing_retirement import retired_selection
            if any(retired_selection(identifier) for identifier in body.editing.effect_ids): field = 'editing'
            self._authorization(body)
            field = "preset"
            preset = self.manager.presets.snapshot(user, body.preset.id, body.preset.version)
            if body.execution == "local" and preset["asset_refs"].get("avatar", {}).get("kind") == "avatar_image":
                raise self.error(409, "cloud_required", "图片数字人需要选择云端生成")
            if body.execution == "cloud" and len(preset["options"]["avatar"].get("shots") or []) > 1:
                raise self.error(409, "multi_shot_unsupported", "云端暂不支持多镜头，请选择一个形象或使用本机生成")
            field = "source"
            if body.source.article:
                article = body.source.article
                _, snapshot = self.app.state.article_sources.script_origin(user, article.id, article.sha256)
                refs = {item["material"]["id"]: item["material"] for item in snapshot["media"]
                        if item.get("kind") == "image" and item.get("material")}
                if (len(article.required_images) != len(set(article.required_images))
                        or not set(article.required_images) <= refs.keys()):
                    raise self.error(409, "article_picture_changed", "指定的原文图片已变化，请重新选择。")
                if article.required_images:
                    from .material_library import freeze_materials
                    with self.store.transaction() as db:
                        freeze_materials(self.app, db, user, [refs[key] for key in article.required_images], body.source.body)
            if body.source.manuscript:
                from .workflow_manuscript import resolve_manuscript
                resolve_manuscript(self.app, user, body.source, self.error)
            if body.source.kind == "url":
                from .video_providers.douyin import extract_share_url
                extract_share_url(body.source.url)
            if body.source.kind == "creation":
                row = self.store.one("SELECT value FROM creations WHERE user_id=? AND id=?", (user, body.source.creation_id))
                creation = json.loads(row["value"]) if row else None
                if not creation or creation.get("version") != body.source.expected_version or creation.get("status") != "approved":
                    raise self.error(409, "revision_not_approved", "请先确认当前最新口播稿")
            field = "direction"
            if body.source.kind == "url" and body.direction.rewrite_mode:
                from .rewrite_policy import capture_rewrite
                with self.store.transaction() as db:
                    capture_rewrite(db, user, body.direction.rewrite_mode, self.error, body.direction.expected_profile_version)
                if body.direction.rewrite_mode == "business" and not (body.direction.product.strip() or body.direction.selling_points.strip()):
                    raise self.error(400, "business_required", "请填写本次产品或业务事实，再进行业务改编。")
            if body.direction.ip_profile_id:
                if body.direction.ip_profile_id != str(user) or not self.store.one("SELECT 1 FROM ip_profiles WHERE user_id=?", (user,)):
                    raise self.error(404, "profile_not_found", "所选内容定位不存在或不属于当前账号")
            field = "editing"
            if body.editing.materials:
                from .material_library import freeze_materials
                try:
                    with self.store.transaction() as db:
                        freeze_materials(self.app, db, user, body.editing.materials, body.editing.instruction)
                except MediaFailure as exc:
                    raise self.error(409, exc.code, exc.message) from None
            from .editing_methods import method_capability
            for effect_id in body.editing.effect_ids:
                requested_mode = preset["options"]["avatar"].get("mode", "presenter")
                if effect_id.startswith("tpl."):
                    from .edit_template_library import library
                    template = library(self.app.state.settings.data_dir).resolve(effect_id, new_task=True)
                    if body.source.article and body.source.article.required_images:
                        from .article_short import REVISION, TEMPLATE, UNSUPPORTED
                        if body.editing.effect_ids != [TEMPLATE] or template["revision"] != REVISION:
                            raise self.error(409, "article_pictures_unsupported", UNSUPPORTED)
                    from .production_presets import preset_video_aspect
                    aspect = preset_video_aspect(preset["options"])
                    if template["profile"] in {"kinetic-user-core-v1", "motiongit-helper-v1"} and (body.editing.materials or preset["options"]["edit"].get("bgm_asset_id") or preset["options"]["edit"].get("remove_silence") or preset["options"]["edit"].get("voice_volume", 1) != 1):
                        raise self.error(409, "template_options_unsupported", "此模板当前支持纯图文和原生声音效果，请选择适合已选素材与声音设置的模板。")
                    if requested_mode not in template["modes"] or aspect not in (template.get("aspects") or [template["aspect"]]):
                        raise self.error(409, "template_input_mismatch", "此模板与人物模式或画幅不一致，请重新选择。")
                elif requested_mode == "narration":
                    raise self.error(409, "template_person_required", "此模板需要人物，请更换模板或选择数字人。")
                elif body.source.article and body.source.article.required_images:
                    from .article_short import UNSUPPORTED
                    raise self.error(409, "article_pictures_unsupported", UNSUPPORTED)
                ready = method_capability(self.app, user, effect_id)
                if not ready.get("available"):
                    raise self.error(409, "edit_method_unavailable", "所选剪辑效果尚未准备好，请先完成准备")
                if effect_id.startswith("tpl.") and body.direction.length_mode == "custom" and body.direction.target_seconds and body.direction.target_seconds > ready.get("max_seconds", 1800):
                    raise self.error(409, "template_duration_unsupported", "所选模板不支持本次设定的时长，请调整长度或选择其他模板。")
            field = "publishing"
            manual_only = getattr(getattr(self.app.state, 'publishing', None), 'manual_only', False)
            if manual_only and body.publishing.mode in {'automatic', 'scheduled'}:
                raise self.error(409, 'manual_publishing_required', '请将完成后操作改为准备人工发布清单，新版不会自动向平台发表')
            if body.publishing.mode == "scheduled":
                from .publishing_queue import validate_publication_time, MAX_LATENESS
                validate_publication_time(body.publishing.scheduled_at)
                if instant(body.authorization.expires_at) < instant(body.publishing.scheduled_at) + MAX_LATENESS:
                    raise self.error(409, "authorization_expired", "授权有效期需覆盖预定提交时间及可能的等待时间")
            from .workflow_execution_publish import channel_for
            catalogs = {}
            for account in body.publishing.accounts:
                if channel_for(account.platform) not in {"douyin", "xiaohongshu", "wechat_channels", "bilibili", "kuaishou"}:
                    raise self.error(409, "channel_unavailable", "所选平台的发布资料尚未开放，请选择支持的渠道")
                if body.publishing.mode == "generate_only":
                    continue
                if body.publishing.mode == 'manual':
                    self.app.state.manual_publishing.account(user, account.account_id, account.platform)
                    continue
                provider = "browser" if account.account_id.startswith("browser:") else "remote"
                if provider not in catalogs:
                    catalogs[provider] = (self.app.state.publishing.browser_accounts.catalog(user) if provider == "browser" else self.app.state.publishing.catalog(user))
                platform = next((row for row in catalogs[provider].get("platforms", []) if str(row.get("id")) == account.platform), None)
                if not platform or platform.get("video_supported") is not True:
                    raise self.error(409, "video_unsupported", "所选平台尚未开放自动视频发布，请选择其他平台")
                options = self.app.state.publishing.options(user, account.platform, account.account_id)
                if any(option.get("required") and option.get("name") != "short_title" for option in options.get("fields", [])):
                    raise self.error(409, "publication_options_required", "所选账号还需要填写发布选项，请先使用逐步发布")
        except Exception as exc:
            code = getattr(exc, "code", "configuration_required")
            problem = public_problem({"code": code}, "failed")
            specific = {"source": "内容来源暂不可用，请检查链接或已确认稿件。", "preset": "制作方案或声形素材已变化，请重新选择。",
                        "direction": "所选内容定位暂不可用，请重新选择。", "editing": "所选剪辑效果尚未准备好，请先完成准备。",
                        "publishing": "发布账号或时间暂不可用，请核对本次发布设置。", "authorization": "本次授权范围或有效期需要重新确认。"}
            rewrite_messages = {"editing_engine_retired": "所选旧模板已停用，请选择当前模板后再开始制作。", "profile_required": "请先保存我的人设，或选择保留原意改写。",
                                "profile_version_conflict": "我的人设已更新，请重新读取后再开始制作。",
                                "business_required": "请填写本次产品或业务事实，再进行业务改编。",
                                "article_changed": "原文已变化，请重新选择文章。",
                                "article_body_incomplete": "文章正文尚未完整读取。",
                                "article_not_found": "文章不存在或不属于当前账号。",
                                "article_picture_changed": "指定的原文图片已变化，请重新选择。",
                                "article_pictures_unsupported": "请选择支持指定画面的「现代图文 · 口播讲解」模板。"}
            issues.append({"field": field, "code": code, "message": rewrite_messages.get(code,
                          problem["message"] if problem["code"] == code else specific[field])})
        models, unresolved = [], []
        if body.execution == "cloud" and preset:
            model = preset["options"]["narration"].get("model_code")
            if model and model != "provider-default":
                models.append(model)
                if model not in body.authorization.allowed_model_codes:
                    issues.append({"field": "authorization.allowed_model_codes", "code": "model_authorization_required", "message": "请确认本次使用的声音模型"})
            else:
                unresolved.append("narration")
            if preset["options"]["avatar"].get("mode") != "narration":
                unresolved.append("avatar")
            try:
                operation = self._avatar_operation(user, preset)
            except Exception:
                operation = "unavailable"
                issues.append({"field": "preset.avatar", "code": "avatar_unavailable", "message": "当前数字人生成方式尚未开放，请更换方式"})
            defaults = [*(["tts"] if not models else []), *([operation] if operation else [])]
            if body.authorization.default_model_policy != "service_default_explicit" or any(item not in body.authorization.allowed_operations for item in defaults):
                issues.append({"field": "authorization.allowed_operations", "code": "default_model_authorization_required",
                               "message": "请确认本次所选生成方式使用后台默认配置"})
        return {"ready": not issues, "issues": issues, "required_model_codes": models,
                "required_default_operations": defaults if body.execution == "cloud" and preset else [],
                "unresolved_model_operations": unresolved,
                "plan": {"stages": [{"id": kind, "label": label} for kind, label in execution_stages({"schema_version": 2, "configuration": {"publishing": {"mode": body.publishing.mode}}})],
                         "goal": body.publishing.mode, "budget_kind": "submission_budget"}}

    def create(self, user, body):
        body = body if isinstance(body, WorkflowAutomationCreate) else WorkflowAutomationCreate.model_validate(body)
        if body.draft_id:
            with self._estimate_lock:
                lock = self._draft_locks.setdefault((user, body.draft_id), threading.RLock())
            # Only the same new-task identity is serialized. Other tasks keep
            # their existing independent execution and preparation behavior.
            with lock:
                return self._create(user, body)
        return self._create(user, body)

    def _create(self, user, body):
        body = body if isinstance(body, WorkflowAutomationCreate) else WorkflowAutomationCreate.model_validate(body)
        self.initialize()
        estimate = None
        if body.direction.length_mode != "legacy" and not body.estimate_id:
            raise self.error(409, "estimate_required", "请先查看本次预计积分并确认制作")
        if body.estimate_id:
            existing = self.store.one("SELECT value FROM production_runs WHERE user_id=? AND request_id=?", (user, body.request_id))
            if existing:
                old_run = json.loads(existing["value"])
                bindings = [old_run.get("_estimate_binding") or {}, *old_run.get("_estimate_history", [])]
                if not any(binding.get("id") == body.estimate_id for binding in bindings):
                    raise self.error(409, "idempotency_conflict", "此请求编号已用于其他制作输入")
                original_estimate = self.estimates._read(user, body.estimate_id)
                # A resumed run may have new configuration and authorization.
                # Recover only the claimed original input, without renewing or
                # revalidating its expired pricing/file authorization.
                if (original_estimate.get("claimed_request") != body.request_id or
                        self.estimates.normalize(body) != self.estimates.normalize(original_estimate["plan"])):
                    raise self.error(409, "idempotency_conflict", "此请求编号已用于其他制作输入")
                return self.manager.get(user, old_run["id"])
            resolver = self.estimates.resolve_planned if body.schedule is not None and body.fee_policy == "automatic" else self.estimates.resolve
            body, estimate = resolver(user, body)
        from .workflow_schedule import prepare_start
        body, start_status, start_fields = prepare_start(body)
        configuration = self._configuration(body)
        payload = encoded(configuration | ({"estimate_id": body.estimate_id} if body.estimate_id else {}))
        old = self.store.one("SELECT id,payload FROM production_runs WHERE user_id=? AND request_id=?", (user, body.request_id))
        if old:
            if old["payload"] != payload:
                raise self.error(409, "idempotency_conflict", "此请求编号已用于其他制作输入")
            return self.manager.get(user, old["id"])
        checked = self.preflight(user, body)
        if not checked["ready"]:
            raise self.error(409, checked["issues"][0]["code"], checked["issues"][0]["message"])
        editing_template_snapshots = []
        for effect_id in body.editing.effect_ids:
            if effect_id.startswith("tpl."):
                from .edit_template_library import library
                from .editing_methods import resolve_effect
                library(self.app.state.settings.data_dir).resolve(effect_id, new_task=True)
                method = resolve_effect(effect_id, data_dir=self.app.state.settings.data_dir)
                editing_template_snapshots.append({key: method[key] for key in ("id", "revision", "schema", "files", "sample", "provenance", "engine", "native_pack_ref", "native_pack_refs", "native_style_id", "native_bundle_digest") if key in method})
        from .video_copy import ProjectCreate, ManualProjectCreate
        actions = self.app.state.video_copy_actions
        project_request = str(uuid5(NAMESPACE_URL, f"superip:{user}:{body.request_id}:project"))
        if body.source.kind == "url":
            project = actions.create(user, ProjectCreate(request_id=project_request))["project"]
        else:
            values = ({"existing_creation_id": body.source.creation_id, "expected_version": body.source.expected_version}
                      if body.source.kind == "creation" else {"title": body.source.title, "body": body.source.body})
            request = ManualProjectCreate(request_id=project_request, **values)
            if body.source.article:
                article = body.source.article
                origin, _ = self.app.state.article_sources.script_origin(user, article.id, article.sha256)
                project = actions.create_manual(user, request, article=origin)["project"]
            else:
                project = actions.create_manual(user, request)["project"]
        preset = self.manager.presets.snapshot(user, body.preset.id, body.preset.version)
        identifier, stamp = body.draft_id or str(uuid4()), timestamp()
        run = {"_ai_policy_snapshot": capture_policy(), "id": identifier, "schema_version": 2, "request_id": body.request_id, "version": 1,
               "control_version": 1, "control_mode": "automatic", "project_id": project["id"],
               "configuration": configuration, "preset_snapshot": preset,
               "_editing_template_snapshots": editing_template_snapshots,
               "creation": {}, "_creation": None, "execution": body.execution, "status": start_status, **start_fields,
               "stage": "learning" if body.source.kind == "url" else "narration",
               "steps": [_new_step(identifier, kind) for kind in ["narration", *([] if preset["options"]["avatar"].get("mode") == "narration" else ["avatar", *(["captions"] if preset["options"]["subtitles"]["enabled"] else [])]), "edit", "cover"]],
               "quote_input": None, "error": None, "paused_reason": None,
               "created_at": stamp, "updated_at": stamp, "_session_stamp": self.app.state.production_actions.session_stamp(),
               "_source_ready": False, "_commands": {}, "_avatar_operation": self._avatar_operation(user, preset) if body.execution == "cloud" else "lip_sync"}
        if getattr(getattr(self.app.state, "publishing", None), "manual_only", False):
            run["_organize_manual_copy"] = True
        if body.direction.length_mode == "legacy":
            profile = self.store.one("SELECT version,fields FROM ip_profiles WHERE user_id=?", (user,))
            run["_profile_snapshot"] = {"version": profile["version"], "fields": json.loads(profile["fields"])} if profile else {"version": 0, "fields": {}}
        if estimate:
            run["_estimate_binding"] = {"id": estimate["id"], "stage_limits": estimate["stage_limits"],
                                        "confirm_paid_stages": estimate.get("confirm_paid_stages", False)}
            if estimate.get("prepared_source"):
                original = estimate["prepared_source"]
                run["_commands"]["download"] = {"id": original["download_id"], "status": "submitted", "request_id": "estimate-source:" + original["download_id"]}
                run["_prepared_source"] = original
        from .content_center import ContentCenterService
        content = getattr(self.app.state, "content_center", None) or ContentCenterService(self.store, self.app.state.media)
        self.content = content
        initial_creation = None
        if project.get("current_creation_id"):
            detail = actions.detail(user, project["id"])
            document = detail.get("creation") or {}
            draft = document.get("current_draft") or {}
            initial_creation = {"id": document["id"], "title": draft.get("title", ""), "body": draft.get("body", "")}
        with self.manager.lock, self.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT id,payload FROM production_runs WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise self.error(409, "idempotency_conflict", "此请求编号已用于其他制作输入")
                return self.manager.get(user, old["id"])
            self.manager._exclusive(db, user, project["id"])
            if body.draft_id:
                from .workflow_drafts import require_available
                require_available(db, user, body.draft_id, self.error)
            if body.source.manuscript:
                from .workflow_manuscript import resolve_manuscript, attach_manuscript
                origin = resolve_manuscript(self.app, user, body.source, self.error)
                attach_manuscript(db, user, project, origin)
                run["_prepared_manuscript"] = origin
            if body.source.kind == "url":
                from .rewrite_policy import capture_rewrite, get_policy_snapshot
                run["_rewrite_context"] = capture_rewrite(db, user, body.direction.rewrite_mode or "preserve",
                    self.error, body.direction.expected_profile_version,
                    policy_snapshot=get_policy_snapshot(self.app))
            if estimate:
                self.estimates.claim(db, user, estimate["id"], body.request_id)
            assign_number(db, "production_runs", user, run)
            db.execute("INSERT INTO production_runs VALUES(?,?,?,?,?,?,?)", (identifier, user, project["id"], body.request_id, payload, start_status, encoded(run)))
            db.execute("INSERT INTO workflow_current_runs VALUES(?,?,?) ON CONFLICT(user_id,project_id) DO UPDATE SET run_id=excluded.run_id", (user, project["id"], identifier))
            content.bind_workflow(db, user, project["id"], identifier, initial_creation, title=body.source.title)
        return self.manager.get(user, identifier)

    def _update(self, user, original, **values):
        with self.manager.lock, self.store.transaction() as db:
            current = self.manager._read(user, original["id"], db)
            if current.get("control_version", 1) != original.get("control_version", 1) or current["status"] != "running":
                return False
            if all(current.get(key) == value for key, value in values.items()):
                return True
            current.update(values)
            self.manager._save(db, user, current)
            return True

    def _reserve_budget(self, db, user, run, points, *, confirmed=False):
        config = WorkflowAutomationCreate(request_id=run["request_id"], **run["configuration"])
        self._authorization(config)
        limit = run.get("configuration", {}).get("submission_limit_points")
        if limit is not None:
            from .connector_workflow_budget import reserve_points
            reserve_points(db, user, run["id"], _step(run)["request_id"], points, limit, self.error)
            return
        points = Decimal(str(points))
        if not points.is_finite() or points < 0:
            raise self.error(409, "invalid_quote", "当前预计积分无法确认，请重新查看费用")
        part = _step(run)
        binding = run.get("_estimate_binding")
        automatic = config.fee_policy == "automatic"
        if binding and not confirmed and not automatic and points > Decimal(binding["stage_limits"].get(part["kind"], "0")):
            raise self.error(409, "estimate_range_changed", "本次所需积分超出预计范围，请确认后继续")
        existing = db.execute("SELECT points FROM workflow_budget_reservations WHERE user_id=? AND run_id=? AND request_id=?", (user, run["id"], part["request_id"])).fetchone()
        if existing:
            if Decimal(existing[0]) != points:
                raise self.error(409, "quote_changed", "这一步的预计积分已有变化，请重新确认")
            return
        total = sum((Decimal(row[0]) for row in db.execute("SELECT points FROM workflow_budget_reservations WHERE user_id=? AND run_id=?", (user, run["id"]))), Decimal(0))
        if (binding and confirmed) or automatic:
            # The owned exact-input quote is verified by manager.approve.
            # Automatic fees follow current prices only inside this run's
            # selected operations/models and explicitly authorized attempts.
            if binding:
                binding["stage_limits"][part["kind"]] = str(points)
            run["configuration"]["authorization"]["submission_budget_points"] = str(max(
                Decimal(config.authorization.submission_budget_points),
                total - Decimal(str(run.get("_budget_baseline", "0"))) + points))
            config = WorkflowAutomationCreate(request_id=run["request_id"], **run["configuration"])
        if total - Decimal(str(run.get("_budget_baseline", "0"))) + points > Decimal(config.authorization.submission_budget_points):
            raise self.error(409, "submission_budget_exceeded", "本次后续提交预算不足，请重新确认费用与预算")
        db.execute("INSERT INTO workflow_budget_reservations VALUES(?,?,?,?)", (user, run["id"], part["request_id"], str(points)))

    def resume_plan(self, user, identifier):
        run = self.manager._read(user, identifier)
        if run.get("schema_version") != 2:
            raise self.error(409, "unsupported_workflow", "此任务请在原制作页面继续")
        context = self.app.state.production_actions.context(user, run["project_id"])
        reused, remaining, valid, jobs = [], [], {}, {}
        labels = {**dict(STAGES), "captions": "字幕"}
        creation = context.get("creation") or {}
        for part in run["steps"]:
            identifier = context["workspace"]["selected"].get(part["kind"])
            job = self.app.state.production_actions.get(user, identifier)["job"] if identifier else {}
            parent = {"avatar": "narration", "captions": "avatar", "edit": "narration" if run["preset_snapshot"]["options"]["avatar"].get("mode") == "narration" else "avatar", "cover": "edit"}.get(part["kind"])
            usable = bool(job and job.get("status") == "succeeded" and not job.get("stale")
                and job.get("project_id") == run["project_id"] and job.get("creation_id") == creation.get("id")
                and job.get("revision") == creation.get("revision") and (not parent or job.get("source_job_id") == valid.get(parent)))
            record = {"kind": part["kind"], "label": labels[part["kind"]]}
            if usable:
                valid[part["kind"]] = job["id"]
                jobs[part["kind"]] = job
                reused.append({**record, "job_id": job["id"]})
            else:
                remaining.append(record)
        if run["configuration"]["publishing"]["mode"] != "generate_only":
            remaining.append({"kind": "publish", "label": "发布"})
        fee, recover, existing_result = None, None, None
        if run["execution"] == "cloud":
            for original_part in run["steps"]:
                if original_part["kind"] not in {"narration", "avatar"} or not original_part.get("job_id"):
                    continue
                original_job = self.app.state.production_actions.get(user, original_part["job_id"])["job"]
                if original_job["status"] in {"queued", "running", "reconciliation_required"} or _unresolved_remote(original_job):
                    recover = {"kind": original_part["kind"], "job_id": original_job["id"], "request_id": original_part["request_id"], "status": original_job["status"]}
                    break
        if not recover and run["execution"] == "cloud" and remaining and remaining[0]["kind"] in {"narration", "avatar"}:
            kind = remaining[0]["kind"]
            trial = deepcopy(run)
            trial["_creation"] = context.get("creation")
            for part in trial["steps"]:
                if part["kind"] in jobs:
                    job = jobs[part["kind"]]
                    part.update(job_id=job["id"], status="succeeded", _output=deepcopy(job.get("output") or {}))
            part = next(part for part in trial["steps"] if part["kind"] == kind)
            original_job = (self.app.state.production_actions.get(user, part["job_id"])["job"] if part.get("job_id") else
                            self.app.state.production_actions.find(user, part["request_id"])["job"] if part["status"] == "submitting" else None)
            if original_job and (original_job["status"] in {"queued", "running", "reconciliation_required"} or _unresolved_remote(original_job)):
                recover = {"kind": kind, "job_id": original_job["id"], "request_id": part["request_id"], "status": original_job["status"]}
            elif not original_job and part["status"] == "submitting":
                recover = {"kind": kind, "job_id": None, "request_id": part["request_id"], "status": "submitting"}
            elif original_job and original_job["status"] == "succeeded":
                existing_result = {"kind": kind, "job_id": original_job["id"]}
            retry_required = not recover and not existing_result and bool((original_job and original_job["status"] in {"failed", "cancelled", "interrupted"}) or part["status"] in {"failed", "interrupted", "cancelled"})
            if retry_required:
                self.manager._reset_step(trial, part)
                fee = {"kind": kind, "attempt": part["attempt"], "quote_input": self.manager._quote_input(trial, part),
                       "message": "这一步需要重新生成，请确认本次预计积分。"}
        source_kind='narration' if run['preset_snapshot']['options']['avatar'].get('mode')=='narration' else 'avatar'
        source_job=jobs.get(source_kind) or {}
        from .workflow_edit_replacement import source_aspect
        source_mode = 'narration' if source_kind == 'narration' else 'presenter'
        aspect = source_aspect(run, source_mode, source_job.get('output') or {})
        aspect_message = '原素材画幅未知或与原任务比例不一致，暂时不能更换模板。' if source_job and not aspect else None
        from .editing_methods import describe_job
        current_template=describe_job({'effect_id':run['configuration']['editing']['primary_effect_id']})
        batch_id=(run.get('_commands',{}).get('edit-batch') or {}).get('id')
        if batch_id:
            batch=self.app.state.production_edit_batches.get(user,batch_id)
            primary=next((j for j in batch.get('jobs',[]) if j.get('effect_id')==run['configuration']['editing']['primary_effect_id']),None)
            if primary:current_template=describe_job(deepcopy(primary))
        return {"schema_version": 2, "version": run["version"], "configuration": _safe(run["configuration"]),
                'editing_context':{'can_replace':run.get('stage')=='edit' and bool(source_job and aspect), 'aspect_message':aspect_message,
                    'current_template':current_template.get('effect_name',run['configuration']['editing']['primary_effect_id']),
                    'presenter_mode':source_mode,'source':source_job.get('output') or {},
                    'aspect':aspect},
                "reused_steps": reused, "remaining_steps": remaining,
                "needs_confirmation": {"authorization": run.get("control_mode") == "manual", "fee": fee,
                                       "recover_original": recover, "existing_result": existing_result,
                                       "publication": run.get("paused_reason") == "publication_review_required"},
                "workspace_version": context["workspace"]["version"], "selected": context["workspace"]["selected"],
                "creation": {key: (context.get("creation") or {}).get(key) for key in ("id", "version", "revision", "title")},
                "requires_authorization": run.get("control_mode") == "manual" or run.get("paused_reason") == "publication_review_required"}

    def can_resume_edit(self, user, run):
        if run["status"] == "failed" and run.get("stage") == "edit":
            batch_id = (run.get("_commands", {}).get("edit-batch") or {}).get("id")
            if batch_id:
                batch = self.app.state.production_edit_batches.get(user, batch_id)
                primary = next((job for job in batch.get("jobs", []) if job.get("inputs", {}).get("options", {}).get("effect_id") == run["configuration"]["editing"]["primary_effect_id"]), {})
                return primary.get("can_resume") is True
        return False

    def resume(self, user, identifier, body):
        planned = self.manager._read(user, identifier)
        if planned.get('_start_plan') and not planned.get('_schedule_started_at'):
            raise self.error(409, 'schedule_not_started', '请从任务总览查看或调整这条制作安排')
        from .workflow_execution_config import WorkflowAutomationResume
        body = body if isinstance(body, WorkflowAutomationResume) else WorkflowAutomationResume.model_validate(body)
        original = self.manager._read(user, identifier)
        if original.get("schema_version") != 2 or original["version"] != body.expected_version:
            raise self.error(409, "version_conflict", "制作流程状态已变化，请重新查看后继续")
        from .workflow_prerequisite_recovery import legacy_missing_prerequisite
        restored_prerequisite = legacy_missing_prerequisite(original)
        if original["status"] not in {"paused", "interrupted", "failed"} and not restored_prerequisite and not (original["status"] == "waiting_confirmation" and body.fee_policy == "automatic"):
            raise self.error(409, "run_not_recoverable", "当前流程无需继续，已有结果仍可查看")
        if restored_prerequisite and body.authorization is None:
            raise self.error(409, "authorization_required", "请重新确认剩余制作范围，核对恢复的素材后继续")
        plan = self.resume_plan(user, identifier)
        resume_saved_edit = self.can_resume_edit(user, {**original, 'status': 'failed'} if restored_prerequisite else original)
        recovery = plan["needs_confirmation"].get("recover_original")
        if recovery:
            if not body.recover_original:
                raise self.error(409, "original_recovery_required", "请先查询原任务，已有提交不会重复生成")
            return self._recover_original(user, original, recovery)
        if body.recover_original:
            return self.manager.get(user, identifier)
        if plan["needs_confirmation"].get("existing_result"):
            raise self.error(409, "result_selection_required", "原任务已有生成结果，请先选用已有结果后继续")
        fee = plan["needs_confirmation"]["fee"]
        automatic = (body.fee_policy or original["configuration"].get("fee_policy")) == "automatic"
        if fee and not automatic and (body.fee_confirmation is None or body.fee_confirmation.kind != fee["kind"] or body.fee_confirmation.attempt != fee["attempt"]):
            raise self.error(409, "fee_confirmation_required", "请确认本次重新生成的预计积分后继续")
        if body.fee_confirmation:
            self.app.state.cloud_workbench.prepared_quote(user, body.fee_confirmation.quote_id)
        manual = original.get("control_mode") == "manual"
        if (manual or original.get("paused_reason") == "publication_review_required") and body.authorization is None:
            raise self.error(409, "authorization_required", "请重新确认本次剩余制作与发布范围")
        config = deepcopy(original["configuration"])
        if body.fee_policy:
            config["fee_policy"] = body.fee_policy
        if body.authorization:
            config["authorization"] = body.authorization.model_dump()
        configuration = WorkflowAutomationCreate(request_id=original["request_id"], **config)
        self._authorization(configuration)
        if body.fee_confirmation and body.authorization:
            accepted = Decimal(body.fee_confirmation.accepted_points)
            if not accepted.is_finite() or accepted < 0 or accepted > Decimal(body.authorization.submission_budget_points):
                raise self.error(409, "submission_budget_exceeded", "本次重新生成的预计积分超过后续提交预算，请调整预算后确认")
        stamp = self.app.state.production_actions.authorize(user)
        context = self.app.state.production_actions.context(user, original["project_id"])
        if (manual or body.editing or restored_prerequisite) and (body.expected_workspace_version != context["workspace"]["version"] or
                       body.expected_creation_version != (context.get("creation") or {}).get("version")):
            raise self.error(409, "input_changed", "选用结果或口播稿已有变化，请重新确认当前内容")
        if restored_prerequisite:
            # Reuse the existing authoritative source/preset checks, including
            # physical asset digests. Absence alone never grants permission to
            # adopt a newer script, asset version or completed job selection.
            context = self.manager._context(user, {**original, '_session_stamp': stamp})
            reusable = {part['kind']: part['job_id'] for part in plan['reused_steps']}
            position = next((i for i, part in enumerate(original['steps']) if part['kind'] == original['stage']), None)
            if not position or any(part.get('status') != 'succeeded' for part in original['steps'][:position]):
                raise self.error(409, 'original_recovery_required', '请先核对原任务的上游结果，不会重新提交收费生成')
            if any(part.get('status') == 'succeeded' and reusable.get(part['kind']) != part.get('job_id') for part in original['steps']):
                raise self.error(409, 'source_not_current', '已完成结果不再对应原任务，请核对当前内容')
        replacement=None
        if body.editing:
            from .workflow_edit_replacement import prepare
            replacement=prepare(self,user,original,body.editing,context)
        # Apply the fresh authorization and checked selection identity under the
        # same control lock used by takeover and scheduler commands.
        with self.manager.lock:
            if manual and original.get("_source_ready"):
                resumed = self.manager._resume_manual(user, original, body.expected_version, stamp,
                    expected_workspace_version=body.expected_workspace_version, expected_creation_version=body.expected_creation_version)
                version = resumed["version"]
            else:
                version = body.expected_version
            def apply(db, run):
                if restored_prerequisite:
                    from .production import _current, _workspace, _read, _stale
                    if stamp != self.app.state.production_actions.session_stamp():
                        raise self.error(401, 'session_changed', '登录状态已变化，请重新登录后继续')
                    self.manager._exclusive(db, user, run['project_id'], run['id'])
                    current = _current(db, user, run['project_id'], self.error, require=True)
                    workspace = _workspace(db, user, run['project_id'])
                    if (_guard(current) != _guard(original['_creation']) or not current.get('approved')
                            or workspace['version'] != body.expected_workspace_version
                            or current['version'] != body.expected_creation_version):
                        raise self.error(409, 'input_changed', '稿件或选用结果已变化，请重新查看后继续')
                    snapshot = original['preset_snapshot']
                    self.manager.presets._recheck(db, user, snapshot['options'], snapshot['_asset_snapshots'])
                    for part in run['steps']:
                        if part.get('status') != 'succeeded':continue
                        job = _read(db, 'production_jobs', part['job_id'], user, self.error)
                        if (workspace['selected'].get(part['kind']) != job['id'] or job['status'] != 'succeeded'
                                or _stale(db, user, job, self.error)):
                            raise self.error(409, 'source_not_current', '已完成结果已变化，请核对当前选择')
                    run.setdefault('_prerequisite_recovery_history', []).append({
                        'status': run['status'], 'error': deepcopy(run.get('error')), 'stage': run['stage'],
                        'version': run['version'], 'recovered_at': timestamp()})
                if replacement:
                    from .production import production_project_busy
                    if production_project_busy(db,user,run['project_id']):
                        raise self.error(409,'production_busy','此内容仍有制作任务未完成，请先等待或核对原任务。')
                    from .production import _workspace,_current
                    if (_workspace(db,user,run['project_id'])['version']!=body.expected_workspace_version
                            or _current(db,user,run['project_id'],self.error,require=True).get('version')!=body.expected_creation_version):
                        raise self.error(409,'input_changed','选用结果或稿件已变化，请重新查看后更换模板。')
                    from .workflow_edit_replacement import apply as replace_edit
                    replace_edit(self,run,replacement)
                    config['editing']=replacement['editing']
                if not replacement and (original["status"] == "failed" or restored_prerequisite) and not manual and not resume_saved_edit:
                    part = _step(run)
                    if part and original.get("stage") in {part["kind"], "captions" if part["kind"] == "captions" else part["kind"]}:
                        self.manager._reset_step(run, part)
                    run["_command_generation"] = run.get("_command_generation", 1) + 1
                    commands = deepcopy(run.get("_commands", {}))
                    names = {"learning": ("download", "transcription"), "writing": ("rewrite",), "edit": ("edit-batch",), "cover": ("channel-covers",)}.get(original.get("stage"), ())
                    for name in names:
                        previous = commands.pop(name, None)
                        if previous:
                            run.setdefault("_command_history", []).append({"name": name, **previous})
                    run["_commands"] = commands
                if manual and not original.get("_source_ready"):
                    from .production import _current, _workspace
                    current = _current(db, user, run["project_id"], self.error, require=False)
                    if (_workspace(db, user, run["project_id"])["version"] != body.expected_workspace_version
                            or (current or {}).get("version") != body.expected_creation_version):
                        raise self.error(409, "input_changed", "稿件或选用结果已变化，请重新确认当前内容")
                    if current and current.get("approved"):
                        run.update(_source_ready=True, _creation=deepcopy(current),
                            creation={key: current[key] for key in ("id", "version", "revision", "title")}, stage="narration")
                run.update(status="running", control_mode="automatic", control_version=run.get("control_version", 1) + 1,
                    paused_reason=None, error=None, quote_input=None, _session_stamp=stamp, configuration=config,
                    _publication_reviewed=original.get("paused_reason") == "publication_review_required")
                if not replacement and original.get("stage") == "edit" and (original["status"] in {"paused", "interrupted"} or resume_saved_edit):
                    run["_resume_native"] = True
                if body.authorization:
                    if run.get("_estimate_binding"):
                        run.setdefault("_estimate_history", []).append(run.pop("_estimate_binding"))
                    run["_budget_baseline"] = str(sum((Decimal(row[0]) for row in db.execute("SELECT points FROM workflow_budget_reservations WHERE user_id=? AND run_id=?", (user, identifier))), Decimal(0)))
                if automatic:
                    part = _step(run)
                    if part:
                        run.setdefault("_authorized_attempts", {})[part["kind"]] = part["attempt"]
                if fee and not automatic:
                    part = _step(run)
                    if not part or part["kind"] != fee["kind"] or part["attempt"] != fee["attempt"]:
                        raise self.error(409, "version_conflict", "待生成步骤已变化，请重新确认费用")
                    run.update(status="waiting_confirmation", quote_input=self.manager._quote_input(run, part))
            resumed = self.manager._change(user, identifier, version, apply)
            if fee and not automatic:
                return self.manager.approve(user, identifier, RunApproval(expected_version=resumed["version"], quote_id=body.fee_confirmation.quote_id,
                    accepted_points=body.fee_confirmation.accepted_points), before_approval=lambda db, run, points: self._reserve_budget(db, user, run, points))
            return resumed

    async def _command(self, user, run, name, action):
        """Persist identity first; replay invokes the same idempotent service."""
        request_id = f"workflow:{run['id']}:{name}:{run.get('_command_generation', 1)}"
        commands = deepcopy(run.get("_commands", {}))
        command = commands.get(name, {"request_id": request_id, "status": "submitting"})
        if command.get("id"):
            return command["id"]
        commands[name] = command
        if not self._update(user, run, _commands=commands):
            return None
        marker = (user, run["id"])
        with self.manager.lock:
            latest = self.manager._read(user, run["id"])
            if latest.get("control_mode") == "manual" or latest["status"] != "running":
                return None
            self.manager.submitting.add(marker)
        try:
            result = await asyncio.to_thread(action, request_id)
            if hasattr(result, "__await__"):
                result = await result
            command.update(id=result, status="submitted")
            commands[name] = command
            self._update(user, run, _commands=commands, _waiting_for=None, _not_before=None)
            return result
        except Exception as exc:
            if getattr(exc, "code", "") in {"agent_busy", "local_agent_busy", "download_queue_full", "asr_queue_full"} and not command.get("id"):
                count = command.get("wait_attempts", 0) + 1
                command.update(status="waiting_resource", wait_attempts=count)
                commands[name] = command
                self._update(user, run, _commands=commands,
                    _waiting_for={"code": "local_resource_busy", "message": "等待本机资源", "command": name},
                    _not_before=(datetime.now(timezone.utc) + timedelta(seconds=min(30, 2 ** min(count, 4)))).isoformat())
                return None
            raise
        finally:
            with self.manager.lock:
                self.manager.submitting.discard(marker)

    @async_policy_job_scope(2)
    async def _source(self, user, run):
        from .video_copy import ProjectInputs, ProjectScriptSave, RewriteStart, RewriteCandidateAction
        config = WorkflowAutomationCreate(request_id=run["request_id"], **run["configuration"])
        actions = self.app.state.video_copy_actions
        guard = {"run_id": run["id"], "control_version": run.get("control_version", 1)}
        if config.source.kind == "url" and config.direction.length_mode == "legacy" and not run.get("_rewrite_context"):
            profile = self.store.one("SELECT version FROM ip_profiles WHERE user_id=?", (user,))
            if (profile["version"] if profile else 0) != run.get("_profile_snapshot", {}).get("version", 0):
                raise self.error(409, "input_changed", "内容定位已修改，请重新确认本次改写范围")
        if config.source.kind == "url":
            downloads = self.app.state.video_downloads
            download_id = await self._command(user, run, "download", lambda request: downloads.create_download(user, request, config.source.url, run["project_id"])["id"])
            if not download_id:
                return
            download = downloads.get_download(user, download_id)
            if download["status"] in {"failed", "cancelled", "interrupted"}:
                raise self.error(409, (download.get("error") or {}).get("code", "download_failed"), "参考视频读取未完成，请更换链接或上传视频")
            if download["status"] != "succeeded":
                return
            source = downloads.get_source(user, download["video_source_id"])
            texts = [text for text in source.get("texts", []) if text.get("kind") in {"transcript", "user_correction"}]
            selected_original = (run.get("_prepared_source") or {}).get("text_id") or source.get("selected_text_id")
            text_id = next((text["id"] for text in texts if text["id"] == selected_original), texts[-1]["id"] if texts else None)
            if not text_id:
                transcription_id = await self._command(user, self.manager._read(user, run["id"]), "transcription", lambda request: downloads.create_transcription(user, source["id"], request, run["project_id"])["id"])
                transcription = downloads.get_transcription(user, source["id"], transcription_id) if transcription_id else None
                if not transcription or transcription["status"] in {"queued", "running"}:
                    return
                if transcription["status"] != "succeeded":
                    raise self.error(409, "transcription_failed", "原视频的文字未提取完成，请检查原视频后继续")
                source = downloads.get_source(user, source["id"])
                texts = [text for text in source.get("texts", []) if text.get("kind") in {"transcript", "user_correction"}]
                text_id = texts[-1]["id"] if texts else None
                if not text_id:
                    raise self.error(409, "transcription_failed", "参考视频尚无完整口播文字，请提取后继续")
            detail = actions.detail(user, run["project_id"])
            if not detail["project"].get("text_id"):
                modern = config.direction.length_mode != "legacy"
                from .text_length import custom_target_words
                words = custom_target_words(config.direction.target_words, config.direction.target_seconds) if config.direction.length_mode == "custom" else None
                actions.update_inputs(user, run["project_id"], ProjectInputs(expected_version=detail["project"]["version"], source_id=source["id"], text_id=text_id,
                    style=config.direction.instructions if config.direction.rewrite_mode or not modern else "",
                    product=config.direction.product if config.direction.rewrite_mode == "business" else "",
                    selling_points=config.direction.selling_points if config.direction.rewrite_mode == "business" else "",
                    audience=config.direction.audience if config.direction.rewrite_mode in {"persona", "business"} else "",
                    target_seconds=None if modern else config.direction.target_seconds, **({"target_words": words} if modern else {})), workflow_control=guard,
                    profile_independent=modern)
            self._update(user, self.manager._read(user, run["id"]), stage="writing")
            rewrite_mode = (run.get("_rewrite_context") or {}).get("mode", "preserve")
            rewrite_id = await self._command(user, self.manager._read(user, run["id"]), "rewrite", lambda request: self._rewrite(user, run["project_id"], RewriteStart(request_id=request, candidate_mode=True, rewrite_mode=rewrite_mode), guard))
            if not rewrite_id:
                return
            rewrite = actions.get_run(user, rewrite_id)
            if rewrite["status"] in {"queued", "running"}:
                return
            if rewrite["status"] != "completed":
                raise self.error(409, "rewrite_failed", "口播稿生成未完成，请查看正文后继续")
            detail = actions.detail(user, run["project_id"])
            if (rewrite.get("candidate") or {}).get("state") == "ready":
                self._authorization(config)
                actions.apply_candidate(user, rewrite_id, RewriteCandidateAction(request_id=f"workflow:{run['id']}:adopt", action="adopt",
                    expected_project_version=detail["project"]["version"], expected_creation_version=detail["creation"]["version"]), workflow_control=guard)
        detail = actions.detail(user, run["project_id"])
        creation = detail["creation"]
        if not creation:
            raise self.error(409, "revision_not_approved", "请先完成口播稿")
        draft = creation.get("current_draft") or {}
        self._authorization(config)
        if creation.get("status") != "approved":
            actions.save_script(user, run["project_id"], ProjectScriptSave(request_id=f"workflow:{run['id']}:approve-script", expected_version=detail["project"]["version"],
                expected_creation_id=creation["id"], expected_creation_version=creation["version"], body=draft.get("body", ""), approve=True), workflow_control=guard)
        context = await asyncio.to_thread(self.app.state.production_actions.context, user, run["project_id"])
        current = context["creation"]
        operation = run["_avatar_operation"]
        if self._update(user, self.manager._read(user, run["id"]), _source_ready=True, _creation=current,
                        creation={key: current[key] for key in ("id", "version", "revision", "title")}, stage="narration", _avatar_operation=operation):
            from .content_center import ContentCenterService
            service = getattr(self.app.state, "content_center", None) or ContentCenterService(self.store, self.app.state.media)
            with self.store.transaction() as db:
                service.bind_workflow(db, user, run["project_id"], run["id"], current)

    async def _rewrite(self, user, project_id, body, guard):
        from .content_center import ContentCenterService
        self.content = getattr(self.app.state, "content_center", None) or ContentCenterService(self.store, self.app.state.media)
        frozen = self.manager._read(user, guard["run_id"]).get("_rewrite_context")
        result = await self.app.state.video_copy_actions.rewrite(user, project_id, body, workflow_control=guard,
                                                              **({"frozen_rewrite": frozen} if frozen else {}))
        return result["run"]["id"]

    def bind_creation(self, db, user, project_id, creation_id, run_id):
        row = db.execute("SELECT value FROM creations WHERE user_id=? AND id=?", (user, creation_id)).fetchone()
        if row and getattr(self, "content", None):
            self.content.bind_workflow(db, user, project_id, run_id, json.loads(row[0]))

    def _recover_original(self, user, original, recovery):
        actions = self.app.state.production_actions
        job = (actions.get(user, recovery["job_id"])["job"] if recovery.get("job_id") else actions.find(user, recovery["request_id"])["job"])
        if not job:
            return self.manager.get(user, original["id"])
        if job.get("project_id") != original["project_id"] or job.get("kind") != recovery["kind"] or job.get("request_id") != recovery["request_id"]:
            raise self.error(409, "source_not_current", "原任务关联已变化，请重新查看制作详情")
        if job.get("execution") == "cloud" and _unresolved_remote(job):
            original_job_id = job["id"]
            job = actions.recover(user, job["id"])["job"]
            if job.get("id") != original_job_id:
                raise self.error(409, "source_not_current", "恢复结果与原任务不同，请重新查看任务")
        def archive(db, current):
            part = next(part for part in current["steps"] if part["request_id"] == recovery["request_id"])
            part.update(job_id=job["id"], status=job["status"], error=job.get("error"))
            if job["status"] == "succeeded":
                part["_output"] = deepcopy(job.get("output") or {})
        return self.manager._change(user, original["id"], original["version"], archive)

    async def tick(self, *, wait=True):
        workspace = getattr(self, 'workspace', None)
        if workspace:
            workspace.scheduler.tick()
            if self._batch_recovery is None or self._batch_recovery.done():
                self._batch_recovery = asyncio.create_task(asyncio.to_thread(workspace.recover_pending))
        query = "SELECT rowid AS cursor,user_id,id FROM production_runs WHERE json_extract(value,'$.schema_version')=2 AND (status IN ('running','waiting_confirmation') OR (status IN ('paused','interrupted','cancelled','stale') AND json_extract(value,'$._commands.publishing.id') IS NOT NULL)) AND rowid>? ORDER BY rowid LIMIT 100"
        rows = self.store.all(query, (self._scan_cursor,))
        if not rows and self._scan_cursor:
            self._scan_cursor = 0
            rows = self.store.all(query, (0,))
        started = []
        for row in rows:
            if self.stopping:
                break
            self._scan_cursor = row['cursor']
            key = (row['user_id'], row['id'])
            current = self._inflight.get(key)
            if current is not None and not current.done():
                continue
            task = asyncio.create_task(self._tick_run(*key), name='workflow:' + row['id'])
            self._inflight[key] = task
            def finished(done, key=key):
                if self._inflight.get(key) is done:
                    self._inflight.pop(key, None)
            task.add_done_callback(finished)
            started.append(task)
        if wait:
            await asyncio.gather(*started)
            if self._batch_recovery:
                await self._batch_recovery

    async def _tick_run(self, user, identifier):
        run = self.manager._read(user, identifier)
        if run.get('_not_before') and instant(run['_not_before']) > datetime.now(timezone.utc):
            return
        try:
            if run['status'] not in {'running', 'waiting_confirmation'}:
                publication = run.get('_commands', {}).get('publishing', {}).get('id')
                if publication:
                    await self._track_publication(user, run, publication)
                return
            from .editing_retirement import require_supported
            for effect in run.get('configuration', {}).get('editing', {}).get('effect_ids', []):
                require_supported(effect)
            self.manager._check_session(run)
            if not run.get('_source_ready'):
                await self._source(user, run)
            else:
                await self._production(user, run)
        except Exception as exc:
            if not run.get('_source_ready'):
                self._update(user, self.manager._read(user, identifier), status='failed', error={'code': getattr(exc, 'code', 'source_failed'), 'message': '内容来源或口播稿需要处理，请查看当前步骤后继续。'})
            else:
                self.manager._problem(user, identifier, exc)

    @async_policy_job_scope(2)
    async def _production(self, user, run):
        part = _step(run)
        if run["status"] == "waiting_confirmation":
            await self._paid(user, run, part)
            return
        if part and part["kind"] not in {"edit", "cover"}:
            await asyncio.to_thread(self.manager._advance, user, run["id"])
            return
        if part and part["kind"] == "edit":
            await self._editing(user, run)
            return
        # Covers and publishing are added through the same guarded service
        # boundaries; no second scheduler owns the run.
        if part:
            await asyncio.to_thread(self.manager._advance, user, run["id"])
            return
        await self._publish(user, run)

    async def _paid(self, user, run, part):
        config = WorkflowAutomationCreate(request_id=run["request_id"], **run["configuration"])
        self._authorization(config)
        binding = run.get("_estimate_binding")
        automatic = config.fee_policy == "automatic"
        if automatic and part.get("_quote_retry", {}).get("next_at", 0) > datetime.now(timezone.utc).timestamp():
            return
        if binding:
            try:
                await asyncio.to_thread(self.estimates.validate_binding, user, self.estimates._read(user, binding["id"]), allow_price_change=automatic)
            except Exception as exc:
                if automatic and self.manager.defer_automatic_quote(user, run, exc):
                    return
                raise
            if binding.get("confirm_paid_stages") and not automatic:
                # Continue the same automatic run after explicit UI approval.
                # Until then leave the existing waiting_confirmation state.
                return
        # First-generation scope never authorizes a new paid attempt after a
        # failure, even when the earlier frozen points were refunded.
        if part["attempt"] != run.get("_authorized_attempts", {}).get(part["kind"], 1):
            return
        quote_input = deepcopy(run["quote_input"])
        operation = quote_input["operation"]
        model = quote_input.get("model_code")
        if model and model != "provider-default":
            if model not in config.authorization.allowed_model_codes:
                raise self.error(409, "model_authorization_required", "本次声音模型不在授权范围，请重新确认")
        elif config.authorization.default_model_policy != "service_default_explicit" or operation not in config.authorization.allowed_operations:
            raise self.error(409, "default_model_authorization_required", "请确认本次生成方式使用后台默认配置")
        try:
            helper = self.app.state.cloud_workbench
            preparer = getattr(helper, "prepare_quote_nonblocking", helper.prepare_quote)
            quote = await asyncio.to_thread(preparer, user,
                {"request_id": self.manager.automatic_quote_request_id(run, part), **quote_input})
        except Exception as exc:
            if getattr(exc, "code", None) == "asset_preparing":
                return
            if automatic and self.manager.defer_automatic_quote(user, run, exc):
                return
            raise
        points = Decimal(str(quote["points"]))
        if not points.is_finite() or points < 0:
            raise self.error(409, "invalid_quote", "当前预计积分无法确认，请稍后继续")
        if binding and not automatic and points > Decimal(binding["stage_limits"].get(part["kind"], "0")):
            return
        try:
            await asyncio.to_thread(self.manager.approve, user, run["id"], RunApproval(expected_version=run["version"], quote_id=quote["id"], accepted_points=str(points)),
                before_approval=lambda db, current, amount: self._reserve_budget(db, user, current, amount))
        except Exception as exc:
            # A pause/takeover while the quote was in flight must win without
            # a paid submission or rewriting the user's newer state as failed.
            if automatic and self.manager.defer_automatic_quote(user, run, exc):
                return
            if getattr(exc, "code", None) != "version_conflict" or self.manager._read(user, run["id"])["version"] == run["version"]:
                raise

    async def _editing(self, user, run):
        from .production_edit_batches import EditBatchCreate
        config = run["configuration"]
        source = next(part for part in run["steps"] if part["kind"] == ("narration" if run["preset_snapshot"]["options"]["avatar"].get("mode") == "narration" else "avatar"))
        guard = {"run_id": run["id"], "control_version": run.get("control_version", 1)}
        body = EditBatchCreate(presenter_mode="narration" if source["kind"] == "narration" else "presenter", request_id=(run.get("_commands", {}).get("edit-batch") or {}).get("request_id") or f"workflow:{run['id']}:edit-batch:{run.get('_command_generation', 1)}",
            project_id=run["project_id"], source_job_id=source["job_id"],
            effect_ids=[config["editing"]["primary_effect_id"], *[effect for effect in config["editing"]["effect_ids"] if effect != config["editing"]["primary_effect_id"]]],
            instruction=config["editing"].get("instruction", ""), materials=config["editing"].get("materials"),
            required_article_images=(config.get("source", {}).get("article") or {}).get("required_images", []))
        if run.get("_resume_native"):
            resumed_batch = await asyncio.to_thread(self.app.state.production_edit_batches.create, user, body, workflow_control=guard)
            for saved in resumed_batch.get("jobs", []):
                if saved["status"] in {"failed", "interrupted", "cancelled"} and saved.get("can_resume") is True:
                    await asyncio.to_thread(self.app.state.production_actions.resume_edit, user, saved["id"], workflow_control=guard, user_initiated=True)
            self._update(user, run, _resume_native=False)
        batch_id = await self._command(user, run, "edit-batch", lambda request: self.app.state.production_edit_batches.create(
            user, body.model_copy(update={"request_id": request}), workflow_control=guard)["id"])
        if not batch_id:
            return
        batch = await asyncio.to_thread(self.app.state.production_edit_batches.get, user, batch_id)
        primary = next((job for job in batch["jobs"] if job.get("inputs", {}).get("options", {}).get("effect_id") == config["editing"]["primary_effect_id"]), None)
        if not primary:
            primary_error = next((child.get("error") for child in batch.get("children", []) if child.get("effect_id") == config["editing"]["primary_effect_id"] and child.get("error")), None)
            if primary_error:
                raise self.error(409, "primary_edit_failed", "用于发布的视频剪辑未能开始，其他版本仍保留")
            if batch["status"] in {"interrupted", "needs_input"}:
                self._update(user, self.manager._read(user, run["id"]), status="interrupted", paused_reason="submission_unknown",
                    error={"code": "submission_unknown", "message": "正在核对原剪辑提交，请继续原任务，避免重复剪辑。"})
            return
        if primary["status"] in {"queued", "running"}:
            return
        if primary["status"] != "succeeded":
            raise self.error(409, "primary_edit_failed", "用于发布的视频剪辑未完成，其他版本仍保留")
        # Selecting the exact primary version is covered by this run's adoption
        # authorization. A faster optional result never substitutes for it.
        self._authorization(WorkflowAutomationCreate(request_id=run["request_id"], **config))
        with self.manager.lock, self.store.transaction() as db:
            latest = self.manager._read(user, run["id"], db)
            if latest.get("control_version", 1) != guard["control_version"] or latest["status"] != "running":
                return
            from .production import _read, _workspace, _select, _save_workspace, _stale
            job = _read(db, "production_jobs", primary["id"], user, self.error)
            if _stale(db, user, job, self.error):
                raise self.error(409, "input_changed", "视频来源已变化，请核对后继续")
            workspace = _workspace(db, user, run["project_id"])
            _select(db, user, workspace, job)
            _save_workspace(db, user, workspace)
            step = next(part for part in latest["steps"] if part["kind"] == "edit")
            step.update(job_id=job["id"], request_id=job["request_id"], status="succeeded", _output=deepcopy(job["output"]))
            latest.update(stage="cover", _native_edit_batch_id=batch_id)
            self.manager._save(db, user, latest)

    async def _publish(self, user, run):
        if getattr(getattr(self.app.state, 'publishing', None), 'manual_only', False):
            return await self._manual_publish(user, run)
        existing = (run.get("_commands", {}).get("publishing") or {}).get("id")
        if existing:
            batch = await asyncio.to_thread(self.app.state.publishing.get, user, existing)
            if batch["status"] == "draft":
                config = WorkflowAutomationCreate(request_id=run["request_id"], **run["configuration"])
                self._authorization(config)
                await asyncio.to_thread(self._confirm_publish, user, run, batch, config)
            await self._track_publication(user, run, existing)
            return
        config = WorkflowAutomationCreate(request_id=run["request_id"], **run["configuration"])
        if not await self._channels(user, run, config):
            return
        run = self.manager._read(user, run["id"])
        if config.publishing.mode == "generate_only":
            await asyncio.to_thread(self.manager._advance, user, run["id"])
            return
        self._update(user, run, stage="publish")
        run = self.manager._read(user, run["id"])
        self._authorization(config)
        if config.publishing.review_before_publish and not run.get("_publication_reviewed"):
            self._update(user, run, stage="publish", status="paused", paused_reason="publication_review_required",
                         error={"code": "publication_review_required", "message": "视频已保存，请查看本次作品与发布资料后继续。"})
            return
        projection = await asyncio.to_thread(self.app.state.production_actions.publish_input, user, run["project_id"])
        from .publishing import PublishCreateInput
        from .workflow_execution_publish import publication_targets
        targets = publication_targets(config.publishing.accounts, projection)
        batch_id = await self._command(user, run, "publishing", lambda request: self.app.state.publishing.prepare(user,
            PublishCreateInput(request_id=str(uuid5(UUID(run["id"]), "publishing")), media_job_id=projection["media_job"]["id"],
                title=projection["title"], body=projection.get("body", ""), cover_data_url=projection.get("cover_data_url"),
                publish_at=config.publishing.scheduled_at, targets=targets))["id"])
        if not batch_id:
            return
        batch = await asyncio.to_thread(self.app.state.publishing.get, user, batch_id)
        if batch["status"] == "draft":
            # Keep the run control lock until PublishService atomically freezes
            # and queues this exact batch. Takeover cannot race a new submit.
            if not await asyncio.to_thread(self._confirm_publish, user, run, batch, config):
                return
        await self._track_publication(user, self.manager._read(user, run["id"]), batch_id)

    async def _manual_publish(self, user, run):
        existing = (run.get('_commands', {}).get('publishing') or {}).get('id')
        if existing and not existing.startswith('manual-'):
            await self._track_publication(user, run, existing)
            self._update(user, run, status='paused', stage='publish', paused_reason='manual_publishing_required',
                         error={'code': 'manual_publishing_required', 'message': '原发布记录保留，请在多平台发布中处理原结果；不会自动再次发表。'})
            return
        config = WorkflowAutomationCreate(request_id=run['request_id'], **run['configuration'])
        if not existing:
            if not await self._channels(user, run, config): return
            if config.publishing.mode == 'generate_only':
                await asyncio.to_thread(self.manager._advance, user, run['id'])
                return
            from .manual_publishing_models import ManualPlanInput, ManualTargetInput
            from .workflow_execution_publish import publication_targets, channel_for
            organize = run.get('_organize_manual_copy', False)
            projection = await asyncio.to_thread(self.app.state.production_actions.publish_input, user, run['project_id'],
                                                 **({'unified_copy': True} if organize else {}))
            if organize:
                covers = projection.get('channel_covers') or {}
                variants = projection.get('channel_cover_variants') or {}
                targets = [ManualTargetInput(platform=account.platform, account_id=account.account_id,
                           cover_data_url=covers.get(channel_for(account.platform)),
                           covers=variants.get(channel_for(account.platform), [])) for account in config.publishing.accounts]
            else:
                targets = [ManualTargetInput(platform=t.platform, account_id=t.account_id, title=t.title, body=t.body,
                        short_title=t.option.get('short_title', ''), cover_data_url=t.cover_data_url,
                        covers=(projection.get('channel_cover_variants') or {}).get(
                            channel_for(t.platform), []))
                       for t in publication_targets(config.publishing.accounts, projection)]
            existing = await self._command(user, run, 'publishing', lambda request: self.app.state.manual_publishing.create(user,
                ManualPlanInput(request_id='manual:'+str(uuid5(UUID(run['id']), 'publishing')),
                    media_job_id=projection['media_job']['id'], title=projection['title'], body=projection.get('body', ''),
                    cover_data_url=projection.get('cover_data_url'), targets=targets, workflow_run_id=run['id'],
                    **({'organize_copy': True, 'tags': projection.get('tags'), 'copy_source': projection.get('copy_source')}
                       if organize else {})))['id'])
            if not existing: return
        plan = await asyncio.to_thread(self.app.state.manual_publishing.get, user, existing)
        completed = plan['state'] in {'complete', 'resolved'}
        self._update(user, self.manager._read(user, run['id']), _publishing_batch_id=existing,
            _publication_summary={'status': 'completed' if completed else 'needs_attention', 'batch_id': existing,
                                  'source': 'user_confirmation', 'counts': plan['counts']},
            status='completed' if completed else 'paused', stage='completed' if completed else 'publish',
            paused_reason=None if completed else 'manual_publication_pending',
            error=None if completed else {'code': 'manual_publication_pending', 'message': '发布清单已准备，请在官方页面发布并登记结果。'})

    async def _track_publication(self, user, run, batch_id):
        from .workflow_execution_publish import publication_tree, publication_state
        with self.store.transaction() as db:
            batches, targets = publication_tree(db, user, batch_id)
        if not batches:
            return
        batch = batches[0]
        state = publication_state(batch, targets)
        with self.manager.lock, self.store.transaction() as db:
            current = self.manager._read(user, run["id"], db)
            before = deepcopy(current)
            # This path observes existing submissions only. Authorization expiry
            # and manual control never prevent collecting their final results.
            current.update(_publishing_batch_id=batch_id, _publication_summary={"status": state, "publish_at": batch.get("publish_at"), "batch_id": batch_id}, stage="publish")
            if state == "completed" and current["status"] not in {"cancelled", "stale"} and current.get("control_mode") != "manual":
                current.update(status="completed", stage="completed", finished_at=current.get("finished_at") or timestamp(), error=None, paused_reason=None)
            elif state == "needs_attention" and current.get("control_mode") != "manual":
                current.update(status="paused", paused_reason="publication_needs_attention",
                    error={"code": "publication_needs_attention", "message": "部分发布需要处理，已有视频与已发布作品会保留。"})
            if current != before:
                self.manager._save(db, user, current)

    async def _channels(self, user, run, config):
        """Generate channel-size covers through the shared native service."""
        accounts = config.publishing.accounts
        if not accounts:
            return True
        from .production_title_cover import WorkspaceUpdate, WorkspaceMetadata, BatchCreate, CoverSelection
        service = self.app.state.title_cover
        guard = {"run_id": run["id"], "control_version": run.get("control_version", 1)}
        with self.store.transaction() as db:
            state = service.view(db, user, run["project_id"])
        from .workflow_execution_publish import channel_for
        channels = list(dict.fromkeys(channel_for(account.platform) for account in accounts))
        if any(channel not in {"douyin", "xiaohongshu", "wechat_channels", "bilibili", "kuaishou"} for channel in channels):
            raise self.error(409, "channel_unavailable", "所选平台的发布资料尚未开放，请先查看渠道设置")
        if state["ready"] and set(state["channels"]) == set(channels):
            self._bind_channel_cover(user, run)
            return True
        if run.get("_channels_configured") and set(state["channels"]) != set(channels):
            raise self.error(409, "input_changed", "渠道选择已变化，请核对本次发布账号后继续")
        self._update(user, run, stage="cover")
        run = self.manager._read(user, run["id"])
        if not run.get("_channels_configured"):
            self._authorization(config)
            metadata = dict(state["metadata"])
            organize = run.get("_organize_manual_copy", False)
            candidate_id = await self._command(user, run, "metadata", lambda request: self.app.state.production_actions.create(user,
                {"request_id": request, "project_id": run["project_id"], "kind": "metadata", "source_job_id": state["source_job_id"],
                 "options": {"auto_apply": False, **({"unified_copy": True} if organize else {})}}, workflow_control=guard)["job"]["id"])
            if not candidate_id:
                return False
            candidate = (await asyncio.to_thread(self.app.state.production_actions.get, user, candidate_id))["job"]
            if candidate["status"] in {"queued", "running"}:
                return False
            if candidate["status"] != "succeeded":
                raise self.error(409, "channel_copy_failed", "发布文案未能生成，请查看标题封面后继续")
            generated = candidate.get("output") or {}
            for key in ("title", "description", "tags", "cover_lines"):
                if not metadata.get(key) and generated.get(key):
                    metadata[key] = generated[key]
            if not metadata.get("title"):
                metadata = {**metadata, "title": run["creation"]["title"]}
            channel_metadata = dict(state.get("channel_metadata", {}))
            for channel in ([] if organize else channels):
                if not any((channel_metadata.get(channel) or {}).values()):
                    short_title = next((line for line in metadata.get("cover_lines", []) if len(line.encode("utf-16-le")) // 2 <= 16), "")
                    if not short_title and len(metadata["title"].encode("utf-16-le")) // 2 <= 16:
                        short_title = metadata["title"]
                    channel_metadata[channel] = {"title": metadata["title"], "description": metadata.get("description", ""), "short_title": short_title}
            # Only initialize this new run's state; preserve manual fields on
            # recovery and never replace an already edited channel caption.
            service.update(user, run["project_id"], WorkspaceUpdate(expected_version=state["version"],
                expected_metadata_version=state["metadata_version"], expected_source_job_id=state["source_job_id"],
                channels=channels, metadata=WorkspaceMetadata.model_validate(metadata), creation_id=state["creation_id"], revision=state["revision"],
                person_mode=state.get("person_mode", "auto"), person_asset_id=state.get("person_asset_id"),
                follow_title=True if not state.get("cover_text", "").strip() else state.get("follow_title", True), cover_text=state.get("cover_text", ""), instruction=state.get("instruction", ""),
                channel_metadata=channel_metadata,
                candidate_job_id=(candidate_id if organize and all(generated.get(key) == value for key, value in metadata.items()) else None)),
                workflow_control=guard)
            self._update(user, run, _channels_configured=True, stage="cover")
            return False
        guard = {"run_id": run["id"], "control_version": run.get("control_version", 1)}
        engine = run["preset_snapshot"]["options"]["cover"].get("engine", "local")
        if engine not in {"codebuddy", "local"}:
            engine = "local"
        batch_id = (run.get("_commands", {}).get("channel-covers") or {}).get("id")
        if not batch_id:
            self._authorization(config)
            planned = await asyncio.to_thread(service.create, user, run["project_id"], BatchCreate(request_id=f"workflow:{run['id']}:channel-plan", expected_version=state["version"],
                source_job_id=state["source_job_id"], engine=engine, plan_only=True), workflow_control=guard)
            plan = planned["plan"]
            batch_id = await self._command(user, run, "channel-covers", lambda request: service.create(user, run["project_id"], BatchCreate(request_id=request,
                expected_version=state["version"], source_job_id=state["source_job_id"], engine=engine, confirmed_calls=plan["calls"]), workflow_control=guard)["batch"]["id"])
        if not batch_id:
            return False
        with self.store.transaction() as db:
            state = service.view(db, user, run["project_id"])
        batch = next((batch for batch in state["batches"] if batch["id"] == batch_id), None)
        if not batch or batch["status"] in {"queued", "running"}:
            return False
        if batch["status"] != "succeeded":
            raise self.error(409, "channel_cover_failed", "部分渠道封面未完成，已有封面与视频仍保留")
        for item in batch["items"]:
            for slot in item["slots"]:
                with self.store.transaction() as db:
                    state = service.view(db, user, run["project_id"])
                service.select(user, run["project_id"], CoverSelection(expected_version=state["version"], slot=slot, job_id=item["job_id"]), workflow_control=guard)
        self._bind_channel_cover(user, self.manager._read(user, run["id"]))
        return True

    def _bind_channel_cover(self, user, run):
        """Record the shared cover service's own explicit selection as this step."""
        from .production import _read, _workspace, _stale
        batch_id = (run.get("_commands", {}).get("channel-covers") or {}).get("id")
        if not batch_id:
            return
        with self.manager.lock, self.store.transaction() as db:
            current = self.manager._read(user, run["id"], db)
            if current["status"] != "running" or current.get("control_version", 1) != run.get("control_version", 1):
                return
            batch = _read(db, "production_cover_batches", batch_id, user, self.error)
            selected = _workspace(db, user, run["project_id"])["selected"].get("cover")
            if selected not in {item.get("job_id") for item in batch["items"]}:
                raise self.error(409, "source_not_current", "当前封面选择已变化，请核对后继续")
            part = next(part for part in current["steps"] if part["kind"] == "cover")
            if part.get("job_id") == selected:
                return
            job = _read(db, "production_jobs", selected, user, self.error)
            if job["status"] != "succeeded" or _stale(db, user, job, self.error):
                raise self.error(409, "source_not_current", "当前渠道封面与成片不一致，请核对后继续")
            self.manager._reset_step(current, part)
            part.update(job_id=job["id"], request_id=job["request_id"], status="succeeded", error=None, _output=deepcopy(job["output"]))
            self.manager._save(db, user, current)

    def _confirm_publish(self, user, run, batch, config):
        with self.manager.lock:
            latest = self.manager._read(user, run["id"])
            if latest.get("control_mode") == "manual" or latest.get("control_version", 1) != run.get("control_version", 1) or latest["status"] != "running":
                return False
            self._authorization(config)
            context = self.manager._context(user, latest)
            selected_edit = context["workspace"]["selected"].get("edit")
            if selected_edit != batch["media_job_id"]:
                raise self.error(409, "publication_source_changed", "当前选用成片与原发布资料不同，请重新确认本次作品")
            projection = self.app.state.production_actions.publish_input(user, run["project_id"])
            from .workflow_execution_publish import publication_targets
            from .publishing import _cover_bytes
            import hashlib
            expected = {(target.platform, target.account_id): target for target in publication_targets(config.publishing.accounts, projection)}
            same_time = (not batch.get("publish_at") and not config.publishing.scheduled_at) or (batch.get("publish_at") and config.publishing.scheduled_at and instant(batch["publish_at"]) == instant(config.publishing.scheduled_at))
            if set(expected) != {(target["platform"], target["account_id"]) for target in batch["targets"]} or not same_time:
                raise self.error(409, "publication_source_changed", "发布账号或时间与当前确认范围不同，请重新核对")
            with self.store.transaction() as db:
                for target in batch["targets"]:
                    chosen = expected[(target["platform"], target["account_id"])]
                    raw = db.execute("SELECT value FROM publishing_targets WHERE user_id=? AND id=? AND batch_id=?", (user, target["id"], batch["id"])).fetchone()
                    frozen = json.loads(raw[0])
                    cover_bytes, _ = _cover_bytes(chosen.cover_data_url)
                    if (target["title"] != chosen.title or target["body"] != chosen.body or target.get("option", {}) != chosen.option
                            or frozen.get("cover_sha256") != hashlib.sha256(cover_bytes).hexdigest()):
                        raise self.error(409, "publication_source_changed", "标题、正文或封面已修改，原发布计划仍保留，请重新确认当前内容")
            with self.store.transaction() as db:
                row = db.execute("SELECT value FROM publishing_batches WHERE user_id=? AND id=?", (user, batch["id"])).fetchone()
                publication = json.loads(row[0])
                publication["_workflow_control"] = {"run_id": run["id"], "project_id": run["project_id"], "control_version": run.get("control_version", 1)}
                db.execute("UPDATE publishing_batches SET value=? WHERE user_id=? AND id=?", (encoded(publication), user, batch["id"]))
            self.app.state.publishing.confirm(user, batch["id"], batch["version"], batch["snapshot_hash"],
                workflow_control={"run_id": run["id"], "project_id": run["project_id"], "control_version": run.get("control_version", 1)})
            return True

    async def start(self):
        self.initialize()
        self.stopping = False
        if self.task is None or self.task.done():
            if hasattr(self, "workspace"):
                self.workspace.scheduler.started_at = self.workspace.scheduler.clock()
                self.workspace.scheduler.last_tick = None
            self.task = asyncio.create_task(self._loop(), name="superip-workflow-automation")

    async def _loop(self):
        while not self.stopping:
            await self.tick(wait=False)
            await asyncio.sleep(2)

    async def shutdown(self):
        self.stopping = True
        if self.task:
            await self.task
        await asyncio.gather(*list(self._inflight.values()), return_exceptions=True)
        if self._batch_recovery:
            await self._batch_recovery


def create_workflow_automation_router(app, authenticated, error):
    from fastapi import APIRouter, Depends, Request
    from .workflow_execution_config import WorkflowAutomationResume
    router = APIRouter(prefix="/api/production/runs/automation")
    service = WorkflowAutomationService(app, error)
    app.state.workflow_automation = service

    def user(auth):
        return str(auth["user"]["id"])

    def foreground(request):
        if request.headers.get("x-superip-agent"):
            raise error(403, "agent_scope_denied", "请由用户在工作台确认本次制作范围")

    from .workflow_workspace import workspace_router
    router.include_router(workspace_router(service, authenticated, foreground))

    @router.post("/drafts")
    def create_draft(body: DraftCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"draft": reserve(service, user(auth), body.request_id)}

    @router.post("/preflight")
    def preflight(body: WorkflowAutomationCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return service.preflight(user(auth), body)

    @router.post("/estimate")
    def estimate(body: WorkflowAutomationCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return service.estimates.estimate(user(auth), body)

    @router.post("/source")
    def prepare_source(body: SourcePreparationInput, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return {"download": service.estimates.prepare_source(user(auth), body.request_id, body.source_input)}

    @router.get("/estimates/{identifier}")
    def estimate_get(identifier: str, auth=Depends(authenticated)):
        return service.estimates.get(user(auth), identifier)

    @router.post("/estimates/{identifier}/cancel")
    def estimate_cancel(identifier: str, request: Request, auth=Depends(authenticated)):
        foreground(request)
        return service.estimates.cancel(user(auth), identifier)

    @router.post("")
    def create(body: WorkflowAutomationCreate, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        run = service.create(uid, body)
        return {"run": run, "execution": service.manager.execution(uid, run["id"])}

    @router.get("/{identifier}/resume-plan")
    def resume_plan(identifier: str, auth=Depends(authenticated)):
        return {"plan": service.resume_plan(user(auth), identifier)}

    @router.post("/{identifier}/resume")
    def resume(identifier: str, body: WorkflowAutomationResume, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        run = service.resume(uid, identifier, body)
        return {"run": run, "execution": service.manager.execution(uid, identifier)}

    @router.post("/{identifier}/approve")
    def approve(identifier: str, body: RunApproval, request: Request, auth=Depends(authenticated)):
        foreground(request)
        uid = user(auth)
        current = service.manager._read(uid, identifier)
        if current.get("schema_version") != 2:
            raise error(409, "unsupported_workflow", "请在原制作页面确认费用")
        run = service.manager.approve(uid, identifier, body, before_approval=lambda db, run, points: service._reserve_budget(db, uid, run, points, confirmed=True))
        return {"run": run, "execution": service.manager.execution(uid, identifier)}

    return router
