"""Draft recovery and conditional saves; all database operations are mocked."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import po_draft_api as api

ID = '00000000-0000-4000-8000-000000000001'


class DraftEditTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(api.podraft_bp)
        self.client = app.test_client()
        self.query = Mock()
        for name in ('select', 'eq', 'update', 'delete'):
            getattr(self.query, name).return_value = self.query
        sb = Mock()
        sb.table.return_value = self.query
        self.patcher = patch.object(api, '_sb', return_value=sb)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def results(self, *rows):
        self.query.execute.side_effect = [SimpleNamespace(data=r) for r in rows]

    def test_detail_returns_full_original_record(self):
        original = dict(id=ID, qty=4000, status='草稿', rd_code='ZB-000008',
                        project_id='project', tax_rate=0, remark='keep', supplier_rid='supplier')
        self.results([original])
        response = self.client.get('/api/erp/podraft/detail?id=' + ID)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['item'], original)

    def test_invalid_detail_id_does_not_query_database(self):
        self.assertEqual(self.client.get('/api/erp/podraft/detail?id=bad').status_code, 400)
        self.query.execute.assert_not_called()

    def test_missing_detail_is_404(self):
        self.results([])
        self.assertEqual(self.client.get('/api/erp/podraft/detail?id=' + ID).status_code, 404)

    def test_save_keeps_original_id_and_unedited_associations(self):
        for status in ('草稿', '已驳回'):
            with self.subTest(status=status):
                self.results([{'status': status}], [{'id': ID}])
                response = self.client.post('/api/erp/podraft/save', json={
                    'id': ID, 'expected_status': status, 'qty': '4500', 'remark': 'updated'})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json['id'], ID)
                row = self.query.update.call_args.args[0]
                self.assertEqual(row['qty'], 4500)
                for field in ('rd_code', 'zb_code', 'project_id', 'status'):
                    self.assertNotIn(field, row)
                self.query.eq.assert_any_call('status', status)

    def test_submitted_draft_cannot_be_overwritten_by_editor(self):
        self.results([{'status': '待审批'}])
        response = self.client.post('/api/erp/podraft/save', json={
            'id': ID, 'expected_status': '草稿', 'qty': 4500})
        self.assertEqual(response.status_code, 409)
        self.query.update.assert_not_called()

    def test_concurrent_status_change_returns_conflict(self):
        self.results([{'status': '草稿'}], [])
        response = self.client.post('/api/erp/podraft/save', json={
            'id': ID, 'expected_status': '草稿', 'qty': 4500})
        self.assertEqual(response.status_code, 409)

    def test_missing_draft_is_not_reported_saved(self):
        self.results([])
        self.assertEqual(self.client.post('/api/erp/podraft/save', json={'id': ID}).status_code, 404)

    def test_review_page_can_still_edit_pending_record(self):
        self.results([{'status': '待审批'}], [{'id': ID}])
        self.assertEqual(self.client.post('/api/erp/podraft/save', json={
            'id': ID, 'price': '3'}).status_code, 200)

    def test_delete_editable_drafts_with_state_condition(self):
        for status in ('草稿', '已驳回'):
            with self.subTest(status=status):
                self.results([{'status': status}], [{'id': ID}])
                response = self.client.post('/api/erp/podraft/delete', json={'id': ID})
                self.assertEqual(response.status_code, 200)
                self.query.eq.assert_any_call('status', status)

    def test_delete_blocks_non_draft_statuses(self):
        for status in ('待审批', '已批准', '已撤销'):
            with self.subTest(status=status):
                self.results([{'status': status}])
                response = self.client.post('/api/erp/podraft/delete', json={'id': ID})
                self.assertEqual(response.status_code, 400)
        self.query.delete.assert_not_called()

    def test_delete_conflict_does_not_report_success(self):
        self.results([{'status': '草稿'}], [])
        self.assertEqual(self.client.post('/api/erp/podraft/delete', json={'id': ID}).status_code, 409)

    def test_delete_missing_record(self):
        self.results([])
        self.assertEqual(self.client.post('/api/erp/podraft/delete', json={'id': ID}).status_code, 404)
        self.query.delete.assert_not_called()


if __name__ == '__main__':
    unittest.main()
