"""Read-only owner inventory. A task hint never requires choosing the right type."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3

from .safe_io import safe_path
TASK_ADAPTERS = (('production_jobs', 'production', 'production'),
                 ('ai_edit_effect_jobs', 'ai_edit_effects', 'ai-edit'))
WINDOW_DAYS, ROW_LIMIT = 7, 1000


@contextmanager
def database(app):
    """Never wait behind the business Store transaction lock."""
    settings = getattr(app.state, 'settings', None)
    path = Path(settings.data_dir) / 'workbench.sqlite3' if settings is not None else None
    if path is None or not Path(path).is_file():
        row = next((r for r in app.state.store.db.execute('PRAGMA database_list') if r[1] == 'main'), None)
        path = row[2] if row else None
    if not path or not Path(path).is_file():
        raise OSError('diagnostic_database_unavailable')
    connection = sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True, timeout=1)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('PRAGMA query_only=ON')
        yield connection
    finally:
        connection.close()


def recent(value):
    when = value.get('updated_at') or value.get('created_at')
    if not isinstance(when, str):
        return True
    try:
        moment = datetime.fromisoformat(when.replace('Z', '+00:00'))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment >= datetime.now(timezone.utc)-timedelta(days=WINDOW_DAYS)
    except ValueError:
        return True


def recent_task_reports(app, owner, *, limit=128, focus_id=None):
    from ..edit_task_support import task_report, ID
    from .submission import lineage
    candidates, failures, focus_matches = [], [], 0
    with database(app) as db:
        for table, manager_name, scope in TASK_ADAPTERS:
            manager = getattr(app.state, manager_name, None)
            if manager is None or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            try:
                rows = db.execute(f"SELECT id,status,value FROM {table} WHERE user_id=? "
                    "ORDER BY CASE WHEN json_valid(value) THEN coalesce(json_extract(value,'$.updated_at'),json_extract(value,'$.created_at'),'') ELSE '' END DESC, rowid DESC LIMIT ?",
                    (str(owner), ROW_LIMIT+1)).fetchall()
                if len(rows)>ROW_LIMIT:
                    failures.append({'source':table,'status':'truncated','required':True,'reason':'task_inventory_limit'})
                    rows=rows[:ROW_LIMIT]
                focused = db.execute(f"SELECT id,status,value FROM {table} WHERE user_id=? AND (id=? OR "
                    "(json_valid(value) AND (json_extract(value,'$.business_number')=? OR json_extract(value,'$.parent_task_id')=? OR "
                    "json_extract(value,'$.parent_business_number')=? OR json_extract(value,'$.project_id')=?))) LIMIT 64",
                    (str(owner), *([focus_id]*5))).fetchall() if focus_id else []
                focus_ids = {r['id'] for r in focused}
                focus_matches += len(focus_ids)
                for row in {r['id']:r for r in [*rows,*focused]}.values():
                    try:
                        job=json.loads(row['value'])
                        if not isinstance(job,dict) or not ID.fullmatch(str(row['id'])):
                            raise ValueError()
                        if scope=='production' and job.get('kind')!='edit':
                            continue
                        focus=row['id'] in focus_ids
                        if not focus and (row['status'] not in {'failed','interrupted','running','needs_attention'} or not recent(job)):
                            continue
                        job.update(id=row['id'],status=row['status'])
                        try: job['_diagnostic_submission']=lineage(db,table,str(owner),job)
                        except Exception: job['_diagnostic_submission']={'schema':1,'status':'unreadable'}
                        root=Path(manager.root).absolute();directory=root/row['id']
                        if not safe_path(root,directory):
                            failures.append({'source':'recent_task_directory','status':'unsafe_path','required':True})
                            continue
                        candidates.append((focus,row['status']!='running',job.get('updated_at') or job.get('created_at') or '',job,root,directory,scope))
                    except (ValueError,TypeError):
                        failures.append({'source':table,'status':'invalid_format','required':True})
            except sqlite3.Error as exc:
                failures.append({'source':table,'status':'unreadable','error_type':type(exc).__name__,'required':True})
    candidates.sort(key=lambda row:row[:3],reverse=True)
    reports=[]
    focused_tasks=[]
    for focus,_,_,job,root,directory,scope in candidates[:limit]:
        if focus:
            focused_tasks.append({'scope':scope,'id':job['id']})
        try: reports.append(task_report(job,root,directory,scope))
        except Exception as exc:
            reports.append({'task':{'id':job['id'],'status':job['status']},'directory_available':directory.is_dir(),'files':[]})
            failures.append({'source':'task_evidence','status':'unreadable','error_type':type(exc).__name__,'required':True})
    if len(candidates)>limit:
        failures.append({'source':'recent_task_details','status':'truncated','required':True,'omitted':len(candidates)-limit})
    selection={'strategy':'focus_then_recent_failures','window_days':WINDOW_DAYS,'limit':limit,
               'matched':len(candidates),'included':len(reports),'focus_supplied':bool(focus_id),
               'focus_matches':focus_matches,'focus_tasks':focused_tasks,'sources':failures}
    if focus_id and not focus_matches:
        selection['focus_status']='not_available_in_current_account'
    return reports,selection


def account_catalog(app, owner):
    from .tasks import TABLES
    from .event_schema import clean
    from .projection import timestamp
    records,sources=[],[]
    edit_outcomes={}
    with database(app) as db:
        registered = {**TABLES, 'browser_jobs':'browser', 'cloud_media_upload_sessions':'upload',
                      'cloud_quote_preparations':'upload'}
        discovered = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                      if re.fullmatch(r'[a-z][a-z0-9_]*',row[0]) and row[0].endswith(('_jobs','_runs','_batches'))}
        # New task tables automatically contribute safe state/error metadata;
        # their feature need not add another user-facing export category.
        for table in sorted(set(registered)|discovered):
            component = registered.get(table,'application')
            columns={r[1] for r in db.execute(f'PRAGMA table_info({table})')}
            key='remote_job_id' if table=='cloud_media_remote_jobs' else 'request_id' if table=='cloud_media_upload_sessions' else 'id'
            account=next((c for c in ('user_id','owner','user_key') if c in columns),None)
            if account is None and table=='jobs' and 'workspace_id' in columns:
                account='(SELECT user_id FROM workspaces WHERE workspaces.id=jobs.workspace_id)'
            if not columns or key not in columns or not account:
                continue
            try:
                value_column='value' if 'value' in columns else "'{}' AS value"
                status_column='status' if 'status' in columns else "NULL AS status"
                rows=db.execute(f'SELECT {key} AS id,{status_column},{value_column} FROM {table} WHERE {account}=? ORDER BY rowid DESC LIMIT ?',
                                (str(owner),ROW_LIMIT+1)).fetchall()
                for row in rows[:ROW_LIMIT]:
                    try:
                        value=json.loads(row['value']);value=value if isinstance(value,dict) else {}
                    except (ValueError,TypeError):value={}
                    if not recent(value):continue
                    if table=='production_jobs' and value.get('kind')=='edit':
                        inputs=value.get('_runner_inputs') or {}
                        key=(value.get('effect_id') or inputs.get('effect_id') or 'unknown',
                             value.get('effect_revision') or inputs.get('effect_revision') or 'unknown',
                             inputs.get('presenter_mode') or 'unknown')
                        if all(isinstance(v,str) and re.fullmatch(r'[A-Za-z0-9._-]{1,128}',v) for v in key):
                            counts=edit_outcomes.setdefault(key,{'tasks':0,'succeeded':0,'failed':0,'other':0})
                            counts['tasks']+=1
                            status=row['status']
                            counts[status if status in ('succeeded','failed') else 'other']+=1
                    entry=clean({'component':component,'table':table,'task_id':str(row['id']),
                                 'status':row['status'] or value.get('status'),'business_number':value.get('business_number'),
                                 'parent_task_id':value.get('parent_task_id'),'project_id':value.get('project_id'),
                                 'source_job_id':value.get('source_job_id'),'stage':value.get('stage')})
                    if table == 'cloud_media_upload_sessions':
                        # Fixed numeric facts only; names, payload, signed tickets,
                        # remote storage keys and application credentials are excluded.
                        entry['preparation_status'] = value.get('status') if value.get('status') in {'created','uploading','completing','validating','ready','failed','paused','cancelled','expired'} else 'unknown'
                        for field in ('size','bytesDone','generation','updatedAt'):
                            if type(value.get(field)) is int and value[field] >= 0:
                                entry[field] = value[field]
                    error=value.get('error') if isinstance(value.get('error'),dict) else {}
                    code=error.get('code') or value.get('error_code')
                    if isinstance(code,str) and re.fullmatch('[a-z][a-z0-9_]{1,95}',code):entry['code']=code
                    for field in ('created_at','updated_at'):
                        if timestamp(value.get(field)):entry[field]=value[field]
                    records.append(entry)
                sources.append({'source':table,'status':'truncated' if len(rows)>ROW_LIMIT else 'collected','rows':min(len(rows),ROW_LIMIT)})
            except sqlite3.Error as exc:
                sources.append({'source':table,'status':'unreadable','error_type':type(exc).__name__})
    return {'schema':1,'records':records,'sources':sources,'window_days':WINDOW_DAYS,
            'edit_outcomes':[{'template':t,'revision':r,'mode':m,**counts} for (t,r,m),counts in sorted(edit_outcomes.items())],
            'status':'partial' if any(s['status']!='collected' for s in sources) else 'collected',
            'contents_included':False}


def browser_history(app, owner):
    """Committed browser outcomes without waiting behind its business lock."""
    from .error_details import redact_error
    from .projection import timestamp, choice, identifier
    from .event_schema import STATUSES
    result=[];failures=[]
    with database(app) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='browser_jobs'").fetchone():
            return {'jobs': [], 'status': 'not_applicable'}
        rows=db.execute('SELECT id,value FROM browser_jobs WHERE user_id=? ORDER BY rowid DESC LIMIT 129',(str(owner),)).fetchall()
        if len(rows)>128:failures.append({'source':'browser_jobs','status':'truncated','required':True})
        for row in rows[:128]:
            try:
                value=json.loads(row['value'])
                body=value.get('input') or {}
                history_value=value.get('history',[])
                errors_value=(value.get('result') or {}).get('errors',[])
                if not isinstance(body,dict) or not isinstance(history_value,list) or not isinstance(errors_value,list):raise ValueError()
            except (ValueError,TypeError,AttributeError):
                failures.append({'source':'browser_jobs','status':'invalid_format','required':True})
                continue
            history=[{'stage':redact_error(e.get('stage','')), 'at':timestamp(e.get('at')),
                      'elapsed_ms':e.get('elapsed_ms') if type(e.get('elapsed_ms')) is int else None}
                     for e in history_value[-64:] if isinstance(e,dict)]
            errors=[{k:redact_error(e.get(k) or '')[:400] for k in ('stage','code','message','method')}
                    for e in errors_value[:20] if isinstance(e,dict)]
            result.append({'id':identifier(row['id']),'status':choice(value.get('status'),STATUSES|{'reading'}),
                           'platform':choice(body.get('platform'),{'douyin','xiaohongshu'}),
                           'operation':choice(body.get('operation'),{'connect','account','work','search'}),'updated_at':timestamp(value.get('updated_at')),
                           'history':history,'errors':errors})
    return {'jobs':result,'status':'partial' if failures else 'collected','sources':failures}
