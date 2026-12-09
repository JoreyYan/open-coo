import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import material_codes as mc  # noqa: E402
import material_codes_api as mapi  # noqa: E402
import md_write_api  # noqa: E402

MISSING = Exception("{'code': 'PGRST205', 'message': \"Could not find the table 'public.md_material' in the schema cache\"}")
UNIQUE = {'md_material': ('code',), 'md_material_zb': ('material_code', 'zb_code')}


class FakeSB:
    """够这些测试用的内存版 supabase client:select/eq/in_/order/limit/range/insert/update/delete"""

    def __init__(self, data=None, missing=False):
        self.data = {k: [dict(r) for r in v] for k, v in (data or {}).items()}
        self.missing = missing
        self.ids = 0

    def table(self, name):
        return FakeQuery(self, name)


class FakeQuery:
    def __init__(self, sb, name):
        self.sb, self.name, self.op, self.payload = sb, name, 'select', None
        self.filters, self.lim, self.rng = [], None, None

    def select(self, *a, **k): return self
    def order(self, *a, **k): return self
    def limit(self, n): self.lim = n; return self
    def range(self, a, b): self.rng = (a, b); return self
    def eq(self, c, v): self.filters.append(lambda r: r.get(c) == v); return self
    def in_(self, c, vs): self.filters.append(lambda r: r.get(c) in vs); return self
    def insert(self, row): self.op, self.payload = 'insert', dict(row); return self
    def update(self, patch): self.op, self.payload = 'update', dict(patch); return self
    def delete(self): self.op = 'delete'; return self

    def execute(self):
        if self.sb.missing and self.name.startswith('md_material'):
            raise MISSING
        rows = self.sb.data.setdefault(self.name, [])
        hit = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == 'insert':
            keys = UNIQUE.get(self.name)
            if keys and any(all(r.get(k) == self.payload.get(k) for k in keys) for r in rows):
                raise Exception('duplicate key value violates unique constraint (23505)')
            self.sb.ids += 1
            row = {'id': self.sb.ids, **self.payload}
            rows.append(row)
            return Mock(data=[copy.deepcopy(row)])
        if self.op == 'update':
            for r in hit:
                r.update(self.payload)
            return Mock(data=copy.deepcopy(hit))
        if self.op == 'delete':
            self.sb.data[self.name] = [r for r in rows if r not in hit]
            return Mock(data=copy.deepcopy(hit))
        if self.rng:
            hit = hit[self.rng[0]:self.rng[1] + 1]
        if self.lim is not None:
            hit = hit[:self.lim]
        return Mock(data=copy.deepcopy(hit))


def base_data():
    return {
        'md_material': [
            {'code': '13070001', 'name': '环氧板', 'disabled': False},
            {'code': '13050001', 'name': '环氧板', 'disabled': False},
            {'code': '50040001', 'name': '67KW 变压器', 'disabled': False},
            {'code': '17090001', 'name': '停用的', 'disabled': True},
        ],
        'md_material_zb': [
            {'id': 1, 'material_code': '13070001', 'zb_code': 'ZB-000060', 'confidence': '较可能'},
            {'id': 2, 'material_code': '13050001', 'zb_code': 'ZB-000060', 'confidence': '较可能'},
            {'id': 3, 'material_code': '50040001', 'zb_code': 'ZB-000083', 'confidence': '确定'},
            {'id': 4, 'material_code': '50040001', 'zb_code': 'ZB-000251', 'confidence': '确定'},
            {'id': 5, 'material_code': '17090001', 'zb_code': 'ZB-000060', 'confidence': '较可能'},
        ],
        'md_subitem': [
            {'zb_code': 'ZB-000060', 'name': '环氧板', 'active': True},
            {'zb_code': 'ZB-000083', 'name': '67kw 变压器 恒通', 'active': True},
            {'zb_code': 'ZB-000251', 'name': '67kw 变压器 远拓', 'active': True},
            {'zb_code': 'ZB-000010', 'name': '北磁六分体开模磁芯', 'active': True},
        ],
        'rd_subitem': [{'code': 'ZBR-000003', 'name': '粘接磁芯加工'}],
    }


class LookupTests(unittest.TestCase):
    def setUp(self):
        mc.forget()
        mc._cache['data'] = None

    def test_norm_zb(self):
        self.assertEqual(mc.norm_zb('zb-10'), 'ZB-000010')
        self.assertEqual(mc.norm_zb(' zb_000123 '), 'ZB-000123')
        self.assertEqual(mc.norm_zb('ZBR-000003'), 'ZBR-000003')
        self.assertEqual(mc.norm_zb('zbr3'), 'ZBR-000003')
        self.assertEqual(mc.norm_zb('磁芯'), '磁芯')

    def test_codes_by_zb_is_many_to_many_and_puts_disabled_last(self):
        sb = FakeSB(base_data())
        with patch.object(mc, '_sb', return_value=sb):
            m = mc.codes_by_zb(force=True)
            self.assertEqual([c['code'] for c in m['ZB-000060']], ['13050001', '13070001', '17090001'])
            self.assertTrue(m['ZB-000060'][-1]['disabled'])
            self.assertEqual(m['ZB-000083'][0]['code'], '50040001')
            self.assertEqual(m['ZB-000251'][0]['code'], '50040001')
            self.assertEqual([c['code'] for c in mc.codes_for('zb-60')], ['13050001', '13070001'])

    def test_missing_table_means_no_codes_not_an_error(self):
        with patch.object(mc, '_sb', return_value=FakeSB(missing=True)):
            self.assertEqual(mc.codes_by_zb(force=True), {})
            with self.assertRaises(mc.MaterialError) as cm:
                mc.load_all()
            self.assertEqual(cm.exception.status, 503)

    def test_subitem_names_reads_both_zb_and_zbr(self):
        names = mc.subitem_names(['ZB-000060', 'ZBR-000003', 'ZB-999999'], FakeSB(base_data()))
        self.assertEqual(names, {'ZB-000060': '环氧板', 'ZBR-000003': '粘接磁芯加工'})


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.sb = FakeSB(base_data())

    def log(self):
        return self.sb.data.get('md_change_log', [])

    def test_create_validates_code_and_name_and_logs(self):
        with self.assertRaises(mc.MaterialError):
            mc.create({'code': '1401', 'name': 'x'}, 'a@example.com', self.sb)
        with self.assertRaises(mc.MaterialError):
            mc.create({'code': '14010009', 'name': '  '}, 'a@example.com', self.sb)
        with self.assertRaises(mc.MaterialError):
            mc.create({'code': '13070001', 'name': '重复'}, 'a@example.com', self.sb)
        row = mc.create({'code': '14010009', 'name': '胶带', 'unit': 'PCS', 'bogus': 'x'}, 'a@example.com', self.sb)
        self.assertEqual(row['source'], 'erp')
        self.assertNotIn('bogus', row)
        self.assertEqual(self.log()[-1]['action'], 'create')
        self.assertEqual(self.log()[-1]['table_name'], '新料号')

    def test_update_only_writes_changed_columns(self):
        _, changed = mc.update('13070001', {'name': '环氧板', 'maker': '恒尔朗'}, 'a@example.com', self.sb)
        self.assertEqual(changed, {'maker': [None, '恒尔朗']})
        _, changed = mc.update('13070001', {'maker': '恒尔朗'}, 'a@example.com', self.sb)
        self.assertEqual(changed, {})
        with self.assertRaises(mc.MaterialError):
            mc.update('13070001', {'name': ''}, 'a@example.com', self.sb)
        with self.assertRaises(mc.MaterialError) as cm:
            mc.update('99999999', {'name': 'x'}, 'a@example.com', self.sb)
        self.assertEqual(cm.exception.status, 404)

    def test_add_zb_checks_format_existence_and_duplicates(self):
        with self.assertRaises(mc.MaterialError):
            mc.add_zb('13070001', '环氧板', 'a@example.com', sb=self.sb)
        with self.assertRaises(mc.MaterialError) as cm:
            mc.add_zb('13070001', 'ZB-000999', 'a@example.com', sb=self.sb)
        self.assertIn('没有子件', str(cm.exception))
        with self.assertRaises(mc.MaterialError):
            mc.add_zb('13070001', 'zb-60', 'a@example.com', sb=self.sb)        # 已经对上了
        link = mc.add_zb('13070001', 'zb-10', 'a@example.com', note='人工', sb=self.sb)
        self.assertEqual((link['zb_code'], link['confidence'], link['confirmed_by']),
                         ('ZB-000010', '确定', 'a@example.com'))
        link = mc.add_zb('13050001', 'ZBR-000003', 'a@example.com', confidence='较可能', sb=self.sb)
        self.assertIsNone(link.get('confirmed_by'))

    def test_confirm_and_remove(self):
        link = mc.confirm_zb('13070001', 'ZB-000060', 'q@example.com', self.sb)
        self.assertEqual((link['confidence'], link['confirmed_by']), ('确定', 'q@example.com'))
        mc.remove_zb('13050001', 'ZB-000060', 'q@example.com', self.sb)
        left = [(r['material_code'], r['zb_code']) for r in self.sb.data['md_material_zb']]
        self.assertNotIn(('13050001', 'ZB-000060'), left)
        self.assertIn(('13070001', 'ZB-000060'), left)
        self.assertIn('去掉对照 ZB-000060', self.log()[-1]['note'])
        with self.assertRaises(mc.MaterialError):
            mc.remove_zb('13050001', 'ZB-000060', 'q@example.com', self.sb)

    def test_disable_toggles_and_is_idempotent(self):
        row = mc.set_disabled('13070001', True, 'a@example.com', sb=self.sb)
        self.assertTrue(row['disabled'])
        self.assertEqual(row['disabled_by'], 'a@example.com')
        n = len(self.log())
        mc.set_disabled('13070001', True, 'a@example.com', sb=self.sb)
        self.assertEqual(len(self.log()), n)
        self.assertFalse(mc.set_disabled('13070001', False, 'a@example.com', sb=self.sb)['disabled'])


class ApiTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(mapi.material_codes_bp)
        self.client = app.test_client()
        self.sb = FakeSB(base_data())
        mc._cache['data'] = None

    def test_needs_login(self):
        r = self.client.get('/api/erp/materials')
        self.assertEqual(r.status_code, 401)

    def test_list_includes_zb_names_and_edit_flag(self):
        with patch.object(md_write_api, 'actor', return_value='a@example.com'), \
                patch.object(md_write_api, 'can_edit', return_value=False), \
                patch.object(mc, '_sb', return_value=self.sb):
            d = self.client.get('/api/erp/materials').get_json()
        self.assertTrue(d['success'])
        self.assertFalse(d['can_edit'])
        m = {it['code']: it for it in d['items']}
        self.assertEqual([l['zb_name'] for l in m['50040001']['zbs']], ['67kw 变压器 恒通', '67kw 变压器 远拓'])

    def test_write_needs_master_data_role(self):
        with patch.object(md_write_api, 'actor', return_value='a@example.com'), \
                patch.object(md_write_api, 'can_edit', return_value=False), \
                patch.object(mc, '_sb', return_value=self.sb):
            r = self.client.post('/api/erp/materials/13070001/zb', json={'zb_code': 'ZB-000010'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(self.sb.data['md_material_zb']), 5)

    def test_write_routes(self):
        with patch.object(md_write_api, 'actor', return_value='a@example.com'), \
                patch.object(md_write_api, 'can_edit', return_value=True), \
                patch.object(mc, '_sb', return_value=self.sb):
            r = self.client.post('/api/erp/materials/13070001/zb', json={'zb_code': 'ZB-000010'})
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertEqual(r.get_json()['link']['zb_name'], '北磁六分体开模磁芯')
            r = self.client.post('/api/erp/materials/13070001/zb/ZB-000060/confirm')
            self.assertEqual(r.get_json()['link']['confidence'], '确定')
            r = self.client.post('/api/erp/materials/13070001/zb/ZB-000060/remove')
            self.assertTrue(r.get_json()['success'])
            r = self.client.post('/api/erp/materials/13070001/disable', json={})
            self.assertTrue(r.get_json()['item']['disabled'])
            r = self.client.post('/api/erp/materials/13070001/explode', json={})
            self.assertEqual(r.status_code, 404)
            r = self.client.post('/api/erp/materials/abc/disable', json={})
            self.assertEqual(r.status_code, 404)
            r = self.client.post('/api/erp/materials', json={'values': {'code': '14010009', 'name': '胶带'}})
            self.assertEqual(r.get_json()['item']['code'], '14010009')

    def test_missing_table_says_run_sql(self):
        with patch.object(md_write_api, 'actor', return_value='a@example.com'), \
                patch.object(mc, '_sb', return_value=FakeSB(missing=True)):
            r = self.client.get('/api/erp/materials')
        self.assertEqual(r.status_code, 503)
        self.assertTrue(r.get_json()['need_sql'])


class MaterialListTests(unittest.TestCase):
    def test_subitems_carry_new_codes(self):
        import bom_binding_api as bom
        subs = [{'fields': {'物料编号': 'ZB-000060', '产品名称': '环氧板'}},
                {'fields': {'物料编号': 'ZB-000003', '产品名称': '62.5kw磁芯'}}]
        app = Flask(__name__)
        app.register_blueprint(bom.bom_bp)
        codes = {'ZB-000060': [{'code': '13050001', 'name': '环氧板', 'confidence': '较可能', 'disabled': False}]}
        with patch.object(bom, '_token', return_value='t'), \
                patch.object(bom, '_list_records', side_effect=lambda tid, tok: subs if tid == bom._SUBITEM else []), \
                patch.object(bom, 'SupabaseManager', side_effect=RuntimeError('no db')), \
                patch.object(mc, 'codes_by_zb', return_value=codes):
            d = app.test_client().get('/api/erp/material/list').get_json()
        by = {it['code']: it for it in d['items']}
        self.assertEqual(by['ZB-000060']['material_codes'][0]['code'], '13050001')
        self.assertEqual(by['ZB-000003']['material_codes'], [])


@unittest.skipUnless((Path(__file__).resolve().parents[1] / 'scripts' / 'import_material_codes.py').exists(),
                     '一次性脚本目录 backend/scripts 不在公开版里')
class ImportPlanTests(unittest.TestCase):
    def test_seed_plan(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
        import import_material_codes as imp
        seed = json.load(open(imp.SEED, encoding='utf-8'))
        mats, links = imp.plan(seed)
        self.assertEqual(len(mats), 64)
        self.assertEqual(len({m['code'] for m in mats}), 64)
        self.assertTrue(all(mc.CODE_RE.fullmatch(m['code']) for m in mats))
        self.assertTrue(all(mc.ZB_RE.fullmatch(l['zb_code']) for l in links))
        levels = {it['code']: it['match']['level'] for it in seed['items']}
        linked = {l['material_code'] for l in links}
        self.assertEqual(linked, {c for c, lv in levels.items() if lv in ('确定', '较可能')})
        self.assertEqual(len(linked), 48)
        self.assertEqual(sorted(l['zb_code'] for l in links if l['material_code'] == '50040001'), ['ZB-000083', 'ZB-000251'])
        pending = next(m for m in mats if m['code'] == '12060001')
        self.assertIn('对照待确认', pending['note'])
        self.assertTrue(all('单价' not in json.dumps(m, ensure_ascii=False) for m in mats))


if __name__ == '__main__':
    unittest.main()
