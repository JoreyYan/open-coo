"""开新单的下拉:ERP 里停用的客户 / 收货地址 / 出货主体选不到;没有停用的时候输出和原来一模一样。"""
from pathlib import Path
import sys

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import master_data as md  # noqa: E402
import md_model as mm  # noqa: E402
from test_md_write import FakeSB  # noqa: E402

CUST, ADDR, SELL = md.CUSTOMER, md.ADDRESS, md.SELLER
FEISHU = {
    CUST: [{'record_id': 'c1', 'fields': {'简称': '乐马', '全称': '乐马科技'}},
           {'record_id': 'c2', 'fields': {'简称': '乐马', '全称': '乐马电子'}}],
    ADDR: [{'record_id': 'a1', 'fields': {'客户': [{'record_ids': ['c1'], 'text_arr': ['乐马']}], '收货人': '张三'}},
           {'record_id': 'a2', 'fields': {'客户': [{'record_ids': ['c1'], 'text_arr': ['乐马']}], '收货人': '李四'}}],
    SELL: [{'record_id': 'e1', 'fields': {'主体简称': '思玛特'}}, {'record_id': 'e2', 'fields': {'主体简称': '旧主体'}}],
}


@pytest.fixture
def env(monkeypatch):
    import invoice_api
    import order_api
    import outbound_api
    sb = FakeSB()
    sb.db['md_customer'] = [{'id': 'c1', 'disabled': False}, {'id': 'c2', 'disabled': False}]
    sb.db['md_customer_address'] = [{'id': 'a1', 'disabled': False}, {'id': 'a2', 'disabled': False}]
    sb.db['md_seller'] = [{'id': 'e1', 'disabled': False}, {'id': 'e2', 'disabled': False}]
    monkeypatch.setattr(md, '_client', {'sb': sb})
    monkeypatch.setattr(md, '_disabled', {})
    for mod in (invoice_api, order_api, outbound_api):
        monkeypatch.setattr(mod, '_get_token', lambda: 'tok')
        monkeypatch.setattr(mod, '_list_records', lambda tid, token, *a, **k: [dict(r) for r in FEISHU[tid]])
    app = Flask(__name__)
    for bp in (invoice_api.invoice_bp, order_api.order_bp, outbound_api.outbound_bp):
        app.register_blueprint(bp)
    return sb, app.test_client()


def _get(c):
    return {'inv_cust': c.get('/api/erp/invoice/customers').json, 'sellers': c.get('/api/erp/invoice/sellers').json,
            'orders': c.get('/api/erp/orders/customers').json, 'outbound': c.get('/api/erp/outbound/customers').json}


def test_nothing_disabled_lists_everything(env):
    sb, c = env
    got = _get(c)
    assert [x['record_id'] for x in got['inv_cust']['customers']] == ['c1', 'c2']
    assert [a['record_id'] for a in got['inv_cust']['customers'][0]['addresses']] == ['a1', 'a2']
    assert [x['record_id'] for x in got['sellers']['sellers']] == ['e1', 'e2']
    assert len(got['orders']['all_customers']) == 2 and len(got['outbound']['customers']) == 2


def test_disabled_ones_drop_out_of_new_order_pickers(env):
    sb, c = env
    for t, rid in (('md_customer', 'c2'), ('md_customer_address', 'a2'), ('md_seller', 'e2')):
        next(r for r in sb.db[t] if r['id'] == rid)['disabled'] = True
    md.forget_disabled()
    got = _get(c)
    assert [x['record_id'] for x in got['inv_cust']['customers']] == ['c1']
    assert [a['record_id'] for a in got['inv_cust']['customers'][0]['addresses']] == ['a1']
    assert [x['record_id'] for x in got['sellers']['sellers']] == ['e1']
    assert [x['record_id'] for x in got['orders']['all_customers']] == ['c1']
    assert [x['record_id'] for x in got['outbound']['customers']] == ['c1']


def test_disabled_lookup_failure_never_blocks_new_orders(env):
    sb, c = env
    sb.missing.add('md_customer')
    md.forget_disabled()
    assert md.disabled_ids(CUST) == set()
    assert len(c.get('/api/erp/orders/customers').json['all_customers']) == 2


def test_disabled_cache_is_cleared_by_md_write(env, monkeypatch):
    sb, _ = env
    assert md.disabled_ids(SELL) == set()
    next(r for r in sb.db['md_seller'] if r['id'] == 'e2')['disabled'] = True
    assert md.disabled_ids(SELL) == set()                       # 30 秒缓存
    md.forget_disabled(SELL)
    assert md.disabled_ids(SELL) == {'e2'}
    assert mm.TARGET[md.TABLES[SELL]] == 'md_seller'
