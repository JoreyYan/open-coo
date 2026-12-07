"""Project reviewers see the shared queue and use the existing approval and notification flow."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import project_api
import role_api

REVIEWERS = ['sunyiming@example.invalid', 'yiming.sun@example.invalid']
APPLICANT = 'engineer@example.invalid'


class Query:
    def __init__(self, database, table):
        self.database, self.table = database, table
        self.filters, self.mode, self.values = [], 'select', None

    def select(self, _fields):
        return self

    def eq(self, key, value):
        self.filters.append(lambda row: row.get(key) == value)
        return self

    def order(self, _key, desc=False):
        return self

    def limit(self, _count):
        return self

    def insert(self, values):
        self.mode, self.values = 'insert', values
        return self

    def update(self, values):
        self.mode, self.values = 'update', values
        return self

    def execute(self):
        rows = self.database.rows.setdefault(self.table, [])
        if self.mode == 'insert':
            row = {'id': 'new-' + self.table, **deepcopy(self.values)}
            rows.append(row)
            return SimpleNamespace(data=[deepcopy(row)])
        matched = [row for row in rows if all(test(row) for test in self.filters)]
        if self.mode == 'update':
            for row in matched:
                row.update(deepcopy(self.values))
        return SimpleNamespace(data=deepcopy(matched))


class Database:
    def __init__(self):
        self.rows = {'project_request': [
            {'id': 'req-engineer', 'req_no': 'PR-ENGINEER', 'product_name': '测试变压器',
             'applicant': APPLICANT, 'status': '待审', 'req_doc_url': 'https://example.invalid/spec',
             'owner': '研发负责人', 'part_prefix': 'ZZ', 'part_type': 'T'},
            {'id': 'req-reviewer', 'req_no': 'PR-REVIEWER', 'applicant': REVIEWERS[0], 'status': '已批准'},
        ]}

    def table(self, name):
        return Query(self, name)


class ProjectApprovalTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        self.database = Database()
        patch.object(project_api, '_sb', return_value=self.database).start()
        self.roles = {'project': REVIEWERS, 'admin': ['admin@example.invalid']}
        patch.object(role_api, 'get_role', side_effect=lambda role: self.roles.get(role, [])).start()
        patch.object(role_api, 'get_names', return_value={email: '孙一鸣' for email in REVIEWERS}).start()
        self.notify = patch.object(project_api, '_notify').start()
        patch('requests.sessions.Session.request', side_effect=AssertionError('External I/O forbidden')).start()
        app = Flask(__name__)
        app.register_blueprint(project_api.project_bp)
        self.client = app.test_client()

    def test_both_reviewer_accounts_and_admin_see_other_applicants(self):
        for email in REVIEWERS + ['admin@example.invalid']:
            with self.subTest(email=email):
                response = self.client.get('/api/erp/project/requests', query_string={'me': email})
                self.assertEqual(response.status_code, 200)
                result = response.get_json()
                self.assertTrue(result['can_review'])
                self.assertEqual({row['id'] for row in result['items']}, {'req-engineer', 'req-reviewer'})
                self.assertEqual(result['reviewers'], REVIEWERS)
                self.assertEqual(set(result['reviewer_names'].values()), {'孙一鸣'})
        self.notify.assert_not_called()

    def test_applicant_sees_only_own_requests_and_actual_reviewer_names(self):
        result = self.client.get('/api/erp/project/requests', query_string={'me': APPLICANT}).get_json()
        self.assertFalse(result['can_review'])
        self.assertEqual([row['id'] for row in result['items']], ['req-engineer'])
        self.assertEqual(result['reviewer_names'][REVIEWERS[0]], '孙一鸣')

    def test_pending_filter_applies_to_shared_reviewer_queue(self):
        result = self.client.get('/api/erp/project/requests',
                                 query_string={'me': REVIEWERS[1].upper(), 'status': '待审'}).get_json()
        self.assertTrue(result['can_review'])
        self.assertEqual([row['id'] for row in result['items']], ['req-engineer'])

    def test_empty_reviewer_list_keeps_admin_access_and_denies_other_accounts(self):
        self.roles['project'] = []
        for email in [APPLICANT] + REVIEWERS:
            self.assertFalse(project_api._is_project_reviewer(email))
        self.assertTrue(project_api._is_project_reviewer('admin@example.invalid'))
        result = self.client.get('/api/erp/project/requests', query_string={'me': APPLICANT}).get_json()
        self.assertEqual(result['reviewers'], [])
        self.assertEqual(result['reviewer_names'], {})

    def test_unassigned_user_cannot_approve_or_reject(self):
        before = deepcopy(self.database.rows)
        for action in ['approve', 'reject']:
            response = self.client.post('/api/erp/project/request/req-engineer/review',
                                        json={'by': APPLICANT, 'action': action, 'note': '原因'})
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.database.rows, before)
        self.notify.assert_not_called()

    def test_reviewer_approval_creates_project_archives_and_records_actor(self):
        patch.object(project_api, '_part_no_taken', return_value='').start()
        patch.object(project_api, '_next_part_no', return_value='ZZ-T260001A').start()
        archive = patch.object(project_api, '_archive_req_doc').start()
        response = self.client.post('/api/erp/project/request/req-engineer/review',
                                    json={'by': REVIEWERS[1], 'action': 'approve'})
        self.assertEqual(response.status_code, 200)
        row = self.database.rows['project_request'][0]
        self.assertEqual(row['status'], '已批准')
        self.assertEqual(row['reviewer'], REVIEWERS[1])
        self.assertEqual(row['part_no'], 'ZZ-T260001A')
        self.assertEqual(row['project_id'], 'new-product_project')
        self.assertEqual(self.database.rows['product_project'][0]['stage'], '立项研发')
        archive.assert_called_once()
        self.assertEqual(self.notify.call_args.args[0], [APPLICANT])

    def test_reviewer_rejection_requires_reason_and_records_it(self):
        path = '/api/erp/project/request/req-engineer/review'
        response = self.client.post(path, json={'by': REVIEWERS[0], 'action': 'reject'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.database.rows['project_request'][0]['status'], '待审')
        response = self.client.post(path, json={'by': REVIEWERS[0], 'action': 'reject', 'note': '补充电气规格'})
        self.assertEqual(response.status_code, 200)
        row = self.database.rows['project_request'][0]
        self.assertEqual(row['status'], '已驳回')
        self.assertEqual(row['reviewer'], REVIEWERS[0])
        self.assertEqual(row['review_note'], '补充电气规格')

    def test_new_request_notification_uses_configured_project_reviewers(self):
        patch.object(project_api, '_next_req_no', return_value='PR-NEW').start()
        response = self.client.post('/api/erp/project/request', data={
            'product_name': '新申请产品', 'applicant': APPLICANT, 'part_prefix': 'ZZ', 'part_type': 'T',
            'doc_mode': 'link', 'doc_url': 'https://example.invalid/spec',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['request']['status'], '待审')
        self.assertEqual(self.notify.call_args.args[0], REVIEWERS)


if __name__ == '__main__':
    unittest.main()
