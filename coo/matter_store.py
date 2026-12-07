"""Supabase matter repository; trusted server callers own actor and evidence verification.

No method accepts a second business status. Atomic RPCs retain the original ERP
task number and compare the database-generated task fingerprint before closing.
"""
import json
import requests
import matter_schema as schema
import store

MatterError = schema.MatterError


def _error_code(response):
    try:
        return response.json().get('code')
    except (ValueError, AttributeError):
        return None


def is_version_conflict(response):
    return response.status_code == 409 and _error_code(response) == 'PT409'


def _rpc(name, payload):
    if not store.ok():
        raise MatterError('COO matter storage is not configured')
    response = requests.post(store.URL + '/rest/v1/rpc/' + name, headers=store._h(),
                             data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8'), timeout=60)
    if response.status_code >= 300:
        # Supabase SQL errors contain input text; return only stable error codes.
        if is_version_conflict(response):
            raise schema.MatterVersionConflict('事项或计划已更新，请用 get_matter_context 重读当前事项。'
                                              '若目标已满足则结束，否则按最新进展调整后提交。')
        code = _error_code(response)
        raise MatterError('Matter operation rejected (' + str(code or response.status_code) + ')')
    value = response.json()
    if not isinstance(value, dict) or value.get('success') is not True:
        raise MatterError('Matter operation did not return a verified receipt')
    return value


def _write(task_no, actor, operation_id):
    return {'p_task_no': schema.task_no(task_no), 'p_actor': schema.actor(actor),
            'p_operation_id': schema.uuid(operation_id)}


def get_context(task_no, *, event_offset=0, event_limit=50):
    """Read one original task, plan, parties, evidence page and current verification."""
    schema._integer(event_offset)
    schema._integer(event_limit, 1)
    if event_limit > 200:
        raise MatterError('Event page exceeds 200')
    return _rpc('coo_matter_context', {'p_task_no': schema.task_no(task_no),
                'p_event_offset': event_offset, 'p_event_limit': event_limit})


def save_plan(task_no, plan, expected_revision, expected_task_fingerprint, actor, operation_id):
    """Save a validated versioned plan using task and plan CAS, with an atomic event."""
    return _rpc('coo_matter_save_plan', {**_write(task_no, actor, operation_id), 'p_plan': schema.plan(plan),
                'p_expected_revision': schema._integer(expected_revision),
                'p_expected_task_fingerprint': schema.fingerprint(expected_task_fingerprint)})


def append_event(task_no, event, actor, operation_id):
    """Append business evidence; ordinary events cannot assert a verified observation."""
    return _rpc('coo_matter_append_event', {**_write(task_no, actor, operation_id),
                'p_event': schema.event(event), 'p_trusted': False})


def imported_events(task_nos):
    """Read every historical import, including grouped events written before per-report imports."""
    if not store.ok():
        raise MatterError('COO matter storage is not configured')
    numbers = sorted({schema.task_no(number) for number in task_nos})
    result = []
    for start in range(0, len(numbers), 50):
        offset = 0
        while True:
            rows = store.select('coo_matter_event', {
                'select': 'id,task_no,kind,payload', 'task_no': 'in.(' + ','.join(numbers[start:start + 50]) + ')',
                'kind': 'in.(imported_progress,legacy_note)', 'order': 'id',
                'limit': '200', 'offset': str(offset)})
            result.extend(rows)
            if len(rows) < 200:
                break
            offset += len(rows)
    return result


def append_observation(task_no, event, actor, operation_id):
    """Persist a server-read object snapshot; never expose this method as a model tool."""
    return _rpc('coo_matter_append_event', {**_write(task_no, actor, operation_id),
                'p_event': schema.event(event, trusted=True), 'p_trusted': True})


def record_verification(task_no, verification, expected_revision, expected_task_fingerprint,
                        actor, operation_id, close=False):
    """Audit trusted condition results; completion and its proof commit in one RPC."""
    if type(close) is not bool:
        raise MatterError('close must be boolean')
    return _rpc('coo_matter_verify', {**_write(task_no, actor, operation_id),
                'p_verification': schema.verification(verification),
                'p_expected_revision': schema._integer(expected_revision),
                'p_expected_task_fingerprint': schema.fingerprint(expected_task_fingerprint), 'p_close': close})


def summaries(task_nos, initialize=True):
    """Initialize and read a batch in one database operation, never one HTTP call per task."""
    schema._array(task_nos, 500)
    numbers = [schema.task_no(value) for value in task_nos]
    if type(initialize) is not bool:
        raise MatterError('initialize must be boolean')
    if len(set(numbers)) != len(numbers):
        raise MatterError('Duplicate task number')
    return _rpc('coo_matter_summaries', {'p_task_nos': numbers, 'p_initialize': initialize})


def get_receipt(operation_id):
    """Read a completed immutable receipt; callers verify its actor and task scope."""
    operation = schema.uuid(operation_id)
    if not store.ok():
        raise MatterError('COO matter storage is not configured')
    response = requests.get(store.URL + '/rest/v1/coo_matter_operation', headers=store._h(),
                            params={'select': 'request,result', 'operation_id': 'eq.' + operation, 'limit': '1'}, timeout=60)
    if response.status_code >= 300:
        raise MatterError('Matter receipt could not be read (' + str(response.status_code) + ')')
    rows = response.json()
    if not isinstance(rows, list) or len(rows) > 1 or (rows and not isinstance(rows[0], dict)):
        raise MatterError('Invalid matter receipt response')
    if not rows or rows[0].get('result') is None:
        return None
    if not isinstance(rows[0].get('request'), dict) or not isinstance(rows[0]['result'], dict):
        raise MatterError('Invalid matter receipt contents')
    return rows[0]


def upsert_party(party, identities, actor, operation_id):
    """Keep trusted directory/master identities atomic; names never merge people."""
    value, channels = schema.party(party, identities)
    return _rpc('coo_matter_upsert_party', {'p_party': value, 'p_identities': channels,
                'p_actor': schema.actor(actor), 'p_operation_id': schema.uuid(operation_id)})
