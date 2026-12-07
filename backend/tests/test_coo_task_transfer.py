"""Explicit task transfers preserve the original work and use current directory identities."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch, Mock
import sys
import unittest

from flask import Flask

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from test_harness_task_identity import Database, harness_api
from coo_tasks import transfer_task_owner
from erp_write_context import delegate
from harness_task_identity import TaskRejected

NOW = '2026-11-13T10:00:00+00:00'
WHO = {'email': 'boss@example.invalid', 'roles': ['admin'], 'name': '管理员'}
PEOPLE = [{'id': 'feishu:ou_miao', 'name': '苗子豪'}]
SOURCE = {'quote': '这个事情苗子豪来搞', 'session_id': 'original-verified-session', 'human_instruction': True, 'surface': 'erp'}


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.old = {'id': 'original-task-id', 'task_no': 'T-20261113-008', 'title': '核实4kV BOM',
                    'owner': '吴一凡', 'status': 'open', 'dept': 'rd', 'detail': '原产品归属和说明',
                    'source': 'chat', 'due_date': '2026-11-27', 'updated_at': '2026-11-13T09:25:00Z',
                    'ai_note': '原审计'}
        self.db.rows['harness_task'] = [deepcopy(self.old)]
        self.body = {'owner_id': 'feishu:ou_miao', 'expected_owner': '吴一凡',
                     'expected_updated_at': self.old['updated_at'], 'source_quote': SOURCE['quote']}

    def transfer(self, body=None, people=None, actor=None, source=None):
        return transfer_task_owner(self.db, self.old['task_no'], self.body if body is None else body,
            PEOPLE if people is None else people, WHO if actor is None else actor,
            SOURCE if source is None else source, NOW)

    def test_transfer_and_repeat_preserve_identity_dates_status_scope_and_history(self):
        first = self.transfer()
        for key in ('id', 'task_no', 'title', 'status', 'dept', 'detail', 'source', 'due_date'):
            self.assertEqual(first[key], self.old[key])
        self.assertEqual(first['owner'], '苗子豪')
        self.assertEqual(first['owner_id'], 'feishu:ou_miao')
        self.assertIn('原审计', first['ai_note'])
        self.assertIn(SOURCE['quote'], first['ai_note'])
        self.assertIn('吴一凡 → 苗子豪', first['ai_note'])
        again = self.transfer()
        self.assertFalse(again['updated_existing'])
        self.assertEqual(first['ai_note'], again['ai_note'])
        self.assertEqual(len(self.db.rows['harness_task']), 1)

    def test_unknown_ambiguous_inactive_or_unmentioned_member_is_not_selected(self):
        cases = [[], PEOPLE + [{'id': 'other', 'name': '苗子豪'}],
                 [{'id': 'feishu:ou_miao', 'name': '苗子豪', 'active': False}],
                 [{'id': 'feishu:ou_miao', 'name': '另一个人'}]]
        for people in cases:
            with self.subTest(people=people), self.assertRaises(TaskRejected):
                self.transfer(people=people)
            self.assertEqual(self.db.rows['harness_task'], [self.old])

    def test_owner_name_due_date_and_other_unrelated_fields_cannot_be_smuggled(self):
        for field, value in [('owner', '伪造名字'), ('due_date', '2026-11-30'), ('status', 'done'), ('category', 'quality')]:
            with self.subTest(field=field), self.assertRaises(TaskRejected):
                self.transfer(body={**self.body, field: value})
        self.assertEqual(self.db.rows['harness_task'], [self.old])

    def test_mail_automatic_work_non_admin_and_forged_quote_cannot_transfer(self):
        for source in ({**SOURCE, 'human_instruction': False}, {**SOURCE, 'untrusted_content': True},
                       {**SOURCE, 'kind': 'email'}, {**SOURCE, 'quote': '仅核对BOM，不改负责人'}):
            with self.subTest(source=source), self.assertRaises(TaskRejected):
                self.transfer(source=source)
        with self.assertRaises(TaskRejected):
            self.transfer(actor={**WHO, 'roles': ['rd']})
        self.assertEqual(self.db.rows['harness_task'], [self.old])

    def test_changed_owner_or_version_and_closed_task_are_not_overwritten(self):
        for patch in ({'owner': '别人'}, {'updated_at': NOW}, {'status': 'done'}):
            self.db.rows['harness_task'] = [{**self.old, **patch}]
            with self.subTest(patch=patch), self.assertRaises(TaskRejected):
                self.transfer()
            self.assertEqual(self.db.rows['harness_task'], [{**self.old, **patch}])

    def test_concurrent_change_is_preserved_and_not_reported_successful(self):
        self.db.before_update = lambda rows: rows[0].update(owner='同事刚转给其他人', updated_at=NOW)
        with self.assertRaises(RuntimeError):
            self.transfer()
        self.assertEqual(self.db.rows['harness_task'][0]['owner'], '同事刚转给其他人')

    def test_full_audit_note_is_not_truncated(self):
        self.db.rows['harness_task'][0]['ai_note'] = '史' * 500
        with self.assertRaises(TaskRejected):
            self.transfer()
        self.assertEqual(self.db.rows['harness_task'][0]['owner'], '吴一凡')

    def test_existing_assignment_route_requires_broker_source_and_resolves_live_directory(self):
        app = Flask(__name__)
        app.register_blueprint(harness_api.harness_bp)
        path = '/api/erp/harness/task/' + self.old['task_no'] + '/assignment'
        directory = Mock(is_redirect=False, json=lambda: {'success': True, 'people': PEOPLE})
        with patch.dict('os.environ', {'COO_KEY': 'test-service', 'COO_BASE': 'https://coo.example.invalid'}), \
                patch.object(harness_api, '_sb', return_value=self.db), patch.object(harness_api.requests, 'get', return_value=directory) as read:
            client = app.test_client()
            self.assertEqual(client.post(path, json=self.body).status_code, 403)
            no_source = client.post(path, json=self.body, headers={'X-COO-Key': 'test-service'})
            self.assertEqual(no_source.status_code, 400)
            read.assert_not_called()
            with delegate(WHO, SOURCE):
                response = client.post(path, json=self.body, headers={'X-COO-Key': 'test-service'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json['item']['owner'], '苗子豪')
            self.assertEqual(read.call_args.args[0], 'https://coo.example.invalid/work/board/people')
            self.assertFalse(read.call_args.kwargs['allow_redirects'])

    def test_assignment_read_exposes_current_version_and_exact_directory_id_without_writing(self):
        app = Flask(__name__)
        app.register_blueprint(harness_api.harness_bp)
        path = '/api/erp/harness/task/' + self.old['task_no'] + '/assignment'
        directory = Mock(is_redirect=False, json=lambda: {'success': True, 'people': PEOPLE})
        with patch.dict('os.environ', {'COO_KEY': 'test-service', 'COO_BASE': 'https://coo.example.invalid'}), \
                patch.object(harness_api, '_sb', return_value=self.db), patch.object(harness_api.requests, 'get', return_value=directory):
            self.assertEqual(app.test_client().get(path).status_code, 403)
            with delegate(WHO):
                response = app.test_client().get(path + '?include_people=1', headers={'X-COO-Key': 'test-service'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json['expected_owner'], '吴一凡')
            self.assertEqual(response.json['expected_updated_at'], self.old['updated_at'])
            self.assertEqual(response.json['people'][0]['id'], 'feishu:ou_miao')
            self.assertEqual(self.db.rows['harness_task'], [self.old])

    def test_directory_failure_is_a_prewrite_rejection(self):
        app = Flask(__name__)
        app.register_blueprint(harness_api.harness_bp)
        path = '/api/erp/harness/task/' + self.old['task_no'] + '/assignment'
        with patch.dict('os.environ', {'COO_KEY': 'test-service', 'COO_BASE': 'https://coo.example.invalid'}), \
                patch.object(harness_api, '_sb', return_value=self.db), \
                patch.object(harness_api.requests, 'get', side_effect=harness_api.requests.Timeout('provider')):
            with delegate(WHO, SOURCE):
                response = app.test_client().post(path, json=self.body, headers={'X-COO-Key': 'test-service'})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json['effect_state'], 'not_started')
            self.assertEqual(self.db.rows['harness_task'], [self.old])


if __name__ == '__main__':
    unittest.main()
