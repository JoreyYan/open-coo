"""ERP assistant notifications stay private even when legacy group settings remain configured."""
import os
import unittest
from unittest.mock import Mock, patch
import harness_api
import project_api
import quality_issue_doc
import quality_goal_api


class PrivateNotificationTests(unittest.TestCase):
    def test_broadcast_sender_rejects_before_network(self):
        with patch.object(harness_api.requests,'post') as post:
            with self.assertRaisesRegex(ValueError,'只允许私聊'):
                harness_api.send_text('oc_group','任务交办')
            post.assert_not_called()

    def test_quality_documents_notify_people_and_never_fall_back_to_group(self):
        with patch.object(harness_api,'resolve_open_ids',return_value={'负责人':'ou_owner'}), \
                patch.object(harness_api,'send_dm',return_value='om_private') as send:
            quality_issue_doc._post_private({'opened_by_name':'负责人'},'https://example.test/doc')
            quality_goal_api._post_private({'owner_name':'负责人'},'https://example.test/goal')
            self.assertEqual(send.call_count,2)
            self.assertTrue(all(c.args[0]=='ou_owner' for c in send.call_args_list))
        with patch.object(harness_api,'resolve_open_ids',return_value={}),patch.object(harness_api,'send_dm') as send:
            with self.assertRaises(ValueError):
                quality_issue_doc._post_private({'opened_by_name':'未知'},'https://example.test/doc')
            send.assert_not_called()

    def test_project_notification_ignores_legacy_group_and_verifies_private_receipt(self):
        with patch.dict(os.environ,{'PROJECT_NOTIFY_CHAT_ID':'oc_legacy','SUBITEM_NOTIFY_CHAT_ID':'oc_legacy'}), \
                patch('order_api._get_token',return_value='fixture'),patch.object(project_api._rq,'post') as post:
            post.side_effect=[Mock(json=lambda:{'code':0,'data':{'user_list':[{'user_id':'ou_reviewer'}]}}),
                              Mock(json=lambda:{'code':0,'data':{'message_id':'om_private'}})]
            self.assertTrue(project_api._notify(['reviewer@example.test'],'立项待审批'))
            self.assertEqual(post.call_args.kwargs['params'],{'receive_id_type':'open_id'})
            self.assertEqual(post.call_args.kwargs['json']['receive_id'],'ou_reviewer')


if __name__=='__main__':unittest.main()
