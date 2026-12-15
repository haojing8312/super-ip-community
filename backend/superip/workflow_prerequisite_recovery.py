"""Missing prerequisites are not evidence that approved content changed."""


def legacy_missing_prerequisite(run):
    """Recognize the old classification only; resuming still revalidates inputs.

    No record is migrated or resumed by this predicate. Cancelled runs and
    explicit content/version changes retain their terminal protection.
    """
    current = next((part for part in run.get('steps', []) if part.get('kind') == run.get('stage')), {})
    return (run.get('schema_version') == 2 and run.get('status') == 'stale'
            and run.get('control_mode', 'automatic') != 'manual'
            and run.get('stage') in {'edit', 'cover'}
            and current.get('status') in {'pending', 'failed', 'interrupted'}
            and (run.get('error') or {}).get('code') == 'not_found'
            and bool(run.get('_source_ready')) and isinstance(run.get('_creation'), dict) and bool(run['_creation']))
