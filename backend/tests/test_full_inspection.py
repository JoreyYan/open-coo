"""Full-inspection evidence is joined by serial, remains complete and survives retries."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from full_inspection import InspectionError, matrix, merge_cells, quantity, realign, snapshot
from full_inspection_report import build_report, build_template, serial_appendix
from openpyxl import Workbook, load_workbook


def inspection():
    return {'id': '10000000-0000-4000-8000-000000000001', 'iqc_no': 'FQC-TEST-001', 'material': '22kW',
            'qty': 2, 'status': '全检中', 'serial_numbers': [], 'standard_version': '1.3',
            'checks': [
                {'item': '电感', 'category': '电气', 'judge': '计量', 'pin': 'PIN2—PIN3', 'lower': 60, 'upper': 70},
                {'item': '局部放电 PD', 'category': '电气', 'judge': '计数'},
                {'item': '耐压', 'category': '电气', 'judge': '计数'},
                {'item': '外观', 'category': '外观', 'tol_type': '目视'}]}


class EvidenceTests(unittest.TestCase):
    def test_opposite_import_order_stays_on_the_correct_unit_and_unmeasured_items_stay_pending(self):
        row = inspection()
        row.update(merge_cells(row, [{'serial': 'SN-B', 'item_index': 0, 'value': '65'},
                                     {'serial': 'SN-A', 'item_index': 0, 'value': '66'}], 'operator'))
        row.update(merge_cells(row, [{'serial': 'SN-A', 'item_index': 1, 'value': 'FAIL'},
                                     {'serial': 'SN-B', 'item_index': 1, 'value': 'PASS'}], 'operator'))
        self.assertEqual(row['checks'][1]['samples'], ['PASS', 'FAIL'])
        self.assertEqual(matrix(row)['pending'], 2)
        self.assertEqual(matrix(row)['accepted'], 0)
        for index in (2, 3):
            row.update(merge_cells(row, [{'serial': s, 'item_index': index, 'value': 'PASS'} for s in row['serial_numbers']], 'operator'))
        self.assertEqual([r['state'] for r in matrix(row)['rows']], ['PASS', 'FAIL'])

    def test_reimport_is_idempotent_and_retest_changes_one_cell_without_changing_count(self):
        row = inspection()
        cells = [{'serial': 'SN-A', 'item_index': 0, 'value': '66', 'evidence': {'record_id': 'old'}}]
        row.update(merge_cells(row, cells, 'one', 'electrical')); before = deepcopy(row)
        row.update(merge_cells(row, cells, 'two', 'electrical'))
        self.assertEqual(row, before)
        cells[0].update(value='75', evidence={'record_id': 'new', 'instrument_result': 'FAIL'})
        row.update(merge_cells(row, cells, 'two', 'electrical'))
        self.assertEqual(row['serial_numbers'], ['SN-A'])
        self.assertEqual(row['checks'][0]['samples'], ['75'])
        with self.assertRaisesRegex(InspectionError, '手工覆盖'):
            merge_cells(row, [{'serial': 'SN-A', 'item_index': 0, 'value': '66'}], 'one')

    def test_invalid_numbers_duplicate_cells_and_excess_units_never_change_the_original(self):
        row = inspection(); before = deepcopy(row)
        for cells in [
            [{'serial': 'SN-A', 'item_index': 0, 'value': 'NaN'}],
            [{'serial': 'SN-A', 'item_index': 0, 'value': '65'}] * 2,
            [{'serial': s, 'item_index': 0, 'value': '65'} for s in ['A', 'B', 'C']],
            [{'serial': '', 'item_index': 0, 'value': '65'}],
            [{'serial': 'A', 'item_index': 100, 'value': '65'}]]:
            with self.subTest(cells=cells), self.assertRaises(InspectionError):
                merge_cells(row, cells, 'operator')
            self.assertEqual(row, before)

    def test_unclaimed_and_completed_work_cannot_be_edited(self):
        for state in ['全检待领取', '已完成', '已入库']:
            with self.subTest(state=state), self.assertRaises(InspectionError):
                merge_cells({**inspection(), 'status': state}, [{'serial': 'A', 'item_index': 0, 'value': '65'}], 'operator')

    def test_released_standard_is_shared_and_changed_conditions_require_reinspection(self):
        row = inspection()
        original = deepcopy(row)
        full = snapshot({'checks': row['checks'], 'sampling': {'II|计量': {'n': 1}}, 'standard_version': '1.3'}, 2)
        self.assertEqual(full['sampling']['II|计量']['n'], 2)
        self.assertTrue(full['sampling']['II|计量']['full'])
        row.update(merge_cells(row, [{'serial': 'A', 'item_index': 0, 'value': '65'}], 'operator'))
        latest = deepcopy(full); latest['checks'][0]['upper'] = 64
        aligned = realign(row, latest)
        self.assertEqual(aligned['checks'][0]['samples'], ['65'])
        self.assertTrue(aligned['checks'][0]['sample_sources'][0]['standard_review_required'])
        self.assertEqual(original['checks'][0]['upper'], 70)

    def test_positive_integral_quantity_only(self):
        for value in [0, -1, 1.5, True, 'NaN', 'inf', None, 10001]:
            with self.subTest(value=value), self.assertRaises(InspectionError): quantity(value)
        self.assertEqual(quantity('342'), 342)


class ReportTests(unittest.TestCase):
    def test_report_serial_and_values_follow_the_same_rows_and_missing_is_explicit(self):
        row = inspection(); row.update(merge_cells(row, [{'serial': 'B', 'item_index': 0, 'value': '65'}, {'serial': 'A', 'item_index': 0, 'value': '66'}], 'operator'))
        report = load_workbook(build_report(row))
        self.assertEqual(report.active['B13'].value, 'B')
        self.assertEqual(report.active['C13'].value, '65')
        self.assertEqual(report.active['B14'].value, 'A')
        self.assertEqual(report.active.cell(13, 7).value, '未完成')
        self.assertIn('草稿', report.active['B1'].value)
        report.close()
        template = load_workbook(build_template(row))
        self.assertEqual(template.active['A1'].value, '产品序列号')
        self.assertEqual(template.active['A2'].value, 'B')
        self.assertTrue(template.active['B1'].value.startswith('1.电感'))
        template.close()

    def test_iqc_form_remains_and_appendix_never_guesses_anonymous_samples(self):
        book = Workbook(); book.active['A1'] = '原公司表单'; stream = BytesIO(); book.save(stream); stream.seek(0)
        row = inspection(); row['checks'][0].update(samples=['65', '66'], sample_serials=['SN-A', ''])
        exported = load_workbook(serial_appendix(stream, row))
        self.assertEqual(exported.worksheets[0]['A1'].value, '原公司表单')
        self.assertEqual(exported['序列号对应']['D2'].value, 'SN-A')
        self.assertEqual(exported['序列号对应']['D3'].value, '未关联序列号')
        exported.close()


if __name__ == '__main__':
    unittest.main()
