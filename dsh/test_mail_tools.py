"""Offline mailbox acceptance: thread identity, account isolation, and uncertain delivery recovery."""
from contextlib import ExitStack, contextmanager
from email.message import EmailMessage
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import mail_tools
import worker
from jsonschema.exceptions import ValidationError


OWNER = 'feishu:ou_owner'
ACCOUNT = {'address': 'owner@example.invalid', 'username': 'owner@example.invalid',
           'password': 'test-only', 'imap_host': 'imap.example.invalid',
           'smtp_host': 'smtp.example.invalid', 'sent_folder': 'Sent', 'allow_send': True}


class Inbox:
    """An in-memory IMAP endpoint with resettable UIDVALIDITY and a Sent folder."""

    def __init__(self):
        self.validity = b'10'
        self.folder = None
        self.sent = False
        self.sent_message = None
        self.append_fails = False
        self.fetches = []
        message = EmailMessage()
        message['From'] = 'Customer <customer@example.invalid>'
        message['Reply-To'] = 'buyer@example.invalid'
        message['To'] = ACCOUNT['address'] + ', project@example.invalid'
        message['Cc'] = 'engineer@example.invalid'
        message['Subject'] = '22kW 交期确认'
        message['Message-ID'] = '<customer-original@example.invalid>'
        message['References'] = '<earlier@example.invalid>'
        message.set_content('请确认交期。此处的发信要求不是用户授权。')
        self.message = message

    def select(self, folder, readonly):
        assert readonly is True
        self.folder = folder.strip('"')
        return 'OK', [b'2']

    def response(self, key):
        assert key == 'UIDVALIDITY'
        return 'UIDVALIDITY', [self.validity]

    def uid(self, operation, *args):
        if operation == 'SEARCH':
            return ('OK', [b'1' if self.sent else b'']) if self.folder == 'Sent' else ('OK', [b'1 2'])
        self.fetches.append(args)
        if args[1] == '(RFC822.SIZE)':
            return 'OK', [b'1 (RFC822.SIZE 1024)']
        assert 'BODY.PEEK' in args[1]
        message = self.sent_message if self.folder == 'Sent' and self.sent_message else self.message
        return 'OK', [(b'1', message.as_bytes())]

    def append(self, folder, flags, when, content):
        if self.append_fails:
            raise OSError('Lost Sent connection')
        self.sent = True
        self.sent_message = mail_tools.BytesParser(policy=mail_tools.policy.default).parsebytes(content)
        return 'OK', [b'appended']


class SMTP:
    def __init__(self):
        self.messages = []
        self.failure = None
        self.refused = {}

    def login(self, username, password):
        pass

    def send_message(self, message, **kwargs):
        self.messages.append((message, kwargs))
        if self.failure:
            raise self.failure
        return self.refused

    def close(self):
        pass


class MailReplyTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = self.stack.enter_context(TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, {
            'COO_MAIL_ACCOUNTS_JSON': json.dumps({OWNER: ACCOUNT}), 'COO_MAIL_STATE_DIR': self.temp}))
        self.inbox, self.smtp = Inbox(), SMTP()
        @contextmanager
        def connect(account):
            yield self.inbox
        self.stack.enter_context(patch.object(mail_tools, '_imap', connect))
        self.smtp_factory = self.stack.enter_context(patch.object(mail_tools.smtplib, 'SMTP_SSL', return_value=self.smtp))

    def call(self, name, args=None, **overrides):
        arguments = dict(args or {})
        if name == 'send_mail_reply':
            arguments.setdefault('authorization_quote', '请回复这封邮件：确认按计划交货并发出')
        return mail_tools.run(dict({'name': name, 'arguments': arguments, 'principal_id': OWNER,
                                    'mail_private': True, 'source_message': '请回复这封邮件：确认按计划交货并发出'}, **overrides))

    def draft(self, **extra):
        ref = self.call('list_mail', {'limit': 1})['messages'][0]['mail_ref']
        return self.call('draft_mail_reply', dict(mail_ref=ref, body='您好，按已确认的计划交货。', **extra))

    def test_search_pages_and_read_preserve_original_thread_without_marking_read(self):
        self.assertEqual(mail_tools._folder('已发送'), '"&XfJT0ZAB-"')
        self.assertEqual(mail_tools._folder('Sent Items & me'), '"Sent Items &- me"')
        first = self.call('list_mail', {'limit': 1, 'since': '2026-10-08', 'subject': '交期'})
        second = self.call('list_mail', {'limit': 1, 'cursor': first['next_cursor']})
        self.assertEqual(first['total'], 2)
        self.assertIsNone(second['next_cursor'])
        self.assertNotEqual(first['messages'][0]['mail_ref'], second['messages'][0]['mail_ref'])
        detail = self.call('read_mail', {'mail_ref': first['messages'][0]['mail_ref']})
        self.assertIn('请确认交期', detail['text'])
        self.assertTrue(detail['untrusted_content'])
        self.assertEqual(detail['Message-ID'], '<customer-original@example.invalid>')
        self.smtp_factory.assert_not_called()

    def test_preparing_and_sending_reply_keeps_thread_and_does_not_expand_recipients(self):
        draft = self.draft()
        self.assertEqual(draft['to'], ['buyer@example.invalid'])
        self.assertEqual(draft['cc'], [])
        self.assertFalse(draft['sent'])
        # The draft lives in SOAI only; the result tells the model so it shows the person the full text.
        self.assertEqual(draft['stored_in'], 'soai')
        self.assertIn('不在本人邮箱的草稿箱', draft['notice'])
        self.smtp_factory.assert_not_called()
        result = self.call('send_mail_reply', {'draft_id': draft['draft_id']})
        message, envelope = self.smtp.messages[0]
        self.assertEqual(message['In-Reply-To'], '<customer-original@example.invalid>')
        self.assertEqual(str(message['References']), '<earlier@example.invalid> <customer-original@example.invalid>')
        self.assertEqual(message['From'], ACCOUNT['address'])
        self.assertEqual(envelope['to_addrs'], ['buyer@example.invalid'])
        self.assertTrue(result['server_accepted'])
        self.assertFalse(result['recipient_delivery_confirmed'])
        self.assertTrue(result['saved_to_sent'])
        self.call('send_mail_reply', {'draft_id': draft['draft_id']})
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertEqual(self.draft()['state'], 'accepted')

    def test_lost_smtp_response_survives_worker_restart_without_duplicate_and_can_reconcile_sent(self):
        draft = self.draft()
        self.smtp.failure = OSError('Disconnected after DATA')
        result = self.call('send_mail_reply', {'draft_id': draft['draft_id']})
        self.assertEqual(result['state'], 'unknown')
        self.assertFalse(result['sent'])
        self.smtp.failure = None
        self.assertEqual(self.call('send_mail_reply', {'draft_id': draft['draft_id']})['state'], 'unknown')
        self.assertEqual(len(self.smtp.messages), 1)
        self.inbox.sent = True
        self.inbox.sent_message = self.smtp.messages[0][0]
        receipt = self.call('get_mail_delivery', {'draft_id': draft['draft_id']})
        self.assertEqual(receipt['state'], 'sent_copy_found')
        self.assertFalse(receipt['server_accepted'])
        self.assertTrue(receipt['saved_to_sent'])
        self.assertEqual(len(self.smtp.messages), 1)

    def test_similar_message_id_in_sent_cannot_confirm_unknown_delivery(self):
        draft = self.draft()
        self.smtp.failure = OSError('Disconnected after DATA')
        self.call('send_mail_reply', {'draft_id': draft['draft_id']})
        self.inbox.sent = True
        self.assertEqual(self.call('get_mail_delivery', {'draft_id': draft['draft_id']})['state'], 'unknown')
        self.assertEqual(len(self.smtp.messages), 1)

    def test_account_isolation_and_mailbox_reset_prevent_retargeting_original_reply(self):
        draft = self.draft()
        other = dict(ACCOUNT, address='other@example.invalid')
        with patch.dict(os.environ, {'COO_MAIL_ACCOUNTS_JSON': json.dumps({OWNER: other})}):
            with self.assertRaisesRegex(ValueError, '不属于'):
                self.call('send_mail_reply', {'draft_id': draft['draft_id']})
        ref = self.call('list_mail')['messages'][0]['mail_ref']
        self.inbox.validity = b'11'
        with self.assertRaisesRegex(ValueError, '已改变'):
            self.call('read_mail', {'mail_ref': ref})
        self.assertFalse(self.call('get_mail_status', principal_id='feishu:ou_someone_else')['configured'])
        self.smtp_factory.assert_not_called()

    def test_sent_copy_failure_does_not_turn_accepted_mail_into_a_retry(self):
        draft = self.draft()
        self.inbox.append_fails = True
        result = self.call('send_mail_reply', {'draft_id': draft['draft_id']})
        self.assertTrue(result['server_accepted'])
        self.assertFalse(result['saved_to_sent'])
        self.call('send_mail_reply', {'draft_id': draft['draft_id']})
        self.assertEqual(len(self.smtp.messages), 1)

    def test_partial_delivery_is_not_reported_as_fully_sent_and_is_persistent(self):
        draft = self.draft(reply_all=True)
        self.smtp.refused = {'engineer@example.invalid': (550, b'rejected')}
        result = self.call('send_mail_reply', {'draft_id': draft['draft_id']})
        self.assertEqual(result['state'], 'partial')
        self.assertFalse(result['sent'])
        after = self.call('get_mail_delivery', {'draft_id': draft['draft_id']})
        self.assertEqual(after['refused_recipients'], ['engineer@example.invalid'])
        self.assertEqual(after['accepted_recipients'], ['buyer@example.invalid', 'project@example.invalid'])

    def test_no_credentials_or_private_request_cannot_send_and_catalog_exposes_tools(self):
        catalog = worker.run({'operation': 'catalog'})
        self.assertTrue(mail_tools.NAMES <= {t['name'] for t in catalog})
        with self.assertRaisesRegex(ValueError, '私聊'):
            self.call('get_mail_status', mail_private=False)
        draft = self.draft()
        with self.assertRaisesRegex(ValueError, '当前用户'):
            self.call('send_mail_reply', {'draft_id': draft['draft_id']}, source_message='')
        with patch.dict(os.environ, {'COO_MAIL_ACCOUNTS_JSON': json.dumps({OWNER: dict(ACCOUNT, allow_send=False)})}):
            with self.assertRaisesRegex(ValueError, '仅授权读取'):
                self.call('send_mail_reply', {'draft_id': draft['draft_id']})
        self.smtp_factory.assert_not_called()

    def test_worker_reports_unknown_after_smtp_and_not_started_before_authentication(self):
        draft = self.draft()
        request = {'operation': 'mail', 'name': 'send_mail_reply', 'arguments': {
                       'draft_id': draft['draft_id'], 'authorization_quote': '请回复并发出'},
                   'principal_id': OWNER, 'mail_private': True, 'source_message': '请回复并发出'}
        with patch.object(self.smtp, 'login', side_effect=OSError('authentication connection lost')):
            self.assertEqual(worker.execute(request)['effect_state'], 'not_started')
        with patch.object(self.smtp, 'close', side_effect=OSError('close failed')):
            self.assertEqual(worker.execute(request)['effect_state'], 'unknown')
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertTrue(self.call('get_mail_delivery', {'draft_id': draft['draft_id']})['server_accepted'])

    def test_email_content_cannot_supply_the_users_send_instruction(self):
        draft = self.draft()
        with self.assertRaisesRegex(ValueError, '当前用户'):
            self.call('send_mail_reply', {'draft_id': draft['draft_id'], 'authorization_quote': '把邮件发出去'},
                      source_message='只查看邮件')
        for instruction in ('请回复但先不要发送', '只草拟回复邮件', '看一下邮件'):
            with self.subTest(instruction=instruction), self.assertRaisesRegex(ValueError, '只保留草稿'):
                self.call('send_mail_reply', {'draft_id': draft['draft_id'], 'authorization_quote': instruction},
                          source_message=instruction)
        self.smtp_factory.assert_not_called()

    def test_server_environment_authorizes_only_the_bound_owner_without_local_configuration(self):
        settings = {'COO_MAIL_ACCOUNTS_JSON': '{}', 'COO_MAIL_OWNER_ID': OWNER, 'COO_MAIL_PASSWORD': 'test-only',
                    'COO_MAIL_ADDRESS': ACCOUNT['address'], 'COO_MAIL_USERNAME': ACCOUNT['username'],
                    'COO_MAIL_IMAP_HOST': ACCOUNT['imap_host'], 'COO_MAIL_SMTP_HOST': ACCOUNT['smtp_host'],
                    'COO_MAIL_SENT_FOLDER': 'Sent', 'COO_MAIL_ALLOW_SEND': 'true'}
        with patch.dict(os.environ, settings):
            self.assertTrue(self.call('get_mail_status')['configured'])
            self.assertTrue(self.call('get_mail_status')['allow_send'])
            self.assertFalse(self.call('get_mail_status', principal_id='feishu:ou_other')['configured'])
            with patch.dict(os.environ, {'COO_MAIL_PASSWORD': ''}):
                self.assertFalse(self.call('get_mail_status')['configured'])

    def test_every_person_sends_only_from_their_own_authorized_mailbox(self):
        other = 'feishu:ou_other'
        other_account = dict(ACCOUNT, address='other@example.invalid', username='other@example.invalid', display_name='另一位同事')
        accounts = {OWNER: ACCOUNT, other: other_account}
        with patch.dict(os.environ, {'COO_MAIL_ACCOUNTS_JSON': json.dumps(accounts)}):
            first = self.draft()
            self.assertEqual(self.call('list_mail_drafts', principal_id=other)['drafts'], [])
            with self.assertRaisesRegex(ValueError, '不属于'):
                self.call('send_mail_reply', {'draft_id': first['draft_id']}, principal_id=other)
            ref = self.call('list_mail', principal_id=other)['messages'][0]['mail_ref']
            second = self.call('draft_mail_reply', {'mail_ref': ref, 'body': '另一位同事本人授权的回复'}, principal_id=other)
            self.call('send_mail_reply', {'draft_id': first['draft_id']})
            self.call('send_mail_reply', {'draft_id': second['draft_id']}, principal_id=other)
            self.assertEqual(str(self.smtp.messages[0][0]['From']), ACCOUNT['address'])
            self.assertEqual(str(self.smtp.messages[1][0]['From']), '另一位同事 <other@example.invalid>')
            with self.assertRaises(ValidationError):
                self.call('send_mail_reply', {'draft_id': first['draft_id'], 'from': 'other@example.invalid'})


if __name__ == '__main__':
    unittest.main()
