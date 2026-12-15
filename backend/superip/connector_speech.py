"""Bind a connector's source grant to the existing task/segment authorization."""
import json
from decimal import Decimal
from .media_runner import MediaFailure


def guard(service, owner, grant):
    binding = grant.get('connector')
    if not binding:
        return True
    callback = getattr(service, 'connector_guard', None)
    if callback is None:
        raise MediaFailure('connector_authorization_unavailable', '原制作授权暂不可用，请回到原任务处理')
    return callback(str(owner), binding['id'], grant['source_sha256'])


def waiting(service, owner, config):
    row = service.store.one('SELECT value FROM task_speech_fees WHERE owner=? AND key=?',
                            (str(owner), config.get('_speech_task_key')))
    return bool(row and json.loads(row['value']).get('connector'))


def prepare(connector, owner, estimate, source, request_id):
    plan = estimate['plan']
    identifier = plan.get('draft_id')
    if not identifier:
        return
    row = connector.store.one('SELECT value FROM connector_workflows WHERE owner=? AND id=?', (owner, identifier))
    if not row:
        return
    value = json.loads(row['value'])
    if value['status'] != 'preparing' or connector.service.estimates.normalize(plan) != connector.service.estimates.normalize(value['config']):
        raise connector.error(409, 'connector_scope_changed', '本次制作内容或状态已变化，请读取原任务')
    connector._authorize_preparation(owner, value)
    from .task_speech_fees import prepare as prepare_fee, accept
    from .media import load_config
    from .connector_workflow_budget import reserve_points
    speech = connector.app.state.cloud_speech
    speech.connector_guard = connector.speech_guard
    fee = prepare_fee(speech, owner, 'video', source['id'], request_id, source['managed_file_path'],
                      ['speech_transcribe'], load_config(connector.store, owner))
    connector._authorize_preparation(owner, value)
    with connector.store.transaction() as db:
        grant = json.loads(db.execute('SELECT value FROM task_speech_fees WHERE owner=? AND key=?', (owner, fee['id'])).fetchone()[0])
        if grant.get('connector', {}).get('id', identifier) != identifier:
            raise connector.error(409, 'speech_request_in_use', '参考内容正在由原任务提取，请等待原任务完成')
        # A configured cap reserves the full segment plan before accepting it.
        # Native quote validation and wallet charging apply with or without a cap.
        limit = value['config'].get('submission_limit_points')
        if limit is not None:
            reserve_points(db, owner, identifier, 'source-fee:' + fee['id'], fee['points'], limit, connector.error)
        grant['connector'] = {'id': identifier}
        db.execute('UPDATE task_speech_fees SET value=? WHERE owner=? AND key=?', (json.dumps(grant), owner, fee['id']))
        value['source_fee'] = {'id':fee['id'],'source_id':source['id'],'source_sha256':grant['source_sha256'],
                               'request_id':request_id,'points':fee['points'],'segment_count':fee.get('segment_count',1)}
        db.execute('UPDATE connector_workflows SET value=? WHERE owner=? AND id=?', (json.dumps(value,ensure_ascii=False),owner,identifier))
    accept(speech, owner, fee['id'], fee['points'])


def settle(connector, owner, value):
    """Completed preparation may release unused authorization, never unknown spend."""
    fee = value.get('source_fee')
    if not fee:
        return
    with connector.store.transaction() as db:
        finished = db.execute('SELECT status FROM video_transcription_jobs WHERE user_id=? AND source_id=? AND request_id=?',
                               (owner,fee['source_id'],fee['request_id'])).fetchone()
        if not finished or finished[0] != 'succeeded':
            return  # A manually supplied text must not release an in-flight grant.
        row = db.execute('SELECT value FROM task_speech_fees WHERE owner=? AND key=?', (owner, fee['id'])).fetchone()
        if not row:
            raise connector.error(409,'speech_quote_missing','原语音授权已不可用，请查看原任务')
        grant=json.loads(row[0])
        used=sum((Decimal(r['points']) for r in grant['receipts'].values()),Decimal(0))
        db.execute('UPDATE workflow_budget_reservations SET points=? WHERE user_id=? AND run_id=? AND request_id=?',
                   (str(used),owner,value['id'],'source-fee:'+fee['id']))
