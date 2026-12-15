"""Versioned per-run configuration, separate from reusable production presets."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError

from .creator import RequestId
from .ip_profile import StrictInput
from .rewrite_policy import RewriteMode
from .workflow_schedule import WorkflowStartSchedule


class PreparedManuscript(StrictInput):
    project_id: str = Field(min_length=1, max_length=128)
    project_version: int = Field(ge=1)
    creation_id: str = Field(min_length=1, max_length=128)
    creation_version: int = Field(ge=1)
    run_id: str = Field(min_length=1, max_length=128)


class ExtractedManuscript(StrictInput):
    source_id: str = Field(min_length=1, max_length=128)
    text_id: str = Field(min_length=1, max_length=128)
    text_version: int = Field(ge=1)
    rewrite_run_id: str | None = Field(default=None, min_length=1, max_length=128)


class WorkflowArticle(StrictInput):
    id: str = Field(min_length=1, max_length=128)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    required_images: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(default_factory=list, max_length=300)


class WorkflowSource(StrictInput):
    kind: Literal["url", "creation", "text"]
    url: str | None = Field(default=None, min_length=1, max_length=10000)
    creation_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=300)
    body: str | None = Field(default=None, min_length=1, max_length=30000)
    manuscript: PreparedManuscript | ExtractedManuscript | None = None
    article: WorkflowArticle | None = None

    @model_validator(mode="after")
    def source_fields(self):
        if self.article is not None and (self.kind != "text" or self.manuscript is not None):
            raise PydanticCustomError("workflow_source_incomplete", "文章必须对应本次讲解稿")
        if self.manuscript is not None and self.kind != "text":
            raise PydanticCustomError("workflow_source_incomplete", "改写稿只能作为本次口播正文使用")
        required = {"url": {"url"}, "creation": {"creation_id", "expected_version"}, "text": {"title", "body"}}[self.kind]
        actual = {name for name in ("url", "creation_id", "expected_version", "title", "body") if getattr(self, name) is not None}
        if required != actual or any(isinstance(getattr(self, name), str) and not getattr(self, name).strip() for name in actual):
            raise PydanticCustomError("workflow_source_incomplete", "请提供所选来源的完整内容")
        return self


class WorkflowDirection(StrictInput):
    length_mode: Literal["legacy", "source", "custom"] = "legacy"
    ip_profile_id: str | None = Field(default=None, min_length=1, max_length=128)
    instructions: str = Field(default="", max_length=5000)
    target_seconds: int | None = Field(default=60, ge=15, le=600)
    target_words: int | None = Field(default=None, gt=0)
    rewrite_mode: RewriteMode | None = None
    expected_profile_version: int | None = Field(default=None, ge=0)
    product: str = Field(default="", max_length=500)
    selling_points: str = Field(default="", max_length=5000)
    audience: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def custom_length(self):
        if self.length_mode == "custom":
            from .text_length import custom_target_words
            if self.target_words is None and self.target_seconds is None:
                raise PydanticCustomError("workflow_length_required", "请填写本次字数或时长")
            self.target_words = custom_target_words(self.target_words, self.target_seconds)
        return self


class WorkflowPreset(StrictInput):
    id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)


class WorkflowEditing(StrictInput):
    effect_ids: list[str] = Field(min_length=1, max_length=8)
    primary_effect_id: str = Field(min_length=1, max_length=128)
    instruction: str = Field(default="", max_length=6000)
    materials: list[dict] | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def primary(self):
        if self.materials is not None:
            from .material_library import MaterialRef
            self.materials = [MaterialRef.model_validate(item).model_dump() for item in self.materials]
        if len(self.effect_ids) != len(set(self.effect_ids)):
            raise PydanticCustomError("workflow_editing_duplicate", "请选择不重复的剪辑效果并指定用于发布的版本")
        if self.primary_effect_id not in self.effect_ids:
            raise PydanticCustomError("workflow_editing_primary", "请选择不重复的剪辑效果并指定用于发布的版本")
        return self


class WorkflowAccount(StrictInput):
    platform: str = Field(min_length=1, max_length=100)
    account_id: str = Field(min_length=1, max_length=200)


class WorkflowPublishing(StrictInput):
    mode: Literal["generate_only", "manual", "automatic", "scheduled"] = "generate_only"
    accounts: list[WorkflowAccount] = Field(default_factory=list, max_length=20)
    scheduled_at: str | None = None
    timezone: str | None = None
    review_before_publish: bool = False

    @model_validator(mode="after")
    def scope(self):
        keys = [(account.platform, account.account_id) for account in self.accounts]
        if len(keys) != len(set(keys)):
            raise PydanticCustomError("workflow_accounts_duplicate", "请选择本次发布的具体账号")
        if self.mode != "generate_only" and not keys:
            raise PydanticCustomError("workflow_accounts_required", "请选择本次发布的具体账号")
        if self.mode == "scheduled":
            if not self.scheduled_at:
                raise PydanticCustomError("workflow_publish_time_required", "请选择发布时间与时区")
            if not self.timezone:
                raise PydanticCustomError("workflow_publish_zone_required", "请选择发布时间与时区")
            try:
                value = datetime.fromisoformat(self.scheduled_at.replace("Z", "+00:00"))
            except ValueError:
                raise PydanticCustomError("workflow_publish_time_invalid", "发布时间格式不正确") from None
            if value.tzinfo is None:
                raise PydanticCustomError("workflow_publish_offset_required", "发布时间需包含时区")
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError):
                raise PydanticCustomError("workflow_publish_zone_invalid", "发布时间的时区无效") from None
        elif self.scheduled_at is not None:
            raise PydanticCustomError("workflow_publish_time_not_allowed", "只有定时发布可以指定时间")
        return self


class WorkflowAuthorization(StrictInput):
    adopt_generated: bool
    submission_budget_points: str = Field(max_length=40)
    expires_at: str = Field(max_length=64)
    allowed_model_codes: list[str] = Field(default_factory=list, max_length=20)
    allowed_operations: list[Literal["tts", "audio_generate", "economy_avatar", "photo_avatar", "lip_sync"]] = Field(default_factory=list, max_length=5)
    default_model_policy: Literal["explicit_models", "service_default_explicit"] = "explicit_models"
    first_attempts: Literal[1] = 1
    publish_scope: bool = False

    @model_validator(mode="after")
    def bounds(self):
        try:
            amount = Decimal(self.submission_budget_points)
        except InvalidOperation:
            raise PydanticCustomError("workflow_budget_invalid", "请填写有效的后续提交预算") from None
        if not amount.is_finite() or amount < 0:
            raise PydanticCustomError("workflow_budget_invalid", "请填写有效的后续提交预算")
        try:
            expiry = datetime.fromisoformat(self.expires_at.replace("Z", "+00:00"))
        except ValueError:
            raise PydanticCustomError("workflow_expiry_invalid", "授权有效期格式不正确") from None
        if expiry.tzinfo is None:
            raise PydanticCustomError("workflow_expiry_offset_required", "授权有效期需包含时区")
        return self


class WorkflowAutomationCreate(StrictInput):
    schedule: WorkflowStartSchedule | None = None
    task_title: str | None = Field(default=None, min_length=1, max_length=300)
    submission_limit_points: str | None = Field(default=None, max_length=40)
    fee_policy: Literal["confirm_each", "automatic"] = "confirm_each"
    schema_version: Literal[2]
    request_id: RequestId
    draft_id: str | None = Field(default=None, min_length=1, max_length=128)
    source: WorkflowSource
    direction: WorkflowDirection
    preset: WorkflowPreset
    execution: Literal["local", "cloud"]
    editing: WorkflowEditing
    publishing: WorkflowPublishing
    authorization: WorkflowAuthorization | None = None
    estimate_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def submission_limit(self):
        if self.submission_limit_points is not None:
            try:
                limit = Decimal(self.submission_limit_points)
            except InvalidOperation:
                raise ValueError("请填写有效的单条提交积分上限") from None
            if not limit.is_finite() or limit <= 0:
                raise ValueError("单条提交积分上限必须大于零")
        return self


class WorkflowFeeConfirmation(StrictInput):
    kind: Literal["narration", "avatar"]
    attempt: int = Field(ge=1)
    quote_id: str = Field(min_length=1, max_length=128)
    accepted_points: str = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def valid_points(self):
        try:
            points = Decimal(self.accepted_points)
        except InvalidOperation:
            raise PydanticCustomError("workflow_fee_points_invalid", "请确认有效的预计积分") from None
        if not points.is_finite() or points < 0:
            raise PydanticCustomError("workflow_fee_points_invalid", "请确认有效的预计积分")
        return self


class WorkflowAutomationResume(StrictInput):
    editing: WorkflowEditing | None = None
    fee_policy: Literal["automatic"] | None = None
    expected_version: int = Field(ge=1)
    recover_original: bool = False
    expected_workspace_version: int | None = Field(default=None, ge=1)
    expected_creation_version: int | None = Field(default=None, ge=1)
    authorization: WorkflowAuthorization | None = None
    fee_confirmation: WorkflowFeeConfirmation | None = None
