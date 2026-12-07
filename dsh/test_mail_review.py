"""Mailbox review preserves owner scope, draft-only actions and receipts across restart."""
from contextlib import ExitStack, contextmanager
from copy import deepcopy
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import mail_review
import mail_tools
from model_status import ModelQuotaUnavailable
from test_mail_tools import Inbox, SMTP, ACCOUNT, OWNER


class ReviewInbox(Inbox):
    def __init__(self):
        super().__init__()
        self.ids = b'1 2'

    def uid(self, operation, *args):
        if operation == 'SEARCH':
            return 'OK', [self.ids]
        value = super().uid(operation, *args)
        if args[1] != '(RFC822.SIZE)':
            message = deepcopy(self.message)
            message.replace_header('Message-ID', '<mail-'+args[0]+'@example.invalid>')
            return 'OK', [(b'1', message.as_bytes())]
        return value


class MailReviewTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = self.stack.enter_context(TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, {'SOAI_DSH_STATE': self.temp, 'COO_MAIL_STATE_DIR': self.temp,
            'COO_MAIL_ACCOUNTS_JSON': json.dumps({OWNER: dict(ACCOUNT, review_daily=True)})}))
        self.inbox, self.smtp = ReviewInbox(), SMTP()
        @contextmanager
        def connect(account):
            yield self.inbox
        self.stack.enter_context(patch.object(mail_tools, '_imap', connect))
        self.smtp_factory = self.stack.enter_context(patch.object(mail_tools.smtplib, 'SMTP_SSL', return_value=self.smtp))
        self.people = [{'id': OWNER, 'active': True, 'feishuOpenId': 'ou_owner'}]
        self.notices, self.models = [], []

    def complete(self, prompt, **_options):
        self.models.append(prompt)
        messages = json.loads(prompt.split('\n', 1)[1])
        return json.dumps([{'mail_ref': item['mail_ref'], 'important': index == 0,
            'category': 'customer', 'summary': '客户要求确认交期', 'next_step': '核对交付计划后答复客户',
            **({'reply_body': '您好，我们正在核实交期，确认后回复。'} if index == 0 else {})}
            for index, item in enumerate(messages)], ensure_ascii=False)

    def notify(self, key, target, text):
        self.notices.append((key, target, text))
        return 'om_notice'

    def run_review(self, **callbacks):
        return mail_review.run(self.people, callbacks.get('complete', self.complete), callbacks.get('notify', self.notify))

    def expire_backoff(self):
        with mail_tools.Mailbox(OWNER, self.temp).database() as db:
            db.execute('UPDATE mail_review_backoff SET until_at=0')
            db.commit()

    def test_review_only_new_mail_and_prepare_owned_draft_without_sending(self):
        first = self.run_review()
        self.assertEqual(first['processed'], 2)
        self.assertTrue(first['more'])
        self.assertEqual(len(self.notices), 1)
        self.assertIn('本轮审阅日期', self.models[0])
        self.assertEqual(self.notices[0][1], 'ou_owner')
        self.assertIn('拟办', self.notices[0][2])
        self.assertIn('未发送', self.notices[0][2])
        drafts = mail_tools.run({'name': 'list_mail_drafts', 'arguments': {}, 'principal_id': OWNER, 'mail_private': True})
        self.assertEqual(len(drafts['drafts']), 1)
        self.assertEqual(drafts['drafts'][0]['to'], ['buyer@example.invalid'])
        self.assertFalse(self.run_review()['more'])
        self.assertEqual(len(self.models), 1)
        self.assertEqual(len(self.notices), 1)
        self.inbox.ids = b'1 2 3'
        self.assertEqual(self.run_review()['processed'], 1)
        self.assertEqual(len(self.notices), 2)
        self.smtp_factory.assert_not_called()

    def test_lost_private_receipt_recovers_same_prepared_draft_and_delivery_keys(self):
        delivered = {}
        def lose_receipt(key, target, text):
            delivered[key] = (target, text)
            if not key.startswith('mail-review-error:'):
                raise OSError('notification response lost')
        self.assertEqual(self.run_review(notify=lose_receipt)['failed_owners'], [OWNER])
        self.expire_backoff()
        before = len(self.models)
        def retry(key, target, text):
            if key in delivered:
                self.assertEqual(delivered[key], (target, text))
            delivered[key] = (target, text)
        self.assertEqual(self.run_review(notify=retry)['processed'], 2)
        self.assertEqual(len(self.models), before)
        self.assertEqual(len([key for key in delivered if not key.startswith('mail-review-error:')]), 1)
        self.assertEqual(self.run_review()['processed'], 0)
        self.smtp_factory.assert_not_called()

    def test_unimportant_mail_is_silent_and_mailbox_reset_does_not_repeat_prior_notices(self):
        def quiet(prompt, **kwargs):
            items = json.loads(self.complete(prompt))
            for item in items:
                item['important'] = False
            return json.dumps(items)
        self.assertEqual(self.run_review(complete=quiet)['processed'], 2)
        self.assertEqual(self.notices, [])
        self.inbox.validity = b'11'
        self.assertEqual(self.run_review()['processed'], 0)
        self.assertEqual(self.notices, [])

    def test_incomplete_model_result_does_not_mark_mail_reviewed_or_disclose_body_in_error(self):
        result = self.run_review(complete=lambda *args, **kw: '[]')
        self.assertEqual(result['failed_owners'], [OWNER])
        self.assertEqual(len(self.notices), 1)
        self.assertIn('未能完成', self.notices[0][2])
        self.assertNotIn('customer@example.invalid', self.notices[0][2])
        self.assertEqual(self.run_review()['processed'], 0)
        self.assertEqual(len(self.notices), 1)
        self.expire_backoff()
        self.assertEqual(self.run_review()['processed'], 2)
        self.smtp_factory.assert_not_called()

    def test_model_quota_keeps_original_refs_unreviewed_without_owner_failure_notice(self):
        with self.assertRaises(ModelQuotaUnavailable):
            self.run_review(complete=Mock(side_effect=ModelQuotaUnavailable()))
        self.assertEqual(self.notices, [])
        with mail_tools.Mailbox(OWNER, self.temp).database() as db:
            before = [dict(row) for row in db.execute('SELECT * FROM mail_ref ORDER BY uid')]
            self.assertEqual(len(before), 2)
            for table in ('mail_review_seen', 'mail_review_batch', 'mail_review_backoff', 'mail_review_notice'):
                self.assertEqual(db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0], 0)
        self.assertEqual(self.run_review()['processed'], 2)
        with mail_tools.Mailbox(OWNER, self.temp).database() as db:
            self.assertEqual(before, [dict(row) for row in db.execute('SELECT * FROM mail_ref ORDER BY uid')])
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(self.run_review()['processed'], 0)
        self.smtp_factory.assert_not_called()

    def test_unread_body_cannot_be_silently_ignored_or_used_for_a_reply_draft(self):
        with patch.object(mail_tools.Mailbox, 'read', side_effect=ValueError('too large')):
            result = self.run_review()
        self.assertEqual(result['processed'], 2)
        self.assertIn('正文尚未读全', self.notices[0][2])
        self.assertNotIn('回复草稿', self.notices[0][2])
        drafts = mail_tools.run({'name': 'list_mail_drafts', 'arguments': {}, 'principal_id': OWNER, 'mail_private': True})
        self.assertEqual(drafts['drafts'], [])
        self.smtp_factory.assert_not_called()

    def test_each_owner_requires_their_own_opt_in_and_a_failed_account_does_not_block_another(self):
        other = 'feishu:ou_other'
        self.people.append({'id': other, 'active': True, 'feishuOpenId': 'ou_other'})
        accounts = {OWNER: dict(ACCOUNT, review_daily=True), other: dict(ACCOUNT, address='other@example.invalid', review_daily=True)}
        original = mail_tools._imap
        @contextmanager
        def connect(account):
            if account['address'] == ACCOUNT['address']:
                raise OSError('private password or email data must not escape')
            with original(account) as client:
                yield client
        with patch.dict(os.environ, {'COO_MAIL_ACCOUNTS_JSON': json.dumps(accounts)}), patch.object(mail_tools, '_imap', connect):
            result = self.run_review()
        self.assertEqual(result['processed'], 2)
        self.assertEqual(result['failed_owners'], [OWNER])
        self.assertEqual([n[1] for n in self.notices], ['ou_owner', 'ou_other'])
        self.assertNotIn('password', self.notices[0][2])
        self.smtp_factory.assert_not_called()
        self.notices.clear()
        with patch.dict(os.environ, {'COO_MAIL_ACCOUNTS_JSON': json.dumps({OWNER: ACCOUNT})}):
            self.assertEqual(self.run_review()['processed'], 0)
        self.assertEqual(self.notices, [])

    def test_invalid_global_authorization_never_notifies_or_attempts_unconfigured_members(self):
        self.people.append({'id': 'unconfigured', 'active': True, 'feishuOpenId': 'ou_unconfigured'})
        for invalid in ('not-json', '[]'):
            with self.subTest(invalid=invalid), patch.dict(os.environ, {'COO_MAIL_ACCOUNTS_JSON': invalid}):
                with self.assertRaisesRegex(RuntimeError, '服务器授权配置无效'):
                    self.run_review()
        self.assertEqual(self.notices, [])
        self.assertEqual(self.models, [])
        self.smtp_factory.assert_not_called()

    def test_portal_notices_skip_and_cc_to_other_person_or_unreplyable_mail_never_drafts_or_crashes(self):
        from email.message import EmailMessage

        portal = EmailMessage()
        portal['From'] = 'SPLP 供應商入口站 <SupplierPortal@lema.example.com.tw>'
        portal['To'] = ACCOUNT['address']
        portal['Subject'] = '乐马電子 - 供應商管理系統 - CN00000169 公告'
        portal['Message-ID'] = '<portal-169@lema.example.com.tw>'
        portal.set_content('Supplier Portal 周末关闭连线公告。')

        cc_other = EmailMessage()
        cc_other['From'] = '李经理 <li@customer.invalid>'
        cc_other['To'] = 'colleague@example.com'
        cc_other['Cc'] = ACCOUNT['address']
        cc_other['Subject'] = '编号对照确认'
        cc_other['Message-ID'] = '<cc-other@customer.invalid>'
        cc_other.set_content('孙工您好，请确认第三个编号是否一致。')

        bad_msgid = EmailMessage()
        bad_msgid['From'] = 'Vendor <vendor@supplier.invalid>'
        bad_msgid['To'] = ACCOUNT['address']
        bad_msgid['Subject'] = '交期更新'
        bad_msgid['Message-ID'] = 'malformed message id without brackets'
        bad_msgid.set_content('您好，交期更新如下。')

        by_uid = {'1': portal, '2': cc_other, '3': bad_msgid}
        self.inbox.ids = b'1 2 3'
        def custom_uid(operation, *args):
            if operation == 'SEARCH':
                return 'OK', [self.inbox.ids]
            if args[1] == '(RFC822.SIZE)':
                return 'OK', [b'1 (RFC822.SIZE 512)']
            return 'OK', [(b'1', by_uid[args[0]].as_bytes())]
        self.inbox.uid = custom_uid

        # Seed an ancient October start date to verify rolling lookback clamp
        with mail_tools.Mailbox(OWNER, self.temp).database() as db:
            mail_review._setup(db)
            db.execute('INSERT INTO mail_review_start VALUES (?,?,?)', (OWNER, ACCOUNT['address'], '2026-10-22'))
            db.commit()

        def model_trying_to_over_draft(prompt, **_kw):
            self.models.append(prompt)
            items = json.loads(prompt.split('\n', 1)[1])
            # Portal notice (uid 1) must already have been filtered out before model call!
            self.assertEqual(len(items), 2)
            return '```json\n' + json.dumps([
                {'mail_ref': it['mail_ref'], 'important': True, 'category': 'customer',
                 'summary': '摘要', 'next_step': '知会跟进', 'reply_body': '错误越位草稿'}
                for it in items
            ], ensure_ascii=False) + '\n```'

        res = self.run_review(complete=model_trying_to_over_draft)
        self.assertEqual(res['processed'], 2)
        self.assertEqual(res['failed_owners'], [])
        self.assertEqual(len(self.notices), 1)
        # Neither CC-to-colleague nor malformed-Message-ID email creates a draft or crashes the batch!
        self.assertNotIn('回复草稿', self.notices[0][2])
        self.assertNotIn('未能完成邮箱读取或拟办', self.notices[0][2])
        drafts = mail_tools.run({'name': 'list_mail_drafts', 'arguments': {}, 'principal_id': OWNER, 'mail_private': True})
        self.assertEqual(drafts['drafts'], [])

        with mail_tools.Mailbox(OWNER, self.temp).database() as db:
            updated_since = db.execute('SELECT since FROM mail_review_start WHERE owner=?', (OWNER,)).fetchone()['since']
            self.assertGreater(updated_since, '2026-11-01')


if __name__ == '__main__':
    unittest.main()
