import sys
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from types import SimpleNamespace
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from batch_number import validate_number, read_number, receipt_number, with_number, prepare_inbound, check_outbound
import inbound_api
import outbound_api
from contextlib import ExitStack

class BatchNumberTests(unittest.TestCase):
    def test_historical_receipt_fallback_and_explicit_priority(self):
        self.assertEqual(receipt_number('20260209-012', ''), '20260209-012')
        self.assertEqual(receipt_number('20260921-187', '[入库批号:26092101]'), '26092101')
        self.assertEqual(receipt_number('ERP-20260101-001', ''), 'ERP-20260101-001')

    def test_historical_outbound_exact_match_and_persistence(self):
        number=check_outbound({'batch_number':'20260209-012'},'20260209-012',True)
        self.assertEqual(read_number(with_number('original note',number,allow_stored=True)),number)
        with self.assertRaises(ValueError): check_outbound({'batch_number':'20260209-013'},number,True)
        with self.assertRaises(ValueError): check_outbound({'batch_number':number},'',True)
        with self.assertRaises(ValueError): prepare_inbound({'batch_number':number})
        with self.assertRaises(ValueError): with_number('', '[forged]', allow_stored=True)

    def test_historical_receipt_passes_authoritative_outbound_preflight(self):
        app=Flask(__name__);app.register_blueprint(outbound_api.outbound_bp)
        with ExitStack() as stack:
            stack.enter_context(patch.object(outbound_api,'_get_token',return_value='fixture'))
            response=Mock();response.json.return_value={'data':{'items':[]}}
            stack.enter_context(patch.object(outbound_api.requests,'get',return_value=response))
            stack.enter_context(patch.object(outbound_api,'_get_record',return_value={'fields':{'库存编码':'20260209-012','在库数量':439,'物料':['fixture-material']}}))
            stack.enter_context(patch.object(outbound_api,'_generate_outbound_no',return_value='fixture-order'))
            create=stack.enter_context(patch.object(outbound_api,'_create_record',return_value={'code':1,'msg':'stop before any writes'}))
            update=stack.enter_context(patch.object(outbound_api,'_update_record'))
            app.test_client().post('/api/erp/outbound/submit',json={'purpose':'生产','date_ms':1,
                'supplier_record_id':'fixture','items':[{'batch_record_id':'fixture','qty':338,'batch_number':'20260209-012'}]})
            create.assert_called_once();update.assert_not_called()

    def test_feishu_create_payload_preserves_number(self):
        app=Flask(__name__);app.register_blueprint(inbound_api.inbound_bp)
        with ExitStack() as stack:
            # Exercise stock field projection after the separately tested IQC receiving gate.
            stack.enter_context(app.test_request_context())
            stack.enter_context(patch.object(inbound_api,'_get_token',return_value='fixture'))
            stack.enter_context(patch.object(inbound_api,'_ensure_batch_number_unused'))
            stack.enter_context(patch.object(inbound_api,'_get_record',return_value={'fields':{'数量':10}}))
            stack.enter_context(patch.object(inbound_api,'_list_records',return_value=[]))
            create=stack.enter_context(patch.object(inbound_api,'_create_record',return_value={'code':1,'msg':'stop fixture before any writes'}))
            inbound_api._submit_inbound_stock(data={'purchase_order_id':'fixture-po','qty':1,
                'batch_number':'26092001','batch_remark':'receipt note','remark':'other note','iqc_files':['fixture.pdf']})
            fields=create.call_args.args[1]
            self.assertEqual(read_number(fields['批次备注']),'26092001')
            self.assertEqual(read_number(fields['备注']),'26092001')
            self.assertNotIn('库存编码',fields)

    def test_outbound_mismatch_stops_all_writes(self):
        app=Flask(__name__);app.register_blueprint(outbound_api.outbound_bp)
        with ExitStack() as stack:
            stack.enter_context(patch.object(outbound_api,'_get_token',return_value='fixture'))
            response=Mock();response.json.return_value={'data':{'items':[]}}
            stack.enter_context(patch.object(outbound_api.requests,'get',return_value=response))
            stack.enter_context(patch.object(outbound_api,'_get_record',return_value={'fields':{'批次备注':'[入库批号:26092001]','在库数量':10}}))
            create=stack.enter_context(patch.object(outbound_api,'_create_record'))
            update=stack.enter_context(patch.object(outbound_api,'_update_record'))
            response=app.test_client().post('/api/erp/outbound/submit',json={'purpose':'生产','date_ms':1,
                'supplier_record_id':'fixture','receiver':'fixture','items':[{'batch_record_id':'fixture','qty':1,'batch_number':'26092002'}]})
            self.assertEqual(response.status_code,400)
            self.assertIn('不一致',response.get_json()['preflight_errors'][0]['error'])
            create.assert_not_called();update.assert_not_called()

    def test_outbound_template_contains_receipt_number(self):
        from jinja2 import Environment, FileSystemLoader
        env=Environment(loader=FileSystemLoader(str(Path(inbound_api.__file__).parent/'templates')))
        html=env.get_template('outbound_slip.html').render(items=[{'batch_code':'AUTO-1','batch_number':'26092001','qty':1}])
        self.assertIn('26092001',html)
        self.assertIn('AUTO-1',html)

    def test_format_and_calendar(self):
        for number in ['26091901','26091999','24022901','00022901']:
            self.assertEqual(validate_number(' '+number+' '),number)
        for bad in ['', '26091900','260919100','2609191','26133201','26022901','26043101','abcdef01','２６０９１９０１',12345678]:
            with self.subTest(bad=bad), self.assertRaises(ValueError): validate_number(bad)

    def test_persistence_both_storage_paths(self):
        data={'batch_number':'26091901','batch_remark':'旧备注','remark':'检验记录'}
        prepare_inbound(data)
        self.assertEqual(read_number(data['batch_remark']), '26091901')
        self.assertEqual(read_number(data['remark']), '26091901')
        self.assertIn('旧备注',data['batch_remark'])
        text=with_number('很长的备注'*200,'26091901')
        self.assertEqual(read_number(('[ERP自有批次] '+text)[:300]),'26091901')
        self.assertEqual(with_number(text,'26091902').count('[入库批号:'),1)

    def test_outbound_known_and_legacy(self):
        self.assertEqual(check_outbound({'batch_number':'26091901'},'26091901',True),'26091901')
        self.assertEqual(check_outbound({'batch_number':'26091902'},'',True),'26091902')
        with self.assertRaises(ValueError): check_outbound({'batch_number':'26091902'},'26091901',True)
        with self.assertRaises(ValueError): check_outbound({},'',True)
        self.assertEqual(check_outbound({},'',False),'')

    def test_missing_number_stops_normal_and_iqc_rework_before_write(self):
        app=Flask(__name__);app.register_blueprint(inbound_api.inbound_bp)
        with patch.object(inbound_api,'_get_token',return_value='fixture'), patch.object(inbound_api,'_create_record') as write:
            for url,payload in [('/api/erp/inbound/submit',{'purchase_order_id':'p','qty':1}),('/api/erp/inbound/rework',{'zb_code':'ZB-1','qty':1})]:
                response=app.test_client().post(url,json=payload)
                self.assertEqual(response.status_code,400)
            write.assert_not_called()

    def test_duplicate_feishu_and_read_failure_fail_closed(self):
        response=Mock()
        response.json.return_value={'code':0,'data':{'items':[{'fields':{'批次备注':'[已撤销] [入库批号:26091901]'}}]}}
        with patch.object(inbound_api.requests,'get',return_value=response):
            with self.assertRaises(ValueError): inbound_api._ensure_batch_number_unused('26091901','fixture')
        response.json.return_value={'code':999,'msg':'denied'}
        with patch.object(inbound_api.requests,'get',return_value=response):
            with self.assertRaises(RuntimeError): inbound_api._ensure_batch_number_unused('26091901','fixture')

    def test_duplicate_erp(self):
        response=Mock();response.json.return_value={'code':0,'data':{'items':[]}}
        sb=Mock();sb.table.return_value.select.return_value.ilike.return_value.limit.return_value.execute.return_value=SimpleNamespace(data=[{'src_key':'fixture'}])
        module=SimpleNamespace(SupabaseManager=lambda:SimpleNamespace(client=sb))
        with patch.object(inbound_api.requests,'get',return_value=response),patch.dict(sys.modules,{'infrastructure.supabase_client':module}):
            with self.assertRaises(ValueError): inbound_api._ensure_batch_number_unused('26091901','fixture')

if __name__=='__main__': unittest.main()
