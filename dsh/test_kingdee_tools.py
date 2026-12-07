# -*- coding: utf-8 -*-
"""Unit tests for read-only Kingdee tools, ZB dual-code mapping, financial stripping, and surface policy."""
import unittest
from unittest.mock import Mock, patch

from business import coo_agent, identity
import coo_lane
import david_work
import kingdee_tools
import policy
import worker


_ENV = {
    'KINGDEE_BASE_URL': 'https://example.kdgalaxy.com',
    'KINGDEE_CLIENT_ID': 'cid-fixture',
    'KINGDEE_CLIENT_SECRET': 'csec-fixture',
    'KINGDEE_IDENTITY': 'ident-fixture',
    'KINGDEE_USERNAME': 'user-fixture',
    'KINGDEE_ACCOUNT_ID': 'acc-fixture',
}


def _json_resp(payload, status_code=200):
    m = Mock()
    m.status_code = status_code
    m.headers = {'Content-Type': 'application/json'}
    m.json.return_value = payload
    m.raise_for_status.return_value = None
    return m


class KingdeeToolsTests(unittest.TestCase):
    def setUp(self):
        kingdee_tools.clear_cache()

    def tearDown(self):
        kingdee_tools.clear_cache()

    def test_physical_readonly_guard_blocks_all_mutation_endpoints(self):
        for forbidden in (
            '/kapi/v2/pm/pm_purorderbill/save',
            '/kapi/v2/pm/pm_purorderbill/audit',
            '/kapi/v2/pm/pm_purorderbill/unaudit',
            '/kapi/v2/im/im_purinbill/delete',
            '/kapi/v2/basedata/bd_material/submit',
            '/api/erp/orders',
        ):
            with patch.dict('os.environ', _ENV, clear=False), \
                    patch.object(kingdee_tools.requests, 'post') as post:
                with self.assertRaises(ValueError):
                    kingdee_tools._post_readonly(forbidden, {})
                post.assert_not_called()

    def test_zb_mapping_po_filtering_and_financial_desensitization(self):
        token_resp = _json_resp({'status': True, 'data': {'access_token': 'tok-123'}})
        mat_resp = _json_resp({
            'status': True,
            'data': {'rows': [{
                'id': '9001',
                'masterid': '9001',
                'number': '11010001',
                'name': {'zh_CN': '22KW主控PCB光板'},
                'modelnum': 'REV1.2',
                'baseunit_name': 'PCS',
                'group_name': 'PCB',
                'status': 'C',
                'enable': '1',
            }]},
        })
        po_resp = _json_resp({
            'status': True,
            'data': {'rows': [
                {
                    'billno': 'CGDD-20261120-001',
                    'billstatus': 'C',
                    'closestatus': 'A',
                    'biztime': '2026-11-20 10:00:00',
                    'supplier_name': '深圳华岳电子',
                    'supplier_number': 'SUP001',
                    'currency_name': '人民币',
                    'comment': '关联 00000544-PO',
                    'billentry': [
                        {
                            'material_number': '11010001',
                            'material_name': '22KW主控PCB光板',
                            'unit_name': 'PCS',
                            'qty': 500,
                            'receiveqty': 200,
                            'unreceiveqty': 300,
                            'invqty': 200,
                            'uninvqty': 300,
                            'deliverdate': '2026-11-28',
                            'rowclosestatus': 'A',
                            'rowterminatestatus': 'A',
                            'price': 42.5,
                            'priceandtax': 48.025,
                            'taxrate': 13,
                            'amount': 21250,
                            'amountandtax': 24012.5,
                        },
                        {
                            'material_number': '11010001',
                            'material_name': '22KW主控PCB光板',
                            'unit_name': 'PCS',
                            'qty': 100,
                            'receiveqty': 100,
                            'unreceiveqty': 0,
                            'invqty': 100,
                            'uninvqty': 0,
                            'deliverdate': '2026-11-10',
                            'rowclosestatus': 'B',
                            'rowterminatestatus': 'A',
                            'price': 42.5,
                            'priceandtax': 48.025,
                        },
                    ],
                },
            ]},
        })

        zb_rows = [{'material_code': '11010001', 'zb_code': 'ZB-000101', 'confidence': 'exact', 'confirmed_at': '2026-11-01T00:00:00Z'}]
        md_rows = [{'code': '11010001', 'maker': '华岳', 'description': '4层2oz沉金', 'project': '22KW', 'disabled': False}]

        def fake_select(table, _params):
            return zb_rows if table == 'md_material_zb' else md_rows

        engineer = identity.Actor(email='eng@example.com', name='工程师', roles=frozenset({'rd'}), surface='erp')
        buyer = identity.Actor(email='buy@example.com', name='采购', roles=frozenset({'procurement'}), surface='erp')

        with patch.dict('os.environ', _ENV, clear=False), \
                patch.object(kingdee_tools.store, 'ok', return_value=True), \
                patch.object(kingdee_tools.store, 'select', side_effect=fake_select), \
                patch.object(kingdee_tools.requests, 'post', side_effect=[token_resp, mat_resp, po_resp]):
            res_eng = kingdee_tools.execute('get_kingdee_purchase_orders', {'material_code': 'zb-000101'}, engineer)
            self.assertTrue(res_eng['success'])
            self.assertFalse(res_eng['financial_fields_included'])
            self.assertEqual(res_eng['summary']['matched_lines'], 1)
            self.assertEqual(res_eng['summary']['total_uninvoiced_in_qty'], 300)
            line = res_eng['lines'][0]
            self.assertEqual(line['billno'], 'CGDD-20261120-001')
            self.assertEqual(line['zb_codes'], ['ZB-000101'])
            self.assertNotIn('financial', line)
            self.assertNotIn('48.025', str(res_eng))

            # Cached material & PO pages reused for buyer, who DOES have financial access
            res_buy = kingdee_tools.execute('get_kingdee_purchase_orders', {'material_code': 'ZB-000101'}, buyer)
            self.assertTrue(res_buy['financial_fields_included'])
            self.assertEqual(res_buy['lines'][0]['financial']['price_and_tax'], 48.025)

            # Unmapped ZB returns explicit unmapped_zb=True instead of false zero
            unmapped = kingdee_tools.execute('get_kingdee_purchase_orders', {'material_code': 'ZB-999999'}, buyer)
            self.assertTrue(unmapped['unmapped_zb'])
            self.assertEqual(unmapped['matched_lines'], 0)

    def test_stock_movements_strips_customer_for_non_financial_and_aggregates_iqc(self):
        token_resp = _json_resp({'status': True, 'data': {'access_token': 'tok-456'}})
        mat_resp = _json_resp({'status': True, 'data': {'rows': [
            {'id': '1', 'masterid': '1', 'number': '11010001', 'name': '主控板', 'baseunit_name': 'PCS', 'enable': '1'}
        ]}})
        cgsl_resp = _json_resp({'status': True, 'data': {'rows': [{
            'billno': 'CGSL-001', 'billstatus': 'C', 'biztime': '2026-12-01', 'supplier_name': '华岳',
            'billentry': [{'material_number': '11010001', 'qty': 200, 'qualifiedqty': 190, 'unqualifiedqty': 10,
                           'leftinspqty': 0, 'invqty': 190, 'remaininvqty': 0, 'purorderbillnumber': 'CGDD-001'}],
        }]}})
        cgrk_resp = _json_resp({'status': True, 'data': {'rows': [{
            'billno': 'CGRK-001', 'billstatus': 'C', 'biztime': '2026-12-01', 'supplier_name': '华岳',
            'billentry': [{'material_number': '11010001', 'qty': 190, 'warehouse_name': '原料仓'}],
        }]}})
        xsck_resp = _json_resp({'status': True, 'data': {'rows': [{
            'billno': 'XSCK-001', 'billstatus': 'C', 'biztime': '2026-12-02', 'customer_name': '机密大客户A',
            'billentry': [{'material_number': '11010001', 'qty': 40, 'warehouse_name': '原料仓'}],
        }]}})

        engineer = identity.Actor(email='eng@example.com', name='工程师', roles=frozenset({'rd'}), surface='erp')
        admin = identity.Actor(email='boss@example.com', name='管理员', roles=frozenset({'admin'}), surface='erp')

        with patch.dict('os.environ', _ENV, clear=False), \
                patch.object(kingdee_tools.store, 'ok', return_value=False), \
                patch.object(kingdee_tools.requests, 'post', side_effect=[token_resp, mat_resp, cgsl_resp, cgrk_resp, xsck_resp]):
            res_eng = kingdee_tools.execute('get_kingdee_stock_movements', {
                'material_code': '11010001',
                'bill_types': ['purreceive', 'purin', 'salout'],
            }, engineer)
            self.assertEqual(res_eng['matched_lines'], 3)
            self.assertNotIn('机密大客户A', str(res_eng))
            ms = res_eng['material_summary'][0]
            self.assertEqual(ms['purreceive_dock_qty'], 200.0)
            self.assertEqual(ms['unqualified_qty'], 10.0)
            self.assertEqual(ms['window_net_stock_delta'], 150.0)

            res_admin = kingdee_tools.execute('get_kingdee_stock_movements', {
                'material_code': '11010001',
                'bill_types': ['salout'],
            }, admin)
            self.assertEqual(res_admin['lines'][0]['partner'], '机密大客户A')

    def test_missing_env_fails_closed_and_surface_isolation_holds(self):
        with patch.dict('os.environ', {}, clear=True):
            with self.assertRaises(kingdee_tools.KingdeeError):
                kingdee_tools.execute('get_kingdee_material', {'keyword': 'PCB'})

        anon = identity.Actor(email='', name='', roles=frozenset(), surface='feishu')
        identified = identity.Actor(email='a@example.com', name='同事', roles=frozenset(), surface='feishu')
        self.assertTrue(policy.allowed('get_kingdee_purchase_orders', {}, anon)[0])
        self.assertFalse(policy.allowed('web_search', {'query': '800V'}, anon)[0])
        self.assertTrue(policy.allowed('web_search', {'query': '800V'}, identified)[0])

        # Dedicated mail has Kingdee read access, never external web_search / fetch_webpage
        self.assertIn('get_kingdee_purchase_orders', david_work.NAMES)
        self.assertIn('get_kingdee_stock_movements', david_work.NAMES)
        self.assertNotIn('web_search', david_work.NAMES)
        self.assertNotIn('fetch_webpage', david_work.NAMES)

        # Hourly COO review has both Kingdee and web research tools
        self.assertIn('get_kingdee_purchase_orders', coo_lane.READ_TOOLS)
        self.assertIn('web_search', coo_lane.READ_TOOLS)
        self.assertIn('fetch_webpage', coo_lane.READ_TOOLS)
        self.assertTrue(all(name in {t['name'] for t in coo_agent.TOOLS} for name in (
            'get_kingdee_material', 'get_kingdee_purchase_orders', 'get_kingdee_stock_movements',
            'web_search', 'fetch_webpage',
        )))


if __name__ == '__main__':
    unittest.main()
