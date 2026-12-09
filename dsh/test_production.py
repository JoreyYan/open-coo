"""Production transport behavior with fictional identities and no external requests."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock
from production import Transport, configuration, feishu


class ModelConfigurationTests(unittest.TestCase):
    def test_responsibility_owners_have_deployment_overrides(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(configuration(Path(tempfile.gettempdir()), 8080)['responsibilities'],
                             {'quality': '周海宁', 'warehouse': '冯岩'})
        with patch.dict('os.environ', {'QUALITY_OWNER': '品质主管', 'WAREHOUSE_OWNER': '仓库主管'}, clear=True):
            self.assertEqual(configuration(Path(tempfile.gettempdir()), 8080)['responsibilities'],
                             {'quality': '品质主管', 'warehouse': '仓库主管'})

    def test_wecom_chat_is_explicit_and_does_not_change_mail_polling(self):
        with patch.dict('os.environ', {}, clear=True):
            config = configuration(Path(tempfile.gettempdir()), 8080)
        self.assertFalse(config['wecomChat'])
        with patch.dict('os.environ', {'SOAI_WECOM_CHAT': 'on',
                         'SOAI_WECOM_ACCOUNT_OWNER': 'feishu:verified',
                         'COO_SOAI_MAIL_POLL_MS': '900000'}, clear=True):
            config = configuration(Path(tempfile.gettempdir()), 8080)
        self.assertTrue(config['wecomChat'])
        self.assertEqual(config['wecomAccountOwner'], 'feishu:verified')
        self.assertEqual(config['wecomStreamMaxAgeMs'], 240000)
        self.assertEqual(config['businessMailPollMs'], 900000)

    def test_defaults_use_pro_with_max_thinking_and_flash_for_text_steps(self):
        with patch.dict('os.environ', {}, clear=True):
            config = configuration(Path(tempfile.gettempdir()), 8080)
        self.assertEqual(config['model'], 'deepseek-v4-pro')
        self.assertEqual(config['fastModel'], 'deepseek-flash')
        self.assertEqual(config['reasoningEffort'], 'max')
        self.assertEqual(config['maxOutputTokens'], 32768)
        self.assertEqual(config['toolPruneThresholdChars'], 96000)
        self.assertEqual(config['toolPruneHeadChars'], 64000)
        self.assertEqual(config['toolPruneTailChars'], 20000)
        self.assertTrue(config['pythonExec'])
        self.assertEqual(config['pythonExecTimeoutMs'], 120000)
        self.assertEqual(config['pythonExecMaxToolCalls'], 80)
        self.assertEqual(config['maxIpcBytes'], 8000000)

    def test_variables_override_model_tuning(self):
        overrides = {'SOAI_DSH_MODEL': 'deepseek-flash', 'SOAI_DSH_FAST_MODEL': 'deepseek-flash',
                     'SOAI_DSH_REASONING_EFFORT': 'off', 'SOAI_DSH_MAX_TOKENS': '8192'}
        with patch.dict('os.environ', overrides, clear=True):
            config = configuration(Path(tempfile.gettempdir()), 8080)
        self.assertEqual((config['model'], config['reasoningEffort'], config['maxOutputTokens']),
                         ('deepseek-flash', 'off', 8192))

    def test_first_batch_switches_default_on_and_accept_off(self):
        with patch.dict('os.environ', {}, clear=True):
            config = configuration(Path(tempfile.gettempdir()), 8080)
        self.assertEqual({k: config[k] for k in ('completionGate', 'gateMaxSteps', 'taskMaxRounds', 'llmRetries',
                                                 'repeatReminder', 'timeContext')},
                         {'completionGate': True, 'gateMaxSteps': 2, 'taskMaxRounds': 20, 'llmRetries': 3,
                          'repeatReminder': True, 'timeContext': True})
        off = {'SOAI_DSH_COMPLETION_GATE': 'off', 'SOAI_DSH_LLM_RETRIES': '0',
               'SOAI_DSH_REPEAT_REMINDER': 'OFF', 'SOAI_DSH_TIME_CONTEXT': 'false'}
        with patch.dict('os.environ', off, clear=True):
            config = configuration(Path(tempfile.gettempdir()), 8080)
        self.assertEqual((config['completionGate'], config['llmRetries'], config['repeatReminder'], config['timeContext']),
                         (False, 0, False, False))

    def test_quiet_hours_default_overnight_and_can_be_turned_off(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(configuration(Path(tempfile.gettempdir()), 8080)['quietHours'], '21:00-08:30')
        with patch.dict('os.environ', {'SOAI_DSH_QUIET_HOURS': '22:30-07:00'}, clear=True):
            self.assertEqual(configuration(Path(tempfile.gettempdir()), 8080)['quietHours'], '22:30-07:00')
        with patch.dict('os.environ', {'SOAI_DSH_QUIET_HOURS': 'off'}, clear=True):
            self.assertNotIn('quietHours', configuration(Path(tempfile.gettempdir()), 8080))
        for bad in ('21-8', '21:00-21:00', '25:00-08:00'):
            with patch.dict('os.environ', {'SOAI_DSH_QUIET_HOURS': bad}, clear=True):
                with self.assertRaises(ValueError):
                    configuration(Path(tempfile.gettempdir()), 8080)

    def test_unknown_switch_value_stops_startup(self):
        with patch.dict('os.environ', {'SOAI_DSH_COMPLETION_GATE': 'maybe'}, clear=True):
            with self.assertRaises(ValueError):
                configuration(Path(tempfile.gettempdir()), 8080)

    def test_coo_review_ships_off_with_hourly_8_to_23_and_a_default_digest_recipient(self):
        with patch.dict('os.environ', {}, clear=True):
            config = configuration(Path(tempfile.gettempdir()), 8080)
        self.assertEqual((config['cooReview'], config['cooMeetings'], config['cooDigestTo']), (False, False, '赵明远'))
        self.assertEqual(config['cooReviewHours'], list(range(8, 22)))
        on = {'SOAI_COO_REVIEW': 'on', 'SOAI_COO_MEETINGS': 'on', 'SOAI_COO_REVIEW_HOURS': '8,12-13,23',
              'SOAI_COO_DIGEST_TO': '品质同事'}
        with patch.dict('os.environ', on, clear=True):
            config = configuration(Path(tempfile.gettempdir()), 8080)
        self.assertEqual((config['cooReview'], config['cooMeetings'], config['cooReviewHours'], config['cooDigestTo']),
                         (True, True, [8, 12, 13, 23], '品质同事'))
        self.assertEqual((config['cooReviewObserve'], config['cooReviewReasoningEffort'], config['cooReviewTurnTimeoutMs']),
                         (False, 'low', 900000))
        observe = {'SOAI_COO_REVIEW': 'observe', 'SOAI_COO_REVIEW_REASONING_EFFORT': 'high', 'SOAI_COO_REVIEW_TURN_TIMEOUT_MS': '600000'}
        with patch.dict('os.environ', observe, clear=True):
            config = configuration(Path(tempfile.gettempdir()), 8080)
        self.assertEqual((config['cooReview'], config['cooReviewObserve'], config['cooReviewReasoningEffort'], config['cooReviewTurnTimeoutMs']),
                         (True, True, 'high', 600000))
        with patch.dict('os.environ', {'SOAI_COO_REVIEW': 'watch'}, clear=True):
            with self.assertRaises(ValueError):
                configuration(Path(tempfile.gettempdir()), 8080)
        for bad in ('24', '9-8', 'morning', ''):
            with patch.dict('os.environ', {'SOAI_COO_REVIEW_HOURS': bad}, clear=True):
                with self.assertRaises(ValueError):
                    configuration(Path(tempfile.gettempdir()), 8080)


class TransportTests(unittest.TestCase):
    def setUp(self):
        guard = patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP is forbidden'))
        guard.start()
        self.addCleanup(guard.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.transport = Transport(self.temp.name, 'a' * 32)
        self.user = {'id': 'person@example.invalid', 'email': 'person@example.invalid',
                     'name': '同事', 'active': True, 'feishuOpenId': 'ou-fictional'}
        self.write_directory()
        self.transport.last_refresh = time.time()

    def tearDown(self):
        self.transport.db.close()
        self.temp.cleanup()

    def write_directory(self, age=0):
        Path(self.temp.name, 'identities.json').write_text(json.dumps({
            'updated_at': (time.time() - age) * 1000, 'users': [self.user]}), encoding='utf-8')

    def test_event_commit_survives_reopen_and_rejects_conflicting_redelivery(self):
        event = {'message': {'message_type': 'text', 'content': '{"text":"工作"}'}}
        self.transport.accept_event('event-one', event)
        self.transport.accept_event('event-one', event)
        self.transport.db.close()
        self.transport = Transport(self.temp.name, 'b' * 32)
        self.assertEqual(self.transport.db.execute('SELECT count(*) FROM inbox').fetchone()[0], 1)
        with self.assertRaises(ValueError):
            self.transport.accept_event('event-one', {})

    def test_stale_directory_and_unknown_actor_fail_closed(self):
        self.write_directory(age=181)
        with self.assertRaises(RuntimeError):
            self.transport.directory()
        self.write_directory()
        with self.assertRaises(ValueError):
            self.transport.user('other@example.invalid')

    def test_send_file_uploads_workspace_file_and_blocks_path_traversal(self):
        import hashlib
        sid = 'session-file-test'
        digest = hashlib.sha256(sid.encode('utf-8')).hexdigest()[:24]
        ws = Path(self.temp.name) / 'python-workspaces' / f'{sid}-{digest}'
        ws.mkdir(parents=True, exist_ok=True)
        (ws / 'report.xlsx').write_bytes(b'PK\x03\x04fake-xlsx-bytes')
        with patch.object(self.transport, 'communication_user', return_value=self.user), \
                patch.object(feishu, 'chats', return_value=[{'chat_id': 'oc_rd_group', 'name': '研发'}]), \
                patch.object(feishu, 'members', return_value=[{'open_id': 'ou-fictional', 'name': '同事'}]), \
                patch.object(feishu, 'upload_file', return_value='file_v3_key') as upload, \
                patch.object(feishu, 'send_file', return_value='om_file_sent') as send:
            result = self.transport.send_file('idem-1', {
                'user_id': 'person@example.invalid',
                'job_id': '11111111-1111-1111-1111-111111111111',
                'session_id': sid,
                'file_name': 'report.xlsx',
                'channel': 'group',
                'chat_id': 'oc_rd_group',
            })
        self.assertTrue(result['success'])
        self.assertEqual(result['message_id'], 'om_file_sent')
        self.assertEqual(result['file_key'], 'file_v3_key')
        upload.assert_called_once()
        send.assert_called_once()
        with self.assertRaises(ValueError):
            self.transport.send_file('idem-2', {
                'user_id': 'person@example.invalid',
                'job_id': '11111111-1111-1111-1111-111111111111',
                'session_id': sid,
                'file_name': '../identities.json',
                'channel': 'group',
                'chat_id': 'oc_rd_group',
            })

    @patch('production.feishu.bot_info', return_value={'open_id': 'ou-bot'})
    def test_group_intake_keeps_reply_and_quoted_file_message_ids(self, _bot):
        event = {'sender': {'sender_id': {'open_id': 'ou-fictional'}}, 'message': {
            'chat_type': 'group', 'chat_id': 'oc_group', 'message_id': 'om_request',
            'parent_id': 'om_file', 'message_type': 'text',
            'mentions': [{'key': '@_bot', 'id': {'open_id': 'ou-bot'}}],
            'content': json.dumps({'text': '@_bot 挂到对应的品质议题'})}}
        with patch('store.upsert_msgs'), patch.object(self.transport, 'call') as call:
            self.transport.process_event('group-event', event)
        value = call.call_args.args[4]
        self.assertEqual(value['context'], {'chat_id': 'oc_group', 'chat_type': 'group',
                                           'message_id': 'om_request', 'parent_id': 'om_file'})
        self.assertEqual(value['text'], '挂到对应的品质议题')

    @patch('production.feishu.bot_info', return_value={'open_id': 'ou-bot', 'name': 'david.zhang/张大飞'})
    def test_group_intake_handles_history_api_string_mention_ids(self, _bot):
        event = {'sender': {'sender_id': {'open_id': 'ou-fictional'}}, 'message': {
            'chat_type': 'group', 'chat_id': 'oc_delivery', 'message_id': 'om_delivery_sync',
            'message_type': 'text',
            'mentions': [{'key': '@_user_1', 'id': 'ou-bot', 'name': 'david.zhang/张大飞'}],
            'content': json.dumps({'text': '@_user_1 把交付计划表同步到soai的交付计划里面'})}}
        with patch('store.upsert_msgs'), patch.object(self.transport, 'call', return_value={'id': 'j1', 'track': 'deep', 'plan_title': '把交付计划表同步到soai…'}) as call:
            self.transport.process_event('poll:om_delivery_sync', event)
        value = call.call_args.args[4]
        self.assertEqual(value['context'], {'chat_id': 'oc_delivery', 'chat_type': 'group', 'message_id': 'om_delivery_sync'})
        self.assertIn('把交付计划表同步到soai的交付计划里面', value['text'])

    @patch('production.feishu._h', return_value={})
    @patch('production.requests.post')
    def test_group_reply_retries_after_reopen_in_the_original_thread_without_dm_fallback(self, post, _headers):
        post.side_effect = [TimeoutError('response lost'), Mock(json=lambda: {
            'code': 0, 'data': {'message_id': 'om_reply'}})]
        with self.assertRaises(TimeoutError):
            self.transport.send('group-reply', self.user['id'], '已核对文件', reply_to='om_request')
        first = post.call_args.kwargs['json']['uuid']
        first_body = post.call_args.kwargs['json'].copy()
        self.transport.db.close()
        self.transport = Transport(self.temp.name, 'b' * 32)
        self.transport.last_refresh = time.time()
        self.transport.retry_deliveries()
        self.assertTrue(post.call_args.args[0].endswith('/messages/om_request/reply'))
        self.assertEqual(post.call_args.kwargs['json']['uuid'], first)
        self.assertEqual(post.call_args.kwargs['json'], first_body)
        self.assertNotIn('receive_id', post.call_args.kwargs['json'])
        self.assertEqual(self.transport.send('group-reply', self.user['id'], '已核对文件', reply_to='om_request'), 'om_reply')
        self.assertEqual(post.call_count, 2)
        with self.assertRaises(ValueError):
            self.transport.send('group-reply', self.user['id'], '已核对文件')

    @patch('production.feishu._h', return_value={})
    @patch('production.requests.post')
    def test_markdown_is_post_content_for_private_group_and_routine_deliveries(self, post, _headers):
        post.return_value = Mock(json=lambda: {'code': 0, 'data': {'message_id': 'om_formatted'}})
        markdown = ('**需要补充资料**\n\n- 物料：`NTC`\n- [查看议题](https://example.invalid/issue)\n\n'
                    '| 任务 | 负责人 |\n| --- | --- |\n| T-001 | 同事 |\n\n'
                    '```text\n保留原始数据 **literal**\n```')
        for target_type, target_id in [('open_id', 'ou-fictional'), ('reply', 'om_request')]:
            with self.subTest(target_type=target_type):
                key = 'markdown-' + target_type
                self.transport._send_target(key, self.user['id'], target_type, target_id, markdown)
                body = post.call_args.kwargs['json']
                self.assertEqual(body['msg_type'], 'post')
                self.assertEqual(json.loads(body['content']), {
                    'zh_cn': {'content': [[{'tag': 'md', 'text': markdown}]]}})
                if target_type == 'reply':
                    self.assertTrue(post.call_args.args[0].endswith('/om_request/reply'))
                    self.assertNotIn('receive_id', body)
                else:
                    self.assertEqual(body['receive_id'], target_id)

    @patch('production.feishu.chats', return_value=[{'chat_id': 'oc_shared', 'name': '22KW变压器群'},
                                                   {'chat_id': 'oc_other', 'name': '其他群'}])
    @patch('production.feishu.members', side_effect=lambda chat, **_kw: [{'open_id': 'ou-fictional'}] if chat == 'oc_shared' else [])
    def test_available_groups_require_requester_membership(self, _members, _chats):
        self.assertEqual(self.transport.available_groups(self.user), [{'chat_id': 'oc_shared', 'name': '22KW变压器群'}])

    @patch('production.feishu._h', return_value={})
    @patch('production.requests.get')
    def test_authorization_refresh_observes_a_removed_member_despite_the_display_cache(self, get, _headers):
        get.side_effect = [Mock(json=lambda: {'code':0,'data':{'items':[{'name':'同事','member_id':'ou-fictional'}]}}),
                           Mock(json=lambda: {'code':0,'data':{'items':[]}})]
        with patch.dict(feishu._members, {}, clear=True):
            self.assertEqual(feishu.members('oc_shared')[0]['open_id'],'ou-fictional')
            self.assertEqual(feishu.members('oc_shared')[0]['open_id'],'ou-fictional')
            self.assertEqual(get.call_count,1)
            self.assertEqual(feishu.members('oc_shared',refresh=True),[])
            self.assertEqual(get.call_count,2)

    def test_cross_channel_communication_requires_the_requesters_active_work_lease(self):
        job = {'user_id': self.user['id'], 'state': 'running', 'lease_until': (time.time()+60)*1000}
        with patch.object(self.transport, 'call', return_value=job):
            self.assertEqual(self.transport.communication_user(self.user['id'], '12345678-1234-1234-1234-123456789abc'), self.user)
            for event in ['erp-task:T-20261015-005:1','task-private-reply:Q-001:T-20261015-005']:
                job['event_id']=event
                with self.assertRaisesRegex(ValueError,'只允许私聊'):
                    self.transport.communication_user(self.user['id'], '12345678-1234-1234-1234-123456789abc',group=True)
            job['event_id']='human-explicit-group-request'
            job['item_id']='long-term-item'
            with self.assertRaisesRegex(ValueError,'只允许私聊'):
                self.transport.communication_user(self.user['id'], '12345678-1234-1234-1234-123456789abc',group=True)
            job['item_id']=None
            self.assertEqual(self.transport.communication_user(self.user['id'], '12345678-1234-1234-1234-123456789abc',group=True),self.user)
            for invalid in [{'state':'done'}, {'user_id':'another'}, {'lease_until':0}]:
                original = job.copy()
                job.update(invalid)
                with self.assertRaises(ValueError):
                    self.transport.communication_user(self.user['id'], '12345678-1234-1234-1234-123456789abc')
                job.update(original)

    @patch('production.feishu.members', return_value=[{'open_id': 'ou-fictional'}])
    @patch('production.feishu._h', return_value={})
    @patch('production.requests.post')
    def test_explicit_group_send_keeps_group_mention_and_dedup_after_restart(self, post, _headers, members):
        post.side_effect = [TimeoutError('response lost'), Mock(json=lambda: {'code': 0, 'data': {'message_id': 'om_question'}})]
        with self.assertRaises(TimeoutError):
            self.transport.send('group-request', self.user['id'], '请确认议题号', chat_id='oc_shared')
        first = post.call_args.kwargs['json']
        self.assertEqual(first['receive_id'], 'oc_shared')
        self.assertEqual(post.call_args.kwargs['params']['receive_id_type'], 'chat_id')
        members.assert_called_with('oc_shared', refresh=True)
        self.assertEqual(json.loads(first['content'])['zh_cn']['content'][0][0]['user_id'], 'ou-fictional')
        self.transport.db.close()
        self.transport = Transport(self.temp.name, 'b'*32)
        self.transport.last_refresh = time.time()
        self.transport.retry_deliveries()
        self.assertEqual(post.call_args.kwargs['json'], first)
        self.assertEqual(self.transport.send('group-request', self.user['id'], '请确认议题号', chat_id='oc_shared'), 'om_question')
        self.assertEqual(post.call_count, 2)
        members.return_value = []
        with self.assertRaises(ValueError):
            self.transport.send('foreign-group', self.user['id'], '不能发', chat_id='oc_other')
        self.assertEqual(post.call_count, 2)

    @patch('production.feishu.members', return_value=[{'open_id': 'ou-fictional'}, {'open_id': 'ou-jin', 'name': '孙一鸣'}])
    @patch('production.feishu._h', return_value={})
    @patch('production.requests.post')
    def test_group_send_mentions_only_members_and_never_resends_stale_rows(self, post, _headers, members):
        post.return_value = Mock(json=lambda: {'code': 0, 'data': {'message_id': 'om_conclusion'}})
        self.transport.send('to-jin', self.user['id'], '结论如下', chat_id='oc_shared', mention_ids=['ou-jin'])
        head = json.loads(post.call_args.kwargs['json']['content'])['zh_cn']['content'][0]
        self.assertEqual(head, [{'tag': 'at', 'user_id': 'ou-jin', 'user_name': '孙一鸣'}])
        with self.assertRaisesRegex(ValueError, '不在这个群里'):
            self.transport.send('to-outsider', self.user['id'], '结论如下', chat_id='oc_shared', mention_ids=['ou-outsider'])
        self.assertEqual(post.call_count, 1)
        # A group row left unsent more than an hour ago is not retried, and costs no membership lookup.
        with self.transport.db:
            self.transport.db.execute('INSERT INTO sends(id,user_id,text,started,target_type,target_id) VALUES(?,?,?,?,?,?)',
                ('old-group', self.user['id'], '旧派工', time.time() - 3601, 'directed_chat', 'oc_shared'))
        members.reset_mock()
        self.transport.retry_deliveries()
        members.assert_not_called()
        self.assertEqual(post.call_count, 1)
        self.assertIn('不自动重发', self.transport.db.execute("SELECT error FROM sends WHERE id='old-group'").fetchone()['error'])

    @patch('production.feishu._h', return_value={})
    @patch('production.requests.post')
    def test_routine_broadcasts_to_a_group_stay_blocked(self, post, _headers):
        with patch.object(self.transport,'call',return_value={'state':'running','lease_until':(time.time()+60)*1000}):
            with self.assertRaisesRegex(ValueError,'只能私聊'):
                self.transport.routine_delivery({'job_id':'routine','mode':'chat','recipient':'oc_group','key':'dispatch','text':'新派工'})
        with self.assertRaisesRegex(ValueError,'只允许私聊'):
            self.transport._send_target('broadcast', self.user['id'], 'chat_id', 'oc_group', '新派工')
        post.assert_not_called()

    @patch('production.feishu.bot_info', return_value={'open_id': 'ou-bot'})
    def test_reply_to_a_recorded_group_question_continues_without_another_bot_mention(self, _bot):
        with self.transport.db:
            self.transport.db.execute('INSERT INTO sends(id,user_id,text,started,target_type,target_id,message_id) VALUES(?,?,?,?,?,?,?)',
                ('asked', self.user['id'], '哪条议题？', time.time(), 'directed_chat', 'oc_shared', 'om_question'))
        event = {'sender': {'sender_id': {'open_id': 'ou-fictional'}}, 'message': {
            'chat_type':'group', 'chat_id':'oc_shared', 'message_id':'om_answer', 'parent_id':'om_question',
            'message_type':'text', 'content':json.dumps({'text':'QI-20260911-001'})}}
        with patch('store.upsert_msgs'), patch.object(self.transport, 'call') as call:
            self.transport.process_event('group-answer', event)
            self.assertEqual(call.call_args.args[4]['context']['parent_id'], 'om_question')
            call.reset_mock()
            event['message']['chat_id'] = 'oc_other'
            self.transport.process_event('unrelated', event)
            call.assert_not_called()

    @patch('production.feishu._h', return_value={})
    @patch('production.requests.post')
    def test_message_retries_keep_uuid_and_stop_after_external_dedup_window(self, post, _headers):
        post.side_effect = [TimeoutError('response lost'), Mock(json=lambda: {
            'code': 0, 'data': {'message_id': 'om-fictional'}})]
        with self.assertRaises(TimeoutError):
            self.transport.send('stable-key', self.user['id'], '一条通知')
        first = post.call_args.kwargs['json']['uuid']
        self.assertEqual(self.transport.send('stable-key', self.user['id'], '一条通知'), 'om-fictional')
        self.assertEqual(post.call_args.kwargs['json']['uuid'], first)
        self.transport.send('stable-key', self.user['id'], '一条通知')
        self.assertEqual(post.call_count, 2)
        with self.assertRaises(ValueError):
            self.transport.send('stable-key', self.user['id'], '不同通知')
        with self.transport.db:
            self.transport.db.execute('INSERT INTO sends(id,user_id,text,started,target_type,target_id) VALUES(?,?,?,?,?,?)',
                ('ambiguous', self.user['id'], '待核查', time.time() - 3601, 'open_id', self.user['feishuOpenId']))
        with self.assertRaises(RuntimeError):
            self.transport.send('ambiguous', self.user['id'], '待核查')
        self.assertEqual(post.call_count, 2)

    @patch('production.feishu_people')
    @patch('production.erp.directory')
    @patch('production.erp.get')
    def test_refresh_removes_revoked_role_and_removed_people(self, get, directory, people):
        directory.return_value = {'success': True, 'people': [
            {'email': 'person@example.invalid', 'name': '同事', 'open_id': 'ou-fictional'}]}
        get.return_value = {'success': True, 'roles': {'admin': []}}
        people.return_value = [{'open_id': 'ou-fictional', 'name': '飞书姓名'}]
        self.transport.refresh(force=True)
        self.assertEqual(self.transport.directory()[0]['roles'], [])
        self.assertEqual(len(self.transport.directory()), 1)
        self.assertEqual(self.transport.directory()[0]['id'], 'feishu:ou-fictional')
        self.assertEqual(self.transport.directory()[0]['name'], '飞书姓名')

    @patch('production.feishu_people')
    @patch('production.erp.directory')
    @patch('production.erp.get')
    def test_feishu_people_without_email_remain_separate_and_can_receive_notifications(self, get, directory, people):
        directory.return_value = {'success': True, 'people': [
            {'email': 'login@example.invalid', 'name': '同名', 'open_id': ''}]}
        get.return_value = {'success': True, 'roles': {'admin': ['login@example.invalid']}}
        people.return_value = [{'open_id': 'ou-first', 'name': '同名'}, {'open_id': 'ou-second', 'name': '同名'}]
        self.transport.refresh(force=True)
        users = self.transport.directory()
        self.assertEqual(len(users), 2)
        self.assertTrue(all(not u['email'] and not u['roles'] for u in users))
        self.assertNotEqual(users[0]['id'], users[1]['id'])
        self.assertEqual(self.transport.user('feishu:ou-first')['feishuOpenId'], 'ou-first')
        with self.assertRaises(ValueError):
            self.transport.user('login@example.invalid')


if __name__ == '__main__':
    unittest.main()
