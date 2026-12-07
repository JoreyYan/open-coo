"""Attach exact task references from captured messages without guessing topic ownership."""
import coo_config  # 本公司配置(值在 coo/site_config.json)
import re
import os

import identity
import matter_service as service
import matter_store as repository
import matter_verifier as verifier
import store


def messages(rows):
    """Ingest already captured Feishu originals and immediately recheck registered conditions."""
    if not service.enabled():
        return {'linked': 0, 'checked': 0}
    actor = identity.Actor(email=coo_config.get('SOAI_ERP_SERVICE_EMAIL'), name='David Zhang / COO',
                           roles=frozenset({'admin'}), surface='system', trace='matter-message-ingest')
    linked = checked = 0
    for row in rows:
        if not row.get('message_id') or not row.get('text'):
            continue
        refs = sorted(set(re.findall(r'(?<![A-Za-z0-9])T-\d{8}-\d+(?![A-Za-z0-9])', row['text'])))
        for ref in refs:
            tasks = store.select('harness_task', {'select': 'task_no', 'task_no': 'eq.' + ref})
            if len(tasks) != 1:
                continue
            # Capture immutable source content, not ingestion AI-state or poll timestamps.
            record = {k: row.get(k) for k in ('message_id', 'chat_id', 'sender_id', 'sender_name',
                                             'text', 'files', 'urls', 'msg_time')}
            revision = verifier.fingerprint(record)
            source = {k: v for k, v in {'channel': 'feishu', 'source_id': row['message_id'] + ':version:' + revision,
                      'chat_id': row.get('chat_id'), 'actor_id': row.get('sender_id')}.items() if v}
            # msg_time is the original send time; it cannot date an edit. The
            # database records when this content version was captured.
            event = {'schema_version': 1, 'kind': 'message_received', 'occurred_at': None,
                     'source': source, 'payload': {'record': record, 'association': '本内容版本原文包含准确任务号',
                         'source_message_id': row['message_id'], 'content_revision': revision,
                         'original_sent_at': row.get('msg_time'),
                         'time_note': '原发送时间不代表编辑时间；本内容版本的编辑发生时间未提供，登记时间为版本捕获时间'}}
            key = service.operation_id('message', ref, row['message_id'], revision)
            if not repository.get_receipt(key):
                repository.append_event(ref, event, service.actor_record(actor), key)
                linked += 1
            if os.getenv('SOAI_DAVID_AUTONOMY') == 'on':
                service.verify(ref, actor, 'message-verify:' + key, close=True)
                checked += 1
    return {'linked': linked, 'checked': checked}
