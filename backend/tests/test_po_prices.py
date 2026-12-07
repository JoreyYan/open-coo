import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from contextlib import ExitStack
import requests
from types import SimpleNamespace
from flask import Flask
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from po_prices import pricing,price,tax,amount,legacy_patch,legacy_lines,fingerprint
import po_prices_api as api
import rd_purchase_api

def fields():
    return {'订单号':'PO-TEST','采购标的':[{'record_ids':['m1','m2']}],
        '数量':'10,20','单价':'2.5,3','税率':'13%','单位':'pcs','备注':'keep this'}

class PriceTests(unittest.TestCase):
    def test_attachment_download_url_refresh_is_not_order_change(self):
        f={**fields(),'采购单':[{'file_token':'file-a','name':'PO.pdf','url':'old','tmp_url':'temporary-old'}]}
        refreshed={**f,'采购单':[{'file_token':'file-a','name':'PO.pdf','url':'new','tmp_url':'temporary-new'}]}
        self.assertEqual(fingerprint({'fields':f}),fingerprint({'fields':refreshed}))
        for change in ({'采购单':[{'file_token':'file-b','name':'PO.pdf'}]}, {'单价':'4,3'}, {'税率':'6%'}, {'数量':'11,20'}, {'备注':'changed'}):
            self.assertNotEqual(fingerprint({'fields':f}),fingerprint({'fields':{**refreshed,**change}}))

    def test_erp_fingerprint_remains_strict(self):
        a={'header':{'pdf_url':'old'},'lines':[]}
        b={'header':{'pdf_url':'new'},'lines':[]}
        self.assertNotEqual(fingerprint(a),fingerprint(b))

    def test_gross_and_net_conversion(self):
        self.assertEqual(pricing('113','gross','13%')['net_price'],'100.000000000000')
        self.assertEqual(pricing('113','net','13%')['net_price'],'113')
        self.assertEqual(pricing('1','gross','13%')['net_price'],'0.884955752212')
        self.assertEqual(pricing('0.884955752212','net','6%')['net_price'],'0.884955752212')
        for value,basis,rate in [('1','unknown','13%'),('1','net','101%'),('NaN','net','0'),('1.1234567890123','net','0')]:
            with self.assertRaises(ValueError):pricing(value,basis,rate)

    def test_legacy_tax_updates_all_lines(self):
        info=pricing('113','gross','13%')
        p=legacy_patch(fields(),1,info['net_price'],info)
        self.assertEqual(p['税率'],0.13)
        self.assertEqual(p['金额(含税)'],'1130.00,67.80')
        info=pricing('2.5','net','6%')
        p=legacy_patch(fields(),1,info['net_price'],info)
        self.assertEqual(p['金额(含税)'],'26.50,63.60')

    def test_reconcile_requires_updated_tax(self):
        info=pricing('4','net','6%')
        op={'id':'test','po_key':'recTest','snapshot':{'fields':fields(),'pricing':info},'line_no':1,'new_price':'4'}
        f={**fields(),'单价':'4,3','备注':'[单价修改:test]'}
        with patch.object(api,'legacy_get',return_value=f),patch.object(api,'finish') as finish:
            self.assertEqual(api.reconcile(op),'pending');finish.assert_not_called()
        with patch.object(api,'legacy_get',return_value={**f,'税率':'6%'}),patch.object(api,'finish'):
            self.assertEqual(api.reconcile(op),'applied')

    def test_decimal_rounding_and_tax(self):
        self.assertEqual(amount('3','0.335',tax('0')), '1.01')
        self.assertEqual(amount('20','3',tax('13%')), '67.80')
        self.assertEqual(tax('0.13'),tax('13%'))
        self.assertEqual(price(0),0)

    def test_invalid_price_and_tax(self):
        for n in ('NaN','Infinity',-1,'1,000','1.1234567'):
            with self.subTest(n=n),self.assertRaises(ValueError):price(n)
        with self.assertRaises(ValueError):tax('13')

    def test_edit_only_selected_line(self):
        f=fields();patches=legacy_patch(f,2,'4.123456')
        self.assertEqual(patches['单价'],'2.5,4.123456')
        self.assertEqual(patches['金额(含税)'],'28.25,93.19')
        self.assertEqual(f['单价'],'2.5,3');self.assertEqual(f['备注'],'keep this')

    def test_shared_price_expands_without_changing_other_line(self):
        f={**fields(),'单价':'2.5'}
        self.assertEqual(legacy_patch(f,1,0)['单价'],'0,2.5')

    def test_ambiguous_legacy_alignment_blocked(self):
        for change in ({'数量':'10'}, {'数量':'10,20,30'}, {'单价':'1,2,3'}, {'单价':'1,'}):
            with self.subTest(change=change),self.assertRaises(ValueError):legacy_patch({**fields(),**change},1,'4')

    def test_cancelled_order_not_editable(self):
        rows=api.rows_for('legacy','recTest',{'fields':{**fields(),'备注':'[已取消]'}})
        self.assertTrue(all(not r['editable'] for r in rows))

    def test_line_display_and_zero_price(self):
        rows=api.rows_for('legacy','recTest',{'fields':{**fields(),'单价':'0,3'}})
        self.assertEqual(rows[0]['amount'],'0.00');self.assertEqual(rows[1]['amount'],'67.80')

    def test_old_edit_endpoint_cannot_skip_audit(self):
        with patch.object(rd_purchase_api,'_sb') as sb:
            ok,err,_=rd_purchase_api.update_po('erp:test',{'unit_price':5})
            self.assertFalse(ok);self.assertIn('单价列表',err);sb.assert_not_called()

    def test_fingerprint_detects_qty_and_tax_change(self):
        a=fingerprint({'fields':fields()})
        for change in ({'数量':'11,20'},{'税率':'0.06'},{'单价':'4,3'}):
            self.assertNotEqual(a,fingerprint({'fields':{**fields(),**change}}))

    def test_reconcile_numeric_format_and_no_duplicate_write(self):
        op={'id':'test','po_key':'recTest','snapshot':{'fields':fields()},'line_no':1,'new_price':'4.00'}
        f={**fields(),'单价':'4,3.000','备注':'[单价修改:test]'}
        with patch.object(api,'legacy_get',return_value=f),patch.object(api,'finish') as finish:
            self.assertEqual(api.reconcile(op),'applied');finish.assert_called_once_with(op,'applied')

    def test_unauthenticated_change_denied(self):
        app=Flask(__name__)
        with app.test_request_context('/api/erp/procurement/prices/change',method='POST',json={}):
            with patch.object(api,'_sb') as sb:
                _,status=api.change_price();self.assertEqual(status,401);sb.assert_not_called()

    def test_stale_edit_never_calls_rpc(self):
        q=Mock();q.select.return_value=q;q.eq.return_value=q;q.execute.return_value=SimpleNamespace(data=[])
        sb=Mock();sb.table.return_value=q
        app=Flask(__name__)
        body={'request_id':'00000000-0000-4000-8000-000000000001','source':'legacy','po_key':'recTest','line_no':1,'unit_price':'4','reason':'agreement','fingerprint':'stale'}
        with app.test_request_context('/api/erp/procurement/prices/change',method='POST',json=body):
            with patch.object(api,'actor',return_value='buyer'),patch.object(api,'_sb',return_value=sb),patch.object(api,'snapshot',return_value={'fields':fields()}):
                _,status=api.change_price();self.assertEqual(status,400);sb.rpc.assert_not_called()

    def legacy_operation(self,put_error=False,upload_error=False,tax_edit=False):
        op={'id':'test','po_key':'recTest','snapshot':{'fields':fields()},'line_no':1,'new_price':'4','reason':'agreement'}
        if tax_edit:op['snapshot']['pricing']=pricing('4','net','6%')
        with ExitStack() as stack:
            stack.enter_context(patch.object(api,'legacy_get',return_value=fields()))
            stack.enter_context(patch.object(api,'legacy_client',return_value=('test-token','https://example.invalid')))
            stack.enter_context(patch('generate_po_pdf_table.generate_po_pdf',return_value=b'pdf'))
            stack.enter_context(patch('po_sync.sync_one',return_value=(True,'')))
            stack.enter_context(patch.object(api,'reconcile',return_value='applied'))
            stack.enter_context(patch.object(api.requests,'get',return_value=Mock(json=lambda:{'code':0,'data':{'items':[
                {'field_name':'单价','type':1},{'field_name':'税率','type':2},{'field_name':'金额(含税)','type':20}]}})))
            upload=Mock();upload.json.return_value={'code':1} if upload_error else {'code':0,'data':{'file_token':'uploaded-pdf'}}
            stack.enter_context(patch.object(api.requests,'post',return_value=upload))
            put=stack.enter_context(patch.object(api.requests,'put',return_value=Mock(json=lambda:{'code':0})))
            if put_error:put.side_effect=requests.Timeout('timeout')
            finish=stack.enter_context(patch.object(api,'finish'))
            if put_error or upload_error:
                with self.assertRaises(Exception):api.change_legacy(op)
            else:api.change_legacy(op)
            return put,finish

    def test_legacy_saves_price_and_pdf_in_one_update(self):
        put,_=self.legacy_operation()
        data=put.call_args.kwargs['json']['fields']
        self.assertEqual(data['单价'],'4,3')
        self.assertEqual(data['采购单'],[{'file_token':'uploaded-pdf'}])
        self.assertNotIn('金额(含税)',data) # Formula field is not overwritten.

    def test_legacy_saves_tax_price_pdf_together(self):
        put,_=self.legacy_operation(tax_edit=True)
        data=put.call_args.kwargs['json']['fields']
        self.assertEqual(data['税率'],0.06)
        self.assertEqual(data['单价'],'4,3')
        self.assertEqual(data['采购单'],[{'file_token':'uploaded-pdf'}])

    def test_uncertain_remote_write_stays_pending(self):
        _,finish=self.legacy_operation(put_error=True)
        finish.assert_not_called()

    def test_pdf_upload_failure_never_changes_price(self):
        put,finish=self.legacy_operation(upload_error=True)
        put.assert_not_called();self.assertEqual(finish.call_args.args[1],'failed')

if __name__=='__main__':unittest.main()
