"""Prioritize causes and submission lifecycle before routine read timing."""


def priority(row):
    event = row.get('event', '')
    if event in {'task_created', 'edit_batch_rejected', 'edit_batch_created'}:
        return 5
    if row.get('severity') in {'error', 'critical'} or event in {
        'exception_frame', 'api_error', 'account_transport_error', 'account_deadline_exceeded',
        'diagnostic_history_gap', 'diagnostic_source_gap'}:
        return 4
    if event in {'task_transition', 'process_started', 'process_finished'}:
        return 3
    if event == 'api_request' and row.get('method') in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        return 3
    return 0 if event == 'read_timing' else 1


def select(events, limit, task_ids=()):
    targets = set(task_ids or ())
    ranked = sorted(range(len(events)), key=lambda i: (priority(events[i]),
        events[i].get('task_id') in targets or events[i].get('parent_task_id') in targets, i))
    chosen = set(ranked[-limit:])
    return [row for i, row in enumerate(events) if i in chosen], sum(
        priority(row) >= 3 for i, row in enumerate(events) if i not in chosen)
