"""Read step-by-step workflow projects that have no one-click controller."""
import json

from .task_history import RUNNING
from .workflow_execution import STAGES, STEP, tables
from .task_timing import instant


def project_cards(db, user, ids=None):
    if ids == []:
        return {}
    rows = db.execute("""
        SELECT p.rowid AS ordinal, p.id, json_extract(p.value,'$.business_number') AS number,
               json_extract(p.value,'$.created_at') AS created, json_extract(p.value,'$.updated_at') AS updated,
               json_extract(p.value,'$.version') AS version, json_extract(p.value,'$.product') AS product,
               (SELECT json_extract(r.value,'$.title') FROM creation_revisions r JOIN creations c ON c.id=r.creation_id
                WHERE c.user_id=p.user_id AND c.id=json_extract(p.value,'$.current_creation_id')
                ORDER BY r.number DESC LIMIT 1) AS title,
               json_extract(w.value,'$.selected') AS selected
          FROM video_copy_projects p LEFT JOIN production_workspaces w ON w.user_id=p.user_id AND w.project_id=p.id
         WHERE p.user_id=?1 AND p.id NOT IN (SELECT project_id FROM production_runs WHERE user_id=?1)
    """ + (" AND p.id IN (SELECT value FROM json_each(?))" if ids is not None else ""),
        (user, json.dumps(ids)) if ids is not None else (user,)).fetchall()
    if not rows:
        return {}
    # Read only lifecycle metadata. Never read media, prompts or provider results when listing tasks.
    projects = {row['id']: [] for row in rows}
    params = (user, json.dumps(list(projects)))
    for query in (
        """SELECT project_id,id,'writing',status,json_extract(value,'$.created_at') FROM video_copy_runs
             WHERE user_id=? AND project_id IN (SELECT value FROM json_each(?))""",
        """SELECT project_id,id,json_extract(value,'$.kind'),status,json_extract(value,'$.created_at') FROM production_jobs
             WHERE user_id=? AND project_id IN (SELECT value FROM json_each(?))""",
    ):
        for project_id, *job in db.execute(query, params):
            projects[project_id].append(job)
    # Direct cloud submissions may precede their local production wrapper. Join only through
    # the quote's explicit project ownership, using the same relation as the task history.
    if {'cloud_workbench_submissions', 'cloud_workbench_quotes', 'cloud_media_remote_jobs'} <= tables(db):
        for project_id, *job in db.execute("""
            SELECT json_extract(q.value,'$.project.project_id'), j.remote_job_id, json_extract(q.value,'$.operation'),
                   json_extract(j.value,'$.status'), coalesce(json_extract(j.value,'$.createdAt'),json_extract(j.value,'$.execution.createdAt'))
              FROM cloud_workbench_submissions s JOIN cloud_workbench_quotes q ON q.user_id=s.user_id AND q.quote_id=s.quote_id
              JOIN cloud_media_remote_jobs j ON j.user_key=s.user_id AND j.remote_job_id=s.job_id
             WHERE s.user_id=? AND json_extract(q.value,'$.project.project_id') IN (SELECT value FROM json_each(?))
               AND NOT EXISTS (SELECT 1 FROM production_jobs p WHERE p.user_id=s.user_id
                   AND p.project_id=json_extract(q.value,'$.project.project_id') AND json_extract(p.value,'$.cloud_job_id')=s.job_id)
        """, params):
            projects[project_id].append(job)
    return {-row['ordinal']: project_card(row, projects[row['id']]) for row in rows}


def project_card(row, jobs):
    selected = json.loads(row['selected'] or '{}')
    stage_names = dict(STAGES)
    active = [job for job in jobs if job[2] in RUNNING]
    def chronology(job):
        created = instant(job[3])
        return (created.timestamp() if created else float('-inf'), job[0])

    latest = max(active or jobs, key=chronology, default=None)
    kind = latest[1] if latest else 'writing'
    stage = {'photo_avatar':'avatar', 'lip_sync':'avatar', 'economy_avatar':'avatar', 'tts':'narration',
             'captions':'edit', 'metadata':'cover'}.get(kind, kind)
    if stage not in STEP:
        stage = 'writing'
    state = 'attention'
    reason = '待继续制作'
    if active:
        state, reason = 'running', None
    elif latest and latest[2] in {'failed', 'interrupted', 'cancelled', 'reconciliation_required'}:
        reason = f'{stage_names[stage]}需要处理'
    elif selected.get('edit') and any(job[0] == selected.get('cover') and job[2] == 'succeeded' for job in jobs):
        state, reason, stage = 'completed', None, 'cover'
    project_id = row['id']
    return dict(id='project:'+project_id, business_number=row['number'], project_id=project_id,
                version=row['version'] or 1, control_version=1, title=row['title'] or row['product'] or '逐步制作任务',
                state=state, status=state, current_stage=stage, stage_label=stage_names[stage], reason=reason,
                source_kind='step_by_step', stages=[], completed_stages=0, aspect=None, presenter_mode=None,
                preview={'kind':'none','url':None,'label':'逐步制作'}, schedule=None, schedule_actions=[],
                batch_id=None, batch_name='', created_at=row['created'], updated_at=row['updated'], started_at=None,
                resume_target={'source':'projects','id':project_id,'project_id':project_id,'stage':stage,'step':STEP[stage]})
