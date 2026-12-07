"""Existing COO records remain scoped while their execution moves into dsh."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import legacy_tools
from business import coo_agent, identity


class TakeoverTests(unittest.TestCase):
    def request(self, name, args):
        return {'name': name, 'arguments': args, 'principal_id': 'feishu:ou_first',
            'session_id': 'e2e66336-2ef6-408e-9de3-9dce90c196e6',
            'binding': {'email': '', 'name': '同事甲', 'roles': [], 'surface': 'feishu',
                'feishu_open_id': 'ou_first', 'allow_send': False},
            'directory': [{'id': 'feishu:ou_first', 'name': '同事甲', 'email': ''},
                {'id': 'feishu:ou_second', 'name': '同事乙', 'email': ''}]}

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP is forbidden')))
        self.stack.enter_context(patch.object(coo_agent.store, 'ok', return_value=True))

    def test_email_free_inquiry_retains_primary_principals_and_queues_private_delivery(self):
        with patch.object(coo_agent.store, 'inquiry_add', return_value={'thread_no': 'Q-FIXTURE'}) as write:
            result = legacy_tools.run(self.request('ask_colleague', {'to': 'feishu:ou_second', 'question': '何时验证？'}))
            self.assertEqual(write.call_args.args[0].email, 'feishu:ou_first')
            self.assertEqual(write.call_args.args[1], 'feishu:ou_second')
            self.assertEqual(result['_notifications'][0]['user_id'], 'feishu:ou_second')

    def test_answer_checks_the_stored_recipient_before_any_write(self):
        with patch.object(coo_agent.store, 'inquiry_by_no', return_value={
                'to_email': 'feishu:ou_second', 'from_email': 'feishu:ou_first'}), \
                patch.object(coo_agent.store, 'inquiry_answer') as write:
            with self.assertRaises(ValueError):
                legacy_tools.run(self.request('answer_inquiry', {'thread_no': 'Q-FIXTURE', 'answer': '已经验证'}))
            write.assert_not_called()

    def test_unique_verified_login_nickname_and_raw_feishu_id_select_the_same_recipient(self):
        for to in ['aesthus', 'AESTHUS', 'ou_second']:
            request = self.request('ask_colleague', {'to': to, 'question': 'hi'})
            request['directory'][1]['email'] = 'aesthus@example.invalid'
            with patch.object(coo_agent.store, 'inquiry_add', return_value={'thread_no': 'Q-FIXTURE'}) as write:
                result = legacy_tools.run(request)
                self.assertEqual(write.call_args.args[1], 'aesthus@example.invalid')
                self.assertEqual(result['to_id'], 'feishu:ou_second')
        request['arguments']['to'] = 'aesthus'
        request['directory'].append({'id': 'feishu:ou_third', 'name': '同事丙', 'email': 'aesthus@other.invalid'})
        with patch.object(coo_agent.store, 'inquiry_add') as write:
            with self.assertRaises(ValueError): legacy_tools.run(request)
            write.assert_not_called()

    def test_memory_requires_a_persistent_storage_receipt(self):
        with patch.object(coo_agent.store, 'remember', return_value=None):
            with self.assertRaises(RuntimeError):
                legacy_tools.run(self.request('remember', {'text': '公司规则'}))

    def test_group_context_reads_the_exact_quoted_file_and_keeps_continuous_memory(self):
        request = self.request('', {})
        request['binding']['chat_id'] = 'oc_group'
        request['message_context'] = {'chat_type': 'group', 'chat_id': 'oc_group',
                                      'message_id': 'om_request', 'parent_id': 'om_file'}
        parent = {'message_id': 'om_file', 'chat_id': 'oc_group', 'msg_type': 'file',
                  'body': {'content': json.dumps({'file_name': '品质8D.pptx', 'file_key': 'file_fixture'})}}
        response = Mock(json=lambda: {'code': 0, 'data': {'items': [parent]}})
        with patch.object(coo_agent.feishu, '_h', return_value={}), \
                patch('legacy_tools.requests.get', return_value=response), \
                patch.object(coo_agent.store, 'recent_chat', return_value=[]), \
                patch.object(coo_agent.store, 'select', return_value=[]) as private_read, \
                patch.object(coo_agent.store, 'recall', return_value=[]) as private_notes:
            value = legacy_tools.context(request)
            self.assertEqual(value['quoted_message']['files'][0]['file_name'], '品质8D.pptx')
            self.assertIn('inquiries', value)
            self.assertIn('衔接同一人', value['conversation']['guidance'])
            private_read.assert_called()
            private_notes.assert_called()
            parent['chat_id'] = 'oc_other'
            with self.assertRaises(ValueError):
                legacy_tools.context(request)

    def test_routine_model_callback_uses_dsh_and_does_not_start_the_old_clock(self):
        from routine_provider import run
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, 'identities.json').write_text(json.dumps({'users': [
                {'id': 'feishu:ou_first', 'email': '', 'name': '同事甲', 'feishuOpenId': 'ou_first'}]}), encoding='utf-8')
            operation = SimpleNamespace(feishu=SimpleNamespace(), remind=SimpleNamespace(_alias=lambda _value: ''), _state={'last': {}})
            def morning():
                self.assertEqual(operation.remind._email_of('同事甲'), 'feishu:ou_first')
                self.assertEqual(operation.remind._email_of(''), '')
                self.assertTrue(operation.remind.is_internal('feishu:ou_first'))
                self.assertEqual(operation.remind._resolve('feishu:ou_first'), 'ou_first')
                return coo_agent.llm.complete_text('请生成稿件', max_tokens=100)
            operation.job_morning = morning
            for name in ['job_evening', 'job_watch', 'job_poll']:
                setattr(operation, name, Mock())
            response = Mock(json=lambda: {'success': True, 'text': '稿件'})
            with patch.dict(os.environ, {'SOAI_DSH_STATE': temp, 'SOAI_DSH_IDENTITIES': str(Path(temp) / 'identities.json'), 'SOAI_INTERNAL_KEY': 'fixture-secret',
                    'SOAI_RUNTIME_BASE': 'http://127.0.0.1:18767', 'SOAI_TRANSPORT_BASE': 'http://127.0.0.1:18888'}), \
                    patch.dict('sys.modules', {'app': operation}), patch('routine_provider.requests.post', return_value=response) as post, \
                    patch.object(identity, '_directory'), patch.object(coo_agent.llm, 'complete_text'), \
                    patch.object(coo_agent.llm, 'chat_with_tools'):
                result = run({'job_id': 'durable-job', 'action': 'morning'})
                self.assertTrue(result['success'])
                self.assertEqual(post.call_args.args[0], 'http://127.0.0.1:18767/routine-completion')
                self.assertEqual(post.call_args.kwargs['json']['job_id'], 'durable-job')

    def test_real_http_transport_disables_old_scheduler_and_delegates_existing_routes(self):
        script = '''
import os
from unittest.mock import patch
with patch('threading.Thread.start'):
    import transport
assert transport.legacy._sched is None
client = transport.app.test_client()
directory_status={'fresh':False,'failure':{'source':'erp_roles','kind':'Timeout'}}
with patch.object(transport.transport, 'directory', side_effect=RuntimeError('private source response')), \
     patch.object(transport.transport, 'directory_health', return_value=directory_status), \
     patch.object(transport.transport, 'call') as runtime:
    response=client.get('/')
    assert response.status_code==503
    assert response.json['directory']==directory_status
    assert 'private source response' not in response.text
    runtime.assert_not_called()
with patch.object(transport.transport, 'directory', return_value=[]), \
     patch.object(transport.transport, 'directory_health', return_value={'fresh':True}), \
     patch.object(transport.transport, 'call', return_value={'ok':True}):
    response=client.get('/')
    assert response.status_code==200 and response.json['directory']['fresh'] is True
assert client.post('/chat', json={'text':'hello'}).status_code == 403
assert client.post('/internal/dsh/routine-delivery', json={}).status_code == 403
assert client.post('/internal/dsh/groups', json={}).status_code == 403
assert client.post('/internal/dsh/group-message', json={}).status_code == 403
assert client.get('/work/accounts').status_code == 403
headers={'X-COO-Key':'fixture-service-key','X-Actor-Surface':'erp','X-Actor-Email':'login@example.invalid'}
person={'id':'feishu:ou_member','email':'login@example.invalid','emails':['login@example.invalid','alias@example.invalid']}
with patch.object(transport.transport, 'user', return_value=person) as user:
    response=client.get('/work/accounts?email=other@example.invalid',headers=headers)
    assert response.status_code == 200
    assert set(response.json['accounts']) == {'feishu:ou_member','login@example.invalid','alias@example.invalid'}
    user.assert_called_once_with('login@example.invalid')
with patch.object(transport.transport, 'user', side_effect=ValueError('Not linked')):
    response=client.get('/work/accounts',headers=headers)
    assert response.json['accounts'] == ['login@example.invalid']
    assert response.json['identity_linked'] is False
with patch.object(transport.transport, 'routine', return_value={'success':True}) as routine:
    response=client.get('/remind', headers={'X-COO-Key':'fixture-service-key'})
    assert response.status_code == 200
    assert routine.call_args.args[0] == 'remind'
    assert routine.call_args.args[1]['dry'] is True
    response=client.post('/evening?dry=1', headers={'X-COO-Key':'fixture-service-key'})
    assert routine.call_args.args[0] == 'evening-dispatch'
    assert routine.call_args.args[1]['dry'] is True
assert transport.legacy._sched is None
'''
        with tempfile.TemporaryDirectory() as temp:
            env = {k:v for k,v in os.environ.items() if not k.startswith(('COO_', 'FEISHU_', 'SUPABASE_'))}
            env.update({'SOAI_DSH_STATE': temp, 'SOAI_INTERNAL_KEY': 'fixture-process-key',
                'COO_KEY': 'fixture-service-key', 'COO_SCHED': '1', 'COO_INGEST': '1'})
            result = subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).parent,
                env=env, capture_output=True, encoding='utf-8', timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
