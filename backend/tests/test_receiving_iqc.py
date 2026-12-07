import sys, copy, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from flask import Flask, jsonify
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import receiving_iqc as api
import iqc_api, inbound_api

RID='12345678-1234-4234-8234-123456789012'
REQ='12345678-1234-4234-8234-123456789013'
DATA={'request_id':RID,'purchase_order_id':'erp:po','line_key':'erp:po:1','material_record_id':'',
      'qty':10,'unit_price':5,'receive_date_ms':1790000000000,'batch_number':'26092901','receiver_name':'测试', 'remark':'备注'}
ORDER={'record_id':'erp:po','line_key':'erp:po:1','material_record_id':'','material_code':'ZB-1','material':'测试物料','supplier':'供应商','order_no':'PO1','qty_remain':20}
class Query:
    def __init__(self,db):self.db=db;self.filters=[];self.action='select';self.value=None
    def select(self,*a):return self
    def eq(self,k,v):self.filters.append(lambda r:r.get(k)==v);return self
    def is_(self,k,v):self.filters.append(lambda r:r.get(k) is None);return self
    def insert(self,row):self.action='insert';self.value=copy.deepcopy(row);return self
    def update(self,row):self.action='update';self.value=copy.deepcopy(row);return self
    def execute(self):
        if self.db.missing:raise RuntimeError('receiving_context missing')
        if self.action=='insert':
            if any(r['id']==self.value['id'] for r in self.db.rows):raise RuntimeError('duplicate key')
            self.db.rows.append(self.value);return SimpleNamespace(data=[copy.deepcopy(self.value)])
        rows=[r for r in self.db.rows if all(f(r) for f in self.filters)]
        if self.action=='update':
            for r in rows:r.update(self.value)
        return SimpleNamespace(data=copy.deepcopy(rows))
class DB:
    def __init__(self):self.rows=[];self.missing=False
    def table(self,name):assert name=='iqc_inspection',name;return Query(self)
class Tests(unittest.TestCase):
    def setUp(self):
        self.app=Flask(__name__);self.ctx=self.app.test_request_context();self.ctx.push();self.db=DB()
        self.patches=[patch.object(iqc_api,'_sb',return_value=self.db),patch.object(iqc_api,'_std_snapshot',return_value={'checks':[{'item':'外观'}]}),patch.object(iqc_api,'_with_iqc_no',side_effect=lambda sb,row:row.update(iqc_no='IQC-TEST')),patch.object(inbound_api,'list_purchase_orders',side_effect=lambda:jsonify(success=True,orders=[ORDER])),patch.object(inbound_api,'_get_token',return_value='mock'),patch.object(inbound_api,'_ensure_batch_number_unused')]
        for p in self.patches:p.start()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.ctx.pop()
    def body(self,res):return (res[0] if isinstance(res,tuple) else res).get_json()
    def create(self):return self.body(api.create_receiving_iqc(DATA))
    def receipt(self):
        self.create();self.db.rows[0].update(status='已完成',accepted_qty=8,rejected_qty=2)
        return {**DATA,'qty':8,'iqc_id':RID,'receipt_request_id':REQ,'iqc_files':['https://example.test/report']}
    def test_send_only_iqc_and_preserve_form(self):
        self.assertTrue(self.create()['success']);self.assertEqual(len(self.db.rows),1)
        r=self.db.rows[0];self.assertEqual(r['status'],'待检');self.assertEqual(r['material_code'],'ZB-1');self.assertEqual(r['receiving_context']['unit_price'],5)
    def test_retry_only_one(self):self.create();self.assertTrue(self.create()['replayed']);self.assertEqual(len(self.db.rows),1)
    def test_changed_retry_conflict(self):self.create();self.assertFalse(self.body(api.create_receiving_iqc({**DATA,'qty':11}))['success'])
    def test_invalid_qty_and_order(self):
        for patch_ in [{'qty':float('nan')},{'qty':0},{'qty':21},{'line_key':'wrong'},{'material_record_id':'wrong'},{'batch_number':'bad'}]:
            self.assertFalse(self.body(api.create_receiving_iqc({**DATA,**patch_}))['success'])
        self.assertEqual(self.db.rows,[])
    def test_missing_schema_no_write(self):self.db.missing=True;self.assertFalse(self.create()['success']);self.assertFalse(self.db.rows)
    def test_pending_and_excess_blocked(self):
        self.create()
        with self.assertRaises(ValueError):api.validate_iqc_receipt({**DATA,'iqc_id':RID})
        self.db.rows[0].update(status='已完成',accepted_qty=8)
        with self.assertRaises(ValueError):api.validate_iqc_receipt({**DATA,'iqc_id':RID})
    def test_no_iqc_blocked(self):
        with self.assertRaises(ValueError):api.validate_iqc_receipt(DATA)
    def test_mismatched_line_blocked(self):
        d=self.receipt()
        with self.assertRaises(ValueError):api.validate_iqc_receipt({**d,'line_key':'wrong'})
    def test_receipt_closes_and_replay_no_stock_write(self):
        d=self.receipt();calls=[]
        def stock():calls.append(1);return jsonify(success=True,batch_code='TEST')
        self.assertTrue(self.body(api.receive_after_iqc(d,stock))['iqc_marked'])
        self.assertEqual(self.db.rows[0]['status'],'已入库');self.assertEqual(self.db.rows[0]['inbounded_qty'],8)
        self.assertTrue(self.body(api.receive_after_iqc(d,stock))['success']);self.assertEqual(len(calls),1)
    def test_partial_receipt_keeps_remaining(self):
        d=self.receipt();d['qty']=3
        self.assertTrue(self.body(api.receive_after_iqc(d,lambda:jsonify(success=True)))['success'])
        self.assertEqual(self.db.rows[0]['inbounded_qty'],3)
        self.assertEqual(self.db.rows[0]['status'],'已完成')
        with self.assertRaises(ValueError):api.validate_iqc_receipt({**d,'qty':6})
    def test_other_request_cannot_repeat_finished_receipt(self):
        d=self.receipt()
        api.receive_after_iqc(d,lambda:jsonify(success=True))
        d['receipt_request_id']='12345678-1234-4234-8234-123456789014'
        self.assertFalse(self.body(api.receive_after_iqc(d,lambda:self.fail('duplicate stock')))['success'])
    def test_uncertain_stock_write_locked(self):
        d=self.receipt()
        self.assertFalse(self.body(api.receive_after_iqc(d,lambda: (_ for _ in ()).throw(RuntimeError())))['success'])
        self.assertEqual(self.db.rows[0]['status'],'入库处理中')
        self.assertFalse(self.body(api.receive_after_iqc(d,lambda:self.fail('must not write twice')))['success'])
    def test_full_inspection_locks_stock_and_uses_atomic_receipt_instead_of_legacy_marking(self):
        d=self.receipt();self.db.rows[0].update(inspection_kind='full',receiving_context=None)
        calls=[]
        def rpc(name, params):
            self.assertEqual(name,'complete_full_inspection_receipt')
            self.assertEqual(self.db.rows[0]['status'],'入库处理中')
            self.assertEqual(params['p_actor'],'warehouse@example.invalid')
            self.assertEqual(params['p_qty'],8)
            return SimpleNamespace(execute=lambda:SimpleNamespace(data={'success':True,'response':params['p_response']}))
        with patch.object(iqc_api,'_pd_import_actor',return_value='warehouse@example.invalid'),patch.object(self.db,'rpc',side_effect=rpc,create=True) as receipt:
            result=self.body(api.receive_after_iqc(d,lambda:(calls.append(1) or jsonify(success=True,batch_code='FULL-TEST'))))
        self.assertTrue(result['iqc_marked']);self.assertEqual(calls,[1]);receipt.assert_called_once()
    def test_full_inspection_unauthenticated_stock_write_is_rejected(self):
        d=self.receipt();self.db.rows[0].update(inspection_kind='full',receiving_context=None)
        with patch.object(iqc_api,'_pd_import_actor',return_value=None):
            result=api.receive_after_iqc(d,lambda:self.fail('unauthorized stock write'))
        self.assertEqual(result[1],401);self.assertEqual(self.db.rows[0]['status'],'已完成')
if __name__=='__main__':unittest.main()
