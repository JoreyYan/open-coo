import unittest
from unittest.mock import patch
from flask import Flask
import purchase_reconciliation_api as api


class ReconciliationTests(unittest.TestCase):
    def source(self, identity='a', **changes):
        return dict(id=identity, supplier_record_id='supplier1', supplier_name='Supplier',
                    total_pcs=100, status='已发货', **changes)

    def test_split_inspections_do_not_multiply_declared_qty(self):
        checks = [dict(id='i1', asn_id='a', status='已入库', inbounded_qty=30),
                  dict(id='i2', asn_id='a', status='待检', inbounded_qty=0)]
        rows, suppliers = api.project([self.source(), self.source()], checks + checks)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['total_pcs'], 100)
        self.assertEqual(rows[0]['inbounded_qty'], 30)
        self.assertEqual(rows[0]['stock_status'], '部分入库')
        self.assertEqual(len(suppliers), 1)

    def test_cancelled_and_void_are_excluded(self):
        sources = [self.source(str(i)) for i in range(3)]
        sources[0]['status'] = '已取消'; sources[1]['status'] = '已作废'
        rows, _ = api.project(sources, [dict(id='i', asn_id='2', status='已作废', inbounded_qty=100)])
        self.assertEqual([r['id'] for r in rows], ['2'])
        self.assertEqual(rows[0]['inbounded_qty'], 0)

    def test_legacy_closed_is_not_assumed_fully_received(self):
        rows, _ = api.project([self.source(kind='返修回货')], [dict(id='i', asn_id='a', status='已入库')])
        self.assertEqual(rows[0]['stock_status'], '数量待核对')
        self.assertEqual(rows[0]['kind'], '返修回货')
        self.assertEqual(rows[0]['inbounded_qty'], 0)

    def test_same_name_suppliers_remain_separate(self):
        a, b = self.source(), self.source('b')
        b['supplier_record_id'] = 'supplier2'
        _, suppliers = api.project([a, b], [])
        self.assertEqual(len(suppliers), 2)

    def test_pagination_reads_beyond_database_default(self):
        class Query:
            def select(self, *_): return self
            def order(self, *_): return self
            def range(self, start, end):
                self.data = [{'id': i} for i in range(start, min(end + 1, 1201))]
                return self
            def execute(self): return self
        class DB:
            def table(self, *_): return Query()
        self.assertEqual(len(api.read_all(DB(), 'supplier_asn')), 1201)

    def test_auth_and_read_failure(self):
        app = Flask(__name__); app.register_blueprint(api.purchase_reconciliation_bp)
        with app.test_client() as client, patch.object(api, '_sb') as db:
            with patch.object(api, 'actor', side_effect=PermissionError('登录已过期')):
                self.assertEqual(client.get('/api/erp/purchase-reconciliation').status_code, 401)
                db.assert_not_called()
            with patch.object(api, 'actor', return_value='user'), patch.object(api, 'read_all', side_effect=RuntimeError('unavailable')):
                self.assertEqual(client.get('/api/erp/purchase-reconciliation').status_code, 503)


if __name__ == '__main__':
    unittest.main()
