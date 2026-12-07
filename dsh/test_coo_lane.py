"""COO review lane: read-only guard, inquiry retries and Feishu calendar calls, with no external requests."""
from datetime import datetime
import unittest
from unittest.mock import patch, Mock
import coo_lane
import meetings
from business import coo_agent


class CooLaneTests(unittest.TestCase):
    def test_review_reads_only_the_allowed_tools(self):
        with self.assertRaises(ValueError):
            coo_lane.read({'name': 'add_task', 'arguments': {}})

    def test_inquiry_retry_returns_the_row_already_written(self):
        existing = {'thread_no': 'Q-20261024-009', 'context_json': {'operation_id': 'op-1'}}
        with patch.object(coo_agent.store, 'ok', return_value=True), \
                patch.object(coo_agent.store, 'select', return_value=[existing]), \
                patch.object(coo_agent.store, 'inquiry_add') as add:
            self.assertEqual(coo_lane.inquiry({'operation_id': 'op-1', 'to': 'q@example.invalid', 'question': '?'}),
                             {'thread_no': 'Q-20261024-009', 'reused': True})
        add.assert_not_called()

    def test_new_inquiry_is_sent_by_soai_and_carries_its_operation_id(self):
        with patch.object(coo_agent.store, 'ok', return_value=True), \
                patch.object(coo_agent.store, 'select', return_value=[]), \
                patch.object(coo_agent.store, 'inquiry_add', return_value={'thread_no': 'Q-20261024-010'}) as add:
            result = coo_lane.inquiry({'operation_id': 'op-2', 'to': 'q@example.invalid', 'to_name': '品质',
                                       'question': '交期？', 'context_ref': 'T-20261020-001'})
        self.assertEqual(result, {'thread_no': 'Q-20261024-010'})
        actor, to, question = add.call_args.args
        self.assertEqual((actor.email, actor.name, to, question), (coo_lane.SENDER_EMAIL, 'SOAI 统筹', 'q@example.invalid', '交期？'))
        self.assertEqual(add.call_args.kwargs['context_json'], {'operation_id': 'op-2', 'by': 'coo-review'})


class MeetingTests(unittest.TestCase):
    def response(self, data):
        value = Mock(status_code=200)
        value.json.return_value = {'code': 0, 'data': data}
        return value

    def test_freebusy_returns_unix_seconds_for_every_attendee(self):
        busy = {'freebusy_list': [{'start_time': '2026-10-26T10:00:00+08:00', 'end_time': '2026-10-26T11:00:00+08:00'}]}
        with patch.object(coo_agent.feishu, '_h', return_value={}), \
                patch('meetings.requests.request', return_value=self.response(busy)) as request:
            result = meetings.run({'action': 'freebusy', 'open_ids': ['ou-a', 'ou-b'], 'time_min': 1, 'time_max': 2})
        start = int(datetime.fromisoformat('2026-10-26T10:00:00+08:00').timestamp())
        self.assertEqual(result['busy'], [[start, start + 3600]] * 2)
        self.assertEqual(result['by_person'], {'ou-a': [[start, start + 3600]], 'ou-b': [[start, start + 3600]]},
                         'each person keeps their own busy time, so a conflict can be named')
        self.assertEqual([c.kwargs['json']['user_id'] for c in request.call_args_list], ['ou-a', 'ou-b'])

    def test_a_meeting_can_be_booked_without_video_and_with_a_room(self):
        replies = [self.response({'calendars': [{'calendar': {'calendar_id': 'cal'}}]}),
                   self.response({'event': {'event_id': 'evt', 'app_link': 'app'}}), self.response({}), self.response({'event': {}})]
        with patch.object(coo_agent.feishu, '_h', return_value={}), \
                patch('meetings.requests.request', side_effect=replies) as request:
            result = meetings.run({'action': 'create', 'summary': '卓胜 PCB 异常会议', 'description': '', 'start': 100, 'end': 3700,
                                   'open_ids': ['ou-a'], 'idempotency_key': '0123456789abcdef0123456789abcdef',
                                   'video': False, 'location': '二楼会议室'})
        body = request.call_args_list[1].kwargs['json']
        self.assertEqual((body['vchat'], body['location']), ({'vc_type': 'no_meeting'}, {'name': '二楼会议室'}))
        self.assertEqual(result['link'], 'app', 'without a video meeting the event link is returned')

    def test_create_uses_an_idempotency_key_video_meeting_and_invites_attendees(self):
        replies = [self.response({'calendars': [{'calendar': {'calendar_id': 'cal'}}]}),
                   self.response({'event': {'event_id': 'evt', 'app_link': 'app'}}),
                   self.response({}), self.response({'event': {'vchat': {'meeting_url': 'vc'}}})]
        with patch.object(coo_agent.feishu, '_h', return_value={}), \
                patch('meetings.requests.request', side_effect=replies) as request:
            result = meetings.run({'action': 'create', 'summary': '碰头', 'description': '目的：x', 'start': 100, 'end': 1900,
                                   'open_ids': ['ou-a', 'ou-b'], 'idempotency_key': '0123456789abcdef0123456789abcdef'})
        self.assertEqual(result, {'calendar_id': 'cal', 'event_id': 'evt', 'link': 'vc'})
        create = request.call_args_list[1]
        self.assertIn('idempotency_key=01234567-89ab-cdef-0123-456789abcdef', create.args[1])
        self.assertEqual(create.kwargs['json']['vchat'], {'vc_type': 'vc'})
        self.assertEqual(create.kwargs['json']['start_time'], {'timestamp': '100', 'timezone': 'Asia/Shanghai'})
        self.assertEqual([a['user_id'] for a in request.call_args_list[2].kwargs['json']['attendees']], ['ou-a', 'ou-b'])

    def test_a_feishu_error_is_reported_not_swallowed(self):
        failed = Mock(status_code=200)
        failed.json.return_value = {'code': 99991672, 'msg': 'no permission'}
        with patch.object(coo_agent.feishu, '_h', return_value={}), patch('meetings.requests.request', return_value=failed):
            with self.assertRaisesRegex(RuntimeError, '99991672'):
                meetings.run({'action': 'cancel', 'calendar_id': 'cal', 'event_id': 'evt'})


if __name__ == '__main__':
    unittest.main()
