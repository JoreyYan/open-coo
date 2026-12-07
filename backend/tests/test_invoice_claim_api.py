"""Flask integration checks, with isolated auth/storage/PDF boundary doubles."""
import os
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flask import Flask
import invoice_claim_api as api
from invoice_claims import signature


class Storage:
    def __init__(self):
        self.saved = None
        self.writes = []
        self.receipts = []
    def table(self, name):
        storage = self
        class Query:
            def __getattr__(self, key):
                if key == 'execute':
                    return lambda: SimpleNamespace(data=storage.receipts if name == 'ar_receipt' else ([storage.saved] if storage.saved else []))
                return lambda *args, **kwargs: self
        return Query()
    def rpc(self, name, args):
        self.writes.append(name)
        payload = deepcopy(args['p_request'])
        self.saved = {**payload, 'claim_no': 'INV-C-20261118-TEST', 'status': 'active', 'request_hash': 'hidden'}
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.saved))


class ClaimApiTest(unittest.TestCase):
    def setUp(self):
        self.sb = Storage()
        self.snapshot = {'source_id': 'source-test', 'source_invoice_no': 'ORIGINAL-TEST',
                         'ship_date': '2026-09-22', 'customer': 'Test customer', 'context': {},
                         'groups': [{'group_id': 'group-test', 'qty': '89', 'unit_price': '2100',
                                     'description_en': 'Transformer', 'order_no': 'PO-TEST', 'part_no': 'M12-TEST'}]}
        self.data = {'source_id': 'source-test', 'source_signature': signature(self.snapshot),
                     'operation_id': str(uuid4()), 'issue_date': '2026-11-18', 'reason': 'November payment',
                     'lines': [{'group_id': 'group-test', 'qty': '89', 'unit_price': '2100', 'po_line': '10'}]}
        app = Flask(__name__)
        app.register_blueprint(api.claim_bp)
        self.client = app.test_client()
        self.patches = [patch.dict(os.environ, {'ERP_TABLES_WRITE': 'local'}),
                        patch('ww_kitting_api.actor', return_value='verified@example.invalid'),
                        patch.object(api, '_sb', return_value=self.sb),
                        patch.object(api, '_source', side_effect=lambda *_: deepcopy(self.snapshot))]
        for p in self.patches: p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        # Only the configured table identifiers are needed here; production invoice helpers are not invoked.
        self.inv = patch.dict(sys.modules, {'invoice_api': SimpleNamespace(_INVOICE_MASTER='master', _INVOICE_DETAIL='detail')})
        self.inv.start()
        self.addCleanup(self.inv.stop)

    def test_prepare_requires_verified_identity(self):
        with patch('ww_kitting_api.actor', side_effect=PermissionError('Expired')):
            result = self.client.post('/api/erp/invoice-claims/prepare', json=self.data)
        self.assertEqual(result.status_code, 401)
        self.assertEqual(self.sb.writes, [])

    def test_preview_validates_without_writing(self):
        with patch.object(api, 'render_document', return_value=b'%PDF-test'):
            result = self.client.post('/api/erp/invoice-claims/preview', json=self.data)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.mimetype, 'application/pdf')
        self.assertEqual(self.sb.writes, [])

    def test_failed_pdf_never_issues_document(self):
        with patch.object(api, 'render_document', side_effect=ValueError('PDF unavailable')):
            result = self.client.post('/api/erp/invoice-claims/issue', json=self.data)
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.sb.writes, [])

    def test_issue_retry_returns_saved_document_and_hides_snapshot(self):
        with patch.object(api, 'render_document', return_value=b'%PDF-test'):
            first = self.client.post('/api/erp/invoice-claims/issue', json=self.data)
            retry = self.client.post('/api/erp/invoice-claims/issue', json=self.data)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(retry.json, first.json)
        self.assertEqual(self.sb.writes, ['issue_invoice_payment_claim'])
        self.assertNotIn('snapshot', first.json['claim'])
        self.assertNotIn('request_hash', first.json['claim'])
        changed = {**self.data, 'reason': 'Different'}
        self.assertEqual(self.client.post('/api/erp/invoice-claims/issue', json=changed).status_code, 400)

    def test_receipts_or_source_changes_block_reissue(self):
        self.sb.receipts = [{'id': 'paid'}]
        result = self.client.post('/api/erp/invoice-claims/prepare', json=self.data)
        self.assertEqual(result.status_code, 400)
        self.sb.receipts = []
        self.snapshot['ship_date'] = '2026-09-23'
        result = self.client.post('/api/erp/invoice-claims/issue', json=self.data)
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.sb.writes, [])

    def test_date_and_quantities_checked_before_pdf(self):
        with patch.object(api, 'render_document') as render:
            result = self.client.post('/api/erp/invoice-claims/issue', json={**self.data, 'issue_date': '2026-01-01'})
            self.assertEqual(result.status_code, 400)
            result = self.client.post('/api/erp/invoice-claims/issue', json={**self.data, 'lines': [{**self.data['lines'][0], 'qty': '90'}]})
            self.assertEqual(result.status_code, 400)
            render.assert_not_called()


if __name__ == '__main__':
    unittest.main()
