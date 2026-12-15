"""Safe, bounded public validation errors for the automation route whitelist.

Never project Pydantic input, messages, context or caller-defined field names.
The application owns HTTP status and diagnostic logging.
"""

_PREFIX = "/api/production/runs/automation"
_OPERATIONS = {
    _PREFIX: "workflow_create",
    _PREFIX + "/preflight": "workflow_preflight",
    _PREFIX + "/estimate": "workflow_estimate",
    _PREFIX + "/source": "workflow_source",
    _PREFIX + "/{identifier}/resume": "workflow_resume",
    _PREFIX + "/{identifier}/approve": "workflow_approve",
}

# Error types below are emitted only by our schema validators. Mapping their
# exact location also prevents a known code at an unrelated field being guessed.
_BUSINESS = {
    "workflow_source_incomplete": ("source", "source", "source_incomplete", "请提供所选来源的完整内容"),
    "workflow_length_required": ("direction", "direction", "length_required", "请填写本次字数或时长"),
    "workflow_editing_duplicate": ("editing", "editing.effect_ids", "duplicate_edit_effects", "剪辑效果重复，请重新选择"),
    "workflow_editing_primary": ("editing", "editing.primary_effect_id", "primary_edit_required", "请选择本次使用的主要剪辑效果"),
    "workflow_accounts_required": ("publishing", "publishing.accounts", "publishing_accounts_required", "请选择本次发布的账号"),
    "workflow_accounts_duplicate": ("publishing", "publishing.accounts", "publishing_accounts_duplicate", "发布账号重复，请重新选择"),
    "workflow_publish_time_required": ("publishing", "publishing.scheduled_at", "publication_time_required", "请选择发布时间"),
    "workflow_publish_time_invalid": ("publishing", "publishing.scheduled_at", "publication_time_invalid", "发布时间格式不正确，请重新选择"),
    "workflow_publish_offset_required": ("publishing", "publishing.scheduled_at", "publication_time_offset_required", "发布时间需包含时区，请重新选择发布时间"),
    "workflow_publish_zone_required": ("publishing", "publishing.timezone", "publication_timezone_required", "请选择发布时间的时区"),
    "workflow_publish_zone_invalid": ("publishing", "publishing.timezone", "publication_timezone_invalid", "发布时间的时区无效，请重新选择"),
    "workflow_publish_time_not_allowed": ("publishing", "publishing.scheduled_at", "publication_time_not_allowed", "只有定时发布可以指定时间"),
    "workflow_budget_invalid": ("authorization", "authorization.submission_budget_points", "authorization_budget_invalid", "预计积分范围不正确，请重新预估后确认"),
    "workflow_expiry_invalid": ("authorization", "authorization.expires_at", "authorization_expiry_invalid", "本次制作授权时间不正确，请重新确认"),
    "workflow_expiry_offset_required": ("authorization", "authorization.expires_at", "authorization_expiry_invalid", "本次制作授权时间不正确，请重新确认"),
    "workflow_fee_points_invalid": ("fee_confirmation", "fee_confirmation.accepted_points", "fee_points_invalid", "请重新确认本次预计积分"),
}

_FIELDS = {
    "source": "来源内容", "source.kind": "来源类型", "source.url": "视频链接或分享内容",
    "source.creation_id": "所选稿件", "source.expected_version": "稿件版本", "source.title": "稿件标题", "source.body": "口播原文",
    "source_input": "视频链接或分享内容（最多10000字）", "direction": "稿件长度设置",
    "direction.length_mode": "稿件长度方式", "direction.target_words": "目标字数", "direction.target_seconds": "目标时长",
    "direction.instructions": "改写要求", "direction.ip_profile_id": "内容定位",
    "preset": "制作配置", "preset.id": "制作配置", "preset.version": "制作配置版本",
    "execution": "制作方式", "editing": "剪辑设置", "editing.effect_ids": "剪辑效果",
    "editing.primary_effect_id": "主要剪辑效果", "editing.instruction": "剪辑要求",
    "publishing": "发布设置", "publishing.mode": "发布方式", "publishing.accounts": "发布账号",
    "publishing.accounts.platform": "发布平台", "publishing.accounts.account_id": "发布账号",
    "publishing.scheduled_at": "发布时间", "publishing.timezone": "发布时间的时区",
    "publishing.review_before_publish": "发布前确认设置", "authorization": "本次制作授权",
    "authorization.adopt_generated": "结果选用设置", "authorization.submission_budget_points": "预计积分范围",
    "authorization.expires_at": "本次制作授权时间", "authorization.allowed_model_codes": "声音模型范围",
    "authorization.allowed_operations": "生成方式范围", "authorization.default_model_policy": "生成方式设置",
    "authorization.first_attempts": "本次生成范围", "authorization.publish_scope": "本次发布授权",
    "fee_confirmation": "预计积分确认", "fee_confirmation.kind": "重新生成的步骤",
    "fee_confirmation.attempt": "生成次数", "fee_confirmation.quote_id": "预计积分确认",
    "fee_confirmation.accepted_points": "预计积分", "quote_id": "预计积分确认", "accepted_points": "预计积分",
    "expected_version": "任务版本", "expected_workspace_version": "选用结果版本", "expected_creation_version": "稿件版本",
    "recover_original": "原任务查询设置", "request_id": "请求编号", "schema_version": "制作配置版本", "estimate_id": "本次预计积分",
}


def workflow_validation_operation(route_template, method):
    """Accept matched route templates, never arbitrary URLs or run identifiers."""
    return _OPERATIONS.get(route_template) if method == "POST" else None


def _field(location):
    parts = list(location)
    if parts and parts[0] == "body":
        parts.pop(0)
    # Input-specific keys and indices never enter a response. Known list fields
    # still focus the shared selector without leaking arbitrary dictionary keys.
    names = [part for part in parts if isinstance(part, str)]
    while names:
        candidate = ".".join(names)
        if candidate in _FIELDS:
            return candidate
        names.pop()
    return "configuration"


def project_workflow_validation_error(route_template, method, exception):
    """Return the safe response envelope or None to preserve generic handling."""
    if workflow_validation_operation(route_template, method) is None:
        return None
    issues, seen = [], set()
    for error in exception.errors()[:40]:
        field = _field(error.get("loc", ()))
        business = _BUSINESS.get(error.get("type"))
        if business and field == business[0]:
            _, field, code, message = business
        else:
            code = "invalid_field" if field != "configuration" else "invalid_request"
            label = _FIELDS.get(field)
            message = f"{label}格式不正确，请检查后重试" if label else "制作设置格式不正确，请检查后重试"
            if error.get("type") == "missing" and label:
                code, message = "required_field", f"请补充{label}"
            elif field == "editing.effect_ids" and error.get("type") == "too_short":
                code, message = "edit_effect_required", "请至少选择一种剪辑效果"
        key = field, code
        if key not in seen:
            issues.append({"field": field, "code": code, "message": message})
            seen.add(key)
        if len(issues) == 20:
            break
    if not issues:
        issues = [{"field": "configuration", "code": "invalid_request", "message": "制作设置格式不正确，请检查后重试"}]
    return {"error": {"code": issues[0]["code"], "message": issues[0]["message"], "issues": issues}}
