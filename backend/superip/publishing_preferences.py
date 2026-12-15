"""Account-scoped conveniences; never store content declarations or submit work."""
import json

from fastapi import Depends
from pydantic import Field, field_validator

from .ip_profile import StrictInput

COMMON_FIELDS = frozenset({"category", "human_type2", "copyright"})
REMEMBER = {"bilibili": COMMON_FIELDS, "kuaishou": frozenset({"visibility"}), "douyin": frozenset(), "xhs": frozenset(), "wxSph": frozenset()}


class PreferenceInput(StrictInput):
    option: dict[str, str | int] = Field(default_factory=dict, max_length=3)
    fixed_tags: list[str] | None = Field(default=None, max_length=10)

    @field_validator("fixed_tags")
    @classmethod
    def valid_tags(cls, value):
        if value is not None and any(not tag.strip() or len(tag) > 100 or any(char in tag for char in "#＃\r\n\t") for tag in value):
            raise ValueError("固定话题请填写独立文字，不要带话题标记")
        return list(dict.fromkeys(tag.strip() for tag in value)) if value is not None else None


def preferences(service, user_id, account_id, body=None, *, forget=False):
    from .publishing import PublishingError, encoded, now
    service._auth(user_id)
    account = service.browser_accounts._row(user_id, account_id)
    platform = account["platform"]
    if platform not in REMEMBER:
        raise PublishingError("unsupported_preferences", "此账号暂不支持常用发布设置", 400)
    if body is not None and ((not body.option and body.fixed_tags is None) or set(body.option) - REMEMBER[platform]):
        raise PublishingError("invalid_preferences", "仅可记忆投稿分区、内容分类和视频类型" if platform == "bilibili" else "仅可记忆此账号的常用设置和固定话题，创作声明须逐次核对", 400)
    # Ownership must be checked before even reading an account's preferences.
    with service.store.transaction() as db:
        db.execute("CREATE TABLE IF NOT EXISTS publishing_account_preferences ("
                   "user_id TEXT NOT NULL,account_id TEXT NOT NULL,value TEXT NOT NULL,"
                   "updated_at TEXT NOT NULL,PRIMARY KEY(user_id,account_id))")
        if forget:
            db.execute("DELETE FROM publishing_account_preferences WHERE user_id=? AND account_id=?", (user_id, account_id))
            return {"option": {}, "invalid_fields": [], "saved": False}
        row = db.execute("SELECT value FROM publishing_account_preferences WHERE user_id=? AND account_id=?", (user_id, account_id)).fetchone()
    stored = json.loads(row["value"]) if row else {}
    previous = stored.get("option", {}) if isinstance(stored.get("option"), dict) else stored
    fixed = stored.get("fixed_tags", []) if isinstance(stored.get("option"), dict) else []
    value = body.option if body is not None else previous
    if body is not None and body.fixed_tags is not None: fixed = body.fixed_tags
    if platform != "bilibili" and any(any(char.isspace() for char in tag) for tag in fixed):
        raise PublishingError("invalid_preferences", "此渠道固定话题内不能含空格", 400)
    fields = (service.options(user_id, platform, account_id, "official_page") if platform == "kuaishou" else service.options(user_id, platform, account_id))["fields"] if value else []
    valid, invalid = {}, []
    for name, selected in value.items():
        field = next((field for field in fields if field["name"] == name and name in REMEMBER[platform]), None)
        if (field is None or field.get("value_type") not in {"tree", "list"} or not field.get("choices")
                or service._option_checks("B站", {name: selected}, [{**field, "required": False}])):
            invalid.append(name)
        else:
            valid[name] = selected
    if body is not None:
        if invalid:
            raise PublishingError("invalid_preferences", "常用设置中有已失效的选项，请重新选择后保存", 400)
        service._auth(user_id)
        service.browser_accounts._row(user_id, account_id)
        with service.store.transaction() as db:
            db.execute("INSERT INTO publishing_account_preferences(user_id,account_id,value,updated_at) VALUES(?,?,?,?) "
                       "ON CONFLICT(user_id,account_id) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                       (user_id, account_id, encoded({"option":valid,"fixed_tags":fixed}), now()))
    return {"option": valid, "invalid_fields": invalid, "saved": body is not None or row is not None, **({"fixed_tags":fixed} if fixed else {})}


def register_preferences(router, app, authenticated, invoke):
    def call(user_id, account_id, body=None, *, forget=False):
        return preferences(app.state.publishing, user_id, account_id, body, forget=forget)

    @router.get("/preferences/{account_id}")
    def read(account_id: str, auth=Depends(authenticated)):
        return invoke(call, auth, account_id)

    @router.put("/preferences/{account_id}")
    def save(account_id: str, body: PreferenceInput, auth=Depends(authenticated)):
        return invoke(call, auth, account_id, body)

    @router.delete("/preferences/{account_id}")
    def forget(account_id: str, auth=Depends(authenticated)):
        return invoke(lambda user_id: call(user_id, account_id, forget=True), auth)
