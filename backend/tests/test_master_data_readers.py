"""1-2: existing Feishu read helpers route the six master tables through master_data; nothing else changes."""
import ast
from pathlib import Path
import sys

import pytest

BACKEND = Path(__file__).parents[1]
sys.path.insert(0, str(BACKEND))
import site_config  # noqa: E402  (tests/conftest.py 让它读假配置)
import feishu_mirror as fm  # noqa: E402
import master_data as md  # noqa: E402

SUP = md.SUPPLIER
OTHER = site_config.get('WAREHOUSE_TABLE_ID')      # 仓库:不是主数据,永远直通


@pytest.fixture
def spy(monkeypatch):
    calls = {'list': [], 'get': [], 'fn': []}

    def fake_list(tid, feishu_list):
        calls['list'].append(tid)
        return ['from-master-data', feishu_list()]

    def fake_get(tid, rid, feishu_get):
        calls['get'].append((tid, rid))
        return ('from-master-data', feishu_get())
    monkeypatch.setattr(md, 'list_records', fake_list)
    monkeypatch.setattr(md, 'get_record', fake_get)
    return calls


def test_non_master_tables_pass_straight_through(spy):
    @md.reads_table('table_id')
    def lister(table_id, token, page_size=500, require_complete=False):
        spy['fn'].append((table_id, token, page_size, require_complete))
        return ['feishu']
    assert lister(OTHER, 't', require_complete=True) == ['feishu']
    assert spy['fn'] == [(OTHER, 't', 500, True)] and spy['list'] == []


def test_master_tables_go_through_master_data_with_the_original_call(spy):
    @md.reads_table('tid')
    def lister(tid, token):
        spy['fn'].append((tid, token))
        return ['feishu']

    @md.reads_record('table_id', 'record_id')
    def getter(table_id, record_id, token):
        return {'record_id': record_id, 'fields': {}}
    assert lister(SUP, 't') == ['from-master-data', ['feishu']] and spy['fn'] == [(SUP, 't')]
    assert lister(tid=SUP, token='k') == ['from-master-data', ['feishu']]          # keyword call too
    assert getter(SUP, 'r1', 't') == ('from-master-data', {'record_id': 'r1', 'fields': {}})
    assert spy['list'] == [SUP, SUP] and spy['get'] == [(SUP, 'r1')]


def test_other_feishu_app_passes_through(spy):
    @md.reads_table('table_id', app_param='app_token')
    def lister(app_token, table_id, token, page_size=500):
        return ['feishu']
    assert lister('someOtherApp', SUP, 't') == ['feishu'] and spy['list'] == []
    assert lister(fm._APP, SUP, 't') == ['from-master-data', ['feishu']] and spy['list'] == [SUP]


def test_feishu_mode_returns_exactly_what_feishu_returned(monkeypatch):
    monkeypatch.delenv('MASTER_READ', raising=False)
    monkeypatch.setattr(md, '_sb', lambda: pytest.fail('feishu mode must not touch the mirror'))
    items = [{'id': 'r1', 'record_id': 'r1', 'fields': {'供应商厂家': '恒通'}}]

    @md.reads_table('table_id')
    def lister(table_id, token):
        return items

    @md.reads_record('table_id', 'record_id')
    def getter(table_id, record_id, token):
        return items[0]
    assert lister(SUP, 't') is items and getter(SUP, 'r1', 't') is items[0]


# 1-2 接上的辅助函数:有人把装饰器删了、或者改了参数名,这里会挂
WIRED = {
    'feishu_record_reader.py': {'list_records': 'reads_table'},
    'inbound_api.py': {'_list_records': 'reads_table', '_get_record': 'reads_record'},
    'invoice_api.py': {'_get_record': 'reads_record'},
    'order_api.py': {'_list_records': 'reads_table', '_get_record': 'reads_record'},
    'outbound_api.py': {'_get_record': 'reads_record'},
    'bom_binding_api.py': {'_list_records': 'reads_table'},
    'delivery_plan_api.py': {'_list_records': 'reads_table'},
    'subcontract_api.py': {'_list_records': 'reads_table'},
    'supplier_portal_api.py': {'_list_records': 'reads_table'},
    'supplier_recon_api.py': {'_list': 'reads_table'},
    'api.py': {'_bitable_list_records': 'reads_table'},
}


@pytest.mark.parametrize('fname', sorted(WIRED))
def test_helpers_are_wired_with_matching_parameter_names(fname):
    tree = ast.parse((BACKEND / fname).read_text(encoding='utf-8'))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fn, deco in WIRED[fname].items():
        node = funcs[fn]
        params = [a.arg for a in node.args.args]
        hit = [d for d in node.decorator_list if isinstance(d, ast.Call) and getattr(d.func, 'id', '') == deco]
        assert hit, f'{fname}:{fn} 没有 @{deco}'
        named = [a.value for a in hit[0].args if isinstance(a, ast.Constant)] + \
                [k.value.value for k in hit[0].keywords if isinstance(k.value, ast.Constant)]
        assert all(n in params for n in named), f'{fname}:{fn} 装饰器参数名 {named} 不在函数参数 {params} 里'
