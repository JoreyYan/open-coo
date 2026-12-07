import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import unittest
from types import SimpleNamespace
from asn_reservation import snapshot,capacity,amount,request_uuid

def link(*ids): return [{'record_ids':list(ids)}]
def batch(q, material='m', note='ASN-20261013-001'):
    return {'fields':{'关联采购订单':link('po'),'物料':link(material),'入库数量':q,'批次备注':note}}

class ReservationTests(unittest.TestCase):
    def test_partial_receipt_snapshot(self):
        s=snapshot('po',{'采购标的':link('m'),'数量':'100'},[batch(30)],'m',1)
        self.assertEqual(s['received'],30)
        self.assertEqual(s['stock'],{'ASN-20261013-001':30})
        self.assertEqual(s['ordered'],100)

    def test_multi_material_and_revoked(self):
        s=snapshot('po',{'采购标的':link('m','n'),'数量':'100,200'},
                   [batch(30),batch(60,'n'),batch(99,note='[已撤销] ASN-20261013-002')],'n',2)
        self.assertEqual((s['line'],s['received'],s['ordered']),(2,60,200))
        self.assertEqual(s['stock'],{'ASN-20261013-001':60})

    def test_ambiguous_legacy_reference_not_subtracted_twice(self):
        s=snapshot('po',{'采购标的':link('m'),'数量':'100'},[batch(30,note='ASN-20261013-001 ASN-20261013-002')],'m',1)
        self.assertEqual(s['stock'],{})
        self.assertEqual(s['received'],30)

    def test_closed_purchase_rejected(self):
        for f in [{'是否到货':'全部到货'},{'备注':'[已取消]'}, {'草单状态':'已驳回'}]:
            with self.assertRaises(ValueError): snapshot('po',f,[],'m',1)

    def test_erp_line_receipts(self):
        lines=[{'line_no':1,'qty':100,'zb_code':'ZB-A'},{'line_no':2,'qty':200,'zb_code':'ZB-B'}]
        s=snapshot('erp:1',{},[],'',2,lines,[{'material_code':'ZB-A','qty':20},{'material_code':'ZB-B','qty':50}])
        self.assertEqual((s['ordered'],s['received'],s['code']),(200,50,'ZB-B'))
        self.assertEqual(s['stock']['__iqc_receipt_pool'],50)

    def test_duplicate_material_line_fails_closed(self):
        with self.assertRaises(ValueError):
            snapshot('po',{'采购标的':link('m','m'),'数量':'100,200'},[],'m',1)

    def test_invalid_numbers_and_id(self):
        for n in ['nan','inf',-1]:
            with self.assertRaises(ValueError): amount(n)
        with self.assertRaises(ValueError): request_uuid('bad')

    def test_database_failure_does_not_fall_back_to_insert(self):
        class DB:
            def rpc(self,*args): raise RuntimeError('missing function')
        with self.assertRaises(RuntimeError): capacity(DB(),'po',1,'ZB-A',100,0,{})

    def test_backend_snapshot_passed_to_atomic_function(self):
        class DB:
            def rpc(self,name,args):
                self.args=args; self.name=name
                return SimpleNamespace(execute=lambda:SimpleNamespace(data={'available':70,'reserved':30}))
        db=DB(); result=capacity(db,'po',1,'ZB-A',100,0,{}, {'id':'request'})
        self.assertEqual(result['available'],70)
        self.assertEqual(db.name,'reserve_supplier_asn')
        self.assertEqual(db.args['p_ordered'],100)

if __name__=='__main__': unittest.main()
