"""Delivery projections preserve schedule and distinguish reports from generated prompts."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import delivery_board as board


class DeliveryBoardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {'COO_DELIVERY_BOARD_STATE_DIR': self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.config = {'version': 1, 'boards': [{'id': 'demo', 'owner_id': 'boss', 'app_token': 'base',
                       'table_id': 'main', 'task_table_id': 'tasks', 'url': 'https://example.invalid/base',
                       'products': {'22kW': 'ZZ-H2500011'},
                       'records': [{'key': 'pcb', 'record_id': 'record', 'product': '22kW', 'refs': ['T-1']}]}]}
        Path(self.temp.name, 'boards.json').write_text(json.dumps(self.config), encoding='utf-8')
        self.rows = {'main': [{'record_id': 'record', 'fields': {'稳定编号': 'pcb', '产品': '22kW',
                     '排程起点': 12345, '数量': 406, '最新进展': '原计划', '责任单位': '卓胜'}}], 'tasks': []}
        self.writes = []
        self.fail_after_write = False
        self.patch = patch.object(board, '_api', side_effect=self.api)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def api(self, method, config, suffix, body=None, params=None, table=None):
        rows = self.rows[table or 'main']
        if method == 'GET':
            if suffix == '/records':
                return {'items': copy.deepcopy(rows), 'has_more': False}
            return {'record': copy.deepcopy(next(r for r in rows if suffix.endswith('/' + r['record_id'])))}
        self.writes.append((method, table, copy.deepcopy(body)))
        if method == 'POST':
            rows.append({'record_id': 'task-' + str(len(rows)), **copy.deepcopy(body)})
            self.assertEqual(__import__('uuid').UUID(params['client_token']).version, 4)
        else:
            next(r for r in rows if suffix.endswith('/' + r['record_id']))['fields'].update(body['fields'])
        if self.fail_after_write:
            self.fail_after_write = False
            raise ConnectionError('response lost after accepted write')
        return {}

    def request(self, **changes):
        value = {'name': 'update_delivery_progress', 'principal_id': 'boss', 'human_message': True,
                 'source_message': '今天已收到406pcs。', 'operation_id': 'operation1',
                 'arguments': {'board_id': 'demo', 'record_key': 'pcb', 'progress': '今天已收到406pcs'}}
        value.update(changes)
        return value

    def test_report_preserves_baseline_and_reuses_verified_receipt_after_restart(self):
        result = board.run(self.request())
        self.assertTrue(result['verified'])
        fields = self.rows['main'][0]['fields']
        self.assertEqual((fields['排程起点'], fields['数量'], fields['责任单位']), (12345, 406, '卓胜'))
        self.assertIn('原计划', fields['进展历史'])
        self.assertEqual(board.run(self.request()), result)
        self.assertEqual(len(self.writes), 1)
        changed = self.request(source_message='今天收到278pcs', arguments={
            'board_id': 'demo', 'record_key': 'pcb', 'progress': '今天收到278pcs'})
        with self.assertRaisesRegex(ValueError, '不能更换'):
            board.run(changed)

    def test_unknown_write_is_reconciled_read_only_without_second_mutation(self):
        self.fail_after_write = True
        with self.assertRaises(ConnectionError):
            board.run(self.request())
        read = board.run(self.request(name='get_delivery_board', arguments={}))
        self.assertEqual(read['boards'][0]['receipts'][0]['operation_id'], 'operation1')
        self.assertTrue(board.run(self.request())['verified'])
        self.assertEqual(len(self.writes), 1)

    def test_unconfirmed_write_is_not_resent(self):
        self.fail_after_write = True
        with self.assertRaises(ConnectionError):
            board.run(self.request())
        self.rows['main'][0]['fields']['更新凭据'] = 'manual-other-change'
        with self.assertRaisesRegex(RuntimeError, '不重复提交'):
            board.run(self.request())
        self.assertEqual(len(self.writes), 1)

    def test_other_user_generated_prompt_fabricated_report_and_wrong_product_rejected(self):
        for change in ({'principal_id': 'quality'}, {'human_message': False}, {'source_message': '请检查交期'}):
            with self.subTest(change=change), self.assertRaises(PermissionError):
                board.run(self.request(**change))
        self.rows['main'][0]['fields']['产品'] = 'HVCMC'
        with self.assertRaisesRegex(ValueError, '归属'):
            board.run(self.request())
        self.assertFalse(self.writes)

    def test_sync_only_explicit_products_keeps_records_and_human_progress(self):
        tasks = [{'task_no': 'T-1', 'title': '卓胜PCB', 'owner': '采购', 'status': 'open',
                  'detail': '归属产品料号：ZZ-H2500011\n原要求', 'due_date': '2026-10-21',
                  'progress': {'text': '已进入SMT', 'waiting_on': '等放行', 'at': '2026-10-20T00:00:00Z'}},
                 {'task_no': 'T-2', 'title': '22kW同关键词', 'detail': '讨论ZZ-H2500011'},
                 {'task_no': 'T-3', 'scope_kind': 'system', 'product_code': 'ZZ-H2500011'}]
        self.assertEqual(board.sync(tasks), [])
        self.assertEqual(len(self.rows['tasks']), 1)
        self.assertIn('已进入SMT', self.rows['main'][0]['fields']['ERP同步进展'])
        self.assertEqual(self.rows['main'][0]['fields']['最新进展'], '原计划')
        count = len(self.writes)
        self.assertEqual(board.sync(tasks), [])
        self.assertEqual(len(self.writes), count)
        tasks[0]['progress']['text'] = '客户待确认'
        board.sync(tasks)
        self.assertEqual(len(self.rows['tasks']), 1)
        self.assertIn('客户待确认', self.rows['main'][0]['fields']['ERP同步进展'])
        self.assertEqual(self.rows['main'][0]['fields']['排程起点'], 12345)

    def test_sync_error_visible_without_breaking_task_snapshot(self):
        with patch.object(board, '_records', side_effect=ConnectionError('unavailable')):
            self.assertEqual(board.sync([])[0]['error'], 'unavailable')
        value = board.run(self.request(name='get_delivery_board', arguments={}))
        self.assertEqual(value['boards'][0]['erp_sync']['error'], 'unavailable')

    def test_empty_feishu_table_can_return_null_items(self):
        with patch.object(board, '_api', return_value={'items': None, 'has_more': False}):
            self.assertEqual(board._records(self.config['boards'][0]), [])

    def test_counts_exclude_blank_default_rows_and_distinguish_erp_tasks(self):
        self.rows['main'].append({'record_id': 'blank', 'fields': {'产品': None}})
        self.rows['tasks'].append({'record_id': 'existing', 'fields': {'任务号': 'T-1', '产品': '22kW'}})
        value = board.run(self.request(name='get_delivery_board', arguments={}))['boards'][0]
        self.assertEqual(value['record_count'], 1)
        self.assertEqual(value['product_counts'], {'22kW': 1})
        self.assertEqual(value['erp_task_count'], 1)
        self.assertEqual(len(value['records']), 1)
        self.assertEqual(value['erp_tasks'][0]['fields']['任务号'], 'T-1')


if __name__ == '__main__':
    unittest.main()
