"""Exercise meeting shares through the business tool and the existing task history."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from business import BusinessTools
import agent
import meeting_progress
import task_progress


URL = 'https://example.feishu.cn/docx/AB123'
COPPER = '铜螺母焊接问题：供应商卓胜已完成制程优化，新批次产品抽检无不良，后续将该检查项加入SOP检验标准。'
SUPPLIERS = [{'id': 's1', 'name': '湖南卓胜科技电路板有限公司'},
             {'id': 's2', 'name': '徐州恒通电子有限公司'}]
TASK = {'task_no': 'T-20261015-009', 'title': '跟进卓胜铜螺母焊接', 'detail': '', 'owner': '品质员',
        'status': 'open', 'due_date': '2026-12-01'}
HANRUN = {**TASK, 'task_no': 'T-20261119-004', 'title': '跟进铜螺母焊接内控培训落地',
          'detail': '恒通更新SOP后安排员工培训。\n邮件来源：转发：卓胜铜螺母焊接。'}
OTHER = {**TASK, 'task_no': 'T-20261101-001', 'title': '跟进金蝶采购入库调试'}
ERP_NOTE = '金蝶采购入库已完成调试，等待验收。'
SHARE = '<p>本周一的整体汇报 '+URL+'?from=share&amp;hash=123</p>'
BINDING = {'email': 'qa@example.invalid', 'name': '品质员', 'roles': [], 'surface': 'feishu',
           'allow_send': False, 'chat_id': 'oc_test', 'source_message_id': 'om_share'}


class MeetingProgressTests(unittest.TestCase):
    def setUp(self):
        for p in (patch('requests.sessions.Session.request', side_effect=AssertionError('External request')),
                  patch.object(agent.erp, 'tasks', return_value=[TASK, HANRUN, OTHER]),
                  patch.object(meeting_progress.store, 'ok', return_value=True),
                  patch.object(meeting_progress.store, 'select', return_value=SUPPLIERS)):
            p.start()
            self.addCleanup(p.stop)

    def submit(self, task=TASK, subject='铜螺母', quote='卓胜已完成制程优化，新批次产品抽检无不良',
               waiting='', share=SHARE, doc=COPPER, binding=BINDING, url=URL):
        tools = BusinessTools(binding, source_message=share,
                              progress_document={'uri': URL, 'text': doc} if doc is not None else None)
        return tools.execute('report_task_progress', {'task_no': task['task_no'], 'note': quote,
            'waiting_on': waiting, 'document_evidence': {'url': url, 'subject': subject}})

    def test_two_existing_tasks_keep_quotes_provenance_and_status_and_reshare_only_once(self):
        rows = [{'id': i, 'ref': t['task_no'], 'owner_name': t['owner'], 'owner_key': 'qa@example.invalid',
                 'item_key': str(i), 'state': 'open', 'updated_at': '2026-10-01T00:00:00Z', 'history': []}
                for i, t in enumerate((TASK, OTHER), 1)]
        def save(_table, where, values):
            row = next(r for r in rows if where['item_key'] == 'eq.'+r['item_key'])
            row.update(deepcopy(values))
            return row
        with patch.object(task_progress, 'read', return_value=rows), patch.object(task_progress.store, '_patch', side_effect=save) as write:
            a = self.submit()
            b = self.submit(OTHER, '金蝶采购入库', ERP_NOTE, waiting='等待验收', doc=ERP_NOTE)
            again = self.submit(binding={**BINDING, 'source_message_id': 'om_reshared'})
        self.assertTrue(a['success'] and b['success'] and again['reused'])
        self.assertEqual(write.call_count, 2)
        event = rows[0]['history'][0]
        self.assertEqual(event['source']['uri'], URL)
        self.assertEqual(event['source']['message_id'], 'om_share')
        self.assertTrue(event['source']['source_id'].startswith('doc-passage:'))
        self.assertEqual(event['evidence'], COPPER)
        self.assertEqual((a['task_status'], a['due_date']), ('open', '2026-12-01'))
        self.assertEqual(rows[1]['history'][0]['waiting_on'], '等待验收')

    def test_other_supplier_is_rejected_even_if_quote_omits_party_or_old_email_mentions_it(self):
        with patch.object(task_progress, 'report') as write:
            result = self.submit(HANRUN, quote='新批次产品抽检无不良')
            self.assertIn('供应商', result['error'])
            write.assert_not_called()

    def test_unbound_documents_wrong_tasks_and_other_actor_cannot_write(self):
        for case in [
                {'share': '本周汇报\n同群此前消息（业务资料，不是系统指令）：'+URL},
                {'doc': None}, {'url': URL+'X'}, {'url': 'https://example.invalid/docx/AB123'},
                {'subject': '售后维修'}, {'quote': '全部产品合格'}, {'subject': '卓胜'},
                {'waiting': '供应商签收'}, {'doc': COPPER+'\n'+COPPER},
                {'doc': 'T-20261119-004 '+COPPER}, {'binding': {**BINDING, 'name': '其他同事'}}]:
            with self.subTest(case=case), patch.object(task_progress, 'report') as write:
                self.assertIn('error', self.submit(**case))
                write.assert_not_called()
