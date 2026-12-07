# -*- coding: utf-8 -*-
"""本群发过哪些飞书表格/文档 —— 给"改本群置顶的表格"这类说法找准目标。

为什么要有它(2026-11-30「交付计划」群):同事说"根据截图改本群置顶的表格",
置顶的是电子表格「PMC 主出货排程表」(sheets),大飞却把 7 行**新增**进了另一张
多维表格「三产品生产交付｜SOAI持续跟进」(base),回复里还说"已写进置顶表"。
根因:提示词把那张多维表格写成了"群置顶表"的例子,而大飞没有任何办法看本群到底有哪些表。

飞书开放接口读不到"群置顶"具体是哪份(只有一条 "clipped content to top" 系统消息,
pins 接口也是空的),所以这里给的是**候选清单**:本群发过的表格链接 + 标题 + 最近谁发的,
外加最近一次置顶动作的时间。选哪份由模型按用户的原话(电子表格 / 多维表格)来定,
拿不准就先问 —— 写错表比晚一点写更糟。
"""
import coo_config  # 本公司配置(值在 coo/site_config.json)
import re
import time
from datetime import datetime, timezone, timedelta

import requests

import feishu

_CN = timezone(timedelta(hours=8))
_LINK = re.compile(r'https?://[A-Za-z0-9.-]*(?:feishu\.cn|larksuite\.com)/(sheets|base|docx|wiki)/([A-Za-z0-9]{10,})')
_KIND_CN = {'sheets': '电子表格', 'base': '多维表格', 'docx': '文档', 'wiki': '知识库页面'}


def _title(kind, tok):
    """读标题;读不到就留空,不影响清单本身。"""
    path = {'sheets': f'/sheets/v3/spreadsheets/{tok}',
            'base': f'/bitable/v1/apps/{tok}',
            'docx': f'/docx/v1/documents/{tok}'}.get(kind)
    if not path:
        return ''
    try:
        d = requests.get(feishu._FS + path, headers=feishu._h(), timeout=20).json().get('data') or {}
    except Exception:
        return ''
    return ((d.get('spreadsheet') or {}).get('title') or (d.get('app') or {}).get('name')
            or (d.get('document') or {}).get('title') or '')


def extract(messages):
    """messages: 飞书 /im/v1/messages 的 items。返回 (候选表[], 最近一次置顶的时间串或空)。
    同一份表只留一条,记最近一次被发出来的时间和次数。纯函数,测试直接喂数据。"""
    seen, pinned_at, pinned_ts = {}, '', 0
    for m in messages:
        body = ((m.get('body') or {}).get('content') or '')
        ts = int(m.get('create_time') or 0) // 1000
        when = datetime.fromtimestamp(ts, _CN).strftime('%m-%d %H:%M') if ts else ''
        if m.get('msg_type') == 'system' and 'to top' in body:
            if ts > pinned_ts:
                pinned_ts, pinned_at = ts, when
            continue
        sender = (m.get('sender') or {})
        by_bot = sender.get('sender_type') == 'app' or str(sender.get('id') or '').startswith('cli_')
        for kind, tok in _LINK.findall(body):
            e = seen.setdefault(tok, {'kind': kind, 'type': _KIND_CN[kind], 'token': tok,
                                      'url': f'https://{coo_config.get("FEISHU_DOC_HOST")}/{kind}/{tok}',
                                      'last_posted': '', '_ts': 0, 'times': 0, 'posted_by_people': False})
            e['times'] += 1
            e['posted_by_people'] = e['posted_by_people'] or not by_bot
            if ts > e['_ts']:
                e['_ts'], e['last_posted'] = ts, when
    rows = sorted(seen.values(), key=lambda e: e['_ts'], reverse=True)
    rows.sort(key=lambda e: not e['posted_by_people'])   # 稳定排序:同事发的在前,各自按时间新到旧
    for e in rows:
        e.pop('_ts')
    return rows, pinned_at


def list_tables(chat_id, days=60, limit=15):
    if not chat_id:
        return {'error': '需要在群里调用(要知道是哪个群)'}
    days = max(1, min(int(days or 60), 365))
    msgs = feishu.messages(chat_id, start_time=time.time() - days * 86400, max_pages=40, ascending=False)
    rows, pinned_at = extract(msgs)
    rows = rows[:max(1, min(int(limit or 15), 50))]
    for e in rows:
        e['title'] = _title(e['kind'], e['token'])
    return {
        'tables': rows,
        'last_pin_action': pinned_at or '近期没有置顶动作',
        'note': ('飞书接口读不到群置顶具体是哪一份,以上是本群发过的表格(同事发的排在前面)。'
                 '按对方原话选:说"电子表格/表格/Excel"优先 sheets,说"多维表格"才用 base;'
                 '同类型有不止一份、或和对方说的对不上时,先把候选链接发给对方确认再写,不要猜。'
                 '改已有表优先改原有行/单元格,不要把同样的内容另起新行。'),
    }
