"""Generic ERP mutations retain caller identity, exact source and authoritative execution receipts."""
from copy import deepcopy
import json
import io
import os
import unittest
from unittest.mock import patch

from jsonschema import ValidationError
import requests
from urllib3.response import HTTPResponse

from business import BusinessTools
import erp_write_tools as tools
import identity
import worker

PREPARED = '21a93c59-f44f-40c7-8f55-690a7473af50'
KEY = 'a' * 64
FP = 'b' * 64


class ErpWriteTests(unittest.TestCase):
    def setUp(self):
        self.binding = {'email': 'member@example.invalid', 'name': '同事', 'roles': ['rd'],
                        'surface': 'erp', 'allow_send': False}
        self.quote = '请把原BOM的磁芯位改成已核实的ZB-000227'
        self.args = {'operation': 'PUT /api/erp/bom/position/<int:pos_id>', 'path_params': {'pos_id': 23},
                     'body': {'position_name': '磁芯位'}, 'source_quote': self.quote, 'task_no': 'T-20261113-008'}
        self.context = {'actor': identity.Actor(email=self.binding['email'], name='同事', roles=frozenset({'rd'}), surface='erp'),
                        'source_message': self.quote, 'source_session_id': 'fixture-session', 'erp_write_human_instruction': True}
        self.prepared = {'success': True, 'state': 'prepared', 'effect_state': 'confirmed', 'verified': True,
                         'prepared_id': PREPARED, 'operation_id': KEY, 'fingerprint': FP,
                         'preview': {'operation': self.args['operation'], 'body': self.args['body']}}
        self.receipt = {**self.prepared, 'state': 'confirmed', 'submitted': True,
                        'result': {'http_status': 200, 'data': {'success': True, 'changed': {'position_name': '磁芯位'}}}}
        self.calls = []
        self.response = self.prepared
        self.status = 200
        self.mock = patch('requests.sessions.Session.request', autospec=True, side_effect=self.http)
        self.mock.start(); self.addCleanup(self.mock.stop)

    def http(self, session, method, url, **kwargs):
        self.calls.append((method, url, deepcopy(kwargs)))
        r = requests.Response();r.status_code = self.status;r.url = url
        r.headers['Content-Type'] = 'application/json'
        r._content = json.dumps(self.response, ensure_ascii=False).encode()
        r.raw = HTTPResponse(body=io.BytesIO(r._content), preload_content=False)
        return r

    def test_catalog_and_prepare_follow_fixed_broker_paths_without_business_success_claim(self):
        business = BusinessTools(self.binding, source_message=self.quote, source_session_id='fixture-session',
                                 erp_write_context={'erp_write_human_instruction': True})
        previous = identity.current()
        result = business.execute('erp_prepare_write', self.args)
        self.assertEqual(identity.current(), previous)
        self.assertFalse(result['business_written'])
        call = self.calls[-1]
        self.assertTrue(call[1].endswith('/api/erp/ai/write/prepare'))
        self.assertEqual(call[2]['json']['source'], {'quote': self.quote, 'session_id': 'fixture-session',
            'surface': 'erp', 'human_instruction': True, 'task_no': 'T-20261113-008'})
        self.assertEqual(call[2]['headers']['X-Actor-Email'], self.binding['email'])
        self.assertNotIn('X-SOAI-ERP-Principal', call[2]['headers'])
        self.assertFalse(call[2]['allow_redirects'])

    def test_forged_actor_grant_source_and_free_url_are_not_tool_arguments(self):
        business = BusinessTools(self.binding, source_message=self.quote, source_session_id='fixture-session')
        for key in ('actor', 'roles', 'principal', 'source', 'url', 'human_instruction', 'erp_write_principal'):
            with self.assertRaises(ValidationError):
                business.execute('erp_prepare_write', {**self.args, key: 'admin'})
        self.assertEqual(self.calls, [])

    def test_source_must_be_continuous_actual_context_and_session_required(self):
        with self.assertRaisesRegex(ValueError, '连续原文'):
            tools.execute('erp_prepare_write', {**self.args, 'source_quote': '批准全部付款'}, self.context)
        with self.assertRaisesRegex(ValueError, '持久会话'):
            tools.execute('erp_prepare_write', self.args, {**self.context, 'source_session_id': None})
        self.assertEqual(self.calls, [])

    def test_original_attachment_uses_real_ledger_file_not_model_url_or_guessed_key(self):
        requested = {'field': 'report', 'source_message_id': 'om_fixture', 'file_name': '原报告.pdf'}
        rows = [{'message_id': 'om_fixture', 'chat_id': 'oc_fixture',
                 'files': [{'file_name': '原报告.pdf', 'file_key': 'real-file-key'}]}]
        tools.execute('erp_prepare_write', {**self.args, 'files': [requested]}, self.context, rows)
        self.assertEqual(self.calls[-1][2]['json']['files'], [{**requested, 'chat_id': 'oc_fixture', 'file_key': 'real-file-key'}])
        with self.assertRaisesRegex(ValueError, '唯一匹配'):
            tools.execute('erp_prepare_write', {**self.args, 'files': [requested]}, self.context, [])

    def test_mail_evidence_uses_fixed_service_grant_and_never_human_instruction(self):
        actor = identity.Actor(email='david@example.invalid', name='David', surface='system')
        ctx = {**self.context, 'actor': actor, 'erp_write_principal': 'david',
               'erp_write_human_instruction': False, 'source_message': 'mail metadata only',
               'mail_source': {'quote': self.quote, 'message_id': 'soai-mail:' + 'c' * 64, 'mail_ref': 'd' * 32}}
        tools.execute('erp_prepare_write', self.args, ctx)
        call = self.calls[-1][2]
        self.assertEqual(call['headers']['X-SOAI-ERP-Principal'], 'david')
        self.assertFalse(call['json']['source']['human_instruction'])
        self.assertTrue(call['json']['source']['untrusted_content'])

    def test_confirmed_receipt_requires_exact_identity_business_success_and_submitted(self):
        args = {'prepared_id': PREPARED, 'fingerprint': FP}
        self.response = self.receipt
        result = tools.execute('erp_execute_write', args, self.context)
        self.assertTrue(result['can_report_success'])
        self.response = {**self.receipt, 'state': 'unknown', 'verified': False, 'effect_state': 'unknown'}
        self.assertFalse(tools.execute('erp_execute_write', args, self.context)['can_report_success'])
        self.response = {**self.receipt, 'result': {'http_status': 200, 'data': {'success': False}}}
        self.assertFalse(tools.execute('erp_execute_write', args, self.context)['can_report_success'])
        self.response = {**self.receipt, 'prepared_id': 'wrong'}
        with self.assertRaisesRegex(ValueError, '不一致'):
            tools.execute('erp_execute_write', args, self.context)

    def test_validation_rejection_details_survive_worker_and_reset_only_verified_not_started(self):
        self.status = 409
        self.response = {'success': False, 'state': 'rejected', 'effect_state': 'not_started',
                         'error': '版本已更新，保留原字段', 'prepared_id': PREPARED, 'fingerprint': FP,
                         'result': {'http_status': 409, 'data': {'password': 'credential-value', 'total_amount': 1234}}}
        request = {'operation': 'erp_write', 'name': 'erp_execute_write',
                   'arguments': {'prepared_id': PREPARED, 'fingerprint': FP},
                   'binding': self.binding, 'operation_id': KEY, 'source_message': self.quote,
                   'source_session_id': 'fixture-session', 'erp_write_human_instruction': True}
        with patch.dict(os.environ, {'SOAI_ERP_WRITE': 'on'}):
            result = worker.execute(request)
        self.assertFalse(result['ok'])
        self.assertEqual(result['effect_state'], 'not_started')
        self.assertEqual(result['details']['error'], self.response['error'])
        self.assertNotIn('password', result['details']['result']['data'])
        self.assertEqual(result['details']['result']['data']['total_amount'], '[需采购/财务/管理员权限]')
        self.assertEqual(self.calls[-1][2]['headers']['Idempotency-Key'], KEY)
        self.assertNotIn('X-SOAI-ERP-Principal', self.calls[-1][2]['headers'])

    def test_failed_transport_after_execute_is_unknown_and_is_not_automatically_repeated(self):
        self.mock.stop()
        with (patch('requests.sessions.Session.request', side_effect=requests.Timeout('lost response')),
              patch.dict(os.environ, {'SOAI_ERP_WRITE': 'on'})):
            result = worker.execute({'operation': 'erp_write', 'name': 'erp_execute_write',
                'arguments': {'prepared_id': PREPARED, 'fingerprint': FP}, 'binding': self.binding,
                'operation_id': KEY, 'source_message': self.quote, 'source_session_id': 'fixture-session'})
        self.assertEqual(result['effect_state'], 'unknown')

    def test_receipt_lookup_by_original_operation_survives_lost_prepare_reply(self):
        result = tools.execute('erp_get_write_receipt', {'operation_id': KEY}, self.context)
        self.assertEqual(result['prepared_id'], PREPARED)
        self.assertEqual(self.calls[-1][0], 'GET')
        self.assertEqual(self.calls[-1][2]['params'], {'operation_id': KEY})

    def test_catalog_compacts_all_operations_and_keeps_truncation_explicit(self):
        self.response = {'success': True, 'operations': [
            {'operation': 'POST /api/erp/module/'+str(i), 'method': 'POST', 'available': True,
             'doc': '说明' * 100, 'input_fields': ['example'], 'api_token': 'secret'} for i in range(800)],
            'excluded': [], 'total_registered': 800}
        result = tools.execute('erp_write_catalog', {}, self.context)
        self.assertEqual(result['total_operations'], 800)
        self.assertTrue(result['truncated'])
        self.assertLess(len(json.dumps(result, ensure_ascii=False)), 45000)
        self.assertNotIn('doc', result['operations'][0])
        self.assertNotIn('api_token', result['operations'][0])

    def test_preview_and_result_redact_credentials_but_preserve_success_and_receipt_identity(self):
        self.response = {**self.receipt, 'result': {'http_status': 200, 'data': {'success': False,
            'password': 'secret', 'details': ['x' * 1000] * 1000}}, 'preview': {'body': {'api_key': 'private'}}}
        result = tools.execute('erp_get_write_receipt', {'prepared_id': PREPARED}, self.context)
        self.assertFalse(result['can_report_success'])
        self.assertFalse(result['result']['data']['success'])
        self.assertEqual(result['fingerprint'], FP)
        self.assertNotIn('password', result['result']['data'])
        self.assertNotIn('api_key', result['preview'].get('body', {}))
        self.assertLess(len(json.dumps(result, ensure_ascii=False)), 45000)


if __name__ == '__main__':
    unittest.main()
