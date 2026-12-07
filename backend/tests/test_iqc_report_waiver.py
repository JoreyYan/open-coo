import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from iqc_report_waiver import eligible, validate_release


class ReportWaiverTests(unittest.TestCase):
    def inspection(self, **overrides):
        return {**dict(supplier_name='示例磁材有限公司', material_code='ZB-000128',
                       status='待检', qty=120, checks=[]), **overrides}

    def test_release_records_reason_without_fabricated_tests(self):
        row = self.inspection()
        note = validate_release(row, 120, 0, '确认免报告允收')
        self.assertIn('未填写完整IQC报告', note)
        self.assertEqual(row['checks'], [])

    def test_other_materials_and_suppliers_are_rejected(self):
        row = self.inspection()
        for patch in ({'supplier_name': '其他供应商'}, {'material_code': 'ZB-000192'}, {'material_code': ''}):
            other = {**row, **patch}
            self.assertFalse(eligible(other))
            with self.assertRaises(ValueError): validate_release(other, 120, 0, '原因')

    def test_only_unjudged_pending_batches_are_allowed(self):
        for patch in ({'status': '已完成'}, {'status': '已入库'}, {'status': '已作废'},
                      {'result': '不合格'}, {'issue_no': 'QI-EXISTING'}):
            with self.assertRaises(ValueError): validate_release({**self.inspection(), **patch}, 120, 0, '原因')

    def test_quantities_and_reason_are_required(self):
        for accepted, rejected, reason in ((119, 0, '原因'), (120, 1, '原因'), (float('nan'), 0, '原因'),
                                           (float('inf'), 0, '原因'), (120, 0, ' '), (120, 0, '字' * 201)):
            with self.assertRaises(ValueError): validate_release(self.inspection(), accepted, rejected, reason)

    def test_existing_failure_cannot_be_waived(self):
        row = self.inspection(checks=[{'item': '外观', 'pass': False}])
        with self.assertRaises(ValueError): validate_release(row, 120, 0, '原因')


if __name__ == '__main__':
    unittest.main()
