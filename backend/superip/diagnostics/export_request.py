"""One export request, with a useful local packet even when the service fails."""
import re

import httpx

from .bundle import DiagnosticBundle
from .inspect_bundle import inspect_bundle, InspectionError


def failure_note(stage, *, status=None, code=None, error_type=None):
    result = {'stage': stage, 'recorded_by': 'diagnostic_export', 'business_request_replayed': False}
    if type(status) is int and 100 <= status <= 599:
        result['http_status'] = status
    for key, value in (('code', code), ('error_type', error_type)):
        if isinstance(value, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]{0,95}', value):
            result[key] = value
    return result


def local_packet(root, browser_events, notes):
    bundle = DiagnosticBundle(root, browser_events=browser_events, scope_note='account_context_unavailable')
    bundle.export_notes = notes
    # A timed-out service can still hold its export lock. This fallback only
    # reads atomic snapshots/tails; it never opens the member database or prunes.
    return bundle._archive()


def request_packet(root, service_url, browser_events=None, focus_id=None):
    payload = {'browser_events': browser_events or []}
    if isinstance(focus_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', focus_id):
        payload['focus_id'] = focus_id
    try:
        with httpx.Client(timeout=httpx.Timeout(55, connect=3), trust_env=False) as client:
            response = client.post(service_url + '/api/support/export', json=payload)
        if response.status_code == 200:
            try:
                inspect_bundle(response.content)
                return response.content
            except InspectionError as exc:
                note = failure_note('response_validation', status=200, code=str(exc))
        else:
            code = None
            try:
                value = response.json()
                code = value.get('error', {}).get('code') if isinstance(value, dict) else None
            except (ValueError, AttributeError):
                pass
            note = failure_note('service_response', status=response.status_code, code=code)
    except httpx.HTTPError as exc:
        note = failure_note('service_connection', error_type=type(exc).__name__)
    return local_packet(root, browser_events, [note])


def save_task_packet(root, service_url, destination, browser_events, focus_id):
    """Receive the ZIP on disk so footage and complete logs need not fit in RAM."""
    import os
    from pathlib import Path
    import tempfile
    from .safe_io import safe_path
    destination=Path(destination).absolute()
    if not safe_path(destination.parent,destination) or destination.exists():
        raise FileExistsError('请选择空闲的保存位置。')
    payload={'include_task_files':True,'browser_events':browser_events or []}
    if focus_id:
        payload['focus_id']=focus_id
    temporary=None
    try:
        with httpx.Client(timeout=httpx.Timeout(None,connect=5),trust_env=False) as client:
            with client.stream('POST',service_url+'/api/support/export',json=payload) as res:
                res.raise_for_status()
                if res.headers.get('X-SuperIP-Task-Files')!='1':
                    # The service itself may be logged out or may have no tasks.
                    return DiagnosticBundle(root).save(destination,archive=res.read())
                report_id=res.headers['X-SuperIP-Report-Id']
                with tempfile.NamedTemporaryFile(dir=destination.parent,delete=False,suffix='.zip') as stream:
                    temporary=Path(stream.name)
                    for block in res.iter_bytes(1024**2):
                        stream.write(block)
                    stream.flush()
                    os.fsync(stream.fileno())
        checked=inspect_bundle(temporary)
        if checked['report_id']!=report_id or 'task_files' not in checked:
            raise ValueError('导出资料完整性校验失败。')
        if os.name=='nt':
            os.rename(temporary,destination)
        else:
            os.link(temporary,destination)
        return {'status':'saved','report_id':report_id,'evidence_status':checked['evidence_status'],
                'raw_task_files_status':checked.get('raw_task_files_status'),
                'retained_history_status':checked.get('retained_history_status')}
    except httpx.HTTPError as exc:
        note=failure_note('full_task_export',error_type=type(exc).__name__)
        return DiagnosticBundle(root).save(destination,archive=local_packet(root,browser_events,[note]))
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
