"""Closed and non-production order identities cannot generate production demand."""
import copy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import feishu_mirror as mirror
import planning_fixture as fx
from order_items import encode_order_item_remark
from test_erp_local import F, T_ORDER, env, turn_on  # noqa: F401


def order(rid, po, line, *, closed=False, customer='C1'):
    return fx.rec(rid, 订单号码=po, 客户=customer, 产品=fx.link('realProduct', text='P1'),
                  智子料号='SP-P1', 已出数量='0', 是否完结='订单完结' if closed else '未完结',
                  备注=encode_order_item_remark(customer_line_no=line), **{'下单数量（QTY）': 120})


def delivery(rid, po, line, quantity=120, linked=None):
    return fx.rec(rid, 客户订单号=po, 项次=line, 智子料号='SP-P1', 订单数量=quantity,
                  关联订单=fx.link(linked) if linked else [])


def plan(tables):
    with fx.mocked(tables=tables):
        return fx.dp._planning_inputs('fixture-token')


@pytest.mark.parametrize('linked', [False, True])
def test_closed_order_and_uniquely_identified_legacy_delivery_add_no_demand(linked):
    tables = copy.deepcopy(fx.feishu_tables())
    baseline = plan(tables)
    tables[fx.dp._ORDER].append(order('history', '0300052047', '00010', closed=True))
    tables[fx.dp._DELIV].append(delivery('historicLine', '0300052047', '10',
                                         linked='history' if linked else None))
    tables[fx.dp._DELIV].append(fx.rec('historicBatch', 客户订单号='0300052047', 项次='10',
        智子料号='SP-P1', 批次序号=1, 计划交付数量=120))
    actual = plan(tables)
    assert actual['orders_by_product'] == baseline['orders_by_product']
    assert actual['demand_by_product'] == baseline['demand_by_product']


def test_closed_product_item_does_not_remove_open_item_of_same_customer_po():
    tables = copy.deepcopy(fx.feishu_tables())
    tables[fx.dp._ORDER].append(order('open', '0300052047', '20'))
    tables[fx.dp._DELIV].append(delivery('openLine', '0300052047', '20', 7, linked='open'))
    baseline = plan(tables)
    tables[fx.dp._ORDER].append(order('history', '0300052047', '00010', closed=True))
    tables[fx.dp._DELIV].append(delivery('closedLine', '0300052047', '10'))
    actual = plan(tables)
    assert actual['orders_by_product'] == baseline['orders_by_product']
    assert actual['demand_by_product'] == baseline['demand_by_product']


def test_other_customer_closed_link_cannot_classify_an_unlinked_product_batch():
    tables = copy.deepcopy(fx.feishu_tables())
    tables[fx.dp._ORDER].append(order('open', '0300052047', '10', customer=fx.link('customerB', text='B')))
    tables[fx.dp._DELIV].append(delivery('openLine', '0300052047', '10', 7))
    tables[fx.dp._DELIV].append(fx.rec('openBatch', 客户订单号='0300052047', 项次='10',
        智子料号='SP-P1', 批次序号=1, 计划交付数量=7))
    baseline = plan(tables)
    tables[fx.dp._ORDER].append(order('history', '0300052047', '10', closed=True,
                                     customer=fx.link('customerA', text='A')))
    tables[fx.dp._DELIV].append(delivery('closedLine', '0300052047', '10', linked='history'))
    actual = plan(tables)
    assert actual['orders_by_product'] == baseline['orders_by_product']
    assert actual['demand_by_product'] == baseline['demand_by_product']


def test_unknown_customer_or_missing_link_does_not_expand_closed_text_matching():
    tables = copy.deepcopy(fx.feishu_tables())
    tables[fx.dp._ORDER].append(order('open', '0300052047', '20'))
    tables[fx.dp._DELIV].append(delivery('unresolvedLine', '0300052047', '10', 7))
    baseline = plan(tables)
    tables[fx.dp._ORDER].append(order('history', '0300052047', '10', closed=True, customer=''))
    actual = plan(tables)
    assert actual['demand_by_product'] == baseline['demand_by_product']


@pytest.fixture
def delivery_client(monkeypatch):
    source = {'record': order('source', '0300052047', '10')}
    create = Mock(return_value={'code': 0, 'data': {'record': {'record_id': 'newBatch'}}})
    monkeypatch.setattr(fx.dp, '_token', lambda: 'fixture-token')
    monkeypatch.setattr(fx.dp, '_get_record', lambda tid, rid, token: copy.deepcopy(source['record']))
    monkeypatch.setattr(fx.dp, '_create', create)
    monkeypatch.setattr(mirror, 'refresh_soon', Mock())
    app = Flask(__name__)
    app.register_blueprint(fx.dp.delivery_bp)
    return app.test_client(), source, create


def request_body():
    return {'order_record_id': 'source', 'customer_order_no': '0300052047',
            'line_no': '10', 'order_qty': 120, 'plan_qty': 7}


@pytest.mark.parametrize('kind', ['closed', 'sample', 'tooling', 'needs_review', 'unlinked', 'missing'])
def test_from_order_rejects_ineligible_source_before_creating_any_batch(delivery_client, kind):
    client, source, create = delivery_client
    fields = source['record']['fields']
    if kind == 'closed':
        fields['是否完结'] = '订单完结'
    elif kind in ('sample', 'tooling'):
        fields['备注'] = encode_order_item_remark(order_kind=kind, item_description='Customer source')
    elif kind == 'needs_review':
        fields['备注'] = '\n[[SOAI_ORDER_ITEM:v9]]\n{}'
    elif kind == 'unlinked':
        fields['产品'] = []
    else:
        source['record'] = None
    response = client.post('/api/erp/delivery/from-order', json=request_body())
    assert response.status_code == (404 if kind == 'missing' else 400)
    assert response.json['success'] is False
    create.assert_not_called()


def test_from_order_uses_order_quantity_and_creates_only_an_open_product_batch(delivery_client):
    client, source, create = delivery_client
    original = copy.deepcopy(source['record'])
    response = client.post('/api/erp/delivery/from-order', json=request_body())
    assert response.status_code == 200 and response.json['success'] is True
    fields = create.call_args.args[1]
    assert fields['关联订单'] == ['source']
    assert fields['订单数量'] == 120 and fields['计划交付数量'] == 7
    assert source['record'] == original


def test_order_read_failure_never_becomes_permission_to_create(delivery_client, monkeypatch):
    client, _, create = delivery_client
    monkeypatch.setattr(fx.dp, '_get_record', Mock(side_effect=RuntimeError('read unavailable')))
    response = client.post('/api/erp/delivery/from-order', json=request_body())
    assert response.status_code == 500 and response.json['success'] is False
    create.assert_not_called()


@pytest.mark.parametrize('kind', ['closed', 'sample', 'tooling', 'missing'])
def test_from_order_guard_reads_real_local_adapter_without_feishu_table_access(env, monkeypatch, kind):
    schema = next(row for row in env.sb.db['erp_table'] if row['table_id'] == T_ORDER)
    schema['fields'] = copy.deepcopy(schema['fields']) + [
        F('done', '是否完结', 3, options=[{'name': '未完结'}, {'name': '订单完结'}]),
        F('item', '备注', 1),
    ]
    env.store._schema = None
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    monkeypatch.setenv('FEISHU_TABLES_READ', 'mirror')
    turn_on(monkeypatch, 'local')
    monkeypatch.setattr(fx.dp, '_token', lambda: 'fixture-token')
    if kind != 'missing':
        remark = (encode_order_item_remark() if kind == 'closed' else
                  encode_order_item_remark(order_kind=kind, item_description='Customer source'))
        env.store.insert({'table_id': T_ORDER, 'record_id': 'recSource', 'fields': {
            '产品': ['prA'], '下单数量（QTY）': '120', '备注': remark,
            '是否完结': '订单完结' if kind == 'closed' else '未完结'},
            'created_time': 1, 'last_modified_time': 1, 'pos': 1, 'deleted_at': None})
    before = copy.deepcopy(env.sb.db.get('erp_record', []))
    app = Flask(__name__)
    app.register_blueprint(fx.dp.delivery_bp)
    response = app.test_client().post('/api/erp/delivery/from-order',
        json={'order_record_id': 'recSource', 'order_qty': 120, 'plan_qty': 7})
    assert response.status_code == (404 if kind == 'missing' else 400), response.json
    assert env.sb.db.get('erp_record', []) == before
    assert not any('/bitable/' in url for _, url in env.fs.calls)
