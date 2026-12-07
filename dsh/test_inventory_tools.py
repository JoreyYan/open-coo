"""Inventory tools are read-only facts under the existing operator-bound policy."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
from business import BusinessTools,coo_agent


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.tools=BusinessTools(dict(email='reader@example.invalid',name='读取人员',roles=[],surface='erp',allow_send=False))
        self.data=dict(success=True,complete=True,source='current_inventory',filters={'material_code':'ZB-000010','keyword':''},
            queried_at='2026-10-17T00:00:00Z',summary={'total_stock':748,'stock_prod':748,'stock_rnd':0},locations_complete=True,
            materials=[dict(material='北磁磁芯',material_code='ZB-000010',total_stock=748,stock_prod=748,stock_rnd=0,
                batch_count=1,batches=[dict(batch_code='B1',qty_stock=748,unit_price=100,party='private customer')])])
        self.addCleanup(patch.stopall)
        patch('requests.sessions.Session.request',side_effect=AssertionError('External HTTP forbidden')).start()
        self.get=patch.object(coo_agent.erp,'get',return_value=self.data).start()

    def test_sku_query_returns_warehouse_balance_without_private_outbound_fields(self):
        result=self.tools.execute('get_inventory',{'material_code':'zb-000010'})
        self.assertTrue(result['complete'] and result['matched'])
        self.assertEqual(result['summary']['total_stock'],748)
        self.assertEqual(self.get.call_args.args,('/api/erp/inventory/current',{'material_code':'ZB-000010'}))
        self.assertNotIn('unit_price',str(result));self.assertNotIn('private customer',str(result))

    def test_no_matched_batch_is_not_physical_zero_stock(self):
        self.data['materials']=[]
        result=self.tools.execute('get_inventory',{'material_code':'ZB-000010'})
        self.assertFalse(result['matched']);self.assertIsNone(result['summary'])

    def test_stale_location_allocations_are_not_presented_as_current_distribution(self):
        self.data['materials'][0]['batches'][0]['qty_stock']=748
        self.data['materials'][0]['locations']=[{'location':'A-1-1','qty':1831}]
        result=self.tools.execute('get_inventory',{'material_code':'ZB-000010'})
        self.assertEqual(result['materials'][0]['location_status'],'inconsistent')
        self.assertIsNone(result['materials'][0]['locations'])
        self.assertEqual(result['materials'][0]['registered_location_total'],1831)
        self.assertEqual(result['summary']['total_stock'],748)
        self.assertEqual(result['record_counts'],{'matched_materials':1,'registered_batches':1,'positive_stock_batches':1})
        self.data['materials'][0]['locations'][0]['qty']=748
        result=self.tools.execute('get_inventory',{'material_code':'ZB-000010'})
        self.assertEqual(result['materials'][0]['location_status'],'matched')
        self.assertEqual(len(result['materials'][0]['locations']),1)

    def test_partial_failed_wrong_sku_and_missing_quantity_fail_closed(self):
        for mutate in [lambda d:d.update(success=False),lambda d:d.update(complete=False),
                       lambda d:d['materials'][0].update(material_code='ZB-000011'),
                       lambda d:d['materials'][0].pop('stock_prod')]:
            data=deepcopy(self.data);mutate(data);self.get.return_value=data
            result=self.tools.execute('get_inventory',{'material_code':'ZB-000010'})
            self.assertIn('error',result);self.assertNotIn('summary',result)


if __name__=='__main__':unittest.main()
