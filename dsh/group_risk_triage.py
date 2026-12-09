# -*- coding: utf-8 -*-
"""Ambient COO sensor for internal Feishu groups: operational risks, colleague data blockers, and leader directives."""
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

_RESCUE_RE = re.compile(
    r'(?:不知道是什么|看不出是什么|只有编码|没有名称|没写名称|查不到|找不到|对不上|'
    r'谁知道.{0,18}(?:料号|编码|型号|哪一单|库存|是什么)|'
    r'哪一单|哪个料号|什么料号|对应.{0,10}(?:料号|型号|名称|编码)|'
    r'有库存吗|多少库存|还有多少.{0,8}(?:库存|现货|料)|什么时候到货|到货了(?:吗|没))',
    re.IGNORECASE,
)

_DIRECTIVE_RE = re.compile(
    r'(?:先把.{1,28}(?:搞好|做好|弄好|跑通|落实|建好|配好|清完)|'
    r'填一下.{0,16}(?:表|文档|问卷|链接|权限)|'
    r'给你们(?:增加|开通?|配置?).{1,20}权限|'
    r'本周.{0,20}(?:前|内)?(?:完成|搞好|做好|上线|落实|弄完|清完)|'
    r'下周.{0,12}前.{0,16}(?:完成|搞好|落实|出)|'
    r'周[一二三四五六日天](?:前|下班前).{0,18}(?:发|给|交|出|完成|搞好|落实|清完)|'
    r'(?:今天|明天|后天|月底)(?:下班)?前.{1,22}(?:发|给|交|出|完成|搞定|确认|清完)|'
    r'抓紧(?:时间)?(?:办|处理|落实|跟进|填|核对))',
    re.IGNORECASE,
)


def setup(db):
    """Persist ambient group triage decisions across restarts."""
    db.execute('''CREATE TABLE IF NOT EXISTS group_risk_events(
        event_id TEXT PRIMARY KEY,
        chat_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        speaker_id TEXT NOT NULL,
        created_at REAL NOT NULL,
        intervene INTEGER,
        job_id TEXT,
        signal_kind TEXT
    )''')
    cols = {row[1] for row in db.execute('PRAGMA table_info(group_risk_events)').fetchall()}
    if 'signal_kind' not in cols:
        db.execute('ALTER TABLE group_risk_events ADD COLUMN signal_kind TEXT')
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


def classify_group_signal(text):
    """Fast local pre-filter classifying unmentioned messages into 3 high-value COO signals (or None)."""
    s = str(text or '').strip()
    if len(s) < 6 or len(s) > 4000:
        return None
    if _RISK_RE.search(s):
        return 'operational_risk'
    if _RESCUE_RE.search(s):
        return 'data_rescue'
    if _DIRECTIVE_RE.search(s):
        return 'directive_capture'
    return None


def has_risk_signal(text):
    """Fast local pre-filter so normal conversation incurs zero model calls."""
    return classify_group_signal(text) is not None


def inspect_unmentioned(transport, event_id, event, user):
    """Triage unmentioned internal group messages carrying operational risks, data blockers, or leader directives."""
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
    signal_kind = classify_group_signal(text)
    if not signal_kind:
        return False

    now = time.time()
    cooldown = int(os.getenv('COO_GROUP_RISK_COOLDOWN_SECONDS', '45'))
    with transport.lock:
        existing = transport.db.execute(
            'SELECT intervene, job_id FROM group_risk_events WHERE event_id=?', (event_id,)
        ).fetchone()
        if existing is not None:
            return bool(existing['intervene'])
        recent_fire = transport.db.execute(
            '''SELECT created_at FROM group_risk_events
               WHERE chat_id=? AND intervene=1 AND COALESCE(signal_kind,'operational_risk')=?
               ORDER BY created_at DESC LIMIT 1''',
            (chat_id, signal_kind),
        ).fetchone()
        if recent_fire and (now - float(recent_fire['created_at'])) < cooldown:
            return False

    mentions = [
        m.get('name')
        for m in (msg.get('mentions') or [])
        if isinstance(m, dict) and m.get('name')
    ]
    recent = [
        {
            'message_id': r.get('message_id'),
            'speaker': r['sender_id'],
            'text': (r.get('text') or '')[:1000],
            'time': r.get('msg_time'),
            **({'files': r['files']} if r.get('files') else {}),
        }
        for r in recent_evidence(transport, event, limit=10)
    ]
    payload = {
        'event_id': event_id,
        'chat_id': chat_id,
        'message_id': msg.get('message_id') or '',
        'speaker_id': user['id'],
        'speaker_name': user['name'],
        'speaker_open_id': user['feishuOpenId'],
        'signal_hint': signal_kind,
        'mentions': mentions,
        'files': norm.get('files') or [],
        'text': text[:3000],
        'recent': recent,
    }
    decision = transport.call('POST', '/group-risk-triage', user, 'feishu', payload)
    intervene = bool(decision.get('intervene'))
    resolved_kind = decision.get('kind') or signal_kind
    job_id = decision.get('job_id')
    with transport.lock, transport.db:
        transport.db.execute(
            'INSERT OR REPLACE INTO group_risk_events(event_id,chat_id,message_id,speaker_id,created_at,intervene,job_id,signal_kind) VALUES(?,?,?,?,?,?,?,?)',
            (event_id, chat_id, payload['message_id'], user['id'], now, int(intervene), job_id, resolved_kind),
        )
    return intervene
