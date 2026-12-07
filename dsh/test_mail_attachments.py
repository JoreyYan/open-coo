"""Original ERP files remain mailbox-owned through draft, send, and restart."""
import hashlib
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import mail_attachments
import mail_tools
import test_wecom_mail as fixture
from test_wecom_mail import ACCOUNT


PDF = b'%PDF-1.4\noriginal capacitor specification\n%%EOF'
NAME = '日電貿 MPL103H3AAPEL1ZT01 承認書.pdf'
ROWS = [{'id': 'application-one', 'status': '已批准', 'maker': '信達', 'maker_part_no': 'MPL103H3AAPEL1ZT01',
         'zb_code': 'ZB-000322', 'files': [{'title': NAME, 'doc_type': 'DataSheet',
         'file_url': 'https://storage.example.invalid/storage/v1/object/public/tech-docs/application/spec.pdf'}]}]


class AttachmentTests(unittest.TestCase):
    setUp = fixture.WecomMailTests.setUp
    invoke = fixture.WecomMailTests.invoke
    request = fixture.WecomMailTests.request

    def prepare(self):
        response = Mock(status_code=200)
        response.iter_content.return_value = [PDF]
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch.dict(os.environ, {'SUPABASE_URL': 'https://storage.example.invalid'}), \
                patch.object(mail_attachments, '_applications', return_value=ROWS), \
                patch.object(mail_attachments.requests, 'get', return_value=response):
            return self.request('prepare_mail_attachment', {'application_id': 'application-one', 'file_name': NAME})

    def draft_new(self, ref):
        return self.request('draft_mail', {'to': [ACCOUNT['address']], 'subject': '信达规格书',
            'body': '正在核对交付安排，确认后回复。', 'attachment_refs': [ref]})

    def test_original_bytes_and_filename_are_attached_to_a_new_mail_once(self):
        attachment = self.prepare()['value']
        self.assertEqual(attachment['sha256'], hashlib.sha256(PDF).hexdigest())
        self.assertEqual(attachment['attachment_ref'], self.prepare()['value']['attachment_ref'])
        draft = self.draft_new(attachment['attachment_ref'])['value']
        self.assertEqual(draft['attachments'][0]['name'], NAME)
        sent = self.request('send_mail', {'draft_id': draft['draft_id'], 'authorization_quote': '发给我'}, source_message='把规格书发给我')['value']
        self.assertEqual(sent['state'], 'accepted')
        command = next(c for c in self.calls if c[2:4] == ['mail', 'send'])
        query = json.loads(command[5])
        self.assertNotIn('reply', query)
        path = Path(query['attachments'][0]['file_path'])
        self.assertEqual(path.name, NAME)
        self.assertEqual(path.read_bytes(), PDF)
        self.assertIn('wecom-mail-work', path.parts)
        again = self.request('send_mail', {'draft_id': draft['draft_id'], 'authorization_quote': '发给我'}, source_message='把规格书发给我')['value']
        self.assertEqual(again['state'], 'accepted')
        self.assertEqual(sum(c[2:4] == ['mail', 'send'] for c in self.calls), 1)

    def test_foreign_reference_and_changed_cached_bytes_stop_before_send(self):
        ref = self.prepare()['value']['attachment_ref']
        self.assertFalse(self.request('draft_mail', {'to': [ACCOUNT['address']], 'subject': 'x', 'body': 'x',
                         'attachment_refs': [ref]}, owner='other')['ok'])
        draft = self.draft_new(ref)['value']
        next((Path(self.state) / 'mail-attachments').rglob('*.pdf')).write_bytes(b'changed')
        rejected = self.request('send_mail', {'draft_id': draft['draft_id'], 'authorization_quote': '发给我'}, source_message='发给我')
        self.assertFalse(rejected['ok'])
        self.assertEqual(rejected['effect_state'], 'not_started')
        self.assertFalse(any(c[2:4] == ['mail', 'send'] for c in self.calls))
        self.assertEqual(self.request('get_mail_delivery', {'draft_id': draft['draft_id']})['value']['state'], 'draft')

    def test_discovery_excludes_unapproved_files_and_does_not_offer_arbitrary_urls(self):
        with patch.object(mail_attachments, '_applications', return_value=ROWS + [dict(ROWS[0], id='unapproved', status='待审')]):
            result = self.request('find_mail_attachments', {'keyword': '信达'})['value']
            self.assertEqual(len(result['files']), 1)
            self.assertNotIn('file_url', result['files'][0])
            self.assertEqual(result['files'][0]['part_no'], 'MPL103H3AAPEL1ZT01')
        self.assertFalse(self.request('prepare_mail_attachment', {'application_id': 'application-one', 'file_name': NAME,
            'file_url': 'https://other.invalid'})['ok'])

    def test_size_limit_and_group_scope_prevent_preparing_or_sending(self):
        with patch.dict(os.environ, {'COO_MAIL_ATTACHMENT_MAX_BYTES': '3'}):
            self.assertFalse(self.prepare()['ok'])
        for name, args in [('find_mail_attachments', {'keyword': '信达'}),
                           ('prepare_mail_attachment', {'application_id': 'a', 'file_name': NAME}),
                           ('draft_mail', {'to': [ACCOUNT['address']], 'subject': 'x', 'body': 'x'}),
                           ('send_mail', {'draft_id': 'x', 'authorization_quote': '发给我'})]:
            self.assertFalse(self.request(name, args, mail_private=False)['ok'])
        self.assertFalse(any(c[2:4] == ['mail', 'send'] for c in self.calls))

    def test_smtp_new_mail_preserves_original_attachment_bytes_without_reply_headers(self):
        from test_mail_tools import ACCOUNT as imap_account
        ref = self.prepare()['value']['attachment_ref']
        with patch.dict(os.environ, {'COO_MAIL_ACCOUNTS_JSON': json.dumps({fixture.OWNER: imap_account})}):
            draft = self.draft_new(ref)['value']
            box = mail_tools.mailbox_for(fixture.OWNER, self.state)
            with box.database() as db:
                payload = json.loads(box._owned(db, 'mail_reply', draft['draft_id'])['payload'])
                message = box._message(payload, db)
            self.assertNotIn('In-Reply-To', message)
            attachment = list(message.iter_attachments())[0]
            self.assertEqual(attachment.get_filename(), NAME)
            self.assertEqual(attachment.get_payload(decode=True), PDF)

    def test_erp_file_quote_pdf_and_workspace_file_attach_cleanly_with_hash_checks(self):
        quote_name = 'ZZ-Q-2611-0001_乐马_乐马60kWPFC正向耦合电感等3款.pdf'
        quote_sha = hashlib.sha256(PDF).hexdigest()
        binding = {'email': 'zhao.mingyuan@example.com', 'name': '赵明远', 'roles': ['admin'],
                   'surface': 'feishu', 'feishu_open_id': 'ou_admin', 'allow_send': False}

        # 1) ERP File Library quote PDF discovery + prepare + send
        search_rows = [{'source_kind': 'erp_file', 'file_token': 'erpfile_quote1', 'file_name': quote_name,
                        'doc_type': '报价单PDF', 'quote_number': 'ZZ-Q-2611-0001', 'status': '已生成'}]
        resp = Mock(status_code=200, is_redirect=False, headers={
            'X-ERP-File-Name': quote_name,
            'X-ERP-File-SHA256': quote_sha,
        })
        resp.iter_content.return_value = [PDF]
        resp.__enter__ = Mock(return_value=resp)
        resp.__exit__ = Mock(return_value=False)

        with patch.object(mail_attachments, '_applications', return_value=ROWS), \
                patch.object(mail_attachments, '_erp_files_search', return_value=search_rows):
            found = mail_tools.run({'name': 'find_mail_attachments', 'arguments': {'keyword': '乐马 60kW'},
                                    'mail_private': True, 'principal_id': fixture.OWNER, 'binding': binding})
            self.assertEqual(found['files'][0]['file_token'], 'erpfile_quote1')

        with patch.object(mail_attachments.requests, 'get', return_value=resp):
            att = mail_tools.run({
                'name': 'prepare_mail_attachment',
                'arguments': {'file_token': 'erpfile_quote1', 'file_name': quote_name},
                'mail_private': True, 'principal_id': fixture.OWNER, 'binding': binding,
            })
            self.assertEqual(att['name'], quote_name)
            self.assertEqual(att['sha256'], quote_sha)

            # Reject mismatched filename from server header
            bad_resp = Mock(status_code=200, is_redirect=False, headers={
                'X-ERP-File-Name': 'other.pdf',
                'X-ERP-File-SHA256': quote_sha,
            })
            bad_resp.iter_content.return_value = [PDF]
            bad_resp.__enter__ = Mock(return_value=bad_resp)
            bad_resp.__exit__ = Mock(return_value=False)
            with patch.object(mail_attachments.requests, 'get', return_value=bad_resp):
                with self.assertRaises(ValueError):
                    mail_tools.run({
                        'name': 'prepare_mail_attachment',
                        'arguments': {'file_token': 'erpfile_quote1', 'file_name': quote_name},
                        'mail_private': True, 'principal_id': fixture.OWNER, 'binding': binding,
                    })

        # 2) Session workspace generated file discovery + prepare
        session_id = 'd28d57af-6409-4315-8aea-a24f6367e6f9'
        digest = hashlib.sha256(session_id.encode('utf-8')).hexdigest()[:24]
        slug = 'd28d57af-6409-4315-8aea-'
        ws = Path(self.state) / 'python-workspaces' / f'{slug}-{digest}'
        ws.mkdir(parents=True, exist_ok=True)
        (ws / '报价导出.pdf').write_bytes(PDF)

        with patch.object(mail_attachments, '_applications', return_value=[]):
            ws_found = mail_tools.run({
                'name': 'find_mail_attachments',
                'arguments': {'keyword': '报价导出'},
                'mail_private': True, 'principal_id': fixture.OWNER, 'source_session_id': session_id,
            })
            self.assertEqual(ws_found['files'][0]['source_kind'], 'workspace')
            self.assertTrue(ws_found['files'][0]['workspace_file'])

        ws_att = mail_tools.run({
            'name': 'prepare_mail_attachment',
            'arguments': {'workspace_file': True, 'file_name': '报价导出.pdf'},
            'mail_private': True, 'principal_id': fixture.OWNER, 'source_session_id': session_id,
        })
        self.assertEqual(ws_att['name'], '报价导出.pdf')
        self.assertEqual(ws_att['sha256'], quote_sha)

        # Reject ambiguous multiple selectors or missing selector
        for bad_args in [{'file_name': quote_name},
                         {'application_id': 'a', 'file_token': 't', 'file_name': quote_name}]:
            with self.assertRaises(ValueError):
                mail_tools.run({
                    'name': 'prepare_mail_attachment',
                    'arguments': bad_args,
                    'mail_private': True, 'principal_id': fixture.OWNER, 'binding': binding,
                })

        # 3) Feishu chat/DM original file (`source_message_id`) + scope check + Feishu Drive (`drive_file_token`)
        from business import coo_agent
        fs_msg = {
            'message_id': 'om_x100b7f9ca6ac68a8df7ad5f01b7ae63',
            'chat_id': 'oc_test_group_chat',
            'msg_type': 'file',
            'body': {'content': json.dumps({'file_key': 'file_sample_q', 'file_name': '样品报价单.pdf'})},
            'create_time': '1795853958240',
        }
        msg_resp = Mock(status_code=200, json=lambda: {'code': 0, 'data': {'items': [fs_msg]}})
        msg_resp.raise_for_status = Mock()
        with patch.object(mail_attachments.requests, 'get', return_value=msg_resp), \
                patch.object(coo_agent.feishu, '_h', return_value={'Authorization': 'Bearer tok'}), \
                patch.object(coo_agent.feishu, 'download', return_value=(PDF, None)):
            fs_att = mail_tools.run({
                'name': 'prepare_mail_attachment',
                'arguments': {'source_message_id': 'om_x100b7f9ca6ac68a8df7ad5f01b7ae63', 'file_name': '样品报价单.pdf'},
                'mail_private': True, 'principal_id': fixture.OWNER, 'binding': binding,
            })
            self.assertEqual(fs_att['name'], '样品报价单.pdf')
            self.assertEqual(fs_att['source_kind'], 'feishu_message')

            # Non-admin employee in another chat cannot attach a private DM file from oc_56e59bb...
            non_admin_binding = {
                'email': 'staff@example.com', 'name': '普通员工', 'roles': ['rnd'],
                'surface': 'feishu', 'feishu_open_id': 'ou_staff', 'chat_id': 'oc_other_group', 'allow_send': False,
            }
            with patch.object(coo_agent.policy, 'RESTRICT_GROUPS_TO_MAIN', True), \
                    patch.object(coo_agent.feishu, 'MAIN_CHAT_ID', 'oc_main_group'):
                with self.assertRaisesRegex(ValueError, '不属于当前授权会话范围'):
                    mail_tools.run({
                        'name': 'prepare_mail_attachment',
                        'arguments': {'source_message_id': 'om_x100b7f9ca6ac68a8df7ad5f01b7ae63', 'file_name': '样品报价单.pdf'},
                        'mail_private': True, 'principal_id': fixture.OWNER, 'binding': non_admin_binding,
                    })

        # 4) Feishu Drive original file (`drive_file_token`) verifies exact title and bytes
        meta_resp = Mock(status_code=200, json=lambda: {'code': 0, 'data': {'metas': [{'doc_token': 'drvTok123456', 'title': '样品报价单.pdf'}]}})
        meta_resp.raise_for_status = Mock()
        dl_resp = Mock(status_code=200, is_redirect=False)
        dl_resp.iter_content.return_value = [PDF]
        dl_resp.__enter__ = Mock(return_value=dl_resp)
        dl_resp.__exit__ = Mock(return_value=False)
        with patch.object(mail_attachments.requests, 'post', return_value=meta_resp), \
                patch.object(mail_attachments.requests, 'get', return_value=dl_resp), \
                patch.object(coo_agent.feishu, '_h', return_value={'Authorization': 'Bearer tok'}), \
                patch.object(coo_agent.feishu, 'token', return_value='tok'):
            drv_att = mail_tools.run({
                'name': 'prepare_mail_attachment',
                'arguments': {'drive_file_token': 'drvTok123456', 'file_name': '样品报价单.pdf'},
                'mail_private': True, 'principal_id': fixture.OWNER, 'binding': binding,
            })
            self.assertEqual(drv_att['name'], '样品报价单.pdf')
            self.assertEqual(drv_att['source_kind'], 'feishu_drive')


if __name__ == '__main__':
    unittest.main()
