"""Exercise real task registration and supplements against a deterministic in-memory table client."""
from copy import deepcopy
from fnmatch import fnmatch
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
import sys
import unittest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import harness_api
from harness_task_identity import TaskRejected


class Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.values, self.mode = db, table, [], None, 'select'

    def select(self, _fields):
        return self

    def eq(self, key, value):
        self.filters.append(lambda r: r.get(key) == value)
        return self

    def in_(self, key, values):
        self.filters.append(lambda r: r.get(key) in values)
        return self

    def like(self, key, value):
        self.filters.append(lambda r: fnmatch(r.get(key) or '', value.replace('%', '*')))
        return self

    def update(self, values):
        self.mode, self.values = 'update', values
        return self

    def insert(self, values):
        self.mode, self.values = 'insert', values
        return self

    def execute(self):
        rows = self.db.rows.setdefault(self.table, [])
        if self.mode == 'insert':
            item = {**deepcopy(self.values), 'created_at': '2026-10-15T01:00:00Z', 'updated_at': '2026-10-15T01:00:00Z'}
            item.setdefault('id', f'id-{len(rows)+1}')
            if any(r['id'] == item['id'] or r.get('task_no') == item['task_no'] for r in rows):
                raise RuntimeError('duplicate primary key or task number')
            rows.append(item)
            return SimpleNamespace(data=[deepcopy(item)])
        if self.mode == 'update' and self.db.before_update:
            self.db.before_update(rows)
        matches = [r for r in rows if all(f(r) for f in self.filters)]
        if self.mode == 'update':
            for row in matches:
                row.update(deepcopy(self.values))
        return SimpleNamespace(data=deepcopy(matches))


class Database:
    def __init__(self):
        self.rows, self.before_update = {}, None

    def table(self, name):
        return Query(self, name)


class TaskIdentityTests(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.addCleanup(patch.stopall)
        patch.object(harness_api, '_sb', return_value=self.db).start()
        patch('requests.sessions.Session.request', side_effect=AssertionError('External I/O forbidden')).start()
        self.args = {'title': '核实物料交期', 'owner': '甲', 'ref': '会议 A', 'source': 'chat', 'detail': '保留原说明'}

    def add(self, **changes):
        return harness_api.task_add(**{**self.args, **changes})

    def test_deadline_supplement_reuses_number_and_retains_prior_detail(self):
        first = self.add()
        second = self.add(due_date='2026-10-20', detail='补充供应商回复', created_by='指派人')
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(first['task_no'], second['task_no'])
        self.assertEqual(len(self.db.rows['harness_task']), 1)
        self.assertTrue(second['reused'])
        self.assertTrue(second['updated_existing'])
        self.assertEqual(second['due_date'], '2026-10-20')
        self.assertIn('保留原说明', second['detail'])
        self.assertIn('补充供应商回复', second['detail'])
        self.assertIn('未设置 → 2026-10-20', second['ai_note'])
        repeated = self.add(due_date='2026-10-20', detail='补充供应商回复')
        self.assertFalse(repeated['updated_existing'])
        self.assertEqual(second['detail'], repeated['detail'])

    def test_different_assignee_and_context_stay_separate_while_missing_context_is_rejected(self):
        self.add()
        self.add(owner='乙')
        self.add(ref='会议 B')
        self.add(ref='', detail='订单一')
        with self.assertRaisesRegex(ValueError, '关联信息不足'):
            self.add(ref='', detail='订单二')
        self.assertEqual(len(self.db.rows['harness_task']), 4)

    def test_unreferenced_deadline_only_supplement_remains_idempotent(self):
        first = self.add(ref='', detail='')
        second = self.add(ref='', detail='', due_date='2026-10-20')
        third = self.add(ref='', detail='', due_date='2026-10-20')
        self.assertEqual({r['id'] for r in [first, second, third]}, {first['id']})
        self.assertEqual(len(self.db.rows['harness_task']), 1)

    def test_closed_work_does_not_absorb_a_new_work_cycle(self):
        first = self.add()
        harness_api.task_set(first['task_no'], 'done')
        second = self.add()
        self.assertNotEqual(first['task_no'], second['task_no'])

    def test_terminal_task_stops_all_exact_legacy_references_and_preserves_existing_closure(self):
        for status in ('done', 'dropped'):
            with self.subTest(status=status):
                first = self.add(title='待验收事项 ' + status)
                original_closed = {'id': 4, 'ref': first['task_no'], 'state': 'closed',
                                   'closed_at': 'original-time', 'close_reason': '原核验说明', 'history': []}
                self.db.rows['coo_open_item'] = [
                    {'id': i, 'ref': first['task_no'], 'state': state, 'next_nudge_at': 'future',
                     'history': [{'kind': 'progress', 'text': '保留原汇报'}], 'updated_at': 'old'}
                    for i, state in enumerate(('open', 'promised', 'waiting'), 1)
                ] + [deepcopy(original_closed), {'id': 5, 'ref': first['task_no'] + '-other', 'state': 'open'}]
                ended, error = harness_api.task_set(first['task_no'], status, note='已核事实', by='管理员')
                self.assertIsNone(error)
                for row in self.db.rows['coo_open_item'][:3]:
                    self.assertEqual(row['state'], 'closed')
                    self.assertIsNone(row['next_nudge_at'])
                    self.assertEqual(row['history'][0]['text'], '保留原汇报')
                    self.assertEqual(row['history'][-1]['status'], status)
                    self.assertTrue(row['close_reason'].startswith('ERP 里已不在未关闭列表'))
                self.assertEqual(self.db.rows['coo_open_item'][3], original_closed)
                self.assertEqual(self.db.rows['coo_open_item'][4]['state'], 'open')
                snapshot = deepcopy(self.db.rows)
                repeated, error = harness_api.task_set(first['task_no'], status, note='重试时不能覆盖原结论')
                self.assertIsNone(error)
                self.assertEqual(ended, repeated)
                self.assertEqual(self.db.rows, snapshot)

    def test_retry_repairs_a_terminal_task_legacy_gap_without_rewriting_task_history(self):
        first = self.add()
        ended, error = harness_api.task_set(first['task_no'], 'done', note='原结论')
        self.assertIsNone(error)
        self.db.rows['coo_open_item'] = [{'id': 1, 'ref': first['task_no'], 'state': 'open',
                                        'history': [], 'next_nudge_at': 'future'}]
        repaired, error = harness_api.task_set(first['task_no'], 'done', note='不能覆盖')
        self.assertIsNone(error)
        self.assertEqual(repaired, ended)
        self.assertEqual(self.db.rows['coo_open_item'][0]['state'], 'closed')

    def test_concurrent_legacy_progress_is_not_overwritten_or_reported_as_closed(self):
        first = self.add()
        self.db.rows['coo_open_item'] = [{'id': 1, 'ref': first['task_no'], 'state': 'open',
                                        'history': [], 'updated_at': 'original'}]
        def race(rows):
            if rows is self.db.rows['coo_open_item']:
                rows[0].update(updated_at='new-progress', history=[{'text': '并发新汇报'}])
        self.db.before_update = race
        with self.assertRaisesRegex(RuntimeError, '同步待重试'):
            harness_api.task_set(first['task_no'], 'done', note='已核事实')
        self.assertEqual(self.db.rows['harness_task'][0]['status'], 'done')
        self.assertEqual(self.db.rows['coo_open_item'][0]['state'], 'open')
        self.assertEqual(self.db.rows['coo_open_item'][0]['history'], [{'text': '并发新汇报'}])

    def test_board_new_request_rejects_same_active_invoice_without_modifying_it(self):
        first = self.add(title='完成苏州采购的发票', ref='', detail='', source='board', task_id='board-id-one')
        with self.assertRaisesRegex(ValueError, first['task_no']):
            self.add(title='完成苏州采购的发票', ref='', detail='', source='board', task_id='board-id-two', due_date='2026-10-20')
        self.assertEqual(len(self.db.rows['harness_task']), 1)
        self.assertIsNone(self.db.rows['harness_task'][0]['due_date'])

    def test_simultaneous_same_work_creates_one_task_in_the_current_single_process(self):
        results, errors = [], []
        def add():
            try:
                results.append(self.add())
            except Exception as error:
                errors.append(error)
        workers = [Thread(target=add) for _ in range(5)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertFalse(errors)
        self.assertEqual(len(results), 5)
        self.assertEqual(len({r['task_no'] for r in results}), 1)
        self.assertEqual(len(self.db.rows['harness_task']), 1)

    def test_ai_cannot_replace_an_accepted_deadline_and_manual_assignment_can_adopt(self):
        first = self.add(due_date='2026-10-20')
        ignored = self.add(status='proposed', source='ai', due_date='2026-10-10')
        self.assertEqual(ignored['due_date'], '2026-10-20')
        proposed = self.add(title='另一件事', status='proposed', source='ai')
        adopted = self.add(title='另一件事', status='open')
        self.assertEqual(adopted['task_no'], proposed['task_no'])
        self.assertEqual(adopted['status'], 'open')
        self.assertEqual(first['task_no'], ignored['task_no'])

    def test_same_po_ai_followup_is_not_registered_twice_but_other_actions_remain(self):
        self.db.rows['coo_open_item'] = [{'id': 1, 'ref': '00000299-PO', 'owner_name': '甲', 'state': 'open'}]
        tracked = self.add(title='催交期 00000299-PO', ref='', status='proposed', source='ai')
        self.assertEqual(tracked['tracked_ref'], '00000299-PO')
        self.assertTrue(tracked['reused'])
        self.assertFalse(self.db.rows.get('harness_task'))
        other = self.add(title='核对发票 00000299-PO', ref='', status='proposed', source='ai')
        self.assertTrue(other['task_no'])

    def test_a_stale_update_cannot_be_reported_successful_or_create_a_second_task(self):
        first = self.add()
        self.db.before_update = lambda rows: rows[0].update(status='done', updated_at='changed')
        with self.assertRaisesRegex(RuntimeError, '待核对'):
            self.add(due_date='2026-10-20')
        self.assertEqual(len(self.db.rows['harness_task']), 1)
        self.assertIsNone(self.db.rows['harness_task'][0]['due_date'])
        self.assertEqual(self.db.rows['harness_task'][0]['task_no'], first['task_no'])

    def test_duplicate_reopen_is_rejected_and_drop_reason_is_persisted(self):
        first = self.add()
        stopped, error = harness_api.task_set(first['task_no'], 'dropped', note='重复登记归并', by='管理员')
        self.assertIsNone(error)
        self.assertIn('重复登记归并', stopped['ai_note'])
        second = self.add()
        reopened, error = harness_api.task_set(first['task_no'], 'open')
        self.assertIsNone(reopened)
        self.assertIn(second['task_no'], error)

    def test_explicit_reconciliation_prevents_reopening_even_after_master_details_change(self):
        first = self.add(ref='', detail='原说明')
        harness_api.task_set(first['task_no'], 'dropped')
        second = self.add(ref='', detail='主任务补充说明')
        self.db.rows['harness_task'][0]['ai_note'] = f"【重复登记归并】主任务 {second['task_no']}；保留原记录"
        value, error = harness_api.task_set(first['task_no'], 'open')
        self.assertIsNone(value)
        self.assertIn('已归并至', error)
        self.assertEqual(self.db.rows['harness_task'][0]['status'], 'dropped')

    def test_api_only_labels_owned_preconditions_as_not_started(self):
        app = Flask(__name__)
        app.register_blueprint(harness_api.harness_bp)
        for error, status, receipt in [(TaskRejected('已有原任务'), 400, 'not_started'),
                                       (ValueError('database result decode failed'), 500, None)]:
            with self.subTest(error=error), patch.object(harness_api, 'task_add', side_effect=error):
                response = app.test_client().post('/api/erp/harness/task', json={'title': '新任务'})
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json.get('effect_state'), receipt)


if __name__ == '__main__':
    unittest.main()
