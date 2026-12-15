"""One-off local workflow start plans. A plan never creates another execution."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import model_validator
from .ip_profile import StrictInput


def utc(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('开始时间需要包含时区')
    return result.astimezone(timezone.utc)


class WorkflowStartSchedule(StrictInput):
    mode: Literal['now', 'scheduled'] = 'now'
    scheduled_at: str | None = None
    timezone: str | None = None
    missed_policy: Literal['ask', 'catch_up'] = 'ask'

    @model_validator(mode='after')
    def valid(self):
        if self.mode == 'scheduled':
            if not self.scheduled_at or not self.timezone:
                raise ValueError('请选择开始时间与时区')
            self.scheduled_at = utc(self.scheduled_at).isoformat()
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError('开始时间的时区无效') from None
        elif self.scheduled_at is not None:
            raise ValueError('立即开始不接受定时开始时间')
        return self


def validate_new_schedule(body, error, now=None):
    schedule = body.schedule
    if schedule is None:
        return
    now = now or datetime.now(timezone.utc)
    if body.publishing.mode != 'generate_only' or body.fee_policy != 'automatic':
        raise error(409, 'schedule_scope_invalid', '定时与批量制作请使用一键成片，标题封面完成后结束')
    if schedule.mode == 'scheduled' and utc(schedule.scheduled_at) <= now:
        raise error(409, 'schedule_time_passed', '请选择未来的开始时间')


def prepare_start(body):
    """Only new, explicitly planned runs gain this start gate and deadline."""
    if body.schedule is None:
        return body, 'running', {}
    body = body.model_copy(deep=True)
    schedule = body.schedule
    if schedule.mode == 'scheduled' and body.authorization is not None:
        deadline = utc(schedule.scheduled_at) + timedelta(hours=48)
        body.authorization.expires_at = max(utc(body.authorization.expires_at), deadline).isoformat()
    return body, 'scheduled' if schedule.mode == 'scheduled' else 'queued', {'_start_plan': True}


class WorkflowStartScheduler:
    def __init__(self, service, clock=None):
        self.service = service
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.started_at = self.clock()
        self.last_tick = None

    def tick(self):
        now = self.clock()
        previous = self.last_tick
        self.last_tick = now
        manager = self.service.manager
        # Only this new gate owns queued/scheduled rows. Historical run states
        # and interrupted executions are left to their existing recovery path.
        with manager.lock, self.service.store.transaction() as db:
            rows = db.execute("SELECT user_id,value FROM production_runs WHERE status IN ('queued','scheduled') "
                              "AND json_extract(value,'$._start_plan')=1 ORDER BY rowid").fetchall()
            import json
            for row in rows:
                run = json.loads(row['value'])
                schedule = run.get('configuration', {}).get('schedule') or {}
                if run.get('_schedule_started_at'):
                    continue
                due = utc(schedule['scheduled_at']) if schedule.get('mode') == 'scheduled' else now
                if due > now:
                    continue
                late = (now - due).total_seconds()
                missed = schedule.get('mode') == 'scheduled' and late > 15 and (
                    due < self.started_at or previous is not None and (now - previous).total_seconds() > 30 and previous < due)
                catch_up = schedule.get('missed_policy') == 'catch_up' and late <= 86400
                if missed and not catch_up:
                    run.update(status='paused', paused_reason='schedule_missed',
                               error={'code': 'schedule_missed', 'message': '已错过计划开始时间，请重新安排。'})
                    manager._save(db, row['user_id'], run)
                    continue
                try:
                    manager._check_session(run)
                    from .workflow_execution_config import WorkflowAutomationCreate
                    self.service._authorization(WorkflowAutomationCreate(request_id=run['request_id'], **run['configuration']))
                except Exception as exc:
                    expired = getattr(exc, 'code', '') == 'authorization_expired'
                    run.update(status='paused', paused_reason='schedule_authorization_required' if expired else 'schedule_session_required',
                               error={'code': getattr(exc, 'code', 'session_changed'), 'message': '本次制作确认已到期，请核对后重新安排。' if expired else '请登录原账号并核对本次制作安排。'})
                    manager._save(db, row['user_id'], run)
                    continue
                run.update(status='running', paused_reason=None, error=None, _schedule_started_at=now.isoformat())
                manager._save(db, row['user_id'], run)
