"""Task evidence contract: artifacts, AI executions and explicit collection gaps."""
from __future__ import annotations

import json
from pathlib import Path
import re

from .agent_evidence import project_snapshot, read_agent_stream, read_agent_document
from .safe_io import read_json, read_tail, safe_path

ARTIFACTS = ('project/docs/SHOTBOOK.md', 'project/render-plan.json', 'project/src/Film.tsx',
             'studio-result.json', 'studio-last-good.json', 'out/final.mp4','edit-host-state.json')
STREAM = re.compile(r'(?:studio-agent(?:-\d+)?|planner-\d+)\.jsonl\Z')
SNAPSHOT = re.compile(r'agent-evidence-[a-f0-9]{32}\.json\Z')
TOOL_SNAPSHOT = re.compile(r'tool-evidence-[a-f0-9]{32}\.json\Z')
STAGES = {'preflight', 'transcript', 'alignment', 'tools', 'storyboard', 'project', 'preview', 'review', 'full_render', 'qa'}


def artifact_inventory(root, directory):
    result = []
    for name in ARTIFACTS:
        path = directory / name
        row = {'name': name}
        if not safe_path(root, path):
            row['status'] = 'unsafe_path'
        else:
            try:
                stat = path.stat()
                row.update(status='present' if path.is_file() else 'not_file', bytes=stat.st_size)
            except FileNotFoundError:
                row['status'] = 'missing'
            except OSError:
                row['status'] = 'unreadable'
        result.append(row)
    return result


def incomplete_message(directory):
    artifacts = {row['name']: row for row in artifact_inventory(directory, directory)}
    story = artifacts['project/docs/SHOTBOOK.md']
    if story['status'] == 'present' and story.get('bytes', 0) > 0:
        return '剪辑尚未完成，已保存分镜，可查看故障资料并从原任务重新剪辑。'
    if any(row['status'] == 'present' for name, row in artifacts.items() if name.startswith('project/')):
        return '剪辑尚未完成，分镜尚未生成，已有工程文件保留，可从原任务重新剪辑。'
    return '剪辑尚未完成，未生成可用分镜和成片，可查看故障资料后重新剪辑。'


def collect_task_evidence(root, directory, bases, *, failed=False):
    executions, tools, artifacts, sources, stages, host_phases = [], [], [], [], [], []
    requirements = []
    legacy_budget = 128 * 1024**2
    review_bases = [base/'studio-reviews'/f'pass-{i}' for base in bases for i in range(1,4)
                    if safe_path(root, base/'studio-reviews'/f'pass-{i}') and (base/'studio-reviews'/f'pass-{i}').is_dir()]
    bases = [*bases, *review_bases]
    for base in bases:
        prefix = base.relative_to(directory).as_posix()
        prefix = '' if prefix == '.' else prefix + '/'
        artifacts.append({'directory': prefix or '.', 'files': artifact_inventory(root, base)})
        host,host_info=read_json(root,base/'edit-host-state.json',1024**2)
        if isinstance(host,dict) and host.get('schema')=='edit-host-execution/1':
            allowed={'preparation','components','source_preparation','template_preparation','presenter_preparation',
                     'planning_contract','media_preparation','speech_timing','derived_materials','timing_paths',
                     'authoring','render','check','acceptance','stills','native_preparation','mix','segment_coordination'}
            history=host.get('history',[])
            safe=[]
            for row in history[-128:] if isinstance(history,list) else []:
                if not isinstance(row,dict) or not isinstance(row.get('phase'),str) or row['phase'] not in allowed:continue
                entry={k:row[k] for k in ('phase','status','started_at','finished_at') if k in row and
                       (k=='phase' or k=='status' and isinstance(row[k],str) and row[k] in {'running','failed','interrupted','cancelled','succeeded'} or k.endswith('_at') and type(row[k]) in (int,float))}
                failure=row.get('failure',{})
                if isinstance(failure,dict):
                    entry['failure']={k:v for k,v in failure.items() if k in {'code','category','fingerprint'} and isinstance(v,str) and re.fullmatch('[a-z0-9_]{1,100}',v)}
                safe.append(entry)
            active=host.get('active')
            host_phases.append({'directory':prefix or '.','phases':safe,'active':active if isinstance(active,str) and active in allowed else None})
            sources.append({'source':prefix+'edit-host-state.json',**host_info,'required':False})
        try:
            if not safe_path(root, base):
                sources.append({'source': prefix or '.', 'status': 'unsafe_path', 'required': True})
                continue
            paths = sorted((p for p in base.iterdir() if SNAPSHOT.fullmatch(p.name) or STREAM.fullmatch(p.name) or TOOL_SNAPSHOT.fullmatch(p.name)), key=lambda p: p.name)
        except OSError:
            sources.append({'source': prefix or '.', 'status': 'unreadable', 'required': failed})
            continue
        # Structured capture is authoritative; old raw streams are a read-only
        # compatibility source, never required from a user as a separate file.
        snapshots = [p for p in paths if SNAPSHOT.fullmatch(p.name)]
        tool_paths = [p for p in paths if TOOL_SNAPSHOT.fullmatch(p.name)]
        paths = (snapshots or [p for p in paths if STREAM.fullmatch(p.name)]) + tool_paths
        if not snapshots and base.parent.name == 'studio-reviews' and (base/'stdout.json').is_file():
            paths.append(base/'stdout.json')
        if len(paths) > 96:
            sources.append({'source': prefix + 'agent_executions', 'status': 'truncated', 'required': True,
                            'omitted': len(paths)-96})
        count = 0
        for path in paths[:96]:
            is_tool = bool(TOOL_SNAPSHOT.fullmatch(path.name))
            if SNAPSHOT.fullmatch(path.name) or is_tool:
                value, info = read_json(root, path, 1024**2)
                evidence = project_snapshot(value)
                if value is not None and evidence is None:
                    info['status'] = 'invalid_format'
            elif path.name == 'stdout.json':
                evidence, info = read_agent_document(root, path)
            else:
                evidence, info = read_agent_stream(root, path, tools_expected=path.name.startswith('studio-agent'),
                                                  max_bytes=min(64*1024**2, legacy_budget))
                legacy_budget -= info.get('read_bytes', 0)
            sources.append({'source': prefix + path.name, **info, 'required': True})
            if evidence is not None:
                (tools if is_tool else executions).append({'source': prefix + path.name, 'evidence': evidence})
                count += int(not is_tool)
                if evidence.get('parse_errors') or evidence.get('write_pending', evidence.get('write_failures', 0)) or evidence.get('omitted_errors') or evidence.get('source_truncated'):
                    sources.append({'source': prefix + path.name, 'status': 'capture_incomplete', 'required': True,
                                    'parse_errors': evidence.get('parse_errors', 0), 'write_failures': evidence.get('write_failures', 0),
                                    'omitted_errors': evidence.get('omitted_errors', 0)})
        recovery, recovery_info = read_json(root, base / 'studio-recovery.json')
        attempts = recovery.get('attempts', []) if isinstance(recovery, dict) else []
        expected = len(attempts) if isinstance(attempts, list) else 0
        failure, _ = read_json(root, base / 'task-failure.json')
        chain = failure.get('exceptions', []) if isinstance(failure, dict) else []
        if any(isinstance(e, dict) and e.get('code') in {'studio_incomplete', 'model_timeout', 'agent_connection_lost'} for e in chain):
            expected = max(expected, 1)
        if expected:
            requirements.append({'kind': 'agent_executions', 'directory': prefix or '.', 'expected': expected,
                                 'observed': count, 'status': 'collected' if count >= expected else 'missing'})
        raw, info = read_tail(root, base / 'studio-events.jsonl')
        if raw is not None:
            seen = []
            invalid = 0
            for line in raw.splitlines():
                try:
                    row = json.loads(line)
                    stage = row.get('stage') if isinstance(row, dict) else None
                    if isinstance(stage, str) and stage in STAGES:
                        item = {'stage': stage}
                        if type(row.get('at')) in (int, float):
                            item['at'] = row['at']
                        seen.append(item)
                except (ValueError, UnicodeError):
                    invalid += 1
            stages.append({'directory': prefix or '.', 'events': seen[-256:], 'invalid_records': invalid})
            sources.append({'source': prefix + 'studio-events.jsonl', **info, 'required': False})
    return {'agent_executions': executions, 'tool_executions': tools, 'artifacts': artifacts, 'stage_events': stages,'host_execution':host_phases,
            'evidence_collection': sources, 'evidence_requirements': requirements}


def assess_task(report):
    """Semantic coverage, independent of ZIP integrity and optional history tails."""
    gaps = []
    task = report.get('task') if isinstance(report.get('task'), dict) else {}
    if not report.get('directory_available'):
        gaps.append({'source': 'task_directory', 'status': 'missing'})
    files = report.get('files', [])
    failure = [r for r in files if isinstance(r, dict) and str(r.get('name', '')).endswith('task-failure.json')
               and r.get('status') == 'read' and r.get('details', {}).get('exceptions')]
    if task.get('status') in {'failed', 'interrupted'} and not failure:
        gaps.append({'source': 'task_failure', 'status': 'not_recorded'})
    for row in report.get('evidence_requirements', []):
        if row.get('status') != 'collected':
            gaps.append({'source': row.get('directory', '.') + ':' + row.get('kind', 'evidence'), 'status': row['status']})
    for row in report.get('evidence_collection', []):
        if row.get('required') and row.get('status') != 'collected':
            gaps.append({'source': row['source'], 'status': row['status']})
    if report.get('collection', {}).get('files_omitted'):
        gaps.append({'source': 'task_files', 'status': 'budget_omitted'})
    if report.get('segment_collection', {}).get('status') in {'truncated', 'unreadable', 'invalid_format', 'unsafe_path'}:
        gaps.append({'source': 'segment_manifest', 'status': report['segment_collection']['status']})
    return {'schema': 1, 'contract': 'task_failure_v1', 'status': 'incomplete' if gaps else 'complete',
            'gaps': gaps, 'raw_transcripts_included': False}
