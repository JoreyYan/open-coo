"""Only linked physical products enter standard INV; non-production PO data stays separate."""
import copy
import sys
from pathlib import Path

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import invoice_api as inv
import planning_fixture as fx
from order_items import encode_order_item_remark


def _remark(kind, line='10'):
    return encode_order_item_remark('客户普通备注\n', order_kind=kind,
                                    item_description='客户原文品名', customer_line_no=line, unit='SET')


@pytest.fixture
def invoice_client(monkeypatch):
    records = []
    monkeypatch.setattr(inv, '_get_token', lambda: 'fixture-token')
    product = fx.rec('realProduct', 产品名称='正式产品名', 产品料号='ZZ-REAL')
    monkeypatch.setattr(inv, '_list_records', lambda table, token:
                        [product] if table == inv._PRODUCT_TABLE else records)
    app = Flask(__name__)
    app.register_blueprint(inv.invoice_bp)
    client = app.test_client()
    client.records = records
    return client


@pytest.mark.parametrize('kind', ['product', 'sample', 'tooling'])
def test_unlinked_order_items_do_not_enter_standard_invoice_candidates(invoice_client, kind):
    invoice_client.records.append(fx.rec('source', 订单号码='0400002392',
        智子料号='ZZ1ZZ2_SPURIOUS_LOOKUP', 已出数量='0', 是否完结='未完结',
        备注=_remark(kind), **{'下单数量（QTY）': 1, '单价（RMB）': '25'}))
    response = invoice_client.get('/api/erp/invoice/orders')
    assert response.status_code == 200
    assert response.json['orders'] == []


@pytest.mark.parametrize('kind', ['tooling', 'needs_review'])
def test_tooling_or_damaged_metadata_cannot_use_a_product_link_to_enter_inv(invoice_client, kind):
    remark = _remark('tooling') if kind == 'tooling' else '\n[[SOAI_ORDER_ITEM:v9]]\n{}'
    invoice_client.records.append(fx.rec('source', 订单号码='0400002392',
        产品=fx.link('realProduct', text='正式产品名'), 已出数量='0', 备注=remark,
        **{'下单数量（QTY）': 1}))
    assert invoice_client.get('/api/erp/invoice/orders').json['orders'] == []
    assert invoice_client.get('/api/erp/invoice/orders?include_finished=1').json['orders'] == []


@pytest.mark.parametrize('kind', ['product', 'sample'])
def test_missing_product_record_is_not_a_real_invoice_identity(invoice_client, kind):
    invoice_client.records.append(fx.rec('source', 订单号码='0400002392',
        产品=fx.link('deletedProduct', text='旧显示名'), 已出数量='0', 备注=_remark(kind),
        **{'下单数量（QTY）': 1}))
    assert invoice_client.get('/api/erp/invoice/orders').json['orders'] == []


def test_linked_product_preserves_order_quantity_and_unknown_shipment_guard(invoice_client):
    invoice_client.records.append(fx.rec('source', 订单号码='0300052047',
        产品=fx.link('realProduct', text='正式产品名'), 备注=encode_order_item_remark(),
        **{'下单数量（QTY）': 120}))
    item = invoice_client.get('/api/erp/invoice/orders').json['orders'][0]
    assert item['order_kind'] == 'product' and item['product_record_id'] == 'realProduct'
    assert item['qty_total'] == 120
    assert item['qty_shipped'] is None and item['qty_shipped_known'] is False
    assert item['qty_remain'] is None


def test_invoice_history_is_hidden_by_default_and_does_not_invent_shipped_total(invoice_client):
    invoice_client.records.append(fx.rec('history', 订单号码='0300052047',
        产品=fx.link('realProduct', text='正式产品名'), 是否完结='订单完结',
        备注=encode_order_item_remark(), **{'下单数量（QTY）': 120}))
    assert invoice_client.get('/api/erp/invoice/orders').json['orders'] == []
    item = invoice_client.get('/api/erp/invoice/orders?include_finished=1').json['orders'][0]
    assert item['qty_shipped'] is None and item['qty_shipped_known'] is False
    assert item['qty_remain'] == 0 and item['part_no'] == 'ZZ-REAL'


def test_invoice_linked_sample_keeps_real_customs_product_and_normal_remark(invoice_client):
    invoice_client.records.append(fx.rec('sample', 订单号码='0300065971',
        产品=fx.link('realProduct', text='正式产品名'), 已出数量='0', 备注=_remark('sample'),
        **{'下单数量（QTY）': 4}))
    item = invoice_client.get('/api/erp/invoice/orders').json['orders'][0]
    assert item['product_name'] == '正式产品名' and item['part_no'] == 'ZZ-REAL'
    assert item['order_kind'] == 'sample' and item['qty_remain'] == 4


@pytest.mark.parametrize('kind', ['sample', 'tooling', 'broken'])
@pytest.mark.parametrize('linked_delivery', [False, True])
def test_non_production_orders_and_their_delivery_rows_do_not_change_mass_demand(kind, linked_delivery):
    tables = copy.deepcopy(fx.feishu_tables())
    remark = _remark(kind) if kind != 'broken' else '\n[[SOAI_ORDER_ITEM:v9]]\n{}'
    tables[fx.dp._ORDER].append(fx.rec('nonprod', 订单号码='0400009999',
        产品=fx.link('realProduct', text='P1'), 智子料号='SP-P1', 已出数量='0', 备注=remark,
        客户='C1', **{'下单数量（QTY）': 999}))
    tables[fx.dp._DELIV].append(fx.rec('nonprod_delivery', 客户订单号='0400009999',
        项次='10', 智子料号='SP-P1', 订单数量=999,
        关联订单=fx.link('nonprod') if linked_delivery else []))
    with fx.mocked():
        baseline = fx.dp._planning_inputs('fixture-token')
    with fx.mocked(tables=tables):
        changed = fx.dp._planning_inputs('fixture-token')
    assert changed['orders_by_product'] == baseline['orders_by_product']
    assert changed['demand_by_product'] == baseline['demand_by_product']


def test_non_product_item_does_not_remove_other_product_items_on_same_po():
    tables = copy.deepcopy(fx.feishu_tables())
    tables[fx.dp._ORDER].append(fx.rec('sample_same_po', 订单号码='0100170466',
        产品=fx.link('realProduct', text='P1'), 智子料号='SP-P1', 已出数量='0',
        客户='C1', 备注=_remark('sample', '00020'), **{'下单数量（QTY）': 4}))
    tables[fx.dp._DELIV].append(fx.rec('sample_delivery', 客户订单号='0100170466',
        项次='20', 智子料号='SP-P1', 订单数量=4))
    with fx.mocked():
        baseline = fx.dp._planning_inputs('fixture-token')
    with fx.mocked(tables=tables):
        changed = fx.dp._planning_inputs('fixture-token')
    assert changed['orders_by_product'] == baseline['orders_by_product']
    assert changed['demand_by_product'] == baseline['demand_by_product']


@pytest.mark.parametrize('linked_delivery', [False, True])
def test_same_po_number_from_another_customer_cannot_remove_product_demand(linked_delivery):
    tables = copy.deepcopy(fx.feishu_tables())
    tables[fx.dp._ORDER].append(fx.rec('customer_a_product', 订单号码='0100999999', 产品='P1',
        智子料号='SP-P1', 客户=fx.link('customerA', text='客户A'), 已出数量='0',
        **{'下单数量（QTY）': 5}))
    tables[fx.dp._DELIV].append(fx.rec('customer_a_delivery', 客户订单号='0100999999', 项次='10',
        智子料号='SP-P1', 订单数量=5,
        关联订单=fx.link('customer_a_product') if linked_delivery else []))
    with fx.mocked(tables=tables):
        baseline = fx.dp._planning_inputs('fixture-token')
    tables[fx.dp._ORDER].append(fx.rec('customer_b_tooling', 订单号码='0100999999',
        客户=fx.link('customerB', text='客户B'), 备注=_remark('tooling'), 已出数量='0',
        **{'下单数量（QTY）': 1}))
    with fx.mocked(tables=tables):
        changed = fx.dp._planning_inputs('fixture-token')
    assert changed['orders_by_product'] == baseline['orders_by_product']
    assert changed['demand_by_product'] == baseline['demand_by_product']


def test_explicit_product_link_wins_over_same_customer_non_product_text_fallback():
    tables = copy.deepcopy(fx.feishu_tables())
    tables[fx.dp._DELIV][0]['fields']['关联订单'] = fx.link('o1')
    tables[fx.dp._ORDER].append(fx.rec('sample_same_item', 订单号码='0100170466', 客户='C1',
        备注=_remark('sample', '1'), 已出数量='0', **{'下单数量（QTY）': 4}))
    with fx.mocked():
        baseline = fx.dp._planning_inputs('fixture-token')
    with fx.mocked(tables=tables):
        changed = fx.dp._planning_inputs('fixture-token')
    assert changed['demand_by_product'] == baseline['demand_by_product']


@pytest.mark.parametrize('kind', ['sample', 'tooling', 'broken'])
def test_readiness_uses_the_same_production_item_scope(kind):
    tables = copy.deepcopy(fx.feishu_tables())
    remark = _remark(kind) if kind != 'broken' else '\n[[SOAI_ORDER_ITEM:v9]]\n{}'
    tables[fx.dp._ORDER].append(fx.rec('nonprod', 订单号码='0400009999', 产品='P1',
        智子料号='SP-P1', 已出数量='0', 备注=remark, **{'下单数量（QTY）': 999}))
    app = Flask(__name__)
    app.register_blueprint(fx.dp.delivery_bp)
    with fx.mocked():
        baseline = app.test_client().get('/api/erp/delivery/readiness').json
    with fx.mocked(tables=tables):
        changed = app.test_client().get('/api/erp/delivery/readiness').json
    assert changed == baseline and changed['success'] is True
