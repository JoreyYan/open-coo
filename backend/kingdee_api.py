# -*- coding: utf-8 -*-
"""金蝶 AI 星空 OpenAPI 只读客户端(后端用)。

只放行查询接口(getList / batchQuery / query),不提供保存、审核、删除。
配置读环境变量 KINGDEE_*(与助手 coo/kingdee_tools.py 同一套);缺任何一个视为没接金蝶。
"""
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import requests

NEED = ('KINGDEE_BASE_URL', 'KINGDEE_CLIENT_ID', 'KINGDEE_CLIENT_SECRET',
        'KINGDEE_IDENTITY', 'KINGDEE_USERNAME', 'KINGDEE_ACCOUNT_ID')
_READONLY = re.compile(r'^/kapi/v2/[a-z0-9_]+/[a-z0-9_]+/(?:getList|batchQuery|query)$')
_CN = timezone(timedelta(hours=8))
_TOKEN_TTL = 90 * 60
_tok = {'value': '', 'at': 0.0}
_lock = threading.Lock()


class KingdeeError(RuntimeError):
    pass


def configured():
    return all((os.getenv(k) or '').strip() for k in NEED)


def _cfg(k):
    return (os.getenv(k) or '').strip()


def _token(force=False):
    if not configured():
        raise KingdeeError('没有配置金蝶(缺 KINGDEE_* 环境变量)')
    with _lock:
        if not force and _tok['value'] and time.time() - _tok['at'] < _TOKEN_TTL:
            return _tok['value']
        try:
            j = requests.post(_cfg('KINGDEE_BASE_URL').rstrip('/') + '/kapi/oauth2/getToken',
                              headers={'x-acgw-identity': _cfg('KINGDEE_IDENTITY')}, json={
                                  'client_id': _cfg('KINGDEE_CLIENT_ID'),
                                  'client_secret': _cfg('KINGDEE_CLIENT_SECRET'),
                                  'username': _cfg('KINGDEE_USERNAME'),
                                  'accountId': _cfg('KINGDEE_ACCOUNT_ID'),
                                  'nonce': str(uuid.uuid4()),
                                  'timestamp': datetime.now(_CN).strftime('%Y-%m-%d %H:%M:%S'),
                                  'language': 'zh_CN',
                              }, timeout=30).json()
        except (requests.RequestException, ValueError) as e:
            raise KingdeeError(f'金蝶换令牌失败: {type(e).__name__}') from e
        t = (j.get('data') or {}).get('access_token')
        if not t:      # 失败信息里不含密钥
            raise KingdeeError(f"金蝶换令牌失败: {j.get('errorCode')} {str(j.get('message') or '')[:200]}")
        _tok['value'], _tok['at'] = t, time.time()
        return t


def _page(path, data, page_no, page_size):
    last = None
    for attempt in range(3):
        try:
            r = requests.post(_cfg('KINGDEE_BASE_URL').rstrip('/') + path, headers={
                'accesstoken': _token(force=attempt == 1), 'x-acgw-identity': _cfg('KINGDEE_IDENTITY'),
                'Accept-Language': 'zh_CN'}, json={'data': data, 'pageSize': page_size, 'pageNo': page_no}, timeout=60)
            if r.status_code == 401 and attempt == 0:
                continue
            j = r.json()
        except (requests.RequestException, ValueError) as e:     # 查询幂等,网络抖动重试
            last = e
            time.sleep(2 * (attempt + 1))
            continue
        if j.get('status'):
            return j.get('data') or {}
        msg = str(j.get('message') or j.get('errorCode') or '')
        if attempt == 0 and any(s in msg.lower() for s in ('token', '令牌', '过期', '未登录')):
            continue
        raise KingdeeError(f"金蝶查询失败 {path}: {j.get('errorCode')} {msg[:200]}")
    raise KingdeeError(f'金蝶查询失败 {path}: {type(last).__name__ if last else "重试后仍失败"}')


def query_all(path, data=None, page_size=100, max_pages=200):
    """翻到底;超过上限直接报错,不把读了一半当全部。"""
    if not _READONLY.match(path or ''):
        raise KingdeeError(f'只允许调用查询接口: {path}')
    rows = []
    for page_no in range(1, max_pages + 1):
        d = _page(path, dict(data or {}), page_no, page_size)
        got = d.get('rows') or []
        rows += got
        if d.get('lastPage') or len(got) < page_size:
            return rows
    raise KingdeeError(f'金蝶查询 {path} 超过 {max_pages} 页,没有读完')


def sales_orders():
    return query_all('/kapi/v2/sm/sm_salorder/query', {})
