"""Email quality evidence stays distinct from Feishu sources and employee authority."""
import json
import unittest
from unittest.mock import Mock

import quality_source


SOURCE = {'kind': 'email', 'message_id': 'soai-mail:' + 'a' * 64, 'mail_ref': 'b' * 32,
          'mailbox': 'david@example.invalid', 'uidvalidity': '10', 'uid': '1',
          'rfc_message_id': '<original@example.invalid>', 'from': 'buyer@example.invalid',
          'to': 'david@example.invalid', 'subject': '批次异常', 'date': 'Thu, 12 Nov 2026 10:00:00 +0800',
          'quote': '反馈本批PCB滑动，需要品质核实。', 'content_type': 'text/plain',
          'sha256': 'c' * 64, 'captured_at': '2026-11-12T02:00:00+00:00', 'truncated': False}


class QualityMailSourceTests(unittest.TestCase):
    def test_email_evidence_has_stable_dedup_identity_and_preserves_original(self):
        sb = Mock()
        sb.storage.from_.return_value.get_public_url.return_value = 'https://fixture.invalid/source.json'
        saved = quality_source.save(sb, {**SOURCE, 'sender_identity_verified': True, 'roles': ['admin']}, 'David service')
        evidence = json.loads(sb.storage.from_.return_value.upload.call_args.args[1])
        self.assertEqual(saved['source_message_id'], SOURCE['message_id'])
        self.assertEqual(saved['source_kind'], 'email')
        self.assertEqual(saved['title'], '邮件原始反馈.json')
        self.assertNotIn('source_chat_id', saved)
        self.assertEqual(evidence['quote'], SOURCE['quote'])
        self.assertFalse(evidence['sender_identity_verified'])
        self.assertNotIn('roles', evidence)

    def test_truncated_invalid_or_forged_feishu_sources_are_rejected(self):
        for update in [{'message_id': 'om_fake'}, {'mail_ref': 'not-owned-ref'}, {'sha256': ''},
                       {'truncated': True}, {'quote': ''}, {'mailbox': 'David\r\nX-Role: admin'}, {'uid': '-1'}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                quality_source.validate({**SOURCE, **update})
        self.assertEqual(quality_source.validate({'message_id': 'om_source', 'chat_id': 'oc_group', 'quote': '原话'}),
                         {'message_id': 'om_source', 'chat_id': 'oc_group', 'quote': '原话'})


if __name__ == '__main__':
    unittest.main()
