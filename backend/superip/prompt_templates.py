"""Account-owned, versioned writing prompts; snapshots travel with each run."""
from .ai_policies import render_policy, model_for, policy_version
import json
import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator

from .creator import RequestId, timestamp
from .ip_profile import StrictInput, encoded


BUILTINS = (
    {"id": "builtin-general", "name": "通用口播脚本文案创作", "category": "writing",
     "description": "保留事实，转为自然、完整、便于口播的表达。",
     "content": "依据本次原文、用户业务事实和受众重写完整口播稿。开头明确问题，正文说明具体做法，结尾自然收束。保留事实边界，不编造个人经历、客户案例、效果数据或优惠。不写制作指令，不复述任务提示；遵守本次字数范围。"},
    {"id": "builtin-explainer", "name": "清晰方法口播", "category": "writing",
     "description": "围绕问题、原因和操作步骤组织文案。",
     "content": "把材料改写为清晰的方法讲解。先提出一个实际问题，再解释原因，给出少量具体步骤。用自然短句和容易理解的词语，不虚构经历、数值和承诺；输出可直接口播的完整正文，遵守字数范围。"},
    {"id": "builtin-title", "name": "内容标题生成", "category": "title",
     "description": "根据现有内容生成准确、清楚的标题。",
     "content": "依据给定正文写简洁、准确的标题。突出正文实际解决的问题，不加入正文不存在的数据、效果承诺或个人经历。"},
)


def builtin_templates():
    return [{**item, "content": render_policy("builtin." + item["id"], item["content"]), "version": 1 + policy_version("builtin." + item["id"]), "model": model_for("builtin." + item["id"], ""), "builtin": True, "archived": False,
             "created_at": None, "updated_at": None} for item in BUILTINS]


class PromptFields(StrictInput):
    category: Literal["writing", "title"] = "writing"
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    content: str = Field(min_length=1, max_length=20000)
    model: str = Field(default="", max_length=128)

    @model_validator(mode="after")
    def nonblank(self):
        self.name, self.content = self.name.strip(), self.content.strip()
        self.model, self.description = self.model.strip(), self.description.strip()
        if not self.name or not self.content:
            raise ValueError("提示词名称和内容不能为空")
        return self


class PromptCreate(PromptFields):
    request_id: RequestId


class PromptUpdate(PromptFields):
    expected_version: int = Field(ge=1)


class PromptVersion(StrictInput):
    expected_version: int = Field(ge=1)


def resolve_template(db, user, identifier, expected_version, error, category="writing"):
    template = next((item for item in builtin_templates() if item["id"] == identifier), None)
    if template is None:
        row = db.execute("SELECT value FROM prompt_templates WHERE id=? AND user_id=?", (identifier, user)).fetchone()
        if row is None:
            raise error(404, "template_not_found", "提示词模板不存在")
        template = json.loads(row["value"])
    if template["archived"]:
        raise error(409, "template_archived", "该提示词已归档，请选择其他模板")
    if template["category"] != category:
        raise error(400, "template_category", "改写只能使用文案写作提示词")
    if expected_version is not None and template["version"] != expected_version:
        raise error(409, "template_version_conflict", "提示词模板已变化，请重新读取后选择")
    return dict(template)


def create_prompt_template_router(app, authenticated, error):
    router = APIRouter(prefix="/api/prompt-templates")

    @router.get("")
    def listing(category: Literal["writing", "title"] | None = None, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            values = builtin_templates() + [json.loads(row["value"]) for row in
                db.execute("SELECT value FROM prompt_templates WHERE user_id=? ORDER BY rowid DESC", (user,)).fetchall()]
        return {"items": [value for value in values if not value["archived"] and (category is None or value["category"] == category)]}

    @router.post("")
    def create(body: PromptCreate, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        fields = body.model_dump(exclude={"request_id"})
        payload = encoded(fields)
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT payload,value FROM prompt_template_operations WHERE user_id=? AND request_id=?",
                                  (user, body.request_id)).fetchone()
            if previous:
                if previous["payload"] != payload:
                    raise error(409, "idempotency_conflict", "此请求编号已用于其他提示词")
                return {"template": json.loads(previous["value"])}
            now = timestamp()
            value = {**fields, "id": str(uuid.uuid4()), "version": 1, "builtin": False,
                     "archived": False, "created_at": now, "updated_at": now}
            db.execute("INSERT INTO prompt_templates VALUES(?,?,?)", (value["id"], user, encoded(value)))
            db.execute("INSERT INTO prompt_template_versions VALUES(?,?,?,?)", (value["id"], user, 1, encoded(value)))
            db.execute("INSERT INTO prompt_template_operations VALUES(?,?,?,?)", (user, body.request_id, payload, encoded(value)))
            return {"template": value}

    def owned(db, user, identifier, version):
        if identifier.startswith("builtin-"):
            raise error(409, "builtin_readonly", "内置模板不可修改，请另存为自定义模板")
        row = db.execute("SELECT value FROM prompt_templates WHERE id=? AND user_id=?", (identifier, user)).fetchone()
        if row is None:
            raise error(404, "template_not_found", "提示词模板不存在")
        value = json.loads(row["value"])
        if value["version"] != version:
            raise error(409, "version_conflict", "提示词已被修改，请保留当前编辑并重新读取")
        if value["archived"]:
            raise error(409, "template_archived", "提示词已归档")
        return value

    def persist(db, user, value):
        value["version"] += 1
        value["updated_at"] = timestamp()
        db.execute("UPDATE prompt_templates SET value=? WHERE id=? AND user_id=?", (encoded(value), value["id"], user))
        db.execute("INSERT INTO prompt_template_versions VALUES(?,?,?,?)", (value["id"], user, value["version"], encoded(value)))
        return {"template": value}

    @router.put("/{identifier}")
    def update(identifier: str, body: PromptUpdate, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = owned(db, user, identifier, body.expected_version)
            value.update(body.model_dump(exclude={"expected_version"}))
            return persist(db, user, value)

    @router.post("/{identifier}/archive")
    def archive(identifier: str, body: PromptVersion, auth=Depends(authenticated)):
        user = str(auth["user"]["id"])
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            value = owned(db, user, identifier, body.expected_version)
            value["archived"] = True
            return persist(db, user, value)

    return router
