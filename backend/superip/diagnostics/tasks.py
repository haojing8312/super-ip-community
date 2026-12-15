"""Observe committed task state through a transparent transaction adapter.

No triggers, SQL rewriting or payload logging. Unrecognized SQL is passed through
unchanged and is not guessed. Observation failures never fail the transaction.
"""
from __future__ import annotations

from collections import OrderedDict
import re

from .context import owner_key, request_id, task_trace
from .events import register_task

TABLES = {
    'jobs': 'library', 'media_jobs': 'media', 'video_download_jobs': 'download',
    'video_transcription_jobs': 'transcription', 'video_copy_runs': 'writing',
    'copy_review_runs': 'writing', 'learning_runs': 'learning', 'creation_writing_runs': 'writing',
    'content_prepare_runs': 'preparation',
    'production_jobs': 'production', 'production_runs': 'workflow', 'production_edit_batches': 'editing',
    'ai_edit_effect_jobs': 'editing', 'ai_edit_effect_batches': 'editing', 'ai_edit_jobs': 'editing',
    'ai_edit_alignment_jobs': 'transcription', 'ai_edit_breath_jobs': 'editing',
    'ai_edit_talkcraft_runs': 'editing', 'voice_synthesis_jobs': 'voice',
    'avatar_scene_batches': 'avatar', 'production_cover_batches': 'cover',
    'preparation_speech_jobs': 'speech', 'publish_preparation_jobs': 'publishing',
    'publishing_batches': 'publishing', 'remix_jobs': 'remix', 'remix_generation_batches': 'remix',
    'remix_narrations': 'remix',
    'material_analysis_jobs': 'materials',
    'cs_native_runs': 'customer', 'cs_import_runs': 'customer', 'cs_reply_runs': 'customer',
    'cloud_media_remote_jobs': 'cloud',
}


def _bindings(sql, args):
    """Recognize only scalar positional binds in simple internal DML."""
    if not isinstance(args, (tuple, list)):
        return None
    insert = re.match(r'^\s*INSERT(?:\s+OR\s+\w+)?\s+INTO\s+(\w+)\s*\(([^()]+)\)\s*VALUES\s*\(([^()]+)\)', sql, re.I)
    if insert:
        table, columns, expressions = insert.groups()
        columns, expressions = columns.split(','), expressions.split(',')
        if len(columns) != len(expressions):
            return None
        result, index = {}, 0
        for column, expression in zip(columns, expressions):
            if expression.strip() == '?':
                if index >= len(args):
                    return None
                result[column.strip().lower()] = args[index]; index += 1
            elif '?' in expression:
                return None
        return table.lower(), result
    update = re.match(r'^\s*UPDATE\s+(\w+)\s+SET\s+(.+?)\s+WHERE\s+(.+?)(?:\s+RETURNING\b.*)?$', sql, re.I | re.S)
    if update:
        table, assignments, where = update.groups()
        # No quoted question marks, subqueries, OR, IN or expression binding guesses.
        if re.search(r"[;'\"]|\b(?:OR|IN|SELECT)\b", assignments + where, re.I):
            return None
        result = {}
        index = assignments.count('?')
        for clause in re.split(r'\s+AND\s+', where, flags=re.I):
            match = re.fullmatch(r'\s*(\w+)\s*=\s*\?\s*', clause)
            if match is None or index >= len(args):
                return None
            result[match[1].lower()] = args[index]; index += 1
        return table.lower(), result
    return None


class TaskObserver:
    def __init__(self, db, log):
        self.db, self.log = db, log
        self.columns = {}
        self.pending = OrderedDict()

    def _read(self, table, identifier, owner=None):
        columns = self.columns.get(table)
        if columns is None:
            columns = {r[1] for r in self.db.execute(f'PRAGMA table_info({table})')}
            if columns:
                self.columns[table] = columns
        key = 'remote_job_id' if table == 'cloud_media_remote_jobs' else 'id'
        account = next((c for c in ('user_id', 'owner', 'user_key') if c in columns), None)
        if key not in columns or (account is None and table != 'jobs'):
            return None
        def extract(field):
            if 'value' not in columns:
                return 'NULL'
            if field == 'stage':
                return "CASE WHEN json_valid(value) THEN CASE WHEN json_type(value,'$.stage')='text' THEN json_extract(value,'$.stage') END END"
            return f"CASE WHEN json_valid(value) THEN json_extract(value,'$.{field}') ELSE NULL END"
        status = 'status' if 'status' in columns else extract('status')
        if table in {'production_edit_batches', 'ai_edit_effect_batches'}:
            status = extract('_submission_status')
        account_expr = account or '(SELECT user_id FROM workspaces WHERE workspaces.id=jobs.workspace_id)'
        query = f'SELECT {account_expr}, {status}, {extract("stage")}, {extract("parent_task_id")}, {extract("business_number")}, {extract("request_id")}, {extract("project_id")}, {extract("source_job_id")} FROM {table} WHERE {key}=?'
        args = [identifier]
        if table == 'cloud_media_remote_jobs':
            if owner is None:
                return None
            query += ' AND user_key=?'; args.append(owner)
        row = self.db.execute(query, args).fetchone()
        if row is None:
            return None
        return tuple(row)

    def before(self, sql, args):
        try:
            parsed = _bindings(sql, args)
            if parsed is None and isinstance(args, (tuple, list)):
                insert = re.fullmatch(r'\s*INSERT\s+INTO\s+(\w+)\s+VALUES\s*\(([?,\s]+)\)\s*', sql, re.I)
                if insert and insert[1].lower() in TABLES and all(x.strip() == '?' for x in insert[2].split(',')):
                    table = insert[1].lower()
                    columns = [row[1] for row in self.db.execute(f'PRAGMA table_info({table})')]
                    if len(columns) == len(args) == len(insert[2].split(',')):
                        parsed = (table, dict(zip(columns, args)))
            if not parsed or parsed[0] not in TABLES:
                return
            table, binds = parsed
            identifier = binds.get('remote_job_id' if table == 'cloud_media_remote_jobs' else 'id')
            if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identifier):
                return
            owner = binds.get('user_key') if table == 'cloud_media_remote_jobs' else None
            key = (table, identifier, owner)
            if key not in self.pending and len(self.pending) < 512:
                self.pending[key] = self._read(table, identifier, owner)
        except Exception:
            pass

    def committed(self):
        pending, self.pending = self.pending, OrderedDict()
        for (table, identifier, owner), before in pending.items():
            try:
                after = self._read(table, identifier, owner)
                if after is None or after == before or after[0] is None:
                    continue
                account, status, stage, parent, number, business_request, project, source = after
                from .submission import request_hash
                if before is not None and after[1:3] == before[1:3]:
                    continue
                fields = {'component': TABLES[table], 'table': table, 'task_id': identifier,
                    'execution_id': identifier, 'status': status, 'stage': stage, 'parent_task_id': parent,
                    'business_number': number, 'visibility': 'member', 'owner_key': owner_key(account),
                    'trace_id': task_trace(account, table, identifier), 'parent_request_id': request_id.get(),
                    'project_id': project, 'source_job_id': source, 'business_request_hash': request_hash(business_request)}
                register_task(self.log.root.parent, identifier, fields)
                self.log.record('task_created' if before is None else 'task_transition', **fields)
            except Exception:
                continue

    def rollback(self):
        self.pending.clear()


class ObservedConnection:
    def __init__(self, db, observer):
        self._db, self._observer = db, observer

    def execute(self, sql, args=()):
        try:
            self._observer.before(sql, args)
        except Exception:
            pass
        return self._db.execute(sql, args)

    def executemany(self, sql, rows):
        def observed():
            for args in rows:
                try:
                    self._observer.before(sql, args)
                except Exception:
                    pass
                yield args
        return self._db.executemany(sql, observed())

    def __getattr__(self, name):
        return getattr(self._db, name)
