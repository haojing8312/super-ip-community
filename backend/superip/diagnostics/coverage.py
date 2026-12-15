"""Diagnostic sufficiency is not ZIP integrity or an unbounded log archive."""
from __future__ import annotations


def coverage_report(*, task_reports=(), sources=(), write_health=None, scope='machine'):
    requirements, gaps = [], []
    from .task_evidence import assess_task
    for report in task_reports:
        result = assess_task(report)
        task = report.get('task', {})
        requirements.append({'kind': 'task_failure', 'task_id': task.get('id'),
                             'business_number': task.get('business_number'), 'status': result['status']})
        gaps.extend({'task_id': task.get('id'), **gap} for gap in result['gaps'])
    for source in sources:
        # Normal history clipping is explicitly separate from missing evidence.
        if source.get('required') and source.get('status') != 'collected':
            if source.get('source') in {'timeline_projection', 'technical_events', 'incident_history'} and source.get('status') == 'truncated':
                continue
            gaps.append({'source': source['source'], 'status': source['status'],
                         **({'reason': source['reason']} if source.get('reason') else {})})
    health = write_health or {}
    if health.get('dropped_count'):
        gaps.append({'source': 'diagnostic_writer', 'status': 'events_dropped', 'count': health['dropped_count']})
    return {'schema': 1, 'contract': 'diagnostic_evidence_v1', 'scope': scope,
            'status': 'incomplete' if gaps else 'complete', 'requirements': requirements, 'gaps': gaps,
            'history_limited': any(s.get('status') == 'truncated' for s in sources),
            'root_cause_confirmed': False,
            'meaning': 'Coverage of available execution evidence; not a root-cause verdict.'}
