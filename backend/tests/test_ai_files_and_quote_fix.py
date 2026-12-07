# -*- coding: utf-8 -*-
from datetime import datetime
import hashlib
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flask import Flask, jsonify

import ai_files_api
import erp_write_api


PDF_BYTES = b'%PDF-1.4\nChroma 60kW quotation\n%%EOF'


class AiFilesAndQuoteFixTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(ai_files_api.ai_files_bp)
        self.app.register_blueprint(erp_write_api.erp_write_bp)

        @self.app.post('/api/erp/quote/preview')
        def preview_quote():
            return jsonify({'success': True})

        @self.app.post('/api/erp/generate-quote')
        def generate_quote():
            return jsonify({'success': True})

        self.client = self.app.test_client()

    def test_quote_preview_excluded_from_write_broker_and_stuck_preview_receipt_settles_rejected(self):
        with self.app.app_context():
            available, excluded = erp_write_api.operations()
            self.assertIn('POST /api/erp/generate-quote', available)
            self.assertNotIn('POST /api/erp/quote/preview', available)
            self.assertTrue(any(item['path'] == '/api/erp/quote/preview' and item['available'] is False for item in excluded))

        prepared_id = '90b638fd-9931-5ceb-b857-7f5e51919f63'
        who = {'email': 'zhao.mingyuan@example.com', 'principal': '', 'id': '090d2cea-107f-47a3-87e5-614725beeba1'}
        intent = {'operation': 'POST /api/erp/quote/preview', 'body': {'customer_record_id': 'rec26bZofDMCeA'}}
        fp = erp_write_api._fingerprint(intent)
        prepare_doc = {'prepared_id': prepared_id, 'operation_id': 'op-preview', 'fingerprint': fp,
                       'actor': who, 'intent': intent}
        result_doc = {'success': True, 'business_success': False, 'prepared_id': prepared_id, 'fingerprint': fp,
                      'state': 'unknown', 'effect_state': 'unknown', 'verified': False, 'submitted': False,
                      'result': {'http_status': 500, 'data': {'success': False, 'error': '至少需要一个产品'}}}

        bucket = MagicMock()
        def fake_read(_b, path):
            if path.endswith('/prepare.json'):
                return prepare_doc
            if path.endswith('/result.json'):
                return result_doc
            return None

        with patch.object(erp_write_api, '_read', side_effect=fake_read):
            settled = erp_write_api.receipt(prepared_id, who, bucket)
            self.assertEqual(settled['state'], 'rejected')
            self.assertEqual(settled['effect_state'], 'not_started')
            self.assertTrue(settled['verified'])
            self.assertNotIn('error', settled)
            self.assertEqual(settled['reason'], '至少需要一个产品')

    def test_api_py_quote_number_source_reads_quote_code_field(self):
        api_src = (Path(__file__).resolve().parents[1] / 'api.py').read_text(encoding='utf-8')
        self.assertIn("extract_text_from_array(f.get('报价编号', ''))", api_src)
        self.assertIn('class QuoteValidationError(ValueError):', api_src)

    def test_ai_files_enforces_coo_key_and_financial_roles_and_serves_verified_bytes(self):
        quote_name = 'ZZ-Q-2611-0001_乐马_乐马60kWPFC正向耦合电感等3款.pdf'
        inbound_name = '入库单_20261127-292_00000439-PO.pdf'
        erp_rows = [
            {'file_token': 'erpfile_q1', 'name': quote_name, 'size': len(PDF_BYTES), 'mime': 'application/pdf',
             'bucket': 'erp-files', 'storage_path': f'native/erpfile_q1/{hashlib.sha256(PDF_BYTES).hexdigest()}/q.pdf',
             'created_at': '2026-11-27T07:25:04Z'},
            {'file_token': 'erpfile_in1', 'name': inbound_name, 'size': len(PDF_BYTES), 'mime': 'application/pdf',
             'bucket': 'erp-files', 'storage_path': f'native/erpfile_in1/{hashlib.sha256(PDF_BYTES).hexdigest()}/in.pdf',
             'created_at': '2026-11-27T09:24:24Z'},
        ]

        fake_sb = MagicMock()
        def table_side_effect(tbl):
            q = MagicMock()
            q.select.return_value = q
            q.eq.return_value = q
            q.is_.return_value = q
            q.in_.return_value = q
            q.order.return_value = q
            q.limit.return_value = q
            if tbl == 'erp_file':
                q.execute.return_value = MagicMock(data=erp_rows)
            elif tbl == 'erp_record':
                q.execute.return_value = MagicMock(data=[{
                    'record_id': 'recLloYhmhDH4Y59',
                    'fields': {
                        '报价编号': 'ZZ-Q-2611-0001',
                        '客户': [{'text': '乐马'}],
                        '产品料号': 'ZF-L260026A / ZY-L260027A / ZZ-T250006A',
                        'PDF附件': [{'file_token': 'erpfile_q1'}],
                    },
                }])
            else:
                q.execute.return_value = MagicMock(data=[])
            return q
        fake_sb.table.side_effect = table_side_effect
        fake_sb.storage.get_bucket.return_value = {'public': False}
        fake_sb.storage.from_.return_value.download.return_value = PDF_BYTES

        def fake_get_role(role):
            return ['admin@example.com'] if role == 'admin' else ['qa@example.com'] if role == 'quality' else []

        with patch.dict(os.environ, {'COO_KEY': 'test-coo-secret', 'SOAI_DAVID_AUTONOMY': 'on'}), \
                patch.object(ai_files_api, '_sb', return_value=fake_sb), \
                patch('role_api.authoritative_name', return_value='员工'), \
                patch('role_api.get_role', side_effect=fake_get_role):
            # Missing COO_KEY -> 401
            self.assertEqual(self.client.get('/api/erp/ai/files/search?q=乐马').status_code, 401)

            # Quality user (non-financial) cannot see or download quotation PDF, CAN see inbound slip
            qa_headers = {'X-COO-Key': 'test-coo-secret', 'X-Actor-Surface': 'feishu', 'X-Actor-Email': 'qa@example.com'}
            r_qa = self.client.get('/api/erp/ai/files/search?q=pdf', headers=qa_headers).get_json()
            self.assertEqual([f['file_token'] for f in r_qa['files']], ['erpfile_in1'])
            self.assertEqual(self.client.get('/api/erp/ai/files/content?file_token=erpfile_q1', headers=qa_headers).status_code, 403)

            # Admin user searching "乐马 ZZ-T250006A" finds the 乐马 quote and downloads verified PDF bytes
            admin_headers = {'X-COO-Key': 'test-coo-secret', 'X-Actor-Surface': 'feishu', 'X-Actor-Email': 'admin@example.com'}
            r_adm = self.client.get('/api/erp/ai/files/search?q=乐马 ZZ-T250006A', headers=admin_headers).get_json()
            self.assertEqual(len(r_adm['files']), 1)
            self.assertEqual(r_adm['files'][0]['file_token'], 'erpfile_q1')
            dl = self.client.get('/api/erp/ai/files/content?file_token=erpfile_q1', headers=admin_headers)
            self.assertEqual(dl.status_code, 200)
            self.assertEqual(dl.data, PDF_BYTES)
            self.assertEqual(unquote(dl.headers['X-ERP-File-Name']), quote_name)
            self.assertEqual(dl.headers['X-ERP-File-SHA256'], hashlib.sha256(PDF_BYTES).hexdigest())

            # David autonomous COO system user can also read quotation PDF
            david_headers = {'X-COO-Key': 'test-coo-secret', 'X-Actor-Surface': 'system', 'X-Actor-Roles': 'admin,quality'}
            dl_david = self.client.get('/api/erp/ai/files/content?file_token=erpfile_q1', headers=david_headers)
            self.assertEqual(dl_david.status_code, 200)


if __name__ == '__main__':
    unittest.main()
