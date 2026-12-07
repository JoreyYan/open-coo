"""Wiki reads preserve object identity, complete content and upstream failures."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import ai_access_api
from feishu_document_reader import DocumentReader, DocumentReadError
from business import BusinessTools, coo_agent


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(ai_access_api.ai_access_bp)
        self.tools = BusinessTools(dict(email='reader@example.invalid', name='Reader', roles=[],
                                       surface='erp', allow_send=False))
        self.addCleanup(patch.stopall)
        patch.object(ai_access_api, '_token', return_value='test-token').start()
        self.http = patch('requests.get', side_effect=self.provider).start()
        self.calls = []
        self.text = '完整会议纪要\n' * 4000
        self.failure = None

    def provider(self, url, **kwargs):
        path = url.split('/open-apis/', 1)[1]
        self.calls.append((path, dict(kwargs.get('params') or {})))
        if self.failure:
            return Mock(status_code=200, json=lambda: self.failure)
        if path == 'wiki/v2/spaces/get_node':
            data = {'node': {'obj_token': 'ActualDoc', 'obj_type': 'docx', 'title': '交期问题处理'}}
        elif path.endswith('/raw_content'):
            data = {'content': self.text}
        elif path.endswith('/blocks'):
            data = {'items': [{'block_id': 'image1', 'image': {'token': 'ImageRef'}},
                              {'text': {'elements': [{'text_run': {'text': '附件',
                               'text_element_style': {'link': {'url': 'https://company.feishu.cn/docx/Linked'}}}}]}}],
                    'has_more': False}
        else:
            data = {'document': {'title': '交期问题处理'}}
        return Mock(status_code=200, json=lambda: {'code': 0, 'data': data})

    def test_wiki_endpoint_resolves_actual_document_and_preserves_full_body(self):
        result = self.app.test_client().get('/api/erp/ai/feishu-file', query_string={
            'token': 'https://company.feishu.cn/wiki/WikiNode?from=share'}).get_json()
        self.assertTrue(result['complete'])
        self.assertEqual(result['text'], self.text)
        self.assertGreater(result['text_len'], 12000)
        self.assertIn(('wiki/v2/spaces/get_node', {'token': 'WikiNode'}), self.calls)
        self.assertTrue(any(p == 'docx/v1/documents/ActualDoc/raw_content' for p, _ in self.calls))
        self.assertFalse(any('/WikiNode/' in p for p, _ in self.calls))
        self.assertEqual(result['resources'][0]['kind'], 'image')
        self.assertTrue(result['warning'])
        self.assertEqual(result['links'], ['https://company.feishu.cn/docx/Linked'])

    def test_tool_keeps_link_type_all_text_and_resource_completeness(self):
        response = dict(success=True, complete=True, name='Wiki', text=self.text,
                        resources=[{'kind': 'image'}], warning='Image not interpreted')
        with patch.object(coo_agent.erp, 'get', return_value=response) as get:
            result = self.tools.execute('read_feishu_doc', {'url': 'https://company.feishu.cn/wiki/WikiNode'})
        self.assertEqual(get.call_args.args[1]['token'], 'https://company.feishu.cn/wiki/WikiNode')
        self.assertEqual(result['text'], self.text)
        self.assertEqual(result['resources'], response['resources'])

    def test_provider_denial_is_not_a_policy_denial_or_an_empty_success(self):
        self.failure = {'code': 131006, 'msg': 'permission denied'}
        result = self.app.test_client().get('/api/erp/ai/feishu-file', query_string={
            'token': 'https://company.feishu.cn/wiki/WikiNode'}).get_json()
        self.assertFalse(result['complete'])
        self.assertFalse(result['success'])
        self.assertEqual(result['provider_code'], 131006)
        self.assertEqual(result['stage'], 'wiki/v2/spaces/get_node')

    def test_all_supported_links_allowed_but_local_bare_and_foreign_links_denied(self):
        for kind in ('wiki', 'docx', 'docs', 'file', 'sheets', 'base'):
            self.assertEqual(coo_agent.policy._doc_denied(f'https://company.feishu.cn/{kind}/Node'), '')
        for url in ('Node', 'file:///etc/passwd', 'https://foreign.invalid/wiki/Node',
                    'https://company.feishu.cn.evil.invalid/wiki/Node'):
            self.assertTrue(coo_agent.policy._doc_denied(url))

    def test_bitable_automatically_reads_tables_and_all_record_pages(self):
        reader = DocumentReader({})
        def get(path, params=None):
            if path.endswith('/tables'):
                return {'items': [{'table_id': 'T1', 'name': '采购'}], 'has_more': False}
            return ({'items': [{'record_id': 'R2'}], 'has_more': False} if params.get('page_token')
                    else {'items': [{'record_id': 'R1'}], 'has_more': True, 'page_token': 'next'})
        with patch.object(reader, 'get', side_effect=get):
            result = reader.read('Base', 'bitable')
        self.assertTrue(result['complete'])
        self.assertIn('R1', result['text'])
        self.assertIn('R2', result['text'])

    def test_broken_pagination_never_claims_completeness(self):
        reader = DocumentReader({})
        for payload in ({'items': [], 'has_more': True},
                        {'items': [], 'has_more': True, 'page_token': 'same'},
                        {'items': []}):
            with patch.object(reader, 'get', return_value=payload), self.assertRaises(DocumentReadError):
                reader.pages('test')

    def test_spreadsheet_reads_later_rows_and_columns(self):
        reader = DocumentReader({})
        ranges = []
        def get(path, params=None):
            if path.endswith('/sheets/query'):
                return {'sheets': [{'sheet_id': 'S1', 'title': '交期',
                                   'grid_properties': {'row_count': 501, 'column_count': 101}}]}
            if '/values/' in path:
                ranges.append(path.rsplit('/', 1)[1])
                return {'valueRange': {'values': [['后续行列']]}}
            return {'spreadsheet': {'title': '完整表格'}}
        with patch.object(reader, 'get', side_effect=get):
            result = reader.read('Sheet', 'sheet')
        self.assertEqual(ranges, ['S1!A1:CV500', 'S1!A501:CV501', 'S1!CW1:CW500', 'S1!CW501:CW501'])
        self.assertTrue(result['complete'])


if __name__ == '__main__':
    unittest.main()
