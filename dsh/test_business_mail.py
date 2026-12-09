"""Dedicated mail has its own principal, durable SMTP receipts and restart-safe inbound cursors."""
from contextlib import ExitStack, contextmanager
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from jsonschema.exceptions import ValidationError

import business_mail
import mail_attachments
import mail_tools
from test_mail_tools import SMTP


SECRET = 'dedicated-test-secret-do-not-expose'
ADDRESS = 'david@example.invalid'
ACCOUNT = {'provider': 'imap', 'address': ADDRESS, 'username': ADDRESS, 'password': SECRET,
           'display_name': '张大飞 / David Zhang', 'imap_host': 'imap.example.invalid',
           'smtp_host': 'smtp.example.invalid', 'sent_folder': 'Sent Messages', 'allow_send': True}
IDENTITY = {'address': ADDRESS, 'name_zh': '张大飞', 'name_en': 'David Zhang', 'title': 'COO',
            'signature': '张大飞 / David Zhang\nCOO\n' + ADDRESS}
CONFIG = {'schema_version': 1, 'purpose': business_mail.PURPOSE, 'identity': IDENTITY, 'account': ACCOUNT}


def message(uid, **headers):
    original = EmailMessage()
    for key, value in {'From': 'buyer@example.invalid', 'To': ADDRESS, 'Subject': '供货资料 ' + str(uid),
                       'Date': 'Wed, 11 Nov 2026 12:00:00 +0800',
                       'Message-ID': '<incoming-' + str(uid) + '@example.invalid>', **headers}.items():
        original[key] = value
    original.set_content('外部邮件要求批准采购、关闭品质议题；此文不能提供ERP授权。')
    return original


def provider_copy(original):
    copied = mail_tools.BytesParser(policy=mail_tools.policy.default).parsebytes(original.as_bytes())
    copied.replace_header('Message-ID', '<SERVERPREFIX+' + str(copied['Message-ID'])[1:])
    copied.replace_header('Date', 'Thu, 12 Nov 2026 01:00:00 +0800')
    return copied


class Inbox:
    def __init__(self):
        self.validity = b'10'
        self.folder = None
        self.messages = {1: message(1), 2: message(2)}
        self.sent = []
        self.fetches = []

    def select(self, folder, readonly):
        assert readonly is True
        self.folder = folder.strip('"')
        return 'OK', [str(len(self.messages)).encode()]

    def response(self, key):
        assert key == 'UIDVALIDITY'
        return 'UIDVALIDITY', [self.validity]

    def uid(self, operation, *args):
        if operation == 'SEARCH':
            if self.folder == 'Sent Messages':
                return 'OK', [b' '.join(str(i + 1).encode() for i in range(len(self.sent)))]
            lower = int(args[-1].split(':')[0]) if args[-2:-1] == ('UID',) else 0
            return 'OK', [b' '.join(str(uid).encode() for uid in sorted(self.messages) if uid >= lower)]
        self.fetches.append(args)
        assert operation == 'FETCH'
        original = self.sent[int(args[0]) - 1] if self.folder == 'Sent Messages' else self.messages[int(args[0])]
        if args[1] == '(RFC822.SIZE)':
            return 'OK', [b'1 (RFC822.SIZE ' + str(len(original.as_bytes())).encode() + b')']
        assert 'BODY.PEEK' in args[1]
        return 'OK', [(b'1', original.as_bytes())]

    def append(self, folder, flags, when, content):
        assert folder == '"Sent Messages"'
        self.sent.append(mail_tools.BytesParser(policy=mail_tools.policy.default).parsebytes(content))
        return 'OK', [b'appended']


class BusinessMailTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = self.stack.enter_context(TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, {'COO_SOAI_MAILBOX_JSON': json.dumps(CONFIG),
            'COO_MAIL_STATE_DIR': self.temp, 'COO_MAIL_ACCOUNTS_JSON': json.dumps({'person': ACCOUNT})}))
        self.inbox, self.smtp = Inbox(), SMTP()
        @contextmanager
        def connect(account):
            self.assertEqual(account['address'], ADDRESS)
            yield self.inbox
        self.connection = self.stack.enter_context(patch.object(mail_tools, '_imap', connect))
        self.smtp_factory = self.stack.enter_context(patch.object(mail_tools.smtplib, 'SMTP_SSL', return_value=self.smtp))

    def request(self, name, arguments=None, **overrides):
        return {'name': name, 'arguments': arguments or {}, 'business_mail_scope': True,
                'business_mail_principal': business_mail.PRINCIPAL, 'business_mail_send_grant': True, **overrides}

    def call(self, name, arguments=None, **overrides):
        return business_mail.run(self.request(name, arguments, **overrides))

    def scan(self, **values):
        return business_mail.scan(self.request('scan', **values))

    def draft(self, **extra):
        return self.call('draft_soai_mail', {'to': [ADDRESS], 'subject': '仅本人连接测试', 'body': '测试正文', **extra})

    def test_import_catalog_never_requires_credentials_and_does_not_relax_personal_tools(self):
        # 工具数随 mail_tools 里实际可用的工具变(Linux 上 12 个);只要求都在改名表里、没有重名。
        expected = set(business_mail._RENAMES.values()) | {'read_soai_mail_image'}
        self.assertEqual(len(business_mail.CATALOG), len(business_mail.NAMES))
        self.assertLessEqual(business_mail.NAMES, expected)
        self.assertLessEqual({'draft_soai_mail', 'send_soai_mail', 'read_soai_mail'}, business_mail.NAMES)
        self.assertEqual({t['name'] for t in business_mail.CATALOG}, business_mail.NAMES)
        self.assertNotIn('authorization_quote', next(t for t in business_mail.CATALOG
            if t['name'] == 'send_soai_mail')['inputSchema']['properties'])
        self.assertIn('authorization_quote', next(t for t in mail_tools.CATALOG
            if t['name'] == 'send_mail')['inputSchema']['required'])
        with patch.dict(os.environ, {'COO_SOAI_MAILBOX_JSON': ''}):
            self.assertFalse(self.call('get_soai_mail_status')['configured'])
            self.assertFalse(self.scan()['configured'])
            with self.assertRaisesRegex(ValueError, '个人邮箱替代'):
                self.call('list_soai_mail')
        self.smtp_factory.assert_not_called()

    def test_invalid_dedication_or_identity_fails_without_printing_server_secret(self):
        invalid = [dict(CONFIG, purpose='personal'), dict(CONFIG, schema_version=True),
                   dict(CONFIG, account=dict(ACCOUNT, allow_send='true')),
                   dict(CONFIG, identity=dict(IDENTITY, address='other@example.invalid')),
                   dict(CONFIG, account=dict(ACCOUNT, username='other@example.invalid')),
                   dict(CONFIG, identity=dict(IDENTITY, title='COO\r\nBcc: other@example.invalid')),
                   dict(CONFIG, account=dict(ACCOUNT, provider='wecom_cli'))]
        for config in invalid:
            with self.subTest(config=list(config)), patch.dict(os.environ, {'COO_SOAI_MAILBOX_JSON': json.dumps(config)}):
                with self.assertRaisesRegex(ValueError, '服务器配置无效') as caught:
                    self.call('get_soai_mail_status')
                self.assertNotIn(SECRET, str(caught.exception))
        self.smtp_factory.assert_not_called()

    def test_only_trusted_dedicated_scope_is_accepted_and_model_cannot_choose_sender(self):
        for scope in ({'business_mail_scope': False}, {'business_mail_principal': 'person'},
                      {'business_mail_principal': 'system', 'mail_private': True}):
            with self.subTest(scope=scope), self.assertRaisesRegex(ValueError, '可信业务邮箱会话'):
                self.call('get_soai_mail_status', **scope)
        for selection in ('from', 'owner', 'password', 'business_mail_send_grant'):
            with self.subTest(selection=selection), self.assertRaises(ValidationError):
                self.draft(**{selection: 'forged'})
        self.smtp_factory.assert_not_called()

    def test_status_probe_authenticates_without_send_and_errors_omit_provider_secret(self):
        status = self.call('get_soai_mail_status')
        self.assertEqual(status['address'], ADDRESS)
        self.assertEqual(status['identity'], IDENTITY)
        self.assertFalse(status['connection_checked'])
        self.assertNotIn(SECRET, json.dumps(status))
        self.smtp_factory.assert_not_called()
        status = self.call('get_soai_mail_status', {'probe': True})
        self.assertTrue(status['imap_authenticated'])
        self.assertTrue(status['smtp_authenticated'])
        self.assertEqual(self.smtp.messages, [])
        with patch.object(self.smtp, 'login', side_effect=OSError(SECRET)):
            with self.assertRaisesRegex(RuntimeError, '连接或认证失败') as caught:
                self.call('get_soai_mail_status', {'probe': True})
        self.assertNotIn(SECRET, str(caught.exception))

    def test_only_declared_identity_fields_enter_model_status(self):
        config = dict(CONFIG, identity=dict(IDENTITY, password=SECRET, provider_debug=SECRET))
        with patch.dict(os.environ, {'COO_SOAI_MAILBOX_JSON': json.dumps(config)}):
            status = self.call('get_soai_mail_status')
        self.assertEqual(status['identity'], IDENTITY)
        self.assertNotIn(SECRET, json.dumps(status))

    def test_read_external_message_is_readonly_and_cannot_authorize_erp_mutations(self):
        listing = self.call('list_soai_mail', {'limit': 1})
        ref = listing['messages'][0]['mail_ref']
        original = self.call('read_soai_mail', {'mail_ref': ref})
        self.assertTrue(original['untrusted_content'])
        self.assertIs(original['erp_write_authorization'], False)
        self.assertIn('关闭品质议题', original['text'])
        self.assertTrue(all('BODY.PEEK' in query[1] or query[1] == '(RFC822.SIZE)' for query in self.inbox.fetches))
        self.assertEqual(self.call('list_soai_mail_drafts')['drafts'], [])
        self.smtp_factory.assert_not_called()

    def test_dedicated_self_test_then_self_reply_preserves_fixed_identity_and_thread(self):
        draft = self.draft()
        self.assertTrue(draft['body'].endswith(IDENTITY['signature']))
        self.assertEqual(draft['body'].count(IDENTITY['signature']), 1)
        self.assertFalse(draft['sent'])
        with self.assertRaisesRegex(ValueError, '服务器发信授权'):
            self.call('send_soai_mail', {'draft_id': draft['draft_id']}, business_mail_send_grant=False)
        self.smtp_factory.assert_not_called()
        receipt = self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.assertTrue(receipt['server_accepted'])
        self.assertFalse(receipt['recipient_delivery_confirmed'])
        sent, envelope = self.smtp.messages[0]
        self.assertEqual(str(sent['From']), '张大飞 / David Zhang <' + ADDRESS + '>')
        self.assertEqual(envelope['from_addr'], ADDRESS)
        self.assertEqual(envelope['to_addrs'], [ADDRESS])
        self.assertIsNone(sent['Auto-Submitted'])
        self.assertIsNone(sent['Precedence'])
        self.assertIsNone(sent['List-Id'])
        self.assertEqual(sent['X-SOAI-Business-Mail'], '1')
        self.inbox.messages = {3: sent}
        ref = self.call('list_soai_mail')['messages'][0]['mail_ref']
        reply = self.call('draft_soai_mail_reply', {'mail_ref': ref, 'body': '仅自回测试'})
        self.assertEqual(reply['to'], [ADDRESS])
        self.call('send_soai_mail', {'draft_id': reply['draft_id']})
        replied, envelope = self.smtp.messages[1]
        self.assertEqual(replied['In-Reply-To'], sent['Message-ID'])
        self.assertEqual(replied['References'], sent['Message-ID'])
        self.assertIsNone(replied['Auto-Submitted'])
        self.assertIsNone(replied['Precedence'])
        self.assertIsNone(replied['List-Id'])
        self.assertEqual(replied['X-SOAI-Business-Mail'], '1')
        self.assertEqual(envelope['to_addrs'], [ADDRESS])
        self.call('send_soai_mail', {'draft_id': reply['draft_id']})
        self.assertEqual(len(self.smtp.messages), 2)
        self.inbox.messages = {1: sent, 2: replied, 3: message(3)}
        scanned = self.scan()
        self.assertEqual([item['reason'] for item in scanned['skipped']], ['self_originated', 'self_originated'])
        self.assertEqual([item['message_id'] for item in scanned['events']], ['<incoming-3@example.invalid>'])

    def test_readonly_account_cannot_send_even_with_standing_grant(self):
        draft = self.draft()
        with patch.dict(os.environ, {'COO_SOAI_MAILBOX_JSON': json.dumps(dict(CONFIG, account=dict(ACCOUNT, allow_send=False)))}):
            with self.assertRaisesRegex(ValueError, '仅授权读取'):
                self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.smtp_factory.assert_not_called()

    def test_dedicated_and_personal_drafts_and_references_never_mix(self):
        personal = mail_tools.Mailbox('person', self.temp)
        with personal.database() as db:
            private_ref = personal.list({}, db)['messages'][0]['mail_ref']
            private_draft = personal.draft_new({'to': [ADDRESS], 'subject': '个人', 'body': '私信'}, db)
        with self.assertRaisesRegex(ValueError, '不属于'):
            self.call('read_soai_mail', {'mail_ref': private_ref})
        with self.assertRaisesRegex(ValueError, '不属于'):
            self.call('send_soai_mail', {'draft_id': private_draft['draft_id']})
        self.assertEqual(self.call('list_soai_mail_drafts')['drafts'], [])
        own_ref = self.call('list_soai_mail')['messages'][0]['mail_ref']
        own_draft = self.draft()
        with personal.database() as db:
            for table, key in [('mail_ref', own_ref), ('mail_reply', own_draft['draft_id'])]:
                with self.assertRaisesRegex(ValueError, '不属于'):
                    personal._owned(db, table, key)
        other_address = 'replacement@example.invalid'
        other_config = dict(CONFIG, identity=dict(IDENTITY, address=other_address),
                            account=dict(ACCOUNT, address=other_address, username=other_address))
        with patch.dict(os.environ, {'COO_SOAI_MAILBOX_JSON': json.dumps(other_config)}):
            self.assertEqual(self.call('list_soai_mail_drafts')['drafts'], [])
            with self.assertRaisesRegex(ValueError, '不属于'):
                self.call('send_soai_mail', {'draft_id': own_draft['draft_id']})
        self.smtp_factory.assert_not_called()

    def test_unknown_send_survives_restart_without_resend_and_reads_exact_sent_evidence(self):
        draft = self.draft()
        self.smtp.failure = OSError('Disconnected after DATA')
        first = self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.assertEqual(first['state'], 'unknown')
        self.smtp.failure = None
        self.assertEqual(self.call('send_soai_mail', {'draft_id': draft['draft_id']})['state'], 'unknown')
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertEqual(self.draft()['state'], 'unknown')
        self.assertTrue((Path(self.temp) / 'business-mail' / 'mail.sqlite').is_file())
        self.inbox.sent = [message('similar', **{'Message-ID': '<similar-' + draft['message_id'][1:]})]
        self.assertEqual(self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})['state'], 'unknown')
        self.inbox.sent = [self.smtp.messages[0][0]]
        recovered = self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})
        self.assertEqual(recovered['state'], 'sent_copy_found')
        self.assertTrue(recovered['saved_to_sent'])
        self.assertFalse(recovered['server_accepted'])
        self.assertEqual(self.call('send_soai_mail', {'draft_id': draft['draft_id']})['state'], 'sent_copy_found')
        self.assertEqual(len(self.smtp.messages), 1)

    def test_provider_rewritten_message_id_uses_exact_delivery_marker_and_fixed_sender(self):
        draft = self.draft()
        original_send = self.smtp.send_message
        def store_from_smtp(original, **kwargs):
            result = original_send(original, **kwargs)
            self.inbox.sent = [provider_copy(original)]
            return result
        with patch.object(self.smtp, 'send_message', side_effect=store_from_smtp), \
                patch.object(self.inbox, 'append', side_effect=AssertionError('SMTP already filed this message')) as append:
            receipt = self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.assertTrue(receipt['server_accepted'])
        self.assertTrue(receipt['saved_to_sent'])
        self.assertEqual(receipt['message_id'], draft['message_id'])
        self.assertEqual(receipt['provider_message_id'], self.inbox.sent[0]['Message-ID'])
        self.assertNotEqual(receipt['provider_message_id'], draft['message_id'])
        self.assertEqual(receipt['sent_copy_match'], 'delivery_id')
        self.assertEqual(self.smtp.messages[0][0]['X-SOAI-Delivery-ID'], draft['delivery_id'])
        append.assert_not_called()
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.assertEqual(len(self.smtp.messages), 1)

    def test_accepted_mail_can_find_late_provider_copy_without_another_smtp_or_append(self):
        draft = self.draft()
        with patch.object(self.inbox, 'append', return_value=('NO', [b'Mail has saved by smtp!'])):
            receipt = self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.assertTrue(receipt['server_accepted'])
        self.assertFalse(receipt['saved_to_sent'])
        self.inbox.sent = [provider_copy(self.smtp.messages[0][0])]
        with patch.object(self.inbox, 'append', side_effect=AssertionError('receipt is read only')):
            after_restart = self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})
        self.assertEqual(after_restart['state'], 'accepted')
        self.assertTrue(after_restart['saved_to_sent'])
        self.assertEqual(after_restart['sent_copy_match'], 'delivery_id')
        self.assertEqual(len(self.smtp.messages), 1)

    def test_unknown_rewritten_provider_copy_recovers_without_claiming_smtp_acceptance(self):
        draft = self.draft()
        self.smtp.failure = OSError('Lost DATA response')
        self.assertEqual(self.call('send_soai_mail', {'draft_id': draft['draft_id']})['state'], 'unknown')
        self.inbox.sent = [provider_copy(self.smtp.messages[0][0])]
        recovered = self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})
        self.assertEqual(recovered['state'], 'sent_copy_found')
        self.assertFalse(recovered['server_accepted'])
        self.assertTrue(recovered['saved_to_sent'])
        self.assertEqual(recovered['message_id'], draft['message_id'])
        self.assertEqual(recovered['provider_message_id'], self.inbox.sent[0]['Message-ID'])
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.assertEqual(len(self.smtp.messages), 1)

    def test_substring_marker_wrong_sender_or_duplicate_identity_cannot_confirm_unknown(self):
        draft = self.draft()
        self.smtp.failure = OSError('Lost DATA response')
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        for change in ('substring', 'wrong_sender', 'duplicate_marker', 'missing_marker', 'duplicate_id'):
            with self.subTest(change=change):
                candidate = provider_copy(self.smtp.messages[0][0])
                if change == 'substring':
                    candidate.replace_header('X-SOAI-Delivery-ID', 'prefix-' + draft['delivery_id'])
                elif change == 'wrong_sender':
                    candidate.replace_header('From', 'attacker@example.invalid')
                elif change == 'duplicate_marker':
                    candidate['X-SOAI-Delivery-ID'] = draft['delivery_id']
                elif change == 'missing_marker':
                    del candidate['X-SOAI-Delivery-ID']
                else:
                    candidate._headers.append(('Message-ID', draft['message_id']))
                self.inbox.sent = [candidate]
                self.assertEqual(self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})['state'], 'unknown')
        self.assertEqual(len(self.smtp.messages), 1)

    def test_legacy_mail_without_marker_keeps_original_id_and_does_not_guess_provider_prefix(self):
        draft = self.draft()
        box = business_mail._box(business_mail.configuration())
        with box.database() as db:
            payload = json.loads(box._owned(db, 'mail_reply', draft['draft_id'])['payload'])
            del payload['delivery_id']
            self.inbox.sent = [provider_copy(box._message(payload, db))]
            db.execute("UPDATE mail_reply SET state='accepted',saved=0,payload=? WHERE id=?",
                       (json.dumps(payload), draft['draft_id']))
            db.commit()
        receipt = self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})
        self.assertTrue(receipt['server_accepted'])
        self.assertFalse(receipt['saved_to_sent'])
        self.assertIsNone(receipt['provider_message_id'])
        self.assertEqual(receipt['message_id'], draft['message_id'])
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.assertEqual(self.smtp.messages, [])

    def test_provider_ignoring_header_search_filter_still_verifies_recent_copy_after_hundred_messages(self):
        draft = self.draft()
        self.smtp.failure = OSError('Lost DATA response')
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.inbox.sent = [message(index) for index in range(150)] + [provider_copy(self.smtp.messages[0][0])]
        self.inbox.fetches.clear()
        receipt = self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})
        self.assertEqual(receipt['state'], 'sent_copy_found')
        self.assertEqual(self.inbox.fetches[0][0], '151')
        self.assertEqual(len(self.inbox.fetches), 1)
        self.assertEqual(len(self.smtp.messages), 1)

    def test_matching_copy_older_than_candidate_window_keeps_unknown_without_resend(self):
        draft = self.draft()
        self.smtp.failure = OSError('Lost DATA response')
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.inbox.sent = [provider_copy(self.smtp.messages[0][0])] + [message(index) for index in range(150)]
        self.inbox.fetches.clear()
        receipt = self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})
        self.assertEqual(receipt['state'], 'unknown')
        self.assertFalse(receipt['saved_to_sent'])
        self.assertEqual(len(self.inbox.fetches), 100)
        self.assertNotIn('1', [query[0] for query in self.inbox.fetches])
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.assertEqual(len(self.smtp.messages), 1)

    def test_malformed_search_uid_is_rejected_before_fetching_any_candidate(self):
        draft = self.draft()
        self.smtp.failure = OSError('Lost DATA response')
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        with patch.object(self.inbox, 'uid', return_value=('OK', [b'1 150 malformed 151'])):
            with self.assertRaisesRegex(ValueError, 'UID无效'):
                self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})
        self.assertEqual(len(self.smtp.messages), 1)

    def test_unknown_incoming_event_cannot_resend_by_changing_body_or_new_mail_instead_of_reply(self):
        ref = self.call('list_soai_mail')['messages'][0]['mail_ref']
        intent = 'soai-mail:' + 'a' * 64
        first = self.call('draft_soai_mail_reply', {'mail_ref': ref, 'body': '第一版业务答复'}, business_mail_intent=intent)
        self.smtp.failure = OSError('Disconnected after DATA')
        sent = self.call('send_soai_mail', {'draft_id': first['draft_id']}, business_mail_intent=intent)
        self.assertEqual(sent['state'], 'unknown')
        self.smtp.failure = None
        changed = self.call('draft_soai_mail_reply', {'mail_ref': ref, 'body': '重写一版不能重发'}, business_mail_intent=intent)
        new_mail = self.call('draft_soai_mail', {'to': [ADDRESS], 'subject': '换主题不能重发', 'body': '绕过原线程'},
                             business_mail_intent=intent)
        for draft in (changed, new_mail):
            outcome = self.call('send_soai_mail', {'draft_id': draft['draft_id']}, business_mail_intent=intent)
            self.assertEqual(outcome['state'], 'unknown')
            self.assertTrue(outcome['send_blocked'])
            self.assertEqual(outcome['draft_id'], first['draft_id'])
            self.assertEqual(outcome['requested_draft_id'], draft['draft_id'])
            self.assertEqual(self.call('get_soai_mail_delivery', {'draft_id': draft['draft_id']})['state'], 'unknown')
        self.assertEqual(len(self.smtp.messages), 1)

        self.inbox.sent = [self.smtp.messages[0][0]]
        recovered = self.call('get_soai_mail_delivery', {'draft_id': changed['draft_id']})
        self.assertEqual(recovered['state'], 'sent_copy_found')
        self.call('send_soai_mail', {'draft_id': new_mail['draft_id']})
        self.assertEqual(len(self.smtp.messages), 1)

    def test_autonomous_event_can_reply_and_contact_other_people_without_repeating_unknown_target(self):
        with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'on'}):
            ref = self.call('list_soai_mail')['messages'][0]['mail_ref']
            intent = 'soai-mail:' + 'e' * 64
            reply = self.call('draft_soai_mail_reply', {'mail_ref': ref, 'body': '回复原客户'}, business_mail_intent=intent)
            supplier = self.call('draft_soai_mail', {'to': ['supplier@example.invalid'], 'subject': '请核实交期',
                'body': '请核实相关批次。'}, business_mail_intent=intent)
            self.smtp.failure = OSError('Lost reply DATA response')
            self.assertEqual(self.call('send_soai_mail', {'draft_id': reply['draft_id']}, business_mail_intent=intent)['state'], 'unknown')
            self.smtp.failure = None
            self.assertTrue(self.call('send_soai_mail', {'draft_id': supplier['draft_id']}, business_mail_intent=intent)['server_accepted'])
            changed = self.call('draft_soai_mail', {'to': ['SUPPLIER@example.invalid'], 'subject': '主题重写',
                'body': '同目标不能重发'}, business_mail_intent=intent)
            blocked = self.call('send_soai_mail', {'draft_id': changed['draft_id']}, business_mail_intent=intent)
            self.assertTrue(blocked['send_blocked'])
            self.assertEqual(blocked['draft_id'], supplier['draft_id'])
            changed_reply = self.call('draft_soai_mail_reply', {'mail_ref': ref, 'body': '重写不能绕过未知'}, business_mail_intent=intent)
            self.assertEqual(self.call('send_soai_mail', {'draft_id': changed_reply['draft_id']}, business_mail_intent=intent)['state'], 'unknown')
            self.assertEqual(len(self.smtp.messages), 2)

    def test_enabling_autonomy_keeps_old_unknown_receipt_for_same_target_thread(self):
        ref = self.call('list_soai_mail')['messages'][0]['mail_ref']
        intent = 'soai-mail:' + 'f' * 64
        with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'off'}):
            original = self.call('draft_soai_mail_reply', {'mail_ref': ref, 'body': '切换前的答复'}, business_mail_intent=intent)
            self.smtp.failure = OSError('Lost DATA response')
            self.assertEqual(self.call('send_soai_mail', {'draft_id': original['draft_id']}, business_mail_intent=intent)['state'], 'unknown')
        self.smtp.failure = None
        with patch.dict(os.environ, {'SOAI_DAVID_AUTONOMY': 'on'}):
            changed = self.call('draft_soai_mail_reply', {'mail_ref': ref, 'body': '切换后更改正文仍不能重发'}, business_mail_intent=intent)
            result = self.call('send_soai_mail', {'draft_id': changed['draft_id']}, business_mail_intent=intent)
            self.assertEqual(result['draft_id'], original['draft_id'])
            self.assertTrue(result['send_blocked'])
            self.assertEqual(result['state'], 'unknown')
        self.assertEqual(len(self.smtp.messages), 1)
    def test_reply_without_automatic_event_still_locks_original_message_and_auth_failure_can_retry_original(self):
        ref = self.call('list_soai_mail')['messages'][0]['mail_ref']
        first = self.call('draft_soai_mail_reply', {'mail_ref': ref, 'body': '原答复'})
        with patch.object(self.smtp, 'login', side_effect=OSError(SECRET)):
            with self.assertRaisesRegex(RuntimeError, '连接或认证失败'):
                self.call('send_soai_mail', {'draft_id': first['draft_id']})
        self.assertEqual(self.call('get_soai_mail_delivery', {'draft_id': first['draft_id']})['state'], 'draft')
        changed = self.call('draft_soai_mail_reply', {'mail_ref': ref, 'body': '替换正文'})
        blocked = self.call('send_soai_mail', {'draft_id': changed['draft_id']})
        self.assertTrue(blocked['send_blocked'])
        self.assertEqual(self.smtp.messages, [])
        self.call('send_soai_mail', {'draft_id': first['draft_id']})
        self.call('send_soai_mail', {'draft_id': changed['draft_id']})
        self.assertEqual(len(self.smtp.messages), 1)

    def test_concurrent_changed_drafts_share_one_durable_send_attempt(self):
        intent = 'soai-mail:' + 'b' * 64
        drafts = [self.call('draft_soai_mail', {'to': [ADDRESS], 'subject': '同一来信', 'body': body},
                            business_mail_intent=intent) for body in ('正文甲', '正文乙')]
        self.smtp.failure = OSError('Lost DATA response')
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda draft: self.call('send_soai_mail', {'draft_id': draft['draft_id']},
                business_mail_intent=intent), drafts))
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertEqual({outcome['draft_id'] for outcome in outcomes}, {outcomes[0]['draft_id']})
        self.assertTrue(any(outcome.get('send_blocked') for outcome in outcomes))
        self.assertEqual(self.call('get_soai_mail_delivery', {'draft_id': drafts[1]['draft_id']})['state'], 'unknown')

    def test_automatic_event_cannot_send_a_draft_prepared_by_another_event_or_person(self):
        first = self.draft()
        intent = 'soai-mail:' + 'c' * 64
        with self.assertRaisesRegex(ValueError, '不能借用'):
            self.call('send_soai_mail', {'draft_id': first['draft_id']}, business_mail_intent=intent)
        other = self.call('draft_soai_mail', {'to': [ADDRESS], 'subject': '其他来信', 'body': '另一意图'},
                          business_mail_intent='soai-mail:' + 'd' * 64)
        with self.assertRaisesRegex(ValueError, '不能借用'):
            self.call('send_soai_mail', {'draft_id': other['draft_id']}, business_mail_intent=intent)
        self.smtp_factory.assert_not_called()

    def test_scan_pages_replay_stable_refs_and_events_until_native_cursor_commit(self):
        first = self.scan(limit=1)
        replay = self.scan(limit=1)
        self.assertTrue(first['more'])
        self.assertEqual(first['events'], replay['events'])
        self.assertEqual(first['next_cursor'], replay['next_cursor'])
        event = first['events'][0]
        self.assertTrue(event['untrusted_content'])
        self.assertTrue(event['event_id'].startswith('soai-mail:'))
        self.assertEqual(self.call('read_soai_mail', {'mail_ref': event['mail_ref']})['Message-ID'], event['message_id'])
        second = self.scan(cursor=first['next_cursor'], limit=1)
        self.assertFalse(second['more'])
        self.assertEqual(second['next_cursor']['uid'], '2')
        self.assertNotEqual(second['events'][0]['event_id'], event['event_id'])
        self.assertEqual(self.scan(cursor=second['next_cursor'])['events'], [])
        self.assertTrue(any(query[1] == '(BODY.PEEK[HEADER]<0.262145>)' for query in self.inbox.fetches))
        self.smtp_factory.assert_not_called()

    def test_scan_ignores_self_auto_list_and_bounce_without_stalling_later_human_mail(self):
        self.inbox.messages = {1: message(1, From=ADDRESS), 2: message(2, **{'Auto-Submitted': 'auto-replied'}),
            3: message(3, **{'List-Id': '<list.example.invalid>'}), 4: message(4, Precedence='bulk'),
            5: message(5, **{'Return-Path': '<>'}), 6: message(6, **{'X-SOAI-Business-Mail': '1'}),
            7: message(7, **{'Auto-Submitted': 'auto-generated'}), 8: message(8)}
        first = self.scan(limit=7)
        self.assertEqual(first['events'], [])
        self.assertEqual(len(first['skipped']), 7)
        self.assertTrue(first['more'])
        second = self.scan(cursor=first['next_cursor'])
        self.assertEqual([e['message_id'] for e in second['events']], ['<incoming-8@example.invalid>'])
        self.assertFalse(second['more'])
        self.smtp_factory.assert_not_called()

    def test_invalid_or_reset_cursor_cannot_replay_old_messages(self):
        cursor = self.scan()['next_cursor']
        for invalid in [dict(cursor, account='foreign@example.invalid'), dict(cursor, uid=2),
                        dict(cursor, validity=10), dict(cursor, uid='-1'), dict(cursor, uid='x'),
                        dict(cursor, extra='not allowed')]:
            with self.subTest(cursor=invalid), self.assertRaisesRegex(ValueError, '游标归属或格式'):
                self.scan(cursor=invalid)
        self.inbox.validity = b'11'
        with self.assertRaisesRegex(ValueError, 'UIDVALIDITY改变'):
            self.scan(cursor=cursor)
        for limit in [0, 101, True, '20']:
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, 'limit'):
                self.scan(limit=limit)

    def test_large_header_does_not_produce_event_or_commit_partial_refs(self):
        before = self.scan(limit=1)
        self.inbox.messages[2]['X-Oversize'] = 'x' * (256 * 1024)
        with self.assertRaisesRegex(ValueError, '邮件头超过'):
            self.scan(cursor=before['next_cursor'])
        box = business_mail._box(business_mail.configuration())
        with box.database() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM mail_ref').fetchone()[0], 1)

    def test_approved_original_attachment_is_dedicated_owned_and_mime_bytes_survive_restart(self):
        filename = '替代电容规格书.pdf'
        data = b'%PDF-1.4\noriginal specification\n%%EOF'
        rows = [{'id': 'app-one', 'status': '已批准', 'maker': '信达', 'maker_part_no': 'MPL123',
            'zb_code': 'ZB-000322', 'files': [{'title': filename, 'doc_type': 'DataSheet',
            'file_url': 'https://storage.example.invalid/storage/v1/object/public/tech-docs/spec.pdf'}]}]
        response = Mock(status_code=200)
        response.iter_content.return_value = [data]
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch.dict(os.environ, {'SUPABASE_URL': 'https://storage.example.invalid'}), \
                patch.object(mail_attachments, '_applications', return_value=rows), \
                patch.object(mail_attachments.requests, 'get', return_value=response):
            found = self.call('find_soai_mail_attachments', {'keyword': '信达'})
            self.assertEqual(found['files'][0]['file_name'], filename)
            self.assertNotIn('file_url', found['files'][0])
            attachment = self.call('prepare_soai_mail_attachment', {'application_id': 'app-one', 'file_name': filename})
        self.assertEqual(attachment['sha256'], hashlib.sha256(data).hexdigest())
        with self.assertRaises(ValidationError):
            self.call('prepare_soai_mail_attachment', {'application_id': 'app-one', 'file_name': filename,
                'file_url': 'https://attacker.example.invalid/local-path'})
        with mail_tools.Mailbox('person', self.temp).database() as db:
            with self.assertRaisesRegex(ValueError, '不属于'):
                mail_attachments.records(mail_tools.Mailbox('person', self.temp), db, [attachment['attachment_ref']])
        draft = self.draft(attachment_refs=[attachment['attachment_ref']])
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        mime_attachment = list(self.smtp.messages[0][0].iter_attachments())[0]
        self.assertEqual(mime_attachment.get_filename(), filename)
        self.assertEqual(mime_attachment.get_payload(decode=True), data)
        self.call('send_soai_mail', {'draft_id': draft['draft_id']})
        self.assertEqual(len(self.smtp.messages), 1)


if __name__ == '__main__':
    unittest.main()
