"""Validate agent-owned session IDs before a bounded same-task continuation."""
import uuid


def session_id(value):
    if not isinstance(value, str) or len(value) != 36:
        return None
    try:
        canonical = str(uuid.UUID(value))
        return canonical if canonical == value.lower() else None
    except ValueError:
        return None
