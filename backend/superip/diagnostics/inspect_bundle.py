"""Bounded offline validation. Never extract, execute or echo archive content."""
from __future__ import annotations

from collections import Counter
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

LIMIT = 34 * 1024**2


class InspectionError(ValueError):
    pass


def _task_exit_codes(documents):
    """Read fixed records already in the verified ZIP; never follow archive_path."""
    for name, value in documents.items():
        if not isinstance(value, dict):
            continue
        if re.fullmatch(r'tasks/(?:recent/[0-9]+/)?task-diagnostics\.json', name):
            records = value.get('files', [])
        elif re.fullmatch(r'tasks/(?:recent/[0-9]+/)?files/[0-9]{1,2}\.json', name):
            records = [value]
        else:
            continue
        for record in records[:40] if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            filename = record.get('name')
            if not isinstance(filename, str) or filename.rsplit('/', 1)[-1] != 'task-failure.json':
                continue
            detail = record.get('details')
            chain = detail.get('exceptions', []) if isinstance(detail, dict) else []
            for exception in chain[:5] if isinstance(chain, list) else []:
                code = exception.get('exit_code') if isinstance(exception, dict) else None
                if type(code) is int and -(2**31) <= code < 2**32:
                    yield code


def _inspect_task_packet(archive, symbols):
    if archive.getinfo('task-files.json').file_size > 64*1024**2 or archive.getinfo('diagnostics.zip').file_size > LIMIT:
        raise InspectionError('index_size')
    index=json.loads(archive.read('task-files.json'))
    technical=inspect_bundle(archive.read('diagnostics.zip'),symbols=symbols,_allow_task_packet=False)
    if (index.get('schema') not in {1,2} or index.get('report_id')!=technical['report_id'] or
            technical['scope'] not in {'account','owned_task'} or index.get('status') not in {'complete','incomplete'}):
        raise InspectionError('report_identity')
    listed={'task-files.json','diagnostics.zip'}
    if '说明.txt' in archive.namelist():
        if archive.getinfo('说明.txt').file_size>65536:
            raise InspectionError('index_size')
        archive.read('说明.txt')
        listed.add('说明.txt')
    fixed_count=len(listed)
    gaps=[]
    history=index.get('retained_history') if index['schema']==2 else None
    history_count=0
    if index['schema'] == 2:
        scopes = ({'authenticated-task-retained-store'} if technical['scope'] == 'owned_task'
                  else {'authenticated-owner-retained-store', 'authenticated-task-retained-store'})
        if (not isinstance(history, dict) or history.get('schema') != 1 or history.get('scope') not in scopes
                or history.get('status') not in {'complete', 'incomplete'} or not isinstance(history.get('gaps'), list)):
            raise InspectionError('history_identity')
        gap_count = history.get('gap_count')
        if (type(gap_count) is not int or gap_count < len(history['gaps'])
                or bool(gap_count) != (history['status'] == 'incomplete')):
            raise InspectionError('history_coverage')
        parts = history.get('parts')
        if not isinstance(parts, list) or len(parts) != 2:
            raise InspectionError('history_identity')
        for row in parts:
            if not isinstance(row, dict):
                raise InspectionError('history_members')
            name = row.get('path')
            if name not in ('technical-history/events.jsonl', 'technical-history/debug.jsonl') or name in listed:
                raise InspectionError('history_members')
            info = archive.getinfo(name)
            if (type(row.get('records')) is not int or row['records'] < 0 or type(row.get('bytes')) is not int
                    or info.file_size != row['bytes'] or info.flag_bits & 1 or stat.S_ISLNK(info.external_attr >> 16)
                    or info.is_dir()):
                raise InspectionError('history_members')
            digest = hashlib.sha256()
            lines = 0
            with archive.open(info) as stream:
                for block in iter(lambda: stream.read(1024**2), b''):
                    digest.update(block)
                    lines += block.count(b'\n')
            if digest.hexdigest() != row.get('sha256') or lines != row['records']:
                raise InspectionError('history_digest')
            listed.add(name)
            history_count += lines
    for task in index['tasks']:
        if task.get('scope') not in {'production','ai-edit'} or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',task.get('id','')):
            raise InspectionError('task_identity')
        gaps.extend({'task_id':task['id'],'status':g['reason']} for g in task['gaps'])
        for row in task['files']:
            path=row['path']
            if not isinstance(path,str) or any(x in {'','.','..'} for x in path.split('/')) or '\\' in path or ':' in path:
                raise InspectionError('unsafe_member')
            name='tasks/'+task['scope']+'/'+task['id']+'/'+path
            info=archive.getinfo(name)
            if (name in listed or info.file_size!=row['bytes'] or info.flag_bits & 1 or
                    stat.S_ISLNK(info.external_attr >> 16) or info.is_dir()):
                raise InspectionError('manifest_members')
            listed.add(name)
            with archive.open(info) as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest()!=row['sha256']:
                    raise InspectionError('digest_mismatch')
    if len(listed)!=len(archive.infolist()) or set(archive.namelist())!=listed:
        raise InspectionError('manifest_members')
    partial=technical['partial'] or bool(gaps) or bool(history and history['status']!='complete')
    if partial!=(index['status']=='incomplete'):
        raise InspectionError('evidence_coverage_mismatch')
    return {**technical,'partial':partial,'evidence_status':index['status'],
            'task_files':len(listed)-fixed_count-(2 if history else 0),
            'raw_task_files_status':'incomplete' if gaps else 'complete',
            'retained_history_status':history['status'] if history else 'not_collected_by_this_version',
            'retained_history_records':history_count,
            'retained_history_gap_count':history['gap_count'] if history else 0,
            'evidence_gaps':technical.get('evidence_gaps',[])+gaps+(history.get('gaps',[]) if history else [])}


def inspect_bundle(path, *, symbols=None, _allow_task_packet=True):
    try:
        source = io.BytesIO(path) if isinstance(path, bytes) else Path(path)
        size = len(path) if isinstance(path, bytes) else source.stat().st_size
        with zipfile.ZipFile(source) as archive:
            if _allow_task_packet and 'task-files.json' in archive.namelist():
                return _inspect_task_packet(archive,symbols)
            if size > LIMIT:
                raise InspectionError('archive_size')
            members = archive.infolist()
            names = [item.filename for item in members]
            if len(names) > 512 or len(set(names)) != len(names):
                raise InspectionError('members')
            total = 0
            for item in members:
                name = item.filename
                if (not name or '\\' in name or ':' in name or name.startswith('/')
                        or any(part in {'..', '.'} for part in name.split('/'))
                        or PurePosixPath(name).is_absolute() or item.is_dir()
                        or stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1
                        or item.file_size > 1024**2 + 65536):
                    raise InspectionError('unsafe_member')
                total += item.file_size
                if total > LIMIT:
                    raise InspectionError('expanded_size')
            if not {'说明.txt', 'manifest.json', 'summary.json', 'environment.json'} <= set(names):
                raise InspectionError('required_members')
            contents = {name: archive.read(name) for name in names}  # CRC checked by read.
        manifest = json.loads(contents['manifest.json'])
        summary = json.loads(contents['summary.json'])
        if manifest.get('schema') != 1 or manifest.get('collector_version') not in {1, 2, 3, 4, 5}:
            raise InspectionError('unsupported_schema')
        report_id = manifest.get('report_id')
        if not isinstance(report_id, str) or not re.fullmatch('[a-f0-9]{32}', report_id) or summary.get('report_id') != report_id:
            raise InspectionError('report_identity')
        if manifest.get('version') != summary.get('version'):
            raise InspectionError('version_mismatch')
        entries = manifest.get('files')
        if not isinstance(entries, list) or len(entries) > 510:
            raise InspectionError('manifest_files')
        listed = [entry['name'] for entry in entries]
        if len(set(listed)) != len(listed) or set(listed) != set(names) - {'manifest.json', '说明.txt'}:
            raise InspectionError('manifest_members')
        for entry in entries:
            raw = contents[entry['name']]
            if len(raw) != entry.get('bytes') or hashlib.sha256(raw).hexdigest() != entry.get('sha256'):
                raise InspectionError('digest_mismatch')
        scope = summary.get('scope')
        if scope not in {'machine', 'owned_task', 'account'}:
            raise InspectionError('scope')
        documents = {name: json.loads(raw) for name, raw in contents.items() if name.endswith('.json') and name != 'manifest.json'}
        if manifest.get('collector_version') in {4, 5}:
            coverage = documents.get('evidence-coverage.json')
            if not isinstance(coverage, dict) or coverage.get('status') not in {'complete', 'incomplete'}:
                raise InspectionError('evidence_coverage_missing')
            if coverage['status'] != manifest.get('evidence_status') or coverage['status'] != summary.get('evidence_status'):
                raise InspectionError('evidence_coverage_mismatch')
            if (coverage['status'] == 'complete') != (coverage.get('gaps') == []):
                raise InspectionError('evidence_coverage_mismatch')
            # A reference is not evidence until the referenced JSON is present
            # and has passed the same manifest/hash checks above.
            for name, value in documents.items():
                if name.startswith('tasks/') and name.endswith('/task-diagnostics.json') and isinstance(value, dict) and value.get('files_split'):
                    for field in ('files', 'agent_executions', 'tool_executions', 'artifacts', 'stage_events'):
                        for item in value.get(field, []):
                            if item.get('archive_status') == 'included' and item.get('archive_path') not in documents:
                                raise InspectionError('missing_evidence_reference')
            catalog=documents.get('tasks/catalog.json')
            if isinstance(catalog,dict):
                for part in catalog.get('parts',[]):
                    if not isinstance(part,str) or not re.fullmatch(r'tasks/catalog/[0-9]+\.json',part) or part not in documents:
                        raise InspectionError('missing_evidence_reference')
        from .event_schema import clean
        timeline = documents.get('timeline.json', {}).get('events', [])
        critical_names = {name for name in documents if re.fullmatch(r'timeline-critical/[0-9]+\.json', name)}
        index = documents.get('timeline-index.json', {})
        references = index.get('parts', []) if isinstance(index, dict) else None
        if not isinstance(references, list) or any(not isinstance(part, dict) for part in references):
            raise InspectionError('missing_evidence_reference')
        if {part.get('archive_path') for part in references} != critical_names:
            raise InspectionError('missing_evidence_reference')
        for part in references:
            records = documents[part['archive_path']].get('events')
            if not isinstance(records, list) or len(records) != part.get('events'):
                raise InspectionError('missing_evidence_reference')
            timeline = timeline + records
        browser = documents.get('timeline.json', {}).get('browser_events', [])
        detailed = documents.get('detailed-events.json', {}).get('events', [])
        if not isinstance(timeline, list) or not isinstance(detailed, list) or not isinstance(browser, list):
            raise InspectionError('timeline')
        events = []
        for entry in timeline + detailed + browser:
            if not isinstance(entry, dict):
                raise InspectionError('event')
            if scope == 'machine' and (entry.get('visibility') == 'member' or entry.get('task_id') or entry.get('owner_key')):
                raise InspectionError('scope_mismatch')
            events.append(clean(entry))
        if scope == 'machine' and any(name.startswith(('tasks/', 'executions/')) for name in names):
            raise InspectionError('scope_mismatch')
        clusters = Counter()
        for entry in events:
            if entry.get('severity') in {'warning', 'error', 'critical'}:
                # Only allowlisted code identifiers can appear in analysis output.
                key = tuple(entry.get(k, 'unknown') for k in ('event', 'component', 'operation', 'code', 'error_type'))
                clusters[key] += 1
        failures = []
        # Observe native exit codes, without inferring a defective DLL/CPU/driver.
        codes = [event.get('exit_code') for event in events]
        # Older clients can have a self-test result without the newer event
        # timeline. Inspect those fixed projected sources as observed evidence.
        for value in (summary.get('speech_failure'), documents.get('components/speech.json')):
            if isinstance(value, dict):
                codes.append(value.get('exit_code'))
        for name, value in documents.items():
            if name.startswith('processes/') and isinstance(value, dict):
                codes.append(value.get('exit_code'))
                details = value.get('exit')
                if isinstance(details, dict):
                    codes.append(details.get('unsigned'))
        if scope in {'owned_task', 'account'}:
            codes.extend(_task_exit_codes(documents))
        if any(type(code) is int and code & 0xffffffff == 0xc0000005 for code in codes):
            failures.append({'rule': 'native_access_violation', 'certainty': 'observed',
                             'meaning': '检测到原生访问冲突；故障模块与根因仍需进一步证据。'})
        if any(e.get('operation') in {'RenderProcessUnresponsive', 'unresponsive'} for e in events):
            failures.append({'rule': 'native_unresponsive', 'certainty': 'observed', 'meaning': '记录到窗口无响应，不等同于进程崩溃。'})
        missing = Counter()
        for source in manifest.get('sources', []):
            state = source.get('status')
            if state in {'missing', 'unreadable', 'unsafe_path', 'truncated', 'unsupported', 'timeout', 'expired', 'invalid_format'}:
                missing[state] += 1
        result = {'valid': True, 'integrity_only_not_authenticity': True, 'rules_version': 1,
            'report_id': report_id, 'scope': scope, 'member_count': len(names), 'expanded_bytes': total,
            'partial': manifest.get('partial') is True, 'source_states': dict(missing),
            'event_count': len(events), 'findings': failures, 'root_cause': 'unknown',
            'clusters': [{'event': k[0], 'component': k[1], 'operation': k[2], 'code': k[3], 'error_type': k[4], 'count': n}
                         for k, n in clusters.most_common(32)]}
        if manifest.get('collector_version') in {4, 5}:
            result['evidence_status'] = documents['evidence-coverage.json']['status']
            result['evidence_gaps'] = documents['evidence-coverage.json']['gaps']
        if symbols is not None:
            from .symbols import resolve_locations
            result['private_symbols'] = resolve_locations(symbols, manifest.get('version'), events)
        return result
    except InspectionError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, RecursionError, zipfile.BadZipFile, NotImplementedError):
        raise InspectionError('invalid_archive') from None
