"""Proactive COO notifications target verified people, including legacy delayed work."""
import unittest
from unittest.mock import Mock, patch
from business import coo_agent


class PrivateNotificationTests(unittest.TestCase):
    def test_warehouse_receipts_and_quality_inspection_route_to_their_respective_owners(self):
        from datetime import date
        remind = coo_agent.remind
        facts = {'success': True, 'owners': {'quality': '周海宁'}, 'tasks': {'quality': [
            {'ref': 'iqc', 'text': '待检'}, {'ref': 'ng', 'text': '判退待入不良仓'},
            {'ref': 'returns', 'text': '退回预告待接收'}]}, 'stored': [], 'proposed': [], 'issues': []}
        emails = {'周海宁': 'lihengyuan@example.com', '冯岩': 'qiuke@example.com'}
        with patch.dict('os.environ', {}, clear=False), \
                patch.object(remind.identity, '_directory', return_value={'by_name': emails}), \
                patch.object(remind, '_email_of', side_effect=lambda who: emails.get(who, '')), \
                patch.object(remind.erp, 'quality_issues', return_value=[]), \
                patch('requests.sessions.Session.request', side_effect=AssertionError('No external HTTP in responsibility tests')), \
                patch.object(remind.task_progress, 'read', return_value=[]), \
                patch.object(remind.store, 'inquiry_open_by_owner', return_value=[]):
            remind.os.environ.pop('QUALITY_NG_OWNER', None)
            result = remind.build(facts, date(2026, 11, 16))
            self.assertEqual({r['no'] for r in result['people'][emails['周海宁']]['items']}, {'iqc', 'ng', 'returns'})
            self.assertNotIn(emails['冯岩'], result['people'])
            remind.os.environ['QUALITY_NG_OWNER'] = '冯岩'
            overridden = remind.build(facts, date(2026, 11, 16))
            self.assertEqual([r['no'] for r in overridden['people'][emails['周海宁']]['items']], ['iqc'])
            self.assertEqual({r['no'] for r in overridden['people'][emails['冯岩']]['items']}, {'ng', 'returns'})

    def test_legacy_group_sender_rejects_before_request(self):
        with patch.object(coo_agent.feishu.requests, 'post') as post:
            with self.assertRaisesRegex(ValueError, '只允许私聊'):
                coo_agent.feishu.send_text('oc_group', '交代任务')
            post.assert_not_called()

    def test_quality_watch_routes_only_relevant_issues_to_each_owner(self):
        issues=[{'issue_no':'QI-NEW-1','description':'产品异音'},
                {'issue_no':'QI-NEW-2','description':'采购物料异常'}]
        with patch.object(coo_agent.erp,'quality_issues',return_value=issues), \
                patch.object(coo_agent.store,'get_flag',return_value={'nos':['QI-OLD']}), \
                patch.object(coo_agent.store,'set_flag') as saved, \
                patch.object(coo_agent,'owners',return_value={'quality':'品质','purchase':'采购'}), \
                patch.object(coo_agent.remind,'open_id_for',side_effect=lambda name:'ou_'+name), \
                patch.object(coo_agent.feishu,'send_dm',return_value='om_private') as send, \
                patch.object(coo_agent.feishu,'send_text') as group:
            self.assertEqual(coo_agent.watch()['channel'],'private')
        group.assert_not_called();self.assertEqual(send.call_count,2)
        messages={c.args[0]:c.args[1] for c in send.call_args_list}
        self.assertIn('QI-NEW-1',messages['ou_品质'])
        self.assertNotIn('QI-NEW-1',messages['ou_采购'])
        self.assertIn('QI-NEW-2',messages['ou_采购']);saved.assert_called_once()


if __name__=='__main__':unittest.main()
