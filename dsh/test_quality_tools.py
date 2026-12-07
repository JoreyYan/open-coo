"""Quality intake preserves reported facts, source scope, and confirmed ERP receipts."""
import unittest
import json
from unittest.mock import patch
from business import BusinessTools, coo_agent
import quality_tools
import identity


class QualityToolsTests(unittest.TestCase):
    def setUp(self):
        review=patch.object(quality_tools,'verify_facts');review.start();self.addCleanup(review.stop)
        self.actor = identity.Actor(email='admin@example.test', name='管理员', roles=frozenset({'admin'}), surface='feishu')
        self.ctx = {'actor':self.actor,'chat_id':'oc_group'}
        self.text = '铁芯破损，PCB会滑动，值很margin。@soai 开一个品质议题'
        self.args = {'source_message_id':'om_original','source_quote':self.text,'product_code':'ZL-TEST','description':'测试产品出现感值余量不足、铁芯破损及PCB固定不良，涉及数量和原因待品质核实。'}
        self.issue = {'id':'issue-id','issue_no':'QI-20261020-001','status':'开启',
            'description':self.text+'\n'+quality_tools.marker('om_original')}

    def test_open_report_keeps_unknown_causes_and_reads_back_before_success(self):
        with patch.object(quality_tools,'source_message',return_value={'text':self.text,'chat_id':'oc_group'}), \
                patch.object(quality_tools,'reports',return_value=[]), \
                patch.object(quality_tools.erp,'task_options',return_value={'products':[{'code':'ZL-TEST','name':'测试产品'}]}), \
                patch.object(quality_tools.erp,'post',return_value={'success':True,'issue_no':self.issue['issue_no']}) as post, \
                patch.object(quality_tools.erp,'quality_issue_by_no',return_value=self.issue):
            result=quality_tools.ensure(self.args,self.ctx)
        self.assertTrue(result['verified']);self.assertFalse(result['reused'])
        body=post.call_args.args[1]
        self.assertNotIn(self.text,body['description']);self.assertEqual(body['source_evidence']['quote'],self.text)
        self.assertIn('待品质核实',body['description']);self.assertEqual(body['material'],'测试产品')
        self.assertNotIn('qty_involved',body)
        self.assertEqual(body['product_code'],'ZL-TEST')

    def test_replay_reuses_same_source_even_when_issue_is_closed(self):
        self.issue['status']='关闭'
        with patch.object(quality_tools,'source_message',return_value={'text':self.text,'chat_id':'oc_group'}), \
                patch.object(quality_tools,'reports',return_value=[self.issue]), \
                patch.object(quality_tools.erp,'post') as post:
            result=quality_tools.ensure(self.args,self.ctx)
        self.assertTrue(result['reused']);post.assert_not_called()

    def test_source_quote_and_explicit_instruction_are_required(self):
        for text,quote in [('铁芯破损','铁芯破损'),(self.text,'已确认根因')]:
            with self.subTest(text=text),patch.object(quality_tools,'source_message',return_value={'text':text}), \
                    patch.object(quality_tools.erp,'post') as post:
                with self.assertRaises(ValueError):quality_tools.ensure({**self.args,'source_quote':quote},self.ctx)
                post.assert_not_called()

    def test_missing_readback_remains_uncertain(self):
        with patch.object(quality_tools,'source_message',return_value={'text':self.text,'chat_id':'oc_group'}), \
                patch.object(quality_tools,'reports',return_value=[]), \
                patch.object(quality_tools.erp,'task_options',return_value={'products':[{'code':'ZL-TEST','name':'测试产品'}]}), \
                patch.object(quality_tools.erp,'post',return_value={'success':True,'issue_no':self.issue['issue_no']}), \
                patch.object(quality_tools.erp,'quality_issue_by_no',return_value=None):
            with self.assertRaisesRegex(ValueError,'尚未核实'):quality_tools.ensure(self.args,self.ctx)

    def test_binding_and_role_reject_unrelated_or_unprivileged_creation(self):
        member=BusinessTools({'email':'member@example.test','name':'同事','roles':[],
            'surface':'feishu','allow_send':False,'chat_id':'oc_group'},source_message='om_original '+self.text)
        with patch.object(quality_tools,'ensure') as ensure:
            self.assertIn('error',member.execute('ensure_quality_issue',self.args));ensure.assert_not_called()
        with self.assertRaisesRegex(ValueError,'入口'):
            member.execute('ensure_quality_issue',{**self.args,'source_message_id':'om_other'})

    def test_existing_image_is_not_uploaded_twice(self):
        args={'issue_no':self.issue['issue_no'],'message_id':'om_photo','resource_key':'img_source'}
        filename='om_photo-img_source.jpg'
        self.issue['files']=[{'title':filename,'file_url':'https://example.test/original'}]
        with patch.object(quality_tools,'source_message',return_value={'files':[{'kind':'image','file_key':'img_source'}]}), \
                patch.object(quality_tools.erp,'quality_issue_by_no',return_value=self.issue), \
                patch.object(quality_tools.erp,'quality_issue_attach') as upload:
            self.assertTrue(quality_tools.attach(args,self.ctx)['verified']);upload.assert_not_called()

    def test_failed_or_capped_query_does_not_authorize_creation(self):
        for value in [{'success':False,'error':'offline'},{'items':[{}]*500}]:
            with patch.object(quality_tools.erp,'get',return_value=value):
                with self.assertRaisesRegex(ValueError,'不能重复开单'):quality_tools.reports()

    def test_chat_copy_and_internal_metadata_are_rejected_as_formal_description(self):
        for value in [self.text,'测试产品磁芯异常。来源消息 om_original 请继续跟进核实。']:
            with self.assertRaises(ValueError):quality_tools.description({**self.args,'description':value})

    def test_attachment_backed_source_is_found_without_inline_ids(self):
        self.assertTrue(quality_tools.source_matches({'description':'正常品质描述',
            'files':[{'source_message_id':'om_original'}]},'om_original'))

    def test_revision_updates_same_report_and_retains_sync_receipts(self):
        args={**self.args,'issue_no':self.issue['issue_no']}
        current={**self.issue,'description':args['description'],'files':[{'source_message_id':'om_original'}]}
        with patch.object(quality_tools,'source_message',return_value={'text':self.text,'chat_id':'oc_group'}), \
                patch.object(quality_tools.erp,'quality_issue_by_no',side_effect=[self.issue,current]), \
                patch.object(quality_tools.erp,'task_options',return_value={'products':[{'code':'ZL-TEST','name':'测试产品'}]}), \
                patch.object(quality_tools.erp,'post',return_value={'success':True,'document_sync':{'verified':True},'notification_sync':{'verified':True}}) as post:
            result=quality_tools.revise(args,self.ctx)
        self.assertTrue(result['verified']);self.assertTrue(result['document_sync']['verified'])
        self.assertTrue(post.call_args.args[0].endswith('/issue-id/revise-description'))
        self.assertEqual(post.call_args.args[1]['expected_description'],self.issue['description'])
        self.assertNotIn('status',post.call_args.args[1])


class FactReviewTests(unittest.TestCase):
    def test_accepted_review_still_requires_grounded_completion_evidence(self):
        claim='已安排快递取回实物'
        for proof in [[],[{'claim':claim,'quote':'已安排快递取回实物'}],
                      [{'claim':claim,'quote':'我们联系一个快递取回'}]]:
            response=unittest.mock.Mock();response.json.return_value={'choices':[{'message':{'content':json.dumps({
                'valid':True,'unsupported_claims':[],'completed_evidence':proof})}}]}
            with self.subTest(proof=proof),patch.object(quality_tools.llm,'_headers',return_value={}), \
                    patch.object(quality_tools.requests,'post',return_value=response):
                with self.assertRaisesRegex(ValueError,'尚未写入ERP'):
                    quality_tools.verify_facts('产品固定不良，'+claim+'。','固定问题，我们联系一个快递取回吧',{})

    def test_completed_report_accepts_exact_source_receipt(self):
        claim='已安排快递取回实物'
        response=unittest.mock.Mock();response.json.return_value={'choices':[{'message':{'content':json.dumps({
            'valid':True,'unsupported_claims':[],'completed_evidence':[{'claim':claim,'quote':'已安排快递取回实物'}]})}}]}
        with patch.object(quality_tools.llm,'_headers',return_value={}),patch.object(quality_tools.requests,'post',return_value=response):
            quality_tools.verify_facts('产品固定不良，'+claim+'。','产品固定不良。已安排快递取回实物。',{})

    def test_proposed_action_cannot_be_written_as_completed(self):
        response=unittest.mock.Mock();response.json.return_value={'choices':[{'message':{'content':json.dumps({
            'valid':False,'unsupported_claims':['拟取回不表示已安排快递']})}}]}
        with patch.object(quality_tools,'source_message',return_value={'text':'拟联系快递取回，开一个品质议题','chat_id':'oc_group'}), \
                patch.object(quality_tools,'reports',return_value=[]),patch.object(quality_tools,'product_fields',return_value={}), \
                patch.object(quality_tools.llm,'_headers',return_value={}), \
                patch.object(quality_tools.requests,'post',return_value=response),patch.object(quality_tools.erp,'post') as write:
            with self.assertRaisesRegex(ValueError,'尚未写入ERP'):
                quality_tools.ensure({'source_message_id':'om_source','source_quote':'拟联系快递取回',
                    'description':'产品存在固定不良，已安排快递取回实物，根因与批次待品质核实。'},
                    {'chat_id':'oc_group','actor':identity.Actor(email='admin@example.test',name='管理员')})
            write.assert_not_called()


if __name__=='__main__':unittest.main()
