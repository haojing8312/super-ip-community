"""Local manual publication contracts. No platform submission permission implied."""
from typing import Annotated, Literal
from pydantic import Field, StrictBool, model_validator
from .ip_profile import StrictInput

Tag = Annotated[str, Field(strict=True, min_length=1, max_length=100)]
SourceTag = Annotated[str, Field(strict=True, max_length=100)]

Platform = Literal['douyin', 'wxSph', 'xhs', 'bilibili', 'kuaishou']
NAMES = {'douyin': '抖音', 'wxSph': '视频号', 'xhs': '小红书', 'bilibili': 'B站', 'kuaishou': '快手'}
ENTRIES = {'douyin': 'https://creator.douyin.com/creator-micro/content/upload',
           'wxSph': 'https://channels.weixin.qq.com/platform/post/create',
           'xhs': 'https://creator.xiaohongshu.com/publish/publish?target=video',
           'bilibili': 'https://member.bilibili.com/platform/upload/video/frame',
           'kuaishou': 'https://cp.kuaishou.com/article/publish/video'}


class ManualAccountInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    platform: Platform
    label: str = Field(min_length=1, max_length=120)


class ManualCoverInput(StrictInput):
    usage: str = Field(min_length=1, max_length=80)
    data_url: str = Field(min_length=1, max_length=15_000_000)


class ManualTargetInput(StrictInput):
    platform: Platform
    account_id: str = Field(min_length=1, max_length=200)
    title: str | None = Field(default=None, max_length=1000)
    body: str | None = Field(default=None, max_length=30000)
    tags: list[SourceTag] | None = Field(default=None, max_length=100)
    short_title: str = Field(default='', max_length=1000)
    cover_data_url: str | None = Field(default=None, max_length=15_000_000)
    covers: list[ManualCoverInput] = Field(default_factory=list, max_length=3)


class ManualCopySource(StrictInput):
    kind: Literal['production', 'preparation']
    project_id: str = Field(min_length=1, max_length=200)
    job_id: str = Field(min_length=1, max_length=200)


class ManualPlanInput(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    media_job_id: str = Field(min_length=1, max_length=200)
    title: str = Field(default='', max_length=1000)
    body: str = Field(default='', max_length=30000)
    tags: list[SourceTag] | None = Field(default=None, max_length=100)
    cover_data_url: str | None = Field(default=None, max_length=15_000_000)
    targets: list[ManualTargetInput] = Field(min_length=1, max_length=20)
    workflow_run_id: str | None = Field(default=None, max_length=200)
    organize_copy: StrictBool = False
    copy_source: ManualCopySource | None = None

    @model_validator(mode='after')
    def legacy_tags(self):
        if not self.organize_copy and any('' in (tags or []) for tags in [self.tags, *(target.tags for target in self.targets)]):
            raise ValueError('标签不能为空')
        return self

    def wire_payload(self):
        if self.organize_copy:
            return self.model_dump(exclude_unset=True)
        return self.model_dump(exclude={'organize_copy', 'copy_source'})


class ManualAction(StrictInput):
    request_id: str = Field(min_length=1, max_length=128)
    expected_revision: int = Field(ge=1)
    snapshot_id: str = Field(min_length=1, max_length=100)
    account_and_content_confirmed: StrictBool = False
    completion_kind: Literal['submitted', 'scheduled'] = 'submitted'
    work_link: str = Field(default='', max_length=2048)
    title: str | None = Field(default=None, max_length=1000)
    body: str | None = Field(default=None, max_length=30000)
    tags: list[Tag] | None = Field(default=None, max_length=100)
    short_title: str | None = Field(default=None, max_length=1000)
    organized_copy: StrictBool = False
    empty_title_fields: list[Literal['title', 'short_title']] = Field(default_factory=list, max_length=2)


class ManualCopyPreview(ManualAction):
    organize: StrictBool = False


class SurfaceAction(StrictInput):
    command: Literal['focus', 'hide', 'end', 'split', 'wide', 'materials']
    confirm: StrictBool = False


class ManualSurfaceEvent(StrictInput):
    host_id: str = Field(min_length=1, max_length=100)
    surface_id: str = Field(min_length=1, max_length=100)
    command_id: str = Field(min_length=1, max_length=100)
    generation: str = Field(min_length=1, max_length=100)
    sequence: int = Field(ge=1)
    phase: Literal['shown', 'hidden', 'closed', 'navigation_completed', 'load_error', 'error', 'unavailable']
