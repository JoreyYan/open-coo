# -*- coding: utf-8 -*-
"""成品 → 金蝶 8 位料号(md_product.kingdee_code)。

2026-12-09 起订单号、料号以金蝶为主;INV / 箱单在客户料号旁边并列印金蝶料号。
客户料号照旧印:客户报关、收货、对账认的是它们。

对照存在 md_product.kingdee_code(见 sql/md_product_kingdee_code.sql)。列还没加、没填或读失败时
一律返回空 —— 单据照旧只印客户料号,不挡开票。
按我方料号(part_no / manual_part_no / auto_part_no)找;找不到再按客户料号找,且只在唯一时采用。
"""
import re
import threading
import time
import traceback

_CODE = re.compile(r'^\d{8}$')
_TTL = 60
_cache = {'at': 0.0, 'data': None}
_lock = threading.Lock()


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def build_index(rows):
    """md_product 行 → ({我方料号: 金蝶号}, {客户料号: 金蝶号})。客户料号对应多个不同金蝶号时不收。"""
    by_part, by_cust, cust_conflict = {}, {}, set()
    for r in rows or []:
        code = str(r.get('kingdee_code') or '').strip()
        if not _CODE.fullmatch(code) or not r.get('active', True) or str(r.get('disabled')) in ('True', 'true'):
            continue
        for k in ('part_no', 'manual_part_no', 'auto_part_no'):
            v = str(r.get(k) or '').strip().upper()
            if v:
                by_part.setdefault(v, code)
        c = str(r.get('customer_part_no') or '').strip().upper()
        if c:
            if c in by_cust and by_cust[c] != code:
                cust_conflict.add(c)
            by_cust.setdefault(c, code)
    for c in cust_conflict:
        by_cust.pop(c, None)
    return by_part, by_cust


def _index(force=False):
    now = time.time()
    if not force and _cache['data'] is not None and now - _cache['at'] < _TTL:
        return _cache['data']
    with _lock:
        try:
            rows, off = [], 0
            while True:
                page = (_sb().table('md_product')
                        .select('part_no,manual_part_no,auto_part_no,customer_part_no,kingdee_code,active,disabled')
                        .range(off, off + 999).execute().data or [])
                rows += page
                if len(page) < 1000:
                    break
                off += 1000
            data = build_index(rows)
        except Exception as e:
            if 'kingdee_code' not in str(e):      # 列还没加是预期情况,不刷日志
                traceback.print_exc()
            data = _cache['data'] or ({}, {})
        _cache['data'], _cache['at'] = data, time.time()
        return data


def lookup(part_no='', customer_part_no='', index=None):
    by_part, by_cust = index or _index()
    p = str(part_no or '').strip().upper()
    if p and p in by_part:
        return by_part[p]
    c = str(customer_part_no or '').strip().upper()
    if c and c in by_cust:
        return by_cust[c]
    if p and p in by_cust:            # 有的旧单「智子料号」里存的就是客户料号
        return by_cust[p]
    return ''
