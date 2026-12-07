# -*- coding: utf-8 -*-
"""飞书:发群、回复、群成员、机器人身份。用和 ERP 同一个 soai 应用(FEISHU_APP_ID/SECRET)。"""
import coo_config  # 本公司配置(值在 coo/site_config.json)
import os
import json
import time
import requests

_FS = os.getenv('COO_FEISHU_BASE', 'https://open.feishu.cn/open-apis').rstrip('/')
MAIN_CHAT_ID = coo_config.get('HARNESS_CHAT_ID')
_tok = {'v': None, 'exp': 0}
_members = {}
_bot = {'at': 0, 'open_id': None, 'name': None}


def token():
    if _tok['v'] and time.time() < _tok['exp']:
        return _tok['v']
    r = requests.post(f'{_FS}/auth/v3/tenant_access_token/internal',
                      json={'app_id': os.getenv('FEISHU_APP_ID'), 'app_secret': os.getenv('FEISHU_APP_SECRET')},
                      timeout=15).json()
    _tok['v'] = r.get('tenant_access_token')
    _tok['exp'] = time.time() + max(int(r.get('expire') or 3600) - 120, 60)
    if not _tok['v']:
        raise RuntimeError(f'飞书 token 失败: {r}')
    return _tok['v']


def _h():
    return {'Authorization': f'Bearer {token()}', 'Content-Type': 'application/json; charset=utf-8'}


def send_text(chat_id, text):
    """Reject unsolicited group broadcasts; current-conversation replies use reply_text."""
    raise ValueError('所有主动消息只允许私聊，请按实际收件人使用send_dm')


def reply_text(message_id, text):
    r = requests.post(f'{_FS}/im/v1/messages/{message_id}/reply', headers=_h(),
                      json={'msg_type': 'text', 'content': json.dumps({'text': text}, ensure_ascii=False)}, timeout=30).json()
    if r.get('code') != 0:
        raise RuntimeError(f"回复失败 {r.get('code')} {r.get('msg')}")
    return (r.get('data') or {}).get('message_id')


def send_dm(open_id, text):
    """私聊一个人(receive_id_type=open_id)。

    为什么要它:跨人问询和延时任务的结果**不能走主群** —— 那是"某个人问某个人"的内容,
    发进群里等于公开。注意飞书私聊要求对方在应用可用范围内,发不出去会抛,由调用方降级。
    """
    if not open_id:
        raise RuntimeError('没有对方的 open_id,发不了私聊')
    r = requests.post(f'{_FS}/im/v1/messages', headers=_h(), params={'receive_id_type': 'open_id'},
                      json={'receive_id': open_id, 'msg_type': 'text',
                            'content': json.dumps({'text': text}, ensure_ascii=False)}, timeout=30).json()
    if r.get('code') != 0:
        raise RuntimeError(f"私聊失败 {r.get('code')} {r.get('msg')}")
    return (r.get('data') or {}).get('message_id')


def members(chat_id=None, *, refresh=False):
    """Read group members; authorization callers bypass the display cache with refresh=True."""
    chat_id = chat_id or MAIN_CHAT_ID
    c = _members.get(chat_id)
    if not refresh and c and time.time() - c['at'] < 3600:
        return c['items']
    out, pt = [], None
    while True:
        p = {'member_id_type': 'open_id', 'page_size': 100}
        if pt:
            p['page_token'] = pt
        r = requests.get(f'{_FS}/im/v1/chats/{chat_id}/members', headers=_h(), params=p, timeout=30).json()
        if r.get('code') != 0:
            raise RuntimeError(f"读群成员失败 {r.get('code')} {r.get('msg')}")
        d = r.get('data') or {}
        out += [{'name': (m.get('name') or '').strip(), 'open_id': m.get('member_id')} for m in d.get('items') or []]
        pt = d.get('page_token')
        if not d.get('has_more') or not pt:
            break
    _members[chat_id] = {'at': time.time(), 'items': out}
    return out


def open_id_of(name, chat_id=None):
    for m in members(chat_id):
        if m['name'] == name:
            return m['open_id']
    return None


def name_of(open_id, chat_id=None):
    for m in members(chat_id):
        if m['open_id'] == open_id:
            return m['name']
    return ''


def bot_info():
    if _bot['open_id'] and time.time() - _bot['at'] < 86400:
        return _bot
    r = requests.get(f'{_FS}/bot/v3/info', headers=_h(), timeout=15).json()
    b = (r.get('bot') or {}) if r.get('code') == 0 else {}
    _bot.update({'at': time.time(), 'open_id': b.get('open_id'), 'name': b.get('app_name')})
    return _bot


def at(name, chat_id=None):
    oid = open_id_of(name, chat_id)
    return f'<at user_id="{oid}">{name}</at>' if oid else f'@{name}'


# ---- 读历史(台账用)----
# 和事件推送最大的区别:事件推送只给"@机器人"的消息,这两个接口给整群。
# 所以"6 小时看一遍群里说了什么"不依赖任何人 @ 它。

def chats(page_size=100):
    """机器人所在的所有群。"""
    out, pt = [], None
    while True:
        p = {'page_size': page_size}
        if pt:
            p['page_token'] = pt
        r = requests.get(f'{_FS}/im/v1/chats', headers=_h(), params=p, timeout=30).json()
        if r.get('code') != 0:
            raise RuntimeError(f"读群列表失败 {r.get('code')} {r.get('msg')}")
        d = r.get('data') or {}
        out += [{'chat_id': c.get('chat_id'), 'name': c.get('name')} for c in d.get('items') or []]
        pt = d.get('page_token')
        if not d.get('has_more') or not pt:
            break
    return out


def messages(chat_id, start_time=None, end_time=None, page_size=50, max_pages=20, ascending=True):
    """按时间窗读群历史。start_time/end_time 是秒级时间戳(不是毫秒)。
    ascending=True 时从旧到新翻页——增量拉取要的就是这个方向。"""
    out, pt, pages = [], None, 0
    while pages < max_pages:
        p = {'container_id_type': 'chat', 'container_id': chat_id, 'page_size': page_size,
             'sort_type': 'ByCreateTimeAsc' if ascending else 'ByCreateTimeDesc'}
        if start_time:
            p['start_time'] = int(start_time)
        if end_time:
            p['end_time'] = int(end_time)
        if pt:
            p['page_token'] = pt
        r = requests.get(f'{_FS}/im/v1/messages', headers=_h(), params=p, timeout=30).json()
        if r.get('code') != 0:
            raise RuntimeError(f"读群消息失败 {r.get('code')} {r.get('msg')}")
        d = r.get('data') or {}
        out += d.get('items') or []
        pages += 1
        pt = d.get('page_token')
        if not d.get('has_more') or not pt:
            break
    return out


def download(message_id, file_key, kind='file', max_bytes=20 * 1024 * 1024):
    """下载消息里的附件。注意:飞书对附件有大小上限,超了返回 234037
    'Downloaded file size exceeded limit.'(实测 4MB+ 的 .MOV 被拒)。
    失败返回 (None, 原因),不抛——一条附件拿不到不该让整轮入库挂掉。"""
    try:
        r = requests.get(f'{_FS}/im/v1/messages/{message_id}/resources/{file_key}',
                         headers={'Authorization': f'Bearer {token()}'}, params={'type': kind},
                         timeout=90, stream=True)
        if r.status_code != 200:
            try:
                j = r.json()
                return None, f"http={r.status_code} code={j.get('code')} {j.get('msg')}"
            except Exception:
                return None, f'http={r.status_code}'
        buf, n = bytearray(), 0
        for chunk in r.iter_content(65536):
            n += len(chunk)
            if n > max_bytes:
                return None, f'超过本地上限 {max_bytes} 字节'
            buf += chunk
        return bytes(buf), None
    except Exception as e:
        return None, repr(e)


_UPLOAD_TYPES = {'.xls': 'xls', '.xlsx': 'xls', '.pdf': 'pdf', '.doc': 'doc', '.docx': 'doc',
                 '.ppt': 'ppt', '.pptx': 'ppt'}


def upload_file(file_name, data):
    """Upload bytes to Feishu IM (/im/v1/files) and return file_key."""
    ext = os.path.splitext(file_name or '')[1].lower()
    ftype = _UPLOAD_TYPES.get(ext, 'stream')
    r = requests.post(
        f'{_FS}/im/v1/files',
        headers={'Authorization': f'Bearer {token()}'},
        data={'file_type': ftype, 'file_name': file_name},
        files={'file': (file_name, data)},
        timeout=90,
    ).json()
    if r.get('code') != 0:
        raise RuntimeError(f"上传飞书文件失败 {r.get('code')} {r.get('msg')}")
    fkey = (r.get('data') or {}).get('file_key')
    if not fkey:
        raise RuntimeError('飞书文件上传未返回 file_key')
    return fkey


def send_file(receive_id_type, receive_id, file_key, uuid=None):
    """Send an uploaded file_key to a Feishu chat_id or open_id."""
    body = {'receive_id': receive_id, 'msg_type': 'file',
            'content': json.dumps({'file_key': file_key}, ensure_ascii=False)}
    if uuid:
        body['uuid'] = uuid
    r = requests.post(f'{_FS}/im/v1/messages', headers=_h(),
                      params={'receive_id_type': receive_id_type}, json=body, timeout=30).json()
    if r.get('code') != 0:
        raise RuntimeError(f"发送飞书文件消息失败 {r.get('code')} {r.get('msg')}")
    return (r.get('data') or {}).get('message_id')
