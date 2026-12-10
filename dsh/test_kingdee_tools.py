# -*- coding: utf-8 -*-
"""Unit tests for read-only Kingdee tools, ZB dual-code mapping, financial stripping, and surface policy."""
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / 'coo'))

try:
    import jsonschema as _js  # noqa: F401
except ModuleNotFoundError:
    _stub = types.ModuleType('jsonschema')
    _stub.Draft202012Validator = lambda schema: types.SimpleNamespace(validate=lambda _v: None)
    sys.modules['jsonschema'] = _stub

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
        self.assertIn('get_kingdee_sales_orders', david_work.NAMES)
        self.assertIn('audit_kingdee_anomalies', david_work.NAMES)
        self.assertNotIn('web_search', david_work.NAMES)
        self.assertNotIn('fetch_webpage', david_work.NAMES)

        # Hourly COO review has both Kingdee and web research tools
        self.assertIn('get_kingdee_purchase_orders', coo_lane.READ_TOOLS)
        self.assertIn('get_kingdee_sales_orders', coo_lane.READ_TOOLS)
        self.assertIn('audit_kingdee_anomalies', coo_lane.READ_TOOLS)
        self.assertIn('web_search', coo_lane.READ_TOOLS)
        self.assertIn('fetch_webpage', coo_lane.READ_TOOLS)
        self.assertTrue(all(name in {t['name'] for t in coo_agent.TOOLS} for name in (
            'get_kingdee_material', 'get_kingdee_purchase_orders', 'get_kingdee_stock_movements',
            'get_kingdee_sales_orders', 'audit_kingdee_anomalies',
            'web_search', 'fetch_webpage',
        )))

    def test_sales_orders_audit_anomalies_and_periodic_patrol_sync(self):
        from datetime import datetime, timedelta, timezone
        import kingdee_patrol

        token_resp = _json_resp({'status': True, 'data': {'access_token': 'tok-789'}})
        mat_rows = [
            {'id': '1', 'masterid': '1', 'number': '50010001', 'name': '22KW主变压器', 'modelnum': '22KW-V1', 'baseunit_name': 'PCS', 'enable': '1'},
            {'id': '2', 'masterid': '2', 'number': '50010003', 'name': '定制功率变压器', 'modelnum': 'CUST-V2', 'baseunit_name': 'PCS', 'enable': '1'},
            {'id': '3', 'masterid': '3', 'number': '19020001', 'name': 'EPE泡棉上垫片', 'modelnum': 'EPE-TOP', 'description': '防震包材', 'baseunit_name': 'PCS', 'enable': '1'},
            {'id': '4', 'masterid': '4', 'number': '11010009', 'name': '旧版停用光板', 'modelnum': 'OLD-PCB', 'baseunit_name': 'PCS', 'enable': '0'},
            {'id': '5', 'masterid': '5', 'number': 'YF000011', 'name': '研发样机模块A', 'modelnum': 'RD-A1', 'baseunit_name': 'PCS', 'enable': '1'},
        ]
        so_rows = [
            {
                'billno': 'XSDD-261030-001', 'billstatus': 'C', 'closestatus': 'A', 'bizdate': '2026-10-30',
                'customer_name': '示例客户甲有限公司', 'currency_name': 'CNY', 'comment': '',
                'billentry': [{'id': 'e1', 'seq': 1, 'material_masterid_number': '50010001', 'material_name': '22KW主变压器',
                               'qty': 5000, 'priceandtax': 120.0, 'amountandtax': 600000.0, 'deliverydate': '2026-12-20',
                               'rowclosestatus': 'A', 'rowterminatestatus': 'A'}],
            },
            {
                'billno': 'XSDD-261106-002', 'billstatus': 'C', 'closestatus': 'A', 'bizdate': '2026-11-06',
                'customer_name': '示例客户甲有限公司', 'currency_name': 'CNY', 'comment': '客户PO 0300065971',
                'billentry': [{'id': 'e2', 'seq': 1, 'material_masterid_number': '50010003', 'material_name': '定制功率变压器',
                               'qty': 4, 'priceandtax': 300.0, 'amountandtax': 1200.0, 'deliverydate': '2026-12-15',
                               'rowclosestatus': 'A', 'rowterminatestatus': 'A'}],
            },
            {
                'billno': 'XSDD-261209-003', 'billstatus': 'C', 'closestatus': 'A', 'bizdate': '2026-12-09',
                'customer_name': '示例客户甲有限公司', 'currency_name': 'CNY', 'comment': 'PO 0400002490',
                'billentry': [{'id': 'e3', 'seq': 1, 'material_masterid_number': 'YF000011', 'material_name': '研发样机模块A',
                               'qty': 10, 'priceandtax': 500.0, 'amountandtax': 5000.0, 'deliverydate': '2026-12-25',
                               'rowclosestatus': 'A', 'rowterminatestatus': 'A'}],
            },
        ]
        po_rows = [
            {
                'billno': 'CGDD-261030-001', 'billstatus': 'C', 'closestatus': 'A', 'biztime': '2026-10-30',
                'supplier_name': '华岳包材',
                'billentry': [
                    {'material_number': '19020001', 'material_name': 'EPE泡棉上垫片', 'qty': 1000, 'receiveqty': 400,
                     'invqty': 300, 'uninvqty': 700, 'unreceiveqty': 600, 'deliverdate': '2026-10-30',
                     'rowclosestatus': 'A', 'rowterminatestatus': 'A'},
                    {'material_number': '50010001', 'material_name': '22KW主变压器', 'qty': 200, 'receiveqty': 0,
                     'invqty': 0, 'uninvqty': 200, 'unreceiveqty': 200, 'deliverdate': '2026-11-15',
                     'rowclosestatus': 'A', 'rowterminatestatus': 'A'},
                ],
            }
        ]
        cgsl_rows = [
            {
                'billno': 'CGSL-261106-001', 'billstatus': 'C', 'biztime': '2026-11-06', 'supplier_name': '华岳包材',
                'billentry': [{'material_number': '19020001', 'material_name': 'EPE泡棉上垫片', 'qty': 100,
                               'qualifiedqty': 0, 'unqualifiedqty': 0, 'leftinspqty': 100, 'invqty': 0, 'remaininvqty': 0}],
            }
        ]
        xsck_rows = [
            {
                'billno': 'XSCK-261201-001', 'billstatus': 'C', 'biztime': '2026-12-01', 'customer_name': '示例客户甲有限公司',
                'billentry': [{'material_number': '50010001', 'qty': 50, 'srcbillnumber': ''}],
            }
        ]

        def fake_kd_post(url, headers=None, json=None, timeout=None):
            if url.endswith('/kapi/oauth2/getToken'):
                return token_resp
            if url.endswith('/basedata/bd_material/batchQuery'):
                return _json_resp({'status': True, 'data': {'rows': mat_rows}})
            if url.endswith('/sm/sm_salorder/query'):
                return _json_resp({'status': True, 'data': {'rows': so_rows}})
            if url.endswith('/pm/pm_purorderbill/getList'):
                return _json_resp({'status': True, 'data': {'rows': po_rows}})
            if url.endswith('/im/im_purreceivebill/getList'):
                return _json_resp({'status': True, 'data': {'rows': cgsl_rows}})
            if url.endswith('/im/im_saloutbill/getList'):
                return _json_resp({'status': True, 'data': {'rows': xsck_rows}})
            raise AssertionError(f'Unexpected Kingdee URL: {url}')

        def fake_select(table, params):
            if table == 'md_material_zb':
                return []
            if table == 'md_material':
                return [
                    {'code': '50010001', 'name': '22KW主变压器', 'disabled': False},
                    {'code': '11010009', 'name': '旧版停用光板', 'disabled': False},
                ]
            if table == 'md_product':
                return [
                    {'id': 'prod-1', 'part_no': 'ZZ-H2500011', 'name': '22KW成品', 'kingdee_code': '50010001', 'active': True, 'disabled': False},
                    {'id': 'prod-2', 'part_no': 'ZZ-H2500099', 'name': '定制成品未绑号', 'kingdee_code': None, 'active': True, 'disabled': False},
                ]
            if table == 'md_customer':
                return [{'id': 'cust-1', 'full_name': '示例客户甲有限公司', 'name_en': '', 'short_name': '客户甲', 'active': True, 'disabled': False}]
            if table == 'kd_sales_order_line':
                return [{'entry_id': 'e0', 'billno': 'XSDD-000', 'seq': 1, 'customer_po': '0300011111',
                         'kingdee_code': '50010001', 'qty': 10, 'soai_order_record_id': 'rec_sample_1', 'synced_at': '2026-12-01T00:00:00Z'}]
            if table == 'erp_record':
                if 'record_id' in params:
                    return [{'table_id': 'tbl_orders_demo'}]
                return [{'record_id': 'rec_existing_unmapped', 'fields': {'订单号码': '0300065971', '产品': ['prod-2'], '下单数量（QTY）': '4'}}]
            return []

        engineer = identity.Actor(email='eng@example.com', name='工程师', roles=frozenset({'rd'}), surface='feishu')
        admin = identity.Actor(email='admin@example.com', name='管理员', roles=frozenset({'admin'}), surface='feishu')

        with patch.dict('os.environ', _ENV, clear=False), \
                patch.object(kingdee_tools.store, 'ok', return_value=True), \
                patch.object(kingdee_tools.store, 'URL', 'https://example.supabase.co'), \
                patch.object(kingdee_tools.store, 'KEY', 'srv-key'), \
                patch.object(kingdee_tools.store, 'select', side_effect=fake_select), \
                patch.object(kingdee_tools.requests, 'post', side_effect=fake_kd_post):

            # 1. Sales order query: non-financial strips customer & price, keeps YF* & sync status
            so_eng = kingdee_tools.execute('get_kingdee_sales_orders', {'unsynced_only': True}, engineer)
            self.assertEqual(so_eng['summary']['matched_lines'], 3)
            self.assertEqual(so_eng['summary']['rd_sample_lines'], 1)
            self.assertNotIn('示例客户甲有限公司', str(so_eng))
            self.assertNotIn('600000', str(so_eng))

            so_adm = kingdee_tools.execute('get_kingdee_sales_orders', {'material_code': 'YF000011'}, admin)
            self.assertEqual(so_adm['summary']['matched_lines'], 1)
            self.assertEqual(so_adm['lines'][0]['customer_name'], '示例客户甲有限公司')
            self.assertEqual(so_adm['lines'][0]['customer_po'], '0400002490')
            self.assertTrue(so_adm['lines'][0]['is_rd_sample_code'])

            # 2. Cross-system anomaly audit
            audit_eng = kingdee_tools.execute('audit_kingdee_anomalies', {'days': 90}, engineer)
            self.assertNotIn('示例客户甲有限公司', str(audit_eng))
            s = audit_eng['summary']
            self.assertEqual(s['missing_8digit_in_soai_md_material'], 2)  # 50010003 & 19020001
            self.assertEqual(s['rd_yf_materials_in_kingdee'], 1)          # YF000011
            self.assertEqual(s['sales_orders_missing_customer_po'], 1)    # XSDD-261030-001
            self.assertEqual(s['sales_orders_product_unmapped'], 1)       # XSDD-261106-002 (0300065971)
            self.assertEqual(s['po_default_bizdate_due_lines'], 1)        # 2026-10-30 == 2026-10-30
            self.assertEqual(s['po_real_overdue_lines'], 1)               # 2026-11-15 != 2026-10-30
            self.assertEqual(s['po_received_not_inbounded_lines'], 1)     # 400 - 300 = 100
            self.assertEqual(s['cgsl_pending_iqc_lines'], 1)
            self.assertEqual(s['xsck_unlinked_source_order_bills'], 1)

            # 3. Material sync + 30-min periodic patrol
            sb_inserted_payloads = []
            sb_patched_payloads = []

            def fake_patrol_post(url, headers=None, json=None, data=None, timeout=None):
                if '/rest/v1/md_material' in url:
                    rows = __import__('json').loads(data.decode('utf-8'))
                    sb_inserted_payloads.extend(rows)
                    return _json_resp(rows, status_code=201)
                return fake_kd_post(url, headers=headers, json=json, timeout=timeout)

            def fake_patrol_patch(url, params=None, headers=None, data=None, timeout=None):
                sb_patched_payloads.append((params, __import__('json').loads(data.decode('utf-8'))))
                return _json_resp([{'code': '11010009'}], status_code=200)

            now_daytime = datetime(2026, 12, 9, 6, 0, 0, tzinfo=timezone.utc)  # 14:00 Beijing time
            cursors = {}
            with patch.object(kingdee_patrol.requests, 'post', side_effect=fake_patrol_post), \
                    patch.object(kingdee_patrol.requests, 'patch', side_effect=fake_patrol_patch):
                res1 = kingdee_patrol.periodic_scan(cursors, now=now_daytime)
                self.assertTrue(res1['ran'])
                # Only 8-digit missing codes (19020001, 50010003) inserted; YF000011 skipped!
                self.assertEqual(sorted(r['code'] for r in sb_inserted_payloads), ['19020001', '50010003'])
                self.assertEqual(res1['synced_materials']['skipped_non_8digit'], 1)
                # Disabled state flip on 11010009 patched
                self.assertEqual(len(sb_patched_payloads), 1)
                self.assertEqual(sb_patched_payloads[0][0]['code'], 'eq.11010009')
                self.assertTrue(sb_patched_payloads[0][1]['disabled'])
                # Impulses emitted for SO sync blockers, CGSL backlog, and real PO overdue
                imp_kinds = {i['kind'] for i in res1['impulses']}
                self.assertEqual(imp_kinds, {'kingdee_so_sync_anomaly', 'kingdee_cgsl_backlog', 'kingdee_po_overdue'})

                # Immediate call 5 minutes later is throttled by kingdee_scan_at cursor
                res2 = kingdee_patrol.periodic_scan(cursors, now=now_daytime + timedelta(minutes=5))
                self.assertFalse(res2['ran'])
                self.assertEqual(res2['impulses'], [])


if __name__ == '__main__':
    unittest.main()
