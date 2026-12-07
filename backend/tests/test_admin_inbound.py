import sys,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from flask import Flask,jsonify
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import admin_inbound as api
import inbound_api,iqc_api
DATA={'purchase_order_id':'erp:po','line_key':'erp:po:1','material_record_id':'','qty':3,'unit_price':5,'receive_date_ms':1790000000000,'batch_number':'26092901','direct_reason':'核对后补录','receiver_name':'收货人'}
ORDER={'record_id':'erp:po','line_key':'erp:po:1','material_record_id':'','line_no':1,'qty_remain':5}
class Tests(unittest.TestCase):
 def setUp(self):
  self.app=Flask(__name__);self.app.register_blueprint(inbound_api.inbound_bp);self.ctx=self.app.test_request_context();self.ctx.push()
  self.db=Mock();q=self.db.table.return_value
  q.select.return_value.eq.return_value.neq.return_value.limit.return_value.execute.return_value=SimpleNamespace(data=[])
  self.ps=[patch.object(api,'actor',return_value=api.DIRECT_INBOUND_OWNER),patch.object(iqc_api,'_sb',return_value=self.db),patch.object(inbound_api,'list_purchase_orders',side_effect=lambda:jsonify(success=True,orders=[ORDER]))]
  for p in self.ps:p.start()
  self.write=Mock(side_effect=lambda **kw:jsonify(success=True,batch_code='TEST'))
 def tearDown(self):
  for p in reversed(self.ps):p.stop()
  self.ctx.pop()
 def body(self,r):return (r[0] if isinstance(r,tuple) else r).get_json()
 def test_owner_writes_with_server_audit(self):
  self.assertTrue(self.body(api.direct_inbound(DATA,self.write))['success'])
  args=self.write.call_args.kwargs;self.assertEqual(args['verified_admin'],api.DIRECT_INBOUND_OWNER)
  self.assertIn('管理员直接入库',args['data']['remark']);self.assertIn(api.DIRECT_INBOUND_OWNER,args['data']['remark']);self.assertIn('核对后补录',args['data']['remark']);self.assertFalse(args['data']['with_qc'])
 def test_other_user_cannot_spoof(self):
  api.actor.return_value='other@example.com'
  r=api.direct_inbound({**DATA,'email':api.DIRECT_INBOUND_OWNER,'verified_admin':api.DIRECT_INBOUND_OWNER,'admin':True},self.write)
  self.assertEqual(r[1],403);self.write.assert_not_called();self.db.table.assert_not_called()
 def test_unauthenticated(self):
  api.actor.side_effect=PermissionError('登录已过期')
  self.assertEqual(api.direct_inbound(DATA,self.write)[1],401);self.write.assert_not_called()
 def test_auth_outage_fail_closed(self):
  api.actor.side_effect=RuntimeError()
  self.assertEqual(api.direct_inbound(DATA,self.write)[1],503);self.write.assert_not_called()
 def test_capability_other_hidden(self):
  api.actor.return_value='other@example.com';self.assertFalse(self.body(api.direct_capability())['allowed'])
 def test_required_reason_po_quantity_batch(self):
  for delta in [{'direct_reason':''},{'direct_reason':'x'*121},{'purchase_order_id':''},{'line_key':'wrong'},{'material_record_id':'wrong'},{'qty':6},{'qty':float('nan')},{'qty':0},{'batch_number':'wrong'},{'iqc_id':'inspection'}]:
   with self.subTest(delta=delta):self.assertFalse(self.body(api.direct_inbound({**DATA,**delta},self.write))['success'])
  self.write.assert_not_called()
 def test_sent_iqc_batch_blocked(self):
  self.db.table.return_value.select.return_value.eq.return_value.neq.return_value.limit.return_value.execute.return_value=SimpleNamespace(data=[{'id':'IQC'}])
  self.assertEqual(api.direct_inbound(DATA,self.write)[1],400);self.write.assert_not_called()
 def test_route_uses_auth_and_does_not_trust_flag(self):
  api.actor.return_value='other@example.com'
  with patch.object(inbound_api,'_submit_inbound_stock') as stock:
   r=self.app.test_client().post('/api/erp/inbound/direct',json={**DATA,'verified_admin':api.DIRECT_INBOUND_OWNER})
   self.assertEqual(r.status_code,403);stock.assert_not_called()
 def test_regular_route_cannot_bypass_iqc(self):
  with patch.object(inbound_api,'_submit_inbound_stock') as stock:
   r=self.app.test_client().post('/api/erp/inbound/submit',json={**DATA,'verified_admin':api.DIRECT_INBOUND_OWNER,'admin':True})
   self.assertEqual(r.status_code,400);stock.assert_not_called()
 def test_stock_helper_checks_batch_even_for_owner(self):
  with patch.object(inbound_api,'_get_token',return_value='test'),patch.object(inbound_api,'_ensure_batch_number_unused',side_effect=ValueError('批号已使用')),patch.object(inbound_api,'_create_record') as create:
   r=inbound_api._submit_inbound_stock(data=DATA,verified_admin=api.DIRECT_INBOUND_OWNER)
   self.assertEqual(r[1],400);create.assert_not_called()
if __name__=='__main__':unittest.main()
