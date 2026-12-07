"""Shipment reads use actual dispatch direction, caller permissions and explicit source completeness."""
from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent))
from business import BusinessTools, coo_agent
import identity


def dispatch(number, at, purpose='出货', revoked=False):
    return {'order_no': number, 'date_ms': datetime.fromisoformat(at).timestamp() * 1000,
            'purpose': purpose, 'customer': '真实客户', 'total_qty': 12, 'is_revoked': revoked,
            'receiver': '不应输出', 'pdf_file_token': 'private-file', 'unit_price': 1234,
            'invoices': [{'invoice_no': 'INV-001', 'qty': 12, 'inv_pdf': 'private-file'}],
            'items': [{'name': '22kW变压器', 'material_no': 'ZZ-H2500011', 'batch_code': 'WH-01',
                       'batch_number': '2910', 'service': '成品', 'qty': 12, 'unit_price': 1234}]}


class ShipmentToolsTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch('requests.sessions.Session.request', side_effect=AssertionError('External I/O forbidden')).start()
        self.read = patch.object(coo_agent.erp, 'get').start()
        self.tools = self.bound(['admin'])
        self.rows = [dispatch('OUT-OLD', '2026-10-14T23:00:00+08:00'),
                     dispatch('OUT-NEW', '2026-10-16T00:20:00+08:00'),
                     dispatch('OUT-REVOKED', '2026-10-17T00:00:00+08:00', revoked=True),
                     dispatch('ASN-INBOUND', '2026-10-18T00:00:00+08:00', purpose='来料'),
                     dispatch('OUT-FACTORY', '2026-10-18T00:00:00+08:00', purpose='委外发料')]
        self.read.return_value = {'success': True, 'orders': self.rows, 'invoice_links_complete': True}

    def bound(self, roles):
        return BusinessTools({'email': 'operator@example.invalid', 'name': '当前同事', 'roles': roles,
                              'surface': 'erp', 'allow_send': False})

    def test_recent_customer_dispatches_exclude_inbound_factory_and_revoked(self):
        result = self.tools.execute('get_customer_shipments', {'limit': 1})
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['items'][0]['outbound_no'], 'OUT-NEW')
        self.assertEqual(result['items'][0]['date'], '2026-10-16')
        self.assertEqual(result['next_offset'], 1)
        for private in ['private-file', 'unit_price', '不应输出']:
            self.assertNotIn(private, str(result))
        self.assertEqual(self.read.call_args.args[0], '/api/erp/outbound/list')

    def test_keyword_matches_product_and_batch_with_china_dates(self):
        result = self.tools.execute('get_customer_shipments', {'keyword': '2910', 'customer': '客户',
                                                               'since': '2026-10-16', 'until': '2026-10-16'})
        self.assertEqual([row['outbound_no'] for row in result['items']], ['OUT-NEW'])
        self.assertEqual(result['items'][0]['items_preview'][0]['batch_number'], '2910')

    def test_detail_pages_lines_and_keeps_revocation_explicit(self):
        self.rows[2]['items'] *= 6
        listing = self.tools.execute('get_customer_shipments', {'include_revoked': True})
        self.assertFalse(listing['items'][0]['items_preview_complete'])
        result = self.tools.execute('get_customer_shipment', {'outbound_no': 'OUT-REVOKED', 'offset': 4, 'limit': 1})
        self.assertTrue(result['shipment']['is_revoked'])
        self.assertEqual(result['total'], 6)
        self.assertEqual(result['next_offset'], 5)
        for number in ['ASN-INBOUND', 'OUT-FACTORY', 'OUT-MISSING']:
            self.assertIn('error', self.tools.execute('get_customer_shipment', {'outbound_no': number}))

    def test_invoice_keeps_links_without_becoming_another_physical_dispatch(self):
        self.read.return_value = {'success': True, 'outbound_links_complete': True, 'invoices': [
            {'invoice_no': 'INV-001', 'customer': '真实客户', 'total_qty': 12, 'date_ms': self.rows[1]['date_ms'],
             'inv_pdf_token': 'private-file', 'outbounds': [{'outbound_no': 'OUT-NEW', 'qty': 12}], 'unlinked_qty': 0}]}
        result = self.tools.execute('get_sales_invoices', {'keyword': 'OUT-NEW'})
        self.assertEqual(result['kind'], 'sales_invoice')
        self.assertEqual(result['items'][0]['outbounds'][0]['outbound_no'], 'OUT-NEW')
        self.assertNotIn('private-file', str(result))
        self.assertIn('不可重复累计', result['note'])

    def test_failed_auxiliary_source_does_not_claim_uninvoiced(self):
        self.read.return_value['invoice_links_complete'] = False
        result = self.tools.execute('get_customer_shipments', {})
        self.assertFalse(result['invoice_links_complete'])
        self.assertIsNone(result['items'][0]['invoices'])
        self.assertIsNone(result['items'][0]['invoice_status'])

    def test_unauthorized_roles_and_system_actor_cannot_read_customer_data(self):
        for roles in [[], ['quality'], ['rnd']]:
            self.assertIn('error', self.bound(roles).execute('get_customer_shipments', {}))
        self.assertIn('error', coo_agent.run_tool('get_sales_invoices', {}, {'actor': identity.system_actor()}))
        self.read.assert_not_called()
        for role in ['procurement', 'finance']:
            self.assertTrue(self.bound([role]).execute('get_customer_shipments', {})['success'])

    def test_invalid_filters_never_reach_erp_and_failure_is_not_empty(self):
        for args in [{'since': '2026-10-17', 'until': '2026-10-16'}, {'since': '2026-99-10'}]:
            self.assertIn('error', self.tools.execute('get_customer_shipments', args))
        self.read.assert_not_called()
        for data in [{'success': False, 'error': 'private-error'}, {'success': True}, {'success': True, 'orders': 'bad'}]:
            self.read.return_value = data
            result = self.tools.execute('get_customer_shipments', {})
            self.assertIn('error', result)
            self.assertNotIn('private-error', str(result))


if __name__ == '__main__':
    unittest.main()
