"""David aliases and leased communication use fictional people and mocked Feishu delivery."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import requests

from david_identity import addresses_david, autonomy_enabled
from production import Transport, configuration


class DavidNamesTests(unittest.TestCase):
    def test_direct_names_are_case_insensitive_but_do_not_match_people_or_addresses(self):
        for text in ('大飞，查一下这张采购单', '张大飞帮我核对', 'David, please check', 'David Zhang，请核对',
                     'DAVID.ZHANG 请核对', '请 @David 帮忙', '@大飞请看附件'):
            with self.subTest(text=text):
                self.assertTrue(addresses_david(text))
        for text in ('今天David已经收到资料', 'Davidson 已回复', 'david.zhang@example.invalid',
                     '@david.zhang@example.invalid', '供应商回复大飞明天发货', None):
            with self.subTest(text=text):
                self.assertFalse(addresses_david(text))

    def test_current_bot_display_name_is_a_salutation(self):
        self.assertTrue(addresses_david('张大飞COO，请查单', '张大飞COO'))

    def test_standing_grant_is_explicit_and_malformed_configuration_stops_startup(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(autonomy_enabled())
            self.assertFalse(configuration(Path(tempfile.gettempdir()), 8080)['davidAutonomy'])
        with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'ON'}, clear=True):
            self.assertTrue(configuration(Path(tempfile.gettempdir()), 8080)['davidAutonomy'])
        for value in ('true', 'yes', '', 'maybe'):
            with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': value}, clear=True):
                with self.assertRaises(ValueError):
                    configuration(Path(tempfile.gettempdir()), 8080)


class DavidCommunicationTests(unittest.TestCase):
    def setUp(self):
        guard = patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP is forbidden'))
        guard.start()
        self.addCleanup(guard.stop)
        enabled = patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'on'})
        enabled.start()
        self.addCleanup(enabled.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.transport = Transport(self.temp.name, 'fixture-process-secret')
        self.user = {'id': 'feishu:ou_member', 'email': '', 'name': '同事', 'active': True,
                     'feishuOpenId': 'ou_member'}
        self.recipient = {'id': 'feishu:ou_colleague', 'email': 'colleague@example.invalid',
                          'name': '实际责任人', 'active': True, 'feishuOpenId': 'ou_colleague'}
        self.write_directory([self.user, self.recipient])
        self.job_id = '12345678-1234-1234-1234-123456789abc'
        self.job = {'id': self.job_id, 'user_id': self.user['id'], 'state': 'running',
                    'source': 'feishu', 'event_id': 'om_request', 'lease_until': time.time()*1000+60000}
        self.call = patch.object(self.transport, 'call', side_effect=lambda *_a, **_k: self.job)
        self.call_mock = self.call.start()
        self.addCleanup(self.call.stop)
        self.headers = patch('production.feishu._h', return_value={})
        self.headers.start()
        self.addCleanup(self.headers.stop)
        self.post = patch('production.requests.post', return_value=Mock(json=lambda: {
            'code': 0, 'data': {'message_id': 'om_delivered'}}))
        self.post_mock = self.post.start()
        self.addCleanup(self.post.stop)

    def tearDown(self):
        self.transport.db.close()
        self.temp.cleanup()

    def write_directory(self, users):
        Path(self.temp.name, 'identities.json').write_text(json.dumps({
            'updated_at': time.time()*1000, 'users': users}), encoding='utf-8')
        self.transport.last_refresh = time.time()

    def request(self, **changes):
        return {'job_id': self.job_id, 'user_id': self.job['user_id'], 'channel': 'dm',
                'recipient_id': self.recipient['id'], 'text': '请核实采购交期并回复。', **changes}

    def test_human_job_can_initiate_dm_without_an_extra_human_instruction(self):
        self.assertEqual(self.transport.communicate('leased-dm', self.request()), 'om_delivered')
        self.call_mock.assert_called_once_with('GET', '/communication-jobs/'+self.job_id)
        self.assertEqual(self.post_mock.call_args.kwargs['json']['receive_id'], 'ou_colleague')
        row = self.transport.db.execute('SELECT * FROM sends').fetchone()
        self.assertEqual((row['autonomy_grant'], row['communication_job_id']), ('david-v1', self.job_id))

    def test_dm_receipt_keeps_real_chat_and_internal_recipient_across_retry(self):
        self.post_mock.return_value = Mock(json=lambda: {
            'code': 0, 'data': {'message_id': 'om_delivered', 'chat_id': 'oc_private'}})
        for _ in range(2):
            mid = self.transport.communicate('dm-receipt', self.request())
            result = self.transport.communication_receipt('dm-receipt', self.request(), mid)
            self.assertEqual(result, {'success': True, 'channel': 'dm', 'message_id': 'om_delivered',
                                     'chat_id': 'oc_private', 'recipient_id': self.recipient['id'],
                                     'conversation_verified': True})
        self.post_mock.assert_called_once()

    def test_old_dm_receipt_recovers_exact_message_with_get_without_resending(self):
        mid = self.transport.communicate('old-dm', self.request())
        reply = Mock(json=lambda: {'code': 0, 'data': {'items': [
            {'message_id': mid, 'chat_id': 'oc_old_private'}]}})
        with patch('production.requests.get', return_value=reply) as get:
            result = self.transport.communication_receipt('old-dm', self.request(), mid)
            self.assertEqual(result['chat_id'], 'oc_old_private')
            self.assertEqual(self.transport.communicate('old-dm', self.request()), mid)
            self.transport.communication_receipt('old-dm', self.request(), mid)
        self.assertTrue(get.call_args.args[0].endswith('/im/v1/messages/' + mid))
        get.assert_called_once()
        self.post_mock.assert_called_once()

    def test_failed_dm_chat_read_preserves_delivery_and_does_not_send_again(self):
        mid = self.transport.communicate('old-unread', self.request())
        with patch('production.requests.get', side_effect=requests.Timeout('read unavailable')):
            result = self.transport.communication_receipt('old-unread', self.request(), mid)
            self.assertFalse(result['conversation_verified'])
            self.assertNotIn('chat_id', result)
            self.assertEqual(self.transport.communicate('old-unread', self.request()), mid)
        self.post_mock.assert_called_once()

    def test_other_message_or_group_read_cannot_supply_dm_chat(self):
        mid = self.transport.communicate('unmatched-dm', self.request())
        for item in ({'message_id': 'om_other', 'chat_id': 'oc_other'},
                     {'message_id': mid, 'chat_id': 'oc_group', 'chat_type': 'group'}):
            with self.subTest(item=item), patch('production.requests.get', return_value=Mock(json=lambda: {
                    'code': 0, 'data': {'items': [item]}})):
                result = self.transport.communication_receipt('unmatched-dm', self.request(), mid)
                self.assertFalse(result['conversation_verified'])
                self.assertNotIn('chat_id', result)
        self.post_mock.assert_called_once()

    def test_dm_receipt_cannot_be_reassigned_to_another_recipient(self):
        mid = self.transport.communicate('recipient-dm', self.request())
        with patch('production.requests.get') as get, self.assertRaises(ValueError):
            self.transport.communication_receipt('recipient-dm', self.request(recipient_id=self.user['id']), mid)
        get.assert_not_called()
        self.post_mock.assert_called_once()

    def test_mail_and_review_service_work_can_communicate_but_forged_system_work_cannot(self):
        digest = 'b'*64
        valid = [
            {'user_id': 'system:business-mail:'+digest, 'source': 'business-mail',
             'event_id': 'soai-mail:'+digest, 'context_json': json.dumps({'business_mail_principal': 'soai-business-mail'})},
            {'user_id': 'system:coo-review:2026-11-13-08', 'source': 'system', 'event_id': 'coo-review:2026-11-13-08'},
        ]
        for index, fields in enumerate(valid):
            self.job.update(fields)
            self.assertEqual(self.transport.communicate('service-'+str(index), self.request()), 'om_delivered')
        invalid = [
            {'user_id': 'system:anything', 'source': 'system', 'event_id': 'coo-review:2026-11-13-08'},
            {'user_id': 'system:coo-review:2026-11-13-08', 'source': 'feishu', 'event_id': 'coo-review:2026-11-13-08'},
            {'user_id': 'system:business-mail:'+digest, 'source': 'business-mail', 'event_id': 'soai-mail:'+digest,
             'context_json': '{}'},
        ]
        for index, fields in enumerate(invalid):
            self.job.update(fields)
            with self.assertRaises(ValueError):
                self.transport.communicate('forged-'+str(index), self.request())
        self.assertEqual(self.post_mock.call_count, 2)

    def test_disabled_grant_stale_lease_and_mismatched_principal_never_send(self):
        with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'off'}):
            with self.assertRaises(ValueError):
                self.transport.communicate('disabled', self.request())
        for fields in ({'state': 'done'}, {'state': 'running', 'lease_until': time.time()*1000-1},
                       {'state': 'running', 'lease_until': time.time()*1000+60000, 'user_id': 'someone-else'}):
            request = self.request(user_id=self.user['id'])
            self.job.update(fields)
            with self.assertRaises(ValueError):
                self.transport.communicate('invalid-lease', request)
        self.post_mock.assert_not_called()

    def test_recipient_must_be_one_current_verified_person_not_a_name_or_email_guess(self):
        for target in ('实际责任人', 'colleague@example.invalid', 'ou_unknown', None):
            with self.assertRaises(ValueError):
                self.transport.communicate('bad-target', self.request(recipient_id=target))
        self.recipient['active'] = False
        self.write_directory([self.user, self.recipient])
        with self.assertRaises(ValueError):
            self.transport.communicate('inactive', self.request())
        self.post_mock.assert_not_called()

    def test_autonomous_group_requires_bot_membership_but_not_requester_membership(self):
        with patch('production.feishu.chats', return_value=[{'chat_id': 'oc_actual', 'name': '业务群'}]), \
             patch('production.feishu.members', return_value=[{'open_id': 'ou_external', 'name': '供应商'}]):
            self.transport.communicate('group', self.request(channel='group', recipient_id=None,
                chat_id='oc_actual', mention_ids=['ou_external']))
        body = self.post_mock.call_args.kwargs['json']
        self.assertEqual(body['receive_id'], 'oc_actual')
        content = json.loads(body['content'])['zh_cn']['content']
        self.assertIn({'tag': 'at', 'user_id': 'ou_external', 'user_name': '供应商'}, content[0])
        self.assertNotIn('ou_member', body['content'])

    def test_unknown_groups_and_nonmembers_cannot_be_sent_or_mentioned(self):
        with patch('production.feishu.chats', return_value=[{'chat_id': 'oc_actual'}]), \
             patch('production.feishu.members', return_value=[{'open_id': 'ou_external', 'name': '供应商'}]):
            for fields in ({'chat_id': 'oc_elsewhere'}, {'chat_id': 'oc_actual', 'mention_ids': ['ou_fake']}):
                with self.assertRaises(ValueError):
                    self.transport.communicate('wrong-group', self.request(channel='group', recipient_id=None, **fields))
        self.post_mock.assert_not_called()

    def test_available_groups_follow_bot_membership_only_when_grant_is_on(self):
        chats = [{'chat_id': 'oc_first'}, {'chat_id': 'oc_second'}]
        with patch('production.feishu.chats', return_value=chats), \
             patch('production.feishu.members', side_effect=lambda chat, **_: [
                 {'open_id': self.user['feishuOpenId']}] if chat == 'oc_first' else []):
            self.assertEqual(self.transport.available_groups(self.user), chats)
            with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'off'}):
                self.assertEqual(self.transport.available_groups(self.user), chats[:1])

    def test_durable_retry_keeps_original_target_payload_and_does_not_repeat_after_receipt(self):
        self.post_mock.side_effect = [TimeoutError('response lost'), Mock(json=lambda: {
            'code': 0, 'data': {'message_id': 'om_delivered'}})]
        with self.assertRaises(TimeoutError):
            self.transport.communicate('retry', self.request())
        first = self.post_mock.call_args.kwargs['json']
        self.transport.db.close()
        self.transport = Transport(self.temp.name, 'new-process-key')
        self.transport.last_refresh = time.time()
        # A committed intent can recover after the work lease has ended; only unsaved intents need a live lease.
        with patch.object(self.transport, 'call', side_effect=AssertionError('No new work lease needed')):
            self.transport.retry_deliveries()
            self.transport.retry_deliveries()
        self.assertEqual(self.post_mock.call_count, 2)
        self.assertEqual(self.post_mock.call_args.kwargs['json'], first)
        row = self.transport.db.execute('SELECT * FROM sends').fetchone()
        self.assertEqual(row['message_id'], 'om_delivered')

    def test_revoked_grant_stops_pending_retries(self):
        self.post_mock.side_effect = TimeoutError('response lost')
        with self.assertRaises(TimeoutError):
            self.transport.communicate('revoked', self.request())
        with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'off'}):
            self.transport.retry_deliveries()
        self.assertEqual(self.post_mock.call_count, 1)
        self.assertIsNone(self.transport.db.execute('SELECT message_id FROM sends').fetchone()[0])

    def test_delivery_id_cannot_be_reused_for_different_text_or_target(self):
        self.transport.communicate('same', self.request())
        for changes in ({'text': '其他业务'}, {'recipient_id': self.user['id']}):
            with self.assertRaises(ValueError):
                self.transport.communicate('same', self.request(**changes))
        self.assertEqual(self.post_mock.call_count, 1)

    def test_unstructured_broadcast_path_stays_closed(self):
        with self.assertRaises(ValueError):
            self.transport._send_target('bypass', self.user['id'], 'chat_id', 'oc_actual', '绕过任务租约')
        self.post_mock.assert_not_called()


class DavidIntakeTests(unittest.TestCase):
    def test_alias_salutation_enters_only_bot_visible_group_under_actual_speaker_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            transport = Transport(temp, 'fixture-secret')
            try:
                user = {'id': 'feishu:ou_member', 'name': '同事', 'active': True,
                        'email': '', 'feishuOpenId': 'ou_member'}
                Path(temp, 'identities.json').write_text(json.dumps({'updated_at': time.time()*1000,
                    'users': [user]}), encoding='utf-8')
                transport.last_refresh = time.time()
                event = {'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_member'}},
                    'message': {'chat_type': 'group', 'chat_id': 'oc_actual', 'message_id': 'om_request',
                        'message_type': 'text', 'content': json.dumps({'text': '大飞，请核对交期'}),
                        'create_time': str(int(time.time()*1000))}}
                with patch('requests.sessions.Session.request', side_effect=AssertionError('No external HTTP')), \
                     patch('production.feishu.bot_info', return_value={'open_id': 'ou_bot', 'name': 'david.zhang'}), \
                     patch('production.feishu.chats', return_value=[{'chat_id': 'oc_actual'}]), \
                     patch('store.upsert_msgs'), patch('message_intake.task_reply', return_value=False), \
                     patch.object(transport, 'call') as call:
                    transport.process_event('alias-entry', event)
                    self.assertEqual(call.call_count, 1)
                    self.assertEqual(call.call_args.args[1:4], ('/messages', user, 'feishu'))
                    self.assertNotIn('roles', call.call_args.args[2])
                    event['message']['chat_id'] = 'oc_foreign'
                    transport.process_event('foreign-entry', event)
                    self.assertEqual(call.call_count, 1)
            finally:
                transport.db.close()

    def test_autonomous_group_reply_routes_as_actual_colleague_after_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            transport = Transport(temp, 'fixture-secret')
            user = {'id': 'feishu:ou_member', 'name': '同事', 'active': True,
                    'email': '', 'feishuOpenId': 'ou_member'}
            Path(temp, 'identities.json').write_text(json.dumps({'updated_at': time.time()*1000,
                'users': [user]}), encoding='utf-8')
            with transport.db:
                transport.db.execute('''INSERT INTO sends(id,user_id,text,started,target_type,target_id,
                    conversation_chat_id,message_id,mention_ids,autonomy_grant,communication_job_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)''', ('asked', 'system:coo-review:2026-11-13-08',
                    '请确认该批磁芯是否复验合格？', time.time()-10, 'directed_chat', 'oc_actual',
                    'oc_actual', 'om_question', '["ou_member"]', 'david-v1', 'finished-work-id'))
            transport.db.close()
            transport = Transport(temp, 'restarted-process')
            transport.last_refresh = time.time()
            event = {'sender': {'sender_type': 'user', 'sender_id': {'open_id': 'ou_member'}},
                'message': {'chat_type': 'group', 'chat_id': 'oc_actual', 'message_id': 'om_answer',
                    'message_type': 'text', 'content': json.dumps({'text': '该批复验已完成，仍需制造验证。'}),
                    'create_time': str(int(time.time()*1000))}}
            try:
                with patch('requests.sessions.Session.request', side_effect=AssertionError('No external HTTP')), \
                     patch('production.feishu.bot_info', return_value={'open_id': 'ou_bot'}), \
                     patch('store.upsert_msgs'), patch('message_intake.task_reply', return_value=False), \
                     patch.object(transport, 'call', return_value={'addressed': True}) as call:
                    transport.process_event('reply', event)
                    self.assertEqual(call.call_count, 2)
                    self.assertEqual(call.call_args_list[0].args[1], '/group-continuation')
                    self.assertEqual(call.call_args_list[0].args[4]['anchor']['message_id'], 'om_question')
                    self.assertEqual(call.call_args_list[1].args[2], user)
                    self.assertNotIn('system:coo-review', json.dumps(call.call_args_list[1].args[2]))
                    # The routing decision is durable and is not classified a second time.
                    transport.process_event('reply', event)
                    self.assertEqual(call.call_count, 3)
                    self.assertEqual(call.call_args.args[1], '/messages')
            finally:
                transport.db.close()

    def test_autonomous_anchor_does_not_capture_another_person_chat_or_unsent_intent(self):
        from group_routing import continuation
        with tempfile.TemporaryDirectory() as temp:
            transport = Transport(temp, 'fixture-secret')
            user = {'id': 'feishu:ou_member', 'name': '同事', 'feishuOpenId': 'ou_member'}
            event = {'sender': {'sender_id': {'open_id': 'ou_member'}}, 'message': {
                'chat_type': 'group', 'chat_id': 'oc_actual', 'message_id': 'om_answer',
                'message_type': 'text', 'content': json.dumps({'text': '收到，已经复验。'}),
                'create_time': str(int(time.time()*1000))}}
            try:
                cases = [('["ou_someone_else"]', 'oc_actual', 'om_question', time.time()-10),
                         ('[]', 'oc_foreign', 'om_question', time.time()-10),
                         ('[]', 'oc_actual', None, time.time()-10),
                         ('[]', 'oc_actual', 'om_question', time.time()-3600)]
                with patch.object(transport, 'call') as call:
                    for index, (mentions, chat, mid, at) in enumerate(cases):
                        with transport.db:
                            transport.db.execute('DELETE FROM sends')
                            transport.db.execute('''INSERT INTO sends(id,user_id,text,started,target_type,target_id,
                                conversation_chat_id,message_id,mention_ids,autonomy_grant)
                                VALUES(?,?,?,?,?,?,?,?,?,?)''', ('asked', 'system:business-mail:fixture',
                                '请确认复验结果', at, 'directed_chat', chat, chat, mid, mentions, 'david-v1'))
                        self.assertIsNone(continuation(transport, 'reply-'+str(index), event, user))
                    call.assert_not_called()
                    # A message addressed to the actual group can be classified, not automatically accepted.
                    with transport.db:
                        transport.db.execute("UPDATE sends SET started=?,mention_ids='[]'", (time.time()-10,))
                    call.return_value = {'addressed': False}
                    self.assertIsNone(continuation(transport, 'unrelated', event, user))
                    self.assertEqual(call.call_count, 1)
            finally:
                transport.db.close()


class DavidHttpTests(unittest.TestCase):
    def test_http_communication_requires_process_secret_and_returns_durable_receipt(self):
        script = '''
from unittest.mock import patch
with patch('threading.Thread.start'):
    import transport
client=transport.app.test_client()
assert client.post('/internal/dsh/communicate',json={}).status_code==403
assert client.post('/internal/dsh/communicate',json={},headers={'X-SOAI-Internal-Key':'wrong'}).status_code==403
headers={'X-SOAI-Internal-Key':'fixture-process-key','Idempotency-Key':'fixture-delivery'}
assert client.post('/internal/dsh/communicate',json=[],headers=headers).status_code==400
value={'job_id':'fixture-job','user_id':'fixture-person','channel':'dm','recipient_id':'fixture-recipient','text':'核对交期'}
receipt={'success':True,'message_id':'om_fixture','channel':'dm','chat_id':'oc_private',
         'recipient_id':'fixture-recipient','conversation_verified':True}
with patch.object(transport.transport,'communicate',return_value='om_fixture') as send, \
     patch.object(transport.transport,'communication_receipt',return_value=receipt) as read:
    response=client.post('/internal/dsh/communicate',json=value,headers=headers)
    assert response.status_code==200,response.json
    assert response.json==receipt
    send.assert_called_once_with('fixture-delivery',value)
    read.assert_called_once_with('fixture-delivery',value,'om_fixture')
with patch.object(transport.transport,'communicate',side_effect=ValueError('No active work')):
    response=client.post('/internal/dsh/communicate',json=value,headers=headers)
    assert response.status_code==400 and response.json['error']=='No active work'
'''
        with tempfile.TemporaryDirectory() as temp:
            env = {k: v for k, v in os.environ.items() if not k.startswith(('COO_', 'FEISHU_', 'SUPABASE_'))}
            env.update({'SOAI_DSH_STATE': temp, 'SOAI_INTERNAL_KEY': 'fixture-process-key',
                        'COO_KEY': 'fixture-service-key', 'COO_SCHED': '1', 'COO_INGEST': '1',
                        'PYTHONIOENCODING': 'utf-8'})
            result = subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).parent,
                                    env=env, capture_output=True, encoding='utf-8', timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
