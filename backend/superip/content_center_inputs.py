"""Strict local content-center request contracts."""
from typing import Literal
from pydantic import Field, field_validator
from .ip_profile import StrictInput


class OperationInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)

    @field_validator('request_id')
    @classmethod
    def nonblank_request(cls, value):
        if not value.strip():
            raise ValueError('request_id cannot be blank')
        return value


class ContentInput(OperationInput):
    title: str = Field(min_length=1, max_length=500)
    format: Literal['video', 'article', 'script'] = 'video'
    topic: str = Field(default='', max_length=1000)
    direction: str = Field(default='', max_length=1000)
    body: str = Field(default='', max_length=50000)
    tags: list[str] = Field(default_factory=list, max_length=100)

    @field_validator('title')
    @classmethod
    def nonblank_title(cls, value):
        if not value.strip():
            raise ValueError('title cannot be blank')
        return value.strip()

    @field_validator('tags')
    @classmethod
    def valid_tags(cls, value):
        if any(not tag.strip() or len(tag) > 200 for tag in value):
            raise ValueError('invalid tag')
        return list(dict.fromkeys(tag.strip() for tag in value))


class LocalImportInput(ContentInput):
    title: str = Field(default='', max_length=500)
    output_path: str = Field(min_length=1, max_length=4096)
    content_id: str | None = None
    cover_path: str | None = Field(default=None, max_length=4096)
    portrait_cover_path: str | None = Field(default=None, max_length=4096)
    landscape_cover_path: str | None = Field(default=None, max_length=4096)

    @field_validator('title')
    @classmethod
    def nonblank_title(cls, value):
        return value.strip()


class UploadInput(ContentInput):
    recording_version: int | None = Field(default=None,ge=1)
    recording_revision: int | None = Field(default=None,ge=1)
    archive_only: bool = False
    title: str = Field(default='', max_length=500)
    content_id: str | None = None

    @field_validator('title')
    @classmethod
    def nonblank_title(cls, value):
        return value.strip()


class PrepareVideoInput(StrictInput):
    platform: Literal['general', 'douyin', 'wxSph', 'xhs', 'bilibili'] = 'general'
    context: str = Field(default='', max_length=12000)
    portrait_ratio: Literal['3:4', '9:16'] = '3:4'
    landscape_ratio: Literal['16:9', '4:3'] = '16:9'


class LocalPrepareVideoInput(PrepareVideoInput):
    output_path: str = Field(min_length=1, max_length=4096)


class PatchInput(StrictInput):
    expected_version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=500)
    topic: str | None = Field(default=None, max_length=1000)
    direction: str | None = Field(default=None, max_length=1000)
    body: str | None = Field(default=None, max_length=50000)
    tags: list[str] | None = Field(default=None, max_length=100)
    stage: Literal['draft', 'ready', 'published', 'archived'] | None = None

    @field_validator('title')
    @classmethod
    def valid_title(cls, value):
        if value is not None and not value.strip():
            raise ValueError('title cannot be blank')
        return value.strip() if value is not None else value

    @field_validator('tags')
    @classmethod
    def valid_tags(cls, value):
        return ContentInput.valid_tags(value) if value is not None else value


class SelectMediaInput(StrictInput):
    expected_version: int = Field(ge=1)
    media_job_id: str = Field(min_length=1, max_length=128)


class PublicationInput(OperationInput):
    platform: Literal['douyin', 'wxSph', 'xhs', 'bilibili', 'KWAI', 'other']
    account_name: str = Field(min_length=1, max_length=200)
    work_url: str = Field(min_length=1, max_length=2048)
    published_at: str = Field(min_length=1, max_length=100)
    title: str = Field(default='', max_length=500)
    body: str = Field(default='', max_length=50000)
    tags: list[str] = Field(default_factory=list, max_length=100)
    media_job_id: str | None = None

    @field_validator('account_name')
    @classmethod
    def valid_account(cls, value):
        if not value.strip():
            raise ValueError('account_name cannot be blank')
        return value.strip()

    @field_validator('tags')
    @classmethod
    def valid_tags(cls, value):
        return ContentInput.valid_tags(value)


class Metrics(StrictInput):
    play_count: int | None = Field(default=None, ge=0, le=9007199254740991)
    like_count: int | None = Field(default=None, ge=0, le=9007199254740991)
    comment_count: int | None = Field(default=None, ge=0, le=9007199254740991)
    collect_count: int | None = Field(default=None, ge=0, le=9007199254740991)
    share_count: int | None = Field(default=None, ge=0, le=9007199254740991)
    follower_count: int | None = Field(default=None, ge=0, le=9007199254740991)


class MetricInput(OperationInput):
    observed_at: str = Field(min_length=1, max_length=100)
    source: Literal['manual', 'export'] = 'manual'
    source_note: str = Field(default='', max_length=4000)
    metrics: Metrics


class CommentInput(OperationInput):
    author: str = Field(default='', max_length=200)
    text: str = Field(min_length=1, max_length=20000)
    observed_at: str = Field(min_length=1, max_length=100)
    source_note: str = Field(default='', max_length=4000)

    @field_validator('text')
    @classmethod
    def valid_text(cls, value):
        if not value.strip():
            raise ValueError('comment cannot be blank')
        return value


class ReviewInput(OperationInput):
    period: Literal['weekly', 'monthly']
    start: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    end: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')


class ActionInput(OperationInput):
    suggestion_id: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=500)
    brief: str = Field(default='', max_length=20000)

    @field_validator('title')
    @classmethod
    def valid_title(cls, value):
        return ContentInput.nonblank_title(value)


# Stable public model names shared by the GUI, CLI and MCP adapters.
ContentCreateInput = ContentInput
ContentUpdateInput = PatchInput
MetricsInput = MetricInput
ReviewActionInput = ActionInput


class SavePreparationInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
