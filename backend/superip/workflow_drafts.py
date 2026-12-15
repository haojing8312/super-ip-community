"""Reserve a workflow identity without starting work or touching prior projects."""
import json
from uuid import uuid4

from .business_number_store import assign_number
from .creator import RequestId, timestamp
from .ip_profile import StrictInput


class DraftCreate(StrictInput):
    request_id: RequestId


def initialize(db):
    db.execute('CREATE TABLE IF NOT EXISTS workflow_setup_drafts ('
               'id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_id TEXT NOT NULL, '
               'value TEXT NOT NULL, UNIQUE(user_id,request_id))')


def reserve(service, user, request_id):
    service.initialize()
    with service.store.transaction() as db:
        db.execute('BEGIN IMMEDIATE')
        initialize(db)
        row = db.execute('SELECT value FROM workflow_setup_drafts WHERE user_id=? AND request_id=?',
                         (user, request_id)).fetchone()
        if row:
            return json.loads(row[0])
        value = {'id': str(uuid4()), 'created_at': timestamp()}
        # Reserve directly in the final run's number registry. No production run,
        # project, model call, fee authorization or media job is created here.
        assign_number(db, 'production_runs', user, value)
        db.execute('INSERT INTO workflow_setup_drafts VALUES(?,?,?,?)',
                   (value['id'], user, request_id, json.dumps(value)))
        return value


def require_available(db, user, identifier, error):
    initialize(db)
    row = db.execute('SELECT value FROM workflow_setup_drafts WHERE id=? AND user_id=?',
                     (identifier, user)).fetchone()
    if not row:
        raise error(404, 'workflow_draft_not_found', '找不到本次新任务，请重新打开草稿记录。')
    if db.execute('SELECT 1 FROM production_runs WHERE id=?', (identifier,)).fetchone():
        raise error(409, 'workflow_draft_submitted', '这份草稿已开始制作，请从任务记录继续原任务。')
    return json.loads(row[0])
