"""Business invariants, using fixtures only; no production requests or writes."""
import copy
import sys
import unittest
from pathlib import Path
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ww_kitting_api as kit
import outbound_api as outbound

ORDER = '00000000-0000-4000-8000-000000000001'
PLAN = [{'material_record_id':'mat1','material_no':'M1','name':'Fixture','qty':10}]

def issue(qty=10, incomplete=False, mid='mat1'):
    return {'id':'out1','order_no':'OUT1','incomplete':incomplete,
            'lines':[{'id':'line1','material_record_id':mid,'qty':qty,'name':'Fixture','batch_number':'26092001'}]}

def state():
    return {'order':{'id':ORDER,'ww_no':'WW-26AA','status':'有效','supplier_name':'Factory'},
            'plan':copy.deepcopy(PLAN),'revision':2,'issuing':False, **kit.summarize(PLAN,[])}

def database(data=None):
    sb=Mock();q=Mock()
    sb.table.return_value=q
    for method in ['select','update','insert','eq','is_','order','range']:
        getattr(q,method).return_value=q
    q.execute.return_value=SimpleNamespace(data=[{'ww_order_id':ORDER}] if data is None else data)
    return sb,q

class KittingTests(unittest.TestCase):
    def setUp(self):
        self.app=Flask(__name__)
        self.app.register_blueprint(kit.ww_kitting_bp)

    def test_only_exact_complete_shipments_ready(self):
        for qty, incomplete, mid, expected in [(0,False,'mat1',False),(4,False,'mat1',False),
                (10,False,'mat1',True),(11,False,'mat1',False),(10,True,'mat1',False),(10,False,'other',False)]:
            with self.subTest(qty=qty,incomplete=incomplete,mid=mid):
                self.assertEqual(kit.summarize(PLAN,[issue(qty,incomplete,mid)])['ready'],expected)
        self.assertFalse(kit.summarize([],[])['ready'])

    def test_partial_shipments_accumulate_and_confirmation_invalidates(self):
        a=issue(4);b=issue(6);b['id']='out2';b['lines'][0]['id']='line2'
        result=kit.summarize(PLAN,[a,b]);confirmed={'fingerprint':result['fingerprint']}
        self.assertTrue(kit.summarize(PLAN,[b,a],confirmed)['confirmed'])
        self.assertFalse(kit.summarize(PLAN,[a],confirmed)['confirmed'])
        altered=copy.deepcopy(PLAN);altered[0]['qty']=11
        self.assertFalse(kit.summarize(altered,[a,b],confirmed)['confirmed'])

    def test_shipments_join_number_exclude_revoked_and_keep_batch(self):
        master={'record_id':'out1','fields':{'关联订单':'WW-26AA','出库单号':'OUT1','备注':'[WW配料明细:1]'}}
        detail={'record_id':'line1','fields':{'关联出库单号':'OUT1','物料':['mat1'],'出库数量':10,'备注':'[入库批号:26092001]'}}
        result=kit.shipments('WW-26AA','fixture',([master],[detail]))
        self.assertFalse(result[0]['incomplete'])
        self.assertEqual(result[0]['lines'][0]['batch_number'],'26092001')
        self.assertTrue(kit.shipments('WW-26AA','fixture',([master],[]))[0]['incomplete'])
        master['fields']['备注']+=' [WW发料待核对]'
        self.assertTrue(kit.shipments('WW-26AA','fixture',([master],[detail]))[0]['incomplete'])
        master['fields']['备注']+=' [已撤销]'
        self.assertEqual(kit.shipments('WW-26AA','fixture',([master],[detail])),[])

    def test_missing_auth_rejected_before_database(self):
        with patch.object(kit,'_sb') as sb:
            response=self.app.test_client().get('/api/erp/ww/kitting/status')
        self.assertEqual(response.status_code,401);sb.assert_not_called()

    def test_identity_does_not_require_optional_profile(self):
        sb=Mock();sb.auth.get_user.return_value=SimpleNamespace(user=SimpleNamespace(email='fixture@example.test'))
        with self.app.test_request_context(headers={'Authorization':'Bearer fixture'}),patch.object(kit,'_sb',return_value=sb):
            self.assertEqual(kit.actor(),'fixture@example.test')
        sb.table.assert_not_called()

    def test_auth_unavailable_is_not_reported_as_expired(self):
        sb=Mock();sb.auth.get_user.side_effect=RuntimeError('fixture offline')
        with self.app.test_request_context(headers={'Authorization':'Bearer fixture'}),patch.object(kit,'_sb',return_value=sb):
            with self.assertRaises(RuntimeError): kit.actor()
        error=Exception('expired');error.status=401;sb.auth.get_user.side_effect=error
        with self.app.test_request_context(headers={'Authorization':'Bearer fixture'}),patch.object(kit,'_sb',return_value=sb):
            with self.assertRaises(PermissionError): kit.actor()

    def validate(self, payload, current=None, db=None):
        sb,q = db or database()
        with ExitStack() as stack:
            stack.enter_context(patch.object(kit,'actor',return_value='fixture@example.test'))
            stack.enter_context(patch.object(kit,'_sb',return_value=sb))
            stack.enter_context(patch.object(kit,'view',return_value=current or state()))
            stack.enter_context(patch.object(outbound,'_get_record',return_value={'fields':{'供应商厂家':'Factory'}}))
            kit.validate_issue(payload,{'batch1':{'material_rid':'mat1'},'batch2':{'material_rid':'mat1'},'bad':{'material_rid':'other'}},'fixture')
        return q

    def payload(self):
        return {'ww_order_id':ORDER,'ww_plan_revision':2,'purpose':'生产','supplier_record_id':'factory',
                'items':[{'batch_record_id':'batch1','qty':4},{'batch_record_id':'batch2','qty':6}]}

    def test_issue_canonical_link_and_revision_claim(self):
        payload=self.payload();payload['related_order']='forged';q=self.validate(payload)
        self.assertEqual(payload['related_order'],'WW-26AA')
        self.assertTrue(payload['remark'].startswith('[WW配料明细:2]'))
        self.assertTrue(payload['_ww_issue_lock'])
        self.assertEqual(q.update.call_args.args[0]['revision'],3)
        q.is_.assert_called_with('issue_lock','null')

    def test_issue_rejects_stale_revoked_unknown_over_and_concurrent(self):
        cases=[]
        p=self.payload();p['ww_plan_revision']=1;cases.append((p,state()))
        s=state();s['order']['status']='作废';cases.append((self.payload(),s))
        s=state();s['issuing']=True;cases.append((self.payload(),s))
        s=state();s['shipments']=[issue(4,True)];cases.append((self.payload(),s))
        p=self.payload();p['items'][1]['batch_record_id']='batch1';cases.append((p,state()))
        p=self.payload();p['items'][0]['qty']=5;cases.append((p,state()))
        p=self.payload();p['items'][0]['batch_record_id']='bad';cases.append((p,state()))
        s=state();s['progress'][0]['remaining_qty']=5;cases.append((self.payload(),s))
        for payload,current in cases:
            sb,q=database()
            with self.subTest(payload=payload,current=current), self.assertRaises(ValueError):
                self.validate(payload,current,(sb,q))
            q.update.assert_not_called()
        with self.assertRaises(ValueError): self.validate(self.payload(),db=database([]))

    def test_confirmation_stale_partial_and_compare_and_swap(self):
        ready=state();ready.update(kit.summarize(PLAN,[issue()]))
        for current,body,ok in [(state(),{'revision':2,'fingerprint':state()['fingerprint']},False),
                (ready,{'revision':1,'fingerprint':ready['fingerprint']},False),
                (ready,{'revision':2,'fingerprint':'stale'},False),
                (ready,{'revision':2,'fingerprint':ready['fingerprint']},True)]:
            sb,q=database()
            with patch.object(kit,'actor',return_value='fixture@example.test'),patch.object(kit,'_sb',return_value=sb),patch.object(kit,'token',return_value='fixture'),patch.object(kit,'view',return_value=current):
                response=self.app.test_client().post(f'/api/erp/ww/kitting/{ORDER}/confirm',json=body)
            self.assertEqual(response.status_code,200 if ok else 400)
            if not ok: q.update.assert_not_called()
            else:
                self.assertEqual(q.update.call_args.args[0]['confirmation']['by'],'fixture@example.test')
                q.is_.assert_called_with('issue_lock','null')

    def test_manual_confirmation_without_outbound_and_invalidates_on_changes(self):
        current=state();sb,q=database()
        with patch.object(kit,'actor',return_value='fixture@example.test'),patch.object(kit,'_sb',return_value=sb),patch.object(kit,'token',return_value='fixture'),patch.object(kit,'view',return_value=current):
            response=self.app.test_client().post(f'/api/erp/ww/kitting/{ORDER}/confirm',json={'revision':2,'fingerprint':current['fingerprint'],'mode':'manual'})
        self.assertEqual(response.status_code,200)
        sb.table.assert_called_once_with('ww_kitting')
        saved=q.update.call_args.args[0]['confirmation']
        self.assertEqual(saved['mode'],'manual')
        self.assertTrue(kit.summarize(PLAN,[],saved)['confirmed'])
        self.assertEqual(kit.summarize(PLAN,[],saved)['progress'][0]['issued_qty'],0)
        self.assertFalse(kit.summarize(PLAN,[issue(4)],saved)['confirmed'])
        self.assertFalse(kit.summarize([{**PLAN[0],'qty':11}],[],saved)['confirmed'])

    def test_manual_confirmation_rejects_empty_revoked_locked_stale_and_conflict(self):
        cases=[]
        s=state();s['plan']=[];cases.append(s)
        s=state();s['order']['status']='作废';cases.append(s)
        s=state();s['issuing']=True;cases.append(s)
        s=state();s['revision']=3;cases.append(s)
        for current in cases+[state()]:
            sb,q=database([] if current==state() else None)
            with patch.object(kit,'actor',return_value='fixture@example.test'),patch.object(kit,'_sb',return_value=sb),patch.object(kit,'token',return_value='fixture'),patch.object(kit,'view',return_value=current):
                response=self.app.test_client().post(f'/api/erp/ww/kitting/{ORDER}/confirm',json={'revision':2,'fingerprint':current['fingerprint'],'mode':'manual'})
            self.assertEqual(response.status_code,400)
            if current!=state(): q.update.assert_not_called()

    def test_plan_cannot_remove_or_reduce_issued_material(self):
        for rows in [[{**PLAN[0],'qty':3}],[{'material_record_id':'mat2','qty':10}]]:
            sb,q=database()
            with patch.object(kit,'actor',return_value='fixture@example.test'),patch.object(kit,'_sb',return_value=sb),patch.object(kit,'token',return_value='fixture'),patch.object(kit,'get_order',return_value=state()['order']),patch.object(kit,'get_plan',return_value={'revision':2}),patch.object(kit,'shipments',return_value=[issue(4)]),patch.object(kit,'material_options',return_value=PLAN+[{'material_record_id':'mat2','name':'Other','material_no':'M2'}]):
                response=self.app.test_client().post(f'/api/erp/ww/kitting/{ORDER}',json={'revision':2,'items':rows})
            self.assertEqual(response.status_code,400);q.update.assert_not_called()

    def test_release_only_owned_lease(self):
        sb,q=database()
        with patch.object(kit,'_sb',return_value=sb):
            kit.release_issue({'ww_order_id':ORDER,'_ww_issue_lock':'fixture-lease'})
        q.eq.assert_any_call('issue_lock','fixture-lease')

    def test_outbound_rejection_precedes_writes_and_releases_on_failure(self):
        app=Flask(__name__);app.register_blueprint(outbound.outbound_bp)
        for reject in [True,False]:
            with ExitStack() as stack:
                stack.enter_context(patch.object(outbound,'_get_token',return_value='fixture'))
                response=Mock();response.json.return_value={'data':{'items':[]}}
                stack.enter_context(patch.object(outbound.requests,'get',return_value=response))
                stack.enter_context(patch.object(outbound,'_get_record',return_value={'fields':{'批次备注':'[入库批号:26092001]','在库数量':10,'物料':['mat1']}}))
                def validate(data,cache,token):
                    if reject: raise ValueError('fixture rejection')
                    data['_ww_issue_lock']='fixture-lease'
                stack.enter_context(patch.object(kit,'validate_issue',side_effect=validate))
                release=stack.enter_context(patch.object(kit,'release_issue'))
                create=stack.enter_context(patch.object(outbound,'_create_record',return_value={'code':1,'msg':'fixture stop'}))
                update=stack.enter_context(patch.object(outbound,'_update_record'))
                stack.enter_context(patch.object(outbound,'_generate_outbound_no',return_value='OUT1'))
                payload={'purpose':'生产','date_ms':1,'supplier_record_id':'factory','ww_order_id':ORDER,
                         '_ww_issue_lock':'untrusted','items':[{'batch_record_id':'batch1','qty':1,'batch_number':'26092001'}]}
                result=app.test_client().post('/api/erp/outbound/submit',json=payload)
                self.assertGreaterEqual(result.status_code,400);update.assert_not_called()
                if reject: create.assert_not_called();release.assert_not_called()
                else:
                    self.assertEqual(release.call_args.args[0]['_ww_issue_lock'],'fixture-lease')
                    self.assertIn('[WW发料待核对]',create.call_args.args[1]['备注'])

if __name__=='__main__': unittest.main()
