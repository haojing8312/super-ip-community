"""Member-scoped visible model output, separate from validated business results."""
import json


def retain_output(store, table, user, identifier, text, *, only_if_empty=False):
    if table not in {'learning_runs', 'copy_review_runs', 'production_jobs', 'publish_preparation_jobs'}:
        raise ValueError('Unsupported model result owner')
    if not isinstance(text, str) or not text:
        return
    with store.transaction() as db:
        row = db.execute(f'SELECT value FROM {table} WHERE id=? AND user_id=?', (identifier, user)).fetchone()
        if not row:
            return
        value = json.loads(row['value'])
        if only_if_empty and value.get('raw_output'):
            return
        value['raw_output'] = text[:30000]
        value['raw_output_truncated'] = len(text) > 30000
        db.execute(f'UPDATE {table} SET value=? WHERE id=? AND user_id=?',
                   (json.dumps(value, ensure_ascii=False), identifier, user))


def retain_agent_event(store, table, user, identifier, event, submit_tool):
    """Capture visible report submissions, never reasoning or tool credentials."""
    if event.get('type') == 'assistant':
        for block in event.get('message', {}).get('content', []):
            if block.get('type') == 'tool_use' and str(block.get('name', '')).split('__')[-1] == submit_tool:
                payload = block.get('input')
                if isinstance(payload, dict) and isinstance(payload.get('result'), dict):
                    retain_output(store, table, user, identifier, json.dumps(payload['result'], ensure_ascii=False, indent=2))
    elif event.get('type') == 'result' and isinstance(event.get('result'), str):
        retain_output(store, table, user, identifier, event['result'], only_if_empty=True)
