# -*- coding: utf-8 -*-
"""采购表「一行多物料」的数量拆行口径。

一张采购单(采购表一条记录)可以挂多个「采购标的」:以 link 的 record_ids 顺序为准,
「数量」是逗号串且与之一一对应——00000329-PO 采购标的[原边电容, 副边电容] 数量 "135000,90000"。
不能去掉逗号当一个数(会得到 13500090000),也不能只取第一个数。
到货:入库批次挂了「物料」link 的按物料认;老批次没挂物料的量按行顺序补。
与 po_sync.py 的行拆分(purchase_order_item)同一口径。
"""
import re

_SEP = re.compile('[,，、/;；]+')


def _text(v):
    if v is None:
        return ''
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or _text(v.get('value'))
    if isinstance(v, list):
        return ''.join(_text(x) for x in v)
    return str(v)


def link_ids(v):
    """link 字段 → record_id 列表(兼容列表接口的 record_ids 和 search 接口的 link_record_ids)"""
    items = v if isinstance(v, list) else ([v] if isinstance(v, dict) else [])
    out = []
    for it in items:
        if isinstance(it, dict):
            out.extend(it.get('record_ids') or it.get('link_record_ids') or [])
    return out


def split_qty(v):
    """「数量」字段 → [float, ...];解析不了的片段丢掉"""
    out = []
    for p in _SEP.split(_text(v).strip()):
        p = p.strip()
        if not p:
            continue
        try:
            out.append(float(p))
        except ValueError:
            pass
    return out


def po_lines(fields, link_key='采购标的'):
    """采购表记录 → [(物料 record_id 或 None, 下单量), ...]
    多物料且个数对得上 → 逐物料;对不上 → 合计记到第一个物料(不猜怎么分)。"""
    fields = fields or {}
    links = link_ids(fields.get(link_key))
    raw = fields.get('数量')
    parts = split_qty(raw)
    if len(links) > 1 and len(parts) == len(links):
        return list(zip(links, parts))
    # 个数对不上时逗号仍是分隔符不是千分位:早期单一个标的写 "300,300"/"40,20" 是分几行下的量,求和
    if not parts:
        return []
    return [(links[0] if links else None, sum(parts))]


def allocate_received(lines, got_total, got_by_mat=None):
    """把一张单的已入库量分到各物料行 → [(物料, 下单量, 已到), ...]

    单行:整单入库量都算这一行。
    多行:批次挂了物料的先按物料认(同一物料出现多行时前面的行认满为止,余量给最后一行);
    剩下没挂物料(或挂的不是本单物料)的量,按行顺序补到各行下单量为止。"""
    if len(lines) <= 1:
        return [(m, q, float(got_total or 0)) for m, q in lines]
    got_by_mat = got_by_mat or {}
    pool = {m: float(got_by_mat.get(m, 0) or 0) for m, _ in lines}
    matched = sum(pool.values())
    last = {m: i for i, (m, _) in enumerate(lines)}
    got = []
    for i, (m, q) in enumerate(lines):
        g = pool[m] if i == last[m] else min(pool[m], q)
        pool[m] -= g
        got.append(g)
    left = max(float(got_total or 0) - matched, 0.0)
    for i, (_, q) in enumerate(lines):
        if left <= 0:
            break
        take = min(left, max(q - got[i], 0.0))
        got[i] += take
        left -= take
    return [(m, q, got[i]) for i, (m, q) in enumerate(lines)]


_OPEN, _CLOSE = '(（[【', ')）]】'


def _split_top(t):
    """按逗号切,括号里的逗号不算(规格常写成 ø5*23mm（长端ø2.2,中间ø2.6）)"""
    parts, buf, depth = [], [], 0
    for ch in t:
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE and depth > 0:
            depth -= 1
        if ch == ',' and depth == 0:
            parts.append(''.join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    parts.append(''.join(buf).strip())
    return parts


def split_text(v, n):
    """和物料行对齐的文本字段(采购标的名称/型号规格/单价):逗号段数 == n 时逐行取,否则每行都用整串"""
    t = _text(v).strip()
    if n > 1:
        parts = _split_top(t)
        if len(parts) == n:
            return parts
    return [t] * max(n, 1)


def po_line_rows(fields, got_total=0, got_by_mat=None):
    """采购表记录 → 每个物料一行:line_no/line_count/material_record_id/name/qty/received/remain/spec/unit_price。
    没填数量的单也给一行(qty=0),老列表照样能看到它。"""
    fields = fields or {}
    lines = po_lines(fields)
    if not lines:
        links = link_ids(fields.get('采购标的'))
        lines = [(links[0] if links else None, 0.0)]
    alloc = allocate_received(lines, got_total, got_by_mat)
    n = len(alloc)
    names = split_text(fields.get('采购标的'), n)
    specs = split_text(fields.get('型号规格'), n)
    prices = split_text(fields.get('单价'), n)
    out = []
    for i, (m, q, g) in enumerate(alloc):
        out.append({
            'line_no': i + 1, 'line_count': n, 'material_record_id': m or '',
            'name': names[i], 'qty': q, 'received': round(g, 3), 'remain': round(max(q - g, 0.0), 3),
            'spec': specs[i], 'unit_price': prices[i],
        })
    return out
