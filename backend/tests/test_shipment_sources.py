"""ERP shipment lists distinguish missing primary data from unavailable auxiliary links."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from flask import Flask
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import invoice_api
import outbound_api


class ShipmentSourcesTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP forbidden')).start()
        patch.object(invoice_api, '_get_token', return_value='fixture').start()
        patch.object(outbound_api, '_get_token', return_value='fixture').start()
        app = Flask(__name__)
        app.register_blueprint(invoice_api.invoice_bp)
        app.register_blueprint(outbound_api.outbound_bp)
        self.client = app.test_client()

    def test_primary_source_failure_is_not_successful_empty_list(self):
        for module, path in [(invoice_api, '/api/erp/invoice/list'), (outbound_api, '/api/erp/outbound/list')]:
            with patch.object(module, '_list_records', side_effect=RuntimeError('Source failed')), patch('traceback.print_exc'):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 500)
                self.assertFalse(response.get_json()['success'])

    def test_outbound_retains_dispatch_and_marks_invoice_links_incomplete(self):
        def read(table, _token):
            if table == outbound_api._OUTBOUND_MASTER:
                return [{'record_id': 'master', 'fields': {'出库单号': 'OUT-001', '用途分类': '出货'}}]
            if table == outbound_api._OUTBOUND_DETAIL:
                return [{'record_id': 'detail', 'fields': {'关联出库单号': 'OUT-001', '出库数量': 12}}]
            raise RuntimeError('Invoice source failed')
        with patch.object(outbound_api, '_list_records', side_effect=read), patch('traceback.print_exc'):
            result = self.client.get('/api/erp/outbound/list').get_json()
        self.assertTrue(result['success'])
        self.assertFalse(result['invoice_links_complete'])
        self.assertEqual(result['orders'][0]['total_qty'], 12)

    def test_invoice_retains_master_and_marks_outbound_links_incomplete(self):
        def read(table, _token):
            if table == invoice_api._OUTBOUND_MASTER:
                raise RuntimeError('Outbound source failed')
            if table == invoice_api._INVOICE_MASTER:
                return [{'record_id': 'master', 'fields': {'INVOICE号': 'INV-001'}}]
            return []
        with patch.object(invoice_api, '_list_records', side_effect=read), patch('traceback.print_exc'):
            result = self.client.get('/api/erp/invoice/list').get_json()
        self.assertTrue(result['success'])
        self.assertFalse(result['outbound_links_complete'])
        self.assertEqual(result['invoices'][0]['invoice_no'], 'INV-001')


if __name__ == '__main__':
    unittest.main()
