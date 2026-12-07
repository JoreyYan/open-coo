"""Mutation evidence and exact quality-issue attachment reads, without external requests."""
import unittest
from unittest.mock import Mock, patch
import requests
import worker
from business import BusinessTools, coo_agent


class WriteOutcomeTests(unittest.TestCase):
    def test_model_fact_review_is_read_only_when_it_rejects_a_draft(self):
        def review(_request):
            requests.post(coo_agent.llm.BASE+'/chat/completions')
            raise ValueError('Unverified completion claim')
        with patch('worker.run',side_effect=review),patch('requests.sessions.Session.request',return_value=Mock()):
            value=worker.execute({'operation':'execute'})
        self.assertEqual(value['effect_state'],'not_started')

    def test_policy_rejection_without_mutation_is_not_an_unknown_write(self):
        with patch('worker.run', return_value={'error':'入口拒绝'}), \
                patch('requests.sessions.Session.request', side_effect=AssertionError('No HTTP expected')):
            value=worker.execute({'operation':'execute'})
        self.assertEqual(value['effect_state'],'not_started')

    def test_read_failures_and_token_requests_do_not_count_as_business_writes(self):
        def operation(_request):
            requests.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal')
            requests.get('https://example.invalid/read')
            raise RuntimeError('File unavailable')
        with patch('worker.run',side_effect=operation), patch('requests.sessions.Session.request',return_value=Mock()):
            value=worker.execute({'operation':'execute'})
        self.assertEqual(value['effect_state'],'not_started')

    def test_lost_write_response_remains_unknown(self):
        with patch('worker.run',side_effect=lambda _r:requests.post('https://example.invalid/write')), \
                patch('requests.sessions.Session.request',side_effect=TimeoutError('Response lost')):
            value=worker.execute({'operation':'execute'})
        self.assertEqual(value['effect_state'],'unknown')

    def test_quality_issue_failing_before_its_row_is_written_does_not_pause_other_writes(self):
        base=coo_agent.erp.BASE
        def reply(status,body):
            response=Mock(status_code=status,url=base+'/api/erp/quality-issues/create')
            response.json.return_value=body
            return response
        for status,body,expected in (
                (500,{'success':False,'error':'保存群内原始反馈失败：RuntimeError: x','effect_state':'not_started'},'not_started'),
                (400,{'success':False,'error':'缺少原消息编号','effect_state':'not_started'},'not_started'),
                (500,{'success':False,'error':'写入品质议题表失败：RuntimeError: x','effect_state':'unknown'},'unknown'),
                (500,{'success':False,'error':'旧版ERP没有说明是否已写入'},'unknown'),
                (502,{'success':False,'effect_state':'not_started'},'unknown')):
            with self.subTest(status=status,body=body):
                def operation(_request):
                    result=requests.post(base+'/api/erp/quality-issues/create',json={})
                    raise ValueError('ERP开单失败：'+str(result.json().get('error')))
                with patch('worker.run',side_effect=operation), \
                        patch('requests.sessions.Session.request',return_value=reply(status,body)):
                    value=worker.execute({'operation':'execute'})
                self.assertEqual(value['effect_state'],expected)

    def test_exact_issue_read_exposes_current_files_even_when_closed(self):
        tools=BusinessTools({'email':'member@example.invalid','name':'同事','roles':[], 'surface':'erp','allow_send':False})
        issue={'id':'11111111-2222-3333-4444-555555555555','issue_no':'QI-1','status':'关闭',
               'files':[{'title':'report.pptx','file_url':'https://example.invalid/report'}]}
        with patch.object(coo_agent.erp,'quality_issue_by_no',return_value=issue):
            value=tools.execute('get_quality_issue',{'issue_no':'QI-1'})
            self.assertEqual(value['files'],issue['files'])
            self.assertEqual(value['status'],'关闭')
            issue.pop('files')
            self.assertIn('error',tools.execute('get_quality_issue',{'issue_no':'QI-1'}))

    def test_subitem_receipt_post_is_a_fixed_read_not_an_unknown_mutation(self):
        def operation(_request):
            requests.post(coo_agent.erp.BASE+'/api/erp/ai/subitem-applications/receipt', json={'specification': '长规格'})
            raise RuntimeError('read unavailable')
        with patch('worker.run', side_effect=operation), patch('requests.sessions.Session.request', return_value=Mock()):
            value = worker.execute({'operation': 'execute', 'name': 'get_subitem_application'})
        self.assertEqual(value['effect_state'], 'not_started')

    def test_subitem_candidate_conflict_keeps_structured_details_and_rejects_effect(self):
        import subitem_tools
        base = coo_agent.erp.BASE
        body = {'success': False, 'error': '核对近似旧料', 'effect_state': 'not_started',
                'requires_duplicate_review': True, 'candidates': [{'candidate_id': 'application:old'}]}
        response = Mock(status_code=409, url=base+'/api/erp/ai/subitem-applications')
        response.json.return_value = body
        def operation(_request):
            requests.post(base+'/api/erp/ai/subitem-applications', json={})
            raise subitem_tools.SubitemProblem(body)
        with patch('worker.run', side_effect=operation), patch('requests.sessions.Session.request', return_value=response):
            value = worker.execute({'operation': 'execute', 'name': 'submit_subitem_application'})
        self.assertEqual(value['effect_state'], 'not_started')
        self.assertEqual(value['details']['candidates'][0]['candidate_id'], 'application:old')
