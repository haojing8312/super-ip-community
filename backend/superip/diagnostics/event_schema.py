"""Stable, typed technical fields. Arbitrary log messages are never a field."""
from datetime import datetime, timezone
import re

NUMBERS = {'status', 'duration_ms', 'exit_code', 'stdout_bytes', 'stderr_bytes', 'attempt', 'pid',
           'dropped_count', 'repeat_count', 'line', 'column', 'sequence', 'schema_version', 'rss_bytes', 'thread_count'}
LABELS = {'event', 'operation', 'error_type', 'code', 'provider', 'category', 'component', 'stage',
          'task_id', 'execution_id', 'parent_task_id', 'business_number', 'table', 'process_role', 'function', 'resource',
          'project_id', 'source_job_id', 'submission_origin'}
HEX32 = {'id', 'request_id', 'trace_id', 'parent_request_id', 'instance_id', 'client_id', 'capture_id'}
HEX16 = {'span_id', 'parent_span_id'}
HEX64 = {'output_sha256', 'owner_key', 'business_request_hash'}
TIMES = {'at', 'observed_at', 'first_at', 'last_at'}
STATUSES = {'queued', 'running', 'succeeded', 'completed', 'failed', 'cancelled', 'interrupted', 'ready',
            'waiting_user', 'pending', 'reconciliation_required', 'cancel_requested', 'needs_attention', 'cancelling',
            'created', 'draft', 'preparing', 'waiting', 'waiting_confirmation', 'awaiting_confirmation', 'waiting_login',
            'needs_check', 'paused', 'error', 'partial', 'partially_succeeded', 'submitted', 'uploading', 'publishing',
            'published', 'scheduled', 'confirming', 'validating', 'downloading', 'installing', 'verifying', 'skipped', 'unsupported'}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def clean(entry):
    out = {}
    for key, value in entry.items():
        if key == 'network' and isinstance(value, dict):
            from ..video_providers.network_diagnostics import project
            out[key] = project(value)
        elif key == 'failure' and isinstance(value, dict):
            from .error_details import process_failure_details
            out[key] = process_failure_details(value)
            if isinstance(out[key].get('error'), dict):
                error = out[key]['error']
                error['errors'] = [{**e, 'message': e.get('message', '')[:512]} for e in error.get('errors', [])[-3:]]
                error['frames'] = [f[:256] for f in error.get('frames', [])[-6:]]
        elif key == 'agent_evidence' and isinstance(value, dict):
            from .agent_evidence import project_snapshot
            projected = project_snapshot(value)
            if projected:
                out[key] = projected
        elif key in NUMBERS:
            if type(value) is int and -(2**63) < value < 2**63:
                out[key] = value
            elif key == 'status' and isinstance(value, str) and value in STATUSES:
                out[key] = value
            elif key == 'status' and isinstance(value, str):
                out[key] = 'unknown'
        elif key in LABELS and isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_./:{}+ -]{1,160}', value):
            out[key] = value
        elif key in HEX32 | HEX64 | HEX16 and isinstance(value, str) and re.fullmatch(r'[a-f0-9]{%d}' % (64 if key in HEX64 else 16 if key in HEX16 else 32), value):
            out[key] = value
        elif key in TIMES and isinstance(value, str) and re.fullmatch(r'\d{4}-\d\d-\d\dT[\d:.+Z-]{8,25}', value):
            out[key] = value
        elif key == 'version' and isinstance(value, str) and re.fullmatch(r'[0-9][A-Za-z0-9.+_-]{0,63}', value):
            out[key] = value
        elif key == 'severity' and value in ('debug', 'info', 'warning', 'error', 'critical'):
            out[key] = value
        elif key == 'visibility' and value in ('machine', 'member'):
            out[key] = value
        elif key == 'method' and isinstance(value, str) and value in {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'}:
            out[key] = value
    return out


def browser_event(entry):
    out = clean(entry)
    if out.get('event') not in {'http_failure', 'connection_failure', 'javascript_error', 'unhandled_rejection', 'read_recovered'}:
        return None
    result = {k: v for k, v in out.items() if k in {'event', 'at', 'id', 'request_id', 'status', 'duration_ms', 'version', 'first_at', 'last_at', 'repeat_count'}}
    if re.fullmatch(r'[A-Za-z0-9_-]{1,100}\.js', out.get('resource', '')):
        result['resource'] = out['resource']
        for field in ('line', 'column'):
            if type(out.get(field)) is int and 0 < out[field] <= 10000000:
                result[field] = out[field]
    operation = out.get('operation', '')
    if re.fullmatch(r'(?:workflow_(?:assets|effects|presets|publishing|scripts|script|source|estimate|estimate_read|estimate_cancel|create|preflight|resume|approve)|(?:media|production|editing|cloud|publishing|writing|learning|voice|settings|setup|customer|remix|download)_request)', operation):
        result['operation'] = operation
    code = out.get('code', '')
    if code in {'request_failed', 'service_unavailable', 'control_unavailable', 'invalid_request', 'invalid_field', 'required_field', 'unauthorized', 'forbidden',
                'not_found', 'account_disabled', 'source_incomplete', 'length_required', 'duplicate_edit_effects', 'primary_edit_required',
                'edit_effect_required', 'insufficient_points', 'estimate_expired', 'estimate_scope_changed', 'estimate_used', 'estimate_not_found'} or re.fullmatch(r'publication_(?:time_required|time_invalid|time_offset_required|time_not_allowed|timezone_required|timezone_invalid)|publishing_accounts_(?:required|duplicate)', code):
        result['code'] = code
    return result
