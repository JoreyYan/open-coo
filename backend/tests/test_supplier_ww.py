import sys
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from contextlib import ExitStack
from types import SimpleNamespace
from flask import Flask
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import supplier_portal_api as portal
from supplier_ww import supplier_work_orders, supplier_batch_orders, asn_remark, asn_with_ww, is_combination_line
from ww_order_api import make_code

WID='00000000-0000-4000-8000-000000000001'
ORDER={'id':WID,'ww_no':'WW-26AH','qty':338,'po_line_no':1}
IDENT={'sid':'supplier1','name':'Fixture supplier','roles':['orders']}
FIELDS={'供应商':[{'record_ids':['supplier1']}],'订单号':'PO1','采购标的':[{'record_ids':['mat1'],'text':'Fixture'}],'数量':338}

def query(data):
    q=Mock()
    for name in ['select','eq','in_','order','range']:getattr(q,name).return_value=q
    q.execute.side_effect=[SimpleNamespace(data=d) for d in data]
    return q

class SupplierWorkOrderTests(unittest.TestCase):
    def test_only_combination_lines_offer_work_orders(self):
        self.assertTrue(is_combination_line('22kw北磁组合加工+辅料准备','ZB-69',set()))
        self.assertTrue(is_combination_line('加工服务','ZB-69',{'ZB-69'}))
        self.assertFalse(is_combination_line('电容PCB','ZB-13',{'ZB-69'}))
        self.assertFalse(is_combination_line('磁芯','ZB-10',set()))
    def test_association_survives_and_client_cannot_forge_remark(self):
        forged=f'[委外工单:{WID}|WW-26AC] note'
        self.assertEqual(asn_remark(forged),'note')
        row=asn_with_ww({'remark':asn_remark(forged,ORDER),'asn_no':'A1'})
        self.assertEqual(row['ww_no'],'WW-26AH');self.assertEqual(row['ww_order_id'],WID)
        self.assertEqual(row['remark'],'note')
        self.assertIsNone(asn_with_ww({'remark':'old note'})['ww_no'])

    def test_options_scoped_by_owner_source_reference_line_and_status(self):
        sb=Mock();mirror=query([[{'id':'mirror-id'}]]);ww=query([[ORDER],[]])
        sb.table.side_effect=lambda name:mirror if name=='purchase_order' else ww
        response=Mock();response.json.return_value={'code':0,'data':{'record':{'fields':FIELDS}}}
        with patch.object(portal,'_sb',return_value=sb),patch.object(portal,'_feishu_token',return_value='fixture'),patch.object(portal._rq,'get',return_value=response):
            rows=supplier_work_orders(IDENT,'po1',1)
        self.assertEqual(rows[0]['id'],WID)
        ww.eq.assert_any_call('po_source','feishu');ww.eq.assert_any_call('po_no','PO1')
        ww.eq.assert_any_call('po_line_no',1);ww.eq.assert_any_call('status','有效')
        ww.in_.assert_called_with('po_ref',['po1','mirror-id'])

    def test_other_supplier_and_nonexistent_line_rejected_before_work_order_read(self):
        for ident,line,error in [({**IDENT,'sid':'other'},1,PermissionError),(IDENT,2,ValueError)]:
            sb=Mock();response=Mock();response.json.return_value={'code':0,'data':{'record':{'fields':FIELDS}}}
            with patch.object(portal,'_sb',return_value=sb),patch.object(portal,'_feishu_token',return_value='fixture'),patch.object(portal._rq,'get',return_value=response):
                with self.assertRaises(error):supplier_work_orders(ident,'po1',line)
            sb.table.assert_not_called()

    def test_erp_owner_and_canonical_id(self):
        sb=Mock();ww=query([[ORDER],[]]);sb.table.return_value=ww
        module=SimpleNamespace(get_erp_po=lambda key:({'id':'erp-uuid','order_no':'PO1','supplier_rid':'supplier1'},[{'line_no':1}]))
        with patch.dict(sys.modules,{'rd_purchase_api':module}),patch.object(portal,'_sb',return_value=sb):
            self.assertEqual(supplier_work_orders(IDENT,'erp:PO1',1)[0]['id'],WID)
            with self.assertRaises(PermissionError):supplier_work_orders({**IDENT,'sid':'other'},'erp:PO1',1)
        ww.in_.assert_called_with('po_ref',['erp-uuid']);ww.eq.assert_any_call('po_source','erp')

    def test_options_require_login_and_order_role(self):
        app=Flask(__name__);app.register_blueprint(portal.supplier_bp)
        for ident,code in [(None,401),({**IDENT,'roles':['finance']},403)]:
            with patch.object(portal,'_auth_supplier',return_value=ident),patch.object(portal,'supplier_work_orders') as read:
                r=app.test_client().get('/api/supplier/ww-options?po_record_id=po1')
            self.assertEqual(r.status_code,code);read.assert_not_called()

    def create_fixture(self,selected, options, fields=FIELDS):
        app=Flask(__name__);app.register_blueprint(portal.supplier_bp)
        sb=Mock();sb.table.return_value.insert.return_value.execute.return_value=SimpleNamespace(data=[{'id':'asn1'}])
        response=Mock();response.json.side_effect=[{'data':{'record':{'fields':fields}}},{'data':{'record':{'fields':{'物料名称':'Fixture','物料编号':'ZB-1'}}}}]
        with ExitStack() as stack:
            write=Mock(return_value={'id':'asn1','asn_no':'ASN1'})
            stack.enter_context(patch.object(portal,'capacity',side_effect=lambda *args:write(args[-1])))
            stack.enter_context(patch.object(portal,'_list_records',return_value=[]))
            for name,value in [('_auth_supplier',IDENT),('_sb',sb),('_feishu_token','fixture'),('_gen_asn_no','ASN1'),('supplier_work_orders',options)]:
                stack.enter_context(patch.object(portal,name,return_value=value))
            stack.enter_context(patch.object(portal._rq,'get',return_value=response))
            r=app.test_client().post('/api/supplier/asn/create',json={'request_id':WID,'po_record_id':'po1','material_record_id':'mat1','total_pcs':10,'boxes':1,'packs_per_box':1,'pcs_per_pack':10,
                'ww_order_id':selected,'po_line_no':1,'remark':f'[委外工单:{WID}|WW-26AC] note'})
        return r,write

    def test_selected_order_saved_and_old_optional_flow_compatible(self):
        r,insert=self.create_fixture(WID,[ORDER]);self.assertEqual(r.status_code,200)
        self.assertEqual(asn_with_ww(insert.call_args.args[0])['ww_no'],'WW-26AH')
        r,insert=self.create_fixture(None,[]);self.assertEqual(r.status_code,200)
        self.assertEqual(insert.call_args.args[0]['remark'],'note')

    def test_stale_revoked_or_wrong_order_stops_asn_write(self):
        r,insert=self.create_fixture(WID,[])
        self.assertEqual(r.status_code,400);insert.assert_not_called()

    def test_other_material_line_stops_asn_write(self):
        r,insert=self.create_fixture(WID,[{**ORDER,'po_line_no':2}])
        self.assertEqual(r.status_code,400);insert.assert_not_called()

MIRROR='00000000-0000-4000-8000-0000000000a1'
ORPHAN='00000000-0000-4000-8000-0000000000a2'
ERP_MINE='00000000-0000-4000-8000-0000000000b1'
ERP_OTHER='00000000-0000-4000-8000-0000000000b2'

def batch_row(wid,source,ref,created):
    return {'id':wid,'ww_no':'WW-26'+wid[-2:],'po_no':'PO-'+wid,'po_line_no':1,'item_name':'Fixture','zb_code':'ZB-1',
        'service_project':'P','year':'26','gen':'AC','seq_start':1,'qty':10,'url_prefix':'https://x/',
        'created_at':created,'po_source':source,'po_ref':ref}

class SupplierBatchCodeTests(unittest.TestCase):
    def read(self,ident=IDENT):
        rows=[batch_row('feishu-own','feishu','rec1','2026-10-01'),batch_row('feishu-other','feishu','rec2','2026-10-02'),
              batch_row('mirror-own','feishu',MIRROR,'2026-10-03'),batch_row('orphan','feishu',ORPHAN,'2026-10-04'),
              batch_row('erp-own','erp',ERP_MINE,'2026-10-05'),batch_row('erp-other','erp',ERP_OTHER,'2026-10-06')]
        tables={'ww_order':query([rows,[]]),
            'erp_po':query([[{'id':ERP_MINE,'supplier_rid':'supplier1'},{'id':ERP_OTHER,'supplier_rid':'other'}]]),
            'purchase_order':query([[{'id':MIRROR,'feishu_record_id':'rec1'}]])}
        sb=Mock();sb.table.side_effect=lambda name:tables[name]
        records=[{'record_id':'rec1','fields':{'供应商':[{'record_ids':['supplier1']}]}},
                 {'record_id':'rec2','fields':{'供应商':[{'record_ids':['other']}]}}]
        with patch.object(portal,'_sb',return_value=sb),patch.object(portal,'_feishu_token',return_value='fixture'),\
             patch.object(portal,'_list_records',return_value=records):
            return supplier_batch_orders(ident),tables

    def test_only_own_feishu_mirror_and_erp_orders_newest_first(self):
        items,tables=self.read()
        self.assertEqual([r['id'] for r in items],['erp-own','mirror-own','feishu-own'])
        self.assertNotIn('po_ref',items[0]);self.assertNotIn('po_source',items[0])
        tables['ww_order'].eq.assert_any_call('status','有效')
        # Only real ww_order columns are selected; first/last codes are computed like the internal page.
        cols=tables['ww_order'].select.call_args[0][0].split(',')
        self.assertNotIn('first_code',cols);self.assertNotIn('last_code',cols)
        self.assertEqual((items[0]['first_code'],items[0]['last_code']),(make_code('26','AC',1),make_code('26','AC',10)))
        # Feishu record IDs never reach the UUID-typed mirror lookup.
        tables['purchase_order'].in_.assert_called_with('id',[MIRROR,ORPHAN])
        tables['erp_po'].in_.assert_called_with('id',[ERP_MINE,ERP_OTHER])

    def test_other_supplier_sees_only_its_own_orders(self):
        items,_=self.read({**IDENT,'sid':'other'})
        self.assertEqual([r['id'] for r in items],['erp-other','feishu-other'])

    def test_endpoint_requires_login_and_order_role(self):
        app=Flask(__name__);app.register_blueprint(portal.supplier_bp)
        for ident,code in [(None,401),({**IDENT,'roles':['finance']},403)]:
            with patch.object(portal,'_auth_supplier',return_value=ident),patch.object(portal,'supplier_batch_orders') as read:
                r=app.test_client().get('/api/supplier/batch-codes')
            self.assertEqual(r.status_code,code);read.assert_not_called()
        with patch.object(portal,'_auth_supplier',return_value=IDENT),patch.object(portal,'supplier_batch_orders',return_value=[{'id':WID}]) as read:
            r=app.test_client().get('/api/supplier/batch-codes')
        self.assertEqual(r.get_json(),{'success':True,'items':[{'id':WID}]});read.assert_called_once_with(IDENT)

if __name__=='__main__':unittest.main()
