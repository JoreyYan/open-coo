"""品质议题开单失败：报错要说清是哪一步、写进日志，并告诉调用方有没有可能已经开了单。不连数据库。"""
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import iqc_api  # noqa: E402

EVIDENCE = {'message_id': 'om_source', 'chat_id': 'oc_group', 'quote': '@soai 开一个品质议题 记录上述问题'}


class QualityIssueCreateFailureTests(unittest.TestCase):
    def setUp(self):
        harness = types.ModuleType('harness_api')
        harness._coo_key_ok = lambda: True
        for patcher in (patch.dict(sys.modules, {'harness_api': harness}),
                        patch.object(iqc_api, '_sb', return_value=Mock()),
                        patch.object(iqc_api, '_gen_issue_no', return_value='QI-20261110-001'),
                        patch.object(iqc_api, '_infer_product_code', return_value='')):
            patcher.start()
            self.addCleanup(patcher.stop)
        printed = patch('traceback.print_exc')
        self.printed = printed.start()
        self.addCleanup(printed.stop)
        sb = iqc_api._sb.return_value
        sb.table.return_value.select.return_value.contains.return_value.execute.return_value.data = []
        app = Flask(__name__)
        app.register_blueprint(iqc_api.iqc_bp)
        self.client = app.test_client()

    def create(self, **body):
        return self.client.post('/api/erp/quality-issues/create', json={
            'description': '卓胜 PCB 点胶问题', 'source_evidence': EVIDENCE, 'by': 'boss@example.invalid', **body})

    def test_failure_before_the_row_names_the_step_is_logged_and_is_not_started(self):
        with patch('quality_source.save', side_effect=RuntimeError('storage said no')), \
                patch.object(iqc_api, '_insert_drop_missing') as insert:
            response = self.create()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()['error'], '保存群内原始反馈失败：RuntimeError: storage said no')
        self.assertEqual(response.get_json()['effect_state'], 'not_started')
        insert.assert_not_called()
        self.printed.assert_called_once()  # 堆栈进日志，不再只回给调用方

    def test_failure_while_writing_the_row_may_have_landed(self):
        with patch('quality_source.save', return_value={'title': '群内原始反馈.json'}), \
                patch.object(iqc_api, '_insert_drop_missing', side_effect=RuntimeError('connection reset')):
            response = self.create()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()['error'], '写入品质议题表失败：RuntimeError: connection reset')
        self.assertEqual(response.get_json()['effect_state'], 'unknown')

    def test_source_duplicate_check_sends_json_for_the_jsonb_column(self):
        sb = iqc_api._sb.return_value
        with patch('quality_source.save', return_value={'title': '群内原始反馈.json'}), \
                patch.object(iqc_api, '_insert_drop_missing'), patch('quality_issue_doc.ensure_doc_safe'):
            response = self.create()
        self.assertTrue(response.get_json()['success'])
        sb.table.return_value.select.return_value.contains.assert_called_once_with(
            'files', '[{"source_message_id": "om_source"}]')

    def test_existing_issue_for_the_source_is_reused(self):
        sb = iqc_api._sb.return_value
        sb.table.return_value.select.return_value.contains.return_value.execute.return_value.data = [{'issue_no': 'QI-1'}]
        with patch('quality_source.save') as save, patch.object(iqc_api, '_insert_drop_missing') as insert:
            body = self.create().get_json()
        self.assertEqual((body['issue_no'], body['reused']), ('QI-1', True))
        save.assert_not_called()
        insert.assert_not_called()

    def test_rejected_requests_are_not_started(self):
        self.assertEqual(self.create(description='').get_json()['effect_state'], 'not_started')
        response = self.create(source_evidence={'message_id': 'not-a-message', 'chat_id': 'oc_group', 'quote': 'x'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['effect_state'], 'not_started')


if __name__ == '__main__':
    unittest.main()
