"""Resolve actual communication senders through verified, channel-scoped identities."""
from email.utils import parseaddr


CHANNELS = ('feishu', 'wecom', 'email', 'inquiry')


def source_person(event, people, identities):
    """The event registrar and mentioned recipients never establish who spoke."""
    source = event.get('source') or {}
    channel = source.get('channel')
    payload = event.get('payload') or {}
    record = payload.get('record') or {}
    if not isinstance(record, dict):
        record = {}
    external_id = source.get('actor_id') or record.get('sender_id') or ''
    unresolved = {'verified': False, 'channel': channel or 'system', 'external_id': external_id,
                  'reason': '原始发送者尚未匹配到唯一可信身份'}
    if channel not in CHANNELS:
        return None
    if source.get('actor_id') and record.get('sender_id') and source['actor_id'] != record['sender_id']:
        return {**unresolved, 'reason': '来源发送者标识不一致，保留待核验'}
    if channel == 'feishu':
        namespace = 'soai-feishu'
    elif channel == 'wecom':
        bot_id = record.get('wecom_bot_id')
        if not isinstance(bot_id, str) or not bot_id.strip():
            return {**unresolved, 'reason': '未记录企微机器人范围，不能跨组织猜测身份'}
        namespace = 'wecom-bot:' + bot_id
    elif channel == 'email':
        raw_from = str(record.get('from') or '')
        external_id = parseaddr(raw_from)[1].strip().casefold() or raw_from
        unresolved['external_id'] = external_id
        if record.get('sender_identity_verified') is not True:
            candidates = [i for i in identities if i.get('channel') == 'email'
                          and i.get('namespace') == 'email-address' and i.get('external_id') == external_id
                          and i.get('verified_at')]
            if len(candidates) == 1:
                candidate = [p for p in people if p.get('id') == candidates[0].get('party_id')]
                if len(candidate) == 1:
                    unresolved['candidate_display_name'] = candidate[0]['display_name']
            return {**unresolved, 'reason': '邮件发件地址尚未核验，不据此认定员工身份'}
        namespace = 'email-address'
    else:
        return {**unresolved, 'reason': '问询原回复的发送者尚未核验'}
    if not isinstance(external_id, str) or not external_id:
        return unresolved
    matches = [i for i in identities if i.get('channel') == channel and i.get('namespace') == namespace
               and i.get('external_id') == external_id and i.get('verified_at')]
    if len(matches) != 1:
        return unresolved
    parties = [p for p in people if p.get('id') == matches[0].get('party_id')]
    if len(parties) != 1:
        return unresolved
    party = parties[0]
    return {'verified': True, 'party_id': party['id'], 'display_name': party['display_name'],
            'channel': channel, 'namespace': namespace, 'external_id': external_id}


def interaction_index(events, people, identities):
    """Index verified senders by original task without reassigning its owner or plan roles."""
    result = {}
    for event in events:
        sender = source_person(event, people, identities)
        if sender and sender['verified']:
            result.setdefault(event['task_no'], set()).add(sender['party_id'])
    return {task: sorted(ids) for task, ids in result.items()}


def with_identities(people, identities):
    return [{**p, 'identities': [i for i in identities if i['party_id'] == p['id']]} for p in people]
