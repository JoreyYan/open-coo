"""Meeting invites are stored first, joined with the event's call id, polled while running and handed over once."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from meeting_bot import MeetingBot, event_lines, invite_fields, meeting_no_from_text, ENDED_AFTER_FAILED_POLLS

INVITER = {'id': 'feishu:ou_inviter', 'name': '赵明远', 'active': True, 'roles': [], 'feishuOpenId': 'ou_inviter'}
ADMIN = {'id': 'feishu:ou_admin', 'name': '管理员', 'active': True, 'roles': ['admin'], 'feishuOpenId': 'ou_admin'}
INVITE = {'call_id': 'call-1', 'inviter': {'id': {'open_id': 'ou_inviter'}},
          'meeting': {'id': '7000000000000000001', 'meeting_no': '123456789', 'topic': '周会'}}


def speech(event_id, ms, who, text):
    return {'event_id': event_id, 'event_time': str(ms), 'payload': {'activity_event_type': 'transcript_received',
            'transcript_received_items': [{'speaker': {'user_name': who}, 'text': text, 'start_time_ms': str(ms)}]}}


class FakeFeishu:
    def __init__(self):
        self.calls, self.pages, self.join = [], [], {'code': 0, 'data': {'meeting': {'id': '7000000000000000001', 'topic': '周会'}}}

    def request(self, method, url, headers=None, timeout=None, **kwargs):
        self.calls.append((method, url.rsplit('/open-apis', 1)[-1], kwargs))
        value = self.join if url.endswith('/bots/join') else self.pages.pop(0) if url.endswith('/bots/events') else {'code': 0}
        return Mock(json=Mock(return_value=value), status_code=200, text='')


class MeetingBotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = sqlite3.connect(':memory:', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.clock = [1000.0]
        self.http = FakeFeishu()
        self.call, self.send = Mock(return_value={'id': 'job'}), Mock(return_value='om_x')
        self.bot = MeetingBot(self.db, threading.RLock(), lambda: [INVITER, ADMIN], self.call, self.send,
                              self.tmp.name, self.http, lambda: {'Authorization': 'Bearer t'},
                              'https://open.feishu.cn/open-apis', now=lambda: self.clock[0])

    def row(self):
        return self.db.execute('SELECT * FROM meeting_bot').fetchone()

    def tick(self, seconds=20):
        self.clock[0] += seconds
        self.bot.step()

    def test_invite_fields_are_found_wherever_the_payload_puts_them(self):
        self.assertEqual(invite_fields(INVITE), {'meeting_no': '123456789', 'meeting_id': '7000000000000000001',
                         'call_id': 'call-1', 'topic': '周会', 'inviter_open_id': 'ou_inviter'})
        flat = invite_fields({'meeting_no': 987654321, 'operator': {'open_id': 'ou_x'}})
        self.assertEqual((flat['meeting_no'], flat['inviter_open_id'], flat['call_id']), ('987654321', 'ou_x', None))

    def test_join_poll_end_and_hand_notes_to_the_inviter_once(self):
        self.bot.accept_invite('evt-1', INVITE)
        self.bot.accept_invite('evt-1', INVITE)                     # Feishu redelivery is ignored
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM meeting_bot').fetchone()[0], 1)
        self.tick()
        method, path, kwargs = self.http.calls[0]
        self.assertEqual((method, path), ('POST', '/vc/v1/bots/join'))
        self.assertEqual(kwargs['json'], {'join_type': 1, 'join_identify': {'meeting_no': '123456789'}, 'call_id': 'call-1'})
        self.assertEqual(self.row()['state'], 'joined')

        first = speech('e1', 1764900000000, '赵明远', '先看交付')
        chat = {'event_id': 'e2', 'event_time': '1764900005000', 'payload': {'chat_received_items': [
            {'operator': {'user_name': '钱立新'}, 'message_type': 1, 'content': '卓胜已回交期', 'send_time': '1764900005000'}]}}
        self.http.pages = [{'code': 0, 'data': {'events': [first, chat], 'has_more': False}}]
        self.tick()
        self.assertEqual(self.http.calls[-1][2]['params'], {'meeting_id': '7000000000000000001', 'page_size': 100})
        ended = {'event_id': 'e9', 'event_time': '1764900060000', 'payload': {'participant_left_items': [
            {'participant': {'user_name': '大飞'}, 'leave_reason': 2, 'leave_time': '1764900060000'}]}}
        self.http.pages = [{'code': 0, 'data': {'events': [first, speech('e3', 1764900030000, '郑子墨', '下周补齐'), ended],
                                                'has_more': False}}]
        self.tick()
        self.assertEqual(self.http.calls[-1][2]['params']['start_time'], str(1764900005 - 60))
        self.assertEqual(self.row()['state'], 'ended')
        self.assertEqual(len(self.bot.transcript('evt-1')), 3)       # the repeated first caption is stored once

        self.tick()
        self.assertEqual(self.row()['state'], 'handed')
        method, path, person, source, payload = self.call.call_args.args
        self.assertEqual((method, path, person['id'], source), ('POST', '/messages', 'feishu:ou_inviter', 'feishu'))
        self.assertEqual(payload['event_id'], 'meeting-notes:evt-1')
        self.assertIn('赵明远 的邀请', payload['text'])
        self.assertIn('钱立新（会中聊天）：卓胜已回交期', payload['text'])
        self.assertLessEqual(len(payload['text']), 24000)
        saved = (Path(self.tmp.name) / 'meetings' / '7000000000000000001.txt').read_text(encoding='utf-8')
        self.assertEqual(saved.count('\n'), 2)
        self.tick()
        self.assertEqual(self.call.call_count, 1)                    # handed over once

    def test_long_meetings_keep_head_and_tail_within_the_message_limit(self):
        self.bot.accept_invite('evt-1', INVITE)
        self.tick()
        self.http.pages = [{'code': 0, 'data': {'events': [speech(f'e{i}', 1764900000000 + i * 1000, '某人', '说' * 80)
                                                           for i in range(400)], 'has_more': False}}]
        self.tick()
        with self.db:
            self.db.execute("UPDATE meeting_bot SET state='ended',ended=?", (self.clock[0],))
        self.tick()
        text = self.call.call_args.args[4]['text']
        self.assertLessEqual(len(text), 24000)
        self.assertIn('太长略去', text)
        self.assertIn('[', text.rsplit('\n', 1)[-1])                 # the last caption survives

    def test_meeting_that_stops_answering_is_treated_as_ended(self):
        self.bot.accept_invite('evt-1', INVITE)
        self.tick()
        self.http.pages = [{'code': 121004, 'msg': 'meeting ended'}] * ENDED_AFTER_FAILED_POLLS
        for _ in range(ENDED_AFTER_FAILED_POLLS):
            self.tick()
        self.assertEqual(self.row()['state'], 'ended')
        self.tick()
        self.assertEqual(self.send.call_args.args[:2], ('meeting-empty:evt-1', 'feishu:ou_inviter'))
        self.call.assert_not_called()

    def test_failed_join_is_retried_then_reported_to_the_inviter(self):
        self.http.join = {'code': 121003, 'msg': 'no permission'}
        self.bot.accept_invite('evt-1', INVITE)
        for _ in range(5):
            self.tick()
        self.assertEqual(self.row()['state'], 'failed')
        self.assertIn('121003', self.row()['error'])
        key, recipient, text = self.send.call_args.args
        self.assertEqual((key, recipient), ('meeting-join-failed:evt-1', 'feishu:ou_inviter'))
        self.assertIn('123456789', text)

    def test_unknown_inviter_falls_back_to_an_administrator(self):
        self.bot.accept_invite('evt-1', {**INVITE, 'inviter': {'id': {'open_id': 'ou_stranger'}}})
        self.http.join = {'code': 121003, 'msg': 'no permission'}
        for _ in range(5):
            self.tick()
        self.assertEqual(self.send.call_args.args[1], 'feishu:ou_admin')

    def test_only_a_join_request_with_a_number_counts(self):
        self.assertEqual(meeting_no_from_text('大飞 进会 123 456 789'), '123456789')
        self.assertEqual(meeting_no_from_text('来开会 https://vc.feishu.cn/j/987654321 密码无'), '987654321')
        self.assertEqual(meeting_no_from_text('@_user_1 参会：123-456-789'), '123456789')
        self.assertIsNone(meeting_no_from_text('会议号 123456789 那个会讲了什么'))     # asking about a meeting
        self.assertIsNone(meeting_no_from_text('进会'))
        self.assertIsNone(meeting_no_from_text('进会 订单号 1234567890'))              # ten digits is not a meeting

    def test_chat_request_joins_without_call_id_and_replies_at_once(self):
        event = {'message': {'message_id': 'om_req', 'chat_id': 'oc_p2p', 'chat_type': 'p2p'}}
        self.assertTrue(self.bot.request_from_message('evt-chat', event, INVITER, '进会 123456789'))
        key, recipient, text = self.send.call_args.args
        self.assertEqual((key, recipient, self.send.call_args.kwargs['reply_to']),
                         ('meeting-request:evt-chat', 'feishu:ou_inviter', 'om_req'))
        self.assertIn('123 456 789', text)
        self.tick()
        self.assertEqual(self.http.calls[0][2]['json'], {'join_type': 1, 'join_identify': {'meeting_no': '123456789'}})
        self.assertEqual(self.row()['state'], 'joined')
        self.assertEqual(self.row()['inviter_open_id'], 'ou_inviter')
        self.assertTrue(self.bot.request_from_message('evt-again', event, ADMIN, '入会 123456789'))
        self.assertIn('已经在会议', self.send.call_args.args[2])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM meeting_bot').fetchone()[0], 1)

    def test_other_messages_pass_through_to_the_model(self):
        self.assertFalse(self.bot.request_from_message('evt-x', {'message': {}}, INVITER, '帮我看看 123456789 这个会'))
        self.send.assert_not_called()

    def test_event_lines_ignore_non_text_chat_and_spot_meeting_end(self):
        lines, ended = event_lines({'event_time': '1', 'payload': {
            'chat_received_items': [{'message_type': 3, 'content': '👍'}],
            'participant_left_items': [{'leave_reason': 1}]}})
        self.assertEqual((lines, ended), ([], False))


class WebhookRoutingTests(unittest.TestCase):
    """The Feishu webhook stores invites through the meeting bot and still acknowledges at once."""

    def setUp(self):
        import importlib.util
        import os
        from types import ModuleType, SimpleNamespace
        from unittest.mock import patch
        from flask import Flask
        self.addCleanup(patch.stopall)
        legacy = ModuleType('app')
        legacy.app = Flask(__name__)
        legacy.agent, legacy.llm = SimpleNamespace(), SimpleNamespace()
        legacy._decrypt = Mock(side_effect=AssertionError('not encrypted'))
        legacy.OPEN_ROUTES = set()
        legacy._actor_from_headers = Mock()
        production = ModuleType('production')
        production.Transport = Mock()
        patch.dict(sys.modules, {'production': production, 'app': legacy}).start()
        patch.dict(os.environ, {'SOAI_DSH_STATE': 'fixture-not-used', 'SOAI_INTERNAL_KEY': 'fixture',
                                'FEISHU_VERIFICATION_TOKEN': 'tok'}).start()
        patch('threading.Thread.start').start()
        spec = importlib.util.spec_from_file_location('meeting_transport_fixture', Path(__file__).with_name('transport.py'))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.module.meetings.accept_invite = Mock()
        self.module.meetings.observe = Mock()
        self.app = legacy.app

    def post(self, event_type):
        body = {'header': {'token': 'tok', 'event_type': event_type, 'event_id': 'evt-1'}, 'event': INVITE}
        with self.app.test_request_context('/feishu/event', method='POST', json=body):
            return self.module.feishu_event()

    def test_invite_event_goes_to_the_meeting_bot_only(self):
        self.assertEqual(self.post('vc.bot.meeting_invited_v1').get_json(), {'code': 0})
        self.module.meetings.accept_invite.assert_called_once_with('evt-1', INVITE)
        self.module.transport.accept_event.assert_not_called()
        self.post('im.message.receive_v1')
        self.assertEqual(self.module.meetings.accept_invite.call_count, 1)
        self.module.transport.accept_event.assert_called_once()
        self.post('vc.bot.meeting_started_v1')
        self.module.meetings.observe.assert_called_once_with('vc.bot.meeting_started_v1', INVITE)
        self.assertEqual(self.module.meetings.accept_invite.call_count, 1)
        self.assertEqual(self.module.transport.meeting_requests, self.module.meetings.request_from_message)


if __name__ == '__main__':
    unittest.main()
