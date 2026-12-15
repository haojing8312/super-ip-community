"""Durable, account-scoped telemetry for committed business task outcomes."""
from collections import Counter
import json
import logging
from pathlib import Path
import re
from threading import Event, Thread
import time

from . import __version__
from .cloud_media import CloudMediaError
from .edit_harness import EXECUTOR, POLICY, STATE
from .task_timing import instant, nonnegative

LOG = logging.getLogger(__name__)
SCHEMA = 'superip-edit-harness-report/1'
ENDPOINT = '/api/v1/editing/harness-reports'
RETAIN_SECONDS = 14 * 86400
PENDING_LIMIT = 500
COUNTERS = ('sessions', 'turns', 'input_tokens', 'cache_read_input_tokens', 'output_tokens',
            'command_failures', 'acceptance_failures')
PHASES = {
    'preparation': 'source_preparation', 'source_preparation': 'source_preparation',
    'components': 'components', 'template_preparation': 'components',
    'agent_editing': 'agent_editing', 'acceptance': 'acceptance',
}
OUTCOMES = {'succeeded': 'delivered', 'failed': 'failed', 'interrupted': 'failed', 'cancelled': 'cancelled'}
FAILURES = {
    'harness_disk_space': 'disk_space', 'harness_login_required': 'account',
    'studio_auth_required': 'account', 'studio_quota_required': 'quota',
    'studio_rate_limited': 'quota', 'harness_stalled': 'stalled',
    'studio_tools_timeout': 'components', 'studio_tools_unavailable': 'components',
    'harness_environment': 'components', 'dependency_sources_exhausted': 'components', 'harness_acceptance': 'acceptance',
    'harness_agent_failed': 'agent', 'harness_cannot_complete': 'agent',
    'input_changed': 'source', 'edit_source_changed': 'source',
    'motion_checkpoint_changed': 'source', 'edit_cache_changed': 'source',
    'edit_template_unavailable': 'components', 'motion_prepare_busy': 'components',
    'archive_failed': 'archive', 'edit_archive_changed': 'archive', 'edit_database_busy': 'archive',
    'start_failed': 'queue', 'queue_unavailable': 'queue',
    'session_changed': 'account', 'interrupted': 'interrupted', 'cancelled': 'cancelled',
}


def read_object(path):
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def clock(value, default):
    parsed = instant(value)
    return parsed.timestamp() if parsed else default


def safe_code(value, pattern, default=''):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else default


def duration(value):
    result = nonnegative(value)
    return round(min(result, 31536000), 3) if result is not None else None


def delta(total, previous):
    return {key: round(max(0, value - previous.get(key, 0)), 3) for key, value in total.items()}


def phase_times(host, finished):
    results = Counter()
    history = list(host.get('history') or [])
    active = host.get('active')
    if active:
        history.append({**host.get('phases', {}).get(active, {}), 'phase': active, 'finished_at': finished})
    for row in history:
        phase = PHASES.get(row.get('phase'))
        if phase and isinstance(row.get('started_at'), (float, int)):
            stop = min(row.get('finished_at', finished), finished)
            results[phase] += duration(max(0, stop - row['started_at'])) or 0
    return {key: round(value, 3) for key, value in results.items()}


def snapshot(job, directory, previous, now):
    """Read technical facts only. Provider prose remains in local diagnostics."""
    state = read_object(directory / STATE)
    host = read_object(directory / 'edit-host-state.json')
    counters = state.get('report_counts', {})
    sessions = state.get('sessions') or []
    total = {key: int(nonnegative(state.get('usage', {}).get(key)) or 0) for key in COUNTERS}
    active = sessions[-1] if sessions else {}
    if active and not active.get('finished_at') and type(active.get('attempt')) is int:
        partial = read_object(directory / 'harness' / 'logs' / f"session-{active['attempt']}.usage.json")
        for key in ('turns', 'input_tokens', 'cache_read_input_tokens', 'output_tokens'):
            total[key] += int(nonnegative(partial.get(key)) or 0)
    total.update(sessions=len(sessions), command_failures=counters.get('command_failed', 0),
                 acceptance_failures=counters.get('acceptance_failed', 0))
    for key, value in previous.get('usage_total', {}).items():
        total[key] = max(total[key], value)
    phases = phase_times(host, now)
    for key, value in previous.get('phase_seconds', {}).items():
        phases[key] = max(phases.get(key, 0), value)
    outcome = OUTCOMES[job['status']]
    raw_code = safe_code((job.get('error') or {}).get('code'), r'[a-z0-9_]{1,48}')
    active = host.get('active')
    if not active and host.get('history'):
        active = host['history'][-1].get('phase')
    failure = raw_code if raw_code in FAILURES else 'host_failed'
    if failure in {'motion_checkpoint_changed', 'edit_cache_changed'}:
        failure = 'edit_source_changed'
    category = FAILURES.get(failure, PHASES.get(active, 'host'))
    if failure == 'host_failed' and host.get('status') == 'succeeded':
        category, failure = 'archive', 'archive_failed'
    options = job.get('inputs', {}).get('options') or {}
    start = clock(job.get('started_at') or job.get('created_at'), now)
    finished = clock(job.get('finished_at'), now)
    created = clock(job.get('created_at'), start)
    wall = max(previous.get('wall_seconds', 0), duration(max(0, finished - start)) or 0)
    attempt = job.get('_edit_report_attempt', 1)
    episode_start = clock(job.get('_edit_episode_started_at'), previous.get('finished_at_ms', 0) / 1000)
    elapsed = min(wall, duration(max(0, finished - episode_start)) or 0) if previous else wall
    return {
        'schema': SCHEMA, 'client_version': __version__, 'task_id': job['id'],
        'business_number': safe_code(job.get('business_number'), r'[A-Za-z0-9-]{1,80}'),
        'attempt': attempt, 'sequence': previous.get('sequence', 0) + 1,
        'trigger': 'user_continue' if attempt > previous.get('attempt', 1) else
                   'internal_retry' if previous else 'initial',
        'template_id': job['effect_id'], 'template_revision': job['effect_revision'],
        'mode': options.get('presenter_mode', 'presenter'),
        'aspect': state.get('aspect') or job.get('_edit_report_aspect'),
        'narration_seconds': duration(state.get('narration_seconds')),
        'outcome': outcome, 'terminal_status': job['status'],
        'failure_code': '' if outcome == 'delivered' else failure,
        'failure_detail': {} if outcome == 'delivered' else {'category': category},
        **total, 'usage_total': total, 'usage_delta': delta(total, previous.get('usage_total', {})),
        'model': safe_code((sessions[-1] if sessions else {}).get('model'), r'[a-zA-Z0-9_.-]{1,100}'),
        'wall_seconds': wall, 'wall_seconds_delta': elapsed,
        'phase_seconds': phases, 'phase_seconds_delta': delta(phases, previous.get('phase_seconds', {})),
        'output_seconds': duration((state.get('result') or {}).get('result', {}).get('duration'))
                          if outcome == 'delivered' else None,
        'created_at_ms': round(created * 1000), 'finished_at_ms': round(finished * 1000),
    }


class ReportQueue:
    def __init__(self, app, store, *, now=time.time):
        self.app, self.store, self.now = app, store, now
        self.stop = Event()
        self.thread = None
        self.tenant = int(app.state.settings.tenant_id or 0)
        # Ensure the standalone table exists before its startup recovery runs.
        app.state.ai_edit_effects.store
        roots = {
            'production_jobs': Path(app.state.settings.data_dir) / 'production',
            'ai_edit_effect_jobs': app.state.ai_edit_effects.root,
        }

        def collect(table, raw, previous):
            try:
                job = json.loads(raw)
                folder = roots[table] / job['id']
                if not re.fullmatch(r'[a-f0-9-]{36}', job['id']):
                    return None
                if job.get('_edit_executor') != EXECUTOR and not (folder / STATE).is_file():
                    return None
                return json.dumps(snapshot(job, folder, json.loads(previous) if previous else {}, self.now()),
                                  separators=(',', ':'), allow_nan=False)
            except Exception:
                LOG.warning('Could not capture local editing metrics')
                return None

        with store.transaction() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS edit_harness_reports (
                tenant INTEGER NOT NULL, owner TEXT NOT NULL, task TEXT NOT NULL, sequence INTEGER NOT NULL,
                created REAL NOT NULL, body TEXT, latest TEXT, rejection TEXT,
                PRIMARY KEY (tenant, owner, task, sequence))''')
            db.execute('''CREATE INDEX IF NOT EXISTS edit_harness_reports_pending
                ON edit_harness_reports(tenant, owner, created) WHERE body IS NOT NULL''')
            store.db.create_function('capture_edit_harness_report', 3, collect)
            store.db.create_function('edit_harness_reporting_enabled', 0, self._enabled_safe)
            for table in roots:
                db.execute(f'DROP TRIGGER IF EXISTS temp.report_terminal_{table}')
                db.execute(f'''CREATE TEMP TRIGGER report_terminal_{table}
                    AFTER UPDATE OF status ON {table}
                    WHEN OLD.status IN ('queued', 'running')
                     AND NEW.status IN ('succeeded', 'failed', 'interrupted', 'cancelled')
                     AND json_extract(NEW.value, '$.kind') = 'edit'
                    BEGIN
                        INSERT OR IGNORE INTO edit_harness_reports(tenant, owner, task, sequence, created, body, latest)
                            SELECT {self.tenant}, NEW.user_id, NEW.id, json_extract(report, '$.sequence'),
                                   json_extract(report, '$.finished_at_ms') / 1000.0,
                                   CASE WHEN edit_harness_reporting_enabled() THEN report ELSE NULL END, report
                            FROM (SELECT capture_edit_harness_report(
                                '{table}', NEW.value, (
                                    SELECT latest FROM edit_harness_reports
                                    WHERE tenant = {self.tenant} AND owner = NEW.user_id AND task = NEW.id ORDER BY sequence DESC LIMIT 1
                                )) AS report LIMIT 1 OFFSET 0)
                            WHERE report IS NOT NULL;
                    END''')

    def enabled(self):
        if getattr(getattr(self.app.state, "settings", None), "auth_protocol", None)=="community":
            return False
        entry = self.app.state.ai_policies.snapshot().get('entries', {}).get(POLICY, {})
        return entry.get('parameters', {}).get('report_enabled', True) is True

    def _enabled_safe(self):
        try:
            return self.enabled()
        except Exception:
            return False

    def flush(self):
        with self.store.transaction() as db:
            db.execute('''UPDATE edit_harness_reports SET body = NULL WHERE body IS NOT NULL AND
                (created < ? OR rowid IN (SELECT rowid FROM edit_harness_reports
                   WHERE body IS NOT NULL ORDER BY created DESC, rowid DESC LIMIT -1 OFFSET ?))''',
                       (self.now() - RETAIN_SECONDS, PENDING_LIMIT))
            db.execute('''DELETE FROM edit_harness_reports AS report WHERE body IS NULL AND (rejection IS NULL OR created < ?) AND EXISTS (
                SELECT 1 FROM edit_harness_reports AS newer WHERE newer.tenant = report.tenant AND newer.owner = report.owner
                AND newer.task = report.task AND newer.sequence > report.sequence)''', (self.now() - RETAIN_SECONDS,))
        if not self.enabled():
            return
        session = self.store.get_session()
        owner = str((session or {}).get('user', {}).get('id') or '')
        if not owner or (session or {}).get('tenant_id', 0) != self.tenant:
            return
        for row in self.store.all('''SELECT task, sequence, body FROM edit_harness_reports
                WHERE tenant = ? AND owner = ? AND body IS NOT NULL ORDER BY created, rowid LIMIT 25''', (self.tenant, owner)):
            if self.stop.is_set() or not self.enabled():
                break
            rejection = None
            try:
                reply = self.app.state.cloud_media._json_request(owner, 'POST', ENDPOINT,
                                                                json=json.loads(row['body']), timeout=5)
                if not isinstance(reply, dict) or reply.get('accepted') is not True:
                    break
            except CloudMediaError as error:
                if error.status == 422:
                    rejection = 'invalid_report'
                elif error.status == 409 and error.code == 'harness_report_conflict':
                    rejection = 'conflicting_report'
                else:
                    break
            except (TypeError, ValueError):
                rejection = 'invalid_local_json'
            except Exception:
                # The authenticated cloud client prevents sending another account's records.
                break
            with self.store.transaction() as db:
                db.execute('''UPDATE edit_harness_reports SET body = NULL, rejection = ?
                    WHERE tenant = ? AND owner = ? AND task = ? AND sequence = ?''',
                           (rejection, self.tenant, owner, row['task'], row['sequence']))

    def start(self):
        def run():
            while not self.stop.is_set():
                try:
                    self.flush()
                except Exception:
                    LOG.warning('Editing metrics queue temporarily unavailable')
                self.stop.wait(10)
        self.thread = Thread(target=run, name='edit-harness-report', daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join()
