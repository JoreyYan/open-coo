"""ERP technical archive ownership, version safety, exact source selection and byte verification."""
from copy import deepcopy
import hashlib
import os
import unittest
from unittest.mock import patch,Mock
from jsonschema import ValidationError
from business import BusinessTools,coo_agent
import techdoc_tools as tools


class TechnicalDocumentTests(unittest.TestCase):
    def setUp(self):
        self.args={'product_code':'ZZ-FIXTURE','zb_code':'ZB-000069','doc_type':'SOP','file_name':'SOP.xlsx','source_message_id':'om_source'}
        self.data=b'original-file-bytes';self.digest=hashlib.sha256(self.data).hexdigest();self.docs=[]
        self.rows=[{'message_id':'om_source','files':[{'file_name':'SOP.xlsx','file_key':'fixture-key','kind':'file'}]}]
        self.dossier={'success':True,'code':'ZZ-FIXTURE','product':{'产品料号':'ZZ-FIXTURE','产品名称':'组合产品'},
                      'bom':{'match':'exact','matched_name':'组合产品'}}
        self.overview={'success':True,'product':'组合产品','product_docs':[],
                       'subitems':[{'zb_code':'ZB-000069','name':'组合加工服务','category':'组合加工','docs':self.docs,'requirements':[{'type':'SOP','state':'missing'}]}]}
        self.patches=[patch('requests.sessions.Session.request',side_effect=AssertionError('External HTTP forbidden')),
            patch.object(tools.erp,'dossier',side_effect=lambda _code:deepcopy(self.dossier)),
            patch.object(tools.erp,'get',side_effect=lambda path,*a,**k:deepcopy(self.overview) if path.endswith('/overview')
                else {'success':True,'doc_types_sub':['SOP','綠料报告'],'doc_types_prod':['整体承认书','其他']}),
            patch.object(tools.feishu,'download',return_value=(self.data,None)),
            patch.object(tools,'digest_of',return_value=self.digest),patch.object(tools.erp,'techdoc_upload',side_effect=self.upload)]
        self.mocks=[p.start() for p in self.patches]
        for p in self.patches:self.addCleanup(p.stop)
        environment=patch.dict(os.environ,{'SUPABASE_URL':'https://storage.example.invalid'})
        environment.start();self.addCleanup(environment.stop)

    def upload(self,fields,filename,data):
        self.assertIs(data,self.data);self.assertEqual(filename,'SOP.xlsx')
        for doc in self.docs:
            if doc['doc_type']==fields['doc_type']:doc['status']='作废'
        doc={**fields,'id':'fixture-document','status':'有效','file_url':'https://storage.example.invalid/storage/v1/object/public/tech-docs/file.xlsx'}
        self.docs.append(doc)
        return {'success':True,'doc':doc}

    def existing(self,title='old.xlsx',rev='A'):
        self.docs.append({'id':'old-document','owner_type':'subitem','owner_key':'ZB-000069','doc_type':'SOP',
                          'title':title,'rev':rev,'status':'有效','file_url':'https://storage.example.invalid/storage/v1/object/public/tech-docs/old.xlsx'})

    def test_first_sop_upload_retains_bytes_owner_actor_and_no_approval_sync(self):
        receipt=tools.attach(self.args,self.rows,'实际请求人')
        self.assertEqual(receipt['state'],'confirmed')
        self.assertEqual(receipt['sha256'],self.digest)
        self.assertEqual(receipt['document']['owner_key'],'ZB-000069')
        fields=self.mocks[-1].call_args.args[0]
        self.assertEqual(fields['uploaded_by'],'实际请求人');self.assertEqual(fields['sync_approval'],'0')
        self.assertEqual(fields['rev'],'')

    def test_fuzzy_product_or_missing_bom_subitem_cannot_upload(self):
        self.dossier['bom']['match']='fuzzy'
        with self.assertRaisesRegex(ValueError,'精确匹配'):tools.attach(self.args,self.rows,'本人')
        self.dossier['bom']['match']='exact'
        with self.assertRaisesRegex(ValueError,'未唯一找到'):tools.attach({**self.args,'zb_code':'ZB-OTHER'},self.rows,'本人')
        self.mocks[-1].assert_not_called()

    def test_product_scope_cannot_use_subitem_only_sop_type(self):
        args={k:v for k,v in self.args.items() if k!='zb_code'}
        with self.assertRaisesRegex(ValueError,'不支持'):tools.attach(args,self.rows,'本人')
        self.mocks[-1].assert_not_called()

    def test_same_title_requires_identical_content_or_an_explicit_new_revision(self):
        self.existing('SOP.xlsx','')
        receipt=tools.attach(self.args,self.rows,'本人')
        self.assertTrue(receipt['already']);self.mocks[-1].assert_not_called()
        self.mocks[-2].return_value='different-digest'
        with self.assertRaisesRegex(ValueError,'内容不同'):tools.attach(self.args,self.rows,'本人')
        self.mocks[-1].assert_not_called()

    def test_replacement_requires_distinct_rev_and_real_change_note(self):
        self.existing()
        for change in [{},{'rev':'A','note':'调整工序'},{'rev':'B'},{'note':'调整工序'}]:
            with self.subTest(change=change),self.assertRaises(ValueError):tools.attach({**self.args,**change},self.rows,'本人')
        self.mocks[3].assert_not_called();self.mocks[-1].assert_not_called()
        receipt=tools.attach({**self.args,'rev':'B','note':'用户指定：新增耐压检测工序'},self.rows,'本人')
        self.assertEqual(receipt['rev'],'B');self.assertEqual(self.docs[0]['status'],'作废')

    def test_full_name_and_source_message_are_both_required(self):
        for change in [{'file_name':'SOP'},{'source_message_id':'om_wrong'}]:
            with self.subTest(change=change),self.assertRaisesRegex(ValueError,'来源消息'):
                tools.attach({**self.args,**change},self.rows,'本人')
        self.mocks[-1].assert_not_called()

    def test_lost_upload_receipt_is_confirmed_by_erp_content_without_resending(self):
        def lost(*args):self.upload(*args);raise TimeoutError('lost after commit')
        self.mocks[-1].side_effect=lost
        receipt=tools.attach(self.args,self.rows,'本人')
        self.assertEqual(receipt['state'],'confirmed');self.assertEqual(self.mocks[-1].call_count,1)

    def test_missing_or_wrong_readback_cannot_claim_confirmed(self):
        self.mocks[-2].return_value='not-the-original'
        with self.assertRaisesRegex(RuntimeError,'未核实'):tools.attach(self.args,self.rows,'本人')
        self.assertIsNone(tools.read(self.args,self.rows)['verification'])

    def test_green_report_date_and_model_identity_override_are_rejected(self):
        with self.assertRaisesRegex(ValueError,'真实报告日期'):tools.attach({**self.args,'doc_type':'綠料报告'},self.rows,'本人')
        business=BusinessTools({'email':'member@example.invalid','name':'同事','roles':[],'surface':'erp','allow_send':False})
        with self.assertRaises(ValidationError):
            business.execute('attach_file_to_technical_documents',{**self.args,'uploaded_by':'someone else'})
        self.mocks[-1].assert_not_called()

    def test_missing_file_verification_configuration_rejects_before_upload(self):
        with patch.dict(os.environ,{'SUPABASE_URL':''}),self.assertRaisesRegex(ValueError,'尚未提交'):
            tools.attach(self.args,self.rows,'本人')
        self.mocks[-1].assert_not_called()

    def test_document_type_lookup_does_not_require_or_download_a_source_file(self):
        self.existing()
        current=tools.read({'product_code':'ZZ-FIXTURE','zb_code':'ZB-000069','doc_type':'SOP'})
        self.assertEqual(current['documents'][0]['rev'],'A')
        self.mocks[3].assert_not_called();self.mocks[-1].assert_not_called()

    def test_storage_readback_does_not_follow_arbitrary_urls_or_redirects(self):
        self.patches[-2].stop()
        with patch.dict(os.environ,{'SUPABASE_URL':'https://storage.example.invalid'}):
            self.assertIsNone(tools.digest_of('https://other.example.invalid/file'))
            self.assertIsNone(tools.digest_of('https://storage.example.invalid/storage/v1/object/public/tech-docs/../other/file'))
            response=Mock(status_code=200);response.iter_content.return_value=[self.data]
            response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
            with patch.object(tools.requests,'get',return_value=response) as get:
                self.assertEqual(tools.digest_of('https://storage.example.invalid/storage/v1/object/public/tech-docs/file.xlsx'),self.digest)
                self.assertFalse(get.call_args.kwargs['allow_redirects'])
