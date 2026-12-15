"""Bounded technical error excerpts, separate from prompts and raw process output."""
from __future__ import annotations

import re

ERROR = re.compile(r"(?:^|\s)([A-Za-z_$][\w.$]*(?:Error|Exception|Failure)|Error|Exception|ERROR):\s*(.*)")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def redact_error(value):
    text = ANSI.sub('', str(value))[:4000]
    text = re.sub(r'https?://[^\s<>\"\']+', '[url]', text, flags=re.I)
    text = re.sub(r'\b(?:Bearer|Basic)\s+[^\s,;\"\'}]+', '[credential]', text, flags=re.I)
    text = re.sub(r'(?i)\b(?:cookie|set-cookie)\s*:\s*[^\r\n]*', '[credential]', text)
    text = re.sub(r'(?i)\b(?:prompt|payload|messages|request_body|response_body|input_text|script_text)\s*[:=].*', '[content]', text)
    text = re.sub(r'''(?ix)(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret|authorization|cookie|signature)["']?\s*[:=]\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}&]+)''', r'\1[credential]', text)
    def location(match):
        position = re.search(r'(:\d+(?::\d+)?)(\)?)$', match[0])
        return '[path]' + (position[0] if position else '')
    text = re.sub(r'\b[A-Z]:[\\/][^\r\n\"\'<>]*|\\\\[^\r\n\"\'<>]+|(?<![\w:])/(?:[^\s/\"\'<>]+/)+[^\s\"\'<>]*', location, text, flags=re.I)
    text = re.sub(r'\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b', '[email]', text)
    text = re.sub(r'(?<!\w)\+?\d[\d ()-]{9,}\d(?!\w)', '[number]', text)
    text = re.sub(r'\b[A-Za-z0-9_+/=-]{32,}\b', '[identifier]', text)
    # Preserve short JS property names only in a technical property-access phrase.
    def quoted(match):
        before = text[max(0, match.start() - 20):match.start()]
        return match[0] if re.search(r'(?:reading|property)\s*$', before) and re.fullmatch(r'[A-Za-z_$][\w$]{0,24}', match[2]) else '[text]'
    text = re.sub(r'''(["'`])([^"'`\r\n]*)\1''', quoted, text)
    return text[:1200]


def error_excerpt(text):
    """Capture any exception class, not a closed list of known failure causes.

    Only exception headings and stack locations are eligible. Model transcripts,
    source code, command arguments and arbitrary surrounding stdout are excluded.
    """
    errors, frames = [], []
    for line in ANSI.sub('', text).splitlines():
        native = re.match(r'^(Render failed|Export failed|MotionGit split-root|MotionGit locale package):\s*(.*)', line)
        if native:
            errors.append({'type': 'TemplateRuntimeError', 'message': redact_error(native[2])})
            continue
        if re.search(r"Unrecognized option ['\"]?filter_complex_script", line):
            errors.append({'type': 'FFmpegOptionError', 'message': 'Unsupported filter_complex_script option'})
            continue
        match = ERROR.search(line)
        if match:
            # Don't include a second prose sentence appended to a technical error.
            message = re.split(r'(?<=[。.!?])\s+(?=[A-Z\u4e00-\u9fff])', match[2], maxsplit=1)[0]
            errors.append({'type': match[1][:100], 'message': redact_error(message)})
        elif re.match(r'^\s+at\s+[\w.$<>\[\] /()\\:@-]+', line):
            frames.append(redact_error(line.strip()))
    return {'errors': errors[-12:], 'frames': frames[-24:],
            'error_observed': bool(errors), 'excerpt_policy': 'technical_errors_v1'}


def process_failure_details(value):
    from .projection import exit_details
    if not isinstance(value, dict):
        return {}
    result = exit_details(value.get('exit_code'))
    execution=value.get('execution_error')
    if isinstance(execution,dict):
        projected={}
        for key in ('stage','category','code'):
            if isinstance(execution.get(key),str) and re.fullmatch('[a-z][a-z0-9_]{0,95}',execution[key]):projected[key]=execution[key]
        if isinstance(execution.get('fingerprint'),str) and re.fullmatch('[a-f0-9]{64}',execution['fingerprint']):projected['fingerprint']=execution['fingerprint']
        result['execution_error']={'schema':'edit-execution-error/2',**projected}
    dependency = dependency_details(value.get('dependency'))
    if dependency:
        result['dependency'] = dependency
    if isinstance(value.get('text_output'), dict):
        from ..local_text_protocol import output_facts
        result['text_output'] = output_facts(value['text_output'])
    for key in ('duration_ms', 'scene_index'):
        if type(value.get(key)) is int and value[key] >= 0:
            result[key] = value[key]
    if isinstance(value.get('action'), str) and value['action'] in {'segment', 'final', 'still', 'stills', 'validate', 'saved_project', 'setup_render'}:
        result['action'] = value['action']
    if isinstance(value.get('code'), str) and re.fullmatch(r'[a-z][a-z0-9_]{1,95}', value['code']):
        result['code'] = value['code']
    if isinstance(value.get('error_type'), str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]{0,99}', value['error_type']):
        result['error_type'] = value['error_type']
    # Re-project on export; never trust arbitrary fields added to a local JSON.
    detail = value.get('error', {})
    if isinstance(detail, dict):
        errors = detail.get('errors') if isinstance(detail.get('errors'), list) else []
        frames = detail.get('frames') if isinstance(detail.get('frames'), list) else []
        lines = [str(item.get('type', 'Error')) + ': ' + str(item.get('message', ''))
                 for item in errors[:12] if isinstance(item, dict)]
        lines += ['    at ' + str(item).removeprefix('at ') for item in frames[:24] if isinstance(item, str)]
        result['error'] = error_excerpt('\n'.join(lines))
    return result


def dependency_details(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    if value.get('category') in {'runtime_error', 'dependency_hash_mismatch', 'dependency_download_failed',
                                'dependency_certificate_failed', 'dependency_permission_failed', 'dependency_disk_full', 'dependency_cache_invalid',
                                'dependency_metadata_rejected', 'dependency_metadata_invalid', 'dependency_cache_failed'}:
        result['category'] = value['category']
    if type(value.get('retryable')) is bool:
        result['retryable'] = value['retryable']
    for key in ('expected_sha256', 'actual_sha256'):
        if isinstance(value.get(key), str) and re.fullmatch('[a-f0-9]{64}', value[key]):
            result[key] = value[key]
    for key in ('expected_bytes', 'received_bytes'):
        if type(value.get(key)) is int and 0 <= value[key] <= 1024 ** 3:
            result[key] = value[key]
    wheels = value.get('wheels')
    if isinstance(wheels, list):
        result['wheels'] = [item for item in wheels[:24] if isinstance(item, str)
                            and len(item) <= 200 and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+!-]*\.whl', item)]
    return result


def motion_diagnostics(value):
    """Re-project the task summary on export; never include parameters/guide/logs."""
    if not isinstance(value, dict):
        return {}
    result = {'schema': 1}
    for key in ('attempt_count', 'completed_count', 'recovery_count'):
        if type(value.get(key)) is int and 0 <= value[key] <= 10000:
            result[key] = value[key]
    result['dependency'] = dependency_details(value.get('dependency'))
    if isinstance(value.get('code'), str) and re.fullmatch('[a-z][a-z0-9_]{1,95}', value['code']):
        result['code'] = value['code']
    result['recoveries'] = []
    for history_key in ('failure_history','failure_evidence_revisions'):
        history=value.get(history_key,[])
        if not isinstance(history,list) or not history:continue
        indices=list(range(min(6,len(history))))+list(range(max(6,len(history)-6),len(history)))
        result[history_key+'_count']=len(history)
        result[history_key+'_truncated']=len(history)>12
        result[history_key]=[]
        for index in indices:
            row=history[index]
            if not isinstance(row,dict):continue
            item={'index':index,**process_failure_details(row)}
            if isinstance(row.get('step'),str) and re.fullmatch('[a-z_]{1,40}',row['step']):item['step']=row['step']
            result[history_key].append(item)
    for row in value.get('recoveries', [])[-12:] if isinstance(value.get('recoveries'), list) else []:
        if not isinstance(row, dict):
            continue
        projected = {'dependency': dependency_details(row.get('dependency'))}
        if row.get('status') in {'running', 'succeeded', 'failed'}:
            projected['status'] = row['status']
        for key in ('attempt', 'number', 'duration_ms'):
            if type(row.get(key)) is int and 0 <= row[key] <= (5400000 if key == 'duration_ms' else 10000):
                projected[key] = row[key]
        result['recoveries'].append(projected)
    return result
