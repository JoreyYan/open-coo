import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import ExitStack
from flask import Flask
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import supplier_portal_api as portal
from asn_quantity import packing, editable

ID = '00000000-0000-4000-8000-000000000001'
ROW = dict(id=ID, supplier_record_id='supplier1', po_record_id='po1',material_code='ZB-1',status='已申报')
BODY = dict(total_pcs=205,boxes=3,packs_per_box=1,pcs_per_pack=100,quantity_revision=0,reason='按实际发货修正')

def query(data):
    q=Mock()
    for key in ('select','eq','limit'): getattr(q,key).return_value=q
    q.execute.return_value=SimpleNamespace(data=data)
    return q

class QuantityTests(unittest.TestCase):
    def test_tail_box(self):
        self.assertEqual(packing(BODY)['last_box_pcs'],5)
        self.assertIs(type(packing(BODY)['boxes']),int)
        self.assertIs(type(packing(BODY)['packs_per_box']),int)
        self.assertEqual(packing({**BODY,'total_pcs':200,'boxes':2})['last_box_pcs'],100)

    def test_reject_bad_numbers_and_packing(self):
        for change in ({'total_pcs':'NaN'},{'total_pcs':'Infinity'},{'total_pcs':0},
                       {'boxes':2.5},{'packs_per_box':0},{'pcs_per_pack':-1},
                       {'boxes':2},{'boxes':4},{'total_pcs':205.0001}):
            with self.subTest(change=change),self.assertRaises(ValueError): packing({**BODY,**change})

    def test_status_boundaries(self):
        for status in ('待检','已收货','已入库','已取消','已作废'):
            with self.assertRaises(ValueError):editable({**ROW,'status':status})
        with self.assertRaises(ValueError):editable({**ROW,'kind':'返修回货'})
        editable(ROW);editable({**ROW,'status':'已发货'})

    def request(self, row=None, iqc=None, ident=True, body=None, internal=False):
        sb=Mock();sb.table.side_effect=lambda t:query(iqc or []) if t=='iqc_inspection' else query([row or ROW])
        sb.rpc.return_value.execute.return_value=SimpleNamespace(data={'id':ID})
        with ExitStack() as stack:
            stack.enter_context(patch.object(portal,'_sb',return_value=sb))
            stack.enter_context(patch.object(portal,'_auth_supplier',return_value={'sid':'supplier1'} if ident else None))
            stack.enter_context(patch.object(portal,'require_role',return_value=None))
            snap=stack.enter_context(patch.object(portal,'_quantity_snapshot',return_value=dict(line=1,ordered=500,received=0,stock={})))
            app=Flask(__name__)
            with app.test_request_context(f'/api/{"erp" if internal else "supplier"}/asn/{ID}/quantity',method='POST',json=body or BODY):
                result=portal.edit_asn_quantity(ID)
                response,status=(result if isinstance(result,tuple) else (result,200))
            return status,response.get_json(),sb,snap

    def test_owned_edit_uses_atomic_rpc(self):
        status,data,sb,_=self.request()
        self.assertEqual(status,200);self.assertTrue(data['success'])
        args=sb.rpc.call_args.args[1]
        self.assertEqual(args['p_actor'],'供应商:supplier1')
        self.assertEqual(args['p_patch']['last_box_pcs'],5)
        self.assertEqual(args['p_revision'],0)

    def test_owner_and_auth_guard(self):
        for params,expected in [({'ident':False},401),({'row':{**ROW,'supplier_record_id':'other'}},403),({'internal':True},401)]:
            status,_,sb,snap=self.request(**params)
            self.assertEqual(status,expected);sb.rpc.assert_not_called();snap.assert_not_called()

    def test_iqc_rejects_before_capacity_lookup(self):
        status,_,sb,snap=self.request(iqc=[{'id':'inspection'}])
        self.assertEqual(status,400);sb.rpc.assert_not_called();snap.assert_not_called()

    def test_reason_and_revision_required(self):
        for change in ({'reason':''},{'quantity_revision':None},{'quantity_revision':1.5}):
            status,_,sb,_=self.request(body={**BODY,**change})
            self.assertEqual(status,400);sb.rpc.assert_not_called()

if __name__=='__main__':unittest.main()
