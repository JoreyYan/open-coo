"""少打扰人:同一件任务对同一个人只留一条未答的问询;再问接在原来那条上,问满或隔得太近就停。不发任何外部请求。"""
from datetime import timedelta
import unittest
from unittest.mock import patch
from business import coo_agent

store = coo_agent.store
ACTOR = coo_agent.identity.Actor(email='soai@example.invalid', name='SOAI 统筹', surface='system', trace='test')
NOW = store.now()


def opened(asks=1, hours_ago=72, ref='T-20261015-009'):
    return {'thread_no': 'Q-20261026-034', 'to_email': 'q@example.invalid', 'to_name': '品质', 'status': 'open',
            'question': '何时开单？', 'context_ref': ref,
            'created_at': (NOW - timedelta(hours=hours_ago)).isoformat(),
            'context_json': {'asks': asks, 'last_ask_at': (NOW - timedelta(hours=hours_ago)).isoformat()}}


class InquiryReuseTests(unittest.TestCase):
    def add(self, existing, question='再确认一下', ref='T-20261015-009', context_json=None):
        with patch.object(store, 'select', return_value=existing) as select, \
                patch.object(store, '_patch', return_value=None) as update, \
                patch.object(store, 'insert', side_effect=lambda table, row: row) as insert, \
                patch.object(store, '_thread_no', return_value='Q-20261202-099'), \
                patch.object(store, 'now', return_value=NOW):
            row = store.inquiry_add(ACTOR, 'q@example.invalid', question, to_name='品质', context_ref=ref,
                                    context_json=context_json)
        return row, select, update, insert

    def test_first_question_on_a_task_opens_one_inquiry_and_counts_it(self):
        row, _, update, insert = self.add([])
        self.assertEqual(row['thread_no'], 'Q-20261202-099')
        self.assertEqual(row['context_json']['asks'], 1)
        insert.assert_called_once()
        update.assert_not_called()

    def test_asking_again_continues_the_open_inquiry_instead_of_opening_another(self):
        row, _, update, insert = self.add([opened()], context_json={'operation_id': 'op-9', 'by': 'coo-review'})
        insert.assert_not_called()
        self.assertEqual((row['thread_no'], row['reused'], row['asks']), ('Q-20261026-034', True, 2))
        self.assertEqual(row['latest_question'], '再确认一下')
        where, values = update.call_args.args[1], update.call_args.args[2]
        self.assertEqual(where, {'thread_no': 'eq.Q-20261026-034', 'status': 'eq.open'})
        self.assertEqual(values['context_json']['asks'], 2)
        self.assertEqual(values['context_json']['operation_id'], 'op-9')
        self.assertEqual(values['context_json']['followups'][-1]['question'], '再确认一下')

    def test_a_question_asked_within_two_days_is_held(self):
        with self.assertRaisesRegex(store.InquiryHeld, '至少隔 48 小时'):
            self.add([opened(hours_ago=20)])

    def test_after_three_unanswered_asks_the_person_is_left_alone(self):
        with self.assertRaisesRegex(store.InquiryHeld, '不再催这个人'):
            self.add([opened(asks=3, hours_ago=200)])

    def test_an_open_inquiry_on_another_task_does_not_block_this_one(self):
        other = opened(ref='T-20261015-0091 排产')
        row, _, _, insert = self.add([other])
        insert.assert_called_once()
        self.assertNotIn('reused', row)

    def test_a_question_without_a_task_reference_is_not_merged(self):
        row, select, _, insert = self.add([opened()], ref='HVCMC 交期')
        select.assert_not_called()
        insert.assert_called_once()

    def test_the_tool_tells_the_model_to_stop_instead_of_failing(self):
        with patch.object(coo_agent.identity, 'email_of', return_value='q@example.invalid'), \
                patch.object(coo_agent.identity, 'name_of_email', return_value='品质'), \
                patch.object(store, 'inquiry_add', side_effect=store.InquiryHeld('Q-1 已经问过 3 次，不再催这个人')), \
                patch.object(coo_agent.policy, 'allowed', return_value=(True, '', {})), \
                patch.object(coo_agent, '_notify_inquiry') as notify:
            result = coo_agent.run_tool('ask_colleague', {'to': '品质', 'question': '?', 'context_ref': 'T-20261015-009'},
                                        {'actor': ACTOR})
        self.assertEqual((result['ok'], result['held']), (False, True))
        self.assertIn('不再催这个人', result['error'])
        notify.assert_not_called()

    def test_a_continued_inquiry_is_reported_as_a_reminder_not_a_new_one(self):
        row = {**opened(asks=2), 'reused': True, 'asks': 2, 'latest_question': '再确认一下'}
        with patch.object(coo_agent.identity, 'email_of', return_value='q@example.invalid'), \
                patch.object(coo_agent.identity, 'name_of_email', return_value='品质'), \
                patch.object(coo_agent.policy, 'allowed', return_value=(True, '', {})), \
                patch.object(store, 'inquiry_add', return_value=row), \
                patch.object(coo_agent.remind, 'open_id_for', return_value='ou_x'), \
                patch.object(coo_agent.feishu, 'send_dm') as send, patch.object(store, 'log_dm'):
            result = coo_agent.run_tool('ask_colleague', {'to': '品质', 'question': '再确认一下', 'context_ref': 'T-20261015-009'},
                                        {'actor': ACTOR})
        self.assertEqual((result['thread_no'], result['reused'], result['asks']), ('Q-20261026-034', True, 2))
        self.assertIn('没有新开', result['note'])
        body = send.call_args.args[1]
        self.assertIn('【再提醒一次】Q-20261026-034', body)
        self.assertIn('再确认一下', body)
        self.assertIn('我不会再问', body)


if __name__ == '__main__':
    unittest.main()
