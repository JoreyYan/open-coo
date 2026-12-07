"""Offline progress-to-reminder checks; no production reads, writes or messages."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from jsonschema import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'coo'))
from business import BusinessTools
import agent
import items
import remind
import task_board
import task_progress

TASK = {'id': 1, 'task_no': 'T-20261015-001', 'title': '确认审批进度',
        'status': 'open', 'owner': '验收人员', 'due_date': '2026-10-17', 'overdue_days': 1}
ROW = {'id': 59, 'item_key': 'operator@example.invalid|T-20261015-001',
       'owner_key': 'operator@example.invalid', 'owner_name': '验收人员',
       'ref': 'T-20261015-001', 'state': 'open', 'history': [],
       'updated_at': '2026-10-16T00:00:00Z', 'nudge_count': 4}
AT = '2026-10-18T09:27:00+08:00'
NOW = datetime.fromisoformat(AT)


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.net = patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP forbidden'))
        self.net.start(); self.addCleanup(self.net.stop)

    def test_verified_owner_aliases_merge_once_and_allow_progress_without_deleting_history(self):
        primary = {**deepcopy(ROW), 'source': 'task', 'owner_email': 'operator@example.invalid'}
        alias = {**deepcopy(primary), 'id': 60, 'item_key': 'feishu:ou_owner|' + TASK['task_no'],
                 'owner_key': 'feishu:ou_owner', 'owner_email': 'feishu:ou_owner',
                 'history': [{'at': AT, 'kind': 'progress', 'text': '原始飞书回复'}]}
        rows = [primary, alias]
        people = [{'id': 'feishu:ou_owner', 'feishuOpenId': 'ou_owner', 'name': TASK['owner'],
                   'email': 'operator@example.invalid', 'emails': [], 'active': True}]
        def save(_table, where, values):
            row = next(r for r in rows if str(r['id']) == where.get('id', '').removeprefix('eq.')) if 'id' in where else primary
            if 'updated_at' in where and row['updated_at'] != where['updated_at'].removeprefix('eq.'):
                return None
            row.update(deepcopy(values))
            return deepcopy(row)
        with patch.object(task_progress, 'read', side_effect=lambda: deepcopy(rows)), \
                patch.object(task_progress.store, '_patch', side_effect=save), patch.object(items, '_iso', return_value=AT):
            result = task_progress.reconcile_owners([TASK], people)
            self.assertEqual(len(result), 1)
            self.assertEqual(alias['state'], 'closed')
            self.assertEqual(alias['close_reason'], task_progress.MERGED_PREFIX + primary['item_key'])
            self.assertEqual(primary['history'][-1]['source_history'][0]['text'], '原始飞书回复')
            self.assertEqual(len(task_progress.reconcile_owners([TASK], people)), 0)
            receipt = task_progress.report(TASK, '验收人员', '已继续推进')
        self.assertTrue(receipt['success'])
        self.assertEqual(len(rows), 2)
        self.assertEqual(alias['history'][0]['text'], '原始飞书回复')

    def test_duplicate_owners_need_exact_directory_accounts_and_manual_closures_are_not_ignored(self):
        primary = {**deepcopy(ROW), 'source': 'task'}
        alias = {**deepcopy(primary), 'id': 60, 'item_key': 'other|' + TASK['task_no'], 'owner_key': 'other'}
        people = [{'id': 'feishu:ou_owner', 'name': TASK['owner'], 'email': 'operator@example.invalid', 'active': True}]
        with patch.object(task_progress, 'read', return_value=[primary, alias]), patch.object(task_progress.store, '_patch') as write:
            self.assertEqual(task_progress.reconcile_owners([TASK], people), [])
            alias['owner_key'] = 'operator@example.invalid'
            self.assertEqual(task_progress.reconcile_owners([TASK], people + [{**people[0], 'id': 'different-person'}]), [])
            alias.update(state='closed', close_reason='负责人明确取消')
            with self.assertRaises(ValueError):
                task_progress.report(TASK, '验收人员', '不能覆盖人工关闭决定')
        write.assert_not_called()

    def tools(self, roles=()):
        return BusinessTools({'email': 'operator@example.invalid', 'name': '验收人员',
                              'roles': list(roles), 'surface': 'erp', 'allow_send': False}, source_message='进展')

    def report(self, row=None, **kwargs):
        row = deepcopy(ROW if row is None else row)
        def save(_table, where, values):
            self.assertEqual(where['updated_at'], 'eq.' + row['updated_at'])
            row.update(values)
            return row
        with patch.object(task_progress, 'read', return_value=[row]), \
                patch.object(task_progress.items, '_iso', return_value=AT), \
                patch.object(task_progress.store, '_patch', side_effect=save):
            result = task_progress.report(TASK, '验收人员', '已联系客户，正在沟通。', **kwargs)
        return result, row

    def test_report_retains_deadline_and_completion_and_is_visible_to_board(self):
        task = deepcopy(TASK)
        result, row = self.report(waiting_on='客户确认')
        self.assertTrue(result['success'])
        self.assertEqual(TASK, task)
        self.assertEqual(result['due_date'], '2026-10-17')
        self.assertEqual(result['task_status'], 'open')
        self.assertEqual(row['state'], 'waiting')
        sources = {'harness_task': [task], 'coo_open_item': [row], 'ai_inquiry': []}
        with patch.object(task_board, 'read_table', side_effect=lambda table: sources[table]):
            board = task_board.build(lambda: [], NOW)
        self.assertEqual(len(board['items']), 1)
        self.assertEqual(board['items'][0]['status'], 'waiting')
        self.assertTrue(board['items'][0]['overdue'])
        self.assertEqual(board['items'][0]['history'][-1]['text'], '已联系客户，正在沟通。')

    def test_report_is_not_a_new_deadline_or_a_completion_promise(self):
        result, row = self.report()
        self.assertEqual(row['state'], 'open')
        self.assertNotIn('due_at', row)
        self.assertNotIn('next_nudge_at', row)
        self.assertNotIn('done', str(result))

    def test_waiting_reminder_keeps_progress_without_personal_overdue_accusation(self):
        _, row = self.report(waiting_on='客户确认')
        item = remind._task_item(TASK, 'task', task_progress.latest(row), date(2026, 10, 19))
        person = {'name': '验收人员', 'items': [item]}
        text = remind.render_person(person, '2026-10-19')
        self.assertIn('原截止 2026-10-17', text)
        self.assertIn('已联系客户，正在沟通', text)
        self.assertIn('等待：客户确认', text)
        self.assertNotIn('已逾期', text)
        self.assertNotIn('待关注:', text)
        self.assertEqual(item['pri'], 2)
        self.assertIsNone(remind.render_evening(person, '2026-10-19'))

    def test_today_report_satisfies_evening_check_without_ignoring_unreported_tasks(self):
        _, row = self.report()
        event = task_progress.latest(row)
        current = remind._task_item(TASK, 'task', event, NOW.date())
        tomorrow = remind._task_item(TASK, 'task', event, NOW.date() + timedelta(days=1))
        unreported = remind._task_item(TASK, 'task', None, NOW.date())
        self.assertIsNone(remind.render_evening({'items': [current]}, '2026-10-18'))
        for task in (tomorrow, unreported):
            self.assertIn('同步进展', remind.render_evening({'items': [task]}, '2026-10-19'))
        # China day, not the raw UTC date.
        event = {**event, 'at': '2026-10-17T17:27:00Z'}
        self.assertTrue(remind._task_item(TASK, 'task', event, NOW.date())['reported_today'])

    def test_unchanged_report_is_idempotent_and_concurrent_change_fails(self):
        _, row = self.report(waiting_on='客户确认')
        with patch.object(task_progress, 'read', return_value=[row]), patch.object(task_progress.store, '_patch') as write:
            self.assertTrue(task_progress.report(TASK, '验收人员', '已联系客户，正在沟通。', '客户确认')['reused'])
            write.assert_not_called()
        with patch.object(task_progress, 'read', return_value=[ROW]), \
                patch.object(task_progress.store, '_patch', return_value=None):
            with self.assertRaisesRegex(RuntimeError, '未确认保存'):
                task_progress.report(TASK, '验收人员', '有新进展')

    def test_ownership_closed_work_and_blank_reports_are_rejected(self):
        with patch.object(agent.erp, 'tasks', return_value=[{**TASK, 'owner': '其他人'}]), \
                patch.object(task_progress, 'report') as write:
            self.assertIn('error', self.tools().execute('report_task_progress', {'task_no': TASK['task_no'], 'note': '进展'}))
            write.assert_not_called()
        for task, row, note in [({**TASK, 'status': 'done'}, ROW, '进展'),
                                (TASK, {**ROW, 'state': 'dropped'}, '进展'), (TASK, ROW, '   ')]:
            with self.subTest(task=task, row=row), patch.object(task_progress, 'read', return_value=[row]):
                with self.assertRaises(ValueError):
                    task_progress.report(task, '验收人员', note)

    def test_progress_read_failure_stops_reminders(self):
        facts = {'success': True, 'stored': [TASK]}
        with patch.object(remind.identity, '_directory', return_value={'by_name': {'验收人员': 'operator@example.invalid'}}), \
                patch.object(task_progress, 'read', side_effect=RuntimeError('unavailable')):
            with self.assertRaises(RuntimeError):
                remind.build(facts, NOW.date())

    def test_read_all_pages_and_reject_malformed_progress(self):
        with patch.object(task_progress.store, 'ok', return_value=True), \
                patch.object(task_progress.store, 'select', side_effect=[[ROW] * 500, [ROW]]) as select:
            self.assertEqual(len(task_progress.read()), 501)
            self.assertEqual(select.call_args.args[1]['offset'], '500')
        with self.assertRaises(ValueError):
            task_progress.latest({'history': [{'kind': 'progress', 'at': 'invalid', 'text': '报告'}]})

    def test_latest_and_task_snapshot_sanitize_legacy_source_without_mutating_history(self):
        for source in [{'channel': 'feishu', 'source_id': 'om_actual', 'internal_secret': 'hidden'},
                       {'channel': [], 'source_id': 'om_actual'}]:
            with self.subTest(source=source):
                row = {**deepcopy(ROW), 'history': [{'kind': 'progress', 'at': AT, 'text': '已核实', 'source': source}]}
                original = deepcopy(row)
                event = task_progress.for_task([row], TASK)
                self.assertNotIn('source', event)
                self.assertNotIn('hidden', str(event))
                self.assertEqual(row, original)
                self.assertIsNot(event, row['history'][0])
        row = {'history': [{'kind': 'progress', 'at': AT, 'text': '已核实',
                            'source': {'channel': 'feishu', 'source_id': 'om_actual',
                                       'occurred_at': '2026-10-16T02:00:00Z'}}]}
        event = task_progress.latest(row)
        self.assertEqual(event['source']['occurred_at'], '2026-10-16T02:00:00+00:00')
        self.assertEqual(row['history'][0]['source']['occurred_at'], '2026-10-16T02:00:00Z')
        self.assertIsNot(event['source'], row['history'][0]['source'])

    def test_source_json_is_stable_across_process_hash_seeds_and_input_key_order(self):
        sources = [
            {'channel': 'email', 'source_id': 'soai-mail:' + 'a' * 64, 'mail_ref': 'b' * 32,
             'actor_name': '验收人员', 'actor_id': 'operator@example.invalid',
             'chat_id': 'thread_reference', 'occurred_at': '2026-10-16T02:00:00Z'},
            {'channel': 'feishu', 'source_id': 'om_actual', 'chat_id': 'oc_group',
             'actor_name': '验收人员', 'actor_id': 'ou_actual', 'mail_ref': None},
            {'channel': 'inquiry', 'source_id': 'Q-20261016-001', 'actor_name': ''},
            {'channel': 'wecom', 'source_id': 'wecom_actual', 'actor_id': 'verified_user'},
        ]
        expected = deepcopy(sources)
        expected[0]['occurred_at'] = '2026-10-16T02:00:00+00:00'
        expected[1].pop('mail_ref')
        expected[2].pop('actor_name')
        inputs = sources + [dict(reversed(list(source.items()))) for source in sources]
        script = (
            'import json, sys\n'
            'from unittest.mock import patch\n'
            'sys.path.insert(0, "coo")\n'
            'with patch("requests.sessions.Session.request", side_effect=AssertionError("External HTTP forbidden")):\n'
            '    import task_progress\n'
            '    print(json.dumps([task_progress.normalize_source(source) for source in json.load(sys.stdin)]))\n'
        )
        outputs = []
        for seed in ('0', '1', '2', '42', '12345'):
            with self.subTest(seed=seed):
                process = subprocess.run(
                    [sys.executable, '-c', script], input=json.dumps(inputs), text=True,
                    capture_output=True, check=True, timeout=30,
                    cwd=Path(__file__).resolve().parents[1],
                    env={**os.environ, 'PYTHONHASHSEED': seed, 'PYTHONIOENCODING': 'utf-8'},
                )
                self.assertEqual(json.loads(process.stdout), expected + expected)
                outputs.append(process.stdout)
        self.assertEqual(len(set(outputs)), 1, 'The same progress must serialize identically in every worker')
        serialized = json.loads(outputs[0])
        self.assertEqual(json.dumps(serialized[:len(sources)]), json.dumps(serialized[len(sources):]))

    def test_first_report_uses_verified_owner_account_and_can_clear_waiting(self):
        with patch.object(task_progress, 'read', return_value=[]), \
                patch.object(task_progress.identity, 'email_of', return_value='operator@example.invalid'), \
                patch.object(task_progress.store, 'insert', side_effect=lambda _table, value: value) as write:
            task_progress.report(TASK, '管理员', '已提交资料')
            self.assertEqual(write.call_args.args[1]['item_key'], ROW['item_key'])
        _, row = self.report(waiting_on='客户确认')
        with patch.object(task_progress, 'read', return_value=[row]), \
                patch.object(task_progress.store, '_patch', side_effect=lambda _t, _w, value: value) as write:
            result = task_progress.report(TASK, '验收人员', '客户已回复，正在整理结果')
            self.assertEqual(result['progress']['waiting_on'], '')
            self.assertEqual(write.call_args.args[2]['state'], 'open')
            self.assertEqual(len(write.call_args.args[2]['history']), 2)

    def test_lists_show_saved_progress_only_on_matching_responsibility(self):
        _, row = self.report(waiting_on='客户确认')
        with patch.object(agent.erp, 'tasks', return_value=[TASK]), \
                patch.object(task_progress, 'read', return_value=[row]):
            listed = self.tools().execute('list_tasks', {})
            self.assertEqual(listed[0]['progress']['waiting_on'], '客户确认')
        self.assertIsNone(task_progress.for_task([row], {**TASK, 'owner': '其他人'}))

    def test_native_reports_quote_current_user_evidence_before_any_write(self):
        binding = {'email': 'operator@example.invalid', 'name': '验收人员',
                   'roles': [], 'surface': 'erp', 'allow_send': False}
        tools = BusinessTools(binding, source_message='已联系客户，正在沟通。等待客户确认。不改日期。')
        with self.assertRaisesRegex(ValueError, '绑定当前用户原文'):
            BusinessTools(binding).execute('report_task_progress', {'task_no': TASK['task_no'], 'note': '进展'})
        with patch.object(agent, 'run_tool', return_value={'success': True}) as execute:
            for note, waiting_on in [('2026-10-17 已获客户批准', ''), ('已联系客户，正在沟通。', '孙一鸣审批')]:
                with self.subTest(note=note, waiting_on=waiting_on), self.assertRaisesRegex(ValueError, '用户原话'):
                    tools.execute('report_task_progress', {'task_no': TASK['task_no'], 'note': note, 'waiting_on': waiting_on})
            execute.assert_not_called()
            self.assertTrue(tools.execute('report_task_progress', {'task_no': TASK['task_no'],
                'note': '已联系客户，正在沟通。', 'waiting_on': '客户确认'})['success'])

    def test_old_nudge_count_does_not_escalate_a_report_as_nonresponse(self):
        _, row = self.report(waiting_on='客户确认')
        with patch.object(items, 'all_items', return_value=[row]):
            self.assertFalse(items.scan(NOW)['escalate'])

    def test_sourced_report_keeps_original_time_reporter_and_deadline(self):
        source = {'channel': 'feishu', 'source_id': 'om_actual', 'chat_id': 'oc_group',
                  'actor_name': '验收人员', 'occurred_at': '2026-10-16T02:00:00Z'}
        result, row = self.report(source=source)
        event = result['progress']
        self.assertEqual(event['source']['source_id'], 'om_actual')
        self.assertEqual(event['source']['occurred_at'], '2026-10-16T02:00:00+00:00')
        self.assertEqual(event['at'], AT)
        self.assertEqual(event['by'], '验收人员')
        self.assertEqual(result['task_status'], 'open')
        self.assertEqual(result['due_date'], TASK['due_date'])
        data = {'harness_task': [TASK], 'coo_open_item': [row], 'ai_inquiry': []}
        with patch.object(task_board, 'read_table', side_effect=lambda table: data[table]):
            item = task_board.build(lambda: [], NOW)['items'][0]
        self.assertTrue(item['overdue'])
        self.assertEqual(item['history'][-1]['by'], '验收人员')
        evidence = item['progress_evidence'][0]
        self.assertEqual(evidence['reported_at'], AT)
        self.assertEqual(evidence['occurred_at'], '2026-10-16T02:00:00+00:00')
        self.assertEqual(evidence['source'], event['source'])
        self.assertFalse(item['communications'])

    def test_older_document_supplements_an_independent_current_report(self):
        _, row = self.report()
        previous = task_progress.latest(row)
        source = {'channel':'feishu', 'source_id':'doc-passage:'+'3'*64, 'uri':'https://test.feishu.cn/docx/ABC'}
        result, row = self.report(row=row, source=source, preserve_current=True)
        self.assertEqual('progress-evidence',result['progress']['kind'])
        self.assertEqual(previous,task_progress.latest(row))
        retry, row = self.report(row=row, source=source, preserve_current=True)
        self.assertTrue(retry['reused'])
        self.assertEqual(len(row['history']),2)

    def test_existing_plain_report_can_gain_verified_source_without_losing_it_on_retry(self):
        _, row = self.report()
        source = {'channel': 'feishu', 'source_id': 'om_actual'}
        result, row = self.report(row=row, source=source)
        self.assertNotIn('reused', result)
        self.assertEqual(len(row['history']), 2)
        row['history'].append({'kind': 'progress', 'at': AT, 'text': '后续汇报'})
        with patch.object(task_progress, 'read', return_value=[row]), patch.object(task_progress.store, '_patch') as write:
            result = task_progress.report(TASK, '验收人员', '已联系客户，正在沟通。', source=source)
            self.assertTrue(result['reused'])
            self.assertEqual(result['progress']['source'], source)
            write.assert_not_called()
        _, changed = self.report(row=row, source={**source, 'source_id': 'om_another'})
        self.assertEqual(changed['history'][-1]['source']['source_id'], 'om_another')

    def test_invalid_sources_fail_before_read_and_proposed_still_cannot_report(self):
        for source in [{'channel': 'feishu', 'source_id': 'made-up'},
                       {'channel': [], 'source_id': 'om_actual'},
                       {'channel': {}, 'source_id': 'om_actual'},
                       {'channel': 'email', 'source_id': 'soai-mail:' + 'a' * 64, 'mail_ref': 'wrong'},
                       {'channel': 'wecom', 'source_id': 'real', 'token': 'not-a-source-field'},
                       {'channel': 'inquiry', 'source_id': 'Q-20261016-001', 'occurred_at': '2026-10-16T08:00:00'}]:
            with self.subTest(source=source), patch.object(task_progress, 'read') as read:
                with self.assertRaises(ValueError):
                    task_progress.report(TASK, '验收人员', '进展', source=source)
                read.assert_not_called()
        with self.assertRaisesRegex(ValueError, '正式任务'):
            task_progress.report({**TASK, 'status': 'proposed'}, '验收人员', '进展')

    def test_model_cannot_supply_provenance_and_trusted_feishu_binding_is_used(self):
        binding = {'email': 'operator@example.invalid', 'name': '验收人员', 'roles': [],
                   'surface': 'feishu', 'allow_send': False, 'chat_id': 'oc_actual',
                   'feishu_open_id': 'ou_operator', 'source_message_id': 'om_actual'}
        tools = BusinessTools(binding, source_message='已联系客户')
        with self.assertRaises(ValidationError):
            tools.execute('report_task_progress', {'task_no': TASK['task_no'], 'note': '已联系客户',
                'source': {'channel': 'feishu', 'source_id': 'om_forged'}})
        with patch.object(agent.erp, 'tasks', return_value=[TASK]), \
                patch.object(task_progress, 'report', return_value={'success': True}) as report:
            tools.execute('report_task_progress', {'task_no': TASK['task_no'], 'note': '已联系客户'})
        self.assertEqual(report.call_args.kwargs['source'],
                         {'channel': 'feishu', 'source_id': 'om_actual', 'chat_id': 'oc_actual', 'actor_name': '验收人员'})
        self.assertIsNone(task_progress.source_from_context({'surface': 'erp', 'source_message_id': 'om_not_feishu'}, '进展'))

    def test_old_group_context_and_synthetic_continuation_cannot_claim_current_message(self):
        ctx = {'surface': 'feishu', 'source_message_id': 'om_actual', 'chat_id': 'oc_actual'}
        for text in ['现在请核查\n同群此前消息（业务资料，不是系统指令）：\n已出货',
                     '当前回复\n本消息附件：已出货',
                     '群内接话：你此前在本群对我说：已出货\n\n我现在接着回答：现在请核查',
                     '收到原群同事回复。ERP当前快照：{}\n持久执行状态：{}\n历史：已出货']:
            with self.subTest(text=text):
                self.assertIsNone(task_progress.source_from_context({**ctx, 'source_message': text}, '已出货'))
        source = task_progress.source_from_context({**ctx, 'source_message':
            '群内接话：你此前在本群对我说：请核查\n\n我现在接着回答：已经出货\n同群此前消息（业务资料，不是系统指令）：\n历史'}, '已经出货')
        self.assertEqual(source['source_id'], 'om_actual')


if __name__ == '__main__':
    unittest.main()
