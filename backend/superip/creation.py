"""Native content objects and immutable revisions; source CSVs remain read-only."""
import json
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import Field, StringConstraints, field_validator

from .business_number_store import assign_number
from .creator import RequestId, build_context, current_plan, profile_version, timestamp
from .discovery import validate_url
from .ip_profile import StrictInput, encoded

Nonblank = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")]


class CreationInput(StrictInput):
    expected_plan_version: int | None = Field(default=None, ge=1)
    request_id: RequestId
    format: Literal["article", "script"]
    topic: str = ""
    brief: str = ""
    material_text: str = ""
    workspace_id: Nonblank | None = None
    report_ids: list[Nonblank] = Field(default_factory=list, max_length=5)


class StrictVersionInput(StrictInput):
    expected_version: int = Field(ge=1)


class Topic(StrictInput):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    title: Nonblank
    angle: Nonblank
    reason: Nonblank
    materials_needed: str = ""
    source_refs: list[Nonblank] = Field(default_factory=list)


class TopicsInput(StrictVersionInput):
    request_id: RequestId
    topics: list[Topic] = Field(min_length=1, max_length=5)

    @field_validator("topics")
    @classmethod
    def distinct_topics(cls, values):
        if len({item.id for item in values}) != len(values):
            raise ValueError("Topic IDs must be unique")
        return values


class MaterialInput(StrictVersionInput):
    request_id: RequestId
    title: Nonblank
    text: Nonblank
    url: str = ""

    @field_validator("url")
    @classmethod
    def http_url(cls, value):
        return validate_url(value) if value else value


class EditDraftInput(StrictVersionInput):
    title: Nonblank
    body: Nonblank
    notes: str = ""
    source_refs: list[Nonblank] = Field(default_factory=list)


class DraftInput(EditDraftInput):
    request_id: RequestId


class SelectTopicInput(StrictVersionInput):
    topic_id: Nonblank


class ApproveInput(StrictVersionInput):
    pass


def context_changes(db, user, snapshot):
    """Explain why frozen creation context differs without rewriting its history."""
    if snapshot.get("profile_independent"):
        return []
    changes = []
    expected_profile = snapshot["versions"]["profile"]
    current_profile = profile_version(db, user)
    if current_profile != expected_profile:
        changes.append({
            "kind": "profile",
            "message": (
                f"IP 定位已从版本 {expected_profile} 更新到版本 {current_profile}。"
                "此任务仍保留创建时的定位资料；重新策划选题时请使用最新定位。"
            ),
        })
    if snapshot["plan"] is not None:
        expected_plan = snapshot["versions"]["plan"]
        plan = current_plan(db, user)
        if plan is None:
            changes.append({
                "kind": "plan",
                "message": "此任务引用的运营计划已不可用。旧任务仍保留原计划内容，可继续处理已有明确主题。",
            })
        elif plan["is_stale"] or plan["version"] != expected_plan:
            message = (
                f"运营计划已从版本 {expected_plan} 更新到版本 {plan['version']}。"
                "旧任务仍保留原计划内容，推荐选题步骤已暂停；按最新计划新建任务即可，无需重新分析对标。"
            ) if plan["version"] != expected_plan else (
                f"IP 定位变化后，版本 {expected_plan} 的运营计划也需要复核。"
                "旧任务仍保留原计划内容，推荐选题步骤已暂停；先按最新定位复核计划。"
            )
            changes.append({
                "kind": "plan",
                "message": message,
            })
    for report in snapshot["reports"]:
        changed = False
        for ref in report["source_versions"]:
            source = db.execute(
                "SELECT version FROM benchmark_sources WHERE id=? AND user_id=?",
                (ref["source_id"], user),
            ).fetchone()
            if source is None or source["version"] != ref["version"]:
                changed = True
                break
        if changed:
            changes.append({
                "kind": "report",
                "message": (
                    "一份对标报告引用的来源资料已更新或不可用。"
                    "此任务仍保留创建时的报告内容；重新策划选题前请基于最新来源生成报告。"
                ),
            })
    return changes


def create_user_script_creation(db, user, error, *, request_id, title, body, article=None):
    """Save supplied text and its first revision in the caller's transaction."""
    snapshot = build_context(db, user, error, "writing")
    now = timestamp()
    material = {
        "id": str(uuid.uuid4()), "title": title, "text": body, "url": "",
        "created_at": now, "source_type": "user_text",
    }
    if article is not None:
        material.update(url=article["url"], article_source=article)
    value = {
        "id": str(uuid.uuid4()), "version": 2, "format": "script", "status": "draft",
        "brief": "网页文章讲解稿" if article else "用户直接输入的口播稿", "context_snapshot": snapshot,
        "materials": [material], "topics": [],
        "selected_topic": {"id": "user-topic", "title": title, "angle": "", "reason": "网页原文" if article else "用户直接输入"},
        "approved_revision": None, "origin": "manual_script",
        "created_at": now, "updated_at": now,
    }
    revision = {
        "number": 1, "title": title, "body": body, "notes": "",
        "source_refs": ["material:" + material["id"]], "actor": "user", "created_at": now,
        "context_snapshot": snapshot, "materials_snapshot": [material],
    }
    payload = encoded({"origin": "manual_script", "title": title, "body": body})
    assign_number(db, "creations", user, value)
    db.execute("INSERT INTO creations VALUES(?,?,?,?,?)",
               (value["id"], user, request_id, payload, encoded(value)))
    db.execute("INSERT INTO creation_revisions VALUES(?,?,?)", (value["id"], 1, encoded(revision)))
    return value


def create_video_copy_creation(db, user, error, *, request_id, source, source_text, inputs, generated_origin=None, context_snapshot=None):
    """Freeze a video/saved-script source and its context in a normal Creation.

    The caller owns an IMMEDIATE transaction so project linkage and the new
    creation cannot diverge. Source material remains immutable across revisions.
    """
    snapshot = context_snapshot if context_snapshot is not None else build_context(db, user, error, "writing")
    now = timestamp()
    material_id = str(uuid.uuid4())
    material = ({
        "id": material_id, "title": generated_origin["title"], "text": generated_origin["body"],
        "url": "", "created_at": now, "source_type": "learning_candidate",
        "learning_run_id": generated_origin["run_id"], "candidate_id": generated_origin["candidate_id"],
        "origin_snapshot": generated_origin,
    } if generated_origin else {
        "id": material_id, "title": "对标视频选定原文", "text": source_text["text"],
        "url": source.get("source_url", ""), "created_at": now,
        "source_type": source_text["kind"], "video_source_id": source["id"],
        "source_text_id": source_text["id"], "source_text_version": source_text["version"],
        "platform": source.get("platform", ""),
    } if source else {
        "id": material_id, "title": source_text.get("title") or "当前口播稿", "text": source_text["text"],
        "url": "", "created_at": now, "source_type": "user_text",
    })
    topic = inputs["product"].strip() or "原文主题"
    brief = (f"参考视频结构，写本人的{topic}口播稿。独特卖点：{inputs['selling_points']}。"
             f"受众补充：{inputs['audience']}。表达偏好：{inputs['style']}。"
             + (f"目标时长：{inputs['target_seconds']} 秒。" if inputs['target_seconds'] is not None else "篇幅参考原文。"))
    value = {
        "id": str(uuid.uuid4()), "version": 1, "format": "script",
        "status": "awaiting_draft", "brief": brief, "context_snapshot": snapshot,
        "materials": [material], "topics": [],
        "selected_topic": {"id": "user-topic", "title": topic, "angle": "", "reason": "用户指定"},
        "approved_revision": None, "origin": "video_copy",
        "created_at": now, "updated_at": now,
    }
    payload = encoded({"origin": "video_copy", "source_id": source["id"] if source else None,
                       "text_id": source_text["id"], "text_version": source_text["version"],
                       **({"generated_origin": generated_origin} if generated_origin else {}),
                       "inputs": inputs, "profile_version": snapshot["versions"]["profile"]})
    assign_number(db, "creations", user, value)
    db.execute("INSERT INTO creations VALUES(?,?,?,?,?)",
               (value["id"], user, request_id, payload, encoded(value)))
    return value


def create_creation_router(app, authenticated, error):
    router = APIRouter(prefix="/api/creations")

    def get(db, user, creation_id):
        row = db.execute("SELECT value FROM creations WHERE id=? AND user_id=?", (creation_id, user)).fetchone()
        if row is None:
            raise error(404, "not_found", "创作任务不存在")
        return json.loads(row["value"])

    def public(db, user, value):
        rows = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 20", (value["id"],)).fetchall()
        revisions = [json.loads(row["value"]) for row in rows]
        changes = context_changes(db, user, value["context_snapshot"])
        return {**value, "current_draft": revisions[0] if revisions else None,
                "revisions": [{key: item[key] for key in ("number", "title", "actor", "created_at")} for item in revisions],
                "context_changes": changes, "is_context_stale": bool(changes)}

    def check_version(value, expected):
        if value["version"] != expected:
            raise error(409, "version_conflict", "创作任务已变化，请重新读取后保留需要的内容")

    def persist(db, user, value):
        value["version"] += 1
        value["updated_at"] = timestamp()
        db.execute("UPDATE creations SET value=? WHERE id=?", (encoded(value), value["id"]))
        return {"creation": public(db, user, value)}

    def operation(db, user, creation_id, kind, body):
        value = get(db, user, creation_id)
        payload = encoded({"operation": kind, **body.model_dump(exclude={"request_id"})})
        old = db.execute("SELECT payload FROM creation_operations WHERE creation_id=? AND request_id=?", (creation_id, body.request_id)).fetchone()
        if old:
            previous_payload = old["payload"]
            if kind == "topics":
                previous = json.loads(previous_payload)
                if previous.get("operation") == "topics":
                    # Before 0.5.2 Topic had no source_refs. Only that added
                    # empty default is equivalent for committed request replays.
                    for topic in previous.get("topics", []):
                        topic.setdefault("source_refs", [])
                    previous_payload = encoded(previous)
            if previous_payload != payload:
                raise error(409, "idempotency_conflict", "此请求编号已用于其他创作操作")
            return value, payload, True
        check_version(value, body.expected_version)
        return value, payload, False

    def record_operation(db, value, body, payload):
        db.execute("INSERT INTO creation_operations VALUES(?,?,?)", (value["id"], body.request_id, payload))

    def allowed_refs(value):
        allowed = {"material:" + item["id"] for item in value["materials"]}
        allowed.update("report:" + report["id"] for report in value["context_snapshot"]["reports"])
        if value["context_snapshot"]["profile"] is not None:
            allowed.add("profile")
        return allowed

    def require_topic_context(db, user, value):
        snapshot = value["context_snapshot"]
        if not snapshot["profile"] or not snapshot["reports"]:
            raise error(409, "benchmark_required", "请先确认 IP 定位并选择有效对标报告，再新建选题任务")
        if context_changes(db, user, snapshot):
            raise error(409, "context_stale", "创作依据已更新，请查看具体变化并按最新依据重新建立任务")

    def write_revision(db, value, body, actor):
        allowed = allowed_refs(value)
        if any(ref not in allowed for ref in body.source_refs):
            raise error(400, "invalid_request", "请选择已添加到本任务的档案、材料或报告")
        number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM creation_revisions WHERE creation_id=?", (value["id"],)).fetchone()[0]
        revision = {"number": number, "title": body.title, "body": body.body, "notes": body.notes,
                    "source_refs": body.source_refs, "actor": actor, "created_at": timestamp(),
                    "context_snapshot": value["context_snapshot"], "materials_snapshot": value["materials"]}
        if actor == "agent":
            from .text_script import TEXT_POLICY, fields
            revision = fields(revision, strings=("title", "body", "notes"))
            revision["text_policy"] = TEXT_POLICY
        db.execute("INSERT INTO creation_revisions VALUES(?,?,?)", (value["id"], number, encoded(revision)))
        value["status"] = "draft"

    @router.post("")
    def create(body: CreationInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        payload = encoded(body.model_dump(exclude={"request_id"} | ({"expected_plan_version"} if body.expected_plan_version is None else set())))
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT value,payload FROM creations WHERE user_id=? AND request_id=?", (user, body.request_id)).fetchone()
            if old:
                if old["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他创作任务")
                return {"creation": public(db, user, json.loads(old["value"]))}
            snapshot = build_context(db, user, error, "writing", body.workspace_id, body.report_ids)
            if body.expected_plan_version is not None and (snapshot["plan"] is None or snapshot["versions"].get("plan") != body.expected_plan_version):
                raise error(409, "plan_changed", "运营计划已有变化，请返回计划页核对后再开始创作")
            if not body.topic.strip() and snapshot["profile"] is None:
                raise error(409, "profile_required", "请先确认 IP 档案，或直接填写你想写的主题")
            if any(warning.startswith("report_stale:") for warning in snapshot["warnings"]):
                raise error(409, "benchmark_stale", "所选对标报告已过期，请按最新定位和资料重新分析后选择")
            if not body.topic.strip() and not snapshot["reports"]:
                raise error(409, "benchmark_required", "请先完成对标分析并选择有效报告，再生成选题")
            now = timestamp()
            selected = {"id": "user-topic", "title": body.topic, "angle": "", "reason": "用户指定", "materials_needed": ""} if body.topic.strip() else None
            materials = [{"id": str(uuid.uuid4()), "title": "用户提供的素材", "text": body.material_text, "url": "", "created_at": now}] if body.material_text.strip() else []
            value = {"id": str(uuid.uuid4()), "version": 1, "format": body.format,
                     "status": "awaiting_draft" if selected else "awaiting_topics", "brief": body.brief,
                     "context_snapshot": snapshot, "materials": materials, "topics": [], "selected_topic": selected,
                     "approved_revision": None, "created_at": now, "updated_at": now}
            assign_number(db, "creations", user, value)
            db.execute("INSERT INTO creations VALUES(?,?,?,?,?)", (value["id"], user, body.request_id, payload, encoded(value)))
            return {"creation": public(db, user, value)}

    @router.get("")
    def listing(auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            rows = db.execute("SELECT value FROM creations WHERE user_id=? ORDER BY json_extract(value,'$.updated_at') DESC,rowid DESC LIMIT 50", (user,)).fetchall()
            items = []
            for row in rows:
                value = json.loads(row["value"])
                value["is_context_stale"] = bool(context_changes(db, user, value["context_snapshot"]))
                draft = db.execute("SELECT number,json_extract(value,'$.title') AS title FROM creation_revisions WHERE creation_id=? ORDER BY number DESC LIMIT 1", (value["id"],)).fetchone()
                selected = value["selected_topic"]
                title = draft["title"] if draft else selected["title"] if selected else value["brief"].strip() or "未命名创作"
                items.append({key: value[key] for key in ("id", "format", "status", "version", "updated_at", "is_context_stale")}
                             | {"title": title, "current_revision": draft["number"] if draft else None})
            return {"items": items}

    @router.get("/{creation_id}")
    def retrieve(creation_id: str, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            return {"creation": public(db, user, get(db, user, creation_id))}

    @router.get("/{creation_id}/revisions/{number}")
    def revision(creation_id: str, number: int, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            get(db, user, creation_id)
            row = db.execute("SELECT value FROM creation_revisions WHERE creation_id=? AND number=?", (creation_id, number)).fetchone()
            if row is None:
                raise error(404, "not_found", "稿件版本不存在")
            return {"revision": json.loads(row["value"])}

    @router.post("/{creation_id}/topics")
    def topics(creation_id: str, body: TopicsInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value, payload, replay = operation(db, user, creation_id, "topics", body)
            if replay:
                return {"creation": public(db, user, value)}
            if value["status"] != "awaiting_topics":
                raise error(409, "state_conflict", "此任务已生成或选定主题，请新建任务更换方向")
            require_topic_context(db, user, value)
            allowed = allowed_refs(value)
            report_refs = {"report:" + report["id"] for report in value["context_snapshot"]["reports"]}
            for topic in body.topics:
                if not report_refs.intersection(topic.source_refs) or any(ref not in allowed for ref in topic.source_refs):
                    raise error(400, "invalid_request", "每个选题必须引用本任务的对标报告，其他引用只能来自本任务档案或素材")
            from .text_script import fields
            value["topics"] = [fields(topic.model_dump(), strings=("title", "angle", "reason", "materials_needed")) for topic in body.topics]
            value["status"] = "awaiting_selection"
            record_operation(db, value, body, payload)
            return persist(db, user, value)

    @router.post("/{creation_id}/materials")
    def material(creation_id: str, body: MaterialInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value, payload, replay = operation(db, user, creation_id, "materials", body)
            if replay:
                return {"creation": public(db, user, value)}
            value["materials"].append({"id": str(uuid.uuid4()), "title": body.title, "text": body.text, "url": body.url, "created_at": timestamp()})
            record_operation(db, value, body, payload)
            return persist(db, user, value)

    @router.post("/{creation_id}/drafts")
    def draft(creation_id: str, body: DraftInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value, payload, replay = operation(db, user, creation_id, "drafts", body)
            if replay:
                return {"creation": public(db, user, value)}
            if value["selected_topic"] is None:
                raise error(409, "state_conflict", "请先在工作台选定主题")
            write_revision(db, value, body, "agent")
            record_operation(db, value, body, payload)
            return persist(db, user, value)

    @router.post("/{creation_id}/select-topic")
    def select(creation_id: str, body: SelectTopicInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = get(db, user, creation_id)
            check_version(value, body.expected_version)
            if value["status"] != "awaiting_selection":
                raise error(409, "state_conflict", "此任务当前不能更换选题")
            require_topic_context(db, user, value)
            selected = next((topic for topic in value["topics"] if topic["id"] == body.topic_id), None)
            if selected is None:
                raise error(400, "invalid_request", "请选择此任务提供的选题")
            value["selected_topic"] = selected
            value["status"] = "awaiting_draft"
            return persist(db, user, value)

    @router.put("/{creation_id}/draft")
    def edit(creation_id: str, body: EditDraftInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = get(db, user, creation_id)
            check_version(value, body.expected_version)
            if not db.execute("SELECT 1 FROM creation_revisions WHERE creation_id=?", (creation_id,)).fetchone():
                raise error(409, "state_conflict", "请先生成一份稿件再修改")
            write_revision(db, value, body, "user")
            return persist(db, user, value)

    @router.post("/{creation_id}/approve")
    def approve(creation_id: str, body: ApproveInput, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = get(db, user, creation_id)
            check_version(value, body.expected_version)
            number = db.execute("SELECT MAX(number) FROM creation_revisions WHERE creation_id=?", (creation_id,)).fetchone()[0]
            if number is None:
                raise error(409, "state_conflict", "还没有可确认的稿件")
            value["approved_revision"] = number
            value["status"] = "approved"
            return persist(db, user, value)

    app.state.creation_create = lambda user, payload: create(CreationInput.model_validate(payload), {"user": {"id": user}})
    app.state.creation_topics_submit = lambda user, identifier, payload: topics(identifier, TopicsInput.model_validate(payload), {'user':{'id':user}})
    return router
