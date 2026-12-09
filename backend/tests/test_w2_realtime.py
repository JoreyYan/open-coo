"""W2-1 读取实时化:出货链 8 张表进 10 分钟快轮;ERP 写完几秒内整表刷进副本;绕开读取层的读取接上读取层。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sys
import time

import pytest
from flask import Flask, jsonify

sys.path.insert(0, str(Path(__file__).parents[1]))
import feishu_mirror as fm  # noqa: E402
import master_data as md  # noqa: E402

BACKEND = Path(__file__).parents[1]
W2 = ('订单', '交付计划批次', 'INV出货单主表', 'INV出货明细', '出库单头表', '出库记录', '仓库', '报价记录表')
UTC = timezone.utc


def _run(minutes_ago, trigger):
    return {'started_at': (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat(), 'trigger': trigger}


def test_quick_round_covers_master_and_shipping_tables():
    assert set(W2) <= set(fm.QUICK_TABLES.values()) and set(fm.MASTER_TABLES.values()) <= set(fm.QUICK_TABLES.values())
    now = datetime.now(UTC)
    assert fm.due([_run(30, 'daily-check'), _run(3, 'daily-check:quick')], now) is None
    assert fm.due([_run(30, 'daily-check'), _run(3, 'daily-check:master')], now) is None     # 旧记录照认
    assert fm.due([_run(30, 'daily-check'), _run(12, 'daily-check:quick')], now) == 'master'
    assert fm.due([_run(30, 'daily-check'), _run(1, 'write:refresh')], now) == 'master'       # 写后刷新不算快轮


def test_kick_quick_round_runs_all_tables(monkeypatch):
    calls = []

    class SB:
        def table(self, _):
            return self

        def select(self, _):
            return self

        def order(self, *a, **k):
            return self

        def limit(self, _):
            return self

        def execute(self):
            from types import SimpleNamespace
            return SimpleNamespace(data=[_run(30, 'daily-check'), _run(12, 'daily-check:quick')])
    monkeypatch.setattr(fm, '_sb', lambda: SB())
    monkeypatch.setattr(fm, '_state', {'checked_at': 0.0, 'off_until': 0.0})
    monkeypatch.setattr(fm, 'run', lambda trigger, tables=None, **k: calls.append((trigger, set(tables.values()))))
    assert fm.kick('daily-check') is True
    for _ in range(100):
        if calls:
            break
        time.sleep(0.02)
    assert calls == [('daily-check:quick', set(fm.MIRROR_TABLES.values()))]


@pytest.fixture
def writer(monkeypatch):
    calls = []
    monkeypatch.setattr(fm, 'WRITE_DEBOUNCE_SEC', 0.05)
    monkeypatch.setattr(fm, '_pending', set())
    monkeypatch.setattr(fm, '_writer', {'busy': False})
    monkeypatch.setattr(fm, 'run', lambda trigger, tables=None, **k: calls.append((trigger, set(tables.values()))))
    yield calls


def _wait_idle():
    for _ in range(200):
        if not fm._writer['busy']:
            return
        time.sleep(0.02)
    raise AssertionError('refresh worker never finished')


def test_refresh_soon_coalesces_writes(writer):
    assert fm.refresh_soon('订单', '交付计划批次') is True
    assert fm.refresh_soon('交付计划批次', 'INV出货明细') is True       # 去抖期间再来:合并
    assert fm.refresh_soon('不存在的表') is False
    _wait_idle()
    assert writer == [('write:refresh', {'订单', '交付计划批次', 'INV出货明细'})]


def test_writes_tables_refreshes_only_after_success(writer):
    app = Flask(__name__)

    @md.writes_tables('出库单头表', '仓库')
    def ok():
        return jsonify(success=True)

    @md.writes_tables('出库单头表')
    def fail_tuple():
        return jsonify(success=False), 400

    @md.writes_tables('出库单头表')
    def fail_resp():
        r = jsonify(success=False)
        r.status_code = 502
        return r

    with app.test_request_context('/x', method='POST'):
        fail_tuple()
        fail_resp()
        _wait_idle()
        assert writer == []
        assert ok().status_code == 200
    _wait_idle()
    assert writer == [('write:refresh', {'出库单头表', '仓库'})]
    with pytest.raises(ValueError):
        md.writes_tables('订单表')            # 写错表名:导入时就报错


# 每个写出货链表的接口都要挂 @writes_tables,漏了查看页面就看不到刚保存的东西
WRITE_ROUTES = {
    'order_api.py': ['/api/erp/orders/create', '/api/erp/orders/<record_id>',
                     '/api/erp/orders/<record_id>/attachment', '/api/erp/orders/reconcile-shipped'],
    'invoice_api.py': ['/api/erp/invoice/submit', '/api/erp/invoice/revoke', '/api/erp/invoice/link-outbound'],
    'outbound_api.py': ['/api/erp/outbound/submit', '/api/erp/outbound/revoke', '/api/erp/outbound/generate-pdf'],
    'inbound_api.py': ['/api/erp/inbound/direct', '/api/erp/inbound/submit', '/api/erp/inbound/rework',
                       '/api/erp/inbound/revoke', '/api/erp/inbound/rework-return'],
    'delivery_plan_api.py': ['/api/erp/delivery/import', '/api/erp/delivery/batch', '/api/erp/delivery/from-order',
                             '/api/erp/delivery/batch/<record_id>', '/api/erp/delivery/link-invoice-detail'],
    'api.py': ['/api/erp/generate-quote'],
}


@pytest.mark.parametrize('module', sorted(WRITE_ROUTES))
def test_every_shipping_write_endpoint_refreshes_copies(module):
    src = (BACKEND / module).read_text(encoding='utf-8')
    for path in WRITE_ROUTES[module]:
        blocks = re.findall(r"\.route\('" + re.escape(path) + r"'(?:,\s*methods=\[([^\]]*)\])?\)\n((?:@[^\n]*\n)*)def ", src)
        writes = [deco for methods, deco in blocks if 'GET' not in (methods or "'GET'")]
        assert writes, (module, path)
        assert all('@writes_tables(' in d for d in writes), (module, path)


def test_dashboard_and_ledger_readers_go_through_read_layer():
    import dashboard_api
    import inv_ledger_api
    assert hasattr(dashboard_api._list, '__wrapped__') and hasattr(inv_ledger_api._list, '__wrapped__')
