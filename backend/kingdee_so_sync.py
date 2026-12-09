# -*- coding: utf-8 -*-
"""金蝶销售订单 → SOAI 客户订单(订单表)。

2026-12-09 起客户订单在金蝶录,SOAI 只读同步;交付计划、出库、INV 照旧在 SOAI 做。

对应关系:
- 金蝶销售订单头的「备注」写客户订单号(如 0100202861,也见过 "PO number: 0300066428")。
  没写客户订单号的行不同步,报出来让录单的人补。
- 行上的物料是金蝶 8 位料号,经 md_product.kingdee_code 对到 SOAI 产品;对不到或一个料号对多个产品时不建单。
- 客户按金蝶客户名对 md_customer 的全称 / 英文名 / 简称,必须唯一。

规则:
- SOAI 已有同一(客户订单号, 金蝶料号)的订单行:不新建,只在 kd_sales_order_line 记下对应关系;
  两边订购数量合计不同就报出来,不自动改 SOAI(交付计划、已出数量都挂在 SOAI 订单行上)。
- SOAI 没有:按金蝶的每一行建一条 SOAI 订单(数量、含税单价、下单日期照抄),并记下对应关系。
- 只同步已审核的销售订单;关闭、终止的行不新建。
- 金蝶行 id 记在 kd_sales_order_line,重跑不会重复建;建单前再查一次。

plan() 是纯函数;写库只在 apply()。开关 KINGDEE_SO_SYNC:off(默认)/ preview(只算不写)/ apply。
"""
import os
import re
import traceback
from collections import defaultdict
from datetime import datetime, timezone, timedelta

_CN = timezone(timedelta(hours=8))
_CODE = re.compile(r'^\d{8}$')
LINK_TABLE = 'kd_sales_order_line'


def _zh(v):
    if isinstance(v, dict):
        return str(v.get('zh_CN') or v.get('GLang') or '').strip()
    return '' if v is None else str(v).strip()


def _txt(v):
    if isinstance(v, list):
        return ','.join(_txt(x) for x in v)
    if isinstance(v, dict):
        return str(v.get('text') or v.get('name') or v.get('value') or '')
    return '' if v is None else str(v)


def _num(v):
    try:
        return float(str(_txt(v)).replace(',', '').strip() or 0)
    except ValueError:
        return 0.0


def customer_po(comment):
    """备注里的客户订单号(8–12 位数字,保留前导 0);没有返回 ''。"""
    m = re.search(r'(?<!\d)(\d{8,12})(?!\d)', str(comment or ''))
    return m.group(1) if m else ''


def po_key(po):
    return str(po or '').strip().lstrip('0')


def _norm_name(s):
    return re.sub(r'[\s.,，。()（）]', '', str(s or '')).lower()


def _day(v):
    return str(v or '')[:10]


def _ms(day):
    try:
        return int(datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=_CN).timestamp() * 1000)
    except ValueError:
        return None


def plan(sales_orders, soai_orders, products, customers, links=()):
    """返回 {'entries': [...], 'groups': [...], 'summary': {...}}。不访问外部系统。"""
    code_by_product, products_by_code = {}, defaultdict(list)
    for p in products or []:
        code = str(p.get('kingdee_code') or '').strip()
        if not _CODE.fullmatch(code) or p.get('active') is False or str(p.get('disabled')).lower() == 'true':
            continue
        code_by_product[p['id']] = code
        products_by_code[code].append(p['id'])
    cust_by_name = defaultdict(set)
    for c in customers or []:
        if c.get('active') is False or c.get('disabled') is True:
            continue
        for k in ('full_name', 'name_en', 'short_name'):
            if c.get(k):
                cust_by_name[_norm_name(c[k])].add(c['id'])
    linked = {str(l.get('entry_id')): l.get('soai_order_record_id') for l in links or []}

    soai_index = defaultdict(list)
    soai_unmapped_po = set()      # SOAI 有这个客户订单号、但那行产品没关联或没填金蝶料号
    for r in soai_orders or []:
        f = r.get('fields') or {}
        pids = [x for x in (f.get('产品') or []) if isinstance(x, str)]
        code = code_by_product.get(pids[0]) if pids else None
        key = po_key(_txt(f.get('订单号码')))
        if key and code:
            soai_index[(key, code)].append({'record_id': r['record_id'], 'qty': _num(f.get('下单数量（QTY）'))})
        elif key:
            soai_unmapped_po.add(key)

    entries, groups = [], defaultdict(lambda: {'kingdee_qty': 0.0, 'entries': []})
    for h in sales_orders or []:
        billno = _zh(h.get('billno'))
        po = customer_po(_zh(h.get('comment')))
        for e in h.get('billentry') or []:
            code = _zh(e.get('material_masterid_number')) or _zh(e.get('material_number'))
            item = {
                'entry_id': str(e.get('id') or ''), 'billno': billno, 'seq': e.get('seq'),
                'customer_po': po, 'kingdee_code': code, 'qty': _num(e.get('qty')),
                'price_tax': _num(e.get('priceandtax')), 'biz_date': _day(h.get('bizdate')),
                'customer_name': _zh(h.get('customer_name')), 'action': 'skip', 'reason': '',
                'soai_order_record_id': None, 'create_fields': None,
            }
            entries.append(item)
            if h.get('billstatus') != 'C':
                item['reason'] = '金蝶里还没审核'
                continue
            if not po:
                item['reason'] = '金蝶销售订单备注里没有客户订单号'
                continue
            if not _CODE.fullmatch(code):
                item['reason'] = f'物料不是 8 位料号({code or "空"})'
                continue
            g = groups[(po_key(po), code)]
            g['kingdee_qty'] += item['qty']
            g['entries'].append(item)
            g.update(customer_po=po, kingdee_code=code)
            existing = soai_index.get((po_key(po), code))
            if existing:
                item['action'], item['soai_order_record_id'] = 'link', existing[0]['record_id']
                continue
            if linked.get(item['entry_id']):
                item['action'], item['soai_order_record_id'] = 'linked', linked[item['entry_id']]
                continue
            if po_key(po) in soai_unmapped_po:
                item['reason'] = 'SOAI 已有这个客户订单号,但那一行的产品没关联或没填金蝶料号,先人工对一下,免得重复建'
                continue
            if 'B' in (str(e.get('rowclosestatus')), str(e.get('rowterminatestatus'))):
                item['reason'] = '金蝶里这一行已关闭或终止,不新建'
                continue
            pids = products_by_code.get(code) or []
            if len(pids) != 1:
                item['reason'] = ('SOAI 没有产品填了这个金蝶料号' if not pids
                                  else f'这个金蝶料号对应 {len(pids)} 个 SOAI 产品,分不清')
                continue
            cids = cust_by_name.get(_norm_name(item['customer_name'])) or set()
            if len(cids) != 1:
                item['reason'] = f'客户「{item["customer_name"]}」在 SOAI 里' + ('找不到' if not cids else '对到多个')
                continue
            if item['qty'] <= 0:
                item['reason'] = '数量不大于 0'
                continue
            fields = {
                '订单号码': po, '客户': [next(iter(cids))], '产品': [pids[0]],
                '下单数量（QTY）': item['qty'], '单价（RMB）': f"{item['price_tax']:g}",
                '已出数量': '0', '订单状态': '已下单', '是否完结': '未完结',
                '下单日期': item['biz_date'],
            }
            deliver, created = _day(e.get('deliverydate')), _day(h.get('createtime'))
            if deliver and deliver != created and _ms(deliver):      # 金蝶默认交期=录单当天,那种不当承诺交期
                fields['PromiseDate'] = _ms(deliver)
            item['action'], item['create_fields'] = 'create', fields

    group_list = []
    for (key, code), g in groups.items():
        soai_qty = sum(x['qty'] for x in soai_index.get((key, code), []))
        has_soai = bool(soai_index.get((key, code)))
        group_list.append({'customer_po': g['customer_po'], 'kingdee_code': code, 'kingdee_qty': g['kingdee_qty'],
                           'soai_qty': soai_qty if has_soai else None,
                           'qty_diff': has_soai and abs(soai_qty - g['kingdee_qty']) > 1e-6,
                           'billnos': sorted({x['billno'] for x in g['entries']})})
    summary = defaultdict(int)
    for x in entries:
        summary[x['action']] += 1
    summary['qty_diff_groups'] = sum(1 for g in group_list if g['qty_diff'])
    return {'entries': entries, 'groups': group_list, 'summary': dict(summary)}


# ---------------- 读写(只在 apply / 定时任务里用) ----------------

def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _all(sb, table, cols, **eq):
    out, off = [], 0
    while True:
        q = sb.table(table).select(cols)
        for k, v in eq.items():
            q = q.eq(k, v)
        rows = q.range(off, off + 999).execute().data or []
        out += rows
        if len(rows) < 1000:
            return out
        off += 1000


def load_inputs(sb=None):
    import kingdee_api
    import site_config
    sb = sb or _sb()
    orders = [r for r in _all(sb, 'erp_record', 'record_id,fields,deleted_at', table_id=site_config.get('ORDER_TABLE_ID'))
              if not r.get('deleted_at')]
    return dict(sales_orders=kingdee_api.sales_orders(), soai_orders=orders,
                products=_all(sb, 'md_product', 'id,kingdee_code,active,disabled'),
                customers=_all(sb, 'md_customer', 'id,full_name,name_en,short_name,active,disabled'),
                links=_all(sb, LINK_TABLE, 'entry_id,soai_order_record_id'))


def _link_row(item, record_id):
    return {'entry_id': item['entry_id'], 'billno': item['billno'], 'seq': item['seq'],
            'customer_po': item['customer_po'], 'kingdee_code': item['kingdee_code'], 'qty': item['qty'],
            'price_tax': item['price_tax'], 'biz_date': item['biz_date'] or None,
            'soai_order_record_id': record_id, 'synced_at': datetime.now(_CN).isoformat()}


def apply(result, sb=None, create_order=None):
    """把 plan 结果落下去:link 只记对应关系;create 先查重再建 SOAI 订单,再记对应关系。返回 (建了几条, 记了几条)。"""
    sb = sb or _sb()
    if create_order is None:
        create_order = _create_soai_order
    created = linked = 0
    for item in result['entries']:
        if item['action'] == 'link':
            sb.table(LINK_TABLE).upsert(_link_row(item, item['soai_order_record_id']), on_conflict='entry_id').execute()
            linked += 1
        elif item['action'] == 'create':
            done = (sb.table(LINK_TABLE).select('soai_order_record_id').eq('entry_id', item['entry_id'])
                    .execute().data or [])
            if done and done[0].get('soai_order_record_id'):
                continue
            rid = create_order(item)
            sb.table(LINK_TABLE).upsert(_link_row(item, rid), on_conflict='entry_id').execute()
            created += 1
    return created, linked


def _create_soai_order(item):
    from order_api import _create_record, _get_token, _ORDER_TABLE
    from order_items import encode_order_item_remark
    fields = dict(item['create_fields'])
    fields['备注'] = encode_order_item_remark(f"[金蝶 {item['billno']} 第{item['seq']}行] 由金蝶销售订单同步",
                                            order_kind='product')
    resp = _create_record(_ORDER_TABLE, fields, _get_token())
    rid = ((resp.get('data') or {}).get('record') or {}).get('record_id')
    if resp.get('code') != 0 or not rid:
        raise RuntimeError(f"建 SOAI 订单失败 {item['billno']}: {resp.get('msg')}")
    return rid


def run(mode=None):
    """定时任务入口。返回一句摘要。"""
    mode = (mode or os.getenv('KINGDEE_SO_SYNC') or 'off').strip().lower()
    if mode not in ('preview', 'apply'):
        return 'off'
    import kingdee_api
    if not kingdee_api.configured():
        return '没有配置金蝶'
    sb = _sb()
    result = plan(**load_inputs(sb))
    s = result['summary']
    msg = (f"金蝶销售订单行 {len(result['entries'])}:已对上 {s.get('link', 0) + s.get('linked', 0)},"
           f"待新建 {s.get('create', 0)},跳过 {s.get('skip', 0)},数量不一致 {s.get('qty_diff_groups', 0)} 组")
    if mode == 'apply':
        try:
            created, linked = apply(result, sb)
            msg += f';本次新建 {created},记对应 {linked}'
        except Exception as e:
            traceback.print_exc()
            msg += f';写入中断: {e}'
    return msg
