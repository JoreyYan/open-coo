# -*- coding: utf-8 -*-
"""Ambient risk sensor for internal Feishu groups when colleagues report anomalies without @David."""
import json
import os
import re
import time

import feishu
from david_identity import autonomy_enabled

_RISK_RE = re.compile(
    r'(?:不良|失效|异常|超标|超规|击穿|局放|炸机|烧毁|冒烟|短路|开裂|混批|混料|漏测|漏检|'
    r'断流|停线|退货|拒收|客诉|批量|返工|报废|缺料|断料|没入库|未入库|账实不符|'
    r'再次测.{0,8}(?:NG|不过|不良|失败)|复测.{0,8}(?:NG|不过|不良|失败))',
    re.IGNORECASE,
)


def setup(db):
    """Persist ambient group risk triage decisions across restarts."""
    db.execute('''CREATE TABLE IF NOT EXISTS group_risk_events(
        event_id TEXT PRIMARY KEY,
        chat_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        speaker_id TEXT NOT NULL,
        created_at REAL NOT NULL,
        intervene INTEGER,
        job_id TEXT
    )''')
    db.commit()


def allowed_chats():
    """Only watch the main internal group and explicitly configured internal operational chats."""
    chats = {feishu.MAIN_CHAT_ID} if getattr(feishu, 'MAIN_CHAT_ID', '') else set()
    extra = os.getenv('COO_INTERNAL_WATCH_CHATS', '')
    for item in extra.split(','):
        cid = item.strip()
        if cid:
            chats.add(cid)
    return chats


def has_risk_signal(text):
    """Fast local pre-filter so normal conversation incurs zero model calls."""
    s = str(text or '').strip()
    if len(s) < 8 or len(s) > 4000:
        return False
    return bool(_RISK_RE.search(s))


def inspect_unmentioned(transport, event_id, event, user):
    """Triage unmentioned internal group messages carrying concrete operational risk signals."""
    if not autonomy_enabled():
        return False
    if os.getenv('SOAI_AMBIENT_GROUP_RISK', 'on').strip().lower() in ('off', 'false', '0'):
        return False
    msg = event.get('message') or {}
    chat_id = msg.get('chat_id') or ''
    if msg.get('chat_type') != 'group' or chat_id not in allowed_chats():
        return False
    if msg.get('message_type') not in ('text', 'post'):
        return False

    from message_intake import normalized, recent_evidence
    norm = normalized(event, {user['feishuOpenId']: user['name']})
    text = (norm.get('text') or '').strip()
    if not has_risk_signal(text):
        return False

    now = time.time()
    cooldown = int(os.getenv('COO_GROUP_RISK_COOLDOWN_SECONDS', '180'))
    with transport.lock:
        existing = transport.db.execute(
            'SELECT intervene, job_id FROM group_risk_events WHERE event_id=?', (event_id,)
        ).fetchone()
        if existing is not None:
            return bool(existing['intervene'])
        recent_fire = transport.db.execute(
            'SELECT created_at FROM group_risk_events WHERE chat_id=? AND intervene=1 ORDER BY created_at DESC LIMIT 1',
            (chat_id,),
        ).fetchone()
        if recent_fire and (now - float(recent_fire['created_at'])) < cooldown:
            return False

    recent = [
        {'speaker': r['sender_id'], 'text': (r.get('text') or '')[:1000], 'time': r.get('msg_time')}
        for r in recent_evidence(transport, event, limit=10)
    ]
    payload = {
        'event_id': event_id,
        'chat_id': chat_id,
        'message_id': msg.get('message_id') or '',
        'speaker_id': user['id'],
        'speaker_name': user['name'],
        'speaker_open_id': user['feishuOpenId'],
        'text': text[:3000],
        'recent': recent,
    }
    decision = transport.call('POST', '/group-risk-triage', user, 'feishu', payload)
    intervene = bool(decision.get('intervene'))
    job_id = decision.get('job_id')
    with transport.lock, transport.db:
        transport.db.execute(
            'INSERT OR REPLACE INTO group_risk_events(event_id,chat_id,message_id,speaker_id,created_at,intervene,job_id) VALUES(?,?,?,?,?,?,?)',
            (event_id, chat_id, payload['message_id'], user['id'], now, int(intervene), job_id),
        )
    return intervene
