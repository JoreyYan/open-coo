"""Payment-only reissue validation; all fixtures are synthetic."""
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from decimal import Decimal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from invoice_claims import source_groups, validated_lines, apply_receivable_claims, decimal


class ClaimRulesTest(unittest.TestCase):
    def setUp(self):
        self.records = [{'record_id': str(i), 'fields': {'客户订单号': 'PO-TEST',
                         '智子料号': 'M22-TEST', '产品': 'Test product', '关联订单': ['order-test'],
                         '数量': qty, '单价_RMB': '160'}} for i, qty in enumerate([367, 116, 100, 82, 82])]
        self.groups = source_groups(self.records)
        self.rows = [{'group_id': self.groups[0]['group_id'], 'qty': '330', 'unit_price': '160', 'po_line': '10'},
                     {'group_id': self.groups[0]['group_id'], 'qty': '417', 'unit_price': '80', 'po_line': '20'}]

    def test_group_split_adjustment_preserves_original(self):
        before = deepcopy(self.records)
        lines, original, revised, delta = validated_lines(self.groups, self.rows)
        self.assertEqual((original, revised, delta), ('119520.00', '86160.00', '-33360.00'))
        self.assertEqual([line['po_line'] for line in lines], ['10', '20'])
        self.assertEqual(self.records, before)
        self.assertEqual(sum(Decimal(r['qty']) for r in lines), 747)

    def test_quantity_and_group_cannot_be_fabricated(self):
        for changed in ({'qty': '331'}, {'group_id': 'unknown'}, {'qty': '-1'}, {'qty': 'NaN'},
                        {'qty': '0'}, {'qty': '330.0000001'}, {'unit_price': ''}, {'unit_price': None},
                        {'unit_price': 'Infinity'}, {'unit_price': '-1'}, {'po_line': '<script>'}):
            rows = deepcopy(self.rows)
            rows[0].update(changed)
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                validated_lines(self.groups, rows)

    def test_same_part_different_order_is_not_interchangeable(self):
        other = deepcopy(self.records[0])
        other['record_id'] = 'other'
        other['fields']['客户订单号'] = 'OTHER-PO'
        groups = source_groups(self.records + [other])
        self.assertEqual(len(groups), 2)
        with self.assertRaises(ValueError):
            validated_lines(groups, self.rows)

    def test_reissue_replaces_ar_amount_without_duplicate_quantity(self):
        rows = [{'master_record_id': 'source', 'invoice_no': 'ORIGINAL', 'amount': 119520,
                 'qty': 747, 'ship_date': '2026-10-23', 'due_date': '2026-11-30'}]
        claim = {'original_amount': '119520', 'amount': '86160', 'adjustment': '-33360',
                 'claim_no': 'INV-C-TEST', 'issue_date': '2026-11-18'}
        result = apply_receivable_claims(rows, {'source': claim})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['amount'], 86160)
        self.assertEqual(result[0]['invoice_no'], 'ORIGINAL')
        self.assertEqual(result[0]['qty'], 747)
        self.assertEqual(result[0]['due_date'], '2026-11-30')
        self.assertEqual(result[0]['claim_invoice_no'], 'INV-C-TEST')

    def test_source_amount_mismatch_blocks_ar(self):
        with self.assertRaises(ValueError):
            apply_receivable_claims([{'master_record_id': 'source', 'amount': 10}],
                                   {'source': {'original_amount': '11', 'claim_no': 'INV-C-TEST'}})

    def test_decimal_price_and_rounding(self):
        group = [{**self.groups[0], 'qty': '1', 'unit_price': '1.005'}]
        rows = [{'group_id': group[0]['group_id'], 'qty': '1', 'unit_price': '1.005'}]
        self.assertEqual(validated_lines(group, rows)[1:], ('1.01', '1.01', '0.00'))
        self.assertEqual(decimal('1,000.125'), Decimal('1000.125'))


if __name__ == '__main__':
    unittest.main()
