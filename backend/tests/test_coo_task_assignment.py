"""AI scope updates reuse the board's registration without replacing existing work."""
from copy import deepcopy
from unittest.mock import patch, Mock
from types import SimpleNamespace
import unittest

from test_harness_task_identity import Database, harness_api
from coo_tasks import assign_task, CATEGORIES
from harness_task_identity import TaskRejected

CATALOG = [{'code': 'ZZ-H2500011', 'name': '22kW'}]
BODY = {'scope_kind': 'product', 'product_code': 'ZZ-H2500011', 'category': 'rd'}
AT = '2026-10-19T03:00:00+00:00'


class AssignmentTests(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.row = {'id': 'original-id', 'task_no': 'T-20261019-014', 'title': '新阳上机验证',
                    'owner': '原负责人', 'source': 'chat', 'detail': '保留原说明', 'dept': 'purchase',
                    'due_date': '2026-11-07', 'status': 'open', 'updated_at': '2026-10-18T00:00:00Z'}
        self.db.rows['harness_task'] = [deepcopy(self.row)]

    def assign(self, body=BODY):
        return assign_task(self.db, self.row['task_no'], body, CATALOG, '验收管理员', AT)

    def test_update_and_retry_keep_original_identity_history_owner_and_dates(self):
        first = self.assign()
        self.assertEqual(first['detail'], '归属产品料号：ZZ-H2500011\n保留原说明')
        self.assertEqual(first['dept'], 'rd')
        for key in ('id', 'task_no', 'title', 'owner', 'source', 'due_date', 'status'):
            self.assertEqual(first[key], self.row[key])
        self.assertIn('验收管理员', first['ai_note'])
        second = self.assign()
        self.assertFalse(second['updated_existing'])
        self.assertEqual(second['ai_note'], first['ai_note'])
        self.assertEqual(len(self.db.rows['harness_task']), 1)

    def test_explicit_scope_can_be_corrected_without_duplicating_headers(self):
        self.assign()
        row = self.assign({'scope_kind': 'system', 'category': 'operations'})
        self.assertEqual(row['detail'], '事项归属：系统\n保留原说明')
        self.assertNotIn('归属产品料号', row['detail'])

    def test_unknown_product_category_or_unrelated_fields_do_not_mutate(self):
        for body in ({**BODY, 'product_code': 'invented'}, {**BODY, 'category': 'PCB供应'},
                     {**BODY, 'scope_kind': 'system'}, {**BODY, 'owner': '换人'},
                     {**BODY, 'due_date': '2026-11-31'}, None):
            with self.subTest(body=body), self.assertRaises(TaskRejected):
                self.assign(body)
            self.assertEqual(self.db.rows['harness_task'], [self.row])

    def test_concurrent_change_is_preserved_and_not_claimed_as_success(self):
        self.db.before_update = lambda rows: rows[0].update(updated_at=AT, detail='同事刚更新的说明')
        with self.assertRaises(RuntimeError):
            self.assign()
        self.assertEqual(self.db.rows['harness_task'][0]['detail'], '同事刚更新的说明')

    def test_unknown_task_and_full_audit_notes_reject_before_mutation(self):
        self.db.rows['harness_task'][0]['task_no'] = 'another'
        with self.assertRaises(TaskRejected):
            self.assign()
        self.db.rows['harness_task'] = [{**self.row, 'ai_note': '史' * 500}]
        with self.assertRaises(TaskRejected):
            self.assign()

    def test_supplement_moves_scope_to_first_line_and_registers_category(self):
        from harness_task_identity import supplement
        row = supplement(self.db, self.row, {**self.row, 'dept': 'rd',
            'detail': '归属产品料号：ZZ-H2500011\n新验收要求'}, AT)
        self.assertEqual(row['detail'], '归属产品料号：ZZ-H2500011\n保留原说明\n\n新验收要求')
        self.assertEqual(row['dept'], 'rd')

    def test_task_options_and_assignment_routes_require_service_identity(self):
        from flask import Flask
        app = Flask(__name__)
        app.register_blueprint(harness_api.harness_bp)
        with patch.dict('os.environ', {'COO_KEY': 'test-secret'}), patch('coo_projects.products', return_value=CATALOG), \
                patch.object(harness_api, '_sb', return_value=self.db):
            client = app.test_client()
            self.assertEqual(client.get('/api/erp/harness/task-options').status_code, 403)
            path = '/api/erp/harness/task/' + self.row['task_no'] + '/assignment'
            self.assertEqual(client.post(path, json=BODY).status_code, 403)
            options = client.get('/api/erp/harness/task-options', headers={'X-COO-Key': 'test-secret'}).json
            self.assertEqual({c['id'] for c in options['categories']}, set(CATEGORIES))
            saved = client.post(path, json=BODY, headers={'X-COO-Key': 'test-secret', 'X-Actor-Name': 'tester'})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json['item']['task_no'], self.row['task_no'])

    def test_ai_creation_reuses_board_validation_before_calling_writer(self):
        from flask import Flask
        app = Flask(__name__)
        app.register_blueprint(harness_api.harness_bp)
        with patch('coo_projects.products', return_value=CATALOG), patch.object(harness_api, 'task_add') as write:
            client = app.test_client()
            body = {'title': '制作治具', 'scope_kind': 'product', 'product_code': 'ZZ-H2500011',
                    'dept': 'production', 'detail': '保留原文'}
            for changes in ({'dept': 'fake'}, {'product_code': 'invented'}):
                response = client.post('/api/erp/harness/task', json={**body, **changes})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json['effect_state'], 'not_started')
            write.assert_not_called()
            write.return_value = self.row
            self.assertEqual(client.post('/api/erp/harness/task', json=body).status_code, 200)
            self.assertEqual(write.call_args.kwargs['detail'], '归属产品料号：ZZ-H2500011\n保留原文')
            self.assertEqual(write.call_args.kwargs['dept'], 'production')

    def test_task_reader_reaches_third_page_without_300_record_cutoff(self):
        from flask import Flask
        app = Flask(__name__)
        app.register_blueprint(harness_api.harness_bp)
        query = Mock()
        query.select.return_value = query
        query.in_.return_value = query
        query.order.return_value = query
        rows = [{'id': i} for i in range(1001)]
        query.range.side_effect = lambda start, end: SimpleNamespace(execute=lambda: SimpleNamespace(data=rows[start:end+1]))
        database = Mock()
        database.table.return_value = query
        with patch.object(harness_api, '_sb', return_value=database):
            response = app.test_client().get('/api/erp/harness/tasks')
        self.assertEqual(response.json['count'], 1001)
        self.assertEqual(query.range.call_count, 3)


if __name__ == '__main__':
    unittest.main()
