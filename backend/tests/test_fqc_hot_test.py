"""FQC 热机测试：NTC(Dcr_7-8) 1–50 kΩ 标热机，DCR 按 ≤70 mΩ 判；「是否使用热机数据」筛选。不连数据库。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import production_sync as ps  # noqa: E402

SPECS = {
    'Dcr_2-3(mOhm)': {'mode': 'max', 'standard': 24.5, 'tol_pct': None, 'lo': None, 'hi': 24.5},
    'Dcr_6-5(mOhm)': {'mode': 'max', 'standard': 16.5, 'tol_pct': None, 'lo': None, 'hi': 16.5},
    'Lx_2-3(uH)': {'mode': 'pm', 'standard': 65.75, 'tol_pct': 5, 'lo': 62.4625, 'hi': 69.0375},
    'Dcr_7-8(kOhm)': {'mode': 'range', 'standard': 100, 'tol_pct': None, 'lo': 1.5, 'hi': 135},
}


def items(ntc=100.0, d23=17.7, d65=13.4, lx=64.8):
    return {'Dcr_7-8(kOhm)': ntc, 'Dcr_2-3(mOhm)': d23, 'Dcr_6-5(mOhm)': d65, 'Lx_2-3(uH)': lx}


class IsHotTests(unittest.TestCase):
    def test_boundaries(self):
        self.assertFalse(ps._is_hot(items(ntc=0.5)))       # NTC 短路/接触不良，不算热机
        self.assertTrue(ps._is_hot(items(ntc=1.0)))
        self.assertTrue(ps._is_hot(items(ntc=12.5)))
        self.assertTrue(ps._is_hot(items(ntc=49.9)))
        self.assertFalse(ps._is_hot(items(ntc=50.0)))
        self.assertFalse(ps._is_hot(items(ntc=121.0)))
        self.assertTrue(ps._is_hot({'Dcr_7-8(kOhm)': '12.5'}))
        self.assertFalse(ps._is_hot({'Dcr_7-8': 12500}))   # 恒通没写单位，不在这里判
        self.assertFalse(ps._is_hot({}))
        self.assertFalse(ps._is_hot(None))

    def test_hot_specs_only_relax_dcr_mohm(self):
        h = ps._hot_specs(SPECS)
        self.assertEqual(h['Dcr_2-3(mOhm)']['hi'], 70.0)
        self.assertEqual(h['Dcr_6-5(mOhm)']['hi'], 70.0)
        self.assertIs(h['Lx_2-3(uH)'], SPECS['Lx_2-3(uH)'])
        self.assertIs(h['Dcr_7-8(kOhm)'], SPECS['Dcr_7-8(kOhm)'])
        self.assertEqual(SPECS['Dcr_2-3(mOhm)']['hi'], 24.5)    # 不改原规格


class HotOverallTests(unittest.TestCase):
    def test_hot_fail_only_by_dcr_within_70_becomes_pass(self):
        self.assertEqual(ps._hot_overall(items(ntc=5, d23=30.2), 'FAIL', SPECS), 'PASS')
        self.assertEqual(ps._hot_overall(items(ntc=5, d23=30.2, d65=69.9), 'FAIL', SPECS), 'PASS')

    def test_dcr_over_70_stays_fail(self):
        self.assertEqual(ps._hot_overall(items(ntc=5, d23=75), 'FAIL', SPECS), 'FAIL')

    def test_other_item_out_of_spec_stays_fail(self):
        self.assertEqual(ps._hot_overall(items(ntc=5, d23=30, lx=70.5), 'FAIL', SPECS), 'FAIL')

    def test_unknown_reason_or_missing_item_or_no_spec_stays_fail(self):
        self.assertEqual(ps._hot_overall(items(ntc=5), 'FAIL', SPECS), 'FAIL')      # ERP 规格下没超任何项
        partial = items(ntc=5, d23=30); partial.pop('Lx_2-3(uH)')
        self.assertEqual(ps._hot_overall(partial, 'FAIL', SPECS), 'FAIL')          # 缺项
        self.assertEqual(ps._hot_overall(items(ntc=5, d23=30), 'FAIL', None), 'FAIL')

    def test_cold_or_pass_untouched(self):
        self.assertEqual(ps._hot_overall(items(ntc=100, d23=30), 'FAIL', SPECS), 'FAIL')
        self.assertEqual(ps._hot_overall(items(ntc=5), 'PASS', SPECS), 'PASS')

    def test_include_hot_param(self):
        self.assertTrue(ps._include_hot({}))
        self.assertTrue(ps._include_hot({'hot': '1'}))
        for v in ('0', 'false', 'no', 'off'):
            self.assertFalse(ps._include_hot({'hot': v}))

    def test_hot_mode_param(self):
        self.assertEqual(ps._hot_mode({}), 'all')
        self.assertEqual(ps._hot_mode({'hot': '1'}), 'all')
        self.assertEqual(ps._hot_mode({'hot': '0'}), 'cold')
        self.assertEqual(ps._hot_mode({'hot': 'only'}), 'only')
        self.assertTrue(ps._include_hot({'hot': 'only'}))
        self.assertEqual([ps._hot_keep(m, h) for m in ('all', 'cold', 'only', True, False) for h in (True, False)],
                         [True, True, False, True, True, False, True, True, False, True])


# ── 假 supabase：够 _classify_product 用 ─────────────────────────────────────
class _Q:
    def __init__(self, rows):
        self.rows, self.f = rows, []

    def select(self, *a, **k):
        return self

    def eq(self, k, v):
        self.f.append(lambda r: r.get(k) == v); return self

    def is_(self, k, v):
        self.f.append(lambda r: r.get(k) is None); return self

    def gte(self, k, v):
        self.f.append(lambda r: str(r.get(k)) >= str(v)); return self

    def lte(self, k, v):
        self.f.append(lambda r: str(r.get(k)) <= str(v)); return self

    def order(self, *a, **k):
        return self

    def range(self, a, b):
        self.slice = (a, b); return self

    def execute(self):
        rows = sorted([dict(r) for r in self.rows if all(f(r) for f in self.f)], key=lambda r: r['timestamp'])
        a, b = getattr(self, 'slice', (0, len(rows)))
        return type('R', (), {'data': rows[a:b + 1]})()


class _SB:
    def __init__(self, rows):
        self.rows = rows
        self.client = self

    def table(self, name):
        return _Q(self.rows)


def rec(rid, num, ts, overall, it):
    return {'id': rid, 'record_number': num, 'serial_code': None, 'core_number': None, 'timestamp': ts,
            'overall': overall, 'company': '苏州智子', 'line': '22kw', 'station': 'FQC',
            'product_code': 'ZZ-H2500011', 'items': it}


ROWS = [
    rec(1, '26AK00001', '2026-10-27T01:00:00+00:00', 'PASS', items()),                      # 冷机 PASS
    rec(2, '26AK00001', '2026-10-27T03:00:00+00:00', 'FAIL', items(ntc=5, d23=30.2)),       # 热机，只超 DCR
    rec(3, '26AK00002', '2026-10-27T03:10:00+00:00', 'FAIL', items(ntc=6, d23=29.0)),       # 只测过热机
    rec(4, '26AK00003', '2026-10-27T01:20:00+00:00', 'PASS', items()),
    rec(5, '26AK00003', '2026-10-27T03:20:00+00:00', 'FAIL', items(ntc=6, d23=31, lx=70.5)),  # 热机，电感也超
]


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        p = patch.object(ps, '_load_spec_map', return_value=SPECS)
        p.start(); self.addCleanup(p.stop)

    def classify(self, include_hot):
        return ps._classify_product(_SB(ROWS), 'ZZ-H2500011', with_items=True, include_hot=include_hot)

    def test_include_hot_rejudges_and_marks(self):
        c = self.classify(True)
        self.assertEqual(c['hot_records'], 3)
        u1, u2, u3 = (c['units'][k] for k in ('26AK00001', '26AK00002', '26AK00003'))
        self.assertEqual(u1['category'], 'qualified')
        self.assertTrue(u1['last']['hot'])
        self.assertEqual(u1['last']['overall'], 'PASS')
        self.assertEqual(u1['last']['station_overall'], 'FAIL')
        self.assertEqual(u2['category'], 'qualified')                 # 只测过热机，按热机规则合格
        self.assertEqual(u3['category'], 'warning')                   # 热机时电感超了，不放行
        self.assertNotIn('station_overall', u3['last'])

    def test_exclude_hot_drops_hot_records(self):
        c = self.classify(False)
        self.assertEqual(c['hot_records'], 3)
        self.assertEqual(set(c['units']), {'26AK00001', '26AK00003'})
        self.assertTrue(all(not u['last']['hot'] for u in c['units'].values()))
        self.assertEqual(c['units']['26AK00003']['category'], 'qualified')
        self.assertEqual(c['total_records'], 2)

    def test_only_hot_keeps_hot_records(self):
        c = self.classify('only')
        self.assertEqual(c['hot_records'], 3)
        self.assertEqual(c['total_records'], 3)
        self.assertEqual(c['hot_mode'], 'only')
        self.assertTrue(all(r['hot'] for u in c['units'].values() for r in u['records']))
        cat = {k: u['category'] for k, u in c['units'].items()}
        self.assertEqual(cat, {'26AK00001': 'qualified', '26AK00002': 'qualified', '26AK00003': 'unqualified'})

    def test_items_dropped_when_not_requested(self):
        c = ps._classify_product(_SB(ROWS), 'ZZ-H2500011', include_hot=True)
        self.assertNotIn('items', c['units']['26AK00001']['last'])
        self.assertTrue(c['units']['26AK00001']['last']['hot'])

    def test_shape_units_flags_and_hot_evals(self):
        c = self.classify(True)
        q = {r['identifier']: r for r in ps._shape_units(c, 'qualified', 'ZZ-H2500011', specs=SPECS)}
        self.assertTrue(q['26AK00001']['hot'])
        self.assertEqual(q['26AK00001']['station_overall'], 'FAIL')
        self.assertEqual(q['26AK00001']['item_evals'], {})            # DCR 30 按热机规格不算超差
        w = ps._shape_units(c, 'warning', 'ZZ-H2500011', specs=SPECS)[0]
        self.assertTrue(w['last_test_hot'])
        self.assertFalse(w['last_pass_hot'])
        self.assertEqual(set(w['item_evals']), {'Lx_2-3(uH)'})       # 只报电感，不报 DCR

    def test_units_endpoint_hot_filter(self):
        app = Flask(__name__)
        with patch.object(ps, 'SupabaseManager', return_value=_SB(ROWS)):
            with app.test_request_context('/?product_code=ZZ-H2500011&since=2026-10-01'):
                d = ps.list_units().get_json()
            with app.test_request_context('/?product_code=ZZ-H2500011&since=2026-10-01&hot=0'):
                d0 = ps.list_units().get_json()
        by = {x['identifier']: x for x in d['items']}
        self.assertTrue(d['include_hot'])
        self.assertTrue(by['26AK00001']['final_hot'])
        self.assertEqual(by['26AK00001']['hot_tests'], 1)
        self.assertEqual(by['26AK00001']['final_station_overall'], 'FAIL')
        self.assertFalse(d0['include_hot'])
        self.assertEqual({x['identifier'] for x in d0['items']}, {'26AK00001', '26AK00003'})
        self.assertTrue(all(not x['final_hot'] and x['hot_tests'] == 0 for x in d0['items']))

    def test_units_endpoint_only_hot(self):
        app = Flask(__name__)
        with patch.object(ps, 'SupabaseManager', return_value=_SB(ROWS)):
            with app.test_request_context('/?product_code=ZZ-H2500011&since=2026-10-01&hot=only'):
                d = ps.list_units().get_json()
        self.assertEqual(d['hot_mode'], 'only')
        self.assertTrue(d['include_hot'])
        self.assertEqual({x['identifier'] for x in d['items']}, {'26AK00001', '26AK00002', '26AK00003'})
        self.assertTrue(all(x['final_hot'] for x in d['items']))
        self.assertEqual(d['counts'], {'qualified': 2, 'warning': 0, 'unqualified': 1})


if __name__ == '__main__':
    unittest.main()
