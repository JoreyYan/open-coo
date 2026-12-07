"""Exercise the order blueprint without any Feishu, Supabase or production writes."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import master_data
import order_api as api
from order_items import decode_order_item_remark, encode_order_item_remark


@pytest.fixture
def client(monkeypatch):
    writes = []
    gates = []
    monkeypatch.setattr(api, '_get_token', lambda: 'fixture-token')
    monkeypatch.setattr(master_data.fm, 'refresh_soon', lambda *args: None)
    monkeypatch.setattr(api, '_create_record', lambda table, fields, token:
                        writes.append(fields) or {'code': 0, 'data': {'record': {'record_id': 'recNew'}}})
    monkeypatch.setattr(api, '_get_record', lambda *args: {
        'record_id': 'recProduct', 'fields': {'产品名称': '正式产品名', '产品料号': 'ZZ-REAL'},
    })
    monkeypatch.setitem(sys.modules, 'project_api', SimpleNamespace(order_stage_gate=lambda *args:
                        gates.append(args) or (True, '')))
    app = Flask(__name__)
    app.register_blueprint(api.order_bp)
    test_client = app.test_client()
    test_client.writes = writes
    test_client.gates = gates
    return test_client


def create(client, **patch):
    payload = {'order_no': '0400002392', 'customer_record_id': 'recCustomer',
               'product_record_id': 'recProduct', 'qty_total': 1, 'unit_price': 25,
               'remark': '普通备注\n保留第二行\n'}
    payload.update(patch)
    return client.post('/api/erp/orders/create', json=payload)


@pytest.mark.parametrize('kind', ['sample', 'tooling'])
def test_non_product_item_can_keep_customer_identity_without_fake_product(client, kind):
    response = create(client, order_kind=kind, product_record_id='',
                      item_description='客户原文品名', customer_line_no='10', unit='SET')
    assert response.status_code == 200
    fields = client.writes[0]
    assert '产品' not in fields and '智子料号' not in fields
    assert fields['下单数量（QTY）'] == 1
    item = decode_order_item_remark(fields['备注'])
    assert item['remark'] == '普通备注\n保留第二行\n'
    assert item['order_kind'] == kind and item['item_description'] == '客户原文品名'
    assert response.json['customer_line_no'] == '10' and response.json['unit'] == 'SET'
    assert not client.gates


def test_original_product_create_keeps_link_stage_gate_and_default_unfinished(client):
    response = create(client, finished='订单完结', qty_shipped=120)
    assert response.status_code == 200
    assert client.writes[0]['产品'] == ['recProduct']
    assert client.writes[0]['是否完结'] == '未完结'
    assert client.writes[0]['已出数量'] == '0'
    assert client.gates == [('正式产品名', 25, 'ZZ-REAL')]
    assert response.json['order_kind'] == 'product' and response.json['unit'] == ''


def test_tooling_link_is_rejected_but_sample_can_link_a_real_product(client):
    response = create(client, order_kind='tooling', item_description='22kW磁芯模具')
    assert response.status_code == 400 and '母产品信息' in response.json['error']
    assert not client.writes
    response = create(client, order_kind='sample', item_description='正式产品工程样品')
    assert response.status_code == 200 and client.writes[0]['产品'] == ['recProduct']


@pytest.mark.parametrize('patch', [
    {'product_record_id': ''}, {'order_kind': 'tooling', 'product_record_id': ''},
    {'order_kind': 'sample', 'item_description': ' '}, {'order_kind': 'unknown'},
    {'qty_total': 0}, {'qty_total': True}, {'qty_total': 'inf'}, {'qty_total': 'NaN'},
    {'unit_price': -1}, {'unit_price': True}, {'unit_price': 'NaN'},
    {'qty_total': 1e308, 'unit_price': 1e308}, {'customer_line_no': 10},
])
def test_invalid_item_is_rejected_before_write(client, patch):
    response = create(client, **patch)
    assert response.status_code == 400 and response.json['error']
    assert not client.writes


@pytest.mark.parametrize('price', [0, '', None])
def test_free_sample_uses_zero_price(client, price):
    response = create(client, order_kind='sample', product_record_id='',
                      item_description='免费工程样品', unit_price=price)
    assert response.status_code == 200
    assert client.writes[0]['单价（RMB）'] == '0.0'


def test_missing_real_product_and_stage_rejection_do_not_create(client, monkeypatch):
    monkeypatch.setattr(api, '_get_record', lambda *args: None)
    assert create(client).status_code == 400
    assert not client.writes
    monkeypatch.setattr(api, '_get_record', lambda *args: {'fields': {'产品名称': '研发产品'}})
    monkeypatch.setitem(sys.modules, 'project_api', SimpleNamespace(order_stage_gate=lambda *args:
                        (False, '尚未达到量产阶段上限')))
    response = create(client)
    assert response.status_code == 400 and '量产阶段' in response.json['error']
    assert not client.writes


@pytest.mark.parametrize('payload', [[], ['wrong'], None, 'text'])
def test_non_object_payload_has_clear_error(client, payload):
    assert client.post('/api/erp/orders/create', json=payload).status_code == 400
    assert not client.writes


def test_list_and_detail_share_metadata_and_suppress_empty_link_lookup(client, monkeypatch):
    fields = {'订单号码': '0300065971', '下单数量（QTY）': 4,
              '单价（RMB）': '0', '已出数量': '0', '智子料号': 'ZZ-WRONG-LOOKUP',
              '备注': encode_order_item_remark('客户原备注\n', order_kind='sample',
                    item_description='LLC高壓變壓器', customer_line_no='10', unit='PCS')}
    rec = {'record_id': 'recSample', 'fields': fields}
    monkeypatch.setattr(api, '_list_records', lambda *args: [rec])
    monkeypatch.setattr(api, '_get_record', lambda *args: rec)
    listed = client.get('/api/erp/orders/list').json['orders'][0]
    detail = client.get('/api/erp/orders/recSample').json['order']
    for key in ('order_kind', 'item_description', 'customer_line_no', 'unit', 'remark',
                'product_record_id', 'product', 'part_no', 'item_metadata_status',
                'item_metadata_error', 'amount', 'qty_shipped', 'qty_shipped_known', 'qty_remain'):
        assert listed[key] == detail[key]
    assert listed['part_no'] == '' and listed['product'] == ''
    assert listed['item_description'] == 'LLC高壓變壓器' and listed['remark'] == '客户原备注\n'


def test_legacy_linked_order_preserves_product_and_closed_unknown_shipments(client, monkeypatch):
    rec = {'record_id': 'recHistory', 'fields': {'订单号码': '0300052047',
           '产品': [{'text': '原产品名', 'record_ids': ['recProduct']}], '智子料号': 'ZZ-REAL',
           '下单数量（QTY）': 120, '是否完结': '订单完结', '备注': '历史已完成，已出明细待核'}}
    monkeypatch.setattr(api, '_list_records', lambda *args: [rec])
    monkeypatch.setattr(api, '_get_record', lambda *args: rec)
    for result in (client.get('/api/erp/orders/list').json['orders'][0],
                   client.get('/api/erp/orders/recHistory').json['order']):
        assert result['order_kind'] == 'product' and result['unit'] == ''
        assert result['product'] == '原产品名' and result['part_no'] == 'ZZ-REAL'
        assert result['qty_total'] == 120 and result['qty_shipped'] is None
        assert result['qty_shipped_known'] is False and result['qty_remain'] == 0


def test_invalid_stored_metadata_is_marked_for_review(client, monkeypatch):
    rec = {'record_id': 'recBroken', 'fields': {'备注': '普通备注\n[[SOAI_ORDER_ITEM:v9]]\n{"bad":true}'}}
    monkeypatch.setattr(api, '_list_records', lambda *args: [rec])
    result = client.get('/api/erp/orders/list').json['orders'][0]
    assert result['item_metadata_status'] == 'needs_review'
    assert result['remark'] == '普通备注' and 'SOAI_ORDER_ITEM' not in result['remark']
