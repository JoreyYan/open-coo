"""Quality attachments use a bounded configurable download limit before ERP upload."""
import os
import unittest
from unittest.mock import Mock, patch
from business import coo_agent


class AttachmentSizeTests(unittest.TestCase):
    def test_attachments_above_old_twenty_mib_limit_reach_erp_unchanged(self):
        data=b'x'*(23*1024*1024)
        for configured,expected in [(None,50*1024*1024),('33554432',33554432)]:
            with self.subTest(limit=configured), patch.dict(os.environ,{},clear=False):
                if configured is None:os.environ.pop('COO_ATTACHMENT_MAX_BYTES',None)
                else:os.environ['COO_ATTACHMENT_MAX_BYTES']=configured
                issue={'id':'fixture-uuid','issue_no':'QI-1','status':'开启','files':[]}
                row={'message_id':'om_fixture','sender':'同事','at':'fixture','files':[
                    {'file_name':'report.pptx','file_key':'fixture-key','kind':'file'}]}
                with patch.object(coo_agent.erp,'quality_issue_by_no',return_value=issue), \
                        patch.object(coo_agent,'_group_file_rows',return_value=[row]), \
                        patch.object(coo_agent.feishu,'download',return_value=(data,None)) as download, \
                        patch.object(coo_agent.erp,'quality_issue_attach',return_value={'success':True,'files':[{}]}) as upload:
                    ctx={'actor':coo_agent.identity.Actor(email='member@example.invalid',name='同事',surface='feishu')}
                    result=coo_agent._attach_file_to_issue({'issue_no':'QI-1','file_name':'report.pptx'},ctx,None)
                    self.assertTrue(result['ok'])
                    self.assertEqual(result['bytes'],len(data))
                    self.assertEqual(download.call_args.kwargs['max_bytes'],expected)
                    self.assertIs(upload.call_args.args[2],data)

    def test_downloader_stops_at_limit_and_preserves_remote_limit_errors(self):
        response=Mock(status_code=200)
        response.iter_content.return_value=[b'ab',b'cd']
        with patch.object(coo_agent.feishu,'token',return_value='fixture'), \
                patch.object(coo_agent.feishu.requests,'get',return_value=response):
            value,error=coo_agent.feishu.download('om_fixture','fixture-key',max_bytes=3)
            self.assertIsNone(value)
            self.assertIn('3 字节',error)
            value,error=coo_agent.feishu.download('om_fixture','fixture-key',max_bytes=4)
            self.assertEqual(value,b'abcd')
            self.assertIsNone(error)
            response.status_code=400
            response.json.return_value={'code':234037,'msg':'Remote size limit'}
            value,error=coo_agent.feishu.download('om_fixture','fixture-key',max_bytes=100)
            self.assertIsNone(value)
            self.assertIn('234037',error)
