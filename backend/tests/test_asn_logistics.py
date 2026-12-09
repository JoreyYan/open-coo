import sys,json,hashlib,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from types import SimpleNamespace
from flask import Flask
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import asn_logistics as m
import supplier_portal_api as portal

class LogisticsTests(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(m.validate({'carrier':' EMS ','tracking_no':'AB123456','revision':0})[:3],('express','ems','AB123456'))
        for d in ({'carrier':'shunfeng','tracking_no':'SF123456'}, {'carrier':'ems','tracking_no':'<script>'}, {'carrier':'https://other','tracking_no':'123456'}, {'carrier':'ems','tracking_no':'123456','revision':True}):
            with self.assertRaises(ValueError):m.validate(d)

    def test_signature_form_and_success(self):
        d={'com':'ems','nu':'AB123456','state':'3','data':[{'time':'2026-10-28 12:00:00','context':'已签收'}]}
        with patch.object(m,'credentials',return_value=('customer','key')),patch.object(m.requests,'post',return_value=Mock(json=lambda:d)) as post:
            out=m.query_provider({'carrier':'ems','tracking_no':'AB123456'})
        self.assertEqual(out['state'],'签收')
        args=post.call_args.kwargs;f=args['data']
        self.assertEqual(f['sign'],hashlib.md5((f['param']+'keycustomer').encode()).hexdigest().upper())
        self.assertEqual(json.loads(f['param'])['num'],'AB123456')
        self.assertFalse(args['allow_redirects'])

    def test_provider_failure_does_not_expose_raw_message(self):
        with patch.object(m,'credentials',return_value=('c','k')),patch.object(m.requests,'post',return_value=Mock(json=lambda:{'result':False,'returnCode':'503','message':'secret'})):
            with self.assertRaisesRegex(ValueError,'授权校验失败'):m.query_provider({'carrier':'ems','tracking_no':'AB123456'})

    def test_wrong_waybill_rejected(self):
        with patch.object(m,'credentials',return_value=('c','k')),patch.object(m.requests,'post',return_value=Mock(json=lambda:{'com':'ems','nu':'WRONG','data':[]})):
            with self.assertRaisesRegex(ValueError,'不匹配'):m.query_provider({'carrier':'ems','tracking_no':'AB123456'})

    def test_timeout(self):
        with patch.object(m,'credentials',return_value=('c','k')),patch.object(m.requests,'post',side_effect=m.requests.Timeout):
            with self.assertRaisesRegex(ValueError,'超时'):m.query_provider({'carrier':'ems','tracking_no':'AB123456'})

    def test_missing_configuration(self):
        with patch.dict(m.os.environ,{'KUAIDI100_KEY':'','KUAIDI100_CUSTOMER':''}):
            with self.assertRaisesRegex(ValueError,'尚未配置'):m.credentials()

    def test_supplier_ownership_filter(self):
        q=Mock();q.select.return_value=q;q.eq.return_value=q;q.execute.return_value=SimpleNamespace(data=[])
        sb=Mock();sb.table.return_value=q
        with patch.object(portal,'_auth_supplier',return_value={'sid':'supplier-a'}),patch.object(portal,'require_role',return_value=None),patch.object(portal,'_sb',return_value=sb):
            with self.assertRaisesRegex(ValueError,'无权'):m.access('00000000-0000-4000-8000-000000000001',True)
        self.assertIn(unittest.mock.call('supplier_record_id','supplier-a'),q.eq.call_args_list)
        sb.rpc.assert_not_called()

    def test_unauthenticated_erp_rejected(self):
        app=Flask(__name__)
        with app.test_request_context('/api/erp/asn/test/logistics'):
            with patch.object(portal,'_sb') as sb:
                _,status=m.read_tracking('00000000-0000-4000-8000-000000000001')
                self.assertEqual(status,401);sb.assert_not_called()

    def test_cached_refresh_never_calls_provider(self):
        app=Flask(__name__);sb=Mock()
        sb.rpc.return_value.execute.return_value=SimpleNamespace(data={'claimed':False,'shipment':{'carrier':'ems','tracking_no':'123456','phone':'secret'},'cache':{'attempted_at':'2026-10-28T00:00:00Z','result':{'state':'在途'}}})
        with app.test_request_context('/refresh',method='POST'),patch.object(m,'access',return_value=(sb,{},None)),patch.object(m,'credentials',return_value=('c','k')),patch.object(m,'query_provider') as provider:
            out=m.refresh_tracking('id').get_json()
            self.assertTrue(out['cached']);self.assertNotIn('phone',out['shipment']);provider.assert_not_called()
            self.assertEqual(out['next_query_at'],'2026-10-28T00:30:00+00:00')

    def test_failure_preserves_prior_trace(self):
        app=Flask(__name__);sb=Mock();q=Mock();q.update.return_value=q;q.eq.return_value=q
        sb.table.return_value=q;q.execute.return_value=SimpleNamespace(data=[{'result':{'state':'在途'},'error':'timeout'}])
        sb.rpc.return_value.execute.return_value=SimpleNamespace(data={'claimed':True,'shipment':{'carrier':'ems','tracking_no':'123456'},'cache':{'key':'ems:123456'}})
        with app.test_request_context('/refresh',method='POST'),patch.object(m,'access',return_value=(sb,{},None)),patch.object(m,'credentials',return_value=('c','k')),patch.object(m,'query_provider',side_effect=ValueError('timeout')):
            out=m.refresh_tracking('id').get_json()
        self.assertEqual(out['result']['state'],'在途');self.assertEqual(q.update.call_args.args[0],{'error':'timeout'})

if __name__=='__main__':unittest.main()
