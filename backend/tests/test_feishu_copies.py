"""飞书故障开关 FEISHU_TABLES_READ=mirror:非主数据的在用表读 Supabase 副本;不设时一切照旧。"""
from pathlib import Path
import sys

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import site_config  # noqa: E402  (tests/conftest.py 让它读假配置)
import master_data as md  # noqa: E402
from test_md_write import FakeSB  # noqa: E402

ORDER, WAREHOUSE, PURCHASE, OTHER = site_config.get('ORDER_TABLE_ID'), site_config.get('WAREHOUSE_TABLE_ID'), md.PURCHASE_TABLE, site_config.get('PROCUREMENT_EXEC_TABLE_ID')


VIEW = Flask(__name__)


@pytest.fixture
def sb(monkeypatch):
    s = FakeSB()
    s.db['feishu_mirror'] = [
        {'table_id': ORDER, 'record_id': 'o2', 'fields': {'订单号': 'SO-2'}, 'feishu_pos': 1, 'deleted_at': None},
        {'table_id': ORDER, 'record_id': 'o1', 'fields': {'订单号': 'SO-1'}, 'feishu_pos': 0, 'deleted_at': None},
        {'table_id': ORDER, 'record_id': 'o9', 'fields': {'订单号': 'SO-9'}, 'feishu_pos': 2, 'deleted_at': '2026-10-01'},
    ]
    s.db['purchase_order'] = [{'feishu_record_id': 'p1', 'raw': {'订单号': 'PO-1', '是否到货': '未到货'}},
                              {'feishu_record_id': 'p2', 'raw': {'订单号': 'PO-2'}}]
    monkeypatch.setattr(md, '_client', {'sb': s})
    monkeypatch.setattr(md, '_copy_stats', md.Counter())
    monkeypatch.delenv('FEISHU_TABLES_READ', raising=False)
    return s


def helpers(calls):
    @md.reads_table('tid')
    def list_records(tid, token):
        calls.append(('list', tid))
        return [{'record_id': 'feishu', 'fields': {}}]

    @md.reads_record('table_id', 'record_id')
    def get_record(table_id, record_id, token):
        calls.append(('get', table_id, record_id))
        return {'record_id': record_id, 'fields': {'from': 'feishu'}}

    @md.reads_table('table_id', app_param='app_token')
    def list_in_app(app_token, table_id, token):
        calls.append(('app', app_token, table_id))
        return []
    return list_records, get_record, list_in_app


def test_default_reads_feishu_and_never_touches_copies(sb):
    calls = []
    lst, get, _ = helpers(calls)
    sb.db['_boom'] = True                                # 默认模式下不许碰 Supabase
    sb.missing.update({'feishu_mirror', 'purchase_order'})
    assert lst(ORDER, 't') == [{'record_id': 'feishu', 'fields': {}}]
    assert get(PURCHASE, 'p1', 't')['fields'] == {'from': 'feishu'}
    assert calls == [('list', ORDER), ('get', PURCHASE, 'p1')]


def test_mirror_mode_serves_supabase_copies(sb, monkeypatch):
    monkeypatch.setenv('FEISHU_TABLES_READ', 'mirror')
    calls = []
    lst, get, in_app = helpers(calls)
    ctx = VIEW.test_request_context('/x', method='GET')
    ctx.push()
    assert [r['record_id'] for r in lst(ORDER, 't')] == ['o1', 'o2']          # 飞书顺序,删除的不要
    assert lst(ORDER, 't')[0] == {'id': 'o1', 'record_id': 'o1', 'fields': {'订单号': 'SO-1'}}
    assert [r['fields']['订单号'] for r in lst(PURCHASE, 't')] == ['PO-1', 'PO-2']
    assert get(ORDER, 'o2', 't')['fields'] == {'订单号': 'SO-2'}
    assert get(PURCHASE, 'p2', 't')['fields'] == {'订单号': 'PO-2'}
    assert calls == []
    assert get(ORDER, 'o9', 't')['fields'] == {'from': 'feishu'}               # 副本里没有(已删):照旧问飞书
    assert lst(WAREHOUSE, 't') == [{'record_id': 'feishu', 'fields': {}}]       # 副本是空的:照旧读飞书
    assert lst(OTHER, 't') == [{'record_id': 'feishu', 'fields': {}}]           # 没有副本的表:照旧
    in_app('other-app', ORDER, 't')                                            # 别的飞书应用:照旧
    assert calls == [('get', ORDER, 'o9'), ('list', WAREHOUSE), ('list', OTHER), ('app', 'other-app', ORDER)]
    assert md._copy_stats['订单:list'] == 2 and md._copy_stats['仓库:empty'] == 1
    ctx.pop()


@pytest.mark.parametrize('method', ['POST', 'PUT', 'DELETE', None])
def test_save_requests_and_background_jobs_read_feishu(sb, monkeypatch, method):
    """出库/入库/出货单保存是"读出数量 → 加减 → 写回",必须读飞书现值,不能读晚了的副本"""
    monkeypatch.setenv('FEISHU_TABLES_READ', 'mirror')
    calls = []
    lst, get, _ = helpers(calls)
    ctx = VIEW.test_request_context('/x', method=method) if method else None
    if ctx:
        ctx.push()
    try:
        assert get(WAREHOUSE, 'b1', 't')['fields'] == {'from': 'feishu'}
        assert get(PURCHASE, 'p1', 't')['fields'] == {'from': 'feishu'}
        assert lst(ORDER, 't') == [{'record_id': 'feishu', 'fields': {}}]
    finally:
        if ctx:
            ctx.pop()
    assert calls == [('get', WAREHOUSE, 'b1'), ('get', PURCHASE, 'p1'), ('list', ORDER)]
    assert md._copy_stats['订单:write_request_feishu'] == 1


def test_copy_read_error_falls_back_to_feishu(sb, monkeypatch):
    monkeypatch.setenv('FEISHU_TABLES_READ', 'mirror')
    sb.missing.add('purchase_order')
    calls = []
    lst, _, _ = helpers(calls)
    with VIEW.test_request_context('/x', method='GET'):
        assert lst(PURCHASE, 't') == [{'record_id': 'feishu', 'fields': {}}]
    assert md._copy_stats['采购表:error'] == 1


def test_status_reports_copy_mode(sb, monkeypatch):
    monkeypatch.setenv('FEISHU_TABLES_READ', 'mirror')
    monkeypatch.setattr(md, '_cache', {'runs': None, 'runs_at': 0.0, 'ftypes': {}, 'ctx': None, 'ctx_at': 0.0})
    sb.db['feishu_mirror_run'] = [{'started_at': '2026-10-27T03:00:00+00:00', 'finished_at': '2026-10-27T03:01:00+00:00',
                                   'summary': {'订单': {'feishu': 2}}}]
    app = Flask(__name__)
    app.register_blueprint(md.master_bp)
    j = app.test_client().get('/api/erp/master-data/status').json
    assert j['copies']['mode'] == 'mirror' and j['copies']['age_min']['订单'] is not None
    assert '采购表' not in j['copies']['age_min']
