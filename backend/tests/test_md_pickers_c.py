"""开新单的下拉(产品 / 子件 / 供应商):ERP 里停用的选不到;没有停用的时候输出和原来一模一样;
浏览已有资料的页面(BOM 绑定、技术文档)传 include_disabled=1 照样看得到。"""
from pathlib import Path
import sys

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import master_data as md  # noqa: E402
from test_md_write import FakeSB  # noqa: E402

PROD, SUB, SUP = md.PRODUCT, md.SUBITEM, md.SUPPLIER
FEISHU = {
    PROD: [{'record_id': 'pr1', 'fields': {'产品名称': '谐振电源', '产品料号': [{'text': 'ZZ-H250001A', 'type': 'text'}],
                                           '客户': [{'record_ids': ['c1'], 'text_arr': ['乐马']}]}},
           {'record_id': 'pr2', 'fields': {'产品名称': '旧电感', '产品料号': [{'text': 'ZF-L250002A', 'type': 'text'}],
                                           '客户': [{'record_ids': ['c1'], 'text_arr': ['乐马']}]}}],
    SUB: [{'record_id': 'z1', 'fields': {'物料编号': 'ZB-000001', '产品名称': 'PCB'}},
          {'record_id': 'z2', 'fields': {'物料编号': 'ZB-000002', '产品名称': '旧磁芯'}}],
}


@pytest.fixture
def env(monkeypatch):
    import bom_binding_api
    import bom_library_api
    import order_api
    import ww_kitting_api
    sb = FakeSB()
    sb.db['md_product'] = [{'id': 'pr1', 'disabled': False}, {'id': 'pr2', 'disabled': False}]
    sb.db['md_subitem'] = [{'id': 'z1', 'disabled': False}, {'id': 'z2', 'disabled': False}]
    monkeypatch.setattr(md, '_client', {'sb': sb})
    monkeypatch.setattr(md, '_disabled', {})
    rows = lambda tid, *a, **k: [dict(r) for r in FEISHU[tid]]       # noqa: E731

    def no_supabase():
        raise RuntimeError('no supabase in tests')
    monkeypatch.setattr(bom_binding_api, '_token', lambda: 'tok')
    monkeypatch.setattr(bom_binding_api, '_list_records', rows)
    monkeypatch.setattr(bom_binding_api, 'SupabaseManager', no_supabase)
    monkeypatch.setattr(order_api, '_get_token', lambda: 'tok')
    monkeypatch.setattr(order_api, '_list_records', rows)
    monkeypatch.setattr(ww_kitting_api, 'actor', lambda: 'a@x.com')
    monkeypatch.setattr(ww_kitting_api, 'token', lambda: 'tok')
    monkeypatch.setattr(ww_kitting_api, 'material_options', lambda t: [
        {'material_record_id': r['record_id'], 'material_no': r['fields']['物料编号'], 'name': r['fields']['产品名称']}
        for r in FEISHU[SUB]])
    monkeypatch.setattr(bom_library_api, 'identity', lambda: 'a@x.com')
    monkeypatch.setattr(bom_library_api, 'sb_client', lambda: sb)
    monkeypatch.setattr(bom_library_api, 'catalog', lambda _sb, _t: [
        {'code': r['fields']['物料编号'], 'name': r['fields']['产品名称'], 'record_id': r['record_id']} for r in FEISHU[SUB]])
    app = Flask(__name__)
    for bp in (bom_binding_api.bom_bp, order_api.order_bp, ww_kitting_api.ww_kitting_bp, bom_library_api.library_bp):
        app.register_blueprint(bp)
    return sb, app.test_client()


def _ids(c):
    return {
        'products': [p['record_id'] for p in c.get('/api/erp/products').json['products']],
        'browse': [(p['record_id'], p.get('disabled', False))
                   for p in c.get('/api/erp/products?include_disabled=1').json['products']],
        'subitems': [s['code'] for s in c.get('/api/erp/subitems').json['items']],
        'order': [p['record_id'] for p in c.get('/api/erp/orders/products?customer_record_id=c1').json['products']],
        'kitting': [m['material_record_id'] for m in c.get('/api/erp/ww/kitting/materials').json['items']],
        'library': [m['record_id'] for m in c.get('/api/erp/bom-library/materials?q=zb').json['items']],
    }


def test_nothing_disabled_lists_everything(env):
    _, c = env
    got = _ids(c)
    assert sorted(got['products']) == ['pr1', 'pr2'] and sorted(got['browse']) == [('pr1', False), ('pr2', False)]
    assert got['subitems'] == ['ZB-000001', 'ZB-000002'] and got['order'] == ['pr1', 'pr2']
    assert got['kitting'] == ['z1', 'z2'] and got['library'] == ['z1', 'z2']
    assert 'disabled' not in c.get('/api/erp/products').json['products'][0]      # 输出和原来一样


def test_disabled_ones_drop_out_of_pickers_but_stay_on_browse_pages(env):
    sb, c = env
    next(r for r in sb.db['md_product'] if r['id'] == 'pr2')['disabled'] = True
    next(r for r in sb.db['md_subitem'] if r['id'] == 'z2')['disabled'] = True
    md.forget_disabled()
    got = _ids(c)
    assert got['products'] == ['pr1'] and sorted(got['browse']) == [('pr1', False), ('pr2', True)]
    assert got['subitems'] == ['ZB-000001'] and got['order'] == ['pr1']
    assert got['kitting'] == ['z1'] and got['library'] == ['z1']


def test_procurement_supplier_picker_drops_disabled():
    # api.py 太大不在测试里导入;查源码:供应商下拉在返回前按 disabled_ids(SUPPLIER) 过滤
    src = (Path(__file__).parents[1] / 'api.py').read_text(encoding='utf-8')
    body = src.split("def procurement_suppliers():", 1)[1].split('\n@app.route', 1)[0]
    assert 'disabled_ids(SUPPLIER)' in body and "it['record_id'] not in off" in body


def test_browse_pages_ask_for_disabled_products():
    fe = Path(__file__).parents[2] / 'frontend' / 'soai-frontend' / 'src' / 'app' / 'erp'
    for page in ('bom-binding/page.tsx', 'tech-docs/page.tsx'):
        assert "/api/erp/products?include_disabled=1" in (fe / page).read_text(encoding='utf-8'), page
