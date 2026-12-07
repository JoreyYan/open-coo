# -*- coding: utf-8 -*-
"""群消息入库:按水位增量拉每个群的消息,归一化后写 feishu_msg。

只追加,不改正文;message_id 唯一,重复拉不会写两遍(水位还故意往回压 5 分钟防时钟偏移,
重复的部分靠唯一键吃掉)。

为什么不靠事件推送:飞书的事件推送在群里只给"@机器人"的消息,不 @ 的一句都收不到。
这个模块走的是读历史接口,给的是整群——"6 小时看一遍群里说了什么"靠它。
"""
import os
import re
import json
import time
from datetime import datetime, timezone, timedelta

import feishu
import store

FIRST_HOURS = int(os.getenv('COO_POLL_FIRST_HOURS', '24'))   # 首次见到一个群,往回拉多久
MAX_PAGES = int(os.getenv('COO_POLL_MAX_PAGES', '20'))       # 每群每轮最多翻几页(50 条/页)
OVERLAP_SEC = 300                                            # 水位回压,防时钟偏移漏消息
BATCH = 200

_URL_RE = re.compile(r'https?://[^\s"\'<>）)】\]]+')
_EMPTY = {'image': '[图片]', 'audio': '[语音]', 'media': '[视频]', 'sticker': '[表情]',
          'interactive': '[卡片]', 'share_chat': '[群名片]', 'share_user': '[个人名片]',
          'merge_forward': '[合并转发]', 'system': '[系统消息]', 'todo': '[任务]', 'calendar': '[日程]'}


def _iso(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).isoformat()
    except Exception:
        return datetime.now(timezone.utc).isoformat()


def _flatten(msg_type, body):
    """把各种消息类型拍平成一段正文 + 文件清单。拍平是为了后面能一句 ilike 搜到。"""
    if not body.get('content') and any(isinstance(body.get(k), dict) for k in ('zh_cn', 'en_us')):
        body = body.get('zh_cn') or body.get('en_us')
    files, text = [], ''
    if msg_type == 'text':
        text = body.get('text') or ''
    elif msg_type == 'post':
        buf = []
        for line in (body.get('content') or []):
            for seg in (line or []):
                if seg.get('tag') == 'img' and seg.get('image_key'):
                    files.append({'file_name': seg['image_key'] + '.png', 'file_key': seg['image_key'], 'kind': 'image'})
                    buf.append('[图片]')
                if seg.get('tag') == 'a':
                    buf.append(seg.get('text') or seg.get('href') or '')
                    if seg.get('href'):
                        buf.append(' ' + seg['href'] + ' ')
                else:
                    buf.append(seg.get('text') or '')
                    if seg.get('href'):
                        buf.append(' ' + seg['href'] + ' ')
        text = ' '.join(x for x in buf if x)
        if body.get('title'):
            text = body['title'] + ' ' + text
    elif msg_type == 'image' and body.get('image_key'):
        text = '[图片]'
        files.append({'file_name': body['image_key'] + '.png', 'file_key': body['image_key'], 'kind': 'image'})
    elif msg_type in ('file', 'media', 'audio'):
        fn = body.get('file_name') or ''
        text = fn or _EMPTY.get(msg_type, f'[{msg_type}]')
        if body.get('file_key'):
            files.append({'file_name': fn, 'file_key': body['file_key'], 'kind': msg_type})
    else:
        text = _EMPTY.get(msg_type, f'[{msg_type}]')
    text = re.sub(r'\s+', ' ', text or '').strip()
    return text, files, _URL_RE.findall(text)


def normalize(m, chat_id, chat_name, names):
    """一条飞书消息 → feishu_msg 的一行。names 是 open_id → 姓名。"""
    try:
        body = json.loads((m.get('body') or {}).get('content') or '{}')
    except Exception:
        body = {}
    msg_type = m.get('msg_type') or ''
    text, files, urls = _flatten(msg_type, body)
    s = m.get('sender') or {}
    sid = s.get('id') or ''
    if s.get('sender_type') == 'app':
        sender_name = '应用'
    else:
        sender_name = names.get(sid) or ''
    mentions = [
        {'name': x.get('name'), 'id': x.get('id') if isinstance(x.get('id'), dict) else {'open_id': str(x.get('id') or '')}}
        for x in (m.get('mentions') or []) if isinstance(x, dict)
    ]
    # 被 @ 的人名也并进正文,否则搜"谁被点过"搜不到
    if mentions:
        mn = ' '.join(f"@{x['name']}" for x in mentions if x.get('name'))
        if mn:
            text = (text + ' ' + mn).strip()
    return {'message_id': m.get('message_id'), 'chat_id': chat_id, 'chat_name': chat_name,
            'sender_id': sid, 'sender_name': sender_name, 'sender_type': s.get('sender_type'),
            'msg_type': msg_type, 'text': text, 'urls': urls, 'files': files, 'mentions': mentions,
            'msg_time': _iso(m.get('create_time') or 0), 'raw': body}


def row_from_event(ev, chat_name=None, names=None):
    """飞书事件推送里的那条消息 → feishu_msg 的一行。
    让"被 @ 的那条"立刻进台账,不用等 6h 那轮 —— 会话里提到的上下文要当场就在。
    事件推送的字段名和读历史接口不一样(sender.sender_id.open_id / message.message_type),
    所以单独写一个,不硬套 normalize()。"""
    msg = ev.get('message') or {}
    s = ev.get('sender') or {}
    sid = (s.get('sender_id') or {}).get('open_id') or ''
    try:
        body = json.loads(msg.get('content') or '{}')
    except Exception:
        body = {}
    mt = msg.get('message_type') or ''
    text, files, urls = _flatten(mt, body)
    mentions = [
        {'name': x.get('name'), 'id': x.get('id') if isinstance(x.get('id'), dict) else {'open_id': str(x.get('id') or '')}}
        for x in (msg.get('mentions') or []) if isinstance(x, dict)
    ]
    if mentions:
        mn = ' '.join(f"@{x['name']}" for x in mentions if x.get('name'))
        if mn:
            text = (text + ' ' + mn).strip()
    sender_name = '应用' if s.get('sender_type') == 'app' else ((names or {}).get(sid) or '')
    return {'message_id': msg.get('message_id'), 'chat_id': msg.get('chat_id'), 'chat_name': chat_name,
            'sender_id': sid, 'sender_name': sender_name, 'sender_type': s.get('sender_type'),
            'msg_type': mt, 'text': text, 'urls': urls, 'files': files, 'mentions': mentions,
            'msg_time': _iso(msg.get('create_time')), 'raw': body}


def poll_one(chat_id, chat_name=None, names=None):
    """拉一个群的增量。返回 {added, latest, error}。"""
    st = store.poll_state(chat_id)
    tm = time.time()
    if st and st.get('last_msg_time'):
        try:
            start = datetime.fromisoformat(str(st['last_msg_time']).replace('Z', '+00:00')).timestamp() - OVERLAP_SEC
        except Exception:
            start = tm - FIRST_HOURS * 3600
    else:
        start = tm - FIRST_HOURS * 3600

    try:
        msgs = feishu.messages(chat_id, start_time=start, end_time=tm, max_pages=MAX_PAGES)
    except Exception as e:
        store.poll_save(chat_id, chat_name, ok_=False, error=str(e),
                        msg_count=(st or {}).get('msg_count') or 0)
        return {'added': 0, 'error': str(e)}

    if names is None:
        try:
            names = {m['open_id']: m['name'] for m in feishu.members(chat_id)}
        except Exception:
            names = {}

    rows, seen, latest = [], set(), None
    for m in msgs:
        mid = m.get('message_id')
        if not mid or mid in seen:
            continue
        seen.add(mid)
        row = normalize(m, chat_id, chat_name, names)
        rows.append(row)
        t = row['msg_time']
        if not latest or t > latest:
            latest = t

    added = 0
    for i in range(0, len(rows), BATCH):
        added += store.upsert_msgs(rows[i:i + BATCH])

    store.poll_save(chat_id, chat_name, last_msg_time=latest, ok_=True,
                    msg_count=((st or {}).get('msg_count') or 0) + len(rows))
    return {'added': len(rows), 'latest': latest, 'error': None}


def poll(chat_id=None, chat_name=None):
    """一轮:默认把所有机器人所在的群都过一遍。"""
    if not store.ok():
        return {'ok': False, 'error': 'SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY 未配置,台账写不进去'}
    only = [x.strip() for x in (os.getenv('COO_POLL_CHATS') or '').split(',') if x.strip()]
    try:
        chats = feishu.chats()
    except Exception as e:
        return {'ok': False, 'error': f'读群列表失败: {e}'}
    if chat_id:
        chats = [{'chat_id': chat_id, 'name': chat_name or ''}]
    elif only:
        chats = [c for c in chats if c['chat_id'] in only]

    out, total = [], 0
    for c in chats:
        r = poll_one(c['chat_id'], c.get('name'))
        total += r.get('added') or 0
        out.append({'chat': c.get('name'), **r})
    return {'ok': True, 'chats': len(chats), 'added': total, 'detail': out,
            'at': datetime.now(timezone(timedelta(hours=8))).isoformat()}


def recent_files(days=7, limit=50):
    """最近群里发的文件,给"有没有 8D 报告"这类问题做候选。"""
    return store.group_files(None, days=days, limit=limit)
