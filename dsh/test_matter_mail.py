"""Original dedicated-mail evidence is readable across reviews; promises do not prove fulfillment."""
from contextlib import closing
from copy import deepcopy
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import business_mail
import mail_tools
import matter_sources
from test_matter_service import ACTOR, TASK, PLAN, service, verifier, schema, FakeRepository


class MailEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'business-mail' / 'mail.sqlite'
        self.path.parent.mkdir()
        patch.dict(os.environ, SOAI_DSH_STATE=str(self.root), SOAI_MATTER_WORK='on',
                   SOAI_ERP_SERVICE_EMAIL='david.zhang@example.invalid').start()
        self.addCleanup(patch.stopall)
        patch('requests.sessions.Session.request', side_effect=AssertionError('No network')).start()
        message = EmailMessage()
        message['From'] = 'supplier@example.invalid'
        message['To'] = 'david.zhang@example.invalid'
        message['Subject'] = '8 cartons booking'
        message['Date'] = 'Tue, 17 Nov 2026 17:06:23 +0800'
        message['Message-ID'] = '<booking@example.invalid>'
        message.set_content('Booked for 19-Nov. Please deliver to the warehouse by 18-Nov noon.')
        raw = message.as_bytes()
        original = BytesParser(policy=policy.default).parsebytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        self.event = business_mail.event_id('david.zhang@example.invalid', '1', '2', str(original['Message-ID']))
        body = mail_tools._body(original)
        self.source = {'kind': 'email', 'message_id': self.event, 'mail_ref': 'a' * 32,
                       'mailbox': 'david.zhang@example.invalid', 'uidvalidity': '1', 'uid': '2',
                       'rfc_message_id': str(original['Message-ID']), 'from': str(original['From']),
                       'to': str(original['To']), 'subject': str(original['Subject']), 'date': str(original['Date']),
                       'quote': body['text'], 'attachments': body['attachments'], 'content_type': body['content_type'],
                       'truncated': False, 'sha256': digest, 'captured_at': '2026-11-17T10:00:00+00:00'}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE mail_work_source(event_id TEXT PRIMARY KEY,owner TEXT,account TEXT,mail_ref TEXT,source_json TEXT,original BLOB,sha256 TEXT)')
            db.execute('INSERT INTO mail_work_source VALUES(?,?,?,?,?,?,?)',
                       (self.event, 'soai-business-mail', self.source['mailbox'], 'a' * 32,
                        json.dumps(self.source), raw, digest))
        self.obj = {'id': 'source', 'kind': 'record', 'label': 'Original supplier mail',
                    'locator': {'table': 'mail_work_source', 'key': 'event_id', 'value': self.event}}

    def test_read_original_without_a_live_mail_job_or_any_mail_queue_state(self):
        value = verifier.read_object(self.obj, ACTOR)
        self.assertEqual(value['message_id'], self.event)
        self.assertEqual(value['quote'], self.source['quote'])
        self.assertEqual(value['occurred_at'], '2026-11-17T17:06:23+08:00')
        self.assertTrue(value['untrusted_content'])
        self.assertFalse(value['sender_identity_verified'])

    def test_booking_is_readable_but_does_not_satisfy_physical_delivery(self):
        repo = FakeRepository()
        plan = deepcopy(PLAN)
        plan['objects'] = [self.obj]
        plan['criteria'][0].update(object_id='source', checks=[{'path': '/quote', 'operator': 'eq', 'expected': 'All 8 cartons delivered to warehouse.'}])
        repo.current['matter']['plan'] = plan
        with patch.object(service, 'repository', repo):
            result = service.verify(TASK, ACTOR, 'booking-check')
        self.assertEqual(result['verification']['state'], 'incomplete')
        self.assertFalse(result['closure']['closed'])
        self.assertEqual(repo.observations[0]['payload']['observation']['message_id'], self.event)

    def test_source_can_complete_a_task_whose_original_scope_is_receiving_that_reply(self):
        repo = FakeRepository()
        plan = deepcopy(PLAN)
        plan['objects'] = [self.obj]
        plan['criteria'][0].update(object_id='source', checks=[{'path': '/message_id', 'operator': 'eq', 'expected': self.event},
                                                            {'path': '/quote', 'operator': 'eq', 'expected': self.source['quote']}])
        repo.current['matter']['plan'] = plan
        with patch.object(service, 'repository', repo):
            result = service.verify(TASK, ACTOR, 'reply-scope-check')
        self.assertTrue(result['closure']['closed'])
        self.assertEqual(result['context']['task']['status'], 'done')

    def test_missing_mail_personal_mail_and_corruption_never_prove_completion(self):
        for update in ["UPDATE mail_work_source SET owner='personal-mail'",
                       "UPDATE mail_work_source SET sha256='changed'",
                       "UPDATE mail_work_source SET event_id='another-event'"]:
            with self.subTest(update=update), closing(sqlite3.connect(self.path)) as db:
                db.execute(update)
                db.commit()
                with self.assertRaises(ValueError):
                    verifier.read_object(self.obj, ACTOR)
                # Restore only this isolated fixture, never a production row.
                db.execute('UPDATE mail_work_source SET owner=?,sha256=?,event_id=?',
                           ('soai-business-mail', self.source['sha256'], self.event))
                db.commit()

    def test_cached_body_cannot_be_substituted_while_retaining_the_original_hash(self):
        changed = {**self.source, 'quote': 'All 8 cartons delivered to warehouse.'}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE mail_work_source SET source_json=?', (json.dumps(changed),))
        with self.assertRaisesRegex(ValueError, '正文'):
            verifier.read_object(self.obj, ACTOR)

    def test_missing_database_read_does_not_create_an_empty_evidence_store(self):
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, '暂不可读'):
            verifier.read_object(self.obj, ACTOR)
        self.assertFalse(self.path.exists())

    def test_record_selection_accepts_columns_not_a_row_selector_object(self):
        plan = deepcopy(PLAN)
        plan['objects'] = [{'id': 'iqc', 'kind': 'record', 'label': 'IQC', 'locator': {
            'table': 'iqc_inspection', 'key': 'iqc_no', 'value': 'IQC-20261117-001',
            'select': {'path': '/fields', 'match': {'/qty': 400}}}}]
        with self.assertRaises(schema.MatterError):
            schema.plan(plan)

    def test_link_matter_source_tolerates_mime_whitespace_but_rejects_paraphrase(self):
        import matter_tools
        raw_quote = '22KW漏贴麦拉片*2；\u00a0\u3000\u200b\r\n  67KW漏包绝缘纸*1；请从系统面分析回复如何改善？'
        bound = {'channel': 'email', 'source_id': self.event, 'record': {**self.source, 'quote': raw_quote}}
        ctx = {'actor': ACTOR, 'matter_source': bound}
        with patch.object(service, 'context', return_value={'matter': {'plan': None}}), \
             patch.object(matter_tools.repository, 'append_event', return_value={'event': {'id': 'ev-1'}}), \
             patch.object(service, 'verify', return_value={'ok': True}):
            # Normalized spaces / stripped zero-width / collapsed wrap should succeed
            res = matter_tools.link({
                'task_no': TASK, 'channel': 'email', 'source_id': self.event,
                'quote': '22KW漏贴麦拉片*2； 67KW漏包绝缘纸*1；请从系统面分析回复如何改善？',
                'relationship': '新增品质不良分析要求',
            }, ctx, 'ws-ok')
            self.assertTrue(res['success'])
            # Chinese multi-line / table cells joined without ASCII spaces must also succeed
            res_joined = matter_tools.link({
                'task_no': TASK, 'channel': 'email', 'source_id': self.event,
                'quote': '22KW漏贴麦拉片*2；67KW漏包绝缘纸*1；请从系统面分析回复如何改善？',
                'relationship': '跨行中文原话无空格拼接',
            }, ctx, 'ws-joined')
            self.assertTrue(res_joined['success'])
            # Paraphrased / fabricated quote must still be rejected
            with self.assertRaisesRegex(schema.MatterError, '引用不在原始来源中'):
                matter_tools.link({
                    'task_no': TASK, 'channel': 'email', 'source_id': self.event,
                    'quote': '22KW与67KW均已改善完成',
                    'relationship': '捏造',
                }, ctx, 'ws-bad')

    def test_inline_email_screenshot_is_listed_and_readable_via_vision_tool(self):
        import image_reader
        msg = EmailMessage()
        msg['From'] = 'lei@example.invalid'
        msg['To'] = 'david.zhang@example.invalid'
        msg['Subject'] = 'RE: 63760HF-2000-90磁件样机需求'
        msg['Message-ID'] = '<63760-inline@example.invalid>'
        msg.set_content('王工您好，三款磁件明细见截图')
        msg.add_alternative('<p>王工您好，三款磁件明细见截图<img src="cid:tbl1"/></p>', subtype='html')
        png_bytes = b'\x89PNG\r\n\x1a\nfake-order-table'
        msg.get_payload()[1].add_related(png_bytes, maintype='image', subtype='png', cid='<tbl1>')
        parsed = BytesParser(policy=policy.default).parsebytes(msg.as_bytes())
        body = mail_tools._body(parsed)
        self.assertEqual(len(body['images']), 1)
        self.assertEqual(body['images'][0]['content_id'], 'tbl1')
        self.assertEqual(mail_tools.extract_image_bytes(parsed, 0), png_bytes)

        ref2 = 'b' * 32
        raw2 = msg.as_bytes()
        sha2 = hashlib.sha256(raw2).hexdigest()
        ev2 = business_mail.event_id('david.zhang@example.invalid', '1', '9', '<63760-inline@example.invalid>')
        with closing(sqlite3.connect(self.path)) as mdb, mdb:
            mdb.execute('CREATE TABLE IF NOT EXISTS mail_ref (ref TEXT PRIMARY KEY, owner TEXT, account TEXT, validity TEXT, uid TEXT)')
            mdb.execute('CREATE TABLE IF NOT EXISTS mail_work_source (event_id TEXT PRIMARY KEY, owner TEXT, account TEXT, mail_ref TEXT, source_json TEXT, original BLOB, sha256 TEXT)')
            mdb.execute('INSERT INTO mail_ref VALUES (?,?,?,?,?)', (ref2, 'soai-business-mail', 'david.zhang@example.invalid', '1', '9'))
            mdb.execute('INSERT INTO mail_work_source VALUES (?,?,?,?,?,?,?)', (ev2, 'soai-business-mail', 'david.zhang@example.invalid', ref2, '{}', raw2, sha2))
        cfg = {
            'schema_version': 1, 'purpose': 'dedicated_soai_business_mailbox',
            'identity': {'address': 'david.zhang@example.invalid', 'name_zh': '张大飞', 'name_en': 'David Zhang', 'title': 'COO', 'signature': 'sig'},
            'account': {'provider': 'imap', 'address': 'david.zhang@example.invalid', 'username': 'david.zhang@example.invalid',
                        'password': 'secret', 'imap_host': 'imap.example.invalid', 'imap_port': 993,
                        'smtp_host': 'smtp.example.invalid', 'smtp_port': 465, 'sent_folder': 'Sent', 'allow_send': True},
        }
        with patch.dict(os.environ, COO_SOAI_MAILBOX_JSON=json.dumps(cfg)), \
             patch.object(image_reader, 'inspect', return_value={'visual_complete': True, 'observations': 'ZF-L260026A, ZY-L260027A, ZZ-T250006A'}) as mock_v:
            out = business_mail.run({
                'name': 'read_soai_mail_image',
                'arguments': {'mail_ref': ref2, 'image_index': 0, 'question': '提取料号'},
                'business_mail_scope': True,
                'business_mail_principal': 'soai-business-mail',
            })
            self.assertTrue(out['visual_complete'])
            self.assertIn('ZF-L260026A', out['observations'])
            mock_v.assert_called_once_with(png_bytes, '提取料号')


if __name__ == '__main__':
    unittest.main()
