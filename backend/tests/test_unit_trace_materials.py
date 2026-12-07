"""Historical confirmations must not fabricate warehouse movements or lot links."""
import json
import unittest
from unittest.mock import Mock, patch

import unit_trace_api as ut
from ww_material_history import END, START, public_history, read_history


def supplement(**overrides):
    data = {'schema_version': 1, 'record_id': 'history-a', 'ww_no': 'WW-26AK',
            'recorded_at': '2026-11-08T16:28:13+00:00', 'confirmed_by': '确认人',
            'source': '历史确认', 'scope_note': '整批历史资料，不代表单台配对。',
            'materials': [{'material_code': 'ZB-000199', 'name': '绕组PCB',
                           'planned_qty': 410, 'received_qty': 406, 'returned_qty': 74}]}
    data.update(overrides)
    return START + '\n' + json.dumps(data, ensure_ascii=False) + '\n' + END


class HistoryTests(unittest.TestCase):
    def test_only_explicit_validated_block_is_exposed(self):
        note = '联系电话和无关备注不可外露\n' + supplement() + '\n内部备注'
        history = read_history(note, 'WW-26AK')
        self.assertEqual(history['materials'][0]['net_retained_qty'], 332)
        self.assertNotIn('联系电话', json.dumps(history, ensure_ascii=False))
        self.assertNotIn('batch_number', history['materials'][0])
        self.assertIsNone(read_history('普通备注，计划410实收406', 'WW-26AK'))

    def test_rejects_malformed_duplicate_and_wrong_order(self):
        for note in (START, END, END + START, START + 'bad' + END,
                     supplement() + supplement(), supplement(ww_no='WW-26AC')):
            with self.subTest(note=note), self.assertRaises(ValueError):
                read_history(note, 'WW-26AK')

    def test_rejects_invalid_quantities_and_unlabelled_lots(self):
        for fields in ({'received_qty': True}, {'returned_qty': 407},
                       {'net_retained_qty': 400}, {'received_qty': float('nan')},
                       {'batch_number': 'HIST-01'}, {'batch_kind': 'supplier'}):
            row = {'material_code': 'ZB-000199', 'name': 'PCB', 'received_qty': 406, 'returned_qty': 74, **fields}
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                read_history(supplement(materials=[row]), 'WW-26AK')

    def test_historical_aggregation_does_not_assume_a_received_quantity(self):
        row = {'material_code': 'ZB-000010', 'name': '磁芯',
               'batch_number': 'HIST-26AK-CORE-01', 'batch_kind': 'historical_aggregation'}
        history = read_history(supplement(materials=[row]), 'WW-26AK')
        self.assertEqual(history['materials'][0]['batch_kind'], 'historical_aggregation')
        self.assertNotIn('received_qty', history['materials'][0])

    def test_public_material_facts_exclude_all_internal_notes_and_keys(self):
        row = {'material_code': 'ZB-000199', 'name': 'PCB', 'received_qty': 406, 'returned_qty': 74,
               'note': '内部收料核对', 'reference_note': '内部来源核对', 'internal_note': '原始差异说明',
               'source_movements': ['out:receipt-a'], 'related_movements': ['out:receipt-b']}
        history = read_history(supplement(materials=[row]), 'WW-26AK')
        self.assertEqual(history['materials'][0]['note'], '内部收料核对')
        visible = public_history(history)
        self.assertEqual(set(visible), {'schema_version', 'ww_no', 'materials'})
        self.assertEqual(visible['materials'][0], {'material_code': 'ZB-000199', 'name': 'PCB',
                         'received_qty': 406, 'returned_qty': 74, 'net_retained_qty': 332})

    def test_source_keys_must_be_unique_and_well_formed(self):
        for fields in ({'source_movements': 'out:a'}, {'source_movements': ['']},
                       {'source_movements': ['out:a', 'out:a']},
                       {'source_movements': ['out:a'], 'related_movements': ['out:a']}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                read_history(supplement(materials=[{'material_code': 'ZB-A', 'name': 'A', **fields}]), 'WW-26AK')


class MaterialsTests(unittest.TestCase):
    @patch('ww_kitting_api.get_plan', return_value={'plan': [
        {'material_no': 'ZB-000199', 'material_record_id': 'pcb', 'name': 'PCB', 'qty': 410}]})
    @patch.object(ut, '_issued_lines', return_value=[])
    @patch.object(ut, '_batch', return_value={'id': 'work-id', 'ww_no': 'WW-26AK', 'in_range': True})
    def test_history_is_separate_from_issue_totals(self, _batch, moves, _plan):
        sb = Mock()
        sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [{'note': supplement()}]
        result = ut._materials(sb, '26AK00802')
        self.assertEqual(result['history']['materials'][0]['net_retained_qty'], 332)
        self.assertEqual(result['plan'][0]['issued_qty'], 0)
        self.assertFalse(result['plan'][0]['has_issue_records'])
        self.assertEqual(result['issues'], [])
        sb.table.return_value.update.assert_not_called()
        sb.table.return_value.insert.assert_not_called()

    @patch('ww_kitting_api.get_plan', return_value={'plan': []})
    @patch.object(ut, '_inbound_for', return_value=None)
    @patch.object(ut, '_issued_lines', return_value=[{'material_record_id': 'pcb', 'material': 'PCB',
          'src_key': 'out:direct', 'material_code': 'ZB-000199', 'qty': 402, 'batch_number': '', 'outbound_no': 'OUT-1'}])
    @patch.object(ut, '_batch', return_value={'id': 'work-id', 'ww_no': 'WW-26AK', 'in_range': True})
    def test_invalid_history_warns_but_preserves_warehouse_issues(self, _batch, _moves, _inbound, _plan):
        sb = Mock()
        sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [{'note': START}]
        result = ut._materials(sb, '26AK00802')
        self.assertTrue(result['history_error'])
        self.assertIsNone(result['history'])
        self.assertEqual(result['issues'][0]['lines'][0]['qty'], 402)

    @patch.object(ut, '_batch', return_value={'id': 'work-id', 'ww_no': 'WW-26AK', 'in_range': False})
    def test_out_of_range_code_never_receives_batch_history(self, _batch):
        sb = Mock()
        result = ut._materials(sb, '26AK02066')
        self.assertFalse(result['ok'])
        sb.table.assert_not_called()

    @patch.object(ut, '_fetch_all')
    def test_links_resolve_live_rows_but_never_claim_other_orders_or_invalid_stock(self, fetch):
        valid = {'src_key': 'out:a', 'direction': 'out', 'order_no': '', 'status': '有效',
                 'material_code': 'ZB-A', 'qty': 40, 'remark': '[入库批号:LOT-A]'}
        rows = [valid, {**valid, 'src_key': 'out:pool'},
                {**valid, 'src_key': 'out:other', 'order_no': 'WW-26AH'},
                {**valid, 'src_key': 'out:revoked', 'status': '已冲销'},
                {**valid, 'src_key': 'out:wrong', 'material_code': 'ZB-B'},
                {**valid, 'src_key': 'out:in', 'direction': 'in'},
                {**valid, 'src_key': 'out:negative', 'qty': -1}]
        fetch.return_value = rows + [valid]
        history = {'materials': [{'material_code': 'ZB-A',
                    'source_movements': ['out:a', 'out:other', 'out:revoked', 'out:wrong', 'out:in', 'out:negative'],
                    'related_movements': ['out:pool']}]}
        linked, related, missing = ut._linked_issues(Mock(), history, 'WW-26AK')
        self.assertEqual([r['src_key'] for r in linked], ['out:a'])
        self.assertEqual(linked[0]['batch_number'], 'LOT-A')
        self.assertEqual([r['src_key'] for r in related], ['out:pool'])
        self.assertEqual(missing, 5)

    @patch('ww_kitting_api.get_plan', return_value={'plan': [
        {'material_no': 'ZB-000199', 'material_record_id': 'pcb', 'name': 'PCB', 'qty': 410}]})
    @patch.object(ut, '_inbound_for', return_value=None)
    @patch.object(ut, '_batch', return_value={'id': 'work-id', 'ww_no': 'WW-26AK', 'in_range': True})
    def test_warehouse_and_history_links_are_deduplicated_and_pool_is_not_issued(self, _batch, _inbound, _plan):
        actual = {'src_key': 'out:a', 'material_record_id': 'pcb', 'material': 'PCB',
                  'material_code': 'ZB-000199', 'qty': 402, 'batch_number': '', 'outbound_no': 'OUT-A'}
        pool = {**actual, 'src_key': 'out:pool', 'qty': 6, 'outbound_no': 'OUT-B'}
        sb = Mock()
        sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [{'note': supplement()}]
        with patch.object(ut, '_issued_lines', return_value=[actual]), \
             patch.object(ut, '_linked_issues', return_value=([actual], [pool, actual], 0)):
            result = ut._materials(sb, '26AK00802')
        self.assertEqual(result['plan'][0]['issued_qty'], 402)
        self.assertEqual(result['plan'][0]['related_source_count'], 1)
        self.assertEqual(len(result['issues'][0]['lines']), 1)
        self.assertEqual(result['related_sources'][0]['qty'], 6)


if __name__ == '__main__':
    unittest.main()
