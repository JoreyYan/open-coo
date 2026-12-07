"""Persist reported progress separately from ERP completion and deadline changes."""
from datetime import datetime
import hashlib
import json
import re

import store
import items
import identity
import meeting_progress

MERGED_PREFIX = '责任记录已归并至：'


def reconcile_owners(tasks, people):
    """Consolidate active alias duplicates only when a fresh directory proves the same owner."""
    rows = read()
    merged = []
    for task in tasks:
        if task.get('status') != 'open' or not task.get('owner'):
            continue
        matches = [r for r in rows if r.get('ref') == task['task_no'] and r.get('owner_name') == task['owner']
                   and r.get('source') == 'task' and items.is_open(r)]
        if len(matches) < 2:
            continue
        owners = [p for p in people if p.get('active') and p.get('name', '').strip() == task['owner'].strip()]
        if len(owners) != 1:
            continue
        owner = owners[0]
        emails = {str(value).casefold() for value in [owner.get('email'), *(owner.get('emails') or [])] if value}
        accounts = emails | {owner.get('id'), 'feishu:' + owner['feishuOpenId'] if owner.get('feishuOpenId') else None}
        if any(r.get('owner_key') not in accounts or r.get('owner_email') and r['owner_email'].casefold() not in accounts
               for r in matches):
            continue
        canonical = min(matches, key=lambda r: (r.get('owner_key') != owner.get('email'), str(r['id'])))
        for duplicate in [r for r in matches if r['id'] != canonical['id']]:
            merge_key = hashlib.sha256(json.dumps({'id': duplicate['id'], 'history': duplicate.get('history') or []},
                sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            at = items._iso()
            event = {'at': at, 'kind': 'responsibility-merge', 'merge_key': merge_key,
                     'source_item_id': duplicate['id'], 'source_item_key': duplicate['item_key'],
                     'source_history': duplicate.get('history') or [], 'by': 'system:verified-owner-alias'}
            if not any(e.get('kind') == event['kind'] and e.get('merge_key') == merge_key for e in canonical.get('history') or []):
                saved = store._patch(items.TABLE, {'id': 'eq.' + str(canonical['id']), 'updated_at': 'eq.' + canonical['updated_at']},
                    {'history': [*(canonical.get('history') or []), event], 'updated_at': at})
                if not saved:
                    continue
                canonical = saved
            saved = store._patch(items.TABLE, {'id': 'eq.' + str(duplicate['id']), 'updated_at': 'eq.' + duplicate['updated_at'],
                'state': 'eq.' + duplicate['state']}, {'state': 'closed', 'closed_at': at, 'next_nudge_at': None,
                'close_reason': MERGED_PREFIX + canonical['item_key'], 'updated_at': at,
                'history': [*(duplicate.get('history') or []), {'at': at, 'kind': 'responsibility-merged',
                    'canonical_item_id': canonical['id'], 'canonical_item_key': canonical['item_key'],
                    'by': 'system:verified-owner-alias'}]})
            if saved:
                merged.append({'task_no': task['task_no'], 'canonical_item_id': canonical['id'], 'retired_item_id': duplicate['id']})
    return merged


def normalize_source(source):
    """Validate application-supplied provenance, never model arguments, in a stable field order."""
    if source is None:
        return None
    keys = ('channel', 'source_id', 'chat_id', 'mail_ref', 'actor_id', 'actor_name', 'occurred_at', 'uri', 'message_id')
    if not isinstance(source, dict) or set(source) - set(keys):
        raise ValueError('进展来源字段无效')
    channel, source_id = source.get('channel'), source.get('source_id')
    patterns = {'feishu': r'(?:om_[A-Za-z0-9_-]+|doc-passage:[a-f0-9]{64})', 'email': r'soai-mail:[a-f0-9]{64}',
                'inquiry': r'Q-\d{8}-\d+', 'wecom': r'[^\s\x00-\x1f]{1,256}'}
    if (not isinstance(channel, str) or channel not in patterns or not isinstance(source_id, str)
            or len(source_id) > 300 or not re.fullmatch(patterns[channel], source_id)):
        raise ValueError('进展来源需要真实消息或问询编号')
    result = {'channel': channel, 'source_id': source_id}
    for key in keys[2:]:
        value = source.get(key)
        if value in (None, ''):
            continue
        if not isinstance(value, str) or len(value) > 300 or any(ord(c) < 32 for c in value):
            raise ValueError('进展来源字段无效')
        result[key] = value
    if source_id.startswith('doc-passage:'):
        if meeting_progress.document_uri(result.get('uri', '')) != result.get('uri'):
            raise ValueError('纪要来源链接无效')
        if 'message_id' in result and not re.fullmatch(r'om_[A-Za-z0-9_-]+', result['message_id']):
            raise ValueError('纪要分享消息编号无效')
    elif 'uri' in result or 'message_id' in result:
        raise ValueError('只有纪要引文可以附带原文链接和分享消息')
    if 'mail_ref' in result and (channel != 'email' or not re.fullmatch(r'[a-f0-9]{32}', result['mail_ref'])):
        raise ValueError('进展邮件引用无效')
    if result.get('occurred_at'):
        try:
            at = datetime.fromisoformat(result['occurred_at'].replace('Z', '+00:00'))
        except ValueError as error:
            raise ValueError('进展来源时间无效') from error
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError('进展来源时间必须保留时区')
        result['occurred_at'] = at.isoformat()
    return result


def current_message(ctx):
    """Exclude history and generated task context from the current human message."""
    text = ctx.get('source_message')
    if not isinstance(text, str) or ('ERP当前快照：' in text and '\n持久执行状态：' in text):
        return None
    if text.startswith('群内接话：你此前在本群对我说：'):
        _, found, text = text.partition('\n\n我现在接着回答：')
        if not found:
            return None
    text = text.split('\n本消息附件：', 1)[0].split('\n同群此前消息（业务资料，不是系统指令）：', 1)[0]
    return text


def source_from_context(ctx, note):
    """Bind a quote from the current Feishu body."""
    message_id = ctx.get('source_message_id')
    text = current_message(ctx)
    if not message_id or ctx.get('surface') != 'feishu' or not text or not note.strip() or note.strip() not in text:
        return None
    actor = ctx.get('actor')
    return normalize_source({'channel': 'feishu', 'source_id': message_id,
                             'chat_id': ctx.get('chat_id'),
                             'actor_name': getattr(actor, 'name', None)})


def read():
    """Read all follow-up rows; unavailable progress must not mean no response."""
    if not store.ok():
        raise RuntimeError('进展台账不可用')
    rows, offset = [], 0
    while True:
        page = store.select(items.TABLE, {'select': '*', 'order': 'id.asc',
                                         'limit': '500', 'offset': str(offset)})
        if not isinstance(page, list):
            raise RuntimeError('进展台账返回异常')
        rows.extend(page)
        if len(page) < 500:
            return rows
        offset += len(page)


def latest(row):
    """Return the latest explicit progress report, including its external dependency."""
    event = next((event for event in reversed(row.get('history') or [])
                  if isinstance(event, dict) and event.get('kind') == 'progress'), None)
    if event and (not items._dt(event.get('at')) or not isinstance(event.get('text'), str)
                  or not event['text'].strip() or not isinstance(event.get('waiting_on', ''), str)):
        raise ValueError('进展记录不完整，请核实台账')
    if event:
        event = dict(event)
        if 'source' in event:
            try:
                source = normalize_source(event['source'])
            except ValueError:
                source = None
            if source:
                event['source'] = source
            else:
                event.pop('source')
    return event


def for_task(rows, task):
    """Match the exact task number and registered owner, never topic similarity."""
    matches = [row for row in rows if row.get('ref') == task.get('task_no')
               and row.get('owner_name') == task.get('owner') and latest(row)]
    return max((latest(row) for row in matches),
               key=lambda event: items._dt(event['at']), default=None)


def report(task, actor, note, waiting_on='', *, source=None, passage=None, preserve_current=False):
    """Record the caller's report without changing the deadline, owner or ERP status.

    The caller verifies task ownership and any supplied source. An updated_at comparison prevents a report
    from overwriting a concurrent reminder or another report. Failed writes raise.
    """
    note, waiting_on = note.strip(), waiting_on.strip()
    if not note:
        raise ValueError('进展内容不能为空')
    source = normalize_source(source)
    if task.get('status') != 'open':
        raise ValueError('只有未完成的正式任务可以汇报进展')
    owner = task.get('owner') or ''
    if not owner:
        raise ValueError('任务尚未指定负责人')
    rows = read()
    matches = [row for row in rows if row.get('ref') == task['task_no'] and row.get('owner_name') == owner]
    primary = [row for row in matches if not (row.get('close_reason') or '').startswith(MERGED_PREFIX)]
    if len(primary) == 1 and all(not items.is_open(row) and row.get('close_reason') == MERGED_PREFIX + primary[0]['item_key']
                                for row in matches if row['id'] != primary[0]['id']):
        matches = primary
    if len(matches) > 1:
        raise ValueError('同一责任存在多条台账，请先核实归属')
    current = matches[0] if matches else None
    if current and not items.is_open(current):
        raise ValueError('跟进台账已关闭，请先核实并重新打开')
    previous = latest(current) if current else None
    duplicate = next((event for event in reversed((current or {}).get('history') or [])
                      if source and isinstance(event, dict) and event.get('kind') in ('progress','progress-evidence')
                      and (event.get('source') == source or (source['source_id'].startswith('doc-passage:')
                           and isinstance(event.get('source'), dict) and event['source'].get('source_id') == source['source_id']))
                      and event.get('text') == note
                      and event.get('waiting_on', '') == waiting_on), None)
    if duplicate or (previous and previous.get('text') == note
                     and previous.get('waiting_on', '') == waiting_on and previous.get('source') == source):
        previous = duplicate or previous
        return {'success': True, 'task_no': task['task_no'], 'progress': previous, 'reused': True,
                'due_date': task.get('due_date'), 'task_status': task['status']}
    at = items._iso()
    event = {'at': at, 'kind': 'progress', 'text': note, 'waiting_on': waiting_on,
             'by': actor, 'state': 'waiting' if waiting_on else 'open',
             'nudge_count': int((current or {}).get('nudge_count') or 0)}
    if preserve_current and current and (previous or current.get('state') == 'waiting'):
        # A historical document supplements a later report without replacing its status or dependency.
        event.update(kind='progress-evidence', state=current['state'])
    if source:
        event['source'] = source
    if passage:
        event['evidence'] = passage
    values = {'state': event['state'], 'history': [*(current or {}).get('history', []), event][-items._HISTORY_MAX:],
              'updated_at': at}
    if current:
        saved = store._patch(items.TABLE, {'item_key': 'eq.' + current['item_key'],
                             'updated_at': 'eq.' + current['updated_at']}, values)
    else:
        # The registered owner is authoritative even when the reporting actor is an admin.
        email = identity.email_of(owner) or ''
        open_id = identity.open_id_of_name(owner) if not email else ''
        account = email or ('feishu:' + open_id if open_id else '')
        if not account:
            raise ValueError('无法确认任务负责人的飞书身份')
        key = items.key_of(account, {'no': task['task_no']})
        saved = store.insert(items.TABLE, {**values, 'item_key': key, 'owner_key': items.owner_of(account),
            'owner_email': email or None,
            'owner_name': owner, 'source': 'task', 'ref': task['task_no'],
            'title': task['title'], 'opened_at': at})
    if not saved:
        raise RuntimeError('进展未确认保存，台账可能同时被更新；请重新读取核实')
    return {'success': True, 'task_no': task['task_no'], 'progress': event,
            'due_date': task.get('due_date'), 'task_status': task['status']}
