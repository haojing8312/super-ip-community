"""Durable continuation of one production job, without replacing its inputs."""
from .creator import RequestId
from .ip_profile import StrictInput
from .cloud_media import _points, CloudMediaError
from pydantic import Field, field_validator


class ContinueQuote(StrictInput):
    request_id: RequestId


class ContinueJob(ContinueQuote):
    quote_id: str = Field(min_length=1, max_length=128)
    source_job_id: str = Field(min_length=1, max_length=256)
    accepted_points: str | float | int

    @field_validator('accepted_points', mode='before')
    @classmethod
    def valid_points(cls, value):
        try:
            _points(value)
        except CloudMediaError:
            raise ValueError('invalid points') from None
        return value


def request_binding(job):
    attempt = job.get('_cloud_continuation') or {}
    return (attempt.get('request_id', job['id']),
            attempt.get('quote_id', job.get('_quote_id')),
            attempt.get('accepted_points', job.get('_accepted_points', job.get('points'))))


def check_continuation(workbench, user, job):
    attempt = job['_cloud_continuation']
    prepared = workbench.prepared_quote(user, attempt['quote_id'])
    if (prepared.get('remote', {}).get('sourceJobId') != attempt['source_job_id']
            or prepared.get('operation') not in {'photo_avatar', 'economy_avatar'}
            or _points(prepared['quote']['points']) != _points(attempt['accepted_points'])):
        from .cloud_workbench import _failure
        raise _failure(409, 'quote_input_mismatch', '续作报价与原视频不一致，请重新核对原任务')
    return prepared
