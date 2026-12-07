import os
import tempfile
import unittest
from unittest.mock import patch
from business import coo_agent
import operator_coaching as coaching

URL='https://example.feishu.cn/docx/ABC'
TASK={'task_no':'T-20261123-005','title':'点胶执行','owner':'品质','status':'open'}
DOC={'success':True,'complete':True,'kind':'docx','text':'前文\n发言人 01:27:22\n点胶检查发现遗漏。\n后文'}

class CoachingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def call(self,name,**args):
        return coaching.run({'arguments':args,'name':name,'scope':{'tasks':[TASK['task_no']],'document':URL},
                             'job_id':'unit','directory':self.temp.name})
    @patch.dict(os.environ,SOAI_DAVID_AUTONOMY='on')
    def test_cannot_read_other_task_or_write_unverified_words(self):
        with self.assertRaises(ValueError): self.call('coaching_task',task_no='T-20261123-999')
        with patch.object(coo_agent.store,'ok',return_value=True),patch.object(coo_agent.store,'select',return_value=[TASK]), \
             patch.object(coo_agent.erp,'feishu_doc_text',return_value=DOC) as fetch,patch.object(coaching.meeting_progress,'supplier_labels',return_value={}), \
             patch.object(coaching.task_progress,'report') as save:
            self.assertIn('01:27:22',self.call('coaching_document',anchor='01:27:22')['text'])
            with self.assertRaises(ValueError): self.call('coaching_progress',task_no=TASK['task_no'],subject='点胶',quote='已经全部完成')
            save.assert_not_called()
            self.call('coaching_progress',task_no=TASK['task_no'],subject='点胶',quote='点胶检查发现遗漏')
            self.assertEqual(save.call_args.kwargs['passage'],'发言人 01:27:22\n点胶检查发现遗漏。')
            self.assertTrue(save.call_args.kwargs['preserve_current'])
            fetch.assert_called_once_with(URL)
            with tempfile.TemporaryDirectory() as fresh:
                self.assertEqual(coaching._document(URL, fresh), DOC['text'])
            self.assertEqual(fetch.call_count, 2)
    @patch.dict(os.environ,SOAI_DAVID_AUTONOMY='off')
    def test_revoked_service_grant_stops_business_work(self):
        with self.assertRaises(ValueError): self.call('coaching_document')
