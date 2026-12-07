"""Task-board reads preserve completion semantics and report missing sources."""
from datetime import datetime, timezone
import sys
from pathlib import Path
import unittest
from copy import deepcopy
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'coo'))
import task_board

NOW = datetime(2026, 10, 15, 12, tzinfo=timezone.utc)


class BoardTests(unittest.TestCase):
    def test_same_subject_for_different_registered_products_is_not_collapsed(self):
        row = {'title': '确认交期', 'owner': '甲', 'ref': '会议A', 'status': 'open',
               'created_at': '2026-10-15T01:00:00Z'}
        result = self.board([{**row, 'id': 1, 'task_no': 'T-1', 'detail': '归属产品料号：ZZ-H2500011'},
                             {**row, 'id': 2, 'task_no': 'T-2', 'detail': '归属产品料号：ZL-T250015A'}])
        self.assertEqual(len(result['items']), 2)

    def board(self, tasks=(), inquiries=(), legacy=()):
        data = {'harness_task': list(tasks), 'coo_open_item': list(legacy), 'ai_inquiry': list(inquiries)}
        with patch.object(task_board, 'read_table', side_effect=lambda table: deepcopy(data[table])):
            return task_board.build(lambda: [], NOW)

    def test_explicitly_reconciled_duplicate_keeps_history_but_cannot_resume_followup(self):
        first = {'id': 1, 'task_no': 'T-20261015-003', 'title': '补交期', 'owner': '甲', 'status': 'open',
                 'detail': '主任务已补充原截止日期', 'due_date': '2026-10-20'}
        duplicate = {'id': 2, 'task_no': 'T-20261015-007', 'title': '补交期', 'owner': '甲', 'status': 'dropped',
                     'detail': None, 'ai_note': '【重复登记归并】主任务 T-20261015-003；保留原记录'}
        result = self.board([first, duplicate])
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['aliases'][0]['status'], 'dropped')
        self.assertEqual(result['items'][0]['status'], 'open')
        self.assertEqual(result['items'][0]['due_at'], '2026-10-20')
        for change in [{'owner': '乙'}, {'title': '其他事情'}, {'ref': '其他上下文'}]:
            with self.subTest(change=change):
                self.assertEqual(len(self.board([first, {**duplicate, **change}])['items']), 2)

    def test_deadline_supplement_keeps_earliest_number_and_both_histories(self):
        base = {'title': '更新物料交期', 'owner': '郑子墨', 'ref': '会议 A', 'status': 'open'}
        result = self.board([
            {**base, 'id': 1, 'task_no': 'T-20261015-003', 'created_at': '2026-10-15T12:44:00Z'},
            {**base, 'id': 2, 'task_no': 'T-20261015-007', 'created_at': '2026-10-15T12:47:00Z', 'due_date': '2026-10-17'},
        ], legacy=[{'id': 3, 'ref': 'T-20261015-003', 'owner_name': '郑子墨', 'state': 'open', 'nudge_count': 1}])
        self.assertEqual(len(result['items']), 1)
        item = result['items'][0]
        self.assertEqual(item['ref'], 'T-20261015-003')
        self.assertEqual(item['due_at'], '2026-10-17')
        self.assertEqual(item['aliases'][0]['ref'], 'T-20261015-007')
        self.assertEqual(item['nudge_count'], 1)
        self.assertEqual(sum(h.get('kind') == '登记任务' for h in item['history']), 2)

    def test_similar_work_without_full_identity_stays_separate(self):
        first = {'id': 1, 'task_no': 'T-1', 'title': '采购设备', 'owner': '甲', 'ref': '会议 A',
                 'created_at': '2026-10-15T01:00:00Z', 'status': 'open'}
        for change in [{'owner': '乙'}, {'title': '采购设备二'}, {'ref': '会议 B'},
                       {'ref': None}, {'created_at': None}, {'created_at': '2026-10-16T01:00:00Z'}]:
            with self.subTest(change=change):
                result = self.board([first, {**first, 'id': 2, 'task_no': 'T-2', **change}])
                self.assertEqual(len(result['items']), 2)

    def test_completed_copy_does_not_close_unresolved_work(self):
        first = {'id': 1, 'task_no': 'T-1', 'title': '采购设备', 'owner': '甲', 'ref': '会议 A',
                 'created_at': '2026-10-15T01:00:00Z', 'status': 'open'}
        result = self.board([first, {**first, 'id': 2, 'task_no': 'T-2', 'status': 'done',
                                     'created_at': '2026-10-15T02:00:00Z'}])
        self.assertEqual(result['items'][0]['status'], 'open')

    def test_two_people_inquiries_link_two_matters_without_becoming_owners_or_work(self):
        tasks = [{'id': n, 'task_no': f'T-{n}', 'title': '采购' + topic, 'owner': '郑子墨',
                  'ref': topic, 'status': 'open'} for n, topic in [(1, '拉载测试治具'), (2, '华远DCDC模组')]]
        inquiries = [{'id': n, 'thread_no': f'Q-{n}', 'context_ref': '拉载测试治具 / 华远 DCDC 模组',
                      'to_name': name, 'status': 'answered', 'answer': '已收到'}
                     for n, name in [(1, '郑子墨'), (2, '钱立新')]]
        result = self.board(tasks, inquiries)
        self.assertEqual(len(result['items']), 2)
        self.assertFalse(result['unassigned_communications'])
        for row in result['items']:
            self.assertEqual(row['owner'], '郑子墨')
            self.assertEqual(row['status'], 'open')
            self.assertEqual({c['owner'] for c in row['communications']}, {'郑子墨', '钱立新'})
            self.assertEqual(len(row['communications']), 2)

    def test_ambiguous_and_missing_inquiry_topics_remain_visible(self):
        tasks = [{'id': n, 'task_no': f'T-{n}', 'title': title, 'owner': '甲', 'ref': '设备'}
                 for n, title in [(1, '采购设备'), (2, '维修设备')]]
        result = self.board(tasks, [{'id': 1, 'context_ref': '设备 / 无对应事项', 'to_name': '乙'}])
        self.assertTrue(all(not i['communications'] for i in result['items']))
        self.assertEqual(result['unassigned_communications'][0]['unmatched_topics'], ['设备', '无对应事项'])

    def test_partial_topic_match_does_not_attach_an_inquiry_to_the_wrong_work(self):
        result = self.board([{'id': 1, 'task_no': 'T-1', 'ref': '设备', 'title': '采购设备'}],
                            [{'id': 2, 'context_ref': '设备 / 另一件事'}])
        self.assertFalse(result['items'][0]['communications'])
        self.assertEqual(len(result['unassigned_communications']), 1)
        self.assertEqual(result['unassigned_communications'][0]['linked_refs'], [])

    def test_complete_po_numbers_group_suggestions_without_merging_different_orders(self):
        legacy = [{'id': 1, 'ref': '00000299-PO', 'title': '催交期：00000299-PO 徐州恒通 剩 5，影响 ZZ-H2500011 缺口 6'},
                  {'id': 2, 'ref': '00000300-PO', 'title': '补交期：00000300-PO 徐州恒通 剩 6'}]
        tasks = [{'id': 3, 'task_no': 'T-1', 'title': '催交期 00000299-PO', 'status': 'proposed'},
                 {'id': 4, 'task_no': 'T-2', 'title': '统筹 00000299-PO 和 99999999-PO'}]
        result = self.board(tasks, legacy=legacy)
        by_id = {i['id']: i for i in result['items']}
        self.assertEqual(by_id['erp:3']['matter_key'], by_id['legacy:1']['matter_key'])
        self.assertNotEqual(by_id['legacy:2']['matter_key'], by_id['legacy:1']['matter_key'])
        self.assertNotEqual(by_id['erp:4']['matter_key'], by_id['legacy:1']['matter_key'])
        self.assertEqual(by_id['legacy:1']['supplier'], '徐州恒通')
        self.assertEqual(by_id['legacy:1']['project'], 'ZZ-H2500011')

    def test_task_subject_takes_priority_over_background_context_or_assignee_department(self):
        cases = [('追踪拉载测试治具物料采购并列交期', 'purchase'),
                 ('联系台湾方确认物料申请审批进度', 'purchase'),
                 ('ERP品质议题按两大类改造', 'operations'),
                 ('北磁磁芯感值公差压缩至 ±2%', 'quality'),
                 ('低温焊锡导入进展', 'production')]
        for title, expected in cases:
            with self.subTest(title=title):
                item = task_board.project('erp', {'id': 1, 'title': title, 'dept': 'quality',
                    'detail': '起因是历史品质异常，需要后续跟进'}, NOW)
                self.assertEqual(item['category'], expected)

    def test_business_category_uses_registration_not_the_owner_department(self):
        row = {'id': 1, 'title': '更新采购系统', 'dept': 'operations', 'source': 'board'}
        result = task_board.project('erp', row, NOW)
        self.assertEqual(result['category'], 'operations')
        self.assertFalse(result['category_inferred'])
        inferred = task_board.project('legacy', {'id': 2, 'ref': 'QI-EXAMPLE', 'title': '采购材料异常'}, NOW)
        self.assertEqual(inferred['category'], 'quality')
        self.assertTrue(inferred['category_inferred'])

    def test_same_business_reference_has_one_matter_key_across_responsible_people(self):
        first = task_board.project('legacy', {'id': 1, 'ref': 'QI-EXAMPLE', 'owner_name': '甲'}, NOW)
        second = task_board.project('dsh', {'id': 2, 'ref': 'QI-EXAMPLE', 'owner_name': '乙'}, NOW)
        self.assertEqual(first['matter_key'], second['matter_key'])
        self.assertNotEqual(first['id'], second['id'])

    def test_reply_and_legacy_close_are_not_verified_resolution(self):
        cases = [('inquiry', {'status': 'answered', 'answer': '下午给'}, 'answered'),
                 ('legacy', {'state': 'closed', 'close_reason': 'ERP 里已不在未关闭列表'}, 'review'),
                 ('erp', {'status': 'done'}, 'done')]
        for source, fields, status in cases:
            self.assertEqual(task_board.project(source, {'id': 1, **fields}, NOW)['status'], status)

    def test_date_deadline_includes_china_business_day(self):
        row = {'id': 1, 'status': 'open', 'due_date': '2026-10-15'}
        self.assertFalse(task_board.project('erp', row, NOW)['overdue'])
        row['due_date'] = '2026-10-14'
        self.assertTrue(task_board.project('erp', row, NOW)['overdue'])
        row['status'] = 'done'
        self.assertFalse(task_board.project('erp', row, NOW)['overdue'])

    def test_source_failure_is_partial_and_preserves_other_sources(self):
        def read(table):
            if table == 'coo_open_item':
                raise RuntimeError('sensitive remote message')
            return [{'id': 1, 'status': 'open'}] if table == 'harness_task' else []
        with patch.object(task_board, 'read_table', side_effect=read):
            result = task_board.build(lambda: [], NOW)
        self.assertTrue(result['partial'])
        self.assertEqual(len(result['items']), 1)
        self.assertNotIn('sensitive', str(result))

    def test_merge_requires_exact_number_and_owner_and_preserves_erp_status(self):
        data = {'harness_task': [{'id': 1, 'task_no': 'T-1', 'owner': '甲', 'status': 'open'}],
                'coo_open_item': [{'id': 2, 'ref': 'T-1', 'owner_name': '甲', 'state': 'closed'},
                                  {'id': 3, 'ref': 'T-1', 'owner_name': '乙', 'state': 'open'}], 'ai_inquiry': []}
        with patch.object(task_board, 'read_table', side_effect=lambda table: data[table]):
            result = task_board.build(lambda: [], NOW)
        self.assertEqual(len(result['items']), 2)
        erp = next(i for i in result['items'] if 'erp' in i['sources'])
        self.assertEqual(erp['status'], 'open')
        self.assertEqual(erp['sources'], ['erp', 'legacy'])

    def test_merge_retains_followup_receipt_time_and_compares_offsets(self):
        data = {'harness_task': [{'id': 1, 'task_no': 'T-1', 'owner': '甲', 'status': 'open',
                                 'last_reminded_at': '2026-10-15T16:00:00Z'}],
                'coo_open_item': [{'id': 2, 'ref': 'T-1', 'owner_name': '甲', 'state': 'open',
                                  'last_nudge_at': '2026-10-16T08:31:00+08:00', 'nudge_count': 1}],
                'ai_inquiry': []}
        with patch.object(task_board, 'read_table', side_effect=lambda table: data[table]):
            result = task_board.build(lambda: [], NOW)
        self.assertEqual(result['items'][0]['last_nudge_at'], '2026-10-16T08:31:00+08:00')
        self.assertEqual(result['items'][0]['nudge_count'], 1)

    def test_reader_paginates_and_rejects_unconfigured_storage(self):
        with patch.object(task_board.store, 'ok', return_value=True), patch.object(task_board.store, 'select',
                side_effect=[[{'id': n} for n in range(500)], [{'id': 500}]]) as select:
            self.assertEqual(len(task_board.read_table('harness_task')), 501)
            self.assertEqual(select.call_args.args[1]['offset'], '500')
        with patch.object(task_board.store, 'ok', return_value=False):
            with self.assertRaises(RuntimeError):
                task_board.read_table('harness_task')

    def test_history_does_not_expose_internal_fields(self):
        row = {'id': 1, 'state': 'closed', 'close_reason': 'ERP 已核对',
               'history': [{'at': '2026-10-15', 'evidence': '已核对', 'internal_secret': 'hidden'}],
               'context_json': 'private conversation'}
        result = task_board.project('dsh', row, NOW)
        self.assertEqual(result['status'], 'verified')
        self.assertNotIn('hidden', str(result))
        self.assertNotIn('private conversation', str(result))

    def test_only_sourced_progress_becomes_evidence_and_does_not_adopt_or_complete(self):
        task = {'id': 1, 'task_no': 'T-20261014-001', 'owner': '甲', 'status': 'proposed',
                'due_date': '2026-10-14'}
        history = [{'kind': 'progress', 'at': '2026-10-15T01:00:00Z', 'text': '普通进展', 'by': '甲'},
                   {'kind': 'progress', 'at': '2026-10-15T02:00:00Z', 'text': '已核实北磁交期', 'by': '管理员',
                    'source': {'channel': 'feishu', 'source_id': 'om_actual'}},
                   {'kind': 'progress', 'at': '2026-10-15T03:00:00Z', 'text': '来源数据不全',
                    'source': {'channel': 'feishu', 'source_id': 'invalid', 'secret': 'hidden'}}]
        item = self.board([task], legacy=[{'id': 2, 'ref': task['task_no'], 'owner_name': '甲',
                                           'state': 'open', 'history': history}])['items'][0]
        self.assertEqual(item['status'], 'proposed')
        self.assertTrue(item['overdue'])
        self.assertEqual(len(item['progress_evidence']), 1)
        evidence = item['progress_evidence'][0]
        self.assertEqual(evidence['text'], '已核实北磁交期')
        self.assertEqual(evidence['by'], '管理员')
        self.assertIsNone(evidence['occurred_at'])
        self.assertEqual(evidence['reported_at'], '2026-10-15T02:00:00Z')
        self.assertNotIn('hidden', str(item))
        self.assertFalse(item['communications'])

    def test_same_source_in_merged_histories_is_one_receipt_per_responsibility(self):
        task = {'id': 1, 'task_no': 'T-20261014-001', 'owner': '甲', 'status': 'open'}
        source = {'channel': 'email', 'source_id': 'soai-mail:' + 'a' * 64, 'mail_ref': 'b' * 32}
        history = [{'kind': 'progress', 'at': '2026-10-15T01:00:00Z', 'text': '已确认', 'source': source},
                   {'kind': 'progress', 'at': '2026-10-15T02:00:00Z', 'text': '已确认另一个细节', 'source': source}]
        item = self.board([task], legacy=[{'id': 2, 'ref': task['task_no'], 'owner_name': '甲',
                                          'state': 'open', 'history': history}])['items'][0]
        self.assertEqual(len(item['progress_evidence']), 1)
        self.assertEqual(item['progress_evidence'][0]['text'], '已确认另一个细节')
        self.assertEqual(sum(h.get('kind') == 'progress' for h in item['history']), 2)

    def test_malformed_historical_source_does_not_hide_its_task_or_fail_the_source(self):
        task = {'id': 1, 'task_no': 'T-20261014-001', 'owner': '甲', 'status': 'open'}
        for source in [{'channel': [], 'source_id': 'om_actual'},
                       {'channel': {}, 'source_id': 'om_actual'}, ['not-a-source-object']]:
            with self.subTest(source=source):
                result = self.board([task], legacy=[{'id': 2, 'ref': task['task_no'], 'owner_name': '甲',
                    'state': 'open', 'history': [{'kind': 'progress', 'at': '2026-10-15T01:00:00Z',
                                                'text': '真实进展保留', 'by': '甲', 'source': source}]}])
                self.assertFalse(result['partial'])
                self.assertEqual(len(result['items']), 1)
                item = result['items'][0]
                self.assertEqual(item['history'][-1]['text'], '真实进展保留')
                self.assertNotIn('source', item['history'][-1])
                self.assertFalse(item['progress_evidence'])


if __name__ == '__main__':
    unittest.main()
