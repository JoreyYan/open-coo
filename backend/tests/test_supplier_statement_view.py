import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from supplier_statement_view import quantity_statement


class SupplierStatementViewTests(unittest.TestCase):
    def test_removes_prices_and_amounts_at_every_level(self):
        data = {'payment_method': '月结', 'monthly_days': 30, 'supplier_name': 'Supplier',
                'total_amount': 300, 'due_amount': 200, 'new_private_field': 'secret',
                'monthly': [{'month': '2026-11', 'qty': 3, 'due_date': '2026-12-30',
                             'status': '未到期', 'amount': 300, 'unpriced': 1, 'new_private_field': 'secret'}],
                'lines': [{'order_no': 'PO-1', 'qty': 3, 'unit_price': 100, 'price_src': '采购单',
                           'amount': 300, 'new_private_field': 'secret'}]}
        original = copy.deepcopy(data)
        result = quantity_statement(data)
        self.assertEqual(set(result), {'payment_method', 'monthly_days', 'supplier_name', 'monthly', 'lines'})
        self.assertEqual(set(result['monthly'][0]), {'month', 'qty', 'due_date', 'status'})
        self.assertEqual(set(result['lines'][0]), {'date_ms', 'batch_code', 'order_no', 'zb_code', 'material', 'product', 'part_no', 'qty'})
        self.assertEqual(result['monthly'][0]['qty'], 3)
        self.assertEqual(result['lines'][0]['order_no'], 'PO-1')
        self.assertEqual(data, original)

    def test_empty_statement(self):
        result = quantity_statement({})
        self.assertEqual(result['monthly'], [])
        self.assertEqual(result['lines'], [])


if __name__ == '__main__':
    unittest.main()
