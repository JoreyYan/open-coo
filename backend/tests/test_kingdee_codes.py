# -*- coding: utf-8 -*-
"""成品 → 金蝶料号的查找规则,以及 INV / 箱单模板的并列显示。纯内存。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import kingdee_codes as kc  # noqa: E402

ROWS = [
    {'part_no': 'ZZ-H2500031', 'manual_part_no': 'ZZ-H2500031', 'auto_part_no': 'ZF-L250002A',
     'customer_part_no': 'M22-000394', 'kingdee_code': '50030001', 'active': True, 'disabled': 'False'},
    {'part_no': 'ZZ-H2500011', 'customer_part_no': 'M12-000235', 'kingdee_code': '50010001', 'active': True},
    {'part_no': 'ZZ-OLD', 'customer_part_no': 'M99', 'kingdee_code': '50099999', 'active': True, 'disabled': 'True'},
    {'part_no': 'ZZ-BAD', 'customer_part_no': 'M98', 'kingdee_code': 'ZB-000001', 'active': True},
    {'part_no': 'ZZ-A', 'customer_part_no': 'M77', 'kingdee_code': '50000001', 'active': True},
    {'part_no': 'ZZ-B', 'customer_part_no': 'M77', 'kingdee_code': '50000002', 'active': True},
    {'part_no': 'ZZ-NONE', 'customer_part_no': 'M55', 'kingdee_code': None, 'active': True},
]
IDX = kc.build_index(ROWS)


def test_lookup_by_our_part_no_then_customer_part_no():
    assert kc.lookup('ZZ-H2500031', '', IDX) == '50030001'
    assert kc.lookup('zf-l250002a', '', IDX) == '50030001'          # 自动料号、大小写
    assert kc.lookup('', 'M12-000235', IDX) == '50010001'
    assert kc.lookup('M22-000394', '', IDX) == '50030001'           # 旧单智子料号里存的是客户料号


def test_disabled_malformed_missing_and_ambiguous_give_blank():
    assert kc.lookup('ZZ-OLD', 'M99', IDX) == ''
    assert kc.lookup('ZZ-BAD', 'M98', IDX) == ''
    assert kc.lookup('ZZ-NONE', 'M55', IDX) == ''
    assert kc.lookup('', 'M77', IDX) == ''                          # 一个客户料号对两个金蝶号:不猜
    assert kc.lookup('ZZ-B', 'M77', IDX) == '50000002'              # 按我方料号能分清
    assert kc.lookup('', '', IDX) == ''


def test_read_failure_falls_back_to_blank(monkeypatch):
    monkeypatch.setattr(kc, '_cache', {'at': 0.0, 'data': None})

    def boom():
        raise RuntimeError("column md_product.kingdee_code does not exist")
    monkeypatch.setattr(kc, '_sb', boom)
    assert kc.lookup('ZZ-H2500031', 'M22-000394') == ''


def test_templates_print_code_beside_customer_part_no():
    from jinja2 import Environment, FileSystemLoader
    env = Environment(loader=FileSystemLoader(os.path.join(os.path.dirname(__file__), '..', 'templates')))
    item = {'part_no': 'M22-000394', 'kingdee_code': '50030001', 'product': 'CMCDMC', 'qty': 10, 'unit_price': 1.0,
            'amount': 10.0, 'boxes': 1, 'unit_net_weight': 0, 'unit_gross_weight': 0, 'net_weight': 0,
            'gross_weight': 0, 'volume': 0}
    ctx = {'invoice_no': 'INV-T', 'ship_date': '2026/12/09', 'seller': {}, 'buyer': {}, 'items': [item],
           'total_amount': 10.0, 'total_qty': 10.0, 'total_net_weight': 0, 'total_gross_weight': 0,
           'total_boxes': 1, 'total_volume': 0, 'pallet_count': 0, 'boxes': 0, 'gross_weight': 0,
           'net_weight': 0, 'volume': 0}
    for name in ('invoice.html', 'packing_list.html'):
        html = env.get_template(name).render(**ctx)
        assert 'M22-000394' in html and 'ITEM CODE 50030001' in html, name
        html = env.get_template(name).render(**{**ctx, 'items': [{**item, 'kingdee_code': ''}]})
        assert 'M22-000394' in html and 'ITEM CODE' not in html, name
