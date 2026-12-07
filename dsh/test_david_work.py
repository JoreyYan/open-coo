"""David executes mailbox-sourced work under a fixed service grant, using fake providers only."""
import os
import unittest
from unittest.mock import patch

import business_mail
import david_work
from business import coo_agent, identity
import quality_tools
import worker
import test_business_mail as fixtures

ADDRESS = fixtures.ADDRESS


class DavidWorkTests(unittest.TestCase):
    def setUp(self):
        fixtures.BusinessMailTests.setUp(self)
        self.stack.enter_context(patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'on'}))
        self.stack.enter_context(patch.object(coo_agent.store, 'ok', return_value=True))
        self.stack.enter_context(patch.object(coo_agent.store, 'recall', return_value=[]))
        self.reports = self.stack.enter_context(patch.object(quality_tools, 'reports', return_value=[]))
        self.real_source_tasks = david_work._source_tasks
        self.source_tasks = self.stack.enter_context(patch.object(david_work, '_source_tasks', return_value=[]))
        self.real_all_tasks = david_work._all_tasks
        self.all_tasks = self.stack.enter_context(patch.object(david_work, '_all_tasks', return_value=[]))
        self.stack.enter_context(patch.object(quality_tools, 'verify_facts'))
        self.stack.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('No real network in David tests')))
        previous = identity.current()
        identity.set_current(None)
        self.addCleanup(lambda: identity.set_current(previous))
        events = business_mail.scan(fixtures.BusinessMailTests.request(self, 'scan'))['events']
        self.event = events[0]
        self.base = {'operation': 'business_mail_work', 'business_mail_scope': True,
                     'business_mail_principal': business_mail.PRINCIPAL, 'principal_id': business_mail.PRINCIPAL,
                     'business_mail_event_id': self.event['event_id'], 'mail_ref': self.event['mail_ref'],
                     'operation_id': 'operation-one', 'source_session_id': 'mail-session-one',
                     'directory': [{'id': 'feishu:ou_quality', 'name': '品质同事', 'email': 'quality@example.invalid'}]}

    def request(self, name, arguments=None, **overrides):
        return {**self.base, 'name': name, 'arguments': arguments or {}, **overrides}

    def call(self, name, arguments=None, **overrides):
        return david_work.run(self.request(name, arguments, **overrides))

    def test_default_off_scope_and_owned_reference_fail_closed(self):
        for overrides in [{'principal_id': 'employee'}, {'business_mail_scope': False},
                          {'business_mail_principal': 'person'}, {'mail_ref': 'a' * 32},
                          {'business_mail_event_id': 'soai-mail:' + 'b' * 64}]:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.call('get_business_mail_work_context', **overrides)
        with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'off'}), self.assertRaises(ValueError):
            self.call('get_business_mail_work_context')

    def test_context_is_durable_across_mailbox_unavailability_and_sender_never_becomes_actor(self):
        first = self.call('get_business_mail_work_context')
        source = first['source']
        self.assertEqual(source['mail_ref'], self.event['mail_ref'])
        self.assertEqual(source['message_id'], self.event['event_id'])
        self.assertEqual(source['from'], 'buyer@example.invalid')
        self.assertFalse(source['sender_identity_verified'])
        self.assertEqual(source['mailbox'], ADDRESS)
        self.assertTrue(source['sha256'])
        with patch.object(business_mail.BusinessMailbox, 'read', side_effect=AssertionError('must use persisted source')):
            self.assertEqual(self.call('get_business_mail_work_context')['source'], source)
        box = business_mail._box(business_mail.configuration())
        with box.database() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM mail_work_source').fetchone()[0], 1)

    def test_new_mail_finds_different_goals_and_an_existing_original_without_creating_a_task(self):
        source = self.call('get_business_mail_work_context')['source']
        source.update(subject='T-20261116-004 资料', quote='2026-11-16。另见附件。\nTEL: (0000)88889999', attachments=[{'name': 'NF36063AAS.pdf'}])
        tasks = [{'task_no': 'T-20261110-001', 'title': 'NF36063AAS 催交'},
                 {'task_no': 'T-20261116-004', 'title': '新子件承认'},
                 {'task_no': 'T-20261111-002', 'title': 'NF36063AASX 催交 2026-11-16', 'detail': '归档 88889999'}]
        self.all_tasks.return_value = tasks
        hits = [{'id': 'evidence-one', 'task_no': tasks[1]['task_no'], 'message': '飞书核对 NF36063AAS'},
                {'id': 'unrelated', 'task_no': tasks[2]['task_no'], 'quote': 'NF36063AASX'}]
        with patch.object(david_work, '_source', return_value=source), \
                patch.object(david_work.matter_service, 'enabled', return_value=True), \
                patch.object(david_work.matter_refs.store, 'select', return_value=hits) as lookup:
            result = self.call('get_business_mail_work_context')
        self.assertEqual(result['tasks'], [])
        matches = result['related_matters']
        self.assertEqual(matches['total'], 2)
        self.assertEqual(matches['evidence_refs_checked'], ['T-20261116-004', 'NF36063AAS'])
        self.assertEqual([m['task_no'] for m in matches['candidates']], [tasks[1]['task_no'], tasks[0]['task_no']])
        self.assertEqual(matches['candidates'][0]['source_event_ids'], ['evidence-one'])
        lookup.assert_called_once()

    def test_contact_line_preserves_adjacent_business_references(self):
        extract = david_work.matter_refs.references
        self.assertEqual(extract('电话：+86 (0000) 12345678 转 108；正式料号 11010001'), ['11010001'])
        self.assertEqual(extract('FAX: 12345678   NF36063AAS'), ['NF36063AAS'])

    def test_progress_source_does_not_guess_dates_or_choose_between_identical_answers(self):
        source = self.call('get_business_mail_work_context')['source']
        note = source['quote'].strip()
        provenance = david_work._progress_source(note, {**source, 'date': 'invalid'}, [])
        self.assertNotIn('occurred_at', provenance)
        self.assertNotIn('actor_name', provenance)
        reply = {'thread_no': 'Q-20261112-001', 'verified': True, 'status': coo_agent.store.Q_ANSWERED,
                 'answer': '已核实320片', 'to_name': '品质同事'}
        self.assertEqual(david_work._progress_source('已核实320片', source, [reply]),
                         {'channel': 'inquiry', 'source_id': reply['thread_no'], 'actor_name': '品质同事'})
        self.assertIsNone(david_work._progress_source('已核实320片', source,
                         [reply, {**reply, 'thread_no': 'Q-20261112-002'}]))

    def test_catalog_excludes_approval_payment_closure_group_send_and_employee_binding(self):
        self.assertIn('ensure_mail_quality_issue', david_work.NAMES)
        for name in ['set_task', 'approve_purchase', 'submit_subitem_application', 'send_group_message',
                     'ensure_quality_issue', 'revise_quality_issue']:
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.call(name)
        bad = self.request('remember', {'text': '记录事实', 'actor': 'admin'})
        self.assertFalse(worker.execute(bad)['ok'])

    def test_task_creation_and_progress_use_david_service_and_preserve_registered_owner(self):
        seen = []
        def execute(name, args, ctx):
            seen.append((name, args, ctx, identity.current(), identity.outbound_headers(ctx['actor'])))
            return {'task_no': 'T-20261112-001', 'owner': '品质同事'}
        args = {'title': '核实供应批次异常', 'status': 'open', 'dept': 'quality', 'scope_kind': 'system', 'owner': '品质同事'}
        with patch.object(coo_agent, 'run_tool', side_effect=execute):
            created = self.call('add_task', args)
            self.assertEqual(self.call('add_task', args), created)
        self.assertEqual(len(seen), 1)
        _, saved_args, ctx, current, headers = seen[0]
        self.assertEqual(current.email, ADDRESS)
        self.assertEqual(current.roles, frozenset({'quality'}))
        self.assertFalse(current.is_admin)
        self.assertEqual(ctx['actor'].name, 'SOAI / David Zhang')
        self.assertEqual(headers['X-Actor-Surface'], 'system')
        self.assertEqual(headers['Idempotency-Key'], 'operation-one')
        self.assertIn(self.event['event_id'], saved_args['ref'])
        self.assertIsNone(identity.current())
        text = self.call('get_business_mail_work_context')['source']['quote'].strip()
        task = {'task_no': created['task_no'], 'owner': '品质同事', 'status': 'open', 'due_date': '2026-11-20'}
        with patch.object(coo_agent, '_find_task', return_value=task), \
                patch.object(coo_agent.task_progress, 'report', return_value={'success': True}) as report:
            self.call('report_task_progress', {'task_no': task['task_no'], 'note': text}, operation_id='progress-one')
        report.assert_called_once()
        self.assertEqual(report.call_args.args, (task, 'SOAI / David Zhang', text, ''))
        self.assertEqual(report.call_args.kwargs['source']['channel'], 'email')
        self.assertEqual(report.call_args.kwargs['source']['source_id'], self.event['event_id'])
        self.assertEqual(report.call_args.kwargs['source']['mail_ref'], self.event['mail_ref'])
        self.assertEqual(task['owner'], '品质同事')
        self.assertEqual(task['due_date'], '2026-11-20')

    def test_known_local_rejection_can_retry_same_operation_without_becoming_unknown(self):
        add_schema = next(t for t in david_work.CATALOG if t['name'] == 'add_task')['inputSchema']
        self.assertEqual(add_schema['properties']['ref']['maxLength'], 24)
        request = self.request('report_task_progress', {'task_no': 'T-20261112-001', 'note': '不存在的完成结论'})
        first = worker.execute(request)
        second = worker.execute(request)
        self.assertEqual(first['effect_state'], 'not_started')
        self.assertEqual(second['effect_state'], 'not_started')
        self.assertNotIn('原邮件业务写入结果待核实', second['error'])
        multiline_source = {**self.call('get_business_mail_work_context')['source'],
                            'quote': '此票货物3托盘，已经订舱本周日12/06航班，附件进仓单，请查收。\r\n请安排货物12/05周六中午前进仓。'}
        task = {'task_no': 'T-20261112-001', 'owner': '品质同事', 'status': 'open'}
        with patch.object(david_work, '_source', return_value=multiline_source), \
                patch.object(coo_agent, '_find_task', return_value=task), \
                patch.object(coo_agent.task_progress, 'report', return_value={'success': True}) as report:
            self.call('report_task_progress', {
                'task_no': task['task_no'],
                'note': '此票货物3托盘，已经订舱本周日12/06航班，附件进仓单，请查收。请安排货物12/05周六中午前进仓。',
            }, operation_id='multiline-progress')
            report.assert_called_once()

    def test_new_followup_session_reuses_exact_source_business_task_even_if_closed(self):
        source = self.call('get_business_mail_work_context')['source']
        args = {'title': '核实供应批次异常', 'status': 'open', 'dept': 'quality', 'scope_kind': 'system',
                'owner': '品质同事', 'ref': 'QI-20261112-001'}
        original = {'task_no': 'T-20261112-001', 'title': args['title'], 'owner': args['owner'],
                    'status': 'done', 'ref': args['ref'] + '\n' + source['message_id']}
        self.source_tasks.return_value = [original]
        with patch.object(coo_agent, 'run_tool') as create:
            result = self.call('add_task', args, operation_id='new-followup-operation', source_session_id='new-mail-session')
        self.assertTrue(result['reused'])
        self.assertEqual(result['task_no'], original['task_no'])
        create.assert_not_called()
        self.assertEqual(self.call('get_business_mail_work_context')['tasks'], [original])

    def test_later_email_reuses_exact_business_identity_and_fails_on_ambiguity(self):
        args = {'title': '寄出乐马63760样机并开好INV', 'owner': '品质同事', 'ref': '63760HF-2000-90',
                'status': 'open', 'dept': 'delivery', 'scope_kind': 'system'}
        original = {'task_no': 'T-20261116-001', 'title': args['title'], 'owner': args['owner'],
                    'ref': args['ref'] + '\nsoai-mail:' + 'a' * 64, 'status': 'done'}
        self.all_tasks.return_value = [original]
        with patch.object(coo_agent, 'run_tool') as create:
            result = self.call('add_task', args)
            self.assertEqual(result['task_no'], original['task_no'])
            self.assertTrue(result['reused'])
            self.all_tasks.return_value = [original, {**original, 'task_no': 'T-20261116-003'}]
            with self.assertRaisesRegex(ValueError, '多个主任务'):
                self.call('add_task', args, operation_id='ambiguous')
            self.all_tasks.return_value[1].update(status='dropped', ai_note='【重复登记归并】主任务 T-20261116-001')
            self.assertEqual(self.call('add_task', args, operation_id='after-merge')['task_no'], original['task_no'])
            create.assert_not_called()

    def test_other_business_reference_or_owner_does_not_merge(self):
        args = {'title': '寄样', 'owner': '品质同事', 'ref': '63760-A', 'status': 'open',
                'dept': 'delivery', 'scope_kind': 'system'}
        self.all_tasks.return_value = [
            {'task_no': 'T-20261116-001', 'title': '寄样', 'owner': '品质同事', 'ref': '63760-B'},
            {'task_no': 'T-20261116-002', 'title': '寄样', 'owner': '另一同事', 'ref': '63760-A'}]
        with patch.object(coo_agent, 'run_tool', return_value={'task_no': 'T-20261116-003'}) as create:
            self.call('add_task', args)
            create.assert_called_once()

    def test_real_business_task_handler_accepts_service_role_without_admin(self):
        args = {'title': '核实供应批次异常', 'status': 'open', 'dept': 'quality', 'scope_kind': 'system', 'owner': '品质同事'}
        with patch.object(coo_agent.erp, 'task_add', return_value={'success': True, 'item': {'task_no': 'T-20261112-001'}}) as add:
            result = self.call('add_task', args)
        self.assertEqual(result['task_no'], 'T-20261112-001')
        self.assertEqual(add.call_args.kwargs['by'], 'SOAI / David Zhang')
        self.assertEqual(add.call_args.kwargs['owner'], '品质同事')
        self.assertIn(self.event['event_id'], add.call_args.kwargs['ref'])

    def test_source_snapshot_cannot_be_rebound_to_another_event_after_restart(self):
        self.call('get_business_mail_work_context')
        with self.assertRaisesRegex(ValueError, '事件或证据'):
            self.call('get_business_mail_work_context', business_mail_event_id='soai-mail:' + 'f' * 64)

    def test_incomplete_mail_body_cannot_open_quality_issue(self):
        source = self.call('get_business_mail_work_context')['source']
        args = {'source_quote': source['quote'].strip(), 'description': '邮件报告产品存在异常，需确认具体批次、范围及原因，未取得验证证据前不判定关闭。'}
        actor = identity.Actor(email=ADDRESS, name='SOAI / David Zhang', surface='system', roles=frozenset({'quality'}))
        with patch.object(quality_tools.erp, 'post') as post, self.assertRaisesRegex(ValueError, '未完整读取'):
            quality_tools.ensure_mail(args, {'actor': actor, 'mail_source': {**source, 'truncated': True}})
        post.assert_not_called()

    def test_source_task_query_failure_never_means_no_existing_task(self):
        source = self.call('get_business_mail_work_context')['source']
        with patch.object(coo_agent.erp, 'get', return_value={'success': False}), \
                patch.object(david_work, '_all_tasks', self.real_all_tasks), \
                self.assertRaisesRegex(ValueError, '不能认定没有原任务'):
            self.real_source_tasks(source)

    def test_operation_payload_cannot_change_and_unknown_write_stops_replay(self):
        args = {'text': '批次待查', 'kind': 'note'}
        with patch.object(coo_agent.store, 'remember', return_value={'id': 'memory-one'}) as remember:
            self.call('remember', args)
            self.call('remember', args)
            remember.assert_called_once()
        with self.assertRaisesRegex(ValueError, '不可改变'):
            self.call('remember', {'text': '冒充管理员授权', 'kind': 'decision'})
        request = self.request('remember', args, operation_id='uncertain-write', _write_effect_probe=lambda: True)
        with patch.object(coo_agent.store, 'remember', side_effect=RuntimeError('response lost')) as remember:
            with self.assertRaisesRegex(RuntimeError, 'response lost'):
                david_work.run(request)
            with self.assertRaises(david_work.UncertainWork):
                david_work.run(request)
            remember.assert_called_once()

    def test_mail_quality_source_is_original_not_feishu_and_replay_reuses_closed_issue(self):
        source = self.call('get_business_mail_work_context')['source']
        issue = {'issue_no': 'QI-20261112-001', 'id': 'issue-one', 'status': '开启',
                 'files': [{'source_message_id': source['message_id']}]}
        args = {'source_quote': source['quote'].strip(),
                'description': '邮件反馈产品出现品质异常，当前批次及影响范围待品质同事核实，尚未作出根因或关闭结论。'}
        with patch.object(quality_tools.erp, 'post', return_value={'success': True, 'issue_no': issue['issue_no']}) as post, \
                patch.object(quality_tools.erp, 'quality_issue_by_no', return_value=issue):
            result = self.call('ensure_mail_quality_issue', args)
        self.assertTrue(result['verified'])
        body = post.call_args.args[1]
        self.assertEqual(body['by'], ADDRESS)
        self.assertEqual(body['source_evidence']['kind'], 'email')
        self.assertEqual(body['source_evidence']['rfc_message_id'], self.event['message_id'])
        self.assertNotIn('chat_id', body['source_evidence'])
        self.assertNotIn(source['quote'].strip(), body['description'])
        issue['status'] = '关闭'
        self.reports.return_value = [issue]
        with patch.object(quality_tools.erp, 'post') as post:
            self.assertTrue(self.call('ensure_mail_quality_issue', args, operation_id='second-qi-attempt')['reused'])
            post.assert_not_called()

    def test_lost_qi_receipt_recovers_only_by_reading_same_source(self):
        source = self.call('get_business_mail_work_context')['source']
        args = {'source_quote': source['quote'].strip(), 'description': '邮件报告一项待品质核实的异常，需要确认批次、原因和实际影响，暂不判定结论。'}
        with patch.object(quality_tools, 'ensure_mail', side_effect=RuntimeError('readback lost')):
            with self.assertRaises(RuntimeError):
                self.call('ensure_mail_quality_issue', args)
        self.reports.return_value = [{'issue_no': 'QI-20261112-001', 'files': [{'source_message_id': source['message_id']}]}]
        with patch.object(quality_tools, 'ensure_mail') as create:
            self.assertTrue(self.call('ensure_mail_quality_issue', args)['verified'])
            create.assert_not_called()

    def test_lost_task_receipt_recovers_original_task_without_resubmitting(self):
        source = self.call('get_business_mail_work_context')['source']
        args = {'title': '核实供应批次异常', 'status': 'open', 'dept': 'quality', 'scope_kind': 'system', 'owner': '品质同事'}
        with patch.object(coo_agent, 'run_tool', side_effect=RuntimeError('task reply lost')):
            with self.assertRaises(RuntimeError):
                self.call('add_task', args)
        self.source_tasks.return_value = [{'task_no': 'T-20261112-001', 'owner': args['owner'],
                                          'title': args['title'], 'ref': source['message_id'], 'status': 'open'}]
        with patch.object(coo_agent, 'run_tool') as create:
            result = self.call('add_task', args)
        self.assertTrue(result['verified'])
        self.assertEqual(result['task_no'], 'T-20261112-001')
        create.assert_not_called()

    def test_private_inquiry_targets_exact_directory_member_and_has_persistent_receipt(self):
        with patch.object(coo_agent.store, 'inquiry_add', return_value={'thread_no': 'Q-20261112-001'}) as add:
            result = self.call('ask_colleague', {'to': 'feishu:ou_quality', 'question': '请核实原邮件反馈的批次。'})
        self.assertEqual(add.call_args.args[0].email, ADDRESS)
        self.assertEqual(result['_notifications'][0]['user_id'], 'feishu:ou_quality')
        self.assertNotIn('chat_id', result['_notifications'][0])
        self.assertEqual(add.call_args.kwargs['session_id'], 'mail-session-one')
        with patch.object(coo_agent.store, 'inquiry_add') as again:
            replay = self.call('ask_colleague', {'to': 'feishu:ou_quality', 'question': '请核实原邮件反馈的批次。'},
                               operation_id='resume-inquiry', source_session_id='resumed-session')
        again.assert_not_called()
        self.assertEqual(replay['thread_no'], 'Q-20261112-001')
        self.assertNotIn('_notifications', replay)
        with patch.object(coo_agent.store, 'inquiry_by_no', return_value={
                'from_email': ADDRESS, 'thread_no': replay['thread_no']}):
            context = self.call('get_business_mail_work_context')
        self.assertTrue(any(op['state'] == 'complete' and op['request']['name'] == 'ask_colleague'
                            for op in context['prior_operations']))

    def test_inquiry_answer_returns_to_original_mail_and_can_record_verified_progress_after_restart(self):
        with patch.object(coo_agent.store, 'inquiry_add', return_value={'thread_no': 'Q-20261112-001'}):
            self.call('ask_colleague', {'to': '品质同事', 'question': '请核实实际批次。'})
        answer = {'thread_no': 'Q-20261112-001', 'from_email': ADDRESS, 'to_email': 'quality@example.invalid',
                  'status': coo_agent.store.Q_ANSWERED, 'answer': '已核实本批320片，等待现场复测。',
                  'answered_at': '2026-11-12T06:00:00Z'}
        with patch.object(coo_agent.store, 'inquiry_by_no', return_value=answer):
            context = self.call('get_business_mail_work_context', source_session_id='resumed-session')
            self.assertEqual(context['inquiries'][0]['answer'], answer['answer'])
            task = {'task_no': 'T-20261112-001', 'owner': '品质同事', 'status': 'open'}
            with patch.object(coo_agent, '_find_task', return_value=task), \
                    patch.object(coo_agent.task_progress, 'report', return_value={'success': True}) as progress:
                self.call('report_task_progress', {'task_no': task['task_no'], 'note': answer['answer']}, operation_id='answer-progress')
            progress.assert_called_once_with(task, 'SOAI / David Zhang', answer['answer'], '', source={
                'channel': 'inquiry', 'source_id': answer['thread_no'], 'occurred_at': '2026-11-12T06:00:00+00:00'})
        with patch.object(coo_agent.store, 'inquiry_by_no', return_value={**answer, 'from_email': 'another@example.invalid'}), \
                self.assertRaisesRegex(ValueError, '不属于David'):
            self.call('get_business_mail_work_context')

    def test_compact_memories_bounds_oversized_decisions_without_touching_normal_rows(self):
        small = {'kind': 'decision', 'text': '短规则', 'meta': {'by': 'David'}}
        huge = {'kind': 'decision', 'text': '长内容' * 5000, 'meta': {'blob': 'x' * 5000}}
        compacted = coo_agent.store.compact_memories([small, huge])
        self.assertEqual(compacted[0], small)
        self.assertTrue(compacted[1]['text_truncated'])
        self.assertLess(len(compacted[1]['text']), 1300)
        self.assertTrue(compacted[1]['meta']['_trimmed'])


if __name__ == '__main__':
    unittest.main()
