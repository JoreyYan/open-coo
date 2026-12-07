"""Incomplete historical IQC evidence must not become a passing inspection."""
import io
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import iqc_api
from iqc_evidence import inspection_item_state, inspection_missing_items


class Query:
    def __init__(self, row):
        self.row = row

    def table(self, *args):
        return self

    def select(self, *args):
        return self

    def eq(self, *args):
        return self

    def execute(self):
        return type('Result', (), {'data': [copy.deepcopy(self.row)]})()


class EvidenceTests(unittest.TestCase):
    def test_counting_samples_accept_pass_fail_and_derive_the_verdict(self):
        item = {'category': '电气', 'item': 'PD', 'judge': '计数', 'vl': 'II',
                'samples': ['PASS', 'PASS'], 'pass': None}
        plan = {'II|计数': {'n': 2}}
        self.assertEqual(inspection_item_state(item, plan), 'PASS')
        self.assertEqual(inspection_item_state({**item, 'samples': ['PASS', 'FAIL'], 'pass': True}, plan), 'FAIL')
        self.assertEqual(inspection_item_state({**item, 'samples': ['OK', 'NG']}, plan), 'FAIL')
        self.assertEqual(inspection_item_state({**item, 'samples': ['PASS', '']}, plan), '待补实测')

    def setUp(self):
        self.plan = {'II|计量': {'n': 2}, 'II|计数': {'n': 2}}
        self.item = {'category': '尺寸', 'item': '长度', 'judge': '计量', 'vl': 'II',
                     'lower': 10, 'upper': 12, 'samples': [], 'pass': True}

    def test_missing_or_null_verdict_is_pending(self):
        self.assertEqual(inspection_item_state({'item': '外观'}), '待判定')
        self.assertEqual(inspection_item_state({'item': '外观', 'pass': None}), '待判定')

    def test_incomplete_samples_never_pass(self):
        for samples in ([], ['11'], ['11', ''], ['11', 'nan'], ['11', '11junk']):
            with self.subTest(samples=samples):
                self.assertEqual(inspection_item_state({**self.item, 'samples': samples}, self.plan), '待补实测')

    def test_complete_explicit_verdict_and_missing_spec(self):
        item = {**self.item, 'samples': ['11', '11.5']}
        self.assertEqual(inspection_item_state(item, self.plan), 'PASS')
        self.assertEqual(inspection_item_state({**item, 'pass': False}, self.plan), 'FAIL')
        self.assertEqual(inspection_item_state({**item, 'lower': None, 'upper': None}, self.plan), '待补规格')
        self.assertEqual(inspection_item_state({**item, 'evidence_status': 'not_applicable'}, self.plan), '不适用')

    def test_blank_attributes_are_not_zero_defects(self):
        item = {**self.item, 'judge': '计数', 'samples': ['OK', '']}
        self.assertEqual(inspection_item_state(item, self.plan), '待补实测')

    def test_supplier_report_is_not_our_iqc_verdict(self):
        self.assertEqual(inspection_item_state({**self.item, 'evidence_status': 'supplier_report'}, self.plan), '供应商记录')

    def test_historical_confirmation_does_not_invent_numeric_measurements(self):
        item = {**self.item, 'evidence_status': 'historical_confirmation'}
        self.assertEqual(inspection_item_state(item, self.plan), '待补实测')
        self.assertEqual(inspection_item_state({**item, 'judge': '计数'}, self.plan), 'PASS')

    def test_export_has_required_blank_rows_and_pending_labels(self):
        row = {'id': 'test', 'checks': [self.item, {'item': '外观'}], 'sampling': self.plan,
               'result': '完全合格', 'qty': 328, 'iqc_no': 'TEST-IQC'}
        app = Flask(__name__)
        with patch.object(iqc_api, '_sb', return_value=Query(row)), app.test_request_context():
            response = iqc_api.iqc_export('test')
            response.direct_passthrough = False
            wb = load_workbook(io.BytesIO(response.get_data()))
        values = [c.value for ws in wb for rr in ws for c in rr]
        self.assertIn('待补实测', values)
        self.assertIn('待判定', values)
        self.assertNotIn('PASS', values)
        self.assertIn('完全合格', values)  # Preserve the historical disposition separately.
        self.assertTrue(any(isinstance(v, str) and '待补：' in v for v in values))
        self.assertEqual(wb['尺寸']['A16'].value, 2)  # Plan rows, not fabricated samples.

    def test_complete_rejects_missing_evidence_before_writing(self):
        row = {'status': '待检', 'sampling': self.plan}
        app = Flask(__name__)
        with patch.object(iqc_api, '_sb', return_value=Query(row)), app.test_request_context(json={
                'inspector': 'test@example.invalid', 'result': '完全合格', 'accepted_qty': 2,
                'checks': [self.item]}):
            response, status = iqc_api.iqc_complete('test')
        self.assertEqual(status, 400)
        self.assertIn('未完整', response.get_json()['error'])
        detail = response.get_json()['missing_items'][0]
        self.assertEqual((detail['index'], detail['item'], detail['required'], detail['valid'], detail['missing']),
                         (0, '长度', 2, 0, 2))

    def test_detail_returns_the_same_missing_item_details_at_both_levels(self):
        row = {'id': 'test', 'status': '待检', 'checks': [self.item], 'sampling': self.plan}
        app = Flask(__name__)
        with patch.object(iqc_api, '_sb', return_value=Query(row)), app.test_request_context():
            response = iqc_api.iqc_detail('test')
        data = response.get_json()
        self.assertEqual(data['missing_items'], data['inspection']['missing_items'])
        self.assertEqual(data['missing_items'][0]['required'], 2)
        self.assertEqual(row, {'id': 'test', 'status': '待检', 'checks': [self.item], 'sampling': self.plan})

    def test_missing_details_count_valid_blank_and_invalid_samples(self):
        item = {**self.item, 'samples': ['11', '', 'nan', False, None, '12junk']}
        detail = inspection_missing_items([item], self.plan)[0]
        self.assertEqual((detail['required'], detail['valid'], detail['missing']), (2, 1, 1))
        self.assertEqual((detail['blank'], detail['invalid']), (2, 3))
        self.assertTrue(any('空值' in reason for reason in detail['reasons']))
        self.assertTrue(any('非法值' in reason for reason in detail['reasons']))

    def test_zero_is_a_valid_numeric_sample_and_boolean_is_not(self):
        detail = inspection_missing_items([{**self.item, 'samples': [0, False]}], self.plan)[0]
        self.assertEqual((detail['valid'], detail['invalid'], detail['missing']), (1, 1, 1))

    def test_attribute_samples_require_explicit_counting_decisions(self):
        detail = inspection_missing_items([{**self.item, 'judge': '计数', 'samples': ['OK', 'bad']}], self.plan)[0]
        self.assertEqual((detail['required'], detail['valid'], detail['invalid']), (2, 1, 1))
        self.assertTrue(any('PASS或FAIL' in reason for reason in detail['reasons']))

    def test_missing_limits_are_reported_together_with_missing_samples(self):
        item = {**self.item, 'lower': None, 'upper': None, 'samples': []}
        detail = inspection_missing_items([item], self.plan)[0]
        self.assertEqual(detail['state'], '待补实测')
        self.assertTrue(detail['needs_limits'])
        self.assertEqual(detail['missing'], 2)
        self.assertTrue(any('规格上下限' in reason for reason in detail['reasons']))

    def test_complete_samples_without_limits_still_need_specifications(self):
        item = {**self.item, 'lower': None, 'upper': None, 'samples': ['11', '12']}
        detail = inspection_missing_items([item], self.plan)[0]
        self.assertEqual(detail['state'], '待补规格')
        self.assertEqual(detail['missing'], 0)
        self.assertTrue(detail['needs_limits'])

    def test_visual_checks_report_missing_verdict_without_requiring_samples(self):
        item = {'category': '外观', 'item': '清洁', 'tol_type': '目视', 'pass': None}
        detail = inspection_missing_items([item], self.plan)[0]
        self.assertEqual(detail['state'], '待判定')
        self.assertEqual((detail['required'], detail['valid'], detail['missing']), (0, 0, 0))
        self.assertTrue(detail['needs_verdict'])

    def test_supplier_report_remains_distinct_from_our_inspection(self):
        item = {**self.item, 'evidence_status': 'supplier_report'}
        detail = inspection_missing_items([item], self.plan)[0]
        self.assertEqual(detail['state'], '供应商记录')
        self.assertTrue(detail['needs_verdict'])
        self.assertTrue(any('尚未形成我方检验结论' in reason for reason in detail['reasons']))

    def test_missing_sampling_plan_has_no_invented_sample_requirement(self):
        detail = inspection_missing_items([self.item], {})[0]
        self.assertIsNone(detail['required'])
        self.assertIsNone(detail['missing'])
        self.assertTrue(any('缺少抽样数量' in reason for reason in detail['reasons']))

    def test_explicit_pending_spec_status_has_a_specific_reason(self):
        item = {**self.item, 'evidence_status': 'pending_spec'}
        detail = inspection_missing_items([item], self.plan)[0]
        self.assertEqual(detail['state'], '待补规格')
        self.assertTrue(any('规格仍标记为待补' in reason for reason in detail['reasons']))

    def test_fully_judged_and_not_applicable_items_are_omitted(self):
        items = [{**self.item, 'samples': ['11', '12']},
                 {**self.item, 'samples': ['11', '12'], 'pass': False},
                 {**self.item, 'evidence_status': 'not_applicable'},
                 {'item': '外观', 'tol_type': '目视', 'pass': True}]
        self.assertEqual(inspection_missing_items(items, self.plan), [])

    def test_indices_and_pins_identify_repeated_test_names_without_mutation(self):
        items = [{**self.item, 'item': '耐压', 'pin': 'PIN2—PIN6'},
                 {**self.item, 'item': '耐压', 'pin': 'PIN3—PIN5'}]
        before = copy.deepcopy(items)
        details = inspection_missing_items(items, self.plan)
        self.assertEqual([(d['index'], d['pin']) for d in details], [(0, 'PIN2—PIN6'), (1, 'PIN3—PIN5')])
        self.assertEqual(items, before)

    def test_seven_missing_items_explain_sampling_and_manual_judgment_separately(self):
        plan = {'II|计量': {'n': 9}, 'II|计数': {'n': 12}}
        quantitative = {**self.item, 'samples': [], 'pass': None}
        items = [{**quantitative, 'item': '耐压测试', 'pin': 'PIN2—PIN6'},
                 {**quantitative, 'item': '耐压测试', 'pin': 'PIN3—PIN5'},
                 {**quantitative, 'item': '绝缘电阻', 'judge': '计数'},
                 {**quantitative, 'item': '局部放电'},
                 {**quantitative, 'item': 'Ac截面积', 'lower': None, 'upper': None},
                 {'category': '外观', 'item': '标识', 'tol_type': '目视', 'pass': None},
                 {'category': '外观', 'item': '表面', 'tol_type': '目视', 'pass': None},
                 {**quantitative, 'item': '已测项目', 'samples': ['11'] * 9, 'pass': True}]
        details = inspection_missing_items(items, plan)
        self.assertEqual(len(details), 7)
        self.assertEqual([(d['valid'], d['required']) for d in details[:5]],
                         [(0, 9), (0, 9), (0, 12), (0, 9), (0, 9)])
        self.assertTrue(details[4]['needs_limits'])
        self.assertEqual([d['state'] for d in details[5:]], ['待判定', '待判定'])


if __name__ == '__main__':
    unittest.main()
