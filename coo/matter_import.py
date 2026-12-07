"""Import trusted directories and existing progress without changing ERP task state."""
import hashlib
import json
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

import matter_schema as schema
import matter_store as repository
import task_board
import task_progress
import store


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                   separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _id(*parts):
    return str(uuid5(NAMESPACE_URL, 'soai:matter-import:' + _hash(parts)))


def _actor(actor):
    if isinstance(actor, dict):
        return schema.actor(actor)
    return schema.actor({k: v for k, v in {'principal_id': actor.email or 'system:coo',
                                         'email': actor.email, 'name': actor.name}.items() if v})


def _now():
    return datetime.now(timezone.utc).isoformat()


def _party(kind, key, name, active, source_system, source_id, at):
    return {'id': _id('party', kind, key), 'kind': kind, 'external_key': key, 'display_name': name,
            'active': active, 'source': {'system': source_system, 'record_id': source_id, 'verified_at': at}}


def _without_verification_time(value):
    value = json.loads(json.dumps(value))
    value.pop('created_at', None); value.pop('updated_at', None)
    value.pop('verified_at', None)
    if isinstance(value.get('source'), dict):
        value['source'].pop('verified_at', None)
    return value


def sync_registry(actor, directory_users):
    """Upsert employees by verified directory ID and organizations by original master ID.

    The caller supplies the server-verified directory, never a model- or mail-built
    list. This registry is not a substitute for current mailbox send authorization.
    Unprovided historical aliases are retained; identities are never reassigned.
    """
    who = _actor(actor)
    if not isinstance(directory_users, list):
        raise schema.MatterError('Verified directory users must be a list')
    existing = task_board.read_table('coo_party')
    channels = task_board.read_table('coo_party_identity')
    by_key = {(p['kind'], p['external_key']): p for p in existing}
    identities = {}
    for row in channels:
        identities.setdefault(row['party_id'], {})[(row['channel'], row['namespace'], row['external_id'])] = row
    proposals, invalid = [], []
    at = _now()
    seen_users = set()
    for user in directory_users:
        if not isinstance(user, dict) or not isinstance(user.get('id'), str) or not user['id'].strip() \
                or not isinstance(user.get('name'), str) or not user['name'].strip() or user['id'] in seen_users:
            raise schema.MatterError('Directory requires unique stable IDs and explicit names')
        seen_users.add(user['id'])
        active = user.get('active', True)
        if type(active) is not bool:
            raise schema.MatterError('Directory active must be boolean')
        key = 'directory:' + user['id']
        party = _party('employee', key, user['name'], active, 'directory', user['id'], at)
        profile = dict(user.get('profile') or {})
        profile['roles'] = user.get('roles') or []
        for field in ('job_title', 'responsibilities', 'organization_id'):
            if field in user:
                profile[field] = user[field]
        party['profile'] = profile
        source = {'system': 'directory', 'record_id': user['id']}
        links = [{'channel': 'erp', 'namespace': 'soai-directory', 'external_id': user['id'],
                  'verified_at': at, 'source': source}]
        if user.get('feishuOpenId'):
            links.append({'channel': 'feishu', 'namespace': 'soai-feishu', 'external_id': user['feishuOpenId'],
                          'verified_at': at, 'source': source})
        addresses = user.get('emails') or []
        if not isinstance(addresses, list) or not all(isinstance(x, str) for x in addresses):
            raise schema.MatterError('Directory emails must be explicit strings')
        addresses = [*addresses, *([user['email']] if user.get('email') else [])]
        for email in sorted({x.strip().casefold() for x in addresses if isinstance(x, str) and x.strip()}):
            if not email.count('@') == 1 or any(c.isspace() for c in email):
                raise schema.MatterError('Invalid verified directory email')
            links.append({'channel': 'email', 'namespace': 'email-address', 'external_id': email,
                          'verified_at': at, 'source': source})
        proposals.append((party, links))
    for table, kind, label in [('md_customer', 'customer', 'short_name'), ('md_supplier', 'supplier', 'name')]:
        for row in task_board.read_table(table):
            source_id = row.get('id')
            name = next((value.strip() for value in (row.get(label), row.get('full_name'))
                         if isinstance(value, str) and value.strip()), None)
            if not source_id or not name:
                invalid.append({'table': table, 'record_id': str(source_id or ''), 'reason': 'missing original ID or name'})
                continue
            # Organization email is not an employee identity or send entitlement.
            party = _party(kind, table + ':' + str(source_id), name, row.get('active') is not False and not bool(row.get('disabled', False)),
                           table, str(source_id), at)
            proposals.append((party, []))
    changed, unchanged, errors = [], [], []
    for party, links in proposals:
        previous = by_key.get((party['kind'], party['external_key']))
        old_links = identities.get(previous['id'], {}) if previous else {}
        if previous:
            party['id'] = previous['id']
            if 'profile' in party:
                party['profile'] = {**(previous.get('profile') or {}), **party['profile']}
            # The previous verification time is historical evidence, not a poll clock.
            comparable = {key: previous.get(key) for key in party}
            same_party = _without_verification_time(comparable) == _without_verification_time(party)
            same_links = all(_without_verification_time({k: old_links.get((i['channel'], i['namespace'], i['external_id']), {}).get(k) for k in i})
                             == _without_verification_time(i) for i in links)
            if same_party and same_links:
                unchanged.append(previous['id'])
                continue
            if same_party:
                party['source'] = previous['source']
            for link in links:
                old = old_links.get((link['channel'], link['namespace'], link['external_id']))
                if old and _without_verification_time({k: old.get(k) for k in link}) == _without_verification_time(link):
                    link['verified_at'] = old['verified_at']
        schema.party(party, links)
        try:
            result = repository.upsert_party(party, links, who, _id('registry', party, links, who))
        except schema.MatterError as error:
            errors.append({'kind': party['kind'], 'external_key': party['external_key'], 'error': str(error)})
            continue
        saved = result['party']
        by_key[(saved['kind'], saved['external_key'])] = saved
        identities[saved['id']] = {(i['channel'], i['namespace'], i['external_id']): i for i in result['identities']}
        changed.append(saved['id'])
    return {'success': not errors, 'changed': changed, 'unchanged': unchanged,
            'errors': errors, 'invalid': invalid, 'parties': list(by_key.values())}


def owner_roles(task, parties):
    """Resolve only one active directory employee matching the explicitly recorded owner."""
    owner = str(task.get('owner') or '').strip()
    matches = [p for p in parties if p.get('kind') == 'employee' and p.get('active') is True
               and (p.get('source') or {}).get('system') == 'directory'
               and str(p.get('display_name') or '').strip() == owner]
    if not owner or len(matches) != 1:
        return {'roles': [], 'unresolved': True, 'owner': owner, 'reason': '负责人未能唯一匹配可信目录'}
    return {'roles': [{'party_id': matches[0]['id'], 'role': 'owner'}], 'unresolved': False, 'owner': owner}


def link_directory_identity(actor, directory_id, channel, namespace, external_id):
    """Archive a broker-verified channel binding for one already registered employee.

    The trusted caller has matched the real channel sender to a fresh directory.
    Neither this helper nor its caller may resolve the employee by display name.
    """
    who = _actor(actor)
    schema._text(directory_id, 300)
    schema._text(namespace, 300)
    schema._text(external_id, 500)
    if channel not in ('erp', 'feishu', 'wecom', 'email') or not store.ok():
        raise schema.MatterError('Verified directory channel storage is unavailable')
    rows = store.select('coo_party', {'select': '*', 'kind': 'eq.employee',
                                    'external_key': 'eq.directory:' + directory_id, 'limit': '2'})
    if not isinstance(rows, list) or len(rows) != 1:
        raise schema.MatterError('Directory employee has not been uniquely registered')
    party = rows[0]
    if party.get('active') is not True or (party.get('source') or {}).get('system') != 'directory' \
            or party['source'].get('record_id') != directory_id:
        raise schema.MatterError('Directory employee is inactive or its source does not match')
    linked = store.select('coo_party_identity', {'select': '*', 'channel': 'eq.' + channel,
        'namespace': 'eq.' + namespace, 'external_id': 'eq.' + external_id, 'limit': '2'})
    if not isinstance(linked, list) or len(linked) > 1:
        raise schema.MatterError('Channel identity lookup is incomplete')
    if linked:
        if linked[0].get('party_id') != party['id']:
            raise schema.MatterError('Channel identity already belongs to another registered party')
        return {'success': True, 'party': party, 'identity': linked[0], 'reused': True}
    identity = {'channel': channel, 'namespace': namespace, 'external_id': external_id,
                'verified_at': _now(), 'source': {'system': 'directory', 'record_id': directory_id}}
    # Omit profile/active so SQL preserves the locked row's latest values. Other
    # channels remain intact because the RPC only adds or re-verifies identities.
    value = {key: party[key] for key in ('id', 'kind', 'external_key', 'display_name', 'source')}
    result = repository.upsert_party(value, [identity], who,
        _id('directory-channel', directory_id, channel, namespace, external_id, who))
    confirmed = [i for i in result['identities'] if i['channel'] == channel and i['namespace'] == namespace
                 and i['external_id'] == external_id and i['party_id'] == party['id']]
    if len(confirmed) != 1:
        raise schema.MatterError('Directory channel binding was not confirmed')
    return {'success': True, 'party': result['party'], 'identity': confirmed[0], 'reused': False}


def import_progress(tasks, progress_rows, actor):
    """Append missing immutable reports; preserve prior grouped imports and original provenance."""
    who = _actor(actor)
    by_number = {schema.task_no(t['task_no']): t for t in tasks}
    grouped, skipped, invalid = {}, [], []
    existing = {}
    for event in repository.imported_events(by_number):
        if event['payload'].get('origin') == 'coo-progress-history':
            for report in event['payload'].get('reports', []):
                existing[(event['task_no'], event['kind'], _hash(report))] = event['id']
    for row in progress_rows:
        if not isinstance(row, dict):
            invalid.append({'reason': 'progress row is not an object'})
            continue
        number = row.get('ref')
        if number not in by_number:
            skipped.append(str(row.get('id') or row.get('item_key') or ''))
            continue
        history = row.get('history') or []
        if not isinstance(history, list):
            invalid.append({'task_no': number, 'reason': 'history is not an array'})
            continue
        row_id = str(row.get('id') or row.get('item_key') or _hash({'ref': number, 'owner': row.get('owner_name')}))
        for original in history:
            if not isinstance(original, dict):
                invalid.append({'task_no': number, 'reason': 'history entry is not an object'})
                continue
            report = {key: original[key] for key in ('kind', 'text', 'waiting_on', 'by', 'state', 'at', 'evidence') if key in original}
            source = None
            try:
                source = task_progress.normalize_source(original.get('source'))
            except ValueError:
                report['source_invalid'] = True
            if source:
                report['source_provenance'] = source
                event_source = {k: source[k] for k in ('channel', 'source_id', 'chat_id', 'actor_id', 'uri') if k in source}
                kind, occurred = 'imported_progress', source.get('occurred_at')
            else:
                kind, occurred = 'legacy_note', None
                event_source = {'channel': 'system', 'source_id': 'legacy-progress:' + row_id + ':' + _hash(report)}
            imported = {'original_record_id': row_id, 'original_recorded_at': original.get('at'),
                        'original_actor': original.get('by'), 'report': report}
            group_key = (number, kind, _hash(imported))
            # One derived report has its own immutable key. The original message
            # ID and sender remain in provenance; new reports do not rewrite it.
            grouped[group_key] = {'schema_version': 1, 'kind': kind, 'occurred_at': occurred,
                'source': {**event_source, 'source_id': 'legacy-report:' + _hash(group_key)},
                'payload': {'origin': 'coo-progress-history', 'reports': [imported]}}
    imported, errors = [], []
    for group_key, event in sorted(grouped.items()):
        number = group_key[0]
        if group_key in existing:
            imported.append({'task_no': number, 'event_id': existing[group_key], 'kind': event['kind']})
            continue
        try:
            receipt = repository.append_event(number, event, who, _id('progress', number, event, who))
        except (schema.MatterError, repository.requests.RequestException) as error:
            errors.append({'task_no': number, 'source_id': event['source']['source_id'], 'error': str(error)})
            continue
        imported.append({'task_no': number, 'event_id': receipt['event']['id'], 'kind': event['kind']})
    return {'success': not errors and not invalid, 'imported': imported, 'skipped': skipped, 'invalid': invalid, 'errors': errors}
