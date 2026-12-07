"""Task registration requires a verified assignee and reconciles repeated or ambiguous writes."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from coo_tasks import create_task, parse_task
from harness_task_identity import TaskRejected

PEOPLE = [{'id': 'feishu:ou_real', 'name': '真实同事'}]
ACTOR = {'id': 'viewer-id', 'email': 'boss@example.invalid'}
BODY = {'title': '核对交期', 'owner_id': 'feishu:ou_real', 'category': 'delivery',
        'request_key': 'eec01362-b038-4e9e-911a-dd84f0081300', 'due_date': '2026-10-20', 'detail': '提供交期确认凭证'}


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.rows = {}
        self.db = Mock()
        def query(_key, value):
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=[deepcopy(self.rows[value])] if value in self.rows else []))
        self.db.table.return_value.select.return_value.eq.side_effect = query
        def write(task_id, **fields):
            if task_id in self.rows:
                raise RuntimeError('duplicate primary key')
            self.rows[task_id] = {'id': task_id, 'task_no': 'T-FIXTURE', **fields}
            return deepcopy(self.rows[task_id])
        self.writer = Mock(side_effect=write)

    def test_repeated_request_returns_one_task(self):
        first = create_task(BODY, PEOPLE, ACTOR, self.db, self.writer)
        second = create_task(BODY, PEOPLE, ACTOR, self.db, self.writer)
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(self.writer.call_count, 1)

    def test_lost_write_receipt_is_read_back_without_second_insert(self):
        real_write = self.writer.side_effect
        def lost(**fields):
            real_write(**fields)
            raise TimeoutError('response lost')
        self.writer.side_effect = lost
        self.assertEqual(create_task(BODY, PEOPLE, ACTOR, self.db, self.writer)['task_no'], 'T-FIXTURE')
        self.assertEqual(self.writer.call_count, 1)

    def test_changed_payload_cannot_reuse_an_existing_request(self):
        create_task(BODY, PEOPLE, ACTOR, self.db, self.writer)
        with self.assertRaises(ValueError):
            create_task({**BODY, 'title': '另一件事'}, PEOPLE, ACTOR, self.db, self.writer)
        self.assertEqual(self.writer.call_count, 1)

    def test_unknown_or_ambiguous_owner_and_browser_spoof_are_rejected_before_write(self):
        for body, people in [({**BODY, 'owner_id': 'ou_fake'}, PEOPLE),
                             (BODY, PEOPLE + [{'id': 'another', 'name': '真实同事'}]),
                             ({**BODY, 'owner': '冒充同事'}, PEOPLE),
                             ({**BODY, 'category': 'fake'}, PEOPLE),
                             ({**BODY, 'due_date': 'tomorrow'}, PEOPLE),
                             ({**BODY, 'request_key': 'not-uuid'}, PEOPLE)]:
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    create_task(body, people, ACTOR, self.db, self.writer)
        self.writer.assert_not_called()

    def test_missing_write_confirmation_cannot_be_reported_as_created(self):
        self.writer.return_value = {}
        self.writer.side_effect = None
        with self.assertRaises(RuntimeError):
            create_task(BODY, PEOPLE, ACTOR, self.db, self.writer)

    def test_confirmed_business_duplicate_is_not_retried_as_an_uncertain_write(self):
        self.writer.side_effect = TaskRejected('已有同一事项 T-EXISTING')
        with self.assertRaisesRegex(ValueError, 'T-EXISTING'):
            create_task(BODY, PEOPLE, ACTOR, self.db, self.writer)
        self.assertEqual(self.writer.call_count, 1)

    def test_uuid_is_scoped_to_authenticated_viewer(self):
        first = create_task(BODY, PEOPLE, ACTOR, self.db, self.writer)
        other = create_task(BODY, PEOPLE, {**ACTOR, 'id': 'other-viewer'}, self.db, self.writer)
        self.assertNotEqual(first['id'], other['id'])


if __name__ == '__main__':
    unittest.main()
