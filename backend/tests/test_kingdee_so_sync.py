# -*- coding: utf-8 -*-
"""金蝶销售订单 → SOAI 订单的对应和建单规则。纯内存,不访问金蝶和数据库。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import kingdee_so_sync as s  # noqa: E402

PRODUCTS = [{'id': 'p22', 'kingdee_code': '50010001'}, {'id': 'pcmc', 'kingdee_code': '50030001'},
            {'id': 'p3a', 'kingdee_code': '50030003'}, {'id': 'p3b', 'kingdee_code': '50030003'},
            {'id': 'pold', 'kingdee_code': '50099999', 'disabled': True}]
CUSTOMERS = [{'id': 'lema', 'full_name': '乐马电子股份有限公司', 'name_en': 'Lema Instruments INC.', 'short_name': '乐马'},
             {'id': 'sh', 'full_name': '深圳市示例电气股份有限公司', 'short_name': '深圳示例'}]


def so(billno, comment, lines, status='C', customer='Lema Instruments INC.', created='2026-12-09 10:00:00'):
    return {'billno': billno, 'comment': comment, 'billstatus': status, 'bizdate': '2026-10-23 00:00:00',
            'createtime': created, 'customer_name': {'zh_CN': customer},
            'billentry': [dict({'id': f'{billno}-{i}', 'seq': i, 'qty': q, 'priceandtax': p,
                                'material_masterid_number': c, 'deliverydate': '2026-12-09 00:00:00',
                                'rowclosestatus': 'A', 'rowterminatestatus': 'A'}, **extra)
                          for i, (c, q, p, extra) in enumerate(lines, 1)]}


def order(rid, po, pid, qty):
    return {'record_id': rid, 'fields': {'订单号码': po, '产品': [pid], '下单数量（QTY）': qty}}


def test_customer_po_from_comment():
    assert s.customer_po('0100202861') == '0100202861'
    assert s.customer_po('PO number: 0300066428') == '0300066428'
    assert s.customer_po('') == '' and s.customer_po('急单') == ''
    assert s.po_key('0100202861') == s.po_key('100202861')


def test_existing_soai_order_is_linked_not_recreated_and_qty_diff_reported():
    r = s.plan([so('XSDD-1', '0100202861', [('50010001', 1600, 2100, {}), ('50030001', 350, 320, {}),
                                             ('50030001', 1500, 320, {})])],
               [order('o1', '100202861', 'p22', 1600), order('o2', '0100202861', 'pcmc', 1000)],
               PRODUCTS, CUSTOMERS)
    assert [e['action'] for e in r['entries']] == ['link', 'link', 'link']
    assert r['entries'][0]['soai_order_record_id'] == 'o1'
    diff = [g for g in r['groups'] if g['qty_diff']]
    assert len(diff) == 1 and diff[0]['kingdee_code'] == '50030001' and diff[0]['kingdee_qty'] == 1850
    assert diff[0]['soai_qty'] == 1000


def test_new_kingdee_order_creates_soai_order_with_tax_price():
    r = s.plan([so('XSDD-2', '0100300001', [('50010001', 500, 2100, {'deliverydate': '2027-01-15 00:00:00'}),
                                             ('50030001', 200, 340, {})])], [], PRODUCTS, CUSTOMERS)
    a, b = r['entries']
    assert a['action'] == 'create' and b['action'] == 'create'
    f = a['create_fields']
    assert f['订单号码'] == '0100300001' and f['客户'] == ['lema'] and f['产品'] == ['p22']
    assert f['下单数量（QTY）'] == 500 and f['单价（RMB）'] == '2100' and f['下单日期'] == '2026-10-23'
    assert f['PromiseDate'] == 1799942400000                    # 2027-01-15 北京时间
    assert 'PromiseDate' not in b['create_fields']              # 交期=录单当天,不当承诺交期


def test_skips_and_reasons():
    r = s.plan([so('XSDD-3', '', [('50010001', 10, 1, {})]),
                so('XSDD-4', '0100300002', [('50010001', 10, 1, {})], status='B'),
                so('XSDD-5', '0100300003', [('YF000014', 10, 1, {}), ('50030003', 5, 1, {}), ('50088888', 5, 1, {}),
                                             ('50030001', 5, 1, {'rowclosestatus': 'B'})]),
                so('XSDD-6', '0100300004', [('50010001', 10, 1, {})], customer='没见过的客户')],
               [], PRODUCTS, CUSTOMERS)
    reasons = {e['entry_id']: e['reason'] for e in r['entries']}
    assert all(e['action'] == 'skip' for e in r['entries'])
    assert '没有客户订单号' in reasons['XSDD-3-1']
    assert '没审核' in reasons['XSDD-4-1']
    assert '8 位' in reasons['XSDD-5-1']
    assert '2 个 SOAI 产品' in reasons['XSDD-5-2']
    assert '没有产品' in reasons['XSDD-5-3']
    assert '关闭' in reasons['XSDD-5-4']
    assert '找不到' in reasons['XSDD-6-1']


def test_po_already_in_soai_with_unmapped_product_is_not_duplicated():
    soai = [{'record_id': 'oZ', 'fields': {'订单号码': '0300065971', '产品': [], '下单数量（QTY）': 37}}]
    r = s.plan([so('XSDD-10', '0300065971', [('50010001', 4, 1000, {})])], soai, PRODUCTS, CUSTOMERS)
    assert r['entries'][0]['action'] == 'skip' and '免得重复建' in r['entries'][0]['reason']


def test_already_created_entry_is_not_created_again():
    r = s.plan([so('XSDD-7', '0100300005', [('50010001', 10, 1, {})])], [], PRODUCTS, CUSTOMERS,
               links=[{'entry_id': 'XSDD-7-1', 'soai_order_record_id': 'oX'}])
    assert r['entries'][0]['action'] == 'linked' and r['entries'][0]['soai_order_record_id'] == 'oX'


class _T:
    def __init__(self, db, name):
        self.db, self.name, self.flt, self.row = db, name, None, None

    def select(self, *_):
        return self

    def eq(self, k, v):
        self.flt = (k, v)
        return self

    def upsert(self, row, on_conflict=None):
        self.row = row
        return self

    def execute(self):
        rows = self.db.setdefault(self.name, {})
        if self.row is not None:
            rows[self.row['entry_id']] = self.row
            return type('R', (), {'data': [self.row]})
        hit = rows.get(self.flt[1]) if self.flt else None
        return type('R', (), {'data': [hit] if hit else []})


class _SB:
    def __init__(self):
        self.db = {}

    def table(self, name):
        return _T(self.db, name)


def test_apply_creates_once_and_records_links():
    r = s.plan([so('XSDD-8', '0100300006', [('50010001', 10, 2100, {})]),
                so('XSDD-9', '0100202861', [('50010001', 1600, 2100, {})])],
               [order('o1', '0100202861', 'p22', 1600)], PRODUCTS, CUSTOMERS)
    sb, made = _SB(), []

    def create(item):
        made.append(item['create_fields']['订单号码'])
        return 'new-' + item['entry_id']
    assert s.apply(r, sb, create) == (1, 1)
    assert made == ['0100300006']
    assert sb.db[s.LINK_TABLE]['XSDD-8-1']['soai_order_record_id'] == 'new-XSDD-8-1'
    assert sb.db[s.LINK_TABLE]['XSDD-9-1']['soai_order_record_id'] == 'o1'
    assert s.apply(r, sb, create) == (0, 1)                     # 重跑不重复建
    assert made == ['0100300006']


def test_run_is_off_by_default(monkeypatch):
    monkeypatch.delenv('KINGDEE_SO_SYNC', raising=False)
    assert s.run() == 'off'
