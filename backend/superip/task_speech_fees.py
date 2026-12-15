"""Authorize speech work once and record the cloud quote used for each operation."""
from decimal import Decimal, ROUND_CEILING
import hashlib
import json
from pathlib import Path
import time

from .media_runner import MediaFailure, probe_media
from .prepared_speech import digest_file


def initialize(store):
    with store.transaction() as db:
        db.execute('CREATE TABLE IF NOT EXISTS task_speech_fees(owner TEXT,key TEXT,value TEXT NOT NULL,PRIMARY KEY(owner,key))')


def task_key(scope, source_id, request_id):
    return hashlib.sha256(json.dumps([scope, source_id, request_id]).encode()).hexdigest()


def prepare(service, user, scope, source_id, request_id, source, operations, config, *, actual_usage=False):
    with service._decision(user, 'task-fee:' + task_key(scope, source_id, request_id)):
        return _prepare(service, user, scope, source_id, request_id, source, operations, config, actual_usage)


def _prepare(service, user, scope, source_id, request_id, source, operations, config, actual_usage, *, mcp_start=False):
    initialize(service.store)
    key = task_key(scope, source_id, request_id)
    sha = digest_file(Path(source))
    if mcp_start and sha != config['_speech_task_source_sha256']:
        raise MediaFailure('speech_scope_changed', '本次制作的素材已变化，请重新选择')
    prior = service.store.one('SELECT value FROM task_speech_fees WHERE owner=? AND key=?', (str(user), key))
    if prior:
        value = json.loads(prior['value'])
        if value['source_sha256'] != sha or value['operations'] != operations:
            raise MediaFailure('speech_scope_changed', '本次任务的素材或处理内容已变化，请重新开始')
        if value.get('accepted') or (not mcp_start and value['expires_at'] > time.time()
                                     and actual_usage == (value.get('settlement') == 'actual_usage')):
            return public(value)
    analysis_key = hashlib.sha256(json.dumps([sha, None, 'speech-audio-v1'], ensure_ascii=False).encode()).hexdigest()
    cached = service.store.one('SELECT value FROM cloud_speech_analysis WHERE owner=? AND key=?', (str(user), analysis_key))
    cached_transcript = bool(cached and json.loads(cached['value'])['status'] == 'completed')
    duration = probe_media(Path(source), config.get('ffprobe') or 'ffprobe').get('duration', 0)
    from .speech_segments import source_plan as prepare_plan, completed_parts, rounded_points, quote_duration_bound, MAX_SOURCE_SECONDS
    if not 0 < duration <= MAX_SOURCE_SECONDS:
        raise MediaFailure('invalid_audio', '本次转写支持24小时以内的音视频')
    if 'speech_align' in operations and duration>7200:
        raise MediaFailure('speech_alignment_too_long','长视频可先提取完整文字稿；逐字对齐请选取两小时以内的片段')
    source_plan=prepare_plan(service,user,sha,duration)
    segmented=len(source_plan['parts'])>1
    completed=completed_parts(service,user,source_plan)
    caps = getattr(service.cloud, "speech_capabilities", service.cloud.capabilities)(str(user)) if operations != ['speech_transcribe'] or not cached_transcript else {}
    rates, limits = {}, {}
    for operation in operations:
        if operation == 'speech_transcribe' and cached_transcript:
            rates[operation], limits[operation] = '0', '0'
            continue
        spec = caps.get('operations', {}).get(operation, {})
        if not caps.get('enabled') or not spec.get('enabled') or spec.get('pointsPerMinute') is None:
            raise MediaFailure('speech_price_unavailable', '本次任务所需的语音分析暂不可用，请稍后重试')
        rate = Decimal(str(spec['pointsPerMinute']))
        charged_parts=([p for p in source_plan['parts'] if p['index'] not in completed]
                       if operation=='speech_transcribe' and segmented else [{'duration_seconds':duration}])
        if (not rate.is_finite() or rate < 0 or
                any(p['duration_seconds']>(spec.get('maxDurationSeconds') or 7200) for p in charged_parts)):
            raise MediaFailure('speech_price_unavailable', '本次任务的语音分析报价暂不可用')
        rates[operation] = str(rate)
        limits[operation] = str(sum((rounded_points(quote_duration_bound(p['duration_seconds'])
            if operation=='speech_transcribe' and segmented else p['duration_seconds'],rate)
            for p in charged_parts),Decimal('0.00')))
    value = {'id': key, 'source_sha256': sha, 'operations': operations, 'rates': rates,
             'limits': limits, 'duration_seconds': duration, 'points': str(sum(map(Decimal, limits.values()))),
             'expires_at': time.time() + 900, 'accepted': all(Decimal(n) == 0 for n in limits.values()), 'receipts': {}}
    if hasattr(service.cloud, 'connections') and not (operations==['speech_transcribe'] and cached_transcript):
        # No platform points does not imply that a provider request is free.
        value['accepted'] = False
    if actual_usage:
        value['settlement'] = 'actual_usage'
    if mcp_start:
        value.update(accepted=True, authorization='mcp_task_start')
    if segmented and 'speech_transcribe' in operations:
        value.update(segment_plan=source_plan,segment_count=len(source_plan['parts']),completed_segment_count=len(completed),
                     billed_audio_seconds=sum(p['duration_seconds'] for p in source_plan['parts'] if p['index'] not in completed))
    with service.store.transaction() as db:
        # Reuse the explicit rate decision made before downloading this video.
        # Transfer it once so subsequent retries cannot silently spend again.
        if scope == 'video' and operations == ['speech_transcribe'] and not value['accepted'] and not segmented:
            for row in db.execute('SELECT request_id,value FROM speech_source_consents WHERE owner=?', (str(user),)).fetchall():
                grant = json.loads(row['value'])
                if (grant['source_sha256'] == sha and grant['consumed_quote'] is None and grant['expires_at'] > time.time()
                        and duration <= grant['max_duration_seconds'] and Decimal(grant['rate']) == Decimal(rates['speech_transcribe'])):
                    value['accepted'] = True
                    value.pop('settlement', None)
                    grant['consumed_quote'] = {'task_fee': key}
                    db.execute('UPDATE speech_source_consents SET value=? WHERE owner=? AND request_id=?', (json.dumps(grant), str(user), row['request_id']))
                    break
        db.execute('INSERT INTO task_speech_fees VALUES(?,?,?) ON CONFLICT(owner,key) DO UPDATE SET value=excluded.value',
                   (str(user), key, json.dumps(value)))
    return public(value)


def public(value):
    return {k: value[k] for k in ('id', 'points', 'duration_seconds', 'accepted', 'operations', 'settlement',
                                'segment_count','completed_segment_count','billed_audio_seconds') if k in value}


def accept(service, user, key, points):
    with service._decision(user, 'task-fee:' + key):
        return _accept(service, user, key, points)


def _accept(service, user, key, points):
    initialize(service.store)
    with service.store.transaction() as db:
        row = db.execute('SELECT value FROM task_speech_fees WHERE owner=? AND key=?', (str(user), key)).fetchone()
        if not row:
            raise MediaFailure('speech_quote_missing', '本次任务报价不存在，请重新开始')
        value = json.loads(row['value'])
        if Decimal(str(points)) != Decimal(value['points']) or (not value['accepted'] and value['expires_at'] < time.time()):
            raise MediaFailure('speech_quote_changed', '本次任务报价已变化，请重新确认')
        value['accepted'] = True
        db.execute('UPDATE task_speech_fees SET value=? WHERE owner=? AND key=?', (json.dumps(value), str(user), key))
    return public(value)


def mcp_task_start(request):
    return (request.headers.get('x-superip-media-intent') == 'start-task'
            and not request.headers.get('x-superip-agent'))


def bind(config, scope, source_id, request_id, source_sha256, *, transformed=False,
         authorized_source=None, operations=('speech_transcribe',)):
    bound = {**config, '_speech_task_key': task_key(scope, source_id, request_id),
             '_speech_task_source_sha256': source_sha256, '_speech_task_transformed': transformed}
    if authorized_source is not None:
        bound['_mcp_speech_start'] = {'scope': scope, 'source_id': source_id, 'request_id': request_id,
                                      'path': str(authorized_source), 'operations': sorted(operations)}
    return bound


def authorize_mcp_start(service, user, config):
    start = config.get('_mcp_speech_start')
    if not start:
        return
    with service._decision(user, 'task-fee:' + config['_speech_task_key']):
        _prepare(service, user, start['scope'], start['source_id'], start['request_id'],
                 start['path'], start['operations'], config, actual_usage=True, mcp_start=True)


def uses_actual_billing(service, user, config):
    key = config.get('_speech_task_key')
    if not key:
        return False
    initialize(service.store)
    row = service.store.one('SELECT value FROM task_speech_fees WHERE owner=? AND key=?', (str(user), key))
    grant = json.loads(row['value']) if row else {}
    return grant.get('accepted', False) and grant.get('settlement') == 'actual_usage' and not grant.get('connector')


def claim(service, user, value, config):
    key = config.get('_speech_task_key')
    if not key or value['status'] != 'quoted' or value.get('confirmed'):
        return False
    initialize(service.store)
    from .speech_segments import validate_binding
    binding=validate_binding(service,user,value,config)
    with service.store.transaction() as db:
        row = db.execute('SELECT value FROM task_speech_fees WHERE owner=? AND key=?', (str(user), key)).fetchone()
        if not row:
            return False  # A source-rate or automatic-workflow grant may apply.
        grant = json.loads(row['value'])
        if grant.get('connector'):
            from .connector_speech import guard
            if not guard(service, user, grant):
                return False
        if binding and (grant.get('segment_plan',{}).get('id')!=binding.get('plan_id')
                        or grant['source_sha256']!=binding.get('parent_sha256')):
            raise MediaFailure('speech_scope_changed', '本段音轨与原任务不一致，请查看原任务')
        operation = value['operation']
        if not grant['accepted']:
            raise MediaFailure('task_fee_required', '请在原功能确认本次语音处理')
        if (grant['source_sha256'] != config.get('_speech_task_source_sha256')
                or (not config.get('_speech_task_transformed') and value.get('source_sha256') != grant['source_sha256'])
                or operation not in grant['operations']):
            raise MediaFailure('speech_scope_changed', '语音处理与原任务素材或操作不一致，请查看原任务')
        if value.get('error'):
            raise MediaFailure(value['error']['code'], value['error']['message'])
        from .cloud_media import CloudMediaError, _points
        try:
            points = Decimal(_points(value['quote'].get('points')))
        except CloudMediaError as exc:
            raise MediaFailure('speech_price_unavailable', '暂时无法取得转写或字幕对齐的报价，进度已保存') from exc
        receipt = {'quote_id': value['quote']['id'], 'points': str(points), 'operation': operation}
        previous = grant['receipts'].get(value['id'])
        actual_usage = grant.get('settlement') == 'actual_usage' and not grant.get('connector')
        attempts = value.get('previous_attempts') or []
        prior_attempt = attempts[-1] if attempts else {}
        can_replace_quote = (
            actual_usage and previous and prior_attempt.get('quote', {}).get('id') == previous['quote_id']
            and prior_attempt.get('status') == 'quoted' and not prior_attempt.get('remote_id')
            and (prior_attempt.get('error') or {}).get('code') in {'quote_expired', 'insufficient_points'}
        )
        if previous and (previous['quote_id'] != receipt['quote_id'] or
                         Decimal(previous['points']) != points or previous['operation'] != operation) and not can_replace_quote:
            raise MediaFailure('speech_quote_changed', '原语音请求已处理过，请先查看原任务，再确认是否重试')
        if not actual_usage:
            _check_previous_agreement(grant, value, operation, points)
        grant['receipts'][value['id']] = receipt
        db.execute('UPDATE task_speech_fees SET value=? WHERE owner=? AND key=?', (json.dumps(grant), str(user), key))
        value['confirmation_mode'] = 'task'
        return True


def _check_previous_agreement(grant, value, operation, points):
    # Legacy grants promised a cap or an explicit unit price. The amount can
    # still be checked against the server's billing duration instead of the
    # separate uploaded-asset metadata field.
    billing = value['quote'].get('billing') or {}
    rate = Decimal(grant['rates'][operation])
    if (billing.get('mode') not in {'duration_v1', 'speech_actual_v1'} or billing.get('rounding') != 'ceil_0.01_points'
            or Decimal(str(billing.get('pointsPerMinute', -1))) != rate):
        raise MediaFailure('speech_quote_changed', '原任务的费用条件有变化，语音计费规则与原确认不同')
    seconds = Decimal(str(billing.get('durationSeconds', -1)))
    if not seconds.is_finite() or seconds <= 0:
        raise MediaFailure('speech_price_unavailable', '暂时无法取得转写或字幕对齐的报价，进度已保存')
    expected = (seconds * rate / 60).quantize(Decimal('.01'), rounding=ROUND_CEILING)
    used = sum(Decimal(receipt['points']) for analysis, receipt in grant['receipts'].items()
               if analysis != value['id'] and receipt['operation'] == operation)
    if points != expected:
        raise MediaFailure('speech_price_unavailable', '暂时无法核对语音处理报价，进度已保存')
    if used + points > Decimal(grant['limits'][operation]):
        raise MediaFailure('task_fee_changed', '本次任务所需积分超过已确认金额，请在原功能发起新任务')
