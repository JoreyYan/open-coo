"""建表脚本:计划正确、两遍建表、重复跑不重建、模板里没有本公司信息。不连真飞书。"""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / 'tools' / 'opensource')]
import init_tables as it  # noqa: E402


class FakeFeishu:
    def __init__(self, existing=None):
        self.existing = dict(existing or {})
        self.calls = []
        self.n = 0
        self.fields_of = {}

    def tables(self, app):
        return dict(self.existing.get(app, {}))

    def fields(self, app, table):
        return set(self.fields_of.get(table, set()))

    def call(self, method, path, body=None, params=None):
        self.calls.append((method, path, body))
        if path.endswith('/tables'):
            self.n += 1
            return {'table_id': f'tblNEW{self.n:02d}'}
        return {}


TEMPLATE = {'bases': {
    'ERP_APP_TOKEN': {'tables': [
        {'config_key': 'SUPPLIER_TABLE_ID', 'name': '供应商建档', 'fields': [
            {'field_name': '类别', 'type': 3, 'property': {'options': [{'name': 'PCB'}]}},
            {'field_name': '供应商名称', 'type': 1, 'is_primary': True}]},
        {'config_key': 'SUBITEM_TABLE_ID', 'name': '子件建档', 'fields': [
            {'field_name': '产品名称', 'type': 1, 'is_primary': True},
            {'field_name': '供应商', 'type': 18, 'property': {'table': 'SUPPLIER_TABLE_ID', 'multiple': False}},
            {'field_name': '引用', 'type': 19, 'property': {}},
            {'field_name': '老关联', 'type': 18, 'property': {'table': None}}]}]},
    'TEST_BASE_TOKEN': {'tables': []}}}


class Plan(unittest.TestCase):
    def test_plan_orders_primary_first_and_splits_links(self):
        steps = {s['config_key']: s for s in it.plan(TEMPLATE)}
        sup = steps['SUPPLIER_TABLE_ID']
        self.assertEqual(sup['fields'][0]['field_name'], '供应商名称')
        self.assertEqual(sup['fields'][1], {'field_name': '类别', 'type': 3, 'property': {'options': [{'name': 'PCB'}]}})
        sub = steps['SUBITEM_TABLE_ID']
        self.assertEqual(sub['links'], [('供应商', 18, 'SUPPLIER_TABLE_ID', False)])
        self.assertIn({'field_name': '引用', 'type': 1}, sub['fields'])
        self.assertEqual({n for n, _ in sub['manual']}, {'引用', '老关联'})

    def test_apply_creates_tables_then_links_and_reuses_existing(self):
        fs = FakeFeishu()
        ids, todo = it.apply(it.plan(TEMPLATE), {'ERP_APP_TOKEN': 'appE', 'TEST_BASE_TOKEN': 'appT'}, fs, log=lambda *_: None)
        self.assertEqual(ids, {'SUPPLIER_TABLE_ID': 'tblNEW01', 'SUBITEM_TABLE_ID': 'tblNEW02'})
        link = [c for c in fs.calls if c[1].endswith('/fields')]
        self.assertEqual(link, [('POST', '/bitable/v1/apps/appE/tables/tblNEW02/fields',
                                 {'field_name': '供应商', 'type': 18, 'property': {'table_id': 'tblNEW01', 'multiple': False}})])
        self.assertEqual({f for _, f, _ in todo}, {'引用', '老关联'})
        # 第二次:表已存在、关联字段已存在 → 不再建
        fs2 = FakeFeishu({'appE': {'供应商建档': 'tblA', '子件建档': 'tblB'}})
        fs2.fields_of['tblB'] = {'供应商'}
        ids2, _ = it.apply(it.plan(TEMPLATE), {'ERP_APP_TOKEN': 'appE', 'TEST_BASE_TOKEN': 'appT'}, fs2, log=lambda *_: None)
        self.assertEqual(ids2, {'SUPPLIER_TABLE_ID': 'tblA', 'SUBITEM_TABLE_ID': 'tblB'})
        self.assertEqual(fs2.calls, [])


class RealTemplate(unittest.TestCase):
    def test_template_is_clean_and_every_link_resolves(self):
        text = (HERE / 'erp_tables.json').read_text(encoding='utf-8')
        try:
            import scan          # 开源扫描工具只在原仓库里有,公开版不带
        except ImportError:
            scan = None
        if scan:
            rules = scan.compile_rules()
            self.assertEqual([n for n, line in enumerate(text.splitlines(), 1) if any(r.search(line) for r in rules.values())], [])
        tpl = json.loads(text)
        keys = {t['config_key'] for b in tpl['bases'].values() for t in b['tables']}
        for s in it.plan(tpl):
            for _, _, target, _ in s['links']:
                self.assertIn(target, keys)

    def test_template_tables_match_config_keys(self):
        cfg = json.loads((HERE.parents[1] / 'backend' / 'site_config.example.json').read_text(encoding='utf-8'))
        tpl = json.loads((HERE / 'erp_tables.json').read_text(encoding='utf-8'))
        for b, base in tpl['bases'].items():
            self.assertIn(b, cfg)
            for t in base['tables']:
                self.assertIn(t['config_key'], cfg)


if __name__ == '__main__':
    unittest.main()
