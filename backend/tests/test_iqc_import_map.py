"""IQC「从产线数据导入」：检验项 ↔ 工位测试项的对应和单位换算。不连数据库。"""
import sys
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import iqc_api  # noqa: E402
from iqc_api import _imp_key, _imp_scale  # noqa: E402


class ImpKeyTests(unittest.TestCase):
    def test_tr_maps_to_turn_6_5(self):
        self.assertEqual(_imp_key('TR(mv) p-~s-'), ('TURN', '6-5'))
        self.assertEqual(_imp_key('Turn_6-5'), ('TURN', '6-5'))

    def test_ntc_dcr_7_8_matches_station_key(self):
        self.assertEqual(_imp_key('DCR(KΩ) 7-8'), ('DCR', '7-8'))
        self.assertEqual(_imp_key('Dcr_7-8(kOhm)'), ('DCR', '7-8'))
        self.assertNotEqual(_imp_key('DCR(KΩ) 1-3'), _imp_key('Dcr_7-8(kOhm)'))   # 老标准写 1-3 对不上

    def test_existing_mappings_unchanged(self):
        self.assertEqual(_imp_key('Q值 6-5'), ('Q', '6-5'))
        self.assertEqual(_imp_key('电容 P+ - S+'), ('CX', '2-6'))
        self.assertEqual(_imp_key('Cx_2-6(nF)'), ('CX', '2-6'))
        self.assertEqual(_imp_key('DCR(mΩ) 2-3'), _imp_key('Dcr_2-3(mOhm)'))


class ImpScaleTests(unittest.TestCase):
    def test_turn_ratio_to_millivolt(self):
        self.assertEqual(_imp_scale({'item': 'TR(mv) p-~s-', 'unit': 'mV'}, 'Turn_6-5'), 1000.0)

    def test_explicit_units_convert(self):
        self.assertEqual(_imp_scale({'item': 'DCR(KΩ) 7-8', 'unit': 'KΩ'}, 'Dcr_7-8(kOhm)'), 1.0)
        self.assertEqual(_imp_scale({'item': 'DCR(mΩ) 2-3', 'unit': 'mΩ'}, 'Dcr_2-3(mOhm)'), 1.0)
        self.assertAlmostEqual(_imp_scale({'item': 'DCR(KΩ) 7-8', 'unit': 'KΩ'}, 'Dcr_7-8(Ohm)'), 1e-3)
        self.assertAlmostEqual(_imp_scale({'item': 'DCR(mΩ) 2-3', 'unit': 'mΩ'}, 'Dcr_2-3(kOhm)'), 1e6)

    def test_unknown_or_missing_unit_keeps_raw_value(self):
        self.assertEqual(_imp_scale({'item': 'DCR(KΩ) 7-8', 'unit': 'KΩ'}, 'Dcr_7-8'), 1.0)   # 恒通没写单位，不猜
        self.assertEqual(_imp_scale({'item': 'L(uH) 2-3', 'unit': 'uH'}, 'Lx_2-3(uH)'), 1.0)
        self.assertEqual(_imp_scale({'item': 'Q值 2-3', 'unit': '-'}, 'Q_2-3'), 1.0)


class RatioNominalTests(unittest.TestCase):
    def test_ratio_nominal_parses_as_secondary_over_primary(self):
        lo, up = iqc_api._tol_bounds('1:0.73', '±%', '15')
        self.assertAlmostEqual(lo, 0.6205)
        self.assertAlmostEqual(up, 0.8395)
        self.assertAlmostEqual(iqc_api._nominal_num('15:8'), 8 / 15)
        self.assertAlmostEqual(iqc_api._nominal_num('1：0.73'), 0.73)        # 全角冒号

    def test_plain_and_bad_nominals_unchanged(self):
        self.assertEqual(iqc_api._tol_bounds('200', 'MIN', ''), (200.0, None))
        self.assertEqual(iqc_api._tol_bounds('abc', '±%', '5'), (None, None))
        self.assertEqual(iqc_api._tol_bounds('0:1', '±%', '5'), (None, None))


# 2026-10 新版模板（切换式谐振电源半成品 / ZB-000069）的写法：中文项名 + 测试端
NEW_TEMPLATE = [
    ('电感（L(1)=L(k)+L(m)）', ' PIN2—PIN3', 'uH', ('L', '2-3')),
    ('副边电感（L(2)=L(m)/n(2)）', 'PIN6—PIN5', 'uH', ('L', '6-5')),
    ('原边漏感（L(k1)）\n', 'PIN2—PIN3（PIN6, 5短接）', 'uH', ('LK', '2-3')),
    ('副边漏感L(k2)=L(k1)//L(m)/n(2)）', 'PIN6—PIN5（PIN2,3短接）', 'uH', ('LK', '6-5')),
    ('DCR(2-3)', 'PIN2—PIN3', 'mΩ', ('DCR', '2-3')),
    ('品质因数（Q）', 'PIN2—PIN3', '', ('Q', '2-3')),
    ('品质因数（Q）', 'PIN6—PIN5', '', ('Q', '6-5')),
    ('原副边寄生电容（Cps）', '(2或3)TO (6或5)', 'nF', ('CX', '2-6')),
    ('热敏电阻测试(R(ntc))', 'PIN7—PIN8（75kΩ~130kΩ）', 'kΩ', ('DCR', '7-8')),
    ('原副边匝比', 'PIN2,3—PIN6,5', '', ('TURN', '6-5')),
    ('原边谐振电容(Cr1)', 'PIN1-PIN2', 'nF', ('CX', '1-2')),
    ('副边谐振电容(Cr2)', 'PIN4-PIN5', 'nF', ('CX', '4-5')),
]


class NewTemplateKeyTests(unittest.TestCase):
    def test_chinese_names_with_test_pins(self):
        for item, pin, unit, want in NEW_TEMPLATE:
            with self.subTest(item=item):
                self.assertEqual(iqc_api._imp_check_key({'item': item, 'unit': unit, 'pin': pin}), want)

    def test_pins_also_read_from_condition_when_no_pin_field(self):
        c = {'item': '品质因数（Q）', 'condition': 'PIN6—PIN5 200KHZ 1V'}
        self.assertEqual(iqc_api._imp_check_key(c), ('Q', '6-5'))

    def test_unmeasured_items_do_not_match(self):
        for item, pin in [('耐压测试（Hi-Pot，安装电容板前100%检测）', 'PIN2,3—PIN6,5\n（PIN2,3短接，PIN6,5短接）'),
                          ('绝缘电阻\n（IR，安装电容板前100%检测）', 'PIN2,3—PIN6,5（PIN2,3短接，PIN6,5短接）'),
                          ('局部放电(1*)（PD）', 'PIN2或3—PIN6或5'),
                          ('热敏电阻测试(R(ntc))', 'PINnt1-PINnt3（75kΩ~130kΩ）')]:      # 没写数字引脚，不猜
            with self.subTest(item=item):
                self.assertIsNone(iqc_api._imp_check_key({'item': item, 'pin': pin}))

    def test_ratio_item_imports_unscaled(self):
        self.assertEqual(_imp_scale({'item': '原副边匝比', 'unit': '', 'pin': 'PIN2,3—PIN6,5'}, 'Turn_6-5'), 1.0)
        self.assertEqual(_imp_scale({'item': '热敏电阻测试(R(ntc))', 'unit': 'kΩ', 'pin': 'PIN7—PIN8'},
                                    'Dcr_7-8(kOhm)'), 1.0)


class _Q:
    """够 iqc_import_tests 用的假 supabase 查询"""
    def __init__(self, db, table):
        self.db, self.table, self.upd, self.filters = db, table, None, []

    def select(self, *_):
        return self

    def eq(self, k, v):
        if k in ('checks', 'sampling', 'photos', 'files') and isinstance(v, str):
            v = json.loads(v)
        if k == 'spec_refs' and isinstance(v, str):
            v = json.loads('[' + v[1:-1] + ']')
        self.filters.append(lambda r: r.get(k) == v)
        return self

    def is_(self, k, v):
        assert v == 'null'
        self.filters.append(lambda r: r.get(k) is None)
        return self

    def in_(self, k, vs):
        self.filters.append(lambda r: r.get(k) in vs)
        return self

    def update(self, d):
        self.upd = copy.deepcopy(d)
        return self

    def execute(self):
        rows = [r for r in self.db[self.table] if all(f(r) for f in self.filters)]
        if self.upd is not None:
            for r in rows:
                r.update(copy.deepcopy(self.upd))
        return type('R', (), {'data': copy.deepcopy(rows)})()


class _SB:
    def __init__(self, db):
        self.db = db

    def table(self, t):
        return _Q(self.db, t)

    def rpc(self, name, params):
        assert name == 'iqc_update_if_unchanged'
        assert {'status', 'checks'} <= set(params['p_expected'])
        query = _Q(self.db, 'iqc_inspection').update(params['p_changes']).eq('id', params['p_id'])
        for key, value in params['p_expected'].items():
            query.eq(key, value)
        return query


class ImportEndToEndTests(unittest.TestCase):
    def test_append_retest_replaces_same_serial_and_keeps_anonymous_samples(self):
        checks = [{'category': '电气', 'item': '电感', 'pin': 'PIN2—PIN3', 'unit': 'uH',
                   'lower': 60, 'upper': 70, 'samples': ['64', '66'], 'sample_serials': ['', 'A']}]
        db = {'iqc_inspection': [{'id': 'i1', 'status': '待检', 'checks': checks}],
              'test_records': [{'id': 'r1', 'record_number': 'A', 'timestamp': '2026-11-17T01:00',
                                'items': {'L_2-3(uH)': 65}},
                               {'id': 'r2', 'record_number': 'B', 'timestamp': '2026-11-17T02:00',
                                'items': {'L_2-3(uH)': 67}}]}
        app = Flask(__name__)
        with patch.object(iqc_api, '_sb', return_value=_SB(db)), \
                app.test_request_context(json={'record_ids': ['r1', 'r2'], 'mode': 'append'}):
            result = iqc_api.iqc_import_tests('i1').get_json()
        self.assertTrue(result['success'], result)
        saved = db['iqc_inspection'][0]['checks'][0]
        self.assertEqual(saved['sample_serials'], ['', 'A', 'B'])
        self.assertEqual(saved['samples'], ['64', '65.0', '67.0'])

    def test_import_fills_ntc_and_tr_with_conversion(self):
        checks = [
            {'category': '電氣', 'item': 'Q值 6-5', 'unit': '-', 'lower': 200.0, 'upper': None, 'samples': []},
            {'category': '電氣', 'item': 'DCR(KΩ) 7-8', 'unit': 'KΩ', 'lower': 75.0, 'upper': 130.0, 'samples': []},
            {'category': '電氣', 'item': 'TR(mv) p-~s-', 'unit': 'mV', 'lower': 620.5, 'upper': 839.5, 'samples': []},
            {'category': '外觀', 'item': '外观', 'tol_type': '目视', 'judge': '计数', 'samples': []},
        ]
        db = {
            'iqc_inspection': [{'id': 'i1', 'status': '待检', 'checks': checks}],
            'test_records': [
                {'id': 'r2', 'timestamp': '2026-10-27T02:00', 'items': {'Q_6-5': 321.2, 'Dcr_7-8(kOhm)': 121.0409, 'Turn_6-5': 0.7208509}},
                {'id': 'r1', 'timestamp': '2026-10-27T01:00', 'items': {'Q_6-5': 327.9, 'Dcr_7-8(kOhm)': 99.9, 'Turn_6-5': 0.7217583}},
            ],
        }
        app = Flask(__name__)
        with patch.object(iqc_api, '_sb', return_value=_SB(db)), \
                app.test_request_context(json={'record_ids': ['r1', 'r2'], 'mode': 'replace'}):
            resp = iqc_api.iqc_import_tests('i1')
        d = resp.get_json()
        self.assertTrue(d['success'], d)
        by = {c['item']: c for c in db['iqc_inspection'][0]['checks']}
        self.assertEqual(by['Q值 6-5']['samples'], ['327.9', '321.2'])                 # 按时间先后
        self.assertTrue(by['Q值 6-5']['pass'])                                         # ≥200
        self.assertEqual(by['DCR(KΩ) 7-8']['samples'], ['99.9', '121.0409'])
        self.assertEqual(by['DCR(KΩ) 7-8']['src_key'], 'Dcr_7-8(kOhm)')
        self.assertEqual(by['TR(mv) p-~s-']['samples'], ['721.7583', '720.8509'])     # 匝比 × 1000
        self.assertTrue(by['TR(mv) p-~s-']['pass'])
        self.assertEqual(by['外观']['samples'], [])                                    # 计数项不碰
        self.assertEqual(d['summary']['unmatched'], [])

    def test_import_into_new_template_checks(self):
        checks = [
            {'category': '电气', 'item': '品质因数（Q）', 'unit': '', 'pin': 'PIN2—PIN3', 'lower': 200.0, 'upper': None, 'samples': []},
            {'category': '电气', 'item': '品质因数（Q）', 'unit': '', 'pin': 'PIN6—PIN5', 'lower': 200.0, 'upper': None, 'samples': []},
            {'category': '电气', 'item': '热敏电阻测试(R(ntc))', 'unit': 'kΩ', 'pin': 'PIN7—PIN8（75kΩ~130kΩ）',
             'lower': 75.03, 'upper': 129.97, 'samples': []},
            {'category': '电气', 'item': '原副边匝比', 'unit': '', 'pin': 'PIN2,3—PIN6,5', 'nominal': '1:0.73',
             'lower': 0.6205, 'upper': 0.8395, 'samples': []},
            {'category': '电气', 'item': '局部放电(1*)（PD）', 'unit': 'pC', 'pin': 'PIN2或3—PIN6或5', 'lower': None,
             'upper': 10.0, 'samples': []},
        ]
        db = {'iqc_inspection': [{'id': 'i1', 'status': '待检', 'checks': checks}],
              'test_records': [{'id': 'r1', 'timestamp': '2026-10-27T01:00',
                                'items': {'Q_2-3': 398.18, 'Q_6-5': 321.22, 'Dcr_7-8(kOhm)': 121.04, 'Turn_6-5': 0.72085}}]}
        app = Flask(__name__)
        with patch.object(iqc_api, '_sb', return_value=_SB(db)), \
                app.test_request_context(json={'record_ids': ['r1']}):
            d = iqc_api.iqc_import_tests('i1').get_json()
        got = [(c['samples'], c.get('pass')) for c in db['iqc_inspection'][0]['checks']]
        self.assertEqual(got, [(['398.18'], True), (['321.22'], True), (['121.04'], True), (['0.72085'], True), ([], None)])
        self.assertEqual(d['summary']['unmatched'], ['局部放电(1*)（PD）'])


if __name__ == '__main__':
    unittest.main()
