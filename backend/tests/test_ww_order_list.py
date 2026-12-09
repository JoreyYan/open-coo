"""Read-only fixtures: no production database or application scheduler."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ww_order_api as api


class Query:
    def __init__(self, rows, cap=500):
        self.rows = rows
        self.cap = cap
        self.filters = []
        self.orders = []
        self.ranges = []

    def table(self, name):
        assert name == 'ww_order'
        return self

    def select(self, fields):
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def order(self, key, desc):
        self.orders.append((key, desc))
        return self

    def range(self, start, end):
        self.ranges.append((start, end))
        return self

    def execute(self):
        data = [r for r in self.rows if all(r.get(k) == v for k, v in self.filters)]
        for key, desc in reversed(self.orders):
            data.sort(key=lambda r: r[key], reverse=desc)
        start, end = self.ranges[-1]
        return SimpleNamespace(data=[dict(r) for r in data[start:min(end + 1, start + self.cap)]])


class WorkOrderListTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(api.ww_order_bp)
        self.rows = [dict(id=f'{i:04d}', created_at='2026-01-01',
                          year='26' if i % 2 else '25', gen='AC', seq_start=1,
                          qty=2, status='作废' if i % 3 == 0 else '已开立',
                          po_no=f'PO-{i % 2}', po_line_no=1 if i % 4 else 2)
                     for i in range(1205)]

    def get(self, query, path='/api/erp/ww/list'):
        with patch.object(api, '_sb', return_value=query):
            return self.app.test_client().get(path)

    def test_all_years_and_statuses_beyond_server_cap(self):
        query = Query(self.rows, cap=200)
        response = self.get(query)
        data = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])
        self.assertEqual(len(data['items']), 1205)
        self.assertEqual(len({r['id'] for r in data['items']}), 1205)
        self.assertEqual(data['items'][0]['id'], '1204')
        self.assertEqual({r['year'] for r in data['items']}, {'25', '26'})
        self.assertEqual({r['status'] for r in data['items']}, {'作废', '已开立'})
        self.assertTrue(all(len(r['first_code']) == 9 and len(r['last_code']) == 9 for r in data['items']))
        self.assertEqual(query.ranges[-1][0], 1205)

    def test_existing_creation_page_filter_preserved(self):
        data = self.get(Query(self.rows), '/api/erp/ww/list?po_no=PO-0&po_line_no=2').get_json()
        self.assertEqual(len(data['items']), 302)
        self.assertTrue(all(r['po_no'] == 'PO-0' and r['po_line_no'] == 2 for r in data['items']))

    def test_empty(self):
        d = self.get(Query([])).get_json()
        self.assertEqual((d['success'], d['items']), (True, []))
        self.assertIsNone(d.get('completed_qty_error'))
        self.assertIsNone(d.get('declared_qty_error'))

    def test_failure_on_later_batch_does_not_return_partial_success(self):
        query = Query(self.rows)
        original = query.execute
        def execute():
            if len(query.ranges) > 1:
                raise RuntimeError('simulated database unavailable')
            return original()
        query.execute = execute
        response = self.get(query)
        self.assertEqual(response.status_code, 500)
        self.assertFalse(response.get_json()['success'])
        self.assertNotIn('items', response.get_json())


if __name__ == '__main__':
    unittest.main()
