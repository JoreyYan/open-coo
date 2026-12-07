"""Version-one people, matter plans and evidence inputs accepted by the COO store."""
import json
import math
import re
from datetime import datetime
from uuid import UUID


class MatterError(ValueError):
    """A malformed input or a rejected atomic matter operation."""


class MatterVersionConflict(MatterError):
    """The database rejected a write based on a superseded task or plan."""


def _keys(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise MatterError('Unexpected or missing object fields')
    return value


def _text(value, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\x00' in value:
        raise MatterError('Expected nonempty bounded text')
    return value


def _array(value, limit=100):
    if not isinstance(value, list) or len(value) > limit:
        raise MatterError('Expected a bounded array')
    return value


def _integer(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise MatterError('Expected a nonnegative integer')
    return value


def _path(value):
    if not isinstance(value, str) or len(value) > 500 or (value and not value.startswith('/')) or re.search(r'~(?:[^01]|$)', value):
        raise MatterError('Field paths must use RFC 6901 JSON Pointer')
    return value


def uuid(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value.lower():
            raise ValueError()
    except (ValueError, AttributeError):
        raise MatterError('Expected a UUID') from None
    return value.lower()


def timestamp(value):
    _text(value, 80)
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
    except ValueError:
        raise MatterError('Expected a timestamp with timezone') from None
    return value


def json_value(value):
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        raise MatterError('Expected finite JSON data') from None
    if len(encoded.encode('utf-8')) > 200000:
        raise MatterError('Matter input exceeds 200KB')
    return json.loads(encoded)


def task_no(value):
    if not isinstance(value, str) or not re.fullmatch(r'T-\d{8}-\d+', value):
        raise MatterError('Invalid ERP task number')
    return value


def actor(value):
    _keys(value, ('principal_id', 'name', 'email', 'party_id'), ('principal_id',))
    _text(value['principal_id'], 200)
    for key in ('name', 'email'):
        if key in value:
            _text(value[key], 200)
    if 'party_id' in value:
        uuid(value['party_id'])
    return json_value(value)


def source(value):
    _keys(value, ('channel', 'source_id', 'uri', 'chat_id', 'actor_id'), ('channel', 'source_id'))
    if value['channel'] not in ('erp', 'feishu', 'wecom', 'email', 'inquiry', 'system'):
        raise MatterError('Invalid evidence channel')
    _text(value['source_id'], 1000)
    for key in ('uri', 'chat_id', 'actor_id'):
        if key in value:
            _text(value[key], 2000 if key == 'uri' else 300)
    return value


def _unique(rows, key):
    ids = [_text(row.get(key), 100) for row in rows]
    if len(ids) != len(set(ids)):
        raise MatterError('Duplicate ' + key)
    return set(ids)


def plan(value):
    _keys(value, ('schema_version', 'goal', 'scope', 'objects', 'criteria', 'roles', 'dependencies', 'commitments'),
          ('schema_version', 'goal', 'scope', 'objects', 'criteria', 'roles', 'dependencies', 'commitments'))
    if type(value['schema_version']) is not int or value['schema_version'] != 1:
        raise MatterError('Unsupported matter plan version')
    _text(value['goal'], 4000)
    _text(value['scope'], 8000)
    objects = _array(value['objects'])
    for row in objects:
        _keys(row, ('id', 'kind', 'label', 'locator'), ('id', 'kind', 'label', 'locator'))
        if row['kind'] not in ('erp', 'task', 'feishu', 'record') or not isinstance(row['locator'], dict) or not row['locator']:
            raise MatterError('Invalid business object locator')
        if row['kind'] == 'record' and 'select' in row['locator']:
            _text(row['locator']['select'], 4000)
        _text(row['label'], 500)
    object_ids = _unique(objects, 'id')
    criteria = _array(value['criteria'])
    if not criteria:
        raise MatterError('At least one completion criterion is required')
    for row in criteria:
        _keys(row, ('id', 'description', 'scope_quote', 'object_id', 'select', 'checks'),
              ('id', 'description', 'scope_quote', 'object_id', 'checks'))
        _text(row['description'], 2000)
        _text(row['scope_quote'], 2000)
        if row['object_id'] not in object_ids:
            raise MatterError('Criterion references an unknown object')
        if 'select' in row:
            _keys(row['select'], ('path', 'match'), ('path', 'match'))
            _path(row['select']['path'])
            if not isinstance(row['select']['match'], dict) or not row['select']['match']:
                raise MatterError('Selection requires exact match fields')
        checks = _array(row['checks'])
        if not checks:
            raise MatterError('Criterion requires concrete checks')
        for check in checks:
            _keys(check, ('path', 'operator', 'expected'), ('path', 'operator'))
            _path(check['path'])
            if check['operator'] not in ('eq', 'gte', 'lte', 'exists', 'in'):
                raise MatterError('Invalid check operator')
            if check['operator'] != 'exists' and 'expected' not in check:
                raise MatterError('Comparison requires an expected value')
            if check['operator'] == 'in' and not isinstance(check['expected'], list):
                raise MatterError('Membership comparison requires an array')
            if check['operator'] in ('gte', 'lte') and (type(check['expected']) not in (int, float)
                                                        or not math.isfinite(check['expected'])):
                raise MatterError('Numeric comparison requires a finite number')
    _unique(criteria, 'id')
    roles = _array(value['roles'])
    role_ids = set()
    for row in roles:
        _keys(row, ('party_id', 'role'), ('party_id', 'role'))
        uuid(row['party_id'])
        if row['role'] not in ('owner', 'requester', 'participant', 'reviewer', 'supplier', 'customer'):
            raise MatterError('Invalid matter role')
        pair = (row['party_id'], row['role'])
        if pair in role_ids:
            raise MatterError('Duplicate matter role')
        role_ids.add(pair)
    dependencies = _array(value['dependencies'])
    for dependency in dependencies:
        task_no(dependency)
    if len(dependencies) != len(set(dependencies)):
        raise MatterError('Duplicate task dependency')
    commitments = _array(value['commitments'])
    for row in commitments:
        _keys(row, ('id', 'party_id', 'description', 'due_at', 'source_event_id', 'state'),
              ('id', 'party_id', 'description', 'source_event_id', 'state'))
        uuid(row['party_id'])
        uuid(row['source_event_id'])
        _text(row['description'], 2000)
        if row.get('due_at') is not None:
            timestamp(row['due_at'])
        if row['state'] not in ('open', 'fulfilled', 'cancelled'):
            raise MatterError('Invalid commitment state')
    _unique(commitments, 'id')
    return json_value(value)


def event(value, *, trusted=False):
    _keys(value, ('schema_version', 'kind', 'occurred_at', 'source', 'payload'),
          ('schema_version', 'kind', 'occurred_at', 'source', 'payload'))
    if type(value['schema_version']) is not int or value['schema_version'] != 1:
        raise MatterError('Unsupported event version')
    if not isinstance(value['kind'], str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', value['kind']):
        raise MatterError('Invalid event kind')
    if value['kind'] in ('verification', 'plan_saved') or (value['kind'] == 'trusted_observation') != trusted:
        raise MatterError('Event kind is reserved for its trusted service')
    if value['occurred_at'] is not None:
        timestamp(value['occurred_at'])
    source(value['source'])
    if not isinstance(value['payload'], dict):
        raise MatterError('Event payload must be an object')
    if trusted:
        _keys(value['payload'], ('object_id', 'task_fingerprint', 'observation'),
              ('object_id', 'task_fingerprint', 'observation'))
        _text(value['payload']['object_id'], 100)
        fingerprint(value['payload']['task_fingerprint'])
    return json_value(value)


def fingerprint(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{64}', value):
        raise MatterError('Invalid database task fingerprint')
    return value


def verification(value):
    _keys(value, ('schema_version', 'task_epoch', 'results', 'summary', 'evidence_fingerprint'),
          ('schema_version', 'task_epoch', 'results', 'summary', 'evidence_fingerprint'))
    if type(value['schema_version']) is not int or value['schema_version'] != 1:
        raise MatterError('Unsupported verification version')
    _integer(value['task_epoch'])
    fingerprint(value['evidence_fingerprint'])
    _text(value['summary'], 4000)
    results = _array(value['results'])
    if not results:
        raise MatterError('Verification needs criterion results')
    for result in results:
        _keys(result, ('criterion_id', 'result', 'source_event_ids', 'note'),
              ('criterion_id', 'result', 'source_event_ids', 'note'))
        if result['result'] not in ('met', 'not_met', 'unknown'):
            raise MatterError('Invalid criterion result')
        _text(result['note'], 2000)
        refs = _array(result['source_event_ids'])
        for ref in refs:
            uuid(ref)
        if len(refs) != len(set(refs)):
            raise MatterError('Duplicate source event')
        if result['result'] == 'met' and not refs:
            raise MatterError('Met criteria require source evidence')
    _unique(results, 'criterion_id')
    return json_value(value)


def party(value, identities):
    _keys(value, ('id', 'kind', 'external_key', 'display_name', 'active', 'source', 'profile'),
          ('kind', 'external_key', 'display_name', 'source'))
    if 'id' in value:
        uuid(value['id'])
    if value['kind'] not in ('employee', 'customer', 'supplier', 'organization', 'service'):
        raise MatterError('Invalid party kind')
    _text(value['external_key'], 300)
    _text(value['display_name'], 300)
    if 'active' in value and type(value['active']) is not bool:
        raise MatterError('Party active must be boolean')
    if 'profile' in value:
        _keys(value['profile'], ('roles', 'job_title', 'responsibilities', 'organization_id'))
        if 'roles' in value['profile']:
            roles = _array(value['profile']['roles'])
            for role in roles:
                _text(role, 100)
            if len(roles) != len(set(roles)):
                raise MatterError('Duplicate profile role')
        for key, limit in (('job_title', 300), ('responsibilities', 8000)):
            if key in value['profile']:
                _text(value['profile'][key], limit)
        if 'organization_id' in value['profile']:
            uuid(value['profile']['organization_id'])
    def trusted_source(row, timed):
        fields = ('system', 'record_id', 'verified_at') if timed else ('system', 'record_id')
        _keys(row, fields, fields)
        if row['system'] not in ('directory', 'md_customer', 'md_supplier', 'service'):
            raise MatterError('Party identity requires a trusted directory or master-data source')
        _text(row['record_id'], 300)
        if timed:
            timestamp(row['verified_at'])
    trusted_source(value['source'], True)
    pairs = set()
    for identity in _array(identities):
        _keys(identity, ('channel', 'namespace', 'external_id', 'verified_at', 'source'),
              ('channel', 'namespace', 'external_id', 'verified_at', 'source'))
        if identity['channel'] not in ('erp', 'feishu', 'wecom', 'email'):
            raise MatterError('Invalid identity channel')
        pair = (identity['channel'], _text(identity['namespace'], 300), _text(identity['external_id'], 500))
        if pair in pairs:
            raise MatterError('Duplicate channel identity')
        pairs.add(pair)
        timestamp(identity['verified_at'])
        trusted_source(identity['source'], False)
    return json_value(value), json_value(identities)
